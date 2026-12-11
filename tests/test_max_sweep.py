# SPDX-FileCopyrightText: 2026 BlenderMax contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Sweep modifier: settings, section and generated mesh.

Run with:
    blender --background --factory-startup --python tests/test_max_sweep.py
"""

from __future__ import annotations

import math
import struct
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import bpy
import numpy as np

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from source import import_max, max_scene_objects, max_spline_render, max_sweep

sys.path.insert(0, str(REPOSITORY_ROOT / "tests"))
from test_max_modifiers import Node, legacy_block, stub_chunks

# Main ParamBlock2 of the Sweeps in two production scenes: built-in
# Cylinder section, no offset, angle or mirror.
CYLINDER_VALUES = {1: 0, 3: 3, 4: 0, 5: 0, 6: 0, 7: 0.0, 8: 0.0, 9: 0.0, 12: 0, 13: 0,
                   14: 1, 15: 1, 16: 0, 17: -1, 18: 1, 19: 1, 20: 1, 21: 2}

# Two ParamBlock2 records copied from a wine-rack scene (chunk type 0x000E): index 3
# (type 0x13, value 3) and index 7 (float, value 0.0).
RECORD_BUILTIN = bytes.fromhex("03001300000000008200000000004003000000")
RECORD_OFFSET = bytes.fromhex("0700000000000100900000000000c000000000")


def pb2(values, record_type=0x000E):
    records = []
    for index, value in values.items():
        kind, packed = (1, struct.pack("<i", value)) if isinstance(value, int) else (0, struct.pack("<f", value))
        records.append(Node(record_type, data=struct.pack("<HI", index, kind) + bytes(9) + packed))
    return Node(0x0082, records, guid=0x82)


def circle_section(radius, steps=6):
    """A Sweep section shape: render block, Circle parameters, interpolation block."""
    return Node(0x40, guid=max_scene_objects.CIRCLE, super_id=0x40,
                refs=[legacy_block({0: 1.0, 1: 12}), legacy_block({0: radius}),
                      legacy_block({0: steps, 1: 1, 2: 0})])


def sweep_modifier(values, sections):
    refs = {0: pb2(values), **sections}
    modifier = Node(0x810, guid=max_sweep.SWEEP, super_id=0x810)
    modifier.slots = refs
    return modifier


def polyline(points, closed=False):
    points = np.asarray(points, dtype=np.float64)
    return points, np.zeros(len(points), dtype=np.bool_), closed


class SweepSettingsTest(unittest.TestCase):

    def test_records_of_chunk_type_0x0e_are_read(self):
        block = Node(0x0082, [Node(0x000E, data=RECORD_BUILTIN), Node(0x000E, data=RECORD_OFFSET)])
        self.assertEqual(max_sweep.paramblock2_values(block), {3: 3, 7: 0.0})

    def test_builtin_cylinder_names_its_section_slot(self):
        settings = max_sweep.sweep_settings(CYLINDER_VALUES)
        self.assertEqual(settings['section_slot'], 5)
        self.assertEqual(settings['section'], "Cylinder")

    def test_custom_section_is_refused(self):
        with self.assertRaisesRegex(ValueError, "custom section"):
            max_sweep.sweep_settings({**CYLINDER_VALUES, 1: 1})

    def test_other_builtin_sections_are_refused(self):
        with self.assertRaisesRegex(ValueError, "built-in Angle section"):
            max_sweep.sweep_settings({**CYLINDER_VALUES, 3: 0})

    def test_offset_angle_and_mirror_are_refused(self):
        for index, value in ((5, 1), (6, 1), (7, 0.5), (8, -0.5), (9, 0.3)):
            with self.subTest(index=index), self.assertRaisesRegex(ValueError, "offset, angle or mirror"):
                max_sweep.sweep_settings({**CYLINDER_VALUES, index: value})

    def test_missing_section_choice_is_refused(self):
        values = dict(CYLINDER_VALUES)
        del values[3]
        with self.assertRaisesRegex(ValueError, "section"):
            max_sweep.sweep_settings(values)

    def test_section_interpolation(self):
        self.assertEqual(max_sweep.section_interpolation({0: 1, 1: 1, 2: 0}), (1, True))
        self.assertEqual(max_sweep.section_interpolation({0: 6, 1: 0, 2: 0}), (6, False))
        self.assertEqual(max_sweep.section_interpolation({0: 6, 1: 1, 2: 1}), (None, True))
        self.assertIsNone(max_sweep.section_interpolation({}))


class SweepMeshTest(unittest.TestCase):

    SQUARE = np.array([(1.0, 1.0), (-1.0, 1.0), (-1.0, -1.0), (1.0, -1.0)])

    def test_open_path_gets_caps_facing_out(self):
        vertices, faces, materials, smoothing = max_sweep.sweep_mesh(
            [polyline([(0, 0, 0), (0, 0, 10)])], self.SQUARE)
        self.assertEqual(len(vertices), 8)
        self.assertEqual(len(faces), 6)
        self.assertEqual(materials, [0] * 6)
        caps = [face for face in faces if len({round(vertices[i][2], 6) for i in face}) == 1]
        self.assertEqual(len(caps), 2)
        for face in caps:
            a, b, c = (vertices[i] for i in face[:3])
            normal = np.cross(b - a, c - a)
            self.assertEqual(np.sign(normal[2]), 1.0 if a[2] > 5 else -1.0)
        self.assertEqual([smoothing[faces.index(face)] for face in caps], [0, 0])

    def test_side_faces_point_away_from_the_path(self):
        vertices, faces, _, _ = max_sweep.sweep_mesh([polyline([(0, 0, 0), (0, 0, 10)])], self.SQUARE)
        for face in faces:
            points = vertices[list(face)]
            if len(set(np.round(points[:, 2], 6))) == 1:
                continue
            normal = np.cross(points[1] - points[0], points[2] - points[0])
            centre = points.mean(axis=0)
            self.assertGreater(float(np.dot(normal[:2], centre[:2])), 0.0)

    def test_closed_path_has_no_caps(self):
        loop = [(5, 0, 0), (0, 5, 0), (-5, 0, 0), (0, -5, 0)]
        vertices, faces, _, _ = max_sweep.sweep_mesh([polyline(loop, closed=True)], self.SQUARE)
        self.assertEqual(len(vertices), 16)
        self.assertEqual(len(faces), 16)
        self.assertTrue(all(len(face) == 4 for face in faces))

    def test_circle_section_keeps_its_radius(self):
        radius = 0.07
        section = max_sweep.section_outline([polyline(
            [(radius * math.cos(a), radius * math.sin(a), 0.0) for a in np.linspace(0, 2 * math.pi, 16, False)],
            closed=True)])
        vertices, _, _, _ = max_sweep.sweep_mesh([polyline([(0, 0, 0), (10, 0, 0)])], section)
        distances = np.linalg.norm(vertices[:, 1:], axis=1)
        np.testing.assert_allclose(distances, radius, rtol=1e-6)

    def test_section_must_be_one_closed_spline(self):
        with self.assertRaisesRegex(ValueError, "one closed spline"):
            max_sweep.section_outline([polyline([(0, 0, 0), (1, 0, 0), (1, 1, 0)])])

    def test_caps_refuse_generated_mapping(self):
        with self.assertRaisesRegex(ValueError, "no mapping"):
            max_spline_render.sweep_mesh([polyline([(0, 0, 0), (0, 0, 5)])],
                                         {'threshold': None, 'gen_uvs': True}, outline=self.SQUARE, caps=True)


class SweepImportTest(unittest.TestCase):

    def tearDown(self):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def _shell(self, modifier):
        from test_max_modifiers import corner_polygon, shape_object, spline_chunk
        base = shape_object([spline_chunk(corner_polygon([(0, 0, 0), (0, 0, 10)]), False)], guid=0x1040)
        shell = Node(0x2032, [Node(0x2500, [Node(0x2510, data=(1.0, 0, 0, 0, 1.0, 0, 0, 0, 1.0, 0, 0, 0))])],
                     refs=[modifier, base])
        node = Node(0x01, [Node(0x0962, data="Rod")])
        settings = ("scene.max", {"UV", "MATERIAL", "SHAPE"}, False, None)
        with ExitStack() as patches:
            stub_chunks(patches)
            patches.enter_context(patch.object(
                import_max, "get_reference",
                side_effect=lambda chunk: getattr(chunk, "slots", None) or dict(enumerate(chunk.refs))))
            patches.enter_context(patch.object(import_max, "adjust_material", return_value=None))
            note = patches.enter_context(patch.object(import_max, "note"))
            created = import_max.create_shell(bpy.context, settings, node, shell, None, None)
        return created, note

    def test_cylinder_sweep_becomes_a_tube(self):
        modifier = sweep_modifier(CYLINDER_VALUES, {2: Node(0x40, guid=0x93257030), 5: circle_section(0.5, steps=1)})
        created, note = self._shell(modifier)
        note.assert_not_called()
        self.assertEqual([obj.type for obj in created], ['MESH'])
        mesh = created[0].data
        # A circle sampled with 1 step has 8 points: 2 rings of 8 plus 2 caps.
        self.assertEqual(len(mesh.vertices), 16)
        self.assertEqual(len(mesh.polygons), 10)
        coords = np.array([v.co[:] for v in mesh.vertices])
        np.testing.assert_allclose(np.linalg.norm(coords[:, :2], axis=1), 0.5, rtol=1e-5)
        self.assertAlmostEqual(coords[:, 2].min(), 0.0, places=5)
        self.assertAlmostEqual(coords[:, 2].max(), 10.0, places=5)

    def test_unsupported_sweep_keeps_the_shape(self):
        modifier = sweep_modifier({**CYLINDER_VALUES, 1: 1}, {5: circle_section(0.5)})
        created, note = self._shell(modifier)
        self.assertEqual([obj.type for obj in created], ['CURVE'])
        self.assertIn("Stub not applied: custom section", " ".join(str(c) for c in note.call_args_list))

    def test_missing_section_shape_keeps_the_shape(self):
        modifier = sweep_modifier(CYLINDER_VALUES, {2: Node(0x40, guid=0x93257030)})
        created, note = self._shell(modifier)
        self.assertEqual([obj.type for obj in created], ['CURVE'])
        self.assertIn("no Cylinder section shape", " ".join(str(c) for c in note.call_args_list))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], exit=False)
