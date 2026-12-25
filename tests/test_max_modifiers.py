# SPDX-License-Identifier: GPL-3.0-or-later

"""XForm, Material, Normal, Smooth, Symmetry, TurboSmooth and Shell modifiers.

Run with:
    blender --background --factory-startup --python tests/test_max_modifiers.py
"""

from __future__ import annotations

import math
import struct
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bpy
import numpy as np
from mathutils import Vector


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from source import import_max, max_editpoly as ep, max_modifiers  # noqa: E402
from source.import_max import Mesh3d, create_shape, evaluate_stack  # noqa: E402

sys.path.insert(0, str(REPOSITORY_ROOT / "tests"))
from test_max_editpoly import local_data, operation, transform  # noqa: E402


class Node:
    """Chunk stand-in: ordered children, references, and class IDs."""

    def __init__(self, types, children=(), data=b"", guid=None, super_id=0, refs=None, matrix=None):
        self.types = types
        self.children = list(children)
        self.data = data
        self.guid = types if guid is None else guid
        self.super_id = super_id
        self.refs = list(refs or ())
        self.matrix = matrix

    def get_first(self, types):
        return next((child for child in self.children if child.types == types), None)


def i32(value):
    return struct.pack("<i", value)


def f32(value):
    return struct.pack("<f", value)


def legacy_block(values):
    entries = []
    for index, value in values.items():
        kind = 0x0101 if isinstance(value, int) else 0x0100
        packed = i32(value) if isinstance(value, int) else f32(value)
        entries.append(Node(0x0002, [Node(0x0003, data=i32(index)), Node(kind, data=packed)]))
    return Node(0x0008, entries, super_id=0x8)


def pb2_block(values):
    records = []
    for index, value in values.items():
        kind, packed = (1, i32(value)) if isinstance(value, int) else (0, f32(value))
        records.append(Node(0x100E, data=struct.pack("<HI", index, kind) + bytes(9) + packed))
    return Node(0x0082, records)


def raw_params(values):
    return {index: (i32(value) if isinstance(value, int) else f32(value)) for index, value in values.items()}


def translation(x, y, z):
    matrix = np.eye(4)
    matrix[:3, 3] = (x, y, z)
    return matrix


def stub_chunks(stack):
    for name, function in (
        ("get_guid", lambda chunk: chunk.guid if chunk is not None else 0),
        ("get_super_id", lambda chunk: chunk.super_id if chunk is not None else 0),
        ("get_references", lambda chunk: chunk.refs if chunk is not None else []),
        ("get_reference", lambda chunk: dict(enumerate(chunk.refs)) if chunk is not None else {}),
        ("get_cls_name", lambda chunk: "'Stub'"),
        ("create_matrix", lambda chunk: chunk.matrix),
        ("get_position", lambda chunk: None),
    ):
        stack.enter_context(patch.object(import_max, name, side_effect=function))


def strip_mesh(xs=(-1.0, 0.0, 1.0, 2.0)):
    """Quads in the XY plane between consecutive x values, facing +Z."""
    mesh = Mesh3d()
    verts = []
    for x in xs:
        verts += [(x, 0.0, 0.0), (x, 1.0, 0.0)]
    mesh.verts = np.asarray(verts, dtype=np.float32).ravel()
    faces = []
    for index in range(len(xs) - 1):
        a, b = 2 * index, 2 * index + 2
        faces += [(a, b, b + 1), (b + 1, a + 1, a)]
    mesh.faces = np.asarray(faces, dtype=np.uint32)
    return mesh


def vertex_xs(mesh):
    return sorted({round(vertex.co.x, 5) for vertex in mesh.vertices})


def face_xs(mesh):
    return [round(polygon.center.x, 5) for polygon in mesh.polygons]


def quad_mesh(quads):
    """Unit-high quads in the XY plane; each quad is the x of its four corners."""
    shape, verts, faces = Mesh3d(), [], []
    for xs in quads:
        faces.append(tuple(range(len(verts), len(verts) + 4)))
        verts += [(xs[0], 0.0, 0.0), (xs[1], 0.0, 0.0), (xs[2], 1.0, 0.0), (xs[3], 1.0, 0.0)]
    shape.verts = np.asarray(verts, dtype=np.float32).ravel()
    return import_max.draw_shape("quads", shape, faces)


