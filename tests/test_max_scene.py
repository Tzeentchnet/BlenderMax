# SPDX-License-Identifier: GPL-3.0-or-later

"""Scene objects beyond meshes: import report, extra primitives, shapes,
cameras and lights, layers, saved normals, Skin, Physique, Morpher, asset
paths and XRef objects.

Run with:
    blender --background --factory-startup --python tests/test_max_scene.py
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

from source import import_max, max_report, max_scene_objects, max_spline_render  # noqa: E402
from source.import_max import Mesh3d, stored_mesh_layout  # noqa: E402
from source.max_primitives import (  # noqa: E402
    build_capsule,
    build_geosphere,
    build_tube,
    get_primitive_parameters,
)


class Node:
    """Chunk stand-in: ordered children, references, and class IDs."""

    def __init__(self, types, children=(), data=b"", guid=None, super_id=0, refs=None, keyed=None):
        self.types = types
        self.children = list(children)
        self.data = data
        self.raw_data = data if isinstance(data, bytes) else None
        self.guid = types if guid is None else guid
        self.super_id = super_id
        self.refs = list(refs or ())
        self.keyed = keyed or {}

    def get_first(self, types):
        return next((child for child in self.children if child.types == types), None)


def stub_chunk_access(stack):
    """Route import_max's class and reference lookups to Node attributes."""
    for name, function in (
        ("get_guid", lambda chunk: chunk.guid if chunk is not None else 0),
        ("get_super_id", lambda chunk: chunk.super_id if chunk is not None else 0),
        ("get_references", lambda chunk: chunk.refs if chunk is not None else []),
        ("get_reference", lambda chunk: chunk.keyed if chunk is not None else {}),
        ("get_cls_name", lambda chunk: "'Stub'"),
    ):
        stack.enter_context(patch.object(import_max, name, side_effect=function))


def u32(value):
    return struct.pack("<I", value)


def i32(value):
    return struct.pack("<i", value)


def f32(value):
    return struct.pack("<f", value)


def legacy_parameter(index, value):
    """One legacy IParamBlock entry (0x0002) with an inline value."""
    children = [Node(0x0003, data=i32(index))]
    if isinstance(value, tuple):
        children.append(Node(0x0102, data=value))
    elif isinstance(value, int):
        children.append(Node(0x0101, data=i32(value)))
    else:
        children.append(Node(0x0100, data=f32(value)))
    return Node(0x0002, children)


def legacy_block(values):
    return Node(0x0008, [legacy_parameter(i, v) for i, v in values.items()], super_id=0x8)


def pb2_parameter(index, value):
    """Packed ParamBlock2 record (0x100E): ID, type, flags, value at the end."""
    packed = i32(value) if isinstance(value, int) else f32(value)
    return Node(0x100E, data=struct.pack("<H", index) + bytes(13) + packed)


class ReportTests(unittest.TestCase):
    def setUp(self):
        max_report.clear()

    def tearDown(self):
        max_report.clear()
        text = bpy.data.texts.get(max_report.REPORT_NAME)
        if text is not None:
            bpy.data.texts.remove(text)

    def test_groups_notes_by_file_and_node(self):
        max_report.begin_file("C:/scenes/a.max")
        max_report.set_node("Box01")
        max_report.note("Mesh", "removed 2 degenerate faces")
        max_report.note("Texture", "not found: wall.bmp", node="")
        max_report.begin_file("C:/scenes/b.max")
        max_report.note("Object", "skipped", node="Line01")

        text = max_report.format_report().splitlines()

        self.assertEqual(text[0], "a.max")
        self.assertIn("  [Mesh] Box01: removed 2 degenerate faces", text)
        self.assertIn("  [Texture] not found: wall.bmp", text)
        self.assertIn("b.max", text)
        self.assertIn("  [Object] Line01: skipped", text)

    def test_publish_replaces_previous_report(self):
        self.assertIsNone(max_report.publish())
        max_report.begin_file("a.max")
        max_report.note("Mesh", "first")
        max_report.publish()
        max_report.clear()
        max_report.begin_file("a.max")
        max_report.note("Mesh", "second")
        text = max_report.publish()

        self.assertEqual(text.name, max_report.REPORT_NAME)
        self.assertNotIn("first", text.as_string())
        self.assertIn("second", text.as_string())


