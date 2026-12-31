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

from source import import_max, max_editpoly as ep, max_modifiers, max_scene_objects, max_splines  # noqa: E402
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
        import_max.mesh_selections.clear()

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

    def _mirror(self, axis=0, copy=1, offset=0.0, gizmo=None):
        return Node(0xB3, guid=max_modifiers.MIRROR, refs=[
            Node(0x18, matrix=np.eye(4) if gizmo is None else gizmo), legacy_block({0: axis, 1: copy, 2: offset})])

    def test_mirror_appends_a_reflected_copy(self):
        obj = self._object()
        positions = np.array([vertex.co for vertex in obj.data.vertices])
        faces = [tuple(polygon.vertices) for polygon in obj.data.polygons]
        obj.data.uv_layers.new(name="UVMap")
        uvs = np.random.default_rng(3).random((len(obj.data.loops), 2)).astype(np.float32)
        obj.data.uv_layers[0].data.foreach_set("uv", uvs.ravel())

        self.assertEqual(self._evaluate(obj, [self._mirror(axis=1, offset=-3.0)]), {0})
        mesh = obj.data
        count = len(positions)
        result = np.array([vertex.co for vertex in mesh.vertices])
        np.testing.assert_allclose(result[:count], positions)
        np.testing.assert_allclose(result[count:], positions * (1, -1, 1) + (0, -3, 0), atol=1e-6)
        self.assertEqual([tuple(p.vertices) for p in mesh.polygons][:len(faces)], faces)
        self.assertEqual(len(mesh.polygons), 2 * len(faces))
        for polygon in mesh.polygons:
            self.assertGreater(polygon.normal.z, 0.99)  # the copy is not inside out
        # Every vertex of the copy has the UV its original has in the same face.
        for index, polygon in enumerate(mesh.polygons):
            source = mesh.polygons[index % len(faces)]
            expected = {v % count: tuple(uvs[loop]) for v, loop in zip(source.vertices, source.loop_indices)}
            for vertex, loop in zip(polygon.vertices, polygon.loop_indices):
                np.testing.assert_allclose(mesh.uv_layers[0].data[loop].uv, expected[vertex % count])
        self.assertEqual(import_max.face_sources[mesh.as_pointer()][0], 2 * len(faces))

    def test_mirror_without_copy_reflects_across_its_gizmo(self):
        obj = self._object()
        xs = vertex_xs(obj.data)
        count = len(obj.data.vertices)

        self.assertEqual(self._evaluate(obj, [self._mirror(copy=0, gizmo=translation(2, 0, 0))]), {0})
        self.assertEqual(len(obj.data.vertices), count)
        self.assertEqual(vertex_xs(obj.data), sorted(4.0 - x for x in xs))
        self.assertGreater(min(polygon.normal.z for polygon in obj.data.polygons), 0.99)

    def test_face_selection_limits_the_modifiers_above_it(self):
        def select(obj, level):
            count = len(obj.data.polygons)
            faces = np.arange(count) == 1
            import_max.mesh_selections[obj.data.as_pointer()] = ('FACE', faces) if level == 'FACE' else (level, None)
            return count

        material = Node(0x1F, guid=max_modifiers.MATERIAL, refs=[legacy_block({0: 3})])
        obj = self._object()
        for name in "ab":
            obj.data.materials.append(bpy.data.materials.new(name))
        import_max.material_slot_maps[obj.as_pointer()] = {0: 0, 2: 1}
        count = select(obj, 'FACE')
        self.assertEqual(self._evaluate(obj, [material]), {0})
        self.assertEqual([p.material_index for p in obj.data.polygons], [int(i == 1) for i in range(count)])

        xform = Node(0x22, guid=max_modifiers.XFORM, refs=[Node(0x18, matrix=translation(0, 0, 4))])
        normal = Node(0x23, guid=max_modifiers.NORMAL, refs=[legacy_block({0: 0, 1: 1})])
        for level, modifier, used in (('FACE', xform, set()), ('OTHER', xform, set()), ('OBJECT', xform, {0}),
                                      ('FACE', normal, set()), ('OTHER', normal, {0})):
            with self.subTest(level=level, modifier=modifier.guid):
                obj = self._object()
                select(obj, level)
                self.assertEqual(self._evaluate(obj, [modifier]), used)

    def test_mirror_across_two_axes_is_not_guessed(self):
        obj = self._object()
        self.assertEqual(self._evaluate(obj, [self._mirror(axis=3)]), set())

    def test_mesh_select_changes_nothing_but_limits_what_follows(self):
        xform = Node(0x22, guid=max_modifiers.XFORM, refs=[Node(0x18, matrix=translation(0, 0, 4))])
        select = Node(0x24, (Node(0x0100, data=struct.pack("<I", 1)),), guid=max_modifiers.MESH_SELECT, refs=[])
        obj = self._object()
        self.assertEqual(self._evaluate(obj, [select, xform]), {0, 1})
        obj = self._object()
        self.assertEqual(self._evaluate(obj, [xform, select]), {1})
        self.assertTrue(all(abs(vertex.co.z) < 1e-6 for vertex in obj.data.vertices))

    def test_stl_check_is_ignored_unless_it_is_on(self):
        for values, used in (({0: 4, 1: 1, 2: 2, 3: 0, 4: 0}, {0}), ({0: 4, 1: 1, 2: 2, 3: 1, 4: 0}, set())):
            check = Node(0x25, guid=max_modifiers.STL_CHECK, refs=[legacy_block(values)])
            self.assertEqual(self._evaluate(self._object(), [check]), used)

    def test_symmetry_above_turbosmooth_becomes_a_mirror_modifier(self):
        obj = self._object()
        turbo = Node(0x23, guid=max_modifiers.TURBOSMOOTH, refs=[pb2_block({0: 2})])
        self.assertEqual(self._evaluate(obj, [self._symmetry(), turbo]), {0, 1})
        self.assertEqual([modifier.type for modifier in obj.modifiers], ['SUBSURF', 'MIRROR'])
        mirror = obj.modifiers[1]
        self.assertEqual((tuple(mirror.use_axis), tuple(mirror.use_bisect_axis)),
                         ((True, False, False), (True, False, False)))

    def test_creases_follow_a_face_that_runs_the_other_way(self):
        mesh = quad_mesh([(0, 1, 1, 0)])
        mesh.update(calc_edges=True)
        crease = mesh.attributes.new("crease_edge", 'FLOAT', 'EDGE')
        crease.data[mesh.loops[1].edge_index].value = 0.5
        new = bpy.data.meshes.new("flipped")
        corners = np.array([0, 3, 2, 1])
        vertices = [mesh.loops[int(loop)].vertex_index for loop in corners]
        new.from_pydata([vertex.co for vertex in mesh.vertices], [], [vertices])
        max_modifiers.copy_creases(mesh, new, corners)
        creased = [tuple(sorted(edge.vertices)) for edge, value in zip(new.edges, new.attributes["crease_edge"].data)
                   if value.value == 0.5]
        self.assertEqual(creased, [tuple(sorted(mesh.edges[mesh.loops[1].edge_index].vertices))])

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