class DecoderTests(unittest.TestCase):
    def test_material_id_is_one_based(self):
        self.assertEqual(max_modifiers.material_id({0: 3}), 2)
        self.assertIsNone(max_modifiers.material_id({0: 0}))
        self.assertIsNone(max_modifiers.material_id({}))

    def test_normal_and_smooth_settings(self):
        self.assertEqual(max_modifiers.normal_settings({0: 0, 1: 1}), (False, True))
        auto, threshold, bits = max_modifiers.smooth_settings({0: 1, 1: math.pi / 2, 2: 0})
        self.assertTrue(auto)
        self.assertAlmostEqual(threshold, math.pi / 2)
        self.assertEqual(max_modifiers.smooth_settings({0: 0, 1: 0.5, 2: 5})[2], 5)

    def test_symmetry_settings(self):
        settings = max_modifiers.symmetry_settings(raw_params({0: 1, 1: 0, 2: 1, 3: 0.01, 4: 1}))
        self.assertEqual(settings['axis'], 1)
        self.assertFalse(settings['slice'])
        self.assertTrue(settings['weld'] and settings['flip'])
        self.assertAlmostEqual(settings['threshold'], 0.01)
        self.assertIsNone(max_modifiers.symmetry_settings(raw_params({0: 3})))

    def test_turbosmooth_render_iterations_only_when_enabled(self):
        settings = max_modifiers.turbosmooth_settings(raw_params({0: 2, 1: 0, 2: 4, 4: 1}))
        self.assertEqual((settings['iterations'], settings['render_iterations']), (2, 2))
        settings = max_modifiers.turbosmooth_settings(raw_params({0: 1, 1: 1, 2: 3}))
        self.assertEqual(settings['render_iterations'], 3)
        self.assertIsNone(max_modifiers.turbosmooth_settings(raw_params({0: 99})))

    def test_meshsmooth_iterations_smoothness_and_method(self):
        settings = max_modifiers.meshsmooth_settings(raw_params({2: 1.0, 3: 1, 4: 2, 9: 2}))
        self.assertEqual((settings['iterations'], settings['render_iterations']), (2, 2))
        self.assertEqual((settings['method'], settings['smoothness']), (2, 1.0))
        self.assertEqual(max_modifiers.meshsmooth_settings(raw_params({}))['iterations'], 1)
        self.assertIsNone(max_modifiers.meshsmooth_settings(raw_params({4: -1})))

    def test_meshsmooth_render_iterations_need_their_switch(self):
        settings = max_modifiers.meshsmooth_settings(raw_params({4: 0, 13: 1, 14: 2}))
        self.assertEqual((settings['iterations'], settings['render_iterations']), (0, 2))
        settings = max_modifiers.meshsmooth_settings(raw_params({4: 2, 13: 0, 14: 1}))
        self.assertEqual(settings['render_iterations'], 2)
        self.assertIsNone(max_modifiers.meshsmooth_settings(raw_params({4: 1, 13: 1, 14: 99})))

    def test_nurms_needs_the_switch_and_an_iteration(self):
        self.assertIsNone(max_modifiers.nurms_settings({23: 0, 25: 2}))
        self.assertIsNone(max_modifiers.nurms_settings({25: 2}))
        self.assertIsNone(max_modifiers.nurms_settings({23: 1, 25: 0}))
        self.assertIsNone(max_modifiers.nurms_settings({23: 1, 25: 99}))
        settings = max_modifiers.nurms_settings({23: 1, 25: 2, 27: 4, 29: 0})
        self.assertEqual((settings['iterations'], settings['render_iterations']), (2, 2))

    def test_nurms_render_iterations_only_when_enabled(self):
        settings = max_modifiers.nurms_settings({23: 1, 25: 0, 27: 3, 29: 1})
        self.assertEqual((settings['iterations'], settings['render_iterations']), (0, 3))
        self.assertFalse(settings['separate_smoothing'])
        self.assertTrue(max_modifiers.nurms_settings({23: 1, 25: 1, 31: 1})['separate_smoothing'])

    def test_shell_amounts(self):
        self.assertEqual(max_modifiers.shell_settings(raw_params({0: 0.0, 1: 0.5})), {'inner': 0.0, 'outer': 0.5})
        self.assertIsNone(max_modifiers.shell_settings(raw_params({0: -1.0})))

    def test_paramblock2_values_follow_record_types(self):
        angle = Node(0x000A, data=struct.pack("<HI", 1, 5) + bytes(5) + f32(0.5))
        values = max_modifiers.paramblock2_values(Node(0x0082, [angle, *pb2_block({2: 7}).children]))
        self.assertAlmostEqual(values[1], 0.5)
        self.assertEqual(values[2], 7)

    def test_paramblock2_values_reads_the_wide_legacy_record(self):
        # Use NURMS on and 3 iterations.
        block = Node(0x0082, [
            Node(0x000E, data=bytes.fromhex("17000400000000008200000000004001000000")),
            Node(0x000E, data=bytes.fromhex("1900010000000100920000000000c003000000")),
            Node(0x000E, data=bytes.fromhex("1a00000000000100920000000000c00000803f")),
        ])
        self.assertEqual(max_modifiers.paramblock2_values(block), {23: 1, 25: 3, 26: 1.0})

    def test_xform_acts_in_modifier_context(self):
        gizmo = np.diag((2.0, 2.0, 2.0, 1.0))
        matrix = max_modifiers.xform_matrix(gizmo, None, translation(5, 0, 0))
        # Scaled about the context origin, which is object point (-5, 0, 0).
        np.testing.assert_allclose(matrix @ (0, 0, 0, 1), (5, 0, 0, 1))
        np.testing.assert_allclose(matrix @ (-5, 0, 0, 1), (-5, 0, 0, 1))
        self.assertIsNone(max_modifiers.xform_matrix(gizmo, (1.0, 0.0, 0.0), np.eye(4)))