class PrimitiveTests(unittest.TestCase):
    def test_reads_packed_and_legacy_parameters(self):
        block = Node(0x0008, [pb2_parameter(0, 2.5), pb2_parameter(3, 16)])
        primitive = Node(0x0010, refs=[block])
        parameters = get_primitive_parameters(primitive, lambda c: c.refs, lambda c: c.keyed)
        self.assertEqual(struct.unpack("<f", parameters[0])[0], 2.5)
        self.assertEqual(struct.unpack("<i", parameters[3])[0], 16)

        block = legacy_block({0: 1.5, 1: 8})
        parameters = get_primitive_parameters(Node(0x10, refs=[block]), lambda c: c.refs, lambda c: c.keyed)
        self.assertEqual(struct.unpack("<f", parameters[0])[0], 1.5)
        self.assertEqual(struct.unpack("<i", parameters[1])[0], 8)

    def test_geosphere_matches_max_vertex_count(self):
        # Icosahedron base, two segments: 10 * s^2 + 2 vertices.
        parameters = {0: f32(2.0), 1: i32(2), 2: i32(2), 3: i32(0), 4: i32(1), 5: i32(0), 6: i32(1)}
        shape = build_geosphere("Geo", parameters, True)
        try:
            self.assertEqual(len(shape.vertices), 42)
            self.assertEqual(len(shape.polygons), 80)
            self.assertIn("UVMap", shape.uv_layers)
            radii = {round(vertex.co.length, 4) for vertex in shape.vertices}
            self.assertEqual(radii, {2.0})
        finally:
            bpy.data.meshes.remove(shape)

    def test_geosphere_rejects_unknown_base(self):
        parameters = {0: f32(2.0), 1: i32(2), 2: i32(7), 3: i32(0), 4: i32(1), 5: i32(0), 6: i32(1)}
        self.assertIsNone(build_geosphere("Geo", parameters, True))

    def test_capsule_profile_and_uvs(self):
        mesh = Mesh3d()
        parameters = {0: f32(1.0), 1: f32(4.0), 3: i32(8), 4: i32(1), 9: i32(1)}
        self.assertTrue(build_capsule(mesh, parameters, True))
        heights = [mesh.verts[i + 2] for i in range(0, len(mesh.verts), 3)]
        self.assertAlmostEqual(min(heights), 0.0)
        self.assertAlmostEqual(max(heights), 4.0)
        coords, faces = mesh.maps[1]
        self.assertEqual(len(faces), len(mesh.faces))
        self.assertTrue(all(len(f) == len(uv) for f, uv in zip(mesh.faces, faces)))

    def test_tube_is_closed_ring(self):
        mesh = Mesh3d()
        parameters = {0: f32(1.0), 1: f32(2.0), 2: f32(3.0), 3: i32(12), 4: i32(1), 5: i32(1)}
        self.assertTrue(build_tube(mesh, parameters, False))
        # Outer wall, top cap, inner wall, bottom cap: four quad rings.
        self.assertEqual(len(mesh.faces), 4 * 12)
        self.assertEqual(len(mesh.verts) // 3, 4 * 12)


class StoredMeshTests(unittest.TestCase):
    def test_recognizes_triangle_and_poly_layouts(self):
        tri = Node(0x08FE, [Node(0x0914, data=u32(3) + bytes(36)), Node(0x0912, data=u32(1) + bytes(20))])
        poly = Node(0x08FE, [Node(0x0100, data=u32(3) + bytes(48)), Node(0x0108, data=u32(1) + bytes(24))])
        with ExitStack() as stack:
            stub_chunk_access(stack)
            self.assertEqual(stored_mesh_layout(Node(0x77, [tri], super_id=0x10)), 'TRI')
            self.assertEqual(stored_mesh_layout(Node(0x77, [poly], super_id=0x10)), 'POLY')
            self.assertIsNone(stored_mesh_layout(Node(0x77, [tri], super_id=0x40)))
            truncated = Node(0x08FE, [Node(0x0914, data=u32(9) + bytes(36)), Node(0x0912, data=u32(1) + bytes(20))])
            self.assertIsNone(stored_mesh_layout(Node(0x77, [truncated], super_id=0x10)))


def knot_record(point, in_vec, out_vec, knot_type=1, line_type=1):
    return struct.pack("<2If9fI", knot_type, line_type, 0.0, *point, *in_vec, *out_vec, 0)


class ShapeTests(unittest.TestCase):
    def tearDown(self):
        for curve in list(bpy.data.curves):
            bpy.data.curves.remove(curve)

    def test_compact_knots(self):
        points = [(0, 0, 0), (1, 0, 0), (1, 1, 0)]
        records = b"".join(knot_record(p, p, p) for p in points)
        spline = Node(0x1010, [Node(0x2900, data=u32(3)), Node(0x290A, data=records),
                               Node(0x290D, data=u32(1))])
        curves = max_scene_objects.compact_splines(Node(0x0A, [Node(0x2000, [spline])]))
        self.assertEqual(len(curves), 1)
        knots, closed = curves[0]
        self.assertTrue(closed)
        self.assertEqual([tuple(k[0]) for k in knots], [tuple(map(float, p)) for p in points])

    def test_max3_split_knots(self):
        points = [(0, 0, 0), (2, 0, 0)]
        types = b"".join(struct.pack("<2If", 1, 1, 0.0) for _ in points)
        coords = b"".join(struct.pack("<9f", *p, *p, *p) for p in points)
        spline = Node(0x1010, [Node(0x2900, data=u32(2)), Node(0x2904, data=u32(0)),
                               Node(0x2908, data=types), Node(0x290C, data=coords),
                               Node(0x290D, data=u32(0))])
        selection = Node(0x1020, [Node(0x1000, data=u32(1))])
        curves = max_scene_objects.compact_splines(Node(0x1040, [Node(0x2000, [spline, selection])]))
        self.assertEqual(len(curves), 1)
        self.assertFalse(curves[0][1])
        data = max_scene_objects.build_curve("Line", curves)
        points = data.splines[0].bezier_points
        # Straight segments get handles a third of the way along.
        self.assertAlmostEqual(points[0].handle_right.x, 2 / 3, places=5)

    def test_rejects_inconsistent_knots(self):
        spline = Node(0x1010, [Node(0x2900, data=u32(3)), Node(0x290A, data=bytes(52)),
                               Node(0x290D, data=u32(0))])
        with self.assertRaises(ValueError):
            max_scene_objects.compact_splines(Node(0x0A, [spline]))

    def test_rectangle_from_parameters(self):
        source = Node(0x1065, keyed={0: legacy_block({0: 2.0, 1: 4.0, 2: 0.0})}, super_id=0x40)
        with ExitStack() as stack:
            stub_chunk_access(stack)
            curves = max_scene_objects.parametric_splines(source, max_scene_objects.RECTANGLE)
        knots, closed = curves[0]
        self.assertTrue(closed)
        self.assertEqual(sorted({(abs(k[0].x), abs(k[0].y)) for k in knots}), [(2.0, 1.0)])

    def test_text_becomes_text_object(self):
        source = Node(0x1993, [
            Node(0x1000, data=u32(6) + b"Arial\0"),
            Node(0x1010, data=struct.pack("<H", 6) + b"top\r\n\0"),
        ], keyed={0: legacy_block({0: 25.0, 1: 0.0, 2: 0.0})}, super_id=0x40)
        with ExitStack() as stack:
            stub_chunk_access(stack)
            data = max_scene_objects.create_shape_data("Text01", source, max_scene_objects.TEXT)
        self.assertEqual(data.body, "top\n")
        self.assertEqual(data["max_font"], "Arial")
        self.assertEqual(data.size, 25.0)


def shape_render_values(renderable=1, thickness=2.0, sides=4, angle=0.0, gen_uvs=0, max8=None):
    """A shape's rendering ParamBlock values: 3ds Max 7 layout, or Max 8's
    when ``max8`` holds overrides for the rectangular and Auto Smooth part."""
    values = {0: thickness, 1: sides, 2: angle, 3: 1.0, 4: 12, 5: 0.0,
              6: renderable, 7: gen_uvs, 8: renderable, 9: 0, 10: 1}
    if max8 is not None:
        values.update({11: 0, 12: 2.0, 13: 6.0, 14: 0.0, 15: 0, 16: 2.0, 17: 6.0, 18: 0.0,
                       19: 0, 20: 1, 21: math.radians(40.0), 22: 0})
        values.update(max8)
    return values


def polyline(points, closed=False):
    points = np.asarray(points, dtype=np.float64)
    return points, np.zeros(len(points), dtype=bool), closed


class RenderableSplineTests(unittest.TestCase):
    def test_legacy_parameters(self):
        settings = max_spline_render.render_settings(shape_render_values(thickness=0.6, sides=12, gen_uvs=1))
        self.assertEqual(settings, {'rectangular': False, 'thickness': 0.6, 'sides': 12, 'angle': 0.0,
                                    'gen_uvs': True, 'threshold': None})

    def test_max8_rectangular_parameters(self):
        values = shape_render_values(max8={11: 1, 12: 0.5, 13: 3.0, 14: 30.0})
        settings = max_spline_render.render_settings(values)
        self.assertTrue(settings['rectangular'])
        self.assertEqual((settings['width'], settings['length'], settings['angle']), (0.5, 3.0, 30.0))
        self.assertAlmostEqual(settings['threshold'], math.radians(40.0), places=6)
        # Auto Smooth off leaves every face in one smoothing group.
        values[20] = 0
        self.assertIsNone(max_spline_render.render_settings(values)['threshold'])

    def test_not_renderable_stays_a_curve(self):
        # Enable In Viewport alone, the default block, and a Rectangle's own
        # parameters (length, width, corner radius) are not render meshes.
        viewport_only = shape_render_values(renderable=0)
        viewport_only[8] = 1
        for values in (viewport_only, shape_render_values(renderable=0, max8={}), {0: 2.0, 1: 4.0, 2: 0.0}, {}):
            self.assertIsNone(max_spline_render.render_settings(values))

    def test_unreadable_renderable_section_is_refused(self):
        animated = shape_render_values()
        del animated[0]
        for values in (shape_render_values(sides=2), shape_render_values(thickness=0.0), animated,
                       shape_render_values(max8={11: 1, 12: -1.0})):
            with self.assertRaises(ValueError):
                max_spline_render.render_settings(values)

    def test_radial_tube_along_open_line(self):
        settings = max_spline_render.render_settings(shape_render_values(thickness=2.0, sides=4))
        vertices, faces, smoothing, uv = max_spline_render.sweep_mesh(
            [polyline([(0, 0, 0), (5, 0, 0), (10, 0, 0)])], settings)
        self.assertEqual(vertices.shape, (12, 3))
        # Open ends stay open: two segments of four sides, no caps.
        self.assertEqual(len(faces), 8)
        self.assertIsNone(uv)
        self.assertEqual(set(smoothing), {1})
        np.testing.assert_allclose(np.hypot(vertices[:, 1], vertices[:, 2]), 1.0, atol=1e-9)
        # Angle 0 puts the first section vertex on the shape's Z axis.
        np.testing.assert_allclose(vertices[0], (0.0, 0.0, 1.0), atol=1e-9)
        self.assertOutward(vertices, faces, axis=lambda p: np.array([p[0], 0.0, 0.0]))

    def assertOutward(self, vertices, faces, axis):
        for face in faces:
            corners = vertices[list(face)]
            normal = np.cross(corners[1] - corners[0], corners[2] - corners[0])
            centre = corners.mean(axis=0)
            self.assertGreater(float(np.dot(normal, centre - axis(centre))), 0.0)

    def test_closed_rectangle_corners_are_mitered(self):
        settings = max_spline_render.render_settings(shape_render_values(thickness=2.0, sides=8))
        square = [(0, 0, 0), (10, 0, 0), (10, 10, 0), (0, 10, 0)]
        vertices, faces, _, _ = max_spline_render.sweep_mesh([polyline(square, closed=True)], settings)
        self.assertEqual((len(vertices), len(faces)), (32, 32))
        corner = vertices[:8] - np.array(square[0], dtype=float)
        # In-plane offsets grow by sqrt(2) along the corner bisector; the
        # height of the section is unchanged.
        self.assertAlmostEqual(float(np.abs(corner[:, 2]).max()), 1.0, places=9)
        self.assertAlmostEqual(float(np.linalg.norm(corner[:, :2], axis=1).max()), math.sqrt(2.0), places=9)
        self.assertAlmostEqual(float(vertices[:, 0].min()), -1.0, places=9)
        self.assertAlmostEqual(float(vertices[:, 0].max()), 11.0, places=9)

    def test_rectangular_section_and_rotation(self):
        values = shape_render_values(max8={11: 1, 12: 1.0, 13: 4.0})
        line = [polyline([(0, 0, 0), (10, 0, 0)])]
        vertices = max_spline_render.sweep_mesh(line, max_spline_render.render_settings(values))[0]
        # Length runs along the shape's Z, Width across the path.
        self.assertAlmostEqual(float(np.ptp(vertices[:, 2])), 4.0, places=9)
        self.assertAlmostEqual(float(np.ptp(vertices[:, 1])), 1.0, places=9)
        values[14] = 90.0
        vertices = max_spline_render.sweep_mesh(line, max_spline_render.render_settings(values))[0]
        self.assertAlmostEqual(float(np.ptp(vertices[:, 2])), 1.0, places=9)
        self.assertAlmostEqual(float(np.ptp(vertices[:, 1])), 4.0, places=9)

    def test_auto_smooth_splits_flat_sides_and_sharp_corners(self):
        values = shape_render_values(sides=4, max8={})
        corner = [polyline([(0, 0, 0), (10, 0, 0), (10, 10, 0)])]
        _, faces, smoothing, _ = max_spline_render.sweep_mesh(corner, max_spline_render.render_settings(values))
        groups = np.array(smoothing).reshape(2, 4)
        # 90-degree sides and the 90-degree corner both exceed 40 degrees.
        for segment in range(2):
            for side in range(4):
                self.assertFalse(groups[segment, side] & groups[segment, (side + 1) % 4])
            self.assertFalse(set(groups[0]) & set(groups[1]))
        values[1] = 12
        _, _, smoothing, _ = max_spline_render.sweep_mesh(corner, max_spline_render.render_settings(values))
        groups = np.array(smoothing).reshape(2, 12)
        self.assertEqual(len(set(groups[0])), 1)
        self.assertFalse(groups[0, 0] & groups[1, 0])

    def test_mapping_coordinates(self):
        settings = max_spline_render.render_settings(shape_render_values(sides=6, gen_uvs=1))
        _, faces, _, uv = max_spline_render.sweep_mesh(
            [polyline([(0, 0, 0), (1, 0, 0), (4, 0, 0)])], settings)
        coords, uv_faces = uv
        self.assertEqual(len(uv_faces), len(faces))
        # U wraps once around the section (with a seam column), V runs once
        # along the spline by length.
        self.assertEqual(sorted(set(np.round(coords[:, 1], 6))), [0.0, 0.25, 1.0])
        self.assertEqual((coords[:, 0].min(), coords[:, 0].max()), (0.0, 1.0))
        self.assertEqual(len(coords), 3 * 7)

    def test_vertical_and_non_planar_paths(self):
        settings = max_spline_render.render_settings(shape_render_values(sides=6))
        vertices = max_spline_render.sweep_mesh([polyline([(0, 0, 0), (0, 0, 5)])], settings)[0]
        np.testing.assert_allclose(np.hypot(vertices[:, 0], vertices[:, 1]), 1.0, atol=1e-9)
        # A closed helix-like loop: every ring stays perpendicular to its
        # path and at the tube radius from it.
        angles = np.linspace(0.0, 2.0 * math.pi, 24, endpoint=False)
        loop = np.column_stack([10 * np.cos(angles), 10 * np.sin(angles), 3 * np.sin(2 * angles)])
        vertices, faces, _, _ = max_spline_render.sweep_mesh([polyline(loop, closed=True)], settings)
        rings = vertices.reshape(24, 6, 3) - loop[:, None, :]
        self.assertEqual(len(faces), 24 * 6)
        self.assertTrue((np.linalg.norm(rings, axis=2) >= 1.0 - 1e-9).all())
        self.assertTrue((np.linalg.norm(rings, axis=2) < 1.2).all())

    def test_rejects_degenerate_paths(self):
        settings = max_spline_render.render_settings(shape_render_values())
        with self.assertRaises(ValueError):
            max_spline_render.sweep_mesh([polyline([(0, 0, 0), (0, 0, 0)])], settings)
        with self.assertRaises(ValueError):
            max_spline_render.sweep_mesh([], settings)


class RenderableShapeImportTests(unittest.TestCase):
    def tearDown(self):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for curve in list(bpy.data.curves):
            bpy.data.curves.remove(curve)
        max_report.clear()

    def create(self, values, types):
        points = [(0, 0, 0), (10, 0, 0), (10, 5, 0)]
        records = b"".join(knot_record(p, p, p) for p in points)
        spline = Node(0x1010, [Node(0x2900, data=u32(3)), Node(0x290A, data=records), Node(0x290D, data=u32(0))])
        line = Node(0x1040, [Node(0x2000, [Node(0x1010, [spline])])], super_id=0x40, refs=[legacy_block(values)])
        node = Node(0x0001, [Node(0x0962, data="Line01")], super_id=0x1)
        with ExitStack() as stack:
            stub_chunk_access(stack)
            created, _ = import_max.create_mesh(bpy.context, ("scene.max", types, False, None), node, line, None, None)
        return created

    def test_renderable_line_becomes_a_mesh(self):
        for types in ({'SHAPE', 'UV'}, {'UV'}):
            created = self.create(shape_render_values(sides=6, gen_uvs=1), types)
            self.assertEqual([(obj.name, obj.type) for obj in created], [("Line01", 'MESH')])
            mesh = created[0].data
            # Straight segments are not subdivided: three rings of six.
            self.assertEqual((len(mesh.vertices), len(mesh.polygons)), (18, 12))
            self.assertIn("UVMap", mesh.uv_layers)
            for obj in created:
                bpy.data.objects.remove(obj)

    def test_shape_without_enable_in_renderer_stays_a_curve(self):
        self.assertEqual([obj.type for obj in self.create(shape_render_values(renderable=0), {'SHAPE'})], ['CURVE'])
        self.assertEqual(self.create(shape_render_values(renderable=0), {'UV'}), [])

    def test_unreadable_section_keeps_the_curve(self):
        created = self.create(shape_render_values(sides=2), {'SHAPE'})
        self.assertEqual([obj.type for obj in created], ['CURVE'])
        self.assertTrue(any("render mesh not built" in entry[3] for entry in max_report.entries()))


class CameraLightTests(unittest.TestCase):
    def tearDown(self):
        for light in list(bpy.data.lights):
            bpy.data.lights.remove(light)
        for camera in list(bpy.data.cameras):
            bpy.data.cameras.remove(camera)

    def test_spot_light_parameters(self):
        source = Node(0x1012, [Node(0x2580, data=b"\x01\x00")], super_id=0x30,
                      keyed={0: legacy_block({0: (1.0, 0.5, 0.25), 1: 2.0, 4: 30.0, 5: 60.0})})
        with ExitStack() as stack:
            stub_chunk_access(stack)
            light = max_scene_objects.create_light("Spot", source, 0x1012)
        self.assertEqual(light.type, 'SPOT')
        self.assertEqual(tuple(round(c, 3) for c in light.color), (1.0, 0.5, 0.25))
        self.assertAlmostEqual(light.spot_size, math.radians(60.0), places=5)
        self.assertAlmostEqual(light.spot_blend, 0.5, places=5)
        self.assertEqual(light["max_multiplier"], 2.0)

    def test_switched_off_light_has_no_energy(self):
        source = Node(0x1011, [Node(0x2580, data=b"\x00\x00")], super_id=0x30,
                      keyed={0: legacy_block({1: 1.0})})
        with ExitStack() as stack:
            stub_chunk_access(stack)
            light = max_scene_objects.create_light("Omni", source, 0x1011)
        self.assertEqual(light.energy, 0.0)

    def test_free_orthographic_camera_with_manual_clip(self):
        fov = math.radians(45.0)
        source = Node(0x1001, [Node(0x268C), Node(0x2686)], super_id=0x20,
                      keyed={0: legacy_block({0: fov, 1: 100.0, 2: 1.0, 3: 500.0})})
        camera = max_scene_objects.create_camera("Camera01")
        with ExitStack() as stack:
            stub_chunk_access(stack)
            max_scene_objects.finalize_camera(camera, source, 0x1001, None, 0.5)
        self.assertEqual(camera.type, 'ORTHO')
        self.assertAlmostEqual(camera.angle, fov, places=5)
        self.assertAlmostEqual(camera.ortho_scale, 2 * 50.0 * math.tan(fov / 2), places=4)
        self.assertAlmostEqual(camera.clip_start, 0.5, places=5)
        self.assertAlmostEqual(camera.clip_end, 250.0, places=3)


def normal_spec(vectors, faces, face_count, flags=3, explicit=None, poly=False):
    """A MeshNormalSpec/MNNormalSpec chunk: vectors plus per-face corner IDs."""
    children = [
        Node(0x0130, data=u32(1)),
        Node(0x0100, data=u32(flags)),
        Node(0x0110, data=u32(len(vectors)) + b"".join(struct.pack("<3f", *v) for v in vectors)),
        Node(0x0120, data=u32(face_count)),
    ]
    if explicit is not None:
        bits = bytearray((len(vectors) + 7) // 8)
        for index in explicit:
            bits[index // 8] |= 1 << (index % 8)
        children.append(Node(0x0114, [Node(0x2700, data=u32(len(vectors)) + bytes(bits))]))
    for face, ids in faces.items():
        corner = (u32(len(ids)) if poly else b"") + struct.pack("<%di" % len(ids), *ids)
        children += [Node(0x0124, data=u32(face)), Node(0x0128, [Node(0x0200, data=corner)])]
    return Node(0x23A0 if not poly else 0x0300, children)


class SavedNormalTests(unittest.TestCase):
    def setUp(self):
        # Two triangles of a unit quad; MAX face 1 (a degenerate face) was dropped.
        self.mesh = bpy.data.meshes.new("Normals")
        self.mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [], [(0, 1, 2), (0, 2, 3)])
        self.face_source = (3, [0, 2])

    def tearDown(self):
        bpy.data.meshes.remove(self.mesh)

    def apply(self, source, base, topology=True):
        from source import max_normals

        return max_normals.apply_saved_normals(
            self.mesh, source, base, False, mathutils_identity(), self.face_source, topology,
            lambda c: c.guid, lambda c: c.refs, {import_max.UVW_MAP_MODIFIER},
        )

    def corner_normals(self):
        return [tuple(round(c, 3) for c in n.vector) for n in self.mesh.corner_normals]

    def test_base_spec_maps_through_kept_faces(self):
        tilt = (0.0, 0.6, 0.8)
        spec = normal_spec([(0, 0, 1), tilt], {0: (0, 0, 0), 2: (1, 1, 1)}, 3)
        base = Node(0xE44F10B3, [Node(0x08FE, [spec])])

        applied, message = self.apply(base, base)

        self.assertTrue(applied)
        self.assertIsNone(message)
        self.assertEqual(self.corner_normals()[3:], [tilt] * 3)
        self.assertEqual(self.corner_normals()[:3], [(0.0, 0.0, 1.0)] * 3)

    def test_mirrored_mesh_flips_winding_and_keeps_corner_normals(self):
        from source import max_normals

        corners = [(0.0, 0.0, 1.0), (0.0, 0.6, 0.8), (0.6, 0.0, 0.8)]
        spec = normal_spec(corners, {0: (0, 1, 2), 2: (0, 0, 0)}, 3)
        base = Node(0xE44F10B3, [Node(0x08FE, [spec])])
        applied, _message = max_normals.apply_saved_normals(
            self.mesh, base, base, False, mathutils_identity(), self.face_source, True,
            lambda c: c.guid, lambda c: c.refs, set(), True,
        )

        self.assertTrue(applied)
        self.assertEqual(tuple(round(c, 3) for c in self.mesh.polygons[0].normal), (0.0, 0.0, -1.0))
        by_vertex = {self.mesh.loops[i].vertex_index: tuple(round(c, 3) for c in self.mesh.corner_normals[i].vector)
                     for i in self.mesh.polygons[0].loop_indices}
        self.assertEqual(by_vertex, {0: corners[0], 1: corners[1], 2: corners[2]})

    def test_spec_without_version_chunk_is_read(self):
        tilt = (0.0, 0.6, 0.8)
        spec = normal_spec([(0, 0, 1), tilt], {0: (0, 0, 0), 2: (1, 1, 1)}, 3)
        spec.children = [child for child in spec.children if child.types != 0x0130]
        base = Node(0xE44F10B3, [Node(0x08FE, [spec])])

        self.assertTrue(self.apply(base, base)[0])
        self.assertEqual(self.corner_normals()[3:], [tilt] * 3)

    def test_invalidated_normals_keep_only_explicit_vectors(self):
        tilt = (0.0, 0.6, 0.8)
        spec = normal_spec([(1, 0, 0), tilt], {0: (0, 0, 0), 2: (1, 1, 1)}, 3, flags=0, explicit=[1])
        base = Node(0xE44F10B3, [Node(0x08FE, [spec])])

        self.assertTrue(self.apply(base, base)[0])
        normals = self.corner_normals()
        self.assertEqual(normals[3:], [tilt] * 3)
        self.assertNotIn((1.0, 0.0, 0.0), normals)

    def test_explicit_bit_array_longer_than_vectors(self):
        tilt = (0.0, 0.6, 0.8)
        spec = normal_spec([(1, 0, 0), tilt], {0: (0, 0, 0), 2: (1, 1, 1)}, 3, flags=0)
        # 40 bits for 2 vectors, padded to 8 bytes; only bit 1 is set.
        spec.children.append(Node(0x0114, [Node(0x2700, data=u32(40) + bytes([2]) + bytes(7))]))
        base = Node(0xE44F10B3, [Node(0x08FE, [spec])])

        self.assertTrue(self.apply(base, base)[0])
        self.assertEqual(self.corner_normals()[3:], [tilt] * 3)

    def test_edit_normals_above_uvw_map_wins_over_base(self):
        up, tilt = (0.0, 0.0, 1.0), (0.6, 0.0, 0.8)
        base = Node(0xE44F10B3, [Node(0x08FE, [normal_spec([up], {0: (0, 0, 0), 2: (0, 0, 0)}, 3)])])
        edit = normal_spec([tilt], {0: (0, 0, 0), 2: (0, 0, 0)}, 3)
        edit.types = 0x0250
        local = Node(0x2500, [Node(0x2512, [edit])])
        stack = [Node(0x1, guid=import_max.EDIT_NORMALS_MODIFIER), Node(0x2, guid=import_max.UVW_MAP_MODIFIER)]
        derived = Node(0x2032, [local, Node(0x2500)], refs=[*stack, base])

        applied, message = self.apply(derived, base)

        self.assertTrue(applied)
        self.assertEqual(set(self.corner_normals()), {tilt})

    def test_edit_normals_skipped_after_edit_mesh(self):
        base = Node(0xE44F10B3, [Node(0x08FE, [normal_spec([(0, 0, 1)], {}, 3)])])
        stack = [Node(0x1, guid=import_max.EDIT_NORMALS_MODIFIER)]
        local = Node(0x2500, [Node(0x2512, [Node(0x0250)])])
        derived = Node(0x2032, [local], refs=[*stack, base])

        applied, message = self.apply(derived, base, topology=False)

        self.assertFalse(applied)
        self.assertIn("Edit Mesh", message)

    def test_rejects_face_count_mismatch(self):
        spec = normal_spec([(0, 0, 1)], {0: (0, 0, 0)}, 5)
        base = Node(0xE44F10B3, [Node(0x08FE, [spec])])
        applied, message = self.apply(base, base)
        self.assertFalse(applied)
        self.assertIn("face count", message)


def matrix3(matrix):
    """A 4x4 column-convention matrix saved as MAX Matrix3 rows (0x03E8)."""
    rows = matrix.transposed()
    return Node(0x0000, [Node(0x03E8, data=struct.pack("<12f", *(v for row in rows for v in row[:3])))])


def skin_modifier(bones, weights, bone_matrices=None, mesh_matrix=None):
    """A Skin modifier plus its local data for ``weights`` (one dict per vertex).

    ``bone_matrices`` are the bones' object transforms at binding time and
    ``mesh_matrix`` the mesh's.
    """
    table = b""
    for slot in range(len(bones)):
        table += struct.pack("<i", 0) + struct.pack("<BBi", 0, 0, slot) + bytes(8)
    children = [Node(0x0020, data=u32(len(bones))), Node(0x0030, data=table)]
    if bone_matrices is not None:
        for matrix in bone_matrices:
            node = matrix3(matrix)
            node.types = 0x0480
            inverse = matrix3(matrix.inverted())
            inverse.types = 0x0025
            children += [node, inverse]
    modifier = Node(0x0100, children, guid=import_max.SKIN_MODIFIER, super_id=0x810, refs=bones)
    records = b""
    for row in weights:
        records += struct.pack("<iI", len(row), 0)
        for bone, weight in row.items():
            records += struct.pack("<if", bone, weight) + bytes(36)
    local = [Node(0x0040, data=u32(len(weights))), Node(0x0490, data=records)]
    if mesh_matrix is not None:
        pose = matrix3(mesh_matrix)
        pose.types = 0x0010
        local.append(pose)
    application = Node(0x2500, [Node(0x2512, local)])
    return modifier, application


class SkinTests(unittest.TestCase):
    def setUp(self):
        from mathutils import Matrix

        self.collection = bpy.context.scene.collection
        self.bone_nodes = [Node(0x1, guid=0x1), Node(0x1, guid=0x1)]
        self.bone_matrices = [Matrix.Identity(4), Matrix.Translation((0, 0, 2))]
        self.empties = []
        for index, matrix in enumerate(self.bone_matrices):
            empty = bpy.data.objects.new("Bone%d" % index, None)
            self.collection.objects.link(empty)
            empty.matrix_world = matrix
            self.empties.append(empty)
        mesh = bpy.data.meshes.new("Skinned")
        mesh.from_pydata([(0, 0, 0), (0, 0, 2)], [(0, 1)], [])
        self.mesh = bpy.data.objects.new("Skinned", mesh)
        self.collection.objects.link(self.mesh)

    def tearDown(self):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for armature in list(bpy.data.armatures):
            bpy.data.armatures.remove(armature)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def run_skin(self, modifier, application, offsets=None):
        from mathutils import Matrix

        offsets = offsets or {}
        base = Node(0xE44F10B3)
        derived = Node(0x2032, [application], refs=[modifier, base])
        mesh_node = Node(0x1, guid=0x1)
        objects = {mesh_node: [self.mesh], self.bone_nodes[0]: [self.empties[0]],
                   self.bone_nodes[1]: [self.empties[1]]}
        names = {id(mesh_node): "Skinned", id(self.bone_nodes[0]): "Bone0", id(self.bone_nodes[1]): "Bone1"}
        max_report.clear()
        from source import max_rig

        armature = max_rig.import_skins(
            bpy.context, objects,
            lambda c: c.guid if c is not None else 0,
            lambda c: c.super_id if c is not None else 0,
            lambda c: c.refs if c is not None else [],
            lambda n: (None, derived, None, None) if n is mesh_node else (None, None, None, None),
            lambda n: names.get(id(n), "Node"),
            lambda n: offsets.get(id(n), Matrix.Identity(4)),
        )
        return armature

    def deformed(self):
        bpy.context.view_layer.update()
        evaluated = self.mesh.evaluated_get(bpy.context.evaluated_depsgraph_get())
        return [tuple(round(c, 4) for c in (self.mesh.matrix_world @ v.co)) for v in evaluated.data.vertices]

    def test_weights_bind_and_follow_bones(self):
        from mathutils import Matrix

        modifier, application = skin_modifier(
            self.bone_nodes, [{0: 1.0}, {0: 1.0, 1: 3.0}], self.bone_matrices, Matrix.Identity(4))
        armature = self.run_skin(modifier, application)

        self.assertIsNotNone(armature)
        self.assertEqual(sorted(g.name for g in self.mesh.vertex_groups), ["Bone0", "Bone1"])
        weight = self.mesh.data.vertices[1].groups
        self.assertAlmostEqual(sorted(g.weight for g in weight)[1], 0.75, places=5)
        self.assertEqual(self.deformed(), [(0, 0, 0), (0, 0, 2)])
        self.assertFalse(any(entry[2] == "Skin" for entry in max_report.entries()))

        self.empties[1].location.x += 1.0
        self.assertEqual(self.deformed(), [(0, 0, 0), (0.75, 0, 2)])

    def test_mesh_moved_after_binding_stays_with_bones(self):
        from mathutils import Matrix

        # Bound with the mesh at x=5; the mesh node has moved to the origin since.
        modifier, application = skin_modifier(
            self.bone_nodes, [{0: 1.0}, {1: 1.0}], self.bone_matrices, Matrix.Translation((5, 0, 0)))
        self.run_skin(modifier, application)

        self.assertFalse(any(entry[2] == "Skin" for entry in max_report.entries()))
        self.assertEqual(self.deformed(), [(5, 0, 0), (5, 0, 2)])
        self.empties[1].location.z += 1.0
        self.assertEqual(self.deformed(), [(5, 0, 0), (5, 0, 3)])

    def test_bone_object_offset_is_part_of_the_bind(self):
        from mathutils import Matrix

        # Bone 1 has an object offset; Skin saved its object transform.
        offset = Matrix.Translation((0, 1, 0)) @ Matrix.Diagonal((2, 2, 2, 1))
        saved = [self.bone_matrices[0], self.bone_matrices[1] @ offset]
        modifier, application = skin_modifier(
            self.bone_nodes, [{0: 1.0}, {1: 1.0}], saved, Matrix.Identity(4))
        self.run_skin(modifier, application, {id(self.bone_nodes[1]): offset})

        self.assertEqual(self.deformed(), [(0, 0, 0), (0, 0, 2)])
        self.empties[1].location.x += 1.0
        self.assertEqual(self.deformed(), [(0, 0, 0), (1, 0, 2)])

    def test_missing_bind_uses_imported_pose(self):
        modifier, application = skin_modifier(self.bone_nodes, [{0: 1.0}, {1: 1.0}])
        self.run_skin(modifier, application)

        self.assertTrue(any("bind pose" in entry[3] for entry in max_report.entries()))
        self.assertEqual(self.deformed(), [(0, 0, 0), (0, 0, 2)])

    def test_vertex_count_mismatch_skips_skin(self):
        modifier, application = skin_modifier(self.bone_nodes, [{0: 1.0}])
        self.assertIsNone(self.run_skin(modifier, application))
        self.assertTrue(any("vertices" in entry[3] for entry in max_report.entries()))


def max_matrix4(chunk_id, matrix):
    """A 4x4 column-convention matrix saved as MAX rows of 4 floats in ``chunk_id`` > 0x3000."""
    rows = matrix.transposed()
    return Node(chunk_id, [Node(0x3000, data=struct.pack("<16f", *(v for row in rows for v in row)))])


def physique_modifier(links, rows, mesh_matrix=None, legacy=False):
    """A Physique modifier plus its local data.

    ``links`` holds (node, parent, child, next, previous, init matrix or None)
    per link; ``rows`` one [(link value, weight)] list per vertex. ``legacy``
    saves the init rotation as early Physique versions do: 0x2513 zeroed and
    the rotation in 0x2511.
    """
    from mathutils import Matrix

    records = []
    for node, parent, child, following, previous, matrix in links:
        kind = 1 if node is not None else 0xFFFF
        data = [Node(0x2500, data=struct.pack("<HH4i", 1, kind, parent, child, following, previous))]
        if matrix is not None:
            # 0x2501 has the node's position only; 0x2513 is the full transform.
            data.append(max_matrix4(0x2501, Matrix.Translation(matrix.translation)))
            if legacy:
                data.append(max_matrix4(0x2513, Matrix.Diagonal((0, 0, 0, 1))))
                turn = matrix3(matrix.to_3x3().transposed().to_4x4())
                turn.types = 0x2511
                data.append(turn)
            else:
                data.append(max_matrix4(0x2513, matrix))
        records.append(Node(0x3204, [Node(0x3206, data)]))
    modifier = Node(0x0100, [Node(0x2703, [Node(0x2704, records)])],
                    guid=import_max.PHYSIQUE_MODIFIER, super_id=0x810, refs=[link[0] for link in links])
    table = [Node(0x2501, data=struct.pack("<ii", 0, len(rows)))]
    for row in rows:
        body = struct.pack("<i", len(row))
        for value, weight in row:
            body += struct.pack("<i3ff", value, 0.0, 0.0, 0.0, weight)
        table.append(Node(0x2506, [Node(0x0989, data=body)]))
    local = [Node(0x2512, [Node(0x2504, table)])]
    if mesh_matrix is not None:
        local.append(Node(0x2510, data=matrix3(mesh_matrix).children[0].data))
    return modifier, Node(0x2500, local)


class PhysiqueTests(unittest.TestCase):
    def setUp(self):
        from mathutils import Matrix

        self.collection = bpy.context.scene.collection
        self.bone_nodes = [Node(0x1, guid=0x1), Node(0x1, guid=0x1)]
        # Bone 1 is rotated: its init transform must come from 0x2513, not 0x2501.
        self.bone_matrices = [Matrix.Identity(4),
                              Matrix.Translation((0, 0, 2)) @ Matrix.Rotation(math.pi / 2, 4, 'Z')]
        self.empties = []
        for index, matrix in enumerate(self.bone_matrices):
            empty = bpy.data.objects.new("Bone%d" % index, None)
            self.collection.objects.link(empty)
            empty.matrix_world = matrix
            self.empties.append(empty)
        mesh = bpy.data.meshes.new("Physiqued")
        mesh.from_pydata([(0, 0, 0), (1, 0, 2), (1, 0, 1)], [(0, 1), (1, 2)], [])
        self.mesh = bpy.data.objects.new("Physiqued", mesh)
        self.collection.objects.link(self.mesh)

    def tearDown(self):
        SkinTests.tearDown(self)

    def chain(self, matrices=None):
        """Bone0 > Bone1 as Physique links: root link 0 and leaf link 1."""
        matrices = self.bone_matrices if matrices is None else matrices
        return [(self.bone_nodes[0], -1, 1, -1, -1, matrices[0]),
                (self.bone_nodes[1], 0, -1, -1, -1, matrices[1])]

    def run_physique(self, modifier, application, unposed=None):
        from mathutils import Matrix
        from source import max_rig

        base = Node(0xE44F10B3)
        derived = Node(0x2032, [application], refs=[modifier, base])
        mesh_node = Node(0x1, guid=0x1)
        objects = {mesh_node: [self.mesh], self.bone_nodes[0]: [self.empties[0]],
                   self.bone_nodes[1]: [self.empties[1]]}
        names = {id(mesh_node): "Physiqued", id(self.bone_nodes[0]): "Bone0", id(self.bone_nodes[1]): "Bone1"}
        max_report.clear()
        return max_rig.import_physiques(
            bpy.context, objects,
            lambda c: c.guid if c is not None else 0,
            lambda c: c.super_id if c is not None else 0,
            lambda c: c.refs if c is not None else [],
            lambda n: (None, derived, None, None) if n is mesh_node else (None, None, None, None),
            lambda n: names.get(id(n), "Node"),
            lambda n: Matrix.Identity(4),
            unposed=unposed,
        )

    def deformed(self):
        return SkinTests.deformed(self)

    def physique_notes(self):
        return [entry[3] for entry in max_report.entries() if entry[2] == "Physique"]

    def test_weights_bind_and_follow_links(self):
        from mathutils import Matrix

        # ~0 and ~1: the links' own nodes; a single link's weight is ignored.
        rows = [[(~0, 1.0)], [(~1, 0.5)], [(~0, 1.0), (~1, 3.0)]]
        modifier, application = physique_modifier(self.chain(), rows, Matrix.Identity(4))
        armature = self.run_physique(modifier, application)

        self.assertIsNotNone(armature)
        self.assertEqual(self.physique_notes(), [])
        self.assertEqual(self.mesh.modifiers[0].name, "MAX Physique")
        groups = {self.mesh.vertex_groups[g.group].name: round(g.weight, 4)
                  for g in self.mesh.data.vertices[2].groups}
        self.assertEqual(groups, {"Bone0": 0.25, "Bone1": 0.75})
        self.assertEqual([g.weight for g in self.mesh.data.vertices[1].groups], [1.0])
        self.assertEqual(self.deformed(), [(0, 0, 0), (1, 0, 2), (1, 0, 1)])

        # Bone 1 turns a further 90 degrees about its own Z axis.
        self.empties[1].rotation_euler.z += math.pi / 2
        self.assertEqual(self.deformed(), [(0, 0, 0), (0, 1, 2), (0.25, 0.75, 1)])

    def test_value_at_or_above_zero_follows_parent_link(self):
        from mathutils import Matrix

        rows = [[(~0, 1.0)], [(1, 1.0)], [(~1, 1.0)]]
        modifier, application = physique_modifier(self.chain(), rows, Matrix.Identity(4))
        self.run_physique(modifier, application)

        names = [[self.mesh.vertex_groups[g.group].name for g in v.groups] for v in self.mesh.data.vertices]
        self.assertEqual(names, [["Bone0"], ["Bone0"], ["Bone1"]])

    def test_driver_rules_with_branch_links(self):
        from source import max_rig

        # Node A has children B and C: link 1 is the branch link for C's side.
        a, b, c = object(), object(), object()
        links = [max_rig.PhysiqueLink(a, (-1, 1, -1, -1), None),
                 max_rig.PhysiqueLink(None, (0, 2, 3, -1), None),
                 max_rig.PhysiqueLink(b, (1, -1, -1, -1), None),
                 max_rig.PhysiqueLink(c, (0, -1, -1, 1), None)]
        self.assertEqual(max_rig.physique_driver(links, ~0), 0)
        self.assertEqual(max_rig.physique_driver(links, ~2), 0)  # Leaf past a branch link.
        self.assertEqual(max_rig.physique_driver(links, 2), 3)  # Branch parent: its named sibling.
        self.assertEqual(max_rig.physique_driver(links, ~3), 3)
        with self.assertRaises(ValueError):
            max_rig.physique_driver(links, 4)

    def test_early_versions_rebuild_initial_pose(self):
        from mathutils import Matrix

        rows = [[(~0, 1.0)], [(~1, 1.0)], [(~1, 1.0)]]
        modifier, application = physique_modifier(self.chain(), rows, Matrix.Identity(4), legacy=True)
        self.run_physique(modifier, application)

        self.assertEqual(self.physique_notes(), [])
        self.assertEqual(self.deformed(), [(0, 0, 0), (1, 0, 2), (1, 0, 1)])
        self.empties[1].rotation_euler.z += math.pi / 2
        self.assertEqual(self.deformed(), [(0, 0, 0), (0, 1, 2), (0, 1, 1)])

    def test_node_scale_is_ignored(self):
        from mathutils import Matrix

        scale = Matrix.Diagonal((2, 2, 2, 1))
        self.empties[1].matrix_world = self.bone_matrices[1] @ scale
        rows = [[(~0, 1.0)], [(~1, 1.0)], [(~1, 1.0)]]
        modifier, application = physique_modifier(
            self.chain([self.bone_matrices[0], self.bone_matrices[1] @ scale]), rows, Matrix.Identity(4))
        self.run_physique(modifier, application)

        self.assertEqual(self.deformed(), [(0, 0, 0), (1, 0, 2), (1, 0, 1)])
        self.empties[1].location.x += 1.0
        self.assertEqual(self.deformed(), [(0, 0, 0), (2, 0, 2), (2, 0, 1)])

    def test_unposed_link_nodes_move_to_initial_pose(self):
        from mathutils import Matrix

        # Bone 1 is a Biped part imported at a placeholder pose.
        self.empties[1].matrix_world = Matrix.Translation((7, 7, 7))
        rows = [[(~0, 1.0)], [(~1, 1.0)], [(~1, 1.0)]]
        modifier, application = physique_modifier(self.chain(), rows, Matrix.Identity(4))
        bone = self.bone_nodes[1]
        self.run_physique(modifier, application, unposed=lambda node: node is bone)

        placed = self.empties[1].matrix_world
        self.assertTrue(all(abs(a - b) < 1e-5 for row_a, row_b in zip(placed, self.bone_matrices[1])
                            for a, b in zip(row_a, row_b)))
        self.assertEqual(self.deformed(), [(0, 0, 0), (1, 0, 2), (1, 0, 1)])
        self.assertTrue(any("placed" in message for message in self.physique_notes()))

    def test_missing_initial_pose_uses_imported_pose(self):
        from mathutils import Matrix

        rows = [[(~0, 1.0)], [(~1, 1.0)], [(~1, 1.0)]]
        modifier, application = physique_modifier(self.chain([None, None]), rows, Matrix.Identity(4))
        self.run_physique(modifier, application)

        self.assertTrue(any("bind pose" in message for message in self.physique_notes()))
        self.assertEqual(self.deformed(), [(0, 0, 0), (1, 0, 2), (1, 0, 1)])

    def test_vertex_count_mismatch_skips_physique(self):
        from mathutils import Matrix

        modifier, application = physique_modifier(self.chain(), [[(~0, 1.0)]], Matrix.Identity(4))
        self.run_physique(modifier, application)

        self.assertFalse(self.mesh.modifiers)
        self.assertTrue(any("vertices" in message for message in self.physique_notes()))


class MorpherTests(unittest.TestCase):
    def tearDown(self):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def test_channel_becomes_animated_shape_key(self):
        from source import max_rig

        mesh = bpy.data.meshes.new("Face")
        mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
        obj = bpy.data.objects.new("Face", mesh)
        bpy.context.scene.collection.objects.link(obj)

        deltas = struct.pack("<9f", 0, 0, 0.01, 0, 0, 0.02, 0, 0, 0)
        state = struct.pack("<4I2fI", 1, 1, 0, 0, 0.0, 0.0, 1)
        channel = Node(0x0200, [
            Node(0x0101, data=u32(3)),
            Node(0x0120, data="Smile".encode("utf-16-le")),
            Node(0x0160, data=deltas),
            Node(0x0130, data=state),
        ])
        keys = struct.pack("<iIf", 0, 0, 0.0) + struct.pack("<iIf", 4800, 0, 50.0)
        controller = Node(0x10, [Node(0x2511, data=keys)], guid=max_rig.LINEAR_FLOAT)
        block = Node(0x8, refs=[controller])
        morpher = Node(0x20, [channel], guid=max_rig.MORPHER, super_id=0x810, keyed={1: block})
        derived = Node(0x2032, [Node(0x2500)], refs=[morpher, Node(0xE44F10B3)])

        added = max_rig.import_morphers(
            obj, derived, None, (30.0, 0.0),
            lambda c: c.guid if c is not None else 0,
            lambda c: c.super_id if c is not None else 0,
            lambda c: c.refs if c is not None else [],
            lambda c: c.keyed if c is not None else {},
        )

        self.assertEqual(added, 1)
        smile = mesh.shape_keys.key_blocks["Smile"]
        self.assertAlmostEqual(smile.data[0].co.z, 1.0, places=5)
        self.assertAlmostEqual(smile.data[1].co.z, 2.0, places=5)
        bpy.context.scene.frame_set(30)
        self.assertAlmostEqual(smile.value, 0.5, places=4)
        bpy.context.scene.frame_set(15)
        self.assertAlmostEqual(smile.value, 0.25, places=4)


def mathutils_identity():
    from mathutils import Matrix

    return Matrix.Identity(4)


def asset_record(guid, *fields):
    data = guid
    for field in fields:
        data += u32(len(field)) + field.encode("utf-16-le") + b"\0\0"
    return data


class AssetPathTests(unittest.TestCase):
    def tearDown(self):
        import_max.META_DATA = []

    def test_reads_version_2_and_3_tables(self):
        first, second = bytes(range(16)), bytes(range(16, 32))
        table = (asset_record(first, "Bitmap", "D:\\Tanks\\Польша\\hull_d.png")
                 + asset_record(second, "Bitmap", "D:\\x\\deck.png"))
        paths = import_max.read_asset_paths(table, 2, Path("."))
        self.assertEqual(paths[first], "D:\\Tanks\\Польша\\hull_d.png")

        table = asset_record(first, "Bitmap", "", "C:\\resolved\\hull.png")
        paths = import_max.read_asset_paths(table, 3, Path("."))
        self.assertEqual(paths[first], "C:\\resolved\\hull.png")

    def test_rejects_truncated_table(self):
        table = asset_record(bytes(16), "Bitmap", "a.png")[:-3]
        with self.assertRaises(ValueError):
            import_max.read_asset_paths(table, 2, Path("."))

    def test_lookup_by_guid_and_unambiguous_word(self):
        first, second = bytes(range(16)), bytes(range(16, 32))
        import_max.META_DATA = {first: "a.png", second: "b.png"}
        self.assertEqual(import_max.get_metadata(second), "b.png")
        self.assertEqual(import_max.get_metadata(first[-4:]), "a.png")
        self.assertIsNone(import_max.get_metadata(b"\xff" * 16))
        self.assertIsNone(import_max.get_metadata(7))


def utf16(text):
    return text.encode("utf-16-le")


def xref_object(path=None, name=None, asset=None, nested=False):
    """An XRefObject: the record inline (Max 3-7), or nested in 0x0170."""
    record = []
    if path is not None:
        record.append(Node(0x0100, data=utf16(path)))
    if asset is not None:
        record.append(Node(0x0150, [Node(0x0002, data=asset)]))
    if name is not None:
        record.append(Node(0x0110, data=utf16(name)))
    if nested:
        children = [Node(0x0150, data=b"\x01\x00"), Node(0x0170, [Node(0x0120, data=bytes(4)), *record]),
                    Node(0x0180, [Node(0x0100, data=b""), Node(0x0110, data=b"")])]
    else:
        children = [Node(0x0120, data=bytes(4)), *record]
    return Node(0x0016, children, guid=import_max.max_xref.XREF_OBJECT, super_id=0x60)


def scene_node(name, obj, position=(0.0, 0.0, 0.0), material=None):
    return Node(0x0001, [Node(0x0962, data=name), Node(0x096A, data=position)],
                super_id=0x1, keyed={1: obj, 3: material})


class XRefTests(unittest.TestCase):
    def setUp(self):
        import tempfile

        self.folder = tempfile.TemporaryDirectory()
        root = Path(self.folder.name)
        (root / "parts").mkdir()
        self.source = root / "parts" / "hallways.max"
        self.source.write_bytes(b"")
        self.master = root / "level.max"
        self.settings = (str(self.master), {'PRIMITIVE'}, False, import_max.TextureResolver(str(self.master)))
        max_report.clear()

    def tearDown(self):
        import_max.xref_scenes.clear()
        import_max.xref_meshes.clear()
        import_max.instance_meshes.clear()
        import_max.META_DATA = []
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)
        max_report.clear()
        self.folder.cleanup()

    def test_reads_inline_and_nested_records(self):
        inline = import_max.max_xref.xref_record(xref_object("C:\\a\\b.max", "Door01"))
        self.assertEqual((inline.path, inline.name, inline.asset_id), ("C:\\a\\b.max", "Door01", None))
        nested = import_max.max_xref.xref_record(xref_object("C:\\a\\b.max", "Door01", nested=True))
        self.assertEqual((nested.path, nested.name), ("C:\\a\\b.max", "Door01"))
        guid = bytes(range(16))
        assets = import_max.max_xref.xref_record(xref_object(name="Door01", asset=guid, nested=True))
        self.assertEqual((assets.path, assets.asset_id), (None, guid))

    def test_source_found_by_relocated_path_and_asset_guid(self):
        stored = "C:\\depot\\level\\parts\\hallways.max"
        found = import_max.xref_source(str(self.master), xref_object(stored, "Hall", nested=True))
        self.assertEqual(found, (self.source, "Hall"))
        guid = bytes(range(16))
        import_max.META_DATA = {guid: stored}
        found = import_max.xref_source(str(self.master), xref_object(name="Hall", asset=guid, nested=True))
        self.assertEqual(found, (self.source, "Hall"))
        self.assertIsNone(import_max.xref_source(str(self.master), xref_object("C:\\gone\\x.max", "Hall")))
        self.assertTrue(any("not found" in entry[3] for entry in max_report.entries()))

    def test_builds_source_object_with_the_xref_node_offset(self):
        from mathutils import Matrix

        source_obj = Node(0x08FE)
        source_node = scene_node("Hall", source_obj, position=(100.0, 0.0, 0.0))
        source_state = dict(import_max.scene_state(), SCENE_LIST=["source scene"])
        record = xref_object(str(self.source), "Hall")
        first = scene_node("Hall01", record, position=(0.0, 0.0, 5.0))
        second = scene_node("Hall02", record, position=(0.0, 0.0, 5.0))
        import_max.SCENE_LIST = ["master scene"]
        seen = []

        def build(context, settings, node, msh, mat, prs):
            seen.append((import_max.SCENE_LIST, node, msh, settings[0]))
            mesh = bpy.data.meshes.new("Hall")
            mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
            obj = bpy.data.objects.new("Hall", mesh)
            context.collection.objects.link(obj)
            return [obj], 0

        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "read_xref_scene",
                                             return_value=(source_state, {"Hall": source_node})))
            stack.enter_context(patch.object(import_max, "create_mesh", side_effect=build))
            stack.enter_context(patch.object(import_max, "apply_saved_normals"))
            stack.enter_context(patch.object(import_max, "object_offset", side_effect=lambda node: (
                Matrix.Translation(node.get_first(0x096A).data))))
            _, created = import_max.create_object(bpy.context, self.settings, first, True)
            _, again = import_max.create_object(bpy.context, self.settings, second, True)

        self.assertEqual(seen, [(["source scene"], source_node, source_obj, str(self.source))])
        self.assertEqual(import_max.SCENE_LIST, ["master scene"])
        self.assertEqual(created[0].name, "Hall01")
        self.assertEqual(tuple(created[0].data.vertices[1].co), (1.0, 0.0, 5.0))
        self.assertIs(again[0].data, created[0].data)
        self.assertEqual(again[0].name, "Hall02")

    def test_missing_source_object_is_reported(self):
        record = xref_object(str(self.source), "Ghost")
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "read_xref_scene",
                                             return_value=(import_max.scene_state(), {})))
            _, created = import_max.create_object(bpy.context, self.settings, scene_node("X", record), True)
        self.assertEqual(created, [])
        self.assertTrue(any("'Ghost' not found" in entry[3] for entry in max_report.entries()))

    def xref_material(self, name):
        """An XRef Material naming an object of the source scene (Max 2010+ layout)."""
        record = Node(0x1001, [Node(0x0099, data=b"\x01\x00"), Node(0x0120, data=bytes(4)),
                               Node(0x0100, data=utf16(str(self.source))), Node(0x0110, data=utf16(name))])
        return Node(0x0011, [Node(0x1000, [Node(0x4001, data="voi_xref")]), record],
                    guid=import_max.max_xref.XREF_MATERIAL, super_id=0xC00)

    def test_xref_material_renders_as_the_source_objects_material(self):
        rock = Node(0x0002, [Node(0x4000, [Node(0x4001, data="Rock")])], guid=0x2, super_id=0xC00,
                    refs=[Node(0x0001, super_id=0x82)])
        source_node = scene_node("%?+rocks", Node(0x08FE), material=rock)
        source_state = dict(import_max.scene_state(), SCENE_LIST=["source scene"])
        import_max.SCENE_LIST = ["master scene"]
        decoded = import_max.Material()
        decoded.set("bitmap", "rock_df.tga")
        scenes, loads = [], []
        obj = bpy.data.objects.new("Cliff", bpy.data.meshes.new("Cliff"))

        def standard(refs):
            scenes.append(import_max.SCENE_LIST)
            return decoded

        def load(resolver, texture, data=False):
            loads.append((resolver.source_file, texture))
            return None

        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "read_xref_scene",
                                             return_value=(source_state, {"%?+rocks": source_node})))
            stack.enter_context(patch.object(import_max, "get_standard_material", side_effect=standard))
            stack.enter_context(patch.object(import_max.TextureResolver, "load", autospec=True, side_effect=load))
            import_max.adjust_material(import_max.TextureResolver(str(self.master)), obj,
                                       self.xref_material("%?+rocks"))

        self.assertEqual(scenes, [["source scene"]])
        self.assertEqual(import_max.SCENE_LIST, ["master scene"])
        self.assertEqual([m.name for m in obj.data.materials], ["Rock_rock_df"])
        self.assertEqual(loads, [(self.source.resolve(), "rock_df.tga")])
        bpy.data.materials.remove(obj.data.materials[0])

    def test_xref_material_with_missing_object_is_reported(self):
        obj = bpy.data.objects.new("Cliff", bpy.data.meshes.new("Cliff"))
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "read_xref_scene",
                                             return_value=(import_max.scene_state(), {})))
            import_max.adjust_material(import_max.TextureResolver(str(self.master)), obj,
                                       self.xref_material("Ghost"))
        self.assertEqual(len(obj.data.materials), 0)
        self.assertTrue(any("material object 'Ghost' not found" in entry[3] for entry in max_report.entries()))