# Lathe, Extrude and Bevel on spline shapes -----------------------------------

def knot(point, in_vec=None, out_vec=None, knot_type=1, line_type=0):
    """A 52-byte BezierShape knot record (0x290A); handles default to the point."""
    in_vec = point if in_vec is None else in_vec
    out_vec = point if out_vec is None else out_vec
    return struct.pack("<2If9fI", knot_type, line_type, 0.0, *point, *in_vec, *out_vec, 0)


def spline_chunk(records, closed):
    return Node(0x1010, [Node(0x2900, data=i32(len(records))), Node(0x2904, data=i32(0)),
                         Node(0x290A, data=b"".join(records)), Node(0x290D, data=i32(int(closed)))])


def shape_object(splines, steps=(6,), optimize=1, guid=0x0A):
    """A SplineShape whose BezierShape holds ``splines`` and its interpolation."""
    bezier = Node(0x1010, [*splines, Node(0x1050, data=steps), Node(0x1060, data=i32(optimize))])
    return Node(guid, [Node(0x2000, data=i32(1)), bezier], super_id=0x40)


def corner_polygon(points):
    return [knot(point) for point in points]


def edit_spline_data(splines, steps=(6,), optimize=1):
    """Edit Spline local data (ModApp 0x2512) holding the edited BezierShape."""
    bezier = Node(0x1040, [*splines, Node(0x1050, data=steps), Node(0x1060, data=i32(optimize))])
    return Node(0x2512, [Node(0x1000, [Node(0x1020, data=i32(4)), bezier])])


SQUARE = [(0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (2.0, 2.0, 0.0), (0.0, 2.0, 0.0)]
INNER_SQUARE = [(0.5, 0.5, 0.0), (1.5, 0.5, 0.0), (1.5, 1.5, 0.0), (0.5, 1.5, 0.0)]
# Profile from the axis (x = 0) out and up: a cup without a rim, drawn in XZ
# for an axis along Z and in XY for an axis along Y.
CUP = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 0.0, 2.0)]
CUP_XY = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 2.0, 0.0)]


def square(x, y, size):
    """A square's corners from its lower left one."""
    return [(x, y, 0), (x + size, y, 0), (x + size, y + size, 0), (x, y + size, 0)]


def build_mesh(result):
    vertices, faces = result[:2]
    mesh = bpy.data.meshes.new("generated")
    mesh.from_pydata(vertices.tolist(), [], [list(face) for face in faces])
    mesh.update()
    return mesh


def boundary_edges(mesh):
    counts = {}
    for polygon in mesh.polygons:
        for key in polygon.edge_keys:
            counts[key] = counts.get(key, 0) + 1
    return sum(1 for count in counts.values() if count == 1)


def signed_volume(mesh):
    """Positive for a closed mesh whose faces point outward."""
    total = 0.0
    for polygon in mesh.polygons:
        corners = [mesh.vertices[index].co for index in polygon.vertices]
        for index in range(1, len(corners) - 1):
            total += corners[0].dot(corners[index].cross(corners[index + 1])) / 6.0
    return total


def lathe_values(**overrides):
    names = {'degrees': 0, 'segments': 1, 'cap_start': 2, 'cap_end': 3, 'weld': 5, 'output': 6,
             'flip': 8, 'material_ids': 9, 'smooth': 11}
    values = {0: 360.0, 1: 8, 2: 1, 3: 1, 4: 0, 5: 1, 6: 1, 7: 0, 8: 0, 9: 1, 10: 0, 11: 1}
    for name, value in overrides.items():
        values[names[name]] = value
    return values


# Lathe axis along object Y with its gizmo rotated -90 degrees about X, the
# default for a Lathe added in the Front viewport, and the ModContext identity.
AXIS_Y = np.array([[1.0, 0.0, 0.0, 0.0], [0.0, 0.0, 1.0, 0.0], [0.0, -1.0, 0.0, 0.0], [0.0, 0.0, 0.0, 1.0]])
TO_AXIS_Z = np.eye(4)