class SymmetryTests(unittest.TestCase):
    def tearDown(self):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def _mesh(self, xs=(-1.0, 0.0, 1.0, 2.0)):
        shape = strip_mesh(xs)
        return import_max.draw_shape("strip", shape, shape.faces)

    def _settings(self, **overrides):
        settings = {'axis': 0, 'slice': True, 'weld': True, 'threshold': 0.1, 'flip': False}
        settings.update(overrides)
        return settings

    def test_keeps_positive_side_and_mirrors_it(self):
        mesh = self._mesh()
        self.assertTrue(max_modifiers.apply_symmetry(mesh, np.eye(4), self._settings()))
        self.assertEqual(vertex_xs(mesh), [-2.0, -1.0, 0.0, 1.0, 2.0])
        self.assertEqual(len(mesh.vertices), 10)
        self.assertEqual(len(mesh.polygons), 8)
        for polygon in mesh.polygons:
            self.assertGreater(polygon.normal.z, 0.99)

    def test_flip_keeps_negative_side(self):
        mesh = self._mesh()
        max_modifiers.apply_symmetry(mesh, np.eye(4), self._settings(flip=True))
        self.assertEqual(vertex_xs(mesh), [-1.0, 0.0, 1.0])
        self.assertEqual(len(mesh.vertices), 6)

    def test_without_weld_the_seam_stays_open(self):
        mesh = self._mesh()
        max_modifiers.apply_symmetry(mesh, np.eye(4), self._settings(weld=False))
        self.assertEqual(len(mesh.vertices), 12)

    def test_weld_snaps_vertices_within_threshold(self):
        mesh = self._mesh((0.05, 1.0))
        max_modifiers.apply_symmetry(mesh, np.eye(4), self._settings(slice=False))
        self.assertEqual(vertex_xs(mesh), [-1.0, 0.0, 1.0])
        self.assertEqual(len(mesh.vertices), 6)

    def test_faces_come_out_in_max_order(self):
        # A sliced face keeps its place only while its first corner is kept;
        # the mirrored copies follow in the same order.
        mesh = quad_mesh([(-1, 1, 1, -1), (1, 2, 2, 1), (2, 3, 3, 2)])
        self.assertEqual(max_modifiers.apply_symmetry(mesh, np.eye(4), self._settings()), (True, False))
        self.assertEqual(face_xs(mesh), [1.5, 2.5, 0.5, -1.5, -2.5, -0.5])
        mesh = quad_mesh([(1, -1, -1, 1), (1, 2, 2, 1), (2, 3, 3, 2)])
        max_modifiers.apply_symmetry(mesh, np.eye(4), self._settings())
        self.assertEqual(face_xs(mesh), [0.5, 1.5, 2.5, -0.5, -1.5, -2.5])

    def test_vertex_order_is_known_without_slice_points_or_welds(self):
        mesh = quad_mesh([(1, 2, 2, 1)])
        self.assertEqual(max_modifiers.apply_symmetry(mesh, np.eye(4), self._settings()), (True, True))
        self.assertEqual([round(vertex.co.x, 5) for vertex in mesh.vertices], [1, 2, 2, 1, -1, -2, -2, -1])

    def test_plane_follows_gizmo_and_context(self):
        mesh = self._mesh()
        # Gizmo at context x = 3; context = object shifted by +2: plane at object x = 1.
        frame = max_modifiers.symmetry_frame(translation(3, 0, 0), translation(2, 0, 0))
        max_modifiers.apply_symmetry(mesh, frame, self._settings())
        self.assertEqual(vertex_xs(mesh), [0.0, 1.0, 2.0])