def string_parameter(index, text, kind=8):
    """A ParamBlock2 0x000A string record."""
    body = text.encode("cp1252") + b"\x00"
    return Node(0x000A, data=struct.pack("<HIHHBI", index, kind, 0, 0x82, 0x40, len(body)) + body)


class ScriptedMaterialTests(unittest.TestCase):
    def setUp(self):
        mesh = bpy.data.meshes.new("Wall")
        self.obj = bpy.data.objects.new("Wall", mesh)

    def tearDown(self):
        bpy.data.objects.remove(self.obj)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)
        for material in list(bpy.data.materials):
            bpy.data.materials.remove(material)

    def phoenix(self):
        pblock = Node(0x0001, [
            string_parameter(1, "default"),
            string_parameter(2, "diffuse"),
            string_parameter(3, "\\unsc\\wall\\wall_df.tga"),
            Node(0x000A, data=struct.pack("<HI", 4, 4) + bytes(9)),
            string_parameter(9, "Normal"),
            string_parameter(10, "\\unsc\\wall\\wall_nm.tga"),
            string_parameter(15, "Gloss"),
            string_parameter(17, "\\unsc\\wall\\wall_sp.tga"),
            string_parameter(24, "Displacement"),
            string_parameter(25, "UserDefined"),
        ], super_id=0x82)
        delegate = Node(0x0002, [Node(0x4000, [Node(0x4001, data="Standard01")])], guid=0x2, super_id=0xC00,
                        refs=[Node(0x0001, super_id=0x82), Node(0x0004), Node(0x0005)])
        wrapper = Node(0x000D, [Node(0x4001, data="wall_shader")], guid=import_max.PHOENIX_MTL, super_id=0xC00,
                       refs=[delegate, pblock])
        return wrapper, delegate, pblock

    def test_reads_labelled_phoenix_texture_paths(self):
        wrapper, _, pblock = self.phoenix()
        with ExitStack() as stack:
            stub_chunk_access(stack)
            self.assertEqual(import_max.get_string_parameters(pblock)[:3],
                             [(1, "default"), (2, "diffuse"), (3, "\\unsc\\wall\\wall_df.tga")])
            self.assertEqual(import_max.get_phoenix_maps(wrapper), {
                "bitmap": "\\unsc\\wall\\wall_df.tga",
                "normalmap": "\\unsc\\wall\\wall_nm.tga",
                "glossmap": "\\unsc\\wall\\wall_sp.tga",
            })

    def test_scripted_material_renders_through_its_delegate(self):
        wrapper, delegate, _ = self.phoenix()
        decoded = import_max.Material()
        decoded.set("bitmap", "wall_df.tga")
        loads = []

        class Resolver:
            def load(self, texture, data=False):
                loads.append(texture)
                return None

        with ExitStack() as stack:
            stub_chunk_access(stack)
            standard = stack.enter_context(patch.object(import_max, "get_standard_material", return_value=decoded))
            import_max.adjust_material(Resolver(), self.obj, wrapper)

        standard.assert_called_once_with(delegate.refs)
        self.assertEqual([m.name for m in self.obj.data.materials], ["wall_shader_wall_df"])
        self.assertEqual(loads, ["wall_df.tga", "\\unsc\\wall\\wall_sp.tga", "\\unsc\\wall\\wall_nm.tga"])

    def test_unknown_wrapper_without_material_reference_is_skipped(self):
        wrapper = Node(0x000D, guid=0x1234, super_id=0xC00, refs=[Node(0x0001, super_id=0x82)])
        with ExitStack() as stack:
            stub_chunk_access(stack)
            import_max.adjust_material(None, self.obj, wrapper)
        self.assertEqual(len(self.obj.data.materials), 0)


class PlaceholderTests(unittest.TestCase):
    def tearDown(self):
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        max_report.clear()

    def create(self, guid, types):
        node = Node(0x0001, [Node(0x0962, data="Path01")], super_id=0x1)
        helper = Node(0x0010, guid=guid, super_id=0x10)
        settings = ("scene.max", types, False, None)
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "get_cls_name", return_value="'Pathfinding'"))
            created, _ = import_max.create_mesh(bpy.context, settings, node, helper, None, None)
        return created

    def test_unknown_geometry_class_becomes_named_empty(self):
        created = self.create(0x0D38D5D25BBBA049, {'EMPTY'})
        self.assertEqual([(obj.name, obj.type, obj["max_class"]) for obj in created], [("Path01", 'EMPTY', "Pathfinding")])
        self.assertTrue(any("imported as an empty" in entry[3] for entry in max_report.entries()))

    def test_filtered_primitive_stays_out(self):
        self.assertEqual(self.create(0x11, {'EMPTY'}), [])
        self.assertEqual(self.create(0x0D38D5D25BBBA049, {'PRIMITIVE'}), [])

if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]], exit=False)