class SplineSamplingTests(unittest.TestCase):
    def test_interpolation_reads_steps_optimize_and_adaptive(self):
        line = spline_chunk(corner_polygon(SQUARE[:2]), False)
        self.assertEqual(max_splines.interpolation(shape_object([line], (4,), 0)), (4, False))
        self.assertEqual(max_splines.interpolation(shape_object([line], (0xFFFFFFFF,))), (None, True))
        self.assertEqual(max_splines.interpolation(shape_object([line], i32(3))), (3, True))
        with self.assertRaises(ValueError):
            max_splines.interpolation(shape_object([line], (101,)))
        # Shapes rebuilt from parameters have no BezierShape.
        self.assertEqual(max_splines.interpolation(Node(0x1065, super_id=0x40)), (6, True))

    def test_straight_segments_get_no_steps_when_optimized(self):
        knots, closed = import_max.max_scene_objects.compact_splines(
            shape_object([spline_chunk(corner_polygon(SQUARE), True)]))[0]
        points, sharp = max_splines.sample_spline(knots, closed, 6, True)
        self.assertEqual(len(points), 4)
        self.assertTrue(sharp.all())
        points, sharp = max_splines.sample_spline(knots, closed, 2, False)
        self.assertEqual(len(points), 12)
        self.assertEqual(int(sharp.sum()), 4)

    def test_line_type_ignores_handles(self):
        records = [knot((0, 0, 0), out_vec=(0, 5, 0), line_type=1), knot((3, 0, 0), in_vec=(3, 5, 0))]
        knots, closed = import_max.max_scene_objects.compact_splines(
            shape_object([spline_chunk(records, False)]))[0]
        points, _ = max_splines.sample_spline(knots, closed, 2, False)
        np.testing.assert_allclose(points[:, 0], [0, 1, 2, 3], atol=1e-6)
        np.testing.assert_allclose(points[:, 1], 0, atol=1e-6)

    def test_bezier_steps_open_and_closed(self):
        k = 0.5522847498307936
        circle = [knot((1, 0, 0), (1, -k, 0), (1, k, 0), knot_type=2), knot((0, 1, 0), (k, 1, 0), (-k, 1, 0), 2),
                  knot((-1, 0, 0), (-1, k, 0), (-1, -k, 0), 2), knot((0, -1, 0), (-k, -1, 0), (k, -1, 0), 2)]
        knots, _ = import_max.max_scene_objects.compact_splines(shape_object([spline_chunk(circle, True)]))[0]
        points, sharp = max_splines.sample_spline(knots, True, 6, True)
        self.assertEqual(len(points), 4 * 7)
        self.assertFalse(sharp.any())
        np.testing.assert_allclose(np.linalg.norm(points[:, :2], axis=1), 1.0, atol=1e-3)
        points, _ = max_splines.sample_spline(knots, False, 6, True)
        self.assertEqual(len(points), 3 * 7 + 1)

    def test_adaptive_steps_follow_curvature(self):
        k = 0.5522847498307936
        records = [knot((1, 0, 0), out_vec=(1, k, 0), knot_type=3), knot((0, 1, 0), in_vec=(k, 1, 0), knot_type=3),
                   knot((0, 3, 0))]
        knots, _ = import_max.max_scene_objects.compact_splines(shape_object([spline_chunk(records, False)]))[0]
        points, sharp = max_splines.sample_spline(knots, False, None, True)
        # A quarter arc turns 90 degrees in 7.5 degree steps; the line gets none.
        self.assertEqual(len(points), 12 + 1 + 1)
        self.assertEqual(sharp.tolist().index(True), 12)

    def test_repeated_knots_collapse(self):
        knots, closed = import_max.max_scene_objects.compact_splines(
            shape_object([spline_chunk(corner_polygon(SQUARE + [SQUARE[0]]), True)]))[0]
        points, _ = max_splines.sample_spline(knots, closed, 0, True)
        self.assertEqual(len(points), 4)

    def test_smoothing_runs_break_at_corners(self):
        sharp = np.array([True, False, True, False, False, True])
        self.assertEqual(max_splines.smoothing_runs(sharp, True).tolist(), [1, 1, 2, 2, 2, 4])
        self.assertEqual(max_splines.smoothing_runs(sharp, False).tolist(), [1, 1, 2, 2, 2])
        self.assertEqual(max_splines.smoothing_runs(np.zeros(4, bool), True).tolist(), [1, 1, 1, 1])


