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

    def test_shell_amounts(self):
        self.assertEqual(max_modifiers.shell_settings(raw_params({0: 0.0, 1: 0.5})), {'inner': 0.0, 'outer': 0.5})
        self.assertIsNone(max_modifiers.shell_settings(raw_params({0: -1.0})))

    def test_paramblock2_values_follow_record_types(self):
        angle = Node(0x000A, data=struct.pack("<HI", 1, 5) + bytes(5) + f32(0.5))
        values = max_modifiers.paramblock2_values(Node(0x0082, [angle, *pb2_block({2: 7}).children]))
        self.assertAlmostEqual(values[1], 0.5)
        self.assertEqual(values[2], 7)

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


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], exit=False)