class StackTests(unittest.TestCase):
    def setUp(self):
        import_max.face_sources.clear()
        import_max.material_slot_maps.clear()
        import_max.live_modifiers.clear()
        import_max.edit_mesh_outputs.clear()

    def tearDown(self):
        self.setUp()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)

    def _object(self):
        node = SimpleNamespace(get_first=lambda chunk_type: None)
        settings = ("scene.max", {"UV"}, False, None)
        return create_shape(bpy.context, settings, node, strip_mesh(), None)[-1]

    def _evaluate(self, obj, stack):
        mod_apps = [Node(0x2500) for _ in stack]
        with ExitStack() as patches:
            stub_chunks(patches)
            return evaluate_stack(obj, stack, mod_apps, True)

    def test_bakes_xform_and_material_then_adds_turbosmooth(self):
        obj = self._object()
        obj.data.materials.append(bpy.data.materials.new("a"))
        obj.data.materials.append(bpy.data.materials.new("b"))
        import_max.material_slot_maps[obj.as_pointer()] = {0: 0, 2: 1}
        xform = Node(0x22, guid=max_modifiers.XFORM, refs=[Node(0x18, matrix=translation(0, 0, 4))])
        material = Node(0x1F, guid=max_modifiers.MATERIAL, refs=[legacy_block({0: 3})])
        turbo = Node(0x23, guid=max_modifiers.TURBOSMOOTH, refs=[pb2_block({0: 2, 4: 1})])

        used = self._evaluate(obj, [turbo, material, xform])

        self.assertEqual(used, {0, 1, 2})
        self.assertTrue(all(abs(vertex.co.z - 4.0) < 1e-6 for vertex in obj.data.vertices))
        self.assertEqual({polygon.material_index for polygon in obj.data.polygons}, {1})
        self.assertEqual([(m.type, m.levels) for m in obj.modifiers], [('SUBSURF', 2)])
        self.assertTrue(all(polygon.use_smooth for polygon in obj.data.polygons))
        self.assertEqual(len(import_max.live_modifiers[obj.data.as_pointer()]), 1)

    def test_nothing_above_an_unknown_modifier_is_baked(self):
        obj = self._object()
        xform = Node(0x22, guid=max_modifiers.XFORM, refs=[Node(0x18, matrix=translation(0, 0, 4))])
        unknown = Node(0x30, guid=0x12345678)

        self.assertEqual(self._evaluate(obj, [xform, unknown]), set())
        self.assertTrue(all(abs(vertex.co.z) < 1e-6 for vertex in obj.data.vertices))

    def test_symmetry_blocks_unwrap_above_it(self):
        obj = self._object()
        symmetry = Node(0xB2, guid=max_modifiers.SYMMETRY,
                        refs=[pb2_block({0: 0, 1: 1, 2: 1, 3: 0.1, 4: 0}), Node(0x18, matrix=np.eye(4))])
        unwrap = Node(0x40, guid=next(iter(import_max.UNWRAP_MODIFIERS)))

        with patch.object(import_max, "apply_unwrap", return_value=True) as apply_unwrap:
            used = self._evaluate(obj, [unwrap, symmetry])
        self.assertEqual(used, {1})
        apply_unwrap.assert_not_called()
        self.assertEqual(vertex_xs(obj.data), [-2.0, -1.0, 0.0, 1.0, 2.0])

    def _symmetry(self):
        return Node(0xB2, guid=max_modifiers.SYMMETRY,
                    refs=[pb2_block({0: 0, 1: 1, 2: 1, 3: 0.1, 4: 0}), Node(0x18, matrix=np.eye(4))])

    def test_edit_poly_face_operations_replay_above_symmetry(self):
        obj = self._object()
        selection = [False] * 8
        selection[0] = selection[4] = True  # a triangle and its mirrored copy
        local = local_data(
            [operation(ep.OP_DELETE_FACE, selection, {ep.PARAM_DELETE_ISOLATED: 1})], (10, 15, 6))
        edit_poly = Node(0x30, guid=ep.EDIT_POLY)
        mod_apps = [Node(0x2500, [local]), Node(0x2500)]
        with ExitStack() as patches:
            stub_chunks(patches)
            used = evaluate_stack(obj, [edit_poly, self._symmetry()], mod_apps, True, "Strip")
        self.assertEqual(used, {0, 1})
        self.assertEqual(face_xs(obj.data), [0.33333, 1.66667, 1.33333, -0.33333, -1.66667, -1.33333])

    def test_edit_poly_vertex_moves_are_refused_above_a_weld(self):
        obj = self._object()
        offsets = np.zeros((10, 3))
        offsets[0, 2] = 1.0
        local = local_data([transform(offsets)], (10, 17, 8))
        edit_poly = Node(0x30, guid=ep.EDIT_POLY)
        mod_apps = [Node(0x2500, [local]), Node(0x2500)]
        with ExitStack() as patches:
            stub_chunks(patches)
            used = evaluate_stack(obj, [edit_poly, self._symmetry()], mod_apps, True, "Strip")
        self.assertEqual(used, {1})
        self.assertTrue(all(abs(vertex.co.z) < 1e-6 for vertex in obj.data.vertices))

    def test_meshsmooth_becomes_subdivision_surface(self):
        obj = self._object()
        mesh_smooth = Node(0x24, guid=max_modifiers.MESHSMOOTH, refs=[pb2_block({2: 0.5, 4: 3, 9: 0})])

        with patch.object(import_max, "note") as note:
            self.assertEqual(self._evaluate(obj, [mesh_smooth]), {0})
        self.assertEqual([(m.type, m.levels, m.render_levels) for m in obj.modifiers], [('SUBSURF', 3, 3)])
        self.assertEqual(obj.modifiers[0].name, "MAX MeshSmooth")
        self.assertEqual(note.call_count, 2)  # method 0 and smoothness 0.5

    def test_shell_becomes_solidify(self):
        obj = self._object()
        shell = Node(0xBF, guid=max_modifiers.SHELL, refs=[pb2_block({0: 1.0, 1: 3.0})])

        self.assertEqual(self._evaluate(obj, [shell]), {0})
        solidify = obj.modifiers[0]
        self.assertEqual(solidify.type, 'SOLIDIFY')
        self.assertAlmostEqual(solidify.thickness, 4.0)
        self.assertAlmostEqual(solidify.offset, 0.5)

    def test_paramblock2_smooth_by_bits(self):
        obj = self._object()
        smooth = Node(0x1B, guid=max_modifiers.SMOOTH, refs=[pb2_block({0: 0, 1: 0.5, 2: 4})])

        self.assertEqual(self._evaluate(obj, [smooth]), {0})
        groups = obj.data.attributes["max_smoothing_group"]
        self.assertEqual({item.value for item in groups.data}, {4})
        self.assertTrue(all(polygon.use_smooth for polygon in obj.data.polygons))

    def test_normal_flip(self):
        obj = self._object()
        normal = Node(0x1C, guid=max_modifiers.NORMAL, refs=[legacy_block({0: 0, 1: 1})])

        self.assertEqual(self._evaluate(obj, [normal]), {0})
        self.assertTrue(all(polygon.normal.z < -0.99 for polygon in obj.data.polygons))