class LatheTests(unittest.TestCase):
    def tearDown(self):
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def _polylines(self, points, closed=False, steps=0):
        knots, _ = import_max.max_scene_objects.compact_splines(
            shape_object([spline_chunk(corner_polygon(points), closed)]))[0]
        return max_splines.sample_splines([(knots, closed)], steps, True)

    def test_settings_follow_the_paramblock(self):
        settings = max_splines.lathe_settings(lathe_values(segments=12, flip=1, output=0))
        self.assertEqual((settings['degrees'], settings['segments'], settings['output']), (360.0, 12, 0))
        self.assertTrue(settings['flip'] and settings['weld'] and settings['smooth'])
        self.assertIsNone(max_splines.lathe_settings(lathe_values(segments=2)))
        self.assertIsNone(max_splines.lathe_settings(lathe_values(degrees=0.0)))
        self.assertIsNone(max_splines.lathe_settings(lathe_values(output=3)))

    def test_full_revolution_welds_the_core(self):
        settings = max_splines.lathe_settings(lathe_values())
        vertices, faces, materials, smoothing = max_splines.lathe_mesh(
            self._polylines(CUP_XY), settings, np.linalg.inv(AXIS_Y))
        # One welded core vertex plus two rings of eight.
        self.assertEqual(len(vertices), 1 + 2 * 8)
        self.assertEqual(sorted(map(len, faces)), [3] * 8 + [4] * 8)
        self.assertEqual(set(materials), {max_splines.SIDE_ID})
        # The axis runs along object Y: the cup's rim stays at y = 2.
        np.testing.assert_allclose(sorted(set(np.round(vertices[:, 1], 6))), [0.0, 2.0])
        np.testing.assert_allclose(np.hypot(vertices[1:, 0], vertices[1:, 2]), 1.0, atol=1e-6)
        mesh = build_mesh((vertices, faces, materials, smoothing))
        # Outward: the base faces -Y, the wall away from the axis.
        for polygon in mesh.polygons:
            if abs(polygon.normal.y) > 0.9:
                self.assertLess(polygon.normal.y, 0.0)
            else:
                radial = Vector((polygon.center.x, 0.0, polygon.center.z))
                self.assertGreater(polygon.normal.dot(radial), 0.0)

    def test_without_weld_every_point_gets_a_ring(self):
        settings = max_splines.lathe_settings(lathe_values(weld=0))
        vertices, faces, _, _ = max_splines.lathe_mesh(self._polylines(CUP), settings, TO_AXIS_Z)
        self.assertEqual(len(vertices), 3 * 8)
        self.assertEqual(len(faces), 2 * 8)

    def test_partial_revolution_caps_closed_profiles(self):
        settings = max_splines.lathe_settings(lathe_values(degrees=180.0, segments=4))
        square = [(1.0, 0.0, 0.0), (2.0, 0.0, 0.0), (2.0, 0.0, 1.0), (1.0, 0.0, 1.0)]
        result = max_splines.lathe_mesh(self._polylines(square, closed=True), settings, TO_AXIS_Z)
        vertices, faces, materials, smoothing = result
        self.assertEqual(len(vertices), 4 * 5)
        self.assertEqual(len(faces), 4 * 4 + 2)
        self.assertEqual(materials.count(max_splines.CAP_START_ID), 1)
        self.assertEqual(materials.count(max_splines.CAP_END_ID), 1)
        mesh = build_mesh(result)
        self.assertEqual(boundary_edges(mesh), 0)
        self.assertGreater(signed_volume(mesh), 0.0)
        # The square's four corners give four smoothing runs, 1 and 2 alternating.
        self.assertEqual(sorted(set(smoothing)), [0, 1, 2])

    def test_flip_and_negative_side_reverse_winding(self):
        square = [(1.0, 0.0, 0.0), (2.0, 0.0, 0.0), (2.0, 0.0, 1.0), (1.0, 0.0, 1.0)]
        mirrored = [(-x, y, z) for x, y, z in square]
        volumes = []
        for points, flip in ((square, 0), (square, 1), (mirrored, 0), (mirrored, 1)):
            settings = max_splines.lathe_settings(lathe_values(flip=flip))
            volumes.append(signed_volume(build_mesh(max_splines.lathe_mesh(
                self._polylines(points, closed=True), settings, TO_AXIS_Z))))
        self.assertGreater(volumes[0], 0.0)
        self.assertLess(volumes[1], 0.0)
        # 3ds Max winds a profile left of the axis inside out unless flipped.
        self.assertLess(volumes[2], 0.0)
        self.assertGreater(volumes[3], 0.0)

    def test_patch_output_is_tessellated_around(self):
        settings = max_splines.lathe_settings(lathe_values(output=0, segments=4))
        vertices = max_splines.lathe_mesh(self._polylines(CUP), settings, TO_AXIS_Z)[0]
        self.assertEqual(len(vertices), 1 + 2 * 4 * max_splines.PATCH_DIVISIONS)


