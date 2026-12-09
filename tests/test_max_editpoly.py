# SPDX-License-Identifier: GPL-3.0-or-later

"""Edit Poly modifier: saved operation history and its replay.

Run with:
    blender --background --factory-startup --python tests/test_max_editpoly.py
"""

from __future__ import annotations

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

from source import import_max, max_editpoly as ep  # noqa: E402
from source.import_max import Mesh3d, create_shape, evaluate_stack  # noqa: E402


class Node:
    """Chunk stand-in: ordered children, raw bytes, and a class ID."""

    def __init__(self, types, children=(), data=b"", guid=None, refs=None):
        self.types = types
        self.children = list(children)
        self.data = data
        self.guid = types if guid is None else guid
        self.super_id = 0
        self.refs = list(refs or ())

    def get_first(self, types):
        return next((child for child in self.children if child.types == types), None)


def u32(value):
    return struct.pack("<I", value)


def bits(flags, word=4):
    """A BitArray chunk; ``word`` pads the bits to 32- or 64-bit words."""
    data = bytearray(-(-len(flags) // (8 * word)) * word)
    for index, flag in enumerate(flags):
        if flag:
            data[index // 8] |= 1 << (index % 8)
    return Node(ep.BIT_ARRAY, data=u32(len(flags)) + bytes(data))


def operation(op_id, selection=None, params=None, local=None):
    record = [Node(ep.SETTINGS_SELECTION, [bits(selection)] if selection is not None else [])]
    for index, value in (params or {}).items():
        packed = struct.pack("<i", value) if isinstance(value, int) else struct.pack("<f", value)
        record.append(Node(ep.SETTINGS_VALUE, data=u32(index) + packed))
    chunks = [Node(ep.OP_ID, data=u32(op_id)), Node(ep.OP_SETTINGS, [Node(ep.SETTINGS_RECORD, record)])]
    if local is not None:
        chunks.append(Node(ep.OP_LOCAL, local))
    return chunks


def transform(offsets, name="Strip"):
    offsets = np.asarray(offsets, dtype="<f4")
    return operation(ep.OP_TRANSFORM, params={14: 0, 71: 0}, local=[
        Node(ep.TRANSFORM_COUNT, data=u32(len(offsets))),
        Node(ep.TRANSFORM_OFFSETS, data=offsets.tobytes()),
        Node(ep.TRANSFORM_NODE, data=name.encode("utf-16-le")),
    ])


def local_data(operations, counts, pending=None):
    children = [chunk for op in operations for chunk in op]
    for types, count in zip((ep.VERTEX_SELECTION, ep.EDGE_SELECTION, ep.FACE_SELECTION), counts):
        children.append(Node(types, [bits([False] * count)]))
    if pending is not None:
        children += [Node(ep.PENDING_ID, data=u32(pending[0])), Node(ep.PENDING_LOCAL, pending[1])]
    return Node(ep.LOCAL_DATA, children)


def strip_state():
    """Three quads in a row: 8 vertices, 10 edges, 3 faces."""
    positions = [(x, y, 0.0) for x in range(4) for y in (0, 1)]
    faces = [(2 * i, 2 * i + 2, 2 * i + 3, 2 * i + 1) for i in range(3)]
    corners = [np.arange(4 * i, 4 * i + 4) for i in range(3)]
    return ep.PolyState(positions, faces, corners, [0, 0, 0], [1, 1, 1])


def no_slot(material_id):
    return None


class BitArrayTests(unittest.TestCase):
    def test_bits_are_read_lsb_first_for_any_word_size(self):
        flags = [False, True, False, False, True] + [False] * 30 + [True]
        for word in (4, 8):
            self.assertEqual(ep.bit_array(bits(flags, word)).tolist(), flags)

    def test_truncated_payload_is_rejected(self):
        self.assertIsNone(ep.bit_array(Node(ep.BIT_ARRAY, data=u32(40) + bytes(4))))


class HistoryTests(unittest.TestCase):
    def test_reads_operations_counts_and_pending_operation(self):
        local = local_data(
            [operation(ep.OP_DELETE_FACE, [True, False, False], {ep.PARAM_DELETE_ISOLATED: 1}),
             transform(np.zeros((6, 3)))],
            (6, 7, 2), pending=(ep.OP_TRANSFORM, []))
        history = ep.read_history(local)
        self.assertEqual([op.id for op in history['operations']], [ep.OP_DELETE_FACE, ep.OP_TRANSFORM])
        self.assertEqual(history['operations'][0].selection.tolist(), [True, False, False])
        self.assertEqual(history['operations'][0].int_param(ep.PARAM_DELETE_ISOLATED), 1)
        self.assertEqual(history['counts'], (6, 7, 2))
        self.assertEqual(history['pending'], (ep.OP_TRANSFORM, False))

    def test_settings_value_must_be_eight_bytes(self):
        local = Node(ep.LOCAL_DATA, [
            Node(ep.OP_ID, data=u32(ep.OP_SET_MATERIAL)),
            Node(ep.OP_SETTINGS, [Node(ep.SETTINGS_RECORD, [Node(ep.SETTINGS_VALUE, data=bytes(6))])]),
        ])
        with self.assertRaises(ValueError):
            ep.read_history(local)

    def test_transform_record_is_chosen_by_node_name(self):
        local = Node(ep.OP_LOCAL, transform([(1, 0, 0)], "A")[2].children + transform([(2, 0, 0)], "B")[2].children)
        self.assertEqual(ep.transform_offsets(local, "B").tolist(), [[2, 0, 0]])
        self.assertIsNone(ep.transform_offsets(local, "C"))
        single = transform([(3, 0, 0)], "Old name")[2]
        self.assertEqual(ep.transform_offsets(single, "New name").tolist(), [[3, 0, 0]])

    def test_transform_length_must_match_its_count(self):
        local = Node(ep.OP_LOCAL, [
            Node(ep.TRANSFORM_COUNT, data=u32(2)),
            Node(ep.TRANSFORM_OFFSETS, data=bytes(12)),
            Node(ep.TRANSFORM_NODE, data="A".encode("utf-16-le")),
        ])
        with self.assertRaises(ValueError):
            ep.transform_offsets(local, "A")


class ReplayTests(unittest.TestCase):
    def _replay(self, operations, counts, state=None, slot=no_slot):
        state = strip_state() if state is None else state
        history = ep.read_history(local_data(operations, counts))
        return state, ep.replay(state, history, "Strip", slot)

    def test_transform_adds_offsets(self):
        offsets = np.zeros((8, 3))
        offsets[7] = (0, 0, 2)
        state, reason = self._replay([transform(offsets)], (8, 10, 3))
        self.assertIsNone(reason)
        self.assertEqual(state.positions[7].tolist(), [3, 1, 2])
        self.assertFalse(state.topology_changed)

    def test_transform_must_cover_every_vertex(self):
        state, reason = self._replay([transform(np.zeros((5, 3)))], (8, 10, 3))
        self.assertIn("5 vertices of 8", reason)

    def test_delete_face_drops_isolated_vertices_and_keeps_order(self):
        state, reason = self._replay(
            [operation(ep.OP_DELETE_FACE, [True, False, False], {ep.PARAM_DELETE_ISOLATED: 1})], (6, 7, 2))
        self.assertIsNone(reason)
        self.assertEqual([face.tolist() for face in state.faces], [[0, 2, 3, 1], [2, 4, 5, 3]])
        self.assertEqual(state.positions[0].tolist(), [1, 0, 0])
        self.assertEqual([corner.tolist() for corner in state.corners], [[4, 5, 6, 7], [8, 9, 10, 11]])

    def test_delete_face_can_keep_isolated_vertices(self):
        state, reason = self._replay(
            [operation(ep.OP_DELETE_FACE, [True, False, False], {ep.PARAM_DELETE_ISOLATED: 0})], (8, 7, 2))
        self.assertIsNone(reason)
        self.assertEqual(state.vertex_count, 8)

    def test_delete_vertex_removes_its_faces(self):
        selection = [False] * 8
        selection[7] = True
        state, reason = self._replay(
            [operation(ep.OP_DELETE_VERTEX, selection, {ep.PARAM_DELETE_ISOLATED: 1})], (5, 7, 2))
        # The last quad goes; vertex 6 only belonged to it and is isolated.
        self.assertEqual(reason, "result has 6 vertices, 7 edges, 2 faces; MAX saved 5, 7, 2")
        state, reason = self._replay(
            [operation(ep.OP_DELETE_VERTEX, selection, {ep.PARAM_DELETE_ISOLATED: 1})], (6, 7, 2))
        self.assertIsNone(reason)
        self.assertEqual(state.face_count, 2)

    def test_set_material_and_smoothing_on_selected_faces(self):
        state, reason = self._replay([
            operation(ep.OP_SET_MATERIAL, [False, True, False], {ep.PARAM_MATERIAL: 2}),
            operation(ep.OP_SET_SMOOTHING, [False, False, True],
                      {ep.PARAM_SMOOTHING_SET: 4, ep.PARAM_SMOOTHING_CLEAR: -1}),
        ], (8, 10, 3), slot=lambda material_id: material_id + 10)
        self.assertIsNone(reason)
        self.assertEqual(state.materials.tolist(), [0, 12, 0])
        self.assertEqual(state.smoothing.tolist(), [1, 1, 4])

    def test_material_without_a_slot_stops_the_replay(self):
        state, reason = self._replay(
            [operation(ep.OP_SET_MATERIAL, [True, True, True], {ep.PARAM_MATERIAL: 4})], (8, 10, 3))
        self.assertEqual(reason, "no material slot for ID 5")

    def test_empty_selection_is_a_noop_whatever_its_size(self):
        history = ep.read_history(local_data(
            [operation(ep.OP_AUTOSMOOTH, [False] * 20, {55: 0.785}), transform(np.zeros((8, 3)))], (8, 10, 3)))
        self.assertTrue(ep.is_noop(history, "Strip"))
        self.assertIsNone(ep.replay(strip_state(), history, "Strip", no_slot))

    def test_moves_are_checked_on_vertex_counts_only(self):
        # MAX joined the triangles into polygons: its face count differs.
        state, reason = self._replay([transform(np.ones((8, 3)))], (8, 6, 2))
        self.assertIsNone(reason)
        self.assertEqual(state.positions[0].tolist(), [1, 1, 1])
        state, reason = self._replay([transform(np.ones((8, 3)))], (9, 10, 3))
        self.assertEqual(reason, "result has 8 vertices; MAX saved 9")

    def test_unknown_operation_is_reported(self):
        history = ep.read_history(local_data([operation(22, [True] + [False] * 7, {27: 0.1})], (8, 10, 3)))
        self.assertFalse(ep.is_noop(history, "Strip"))
        self.assertEqual(ep.replay(strip_state(), history, "Strip", no_slot), "operations 22 not reproduced")

    def test_clone_faces_is_replayed_only_without_a_selection(self):
        history = ep.read_history(local_data([operation(ep.OP_CLONE_FACES, [False] * 3)], (8, 10, 3)))
        self.assertTrue(ep.is_noop(history, "Strip"))
        self.assertIsNone(ep.replay(strip_state(), history, "Strip", no_slot))
        history = ep.read_history(local_data([operation(ep.OP_CLONE_FACES, [True, False, False])], (12, 14, 4)))
        self.assertFalse(ep.is_noop(history, "Strip"))
        self.assertEqual(ep.replay(strip_state(), history, "Strip", no_slot), "cloning 1 selected faces")

    def test_flip_face_reverses_winding_and_corners(self):
        state, reason = self._replay([operation(ep.OP_FLIP_FACE, [False, True, False])], (8, 10, 3))
        self.assertIsNone(reason)
        self.assertEqual(state.faces[1].tolist(), [2, 3, 5, 4])
        self.assertEqual(state.corners[1].tolist(), [4, 7, 6, 5])
        self.assertEqual(state.faces[0].tolist(), [0, 2, 3, 1])
        self.assertTrue(state.topology_changed)

    def test_flip_element_flips_every_connected_face(self):
        positions = [(x, y, 0.0) for x in range(4) for y in (0, 1)] + [(9, 0, 0), (9, 1, 0), (10, 0, 0)]
        faces = [(2 * i, 2 * i + 2, 2 * i + 3, 2 * i + 1) for i in range(3)] + [(8, 10, 9)]
        corners = [np.arange(4 * i, 4 * i + 4) for i in range(3)] + [np.arange(12, 15)]
        state = ep.PolyState(positions, faces, corners, [0] * 4, [1] * 4)
        state, reason = self._replay(
            [operation(ep.OP_FLIP_ELEMENT, [True, False, False, False])], (11, 13, 4), state)
        self.assertIsNone(reason)
        self.assertEqual([face.tolist() for face in state.faces],
                         [[0, 1, 3, 2], [2, 3, 5, 4], [4, 5, 7, 6], [8, 10, 9]])

    def test_connect_vertex_splits_the_shared_face(self):
        state = ep.PolyState([(0, 0, 0), (1, 0, 0), (2, 0, 0), (2, 1, 0), (1, 1, 0), (0, 1, 0)],
                             [(0, 1, 2, 3, 4, 5)], [np.arange(6)], [3], [2])
        selection = [False, True, False, False, True, False]
        state, reason = self._replay([operation(ep.OP_CONNECT_VERTEX, selection)], (6, 7, 2), state)
        self.assertIsNone(reason)
        self.assertEqual([face.tolist() for face in state.faces], [[1, 2, 3, 4], [4, 5, 0, 1]])
        self.assertEqual([corner.tolist() for corner in state.corners], [[1, 2, 3, 4], [4, 5, 0, 1]])
        self.assertEqual(state.materials.tolist(), [3, 3])
        self.assertEqual(state.smoothing.tolist(), [2, 2])
        self.assertFalse(state.face_order_known)

    def test_connect_vertex_on_an_edge_changes_nothing(self):
        selection = [False] * 8
        selection[2] = selection[3] = True
        state, reason = self._replay([operation(ep.OP_CONNECT_VERTEX, selection)], (8, 10, 3))
        self.assertIsNone(reason)
        self.assertFalse(state.topology_changed)
        self.assertTrue(state.face_order_known)

    def test_faces_cannot_be_selected_after_a_connect(self):
        selection = [False] * 8
        selection[0] = selection[3] = True
        state, reason = self._replay([
            operation(ep.OP_CONNECT_VERTEX, selection),
            operation(ep.OP_SET_MATERIAL, [True, False, False, False], {ep.PARAM_MATERIAL: 0}),
        ], (8, 11, 4), slot=lambda material_id: 0)
        self.assertEqual(reason, "operation 70 selects faces whose order is not known")

    def test_connect_with_three_vertices_in_a_face_is_not_replayed(self):
        selection = [True, False, True, True, False, False, False, False]
        state, reason = self._replay([operation(ep.OP_CONNECT_VERTEX, selection)], (8, 11, 4))
        self.assertEqual(reason, "connecting 3 vertices of one face")

    def test_pending_operation_with_data_is_not_replayed(self):
        history = ep.read_history(local_data([], (8, 10, 3), pending=(81, [Node(0x1235, data=u32(8))])))
        self.assertFalse(ep.is_noop(history, "Strip"))
        self.assertIn("uncommitted operation 81", ep.replay(strip_state(), history, "Strip", no_slot))


def strip_mesh():
    mesh = Mesh3d()
    mesh.verts = np.asarray([(x, y, 0.0) for x in range(4) for y in (0, 1)], dtype=np.float32).ravel()
    mesh.faces = [(2 * i, 2 * i + 2, 2 * i + 3, 2 * i + 1) for i in range(3)]
    mesh.smoothing = [1, 1, 1]
    return mesh


class StackTests(unittest.TestCase):
    def setUp(self):
        import_max.face_sources.clear()
        import_max.material_slot_maps.clear()
        import_max.edit_mesh_outputs.clear()

    def tearDown(self):
        self.setUp()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)

    def _object(self):
        node = SimpleNamespace(get_first=lambda chunk_type: None)
        settings = ("scene.max", {"UV"}, False, None)
        return create_shape(bpy.context, settings, node, strip_mesh(), None)[-1]

    def _evaluate(self, obj, local):
        modifier = Node(0x30, guid=ep.EDIT_POLY)
        with ExitStack() as patches:
            for name, function in (
                ("get_guid", lambda chunk: chunk.guid if chunk is not None else 0),
                ("get_references", lambda chunk: chunk.refs if chunk is not None else []),
            ):
                patches.enter_context(patch.object(import_max, name, side_effect=function))
            return evaluate_stack(obj, [modifier], [Node(0x2500, [local])], True, "Strip")

    def test_transform_moves_vertices_in_place(self):
        obj = self._object()
        mesh = obj.data
        offsets = np.zeros((8, 3))
        offsets[:, 2] = 5.0
        self.assertEqual(self._evaluate(obj, local_data([transform(offsets)], (8, 10, 3))), {0})
        self.assertIs(obj.data, mesh)
        self.assertTrue(all(abs(vertex.co.z - 5.0) < 1e-6 for vertex in obj.data.vertices))
        self.assertIn(obj.data.as_pointer(), import_max.edit_mesh_outputs)

    def test_deleted_face_rebuilds_the_mesh_with_its_smoothing(self):
        obj = self._object()
        local = local_data(
            [operation(ep.OP_DELETE_FACE, [False, True, False], {ep.PARAM_DELETE_ISOLATED: 1})], (8, 8, 2))
        self.assertEqual(self._evaluate(obj, local), {0})
        self.assertEqual((len(obj.data.vertices), len(obj.data.polygons)), (8, 2))
        self.assertEqual(import_max.face_sources[obj.data.as_pointer()][0], 2)
        self.assertTrue(all(polygon.use_smooth for polygon in obj.data.polygons))

    def test_moves_over_other_faces_are_applied_but_reordered(self):
        obj = self._object()
        offsets = np.zeros((8, 3))
        offsets[0] = (0, 0, 1)
        local = local_data([transform(offsets)], (8, 6, 2))
        self.assertEqual(import_max.apply_edit_poly(obj, Node(0x2500, [local]), "Strip"), 'REORDERED')
        self.assertEqual(obj.data.vertices[0].co.z, 1.0)

    def test_rebuilt_mesh_keeps_its_name_and_spares_shared_meshes(self):
        obj = self._object()
        name = obj.data.name
        local = local_data([operation(ep.OP_FLIP_FACE, [True, False, False])], (8, 10, 3))
        self.assertEqual(import_max.apply_edit_poly(obj, Node(0x2500, [local]), "Strip"), 'APPLIED')
        self.assertEqual(obj.data.name, name)
        other = bpy.data.objects.new("Instance", obj.data)
        shared = obj.data
        import_max.apply_edit_poly(obj, Node(0x2500, [local]), "Strip")
        self.assertIs(other.data, shared)
        self.assertIsNot(obj.data, shared)

    def test_connected_vertices_rebuild_the_mesh_out_of_order(self):
        obj = self._object()
        selection = [False] * 8
        selection[0] = selection[3] = True
        local = local_data([operation(ep.OP_CONNECT_VERTEX, selection)], (8, 11, 4))
        self.assertEqual(import_max.apply_edit_poly(obj, Node(0x2500, [local]), "Strip"), 'REORDERED')
        self.assertEqual((len(obj.data.vertices), len(obj.data.edges), len(obj.data.polygons)), (8, 11, 4))

    def test_triangulated_face_with_hole_stops_face_operations(self):
        obj = self._object()
        # MAX face 0 became two polygons and face 1 was dropped: the counts
        # match, but polygon 1 is not MAX face 1.
        import_max.face_sources[obj.data.as_pointer()] = (3, np.asarray((0, 0, 2)))
        local = local_data([operation(ep.OP_FLIP_FACE, [False, True, False])], (8, 10, 3))
        self.assertIsNone(import_max.apply_edit_poly(obj, Node(0x2500, [local]), "Strip"))

    def test_unsupported_history_is_left_out(self):
        obj = self._object()
        local = local_data([operation(65, [True, False, False])], (12, 14, 4))
        self.assertEqual(self._evaluate(obj, local), set())
        self.assertEqual(len(obj.data.polygons), 3)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], exit=False)