def poly_record(corners, group):
    """An Editable Poly face record: corners, flags, material ID, smoothing group."""
    return (struct.pack("<I", len(corners)) + struct.pack("<%dI" % len(corners), *corners)
            + struct.pack("<HHI", 0x18, 0, group))


class CubeImportCase(unittest.TestCase):
    """Imports a cube, optionally below a modifier stack."""

    CUBE = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]

    def setUp(self):
        import_max.face_sources.clear()
        import_max.material_slot_maps.clear()
        import_max.live_modifiers.clear()
        import_max.edit_mesh_outputs.clear()
        import_max.object_list.clear()

    def tearDown(self):
        self.setUp()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def _import(self, source, stack=(), local=None):
        node = Node(0x01, [Node(0x0962, data="Cushion")])
        settings = ("scene.max", {"UV", "MATERIAL"}, False, None)
        with ExitStack() as patches:
            stub_chunks(patches)
            patches.enter_context(patch.object(import_max, "adjust_material", return_value=None))
            if not stack:
                return import_max.create_mesh(bpy.context, settings, node, source, None, None)[0][-1]
            mod_apps = [Node(0x2500, [local] if local is not None else []) for _ in stack]
            shell = Node(0x2032, mod_apps, refs=[*stack, source])
            return import_max.create_shell(bpy.context, settings, node, shell, None, None)[-1]