class SweepTests(unittest.TestCase):
    def tearDown(self):
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def _polylines(self, *polygons, closed=True):
        curves = []
        for points in polygons:
            curves += import_max.max_scene_objects.compact_splines(
                shape_object([spline_chunk(corner_polygon(points), closed)]))
        return max_splines.sample_splines(curves, 6, True)

    def test_extrude_settings(self):
        settings = max_splines.extrude_settings({0: 3.0, 1: 3, 2: 1, 3: 0, 4: 0, 5: 1, 6: 0, 7: 1, 8: 0, 9: 1})
        self.assertEqual([height for height, _ in settings['levels']], [0.0, 1.0, 2.0, 3.0])
        self.assertTrue(settings['cap_start'])
        self.assertFalse(settings['cap_end'])
        self.assertIsNone(max_splines.extrude_settings({0: 0.0}))
        self.assertIsNone(max_splines.extrude_settings({0: 1.0, 5: 4}))

    def test_extruded_square_is_a_closed_outward_box(self):
        for amount in (2.0, -2.0):
            for points in (SQUARE, SQUARE[::-1]):
                settings = max_splines.extrude_settings({0: amount})
                result = max_splines.sweep_mesh(self._polylines(points), settings)
                vertices, faces, materials, smoothing = result
                self.assertEqual(len(vertices), 8)
                self.assertEqual(len(faces), 6)
                self.assertEqual(sorted(materials), [0, 1, 2, 2, 2, 2])
                # Corners split the sides into alternating smoothing groups.
                self.assertEqual(sorted(smoothing), [0, 0, 1, 1, 2, 2])
                mesh = build_mesh(result)
                self.assertEqual(boundary_edges(mesh), 0)
                self.assertAlmostEqual(signed_volume(mesh), 8.0, places=5)
                top = next(p for p, m in zip(mesh.polygons, materials) if m == max_splines.CAP_END_ID)
                self.assertAlmostEqual(top.center.z, amount)
                self.assertAlmostEqual(top.normal.z, math.copysign(1.0, amount))

    def test_extrude_without_caps_or_smoothing(self):
        settings = max_splines.extrude_settings({0: 1.0, 1: 2, 2: 0, 3: 0, 9: 0})
        vertices, faces, _, smoothing = max_splines.sweep_mesh(self._polylines(SQUARE), settings)
        self.assertEqual(len(vertices), 12)
        self.assertEqual(len(faces), 8)
        self.assertEqual(set(smoothing), {0})

    def test_open_spline_extrudes_to_a_ribbon(self):
        settings = max_splines.extrude_settings({0: 1.0})
        vertices, faces, _, _ = max_splines.sweep_mesh(self._polylines(SQUARE[:3], closed=False), settings)
        self.assertEqual((len(vertices), len(faces)), (6, 2))

    def test_hole_caps_and_faces_inward(self):
        outer = [(-2, -2, 0), (2, -2, 0), (2, 2, 0), (-2, 2, 0)]
        inner = [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)]
        settings = max_splines.extrude_settings({0: 1.0})
        result = max_splines.sweep_mesh(self._polylines(outer, inner), settings)
        mesh = build_mesh(result)
        self.assertEqual(boundary_edges(mesh), 0)
        self.assertAlmostEqual(signed_volume(mesh), 16.0 - 4.0, places=5)
        caps = [p for p, m in zip(mesh.polygons, result[2]) if m != max_splines.SIDE_ID]
        self.assertTrue(all(len(p.vertices) == 3 for p in caps))
        self.assertAlmostEqual(sum(p.area for p in caps), 2 * 12.0, places=5)

    def test_text_like_outlines_are_capped_one_by_one(self):
        # Three letters, the middle one with a hole, as in the text of issue 15.
        outlines = [square(0, 0, 4), square(6, 0, 4), square(7, 1, 2), square(12, 0, 4)]
        result = max_splines.sweep_mesh(self._polylines(*outlines), max_splines.extrude_settings({0: 1.0}))
        mesh = build_mesh(result)
        self.assertEqual(boundary_edges(mesh), 0)
        self.assertAlmostEqual(signed_volume(mesh), 44.0, places=5)
        caps = [p for p, m in zip(mesh.polygons, result[2]) if m != max_splines.SIDE_ID]
        self.assertAlmostEqual(sum(p.area for p in caps), 2 * 44.0, places=5)

    def test_bevel_levels_and_outlines(self):
        values = {0: 1, 1: 1, 2: 0, 3: 0, 4: 1, 5: 0, 6: 0, 7: 0, 8: 1.0,
                  9: -0.1, 10: 0.1, 11: 0.1, 12: 1, 13: 1.0, 14: 0.0, 15: 1, 16: 0.1, 17: -0.1}
        settings = max_splines.bevel_settings(values)
        np.testing.assert_allclose(settings['levels'], [(0.0, -0.1), (0.1, 0.0), (1.1, 0.0), (1.2, -0.1)])
        outer = [(-2, -2, 0), (2, -2, 0), (2, 2, 0), (-2, 2, 0)]
        inner = [(-1, -1, 0), (1, -1, 0), (1, 1, 0), (-1, 1, 0)]
        result = max_splines.sweep_mesh(self._polylines(outer, inner), settings)
        vertices = result[0]
        # Outlines grow the filled region: the outer square shrinks to 3.8
        # at the base, the hole grows to 2.2.
        base = vertices[np.isclose(vertices[:, 2], 0.0)]
        self.assertAlmostEqual(base[:, 0].max(), 1.9)
        self.assertAlmostEqual(np.abs(base[:, 0]).min(), 1.1)
        middle = vertices[np.isclose(vertices[:, 2], 0.1)]
        self.assertAlmostEqual(middle[:, 0].max(), 2.0)
        mesh = build_mesh(result)
        self.assertEqual(boundary_edges(mesh), 0)
        self.assertGreater(signed_volume(mesh), 0.0)
        # Without Smooth Across Levels each level gets its own groups.
        side_groups = {g for g, m in zip(result[3], result[2]) if m == max_splines.SIDE_ID}
        self.assertEqual(side_groups, {1, 2, 8, 16})
        self.assertIsNone(max_splines.bevel_settings({**values, 10: 0.0, 13: 0.0, 16: 0.0}))


class FillTests(unittest.TestCase):
    def _fill(self, *splines):
        curves = [([(Vector(point), Vector(point), Vector(point), True) for point in points], closed)
                  for points, closed in splines]
        return max_splines.fill_mesh(max_splines.sample_splines(curves, 6, True))

    def test_a_closed_spline_becomes_one_face_up_whichever_way_it_runs(self):
        for points in (SQUARE, SQUARE[::-1]):
            vertices, faces, materials, smoothing = self._fill((points, True))
            self.assertEqual((len(vertices), [len(face) for face in faces]), (4, [4]))
            self.assertEqual((materials, smoothing), ([0], [0]))
            mesh = build_mesh((vertices, faces))
            self.assertAlmostEqual(mesh.polygons[0].normal.z, 1.0)

    def test_a_spline_inside_another_is_a_hole(self):
        mesh = build_mesh(self._fill((SQUARE, True), (INNER_SQUARE, True)))
        self.assertEqual(len(mesh.vertices), 8)
        self.assertAlmostEqual(sum(polygon.area for polygon in mesh.polygons), 3.0, places=5)
        self.assertTrue(all(polygon.normal.z > 0.99 for polygon in mesh.polygons))
        self.assertEqual(boundary_edges(mesh), 8)

    def _areas(self, *outlines):
        """{corner count: area} of the faces that fill closed outlines; all look up."""
        mesh = build_mesh(self._fill(*((points, True) for points in outlines)))
        self.assertTrue(all(polygon.normal.z > 0.99 for polygon in mesh.polygons))
        areas = {}
        for polygon in mesh.polygons:
            areas[len(polygon.vertices)] = areas.get(len(polygon.vertices), 0.0) + polygon.area
        return {corners: round(area, 4) for corners, area in areas.items()}

    def test_a_hole_does_not_join_separate_splines(self):
        # Splines without a hole stay one face each.
        ring = [square(0, 0, 4), square(1, 1, 2)]
        for beside in ([square(6, 0, 4)], [square(0, 6, 4)], [square(6, 0, 4), square(-6, 0, 4)]):
            for outlines in (ring + beside, beside + ring[::-1]):
                self.assertEqual(self._areas(*outlines), {3: 12.0, 4: 16.0 * len(beside)})

    def test_each_hole_belongs_to_the_spline_around_it(self):
        outlines = [square(0.5, 0.5, 1), square(0, 0, 4), square(7, 1, 2), square(2.5, 2.5, 1), square(6, 0, 4)]
        self.assertEqual(self._areas(*outlines), {3: 14.0 + 12.0})

    def test_a_spline_inside_a_hole_is_filled_again(self):
        outlines = [square(0, 0, 10), square(1, 1, 8), square(2, 2, 6), square(3, 3, 2), square(20, 0, 1)]
        self.assertEqual(self._areas(*outlines), {3: 36.0 + 32.0, 4: 1.0})

    def test_crossing_splines_that_start_inside_each_other_are_filled(self):
        first, second = square(0, 0, 4), square(2, 2, 4)
        faces = self._fill((first[2:] + first[:2], True), (second, True), (square(9, 0, 1), True))[1]
        self.assertGreater(len(faces), 1)
        self.assertIn(tuple(range(8, 12)), faces)

    def test_open_splines_are_left_out(self):
        vertices, faces = self._fill((SQUARE, True), (CUP_XY, False))[:2]
        self.assertEqual((len(vertices), len(faces)), (4, 1))
        with self.assertRaisesRegex(ValueError, "no closed spline"):
            self._fill((CUP_XY, False))

    def test_an_upright_spline_is_refused(self):
        upright = [(x, 0.0, y) for x, y, _ in SQUARE]
        with self.assertRaisesRegex(ValueError, "upright"):
            self._fill((upright, True))