class EditablePolySubdivisionTests(CubeImportCase):
    """Use NURMS Subdivision, saved in the Editable Poly's own ParamBlock2."""

    def _cube(self, params, guid=import_max.EDIT_POLY):
        points = [(x, y, z) for x in (0.0, 1.0) for y in (0.0, 1.0) for z in (0.0, 1.0)]
        vertices = struct.pack("<I", 8) + b"".join(struct.pack("<I3f", 0, *point) for point in points)
        faces = struct.pack("<I", 6) + b"".join(
            poly_record(corners, 1 << index) for index, corners in enumerate(self.CUBE))
        geometry = Node(0x08FE, [Node(0x0100, data=vertices), Node(0x011A, data=faces)])
        return Node(0x30, [geometry], guid=guid, refs=[pb2_block(params), None])

    def test_enabled_becomes_a_live_subdivision_surface(self):
        obj = self._import(self._cube({23: 1, 25: 2, 27: 4, 29: 1}))
        self.assertEqual([(m.name, m.type, m.levels, m.render_levels) for m in obj.modifiers],
                         [("MAX NURMS", 'SUBSURF', 2, 4)])
        self.assertEqual(len(obj.data.vertices), 8)  # the control cage stays editable
        self.assertTrue(all(polygon.use_smooth for polygon in obj.data.polygons))
        self.assertFalse(any(edge.use_edge_sharp for edge in obj.data.edges))
        self.assertEqual(len(import_max.live_modifiers[obj.data.as_pointer()]), 1)

    def test_iterations_match_catmull_clark_positions(self):
        # One iteration moves a cube corner in by 2/9 on each axis; the limit
        # surface would be further in.
        obj = self._import(self._cube({23: 1, 25: 1}))
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
        self.assertEqual(len(evaluated.vertices), 26)
        corner = min((vertex.co for vertex in evaluated.vertices), key=lambda co: co.length)
        for value in corner:
            self.assertAlmostEqual(value, 2.0 / 9.0, places=5)

    def test_disabled_keeps_the_plain_mesh(self):
        obj = self._import(self._cube({23: 0, 25: 2}))
        self.assertEqual(len(obj.modifiers), 0)
        self.assertTrue(any(edge.use_edge_sharp for edge in obj.data.edges))

    def test_other_classes_with_a_poly_mesh_are_left_alone(self):
        obj = self._import(self._cube({23: 1, 25: 2}, guid=import_max.POLY_MESH))
        self.assertEqual(len(obj.modifiers), 0)

    def test_modifiers_above_still_bake_and_come_after(self):
        xform = Node(0x22, guid=max_modifiers.XFORM, refs=[Node(0x18, matrix=translation(0, 0, 4))])
        turbo = Node(0x23, guid=max_modifiers.TURBOSMOOTH, refs=[pb2_block({0: 1, 4: 1})])
        obj = self._import(self._cube({23: 1, 25: 2}), [turbo, xform])
        self.assertAlmostEqual(min(vertex.co.z for vertex in obj.data.vertices), 4.0)
        self.assertEqual([m.name for m in obj.modifiers], ["MAX NURMS", "MAX TurboSmooth"])

    def test_instances_of_a_rebuilt_mesh_keep_the_subdivision(self):
        delete = local_data([operation(ep.OP_DELETE_FACE, [True] + [False] * 5,
                                       {ep.PARAM_DELETE_ISOLATED: 1})], (8, 12, 5))
        obj = self._import(self._cube({23: 1, 25: 2}), [Node(0x31, guid=ep.EDIT_POLY)], delete)
        self.assertEqual(len(obj.data.polygons), 5)
        twin = import_max.link_shared_mesh(bpy.context, "Twin", obj.data)
        self.assertEqual([m.name for m in twin.modifiers], ["MAX NURMS"])


class HiddenEdgeTests(CubeImportCase):
    """TurboSmooth and MeshSmooth smooth an Editable Mesh's polygons, not its triangles."""

    def _mesh_cube(self, hidden=True, materials=(0,) * 6):
        points = [(x, y, z) for x in (0.0, 1.0) for y in (0.0, 1.0) for z in (0.0, 1.0)]
        vertices = struct.pack("<I", 8) + b"".join(struct.pack("<3f", *point) for point in points)
        records = []
        for (a, b, c, d), material in zip(self.CUBE, materials):
            # Edge bits: 1 first-second, 2 second-third, 4 third-first; set = visible.
            records.append(struct.pack("<4I2H", a, b, c, 1, 3 if hidden else 7, material))
            records.append(struct.pack("<4I2H", c, d, a, 1, 3 if hidden else 7, 0))
        faces = struct.pack("<I", 12) + b"".join(records)
        geometry = Node(0x08FE, [Node(0x0914, data=vertices), Node(0x0912, data=faces)])
        return Node(0x30, [geometry], guid=import_max.EDIT_MESH, refs=[None])

    def _turbo(self):
        return Node(0x23, guid=max_modifiers.TURBOSMOOTH, refs=[pb2_block({0: 1, 4: 1})])

    def test_hidden_edges_are_those_without_the_visibility_bit(self):
        data = struct.pack("<I4I2H", 1, 5, 6, 7, 1, 2, 0)
        self.assertEqual(import_max.get_hidden_edges(data).tolist(), [[5, 6], [7, 5]])

    def test_turbosmooth_merges_triangles_across_hidden_edges(self):
        obj = self._import(self._mesh_cube(), [self._turbo()])
        self.assertEqual([len(polygon.vertices) for polygon in obj.data.polygons], [4] * 6)
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
        self.assertEqual(len(evaluated.polygons), 24)
        # CUBE's faces point inwards; joining keeps that.
        self.assertTrue(all(polygon.normal.dot(polygon.center - Vector((0.5, 0.5, 0.5))) < 0
                            for polygon in evaluated.polygons))

    def test_meshsmooth_follows_operate_on(self):
        for operate_on, faces in ((None, 6), (1, 6), (0, 12)):
            values = {4: 1} if operate_on is None else {4: 1, 3: operate_on}
            smooth = Node(0x24, guid=max_modifiers.MESHSMOOTH, refs=[pb2_block(values)])
            obj = self._import(self._mesh_cube(), [smooth])
            self.assertEqual(len(obj.data.polygons), faces, operate_on)

    def test_visible_edges_and_material_borders_stay(self):
        obj = self._import(self._mesh_cube(hidden=False), [self._turbo()])
        self.assertEqual(len(obj.data.polygons), 12)

        obj = self._import(self._mesh_cube(materials=(1, 0, 0, 0, 0, 0)), [self._turbo()])
        self.assertEqual(sorted(len(polygon.vertices) for polygon in obj.data.polygons), [3, 3] + [4] * 5)

    def test_without_smoothing_the_triangles_stay(self):
        xform = Node(0x22, guid=max_modifiers.XFORM, refs=[Node(0x18, matrix=translation(0, 0, 4))])
        obj = self._import(self._mesh_cube(), [xform])
        self.assertEqual(len(obj.data.polygons), 12)

    def test_a_hidden_fan_around_a_vertex_stays_triangles(self):
        mesh = bpy.data.meshes.new("Fan")
        mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0), (-1, -1, 0)], [], [(0, 1, 2), (0, 2, 3), (0, 3, 1)])
        spokes = np.asarray([(0, 1), (1, 0), (0, 2), (2, 0), (0, 3), (3, 0)])
        self.assertEqual(max_modifiers.merge_hidden_edges(mesh, spokes), 0)
        self.assertEqual(len(mesh.polygons), 3)


class SeparationTests(CubeImportCase):
    """Separate by Smoothing Groups / Materials keeps the border edges sharp."""

    def _poly_cube(self, params, groups=(1, 2, 4, 8, 16, 32), materials=(0,) * 6):
        points = [(x, y, z) for x in (0.0, 1.0) for y in (0.0, 1.0) for z in (0.0, 1.0)]
        vertices = struct.pack("<I", 8) + b"".join(struct.pack("<I3f", 0, *point) for point in points)
        faces = struct.pack("<I", 6) + b"".join(
            struct.pack("<I4I2HI", 4, *corners, 0x18, material, group)
            for corners, group, material in zip(self.CUBE, groups, materials))
        geometry = Node(0x08FE, [Node(0x0100, data=vertices), Node(0x011A, data=faces)])
        return Node(0x30, [geometry], guid=import_max.EDIT_POLY, refs=[pb2_block(params), None])

    def _turbo(self, **extra):
        values = {0: 1, 4: 1, **{int(key[1:]): value for key, value in extra.items()}}
        return Node(0x23, guid=max_modifiers.TURBOSMOOTH, refs=[pb2_block(values)])

    def _creased(self, mesh):
        attribute = mesh.attributes.get("crease_edge")
        if attribute is None:
            return 0
        return sum(item.value == 1.0 for item in attribute.data)

    def _smallest_corner(self, obj):
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
        return min(vertex.co.length for vertex in evaluated.vertices)

    def test_edges_between_groups_that_share_nothing_stay_sharp(self):
        obj = self._import(self._poly_cube({23: 1, 25: 2, 31: 1}))
        self.assertEqual(self._creased(obj.data), 12)
        self.assertTrue(obj.modifiers[0].use_creases)
        self.assertAlmostEqual(self._smallest_corner(obj), 0.0, places=5)

    def test_a_shared_group_is_smoothed(self):
        # CUBE's first two faces are opposite sides; the others share group 1.
        obj = self._import(self._poly_cube({23: 1, 25: 2, 31: 1}, groups=(2, 4, 1, 1, 9, 17)))
        self.assertEqual(self._creased(obj.data), 8)

    def test_faces_without_a_group_share_nothing(self):
        obj = self._import(self._poly_cube({23: 1, 25: 2, 31: 1}, groups=(0,) * 6))
        self.assertEqual(self._creased(obj.data), 12)

    def test_without_the_switch_everything_is_smoothed(self):
        obj = self._import(self._poly_cube({23: 1, 25: 1}))
        self.assertEqual(self._creased(obj.data), 0)
        self.assertGreater(self._smallest_corner(obj), 0.3)

    def test_turbosmooth_reads_the_groups_before_smooth_result(self):
        obj = self._import(self._poly_cube({}), [self._turbo(_6=1)])
        self.assertEqual(self._creased(obj.data), 12)
        self.assertEqual({item.value for item in obj.data.attributes["max_smoothing_group"].data}, {1})

    def _sharp(self, mesh):
        return sum(edge.use_edge_sharp for edge in mesh.edges)

    def test_separated_faces_are_shaded_apart(self):
        # Flat panes would otherwise shade like lenses.
        nurms = self._import(self._poly_cube({23: 1, 25: 1, 31: 1}))
        turbo = self._import(self._poly_cube({}), [self._turbo(_6=1)])
        for obj in (nurms, turbo):
            self.assertEqual(self._sharp(obj.data), 12)
            evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get()).to_mesh()
            for polygon in evaluated.polygons:
                for loop in polygon.loop_indices:
                    self.assertGreater(evaluated.corner_normals[loop].vector.dot(polygon.normal), 0.999)

    def test_smooth_result_still_shades_everything_else_as_one(self):
        obj = self._import(self._poly_cube({23: 1, 25: 1, 31: 1}, groups=(2, 4, 1, 1, 9, 17)))
        self.assertEqual(self._sharp(obj.data), 8)
        self.assertEqual(self._sharp(self._import(self._poly_cube({23: 1, 25: 1})).data), 0)

    def test_turbosmooth_without_iterations_keeps_the_groups(self):
        obj = self._import(self._poly_cube({}), [self._turbo(_0=0)])
        self.assertEqual(self._sharp(obj.data), 12)
        # Render iterations of their own still smooth the result.
        obj = self._import(self._poly_cube({}), [self._turbo(_0=0, _1=1, _2=2)])
        self.assertEqual(self._sharp(obj.data), 0)

    def _mesh_smooth(self, **values):
        params = {4: 1, 9: 2, **{int(key[1:]): value for key, value in values.items()}}
        return Node(0x24, guid=max_modifiers.MESHSMOOTH, refs=[pb2_block(params)])

    def test_meshsmooth_smooths_its_result(self):
        # Without it the faces outside every smoothing group keep their facets.
        obj = self._import(self._poly_cube({}, groups=(0,) * 6), [self._mesh_smooth()])
        self.assertEqual(self._sharp(obj.data), 0)
        self.assertTrue(all(polygon.use_smooth for polygon in obj.data.polygons))
        self.assertEqual({item.value for item in obj.data.attributes["max_smoothing_group"].data}, {1})

    def test_meshsmooth_without_iterations_keeps_the_groups(self):
        obj = self._import(self._poly_cube({}), [self._mesh_smooth(_4=0)])
        self.assertEqual(self._sharp(obj.data), 12)
        obj = self._import(self._poly_cube({}), [self._mesh_smooth(_4=0, _13=1, _14=2)])
        self.assertEqual(self._sharp(obj.data), 0)
        self.assertEqual([(m.levels, m.render_levels) for m in obj.modifiers], [(0, 2)])

    def test_only_the_modifier_that_separates_uses_the_creases(self):
        obj = self._import(self._poly_cube({23: 1, 25: 1, 31: 1}), [self._turbo()])
        self.assertEqual([(m.name, m.use_creases) for m in obj.modifiers],
                         [("MAX NURMS", True), ("MAX TurboSmooth", False)])

    def test_separation_by_material(self):
        mesh = bpy.data.meshes.new("Cube")
        points = [(x, y, z) for x in (0.0, 1.0) for y in (0.0, 1.0) for z in (0.0, 1.0)]
        mesh.from_pydata(points, [], self.CUBE)
        mesh.polygons[0].material_index = 1
        settings = {'separate_smoothing': False, 'separate_materials': True}
        self.assertEqual(len(max_modifiers.separate_faces(mesh, settings)), 4)
        self.assertEqual(self._creased(mesh), 4)

    def test_instances_keep_the_separation(self):
        obj = self._import(self._poly_cube({23: 1, 25: 2, 31: 1}))
        twin = import_max.link_shared_mesh(bpy.context, "Twin", obj.data)
        self.assertEqual(self._creased(twin.data), 12)
        self.assertTrue(twin.modifiers[0].use_creases)

    def test_a_rebuilt_mesh_keeps_the_separation(self):
        delete = local_data([operation(ep.OP_DELETE_FACE, [True] + [False] * 5,
                                       {ep.PARAM_DELETE_ISOLATED: 1})], (8, 12, 5))
        obj = self._import(self._poly_cube({23: 1, 25: 2, 31: 1}, groups=(1, 1, 1, 1, 2, 1)),
                           [Node(0x31, guid=ep.EDIT_POLY)], delete)
        self.assertEqual(len(obj.data.polygons), 5)
        # Three of the four edges around the face in group 2 still have two faces;
        # the fourth lost its neighbour but keeps its place.
        self.assertEqual(self._creased(obj.data), 4)
        self.assertEqual(self._sharp(obj.data), 4)

    def test_joined_triangles_keep_the_separation(self):
        points = [(x, y, z) for x in (0.0, 1.0) for y in (0.0, 1.0) for z in (0.0, 1.0)]
        vertices = struct.pack("<I", 8) + b"".join(struct.pack("<3f", *point) for point in points)
        records = b"".join(struct.pack("<4I2H", *corners, 1 << index, 3, 0)
                           for index, (a, b, c, d) in enumerate(self.CUBE) for corners in ((a, b, c), (c, d, a)))
        geometry = Node(0x08FE, [Node(0x0914, data=vertices), Node(0x0912, data=struct.pack("<I", 12) + records)])
        source = Node(0x30, [geometry], guid=import_max.EDIT_MESH, refs=[None])
        obj = self._import(source, [self._turbo(_6=1)])
        self.assertEqual(len(obj.data.polygons), 6)
        self.assertEqual(self._creased(obj.data), 12)
        self.assertEqual(self._sharp(obj.data), 12)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], exit=False)