class SplineStackTests(unittest.TestCase):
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

    def _shell(self, modifiers, base, context_matrix=None, local=None):
        rows = (context_matrix if context_matrix is not None else np.eye(4))[:3, :].T.ravel()
        local = local or {}
        mod_apps = [Node(0x2500, [Node(0x2510, data=tuple(float(v) for v in rows)), *local.get(index, ())])
                    for index in range(len(modifiers))]
        shell = Node(0x2032, mod_apps, refs=[*modifiers, base])
        node = Node(0x01, [Node(0x0962, data="Glass")])
        settings = ("scene.max", {"UV", "MATERIAL", "SHAPE"}, False, None)
        with ExitStack() as patches:
            stub_chunks(patches)
            patches.enter_context(patch.object(import_max, "adjust_material", return_value=None))
            return import_max.create_shell(bpy.context, settings, node, shell, None, None)

    def test_lathe_turns_a_line_into_a_mesh(self):
        lathe = Node(0xB0, guid=max_splines.LATHE,
                     refs=[Node(0x2005, matrix=AXIS_Y), legacy_block(lathe_values(segments=8))])
        created = self._shell([lathe], shape_object([spline_chunk(corner_polygon(CUP_XY), False)], guid=0x1040))
        self.assertEqual(len(created), 1)
        obj = created[0]
        self.assertEqual(obj.type, 'MESH')
        self.assertEqual(obj.name, "Glass")
        self.assertEqual((len(obj.data.vertices), len(obj.data.polygons)), (17, 16))
        self.assertEqual(import_max.face_sources[obj.data.as_pointer()][0], 16)

    def test_lathe_axis_is_read_in_modifier_context(self):
        # The ModContext moves the shape +3 in X before the axis sees it, so
        # the axis runs through object x = -3 and the profile sits 3 to 4 from it.
        lathe = Node(0xB0, guid=max_splines.LATHE,
                     refs=[Node(0x2005, matrix=AXIS_Y), legacy_block(lathe_values(segments=8))])
        obj = self._shell([lathe], shape_object([spline_chunk(corner_polygon(CUP_XY), False)]),
                          translation(3, 0, 0))[0]
        xs = [vertex.co.x for vertex in obj.data.vertices]
        self.assertEqual(len(xs), 3 * 8)
        self.assertAlmostEqual(min(xs), -7.0, places=5)
        self.assertAlmostEqual(max(xs), 1.0, places=5)

    def test_modifiers_above_an_extrude_are_evaluated(self):
        extrude = Node(0xA0, guid=max_splines.EXTRUDE, refs=[legacy_block({0: 2.0})])
        xform = Node(0x22, guid=max_modifiers.XFORM, refs=[Node(0x18, matrix=translation(0, 0, 4))])
        with patch.object(import_max, "note") as note:
            obj = self._shell([xform, extrude], shape_object([spline_chunk(corner_polygon(SQUARE), True)]))[0]
        note.assert_not_called()
        zs = sorted({round(vertex.co.z, 5) for vertex in obj.data.vertices})
        self.assertEqual(zs, [4.0, 6.0])

    def test_edit_mesh_above_a_generated_mesh_is_not_applied(self):
        extrude = Node(0xA0, guid=max_splines.EXTRUDE, refs=[legacy_block({0: 2.0})])
        edit_mesh = Node(0x50, guid=import_max.EDIT_MESH_MODIFIER)
        with ExitStack() as patches:
            stub_chunks(patches)
            stack = [edit_mesh, extrude]
            obj = self._shell(stack, shape_object([spline_chunk(corner_polygon(SQUARE), True)]))[0]
            used = evaluate_stack(obj, stack, [Node(0x2500), Node(0x2500)], True, "Glass", 1)
        self.assertEqual(used, {1})

    def test_lathe_over_edit_spline_uses_its_saved_shape(self):
        # The base is a closed square; Edit Spline turned it into the cup
        # profile, which only its local data holds.
        lathe = Node(0xB0, guid=max_splines.LATHE,
                     refs=[Node(0x2005, matrix=AXIS_Y), legacy_block(lathe_values(segments=8))])
        edit_spline = Node(0x60, guid=import_max.EDIT_SPLINE)
        profile = edit_spline_data([spline_chunk(corner_polygon(CUP_XY), False)])
        with patch.object(import_max, "note") as note:
            created = self._shell([lathe, edit_spline],
                                  shape_object([spline_chunk(corner_polygon(SQUARE), True)], guid=0x1040),
                                  local={1: [profile]})
        note.assert_not_called()
        self.assertEqual([obj.type for obj in created], ['MESH'])
        self.assertEqual((len(created[0].data.vertices), len(created[0].data.polygons)), (17, 16))

    def test_edit_spline_without_a_saved_shape_keeps_the_curve(self):
        lathe = Node(0xB0, guid=max_splines.LATHE,
                     refs=[Node(0x2005, matrix=AXIS_Y), legacy_block(lathe_values(segments=8))])
        edit_spline = Node(0x60, guid=import_max.EDIT_SPLINE)
        with patch.object(import_max, "note") as note:
            created = self._shell([lathe, edit_spline],
                                  shape_object([spline_chunk(corner_polygon(CUP_XY), False)]))
        self.assertEqual([obj.type for obj in created], ['CURVE'])
        self.assertIn("not applied: Edit Spline saved no shape",
                      " ".join(str(call) for call in note.call_args_list))

    def test_generator_may_sit_on_edit_splines_only(self):
        shape = shape_object([spline_chunk(corner_polygon(CUP_XY), False)])
        lathe = Node(0xB0, guid=max_splines.LATHE)
        edit_spline = Node(0x60, guid=import_max.EDIT_SPLINE)
        xform = Node(0x22, guid=max_modifiers.XFORM)
        with ExitStack() as patches:
            stub_chunks(patches)
            self.assertEqual(import_max.spline_generator([lathe, edit_spline], shape), 0)
            self.assertEqual(import_max.spline_generator([xform, lathe, edit_spline, edit_spline], shape), 1)
            self.assertIsNone(import_max.spline_generator([lathe, xform, edit_spline], shape))
            self.assertIsNone(import_max.spline_generator([edit_spline], shape))

    def _rectangle(self):
        return shape_object([spline_chunk(corner_polygon(SQUARE), True)], guid=max_scene_objects.RECTANGLE)

    def _solid(self, inner=0.0, outer=3.0):
        return Node(0xBF, guid=max_modifiers.SHELL, refs=[pb2_block({0: inner, 1: outer})])

    def _uvw_map(self, map_type=0):
        """A UVW Map whose 2 x 2 gizmo is centered on SQUARE."""
        return Node(0xF7, guid=import_max.UVW_MAP_MODIFIER, refs=[
            Node(0x2005, matrix=translation(1, 1, 0)),
            legacy_block({0: map_type, 1: 1.0, 2: 1.0, 3: 1.0, 4: 0, 5: 0, 6: 0, 7: 0, 8: 0,
                          9: 2.0, 10: 2.0, 11: 2.0, 12: 2})])

    def _heights(self, obj):
        """The z range of obj with its Blender modifiers applied."""
        evaluated = obj.evaluated_get(bpy.context.evaluated_depsgraph_get())
        zs = [vertex.co.z for vertex in evaluated.data.vertices]
        return round(min(zs), 5), round(max(zs), 5)

    def test_shell_on_a_rectangle_is_a_box_that_rises_from_it(self):
        with patch.object(import_max, "note") as note:
            created = self._shell([self._solid()], self._rectangle())
        note.assert_not_called()
        self.assertEqual([obj.type for obj in created], ['MESH'])
        self.assertEqual((len(created[0].data.vertices), len(created[0].data.polygons)), (4, 1))
        self.assertEqual([modifier.type for modifier in created[0].modifiers], ['SOLIDIFY'])
        self.assertEqual(self._heights(created[0]), (0.0, 3.0))

    def test_edit_poly_without_edits_on_a_rectangle_is_a_face(self):
        with patch.object(import_max, "note") as note:
            created = self._shell([Node(0x30, guid=ep.EDIT_POLY)], self._rectangle(),
                                  local={0: [local_data([], (4, 4, 1))]})
        note.assert_not_called()
        self.assertEqual([obj.type for obj in created], ['MESH'])
        self.assertEqual((len(created[0].data.vertices), len(created[0].data.polygons)), (4, 1))

    def test_uvw_map_on_a_rectangle_is_a_mapped_face(self):
        with patch.object(import_max, "note") as note:
            created = self._shell([self._uvw_map()], self._rectangle())
        note.assert_not_called()
        self.assertEqual([obj.type for obj in created], ['MESH'])
        mesh = created[0].data
        self.assertEqual((len(mesh.vertices), len(mesh.polygons)), (4, 1))
        self.assertEqual(sorted(tuple(round(c, 5) + 0.0 for c in loop.uv) for loop in mesh.uv_layers[0].data),
                         [(0.0, 0.0), (0.0, 1.0), (1.0, 0.0), (1.0, 1.0)])

    def test_an_unsupported_uvw_map_still_fills_the_shape_and_is_reported(self):
        with patch.object(import_max, "note") as note:
            created = self._shell([self._uvw_map(map_type=2)], self._rectangle())
        self.assertEqual([obj.type for obj in created], ['MESH'])
        note.assert_called_once_with("Modifier", "not applied: 'Stub'")

    def test_uvw_map_that_leaves_a_curve_is_reported(self):
        # An open line has nothing to fill, so there are no faces to map.
        with patch.object(import_max, "note") as note:
            created = self._shell([self._uvw_map()], shape_object([spline_chunk(corner_polygon(CUP_XY), False)]))
        self.assertEqual([obj.type for obj in created], ['CURVE'])
        self.assertIn("not applied: 'Stub'", [call.args[1] for call in note.call_args_list])

    def test_shell_above_a_uvw_map_on_a_shape(self):
        with patch.object(import_max, "note") as note:
            obj = self._shell([self._solid(), self._uvw_map()], self._rectangle())[0]
        note.assert_not_called()
        self.assertEqual(len(obj.data.uv_layers), 1)
        self.assertEqual(self._heights(obj), (0.0, 3.0))

    def test_shell_follows_an_edit_poly_on_a_shape(self):
        with patch.object(import_max, "note") as note:
            obj = self._shell([self._solid(), Node(0x30, guid=ep.EDIT_POLY)], self._rectangle(),
                              local={1: [local_data([], (4, 4, 1))]})[0]
        note.assert_not_called()
        self.assertEqual(self._heights(obj), (0.0, 3.0))

    def test_edit_poly_with_edits_leaves_the_plain_face_and_is_reported(self):
        # Which vertex of the filled shape is MAX's first is not known.
        offsets = np.zeros((4, 3))
        offsets[0, 2] = 1.0
        with patch.object(import_max, "note") as note:
            obj = self._shell([Node(0x30, guid=ep.EDIT_POLY)], self._rectangle(),
                              local={0: [local_data([transform(offsets)], (4, 4, 1))]})[0]
        self.assertEqual(obj.type, 'MESH')
        self.assertEqual(self._heights(obj), (0.0, 0.0))
        self.assertIn("not applied: 'Stub'", " ".join(str(call.args[1]) for call in note.call_args_list))

    def test_shell_over_edit_spline_fills_its_saved_shape(self):
        triangle = edit_spline_data([spline_chunk(corner_polygon(SQUARE[:3]), True)])
        with patch.object(import_max, "note") as note:
            obj = self._shell([self._solid(), Node(0x60, guid=import_max.EDIT_SPLINE)], self._rectangle(),
                              local={1: [triangle]})[0]
        note.assert_not_called()
        self.assertEqual((len(obj.data.vertices), len(obj.data.polygons)), (3, 1))
        self.assertEqual(self._heights(obj), (0.0, 3.0))

    def test_shell_on_an_open_line_keeps_the_curve(self):
        with patch.object(import_max, "note") as note:
            created = self._shell([self._solid()], shape_object([spline_chunk(corner_polygon(CUP_XY), False)]))
        self.assertEqual([obj.type for obj in created], ['CURVE'])
        reported = " ".join(str(call.args[1]) for call in note.call_args_list)
        self.assertIn("not turned into a mesh: no closed spline to fill", reported)
        self.assertIn("not applied: 'Stub'", reported)

    def test_a_shape_shown_as_a_tube_in_the_viewport_is_not_filled(self):
        # Edit Poly then saves the element counts of the tube, not of a face.
        for shown, kind in ((0, 'MESH'), (1, 'CURVE')):
            shape = self._rectangle()
            shape.refs = [legacy_block({0: 1.0, 1: 12, 2: 0.0, 6: 0, 7: 0, 8: shown, 9: 0, 10: 1})]
            with patch.object(import_max, "note") as note:
                created = self._shell([self._solid()], shape)
            self.assertEqual([obj.type for obj in created], [kind])
            reported = " ".join(str(call.args[1]) for call in note.call_args_list)
            self.assertEqual("Enable In Viewport" in reported, bool(shown))

    def test_open_splines_beside_a_filled_one_are_reported(self):
        shape = shape_object([spline_chunk(corner_polygon(SQUARE), True),
                              spline_chunk(corner_polygon(CUP_XY), False)])
        with patch.object(import_max, "note") as note:
            obj = self._shell([self._solid()], shape)[0]
        self.assertEqual(len(obj.data.polygons), 1)
        note.assert_called_once_with("Shape", "1 open spline(s) left out of the filled mesh")

    def test_only_a_mesh_modifier_right_above_the_shape_fills_it(self):
        shape, solid = self._rectangle(), self._solid()
        edit_poly = Node(0x30, guid=ep.EDIT_POLY)
        edit_spline = Node(0x60, guid=import_max.EDIT_SPLINE)
        xform = Node(0x22, guid=max_modifiers.XFORM)
        lathe = Node(0xB0, guid=max_splines.LATHE)
        with ExitStack() as patches:
            stub_chunks(patches)
            self.assertEqual(import_max.shape_filler([solid, edit_poly], shape), 1)
            self.assertEqual(import_max.shape_filler([xform, solid, edit_spline], shape), 1)
            self.assertEqual(import_max.shape_filler([solid, self._uvw_map()], shape), 1)
            self.assertIsNone(import_max.shape_filler([solid, xform], shape))
            self.assertIsNone(import_max.shape_filler([solid, lathe], shape))
            self.assertIsNone(import_max.shape_filler([solid], Node(0x10, super_id=0x10)))
            with patch.object(import_max, "is_render_spline", return_value=True):
                self.assertIsNone(import_max.shape_filler([solid], shape))

    def test_unreadable_lathe_keeps_the_shape(self):
        lathe = Node(0xB0, guid=max_splines.LATHE, refs=[Node(0x2005, matrix=AXIS_Y), legacy_block({1: 1})])
        with patch.object(import_max, "note") as note:
            created = self._shell([lathe], shape_object([spline_chunk(corner_polygon(CUP), False)]))
        self.assertEqual([obj.type for obj in created], ['CURVE'])
        self.assertIn("not applied: unsupported parameters", " ".join(str(call) for call in note.call_args_list))


def poly_record(corners, group):
    """An Editable Poly face record: corners, flags, material ID, smoothing group."""
    return (struct.pack("<I", len(corners)) + struct.pack("<%dI" % len(corners), *corners)
            + struct.pack("<HHI", 0x18, 0, group))


class CubeImportCase(unittest.TestCase):
    """Imports a cube, optionally below a modifier stack."""

    CUBE = ((0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5))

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
    unittest.main(argv=[sys.argv[0]])
