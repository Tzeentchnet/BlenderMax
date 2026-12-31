# SPDX-License-Identifier: GPL-3.0-or-later

"""Scene objects beyond meshes: import report, extra primitives, shapes,
cameras and lights, layers, saved normals, Skin, Physique, Morpher, asset
paths and XRef objects.

Run with:
    blender --background --factory-startup --python tests/test_max_scene.py
"""

from __future__ import annotations

import collections
import io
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

from source import import_max, max_report, max_scene_objects, max_spline_render  # noqa: E402
from source.import_max import Mesh3d, stored_mesh_layout  # noqa: E402
from source.max_primitives import (  # noqa: E402
    CHAMFER_BOX,
    build_box,
    build_capsule,
    build_chamfer_box,
    build_chamfer_cylinder,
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


class BoxTests(unittest.TestCase):
    """Box in the vertex and face order MAX builds it, which Edit Mesh data refers to."""

    def box(self, length=4.0, width=2.0, height=3.0, segments=(1, 1, 1), mapping=1, uvs=True, triangles=False):
        values = [f32(length), f32(width), f32(height), *map(i32, segments), i32(mapping)]
        mesh = Mesh3d()
        self.assertTrue(build_box(mesh, dict(enumerate(values)), uvs, triangles))
        return mesh, np.array(mesh.verts).reshape(-1, 3)

    def normals(self, mesh, points):
        result = []
        for face in mesh.faces:
            a, b, c = points[face[0]], points[face[1]], points[face[2]]
            normal = np.cross(b - a, c - a)
            result.append(tuple(np.round(normal / np.linalg.norm(normal), 5) + 0.0))
        return result

    SIDES = [(0, 0, -1), (0, 0, 1), (0, -1, 0), (1, 0, 0), (0, 1, 0), (-1, 0, 0)]

    def test_order_materials_and_smoothing(self):
        mesh, points = self.box()
        self.assertEqual(points.tolist(), [[-1, -2, 0], [1, -2, 0], [-1, 2, 0], [1, 2, 0],
                                           [-1, -2, 3], [1, -2, 3], [-1, 2, 3], [1, 2, 3]])
        self.assertEqual(self.normals(mesh, points), self.SIDES)
        self.assertEqual(mesh.mats, [1, 0, 4, 3, 5, 2])
        self.assertEqual(mesh.smoothing, [2, 4, 32, 16, 32, 64])

    def test_triangles_split_every_quad(self):
        mesh, points = self.box(triangles=True)
        self.assertEqual(mesh.faces[:4], [[0, 2, 3], [3, 1, 0], [4, 5, 7], [7, 6, 4]])
        self.assertEqual(self.normals(mesh, points), [side for side in self.SIDES for _ in range(2)])
        self.assertEqual(mesh.mats, [1, 1, 0, 0, 4, 4, 3, 3, 5, 5, 2, 2])

    def test_negative_height_turns_the_box_over(self):
        for triangles in (False, True):
            mesh, points = self.box(height=-3.0, triangles=triangles)
            self.assertEqual((points[:, 2].min(), points[:, 2].max()), (-3.0, 0.0))
            sides = [self.SIDES[k] for k in (1, 0, 2, 3, 4, 5)]
            self.assertEqual(self.normals(mesh, points), [side for side in sides for _ in range(1 + triangles)])
            # The side facing up keeps material ID 1 whichever grid it is.
            self.assertEqual([mesh.mats[0], mesh.mats[1 + triangles]], [0, 1])

    def test_segments_share_vertices_between_sides(self):
        mesh, points = self.box(segments=(3, 2, 4))
        self.assertEqual(len(points), 2 * 3 * 4 + 3 * 2 * (3 + 2))
        self.assertEqual(len(mesh.faces), 2 * (3 * 2 + 3 * 4 + 2 * 4))
        self.assertEqual(len({tuple(point) for point in points.round(5).tolist()}), len(points))
        edges = collections.Counter(tuple(sorted(edge)) for face in mesh.faces for edge in zip(face, face[1:] + face[:1]))
        self.assertEqual(set(edges.values()), {2})
        directed = collections.Counter(edge for face in mesh.faces for edge in zip(face, face[1:] + face[:1]))
        self.assertEqual(set(directed.values()), {1})

    def test_each_side_is_mapped_once(self):
        mesh, _points = self.box(segments=(2, 1, 2))
        coords, faces = mesh.maps[1]
        coords = np.array(coords).reshape(-1, 3)
        self.assertEqual(len(faces), len(mesh.faces))
        self.assertEqual((coords.min(), coords.max()), (0.0, 1.0))
        area = 0.0
        for face in faces:
            u, v = coords[face][:, 0], coords[face][:, 1]
            area += 0.5 * abs(np.dot(u, np.roll(v, 1)) - np.dot(v, np.roll(u, 1)))
        self.assertAlmostEqual(area, 6.0)
        self.assertNotIn(1, self.box(mapping=0)[0].maps)
        self.assertNotIn(1, self.box(uvs=False)[0].maps)

    def test_missing_dimensions_are_refused(self):
        self.assertFalse(build_box(Mesh3d(), {0: f32(1.0), 1: f32(1.0)}, True))


class PrimitivePlacementTests(unittest.TestCase):
    """Box, Cylinder and Cone stand on their pivot; nothing follows the 3D cursor."""

    def setUp(self):
        self.objects = []

    def tearDown(self):
        bpy.context.scene.cursor.location = (0.0, 0.0, 0.0)
        for obj in self.objects:
            mesh = obj.data
            bpy.data.objects.remove(obj)
            if mesh is not None and not mesh.users:
                bpy.data.meshes.remove(mesh)

    def build(self, creator, *values):
        # Packed ParamBlock2 records: parameter values follow the first child.
        block = Node(0x0008, [Node(0x0001, data=u32(len(values)))]
                     + [pb2_parameter(i, v) for i, v in enumerate(values)])
        node = Node(0x0001, [Node(0x0962, data="Prim")])
        settings = ("scene.max", {'PRIMITIVE'}, False, None)
        with ExitStack() as stack:
            stub_chunk_access(stack)
            created = creator(bpy.context, settings, node, Node(0x10, refs=[block]), None, Node(0x2005, guid=0))
        self.objects.extend(created)
        self.assertEqual(len(created), 1)
        obj = created[0]
        return [obj.matrix_world @ vertex.co for vertex in obj.data.vertices]

    def z_range(self, points):
        return round(min(p.z for p in points), 5), round(max(p.z for p in points), 5)

    def radius_at(self, points, z):
        return round(max(math.hypot(p.x, p.y) for p in points if abs(p.z - z) < 1e-5), 5)

    def test_box_base_sits_on_pivot(self):
        points = self.build(import_max.create_box, 4.0, 2.0, 3.0)
        self.assertEqual(self.z_range(points), (0.0, 3.0))
        self.assertEqual(round(max(p.x for p in points), 5), 1.0)
        self.assertEqual(round(max(p.y for p in points), 5), 2.0)
        self.assertEqual(self.z_range(self.build(import_max.create_box, 4.0, 2.0, -3.0)), (-3.0, 0.0))

    def test_cylinder_base_sits_on_pivot(self):
        self.assertEqual(self.z_range(self.build(import_max.create_cylinder, 1.5, 4.0)), (0.0, 4.0))
        self.assertEqual(self.z_range(self.build(import_max.create_cylinder, 1.5, -4.0)), (-4.0, 0.0))

    def test_cone_keeps_radius_one_on_pivot(self):
        points = self.build(import_max.create_cone, 2.0, 0.5, 4.0)
        self.assertEqual(self.z_range(points), (0.0, 4.0))
        self.assertEqual(self.radius_at(points, 0.0), 2.0)
        self.assertEqual(self.radius_at(points, 4.0), 0.5)
        points = self.build(import_max.create_cone, 2.0, 0.5, -4.0)
        self.assertEqual(self.z_range(points), (-4.0, 0.0))
        self.assertEqual(self.radius_at(points, 0.0), 2.0)
        self.assertEqual(self.radius_at(points, -4.0), 0.5)

    def test_sphere_stays_centered(self):
        points = self.build(import_max.create_sphere, 2.0)
        self.assertEqual(self.z_range(points), (-2.0, 2.0))

    def test_ignores_3d_cursor(self):
        bpy.context.scene.cursor.location = (5.0, 6.0, 7.0)
        points = self.build(import_max.create_sphere, 2.0)
        self.assertEqual(tuple(self.objects[-1].matrix_world.translation), (0.0, 0.0, 0.0))
        self.assertEqual(self.z_range(points), (-2.0, 2.0))
        self.assertEqual(round(max(p.x for p in points), 5), 2.0)


def chamfer_box_parameters(length=2.0, width=4.0, height=1.0, fillet=0.25, segments=(1, 1, 1),
                           fillet_segments=2, smooth=1, mapping=1):
    values = [f32(length), f32(width), f32(height), f32(fillet), *map(i32, segments),
              i32(fillet_segments), i32(smooth), i32(mapping)]
    return dict(enumerate(values))


def chamfer_cylinder_parameters(radius=1.0, height=3.0, fillet=0.2, height_segments=2, fillet_segments=3,
                                sides=8, cap_segments=2, smooth=1, sliced=0):
    values = [f32(radius), f32(height), f32(fillet), i32(height_segments), i32(fillet_segments), i32(sides),
              i32(cap_segments), i32(smooth), i32(sliced), f32(0.0), f32(90.0), i32(1)]
    return dict(enumerate(values))


def vertices_of(mesh):
    return [tuple(mesh.verts[i:i + 3]) for i in range(0, len(mesh.verts), 3)]


def is_closed_surface(mesh):
    """Every edge is shared by exactly two faces, once in each direction."""
    edges = collections.Counter()
    for face in mesh.faces:
        for a, b in zip(face, face[1:] + face[:1]):
            edges[a, b] += 1
    return all(count == 1 and edges.get((b, a)) == 1 for (a, b), count in edges.items())


class ChamferPrimitiveTests(unittest.TestCase):
    def test_chamfer_box_matches_max_layout(self):
        # Faces of a collapsed ChamferBox (one segment per side, two fillet
        # segments) as MAX saved them in a production scene.
        mesh = Mesh3d()
        self.assertTrue(build_chamfer_box(mesh, chamfer_box_parameters(), True))
        self.assertEqual(len(mesh.verts) // 3, 56)
        self.assertEqual(len(mesh.faces), 62)
        self.assertEqual(mesh.faces[:13], [
            [0, 2, 3, 1], [0, 4, 5], [0, 5, 6], [0, 6, 7, 2], [2, 7, 8], [2, 8, 9], [2, 9, 10, 3],
            [3, 10, 11], [3, 11, 12], [3, 12, 13, 1], [1, 13, 14], [1, 14, 15], [1, 15, 4, 0]])
        self.assertEqual(mesh.faces[13], [4, 16, 17, 5])
        self.assertEqual(mesh.faces[49:51], [[40, 55, 41], [41, 55, 42]])
        self.assertEqual(mesh.faces[-1], [54, 52, 53, 55])
        vertices = vertices_of(mesh)
        # Top grid from +y, then the first fillet ring from the (-x, +y) corner.
        self.assertEqual(vertices[0], (-1.75, 0.75, 1.0))
        self.assertEqual(vertices[52], (1.75, -0.75, 0.0))
        corner = vertices[4]
        self.assertAlmostEqual(corner[1], 0.75 + 0.25 * math.sin(math.pi / 4))
        self.assertAlmostEqual(corner[2], 0.75 + 0.25 * math.cos(math.pi / 4))
        self.assertEqual(set(mesh.smoothing), {1})
        self.assertTrue(is_closed_surface(mesh))

    def test_chamfer_box_uvs(self):
        mesh = Mesh3d()
        build_chamfer_box(mesh, chamfer_box_parameters(), True)
        coords, faces = mesh.maps[1]
        self.assertEqual([len(f) for f in faces], [len(f) for f in mesh.faces])

        def uv(face, corner):
            index = faces[face][corner]
            return round(coords[3 * index], 6), round(coords[3 * index + 1], 6)

        # Top and bottom are planar over the whole box, the bottom mirrored in v.
        self.assertEqual(uv(0, 0), (0.0625, 0.875))
        self.assertEqual(uv(61, 1), (0.9375, 0.875))
        # The side band wraps by chord length over the perimeter plus four
        # fillet radii, and closes its seam at u = 1.
        chord = 2 * 0.25 * math.sin(math.pi / 8)
        perimeter = 2 * 3.5 + 2 * 1.5 + 8 * chord + 4 * 0.25
        self.assertEqual(uv(25, 0), (0.0, 1.0))
        self.assertEqual(uv(25, 2), (round(chord / perimeter, 6), 0.0))
        self.assertEqual(uv(36, 2), (1.0, 0.0))

    def test_chamfer_box_segments_and_options(self):
        mesh = Mesh3d()
        parameters = chamfer_box_parameters(segments=(3, 2, 2), fillet_segments=3, smooth=0, mapping=0)
        self.assertTrue(build_chamfer_box(mesh, parameters, True))
        ring = 4 * (3 + 1) + 2 * (2 - 1) + 2 * (3 - 1)
        self.assertEqual(len(mesh.verts) // 3, 2 * (3 * 4 + 3 * ring) + ring)
        self.assertEqual(len(mesh.faces), 2 * (6 + 3 * ring) + 2 * ring)
        self.assertEqual(sum(len(face) == 3 for face in mesh.faces), 8 * 3)
        self.assertEqual(set(mesh.smoothing), {0})
        self.assertNotIn(1, mesh.maps)
        self.assertTrue(is_closed_surface(mesh))

    def test_chamfer_box_edge_cases(self):
        # A negative height builds below the pivot with outward faces.
        mesh = Mesh3d()
        build_chamfer_box(mesh, chamfer_box_parameters(height=-1.0), False)
        heights = [vertex[2] for vertex in vertices_of(mesh)]
        self.assertEqual((min(heights), max(heights)), (-1.0, 0.0))
        self.assertEqual(mesh.faces[0], [1, 3, 2, 0])
        self.assertTrue(is_closed_surface(mesh))
        # Without a fillet only the box remains.
        mesh = Mesh3d()
        build_chamfer_box(mesh, chamfer_box_parameters(fillet=0.0, fillet_segments=3), False)
        self.assertEqual((len(mesh.verts) // 3, len(mesh.faces)), (8, 6))
        self.assertTrue(is_closed_surface(mesh))
        # A fillet over half the height is clamped; the flat band disappears.
        mesh = Mesh3d()
        build_chamfer_box(mesh, chamfer_box_parameters(fillet=5.0), False)
        heights = [vertex[2] for vertex in vertices_of(mesh)]
        self.assertEqual((min(heights), max(heights)), (0.0, 1.0))
        self.assertEqual(len(mesh.faces), 62 - 12)
        self.assertTrue(is_closed_surface(mesh))
        # A single fillet segment is a chamfer with its own smoothing group.
        mesh = Mesh3d()
        build_chamfer_box(mesh, chamfer_box_parameters(fillet_segments=1), False)
        self.assertEqual(set(mesh.smoothing), {1, 2})
        self.assertFalse(build_chamfer_box(Mesh3d(), chamfer_box_parameters(width=0.0), False))
        self.assertFalse(build_chamfer_box(Mesh3d(), {0: f32(1.0)}, False))

    def test_chamfer_cylinder_matches_max_layout(self):
        # One cap and fillet segment, two height segments: the layout and
        # smoothing groups of a collapsed ChamferCyl in a production scene.
        mesh = Mesh3d()
        parameters = chamfer_cylinder_parameters(fillet_segments=1, cap_segments=1, sides=18)
        self.assertTrue(build_chamfer_cylinder(mesh, parameters, True))
        self.assertEqual((len(mesh.verts) // 3, len(mesh.faces)), (92, 108))
        self.assertEqual(mesh.faces[0], [0, 1, 2])
        self.assertEqual(mesh.faces[17], [0, 18, 1])
        self.assertEqual(mesh.faces[18], [1, 19, 20, 2])
        self.assertEqual(mesh.faces[90], [73, 91, 74])
        self.assertEqual(mesh.smoothing, [4] * 18 + [8] * 18 + [16] * 36 + [8] * 18 + [4] * 18)
        vertices = vertices_of(mesh)
        self.assertEqual(vertices[0], (0.0, 0.0, 3.0))
        self.assertAlmostEqual(vertices[1][0], 0.8)
        self.assertAlmostEqual(vertices[19][0], 1.0)
        self.assertAlmostEqual(vertices[19][2], 2.8)
        self.assertEqual(vertices[91], (0.0, 0.0, 0.0))
        coords, faces = mesh.maps[1]
        side = faces[36]
        self.assertEqual([(round(coords[3 * i], 4), coords[3 * i + 1]) for i in side],
                         [(0.0, 1.0), (0.0, 0.5), (0.0556, 0.5), (0.0556, 1.0)])
        cap = faces[0]
        self.assertEqual((round(coords[3 * cap[1]], 6), coords[3 * cap[1] + 1]), (0.9, 0.5))
        self.assertTrue(is_closed_surface(mesh))

    def test_chamfer_cylinder_counts_and_slice(self):
        mesh = Mesh3d()
        with patch("source.max_primitives.note") as noted:
            self.assertTrue(build_chamfer_cylinder(mesh, chamfer_cylinder_parameters(sliced=1), False))
        noted.assert_called_once_with("Primitive", "ChamferCyl was rebuilt without its slice")
        rows = 2 * 2 + 2 * 3 + 2 - 1
        self.assertEqual(len(mesh.verts) // 3, 8 * rows + 2)
        self.assertEqual(len(mesh.faces), 8 * (rows + 1))
        self.assertEqual(set(mesh.smoothing), {4})
        self.assertTrue(is_closed_surface(mesh))
        # Negative height, and a fillet as large as the radius.
        mesh = Mesh3d()
        build_chamfer_cylinder(mesh, chamfer_cylinder_parameters(height=-3.0, fillet=2.0), False)
        heights = [vertex[2] for vertex in vertices_of(mesh)]
        radii = [math.hypot(vertex[0], vertex[1]) for vertex in vertices_of(mesh)]
        self.assertEqual((min(heights), max(heights)), (-3.0, 0.0))
        self.assertAlmostEqual(max(radii), 1.0)
        self.assertTrue(is_closed_surface(mesh))
        self.assertFalse(build_chamfer_cylinder(Mesh3d(), chamfer_cylinder_parameters(radius=0.0), False))

    def test_legacy_parameter_block_builds_a_mesh(self):
        node = Node(0x0001, [Node(0x0962, data="ChamferBox01")], super_id=0x1)
        values = {0: 2.0, 1: 4.0, 2: 1.0, 3: 0.25, 4: 1, 5: 1, 6: 1, 7: 2, 8: 1, 9: 1}
        box = Node(0x0010, guid=CHAMFER_BOX, super_id=0x10, refs=[legacy_block(values)])
        settings = ("scene.max", {'PRIMITIVE', 'EMPTY', 'UV'}, False, None)
        try:
            with ExitStack() as stack:
                stub_chunk_access(stack)
                created, _ = import_max.create_mesh(bpy.context, settings, node, box, None, None)
            self.assertEqual([(obj.name, obj.type) for obj in created], [("ChamferBox01", 'MESH')])
            self.assertEqual((len(created[0].data.vertices), len(created[0].data.polygons)), (56, 62))
            self.assertEqual(created[0].data.uv_layers.active.name, "UVMap")
        finally:
            for obj in list(bpy.data.objects):
                bpy.data.objects.remove(obj)
            max_report.clear()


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

    def test_recognizes_poly_layout_with_dead_vertices(self):
        # A dead vertex (flag 0x2) is saved as its flag word alone.
        vertices = u32(4) + bytes(16) + u32(0x2) + bytes(32)
        edges = Node(0x0108, data=u32(1) + bytes(24))
        with ExitStack() as stack:
            stub_chunk_access(stack)
            poly = Node(0x08FE, [Node(0x0100, data=vertices), edges])
            self.assertEqual(stored_mesh_layout(Node(0x77, [poly], super_id=0x10)), 'POLY')
            short = Node(0x08FE, [Node(0x0100, data=vertices[:-4]), edges])
            self.assertIsNone(stored_mesh_layout(Node(0x77, [short], super_id=0x10)))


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

    def test_face_split_into_triangles_keeps_blender_normals(self):
        from source import max_normals

        # MAX polygon 0 was imported as two triangles; polygon 1 as one.
        self.mesh.clear_geometry()
        self.mesh.from_pydata([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (2, 0.5, 0)], [],
                              [(0, 1, 2), (0, 2, 3), (1, 4, 2)])
        tilt = (0.0, 0.6, 0.8)
        spec = normal_spec([(1, 0, 0), tilt], {0: (0, 0, 0, 0), 1: (1, 1, 1)}, 2, poly=True)
        base = Node(0xE44F10B3, [Node(0x08FE, [spec])])

        applied, message = max_normals.apply_saved_normals(
            self.mesh, base, base, True, mathutils_identity(), (2, [0, 0, 1]), True,
            lambda c: c.guid, lambda c: c.refs, set(),
        )

        self.assertTrue(applied)
        self.assertIsNone(message)
        normals = self.corner_normals()
        self.assertEqual(normals[6:], [tilt] * 3)
        self.assertEqual(normals[:6], [(0.0, 0.0, 1.0)] * 6)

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

    def test_source_found_through_the_import_search_settings(self):
        # A library that ships its source scenes in a maps folder beside the scenes folder.
        root = Path(self.folder.name)
        (root / "scenes").mkdir()
        (root / "textures" / "city").mkdir(parents=True)
        shipped = root / "textures" / "city" / "tower.max"
        shipped.write_bytes(b"")
        master = str(root / "scenes" / "layout.max")
        record = xref_object("D:\\work\\city\\tower.max", "Tower", nested=True)

        self.assertIsNone(import_max.xref_source(master, record))
        found = import_max.xref_source(master, record, import_max.TextureResolver(master))
        self.assertEqual(found, (shipped.resolve(), "Tower"))
        no_search = import_max.TextureResolver(master, recursive=False)
        self.assertIsNone(import_max.xref_source(master, record, no_search))
        directory = import_max.TextureResolver(master, str(root / "textures" / "city"), recursive=False)
        self.assertEqual(import_max.xref_source(master, record, directory), (shipped.resolve(), "Tower"))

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

    def import_xref_to(self, names, wanted="Hall"):
        """Import one XRef naming ``wanted`` from a source scene holding ``names``."""
        built = []

        def build(context, settings, node, msh, mat, prs):
            built.append(node)
            mesh = bpy.data.meshes.new("Hall")
            mesh.from_pydata([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [], [(0, 1, 2)])
            obj = bpy.data.objects.new("Hall", mesh)
            context.collection.objects.link(obj)
            return [obj], 0

        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "read_xref_scene",
                                             return_value=(import_max.scene_state(), names)))
            stack.enter_context(patch.object(import_max, "create_mesh", side_effect=build))
            stack.enter_context(patch.object(import_max, "apply_saved_normals"))
            record = xref_object(str(self.source), wanted)
            _, created = import_max.create_object(bpy.context, self.settings, scene_node("Hall01", record), False)
        return built, created

    def test_renamed_source_object_falls_back_to_the_only_geometry(self):
        renamed = scene_node("Hall_v2", Node(0x08FE, super_id=0x10))
        camera = scene_node("Camera01", Node(0x1001, super_id=0x20))
        helper = scene_node("Root", None)
        built, created = self.import_xref_to({"Hall_v2": renamed, "Camera01": camera, "Root": helper})
        self.assertEqual(built, [renamed])
        self.assertEqual([obj.name for obj in created], ["Hall01"])
        self.assertTrue(any("'Hall' not found in hallways.max; using its only geometry object 'Hall_v2'" in entry[3]
                            for entry in max_report.entries()))

    def test_renamed_source_object_among_several_stays_unresolved(self):
        first = scene_node("Hall_a", Node(0x08FE, super_id=0x10))
        second = scene_node("Hall_b", Node(0x08FE, super_id=0x10))
        built, created = self.import_xref_to({"Hall_a": first, "Hall_b": second})
        self.assertEqual((built, created), ([], []))
        messages = [entry[3] for entry in max_report.entries()]
        self.assertIn("object 'Hall' not found in hallways.max", messages)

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
            def resolve(self, texture):
                return None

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

    def test_wrapper_gloss_map_needs_a_highlight(self):
        # The delegate's level of 0 would hide the wrapper's gloss map.
        for level, own_map, expected in ((0.0, None, 0.5), (0.25, None, 0.25), (0.0, "own.tga", 0.0)):
            wrapper, _, _ = self.phoenix()
            decoded = import_max.Material()
            decoded.set("glossines", level)
            decoded.set("glossmap", own_map)
            resolver = SimpleNamespace(resolve=lambda texture: None, load=lambda texture, data=False: None)
            self.obj.data.materials.clear()
            with ExitStack() as stack:
                stub_chunk_access(stack)
                stack.enter_context(patch.dict(import_max.decoded_materials, clear=True))
                stack.enter_context(patch.dict(import_max.shared_materials, clear=True))
                stack.enter_context(patch.object(import_max, "get_standard_material", return_value=decoded))
                import_max.adjust_material(resolver, self.obj, wrapper)
            nodes = self.obj.data.materials[0].node_tree.nodes
            level_input = next(node for node in nodes if node.type == 'BSDF_PRINCIPLED').inputs['Specular IOR Level']
            self.assertEqual(level_input.default_value, expected)

    def test_wrapper_knows_which_image_glows(self):
        def fill(maps, **own):
            material = import_max.Material()
            own = {'emissive': (0.5, 0.5, 0.5), 'emission_strength': 0.0, 'emission_from_base': True, **own}
            for key, value in own.items():
                material.set(key, value)
            import_max.fill_maps(material, maps)
            return [material.get(key) for key in ('glowmap', 'emitmap', 'emission_strength', 'emission_from_base')]

        wrapper, _, pblock = self.phoenix()
        pblock.children += [string_parameter(30, "Emissive"), string_parameter(31, "\\unsc\\wall\\wall_em.tga")]
        with ExitStack() as stack:
            stub_chunk_access(stack)
            self.assertEqual(import_max.get_phoenix_maps(wrapper)["emitmap"], "\\unsc\\wall\\wall_em.tga")
        glow = {'emitmap': "wall_em.tga"}
        opacity = {'transmap': "\\unsc\\wall\\wall_op.tga"}
        self.assertEqual(fill(glow), [None, "wall_em.tga", 1.0, None])
        self.assertEqual(fill({**glow, **opacity}, glowmap="C:\\art\\Wall_op.tga"), [None, "wall_em.tga", 1.0, None])
        # The inner material may show its opacity image as self-illumination.
        self.assertEqual(fill(opacity, glowmap="C:\\art\\Wall_op.tga"), [None, None, None, None])
        for maps in (opacity, {}, {'bitmap': "wall_df.tga"}):
            self.assertEqual(fill(maps, glowmap="C:\\art\\wall_glow.tga"), ["C:\\art\\wall_glow.tga", None, 0.0, True])

    def test_unknown_wrapper_without_material_reference_is_skipped(self):
        wrapper = Node(0x000D, guid=0x1234, super_id=0xC00, refs=[Node(0x0001, super_id=0x82)])
        with ExitStack() as stack:
            stub_chunk_access(stack)
            import_max.adjust_material(None, self.obj, wrapper)
        self.assertEqual(len(self.obj.data.materials), 0)


def flagged_node(name, parent_index, flags):
    """A scene node whose 0x0960 holds its parent index and node flags."""
    return Node(0x0001, [Node(0x0960, data=u32(parent_index) + u32(flags)), Node(0x0962, data=name)],
                super_id=0x1)


class HiddenNodeTests(unittest.TestCase):
    HIDDEN = import_max.NODE_HIDDEN
    GROUP = import_max.NODE_GROUP_HEAD
    MEMBER = 0x100  # group member bit; never read by the importer

    def setUp(self):
        # Child index: 0 root, 1 visible, 2 hidden, 3 hidden linked parent,
        # 4 its visible child, 5 hidden group head, 6 member not itself
        # flagged, 7 nested group head, 8 member of the nested group, 9 light.
        self.nodes = [
            Node(0x0001, super_id=0x1),
            flagged_node("Box01", 0, 0x00800800),
            flagged_node("Plane02", 0, 0x00901000),
            flagged_node("Arm", 0, self.HIDDEN),
            flagged_node("Hand", 3, 0),
            flagged_node("Group01", 0, self.HIDDEN | self.GROUP),
            flagged_node("Seat", 5, self.MEMBER),
            flagged_node("Group02", 5, self.GROUP | self.MEMBER),
            flagged_node("Leg", 7, self.MEMBER),
            flagged_node("Omni01", 0, self.HIDDEN),
        ]
        self.scene = Node(0x2000, self.nodes)
        self.stack = ExitStack()
        self.stack.enter_context(patch.object(import_max, "SCENE_LIST", [self.scene]))

    def tearDown(self):
        self.stack.close()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for light in list(bpy.data.lights):
            bpy.data.lights.remove(light)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def test_hidden_flag_and_hidden_groups(self):
        hidden = [import_max.get_node_name(node) for node in self.nodes[1:] if import_max.is_node_hidden(node)]
        self.assertEqual(hidden, ["Plane02", "Arm", "Group01", "Seat", "Group02", "Leg", "Omni01"])

    def test_short_flag_chunk_is_not_hidden(self):
        node = Node(0x0001, [Node(0x0960, data=u32(0))], super_id=0x1)
        self.assertEqual(import_max.get_node_flags(node), 0)
        self.assertFalse(import_max.is_node_hidden(node))

    def test_object_outside_view_layer_is_disabled_in_viewports(self):
        obj = bpy.data.objects.new("Plane02", bpy.data.meshes.new("Plane02"))
        import_max.hide_hidden_nodes(bpy.context, [(self.nodes[2], "Plane02", [obj])])
        self.assertEqual((obj.hide_viewport, obj.hide_render), (True, True))

    def test_scene_keeps_hidden_objects_hidden(self):
        def create_object(context, settings, node, transform):
            name = import_max.get_node_name(node)
            data = bpy.data.lights.new(name, 'POINT') if name.startswith("Omni") else bpy.data.meshes.new(name)
            obj = bpy.data.objects.new(name, data)
            context.collection.objects.link(obj)
            return name, [obj]

        settings = ("scene.max", set(), False, None)
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "create_object", side_effect=create_object))
            stack.enter_context(patch.object(import_max, "get_matrix_mesh_material", return_value=(None,) * 4))
            stack.enter_context(patch.dict(import_max.import_options, {"use_layers": False}))
            import_max.make_scene(bpy.context, settings, mathutils_identity(), False, self.scene,
                                  {"enabled": False})

        state = {obj.name: (obj.hide_get(), obj.hide_render) for obj in bpy.context.scene.objects}
        self.assertEqual(state, {
            "Box01": (False, False),
            "Plane02": (True, True),
            "Arm": (True, True),
            "Hand": (False, False),
            "Group01": (True, True),
            "Seat": (True, True),
            "Group02": (True, True),
            "Leg": (True, True),
            "Omni01": (True, False),
        })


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


class ModifiedObjectTests(unittest.TestCase):
    """Objects that carry modifiers (derived objects) and Booleans."""

    def tearDown(self):
        import_max.reset_file_state()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        max_report.clear()

    def box(self, *values):
        return Node(0x2032, guid=0x10, super_id=0x10, refs=[legacy_block(dict(enumerate(values)))])

    def create(self, creator, obj, *patches):
        node = Node(0x0001, [Node(0x0962, data="Part")], super_id=0x1)
        settings = ("scene.max", {'PRIMITIVE', 'UV', 'MATERIAL', 'EMPTY'}, False, None)
        with ExitStack() as stack:
            stub_chunk_access(stack)
            for target, name, value in patches:
                stack.enter_context(patch.object(target, name, value))
            return creator(bpy.context, settings, node, obj, None, Node(0x2005, guid=0))

    def shell(self, base, *modifiers):
        return Node(0x2032, [Node(0x2500) for _ in modifiers], refs=[*modifiers, base])

    def test_box_below_edit_mesh_is_triangulated(self):
        def face_counts(modifier):
            created = self.create(import_max.create_shell, self.shell(self.box(4.0, 2.0, 3.0), modifier))
            return [len(obj.data.polygons) for obj in created]

        self.assertEqual(face_counts(Node(0x01, guid=import_max.EDIT_MESH_MODIFIER)), [12])
        self.assertEqual(face_counts(Node(0x01, guid=0x1234)), [6])

    def test_failing_modifier_keeps_the_object(self):
        def fail(*args):
            raise ValueError("broken")

        created = self.create(import_max.create_shell, self.shell(self.box(4.0, 2.0, 3.0), Node(0x01, guid=0x1234)),
                              (import_max, "evaluate_stack", fail))
        self.assertEqual([obj.type for obj in created], ['MESH'])
        notes = [entry[3] for entry in max_report.entries()]
        self.assertTrue(any("stopped by an error: ValueError: broken" in text for text in notes), notes)
        self.assertTrue(any("not applied" in text for text in notes), notes)

    def test_modifiers_on_an_object_without_data(self):
        helper = Node(0x01, guid=0x0D38D5D25BBBA049, super_id=0x10)
        created = self.create(import_max.create_shell, self.shell(helper, Node(0x01, guid=0x1234)))
        self.assertEqual([obj.type for obj in created], ['EMPTY'])
        self.assertFalse(any("error" in entry[3] for entry in max_report.entries()))

    def test_rebuilt_primitives_do_not_claim_max_order(self):
        def builder(mesh, parameters, build_uvs):
            return build_box(mesh, {index: f32(1.0) for index in range(3)}, build_uvs)

        for max_order in (False, True):
            def create(context, settings, node, obj, mat, mtx):
                return import_max.create_rebuilt_primitive(context, settings, node, obj, mat, builder, "Test", max_order)

            created = self.create(create, self.box(1.0))
            self.assertEqual(created[-1].data.as_pointer() in import_max.unordered_meshes, not max_order)

    def test_boolean_imports_every_operand(self):
        # The second operand has a modifier, so it takes the derived-object path.
        operands = Node(0x01, refs=[self.box(4.0, 2.0, 3.0), self.shell(self.box(1.0, 1.0, 1.0), None)])
        created, _uid = self.create(import_max.create_mesh, Node(0x01, guid=import_max.BOOLEAN, refs=[operands]))
        self.assertEqual([round(max(v.co.z for v in obj.data.vertices), 5) for obj in created], [3.0, 1.0])


class PhysicalMaterialTests(unittest.TestCase):
    def tearDown(self):
        max_report.clear()

    def test_unreadable_map_keeps_the_others(self):
        def get_bitmap(reference):
            if reference == "bad":
                raise ValueError("no path")
            return reference

        with (patch.object(import_max, "get_reference", return_value={1: "color.png", 2: "bad", 21: "normal.png"}),
              patch.object(import_max, "get_bitmap", side_effect=get_bitmap),
              patch.object(import_max, "get_rgb", return_value=(0.5, 0.25, 0.125)),
              patch.object(import_max, "get_value", return_value=0.0)):
            material = import_max.get_physical_material([object()])
        self.assertEqual(material.get('bitmap'), "color.png")
        self.assertEqual(material.get('normalmap'), "normal.png")
        self.assertIsNone(material.get('glossmap'))
        self.assertEqual(material.get('diffuse'), (0.5, 0.25, 0.125))
        self.assertTrue(any("map 2 could not be read: no path" in entry[3] for entry in max_report.entries()))


def pblock2(*parameters):
    """A ParamBlock2 of (ID, type, value) records; without a value a controller drives it."""
    records = []
    for index, kind, *value in parameters:
        value = value[0] if value else ()
        if not isinstance(value, tuple):
            value = (value,)
        form = "<%d%s" % (len(value), "f" if kind in {0, 2, 6, 23} else "i")
        records.append(Node(0x100E, data=struct.pack("<HI", index, kind) + bytes(9) + struct.pack(form, *value)))
    return Node(0x0001, records, guid=0x82, super_id=0x82)


class SurfaceTests(unittest.TestCase):
    """Roughness, metalness and transparency come from their own parameters."""

    GRAY = (0.5, 0.5, 0.5)

    def setUp(self):
        max_report.clear()

    def tearDown(self):
        max_report.clear()

    def notes(self):
        return [entry[3] for entry in max_report.entries()]

    def standard(self, shader, *parameters, texmaps=None, opacity=0.75):
        level = import_max.SPECULAR_LEVEL_IDS.get(shader)
        if level is not None and level not in {parameter[0] for parameter in parameters}:
            parameters = (*parameters, (level, 6, 0.0))
        extended = pblock2((1, 6, opacity), (2, 2, self.GRAY), (5, 6, 1.0), (6, 0, 1.5))
        refs = [None, texmaps or Node(0x0005, guid=import_max.LEGACY_TEXMAPS),
                Node(0x0006, guid=shader, refs=[pblock2(*parameters)]), None, extended]
        with ExitStack() as stack:
            stub_chunk_access(stack)
            return import_max.get_standard_material(refs)

    def test_standard_glossiness_of_each_shader(self):
        # 11 is Blinn's soften, 0.1 in nearly every material.
        blinn = self.standard(import_max.SHADER_BLINN, (1, 2, self.GRAY), (9, 6, 0.0), (10, 6, 0.25), (11, 0, 0.1))
        self.assertEqual(blinn.get('shinines'), 0.25)
        for shader, index in ((import_max.SHADER_OREN_NAYAR_BLINN, 5), (import_max.SHADER_ANISOTROPIC, 7),
                              (import_max.SHADER_TRANSLUCENT, 5)):
            material = self.standard(shader, (1, 2, self.GRAY), (index, 6, 0.75), (10, 4, 1), (11, 4, 1))
            self.assertEqual(material.get('shinines'), 0.75)
        self.assertEqual(self.notes(), [])
        animated = self.standard(import_max.SHADER_BLINN, (1, 2, self.GRAY), (10, 6), (11, 0, 0.5))
        self.assertEqual(animated.get('shinines'), import_max.DEFAULT_GLOSSINESS)
        self.assertEqual(self.notes(), ["animated glossiness is not imported; the default is used"])

    def test_standard_specular_level_of_each_shader(self):
        # The extended block's parameter 2 is the filter color, gray in nearly every material.
        gray = (1, 2, self.GRAY)
        for shader, gloss, level in ((import_max.SHADER_PHONG, 10, 9), (import_max.SHADER_BLINN, 10, 9),
                                     (import_max.SHADER_METAL, 10, 9), (import_max.SHADER_OREN_NAYAR_BLINN, 5, 6),
                                     (import_max.SHADER_ANISOTROPIC, 7, 5), (import_max.SHADER_TRANSLUCENT, 5, 6)):
            for value, expected in ((0.0, 0.0), (0.25, 0.25), (1.5, 1.0)):
                material = self.standard(shader, gray, (gloss, 6, 0.75), (level, 6, value))
                self.assertEqual((material.get('glossines'), material.get('shinines')), (expected, 0.75))
        self.assertEqual(self.notes(), [])
        strauss = self.standard(import_max.SHADER_STRAUSS, (0, 2, self.GRAY), (1, 6, 0.5), (2, 6, 0.0))
        self.assertIsNone(strauss.get('glossines'))
        self.assertIsNone(self.standard(0x1234, gray).get('glossines'))
        self.assertEqual(self.notes(), [])
        animated = self.standard(import_max.SHADER_BLINN, gray, (9, 6), (10, 6, 0.25))
        self.assertEqual(animated.get('glossines'), import_max.DEFAULT_SPECULAR_LEVEL)
        self.assertEqual(self.notes(), ["animated specular level is not imported; the default is used"])

    def with_maps(self, shader, maps, *parameters, enabled=~0, amounts=None, mono="BRIGHTNESS", opacity=0.75):
        """A material whose Texmaps slots hold ``maps``: {slot: file, or None for an unread map}."""
        info = import_max.max_texmaps.TexmapInfo
        texmaps = Node(0x0005, [Node(import_max.TEXMAP_ENABLED, data=u32(enabled & 0xFFFFFFFF))] + [
            Node(import_max.TEXMAP_AMOUNT + slot, data=f32(amount)) for slot, amount in (amounts or {}).items()],
            guid=import_max.LEGACY_TEXMAPS, keyed={2 * slot + 1: Node(0x0007, data=path) for slot, path in maps.items()})
        with patch.object(import_max, "texmap_path", side_effect=lambda info: info and info.bitmap.data), \
                patch.object(import_max, "texmap_info", side_effect=lambda texmap: texmap and info(texmap, mono=mono)):
            if shader is None:
                values = legacy_block({3: 0.5, 4: 0.25})
                values.guid = import_max.LEGACY_PARAMBLOCK
                with ExitStack() as stack:
                    stub_chunk_access(stack)
                    return import_max.get_legacy_standard_material([values, texmaps])
            return self.standard(shader, (1, 2, self.GRAY), *parameters, texmaps=texmaps, opacity=opacity)

    def test_every_shader_orders_its_maps(self):
        blinn = dict(bitmap=1, metalmap=None, levelmap=3, shinmap=4, glowmap=5, transmap=6, bumpmap=8)
        rough = dict(blinn, levelmap=4, shinmap=3, bumpmap=10)
        for shader, order in (
            (import_max.SHADER_BLINN, blinn), (import_max.SHADER_PHONG, blinn), (import_max.SHADER_METAL, blinn),
            (import_max.SHADER_OREN_NAYAR_BLINN, rough), (import_max.SHADER_TRANSLUCENT, rough),
            (import_max.SHADER_ANISOTROPIC, dict(bitmap=1, metalmap=None, levelmap=4, shinmap=5, glowmap=8, transmap=9,
                                                 bumpmap=11)),
            (import_max.SHADER_STRAUSS, dict(bitmap=0, metalmap=2, levelmap=None, shinmap=1, glowmap=None, transmap=3,
                                             bumpmap=5)),
            (None, dict(blinn, levelmap=4, shinmap=3)),
        ):
            material = self.with_maps(shader, {slot: "%d.tga" % slot for slot in range(12)})
            for key, slot in order.items():
                self.assertEqual(material.get(key), None if slot is None else "%d.tga" % slot, (shader, key))
            self.assertIsNone(material.get('glossmap'))
            self.assertIsNone(material.get('emitmap'))

    def test_highlight_maps(self):
        values = ((9, 6, 0.25), (10, 6, 0.5))
        blinn = import_max.SHADER_BLINN
        both = {3: "level.tga", 4: "gloss.tga"}
        material = self.with_maps(blinn, both, *values)
        self.assertEqual((material.get('levelmap'), material.get('shinmap')), ("level.tga", "gloss.tga"))
        self.assertEqual((material.get('levelmap_inverted'), material.get('shinmap_inverted')), (False, True))
        self.assertEqual((material.get('levelmap_alpha'), material.get('levelmap_amount')), (False, 1.0))
        self.assertTrue(self.with_maps(blinn, both, *values, mono="ALPHA").get('levelmap_alpha'))
        off = self.with_maps(blinn, both, *values, enabled=1 << 4, amounts={4: 0.0})
        self.assertEqual((off.get('levelmap'), off.get('shinmap')), (None, None))
        self.assertEqual(self.with_maps(blinn, both, *values, amounts={4: 0.5}).get('shinmap_amount'), 0.5)
        # Without an alpha source the alpha is 1 everywhere, so no image is needed.
        opaque = self.with_maps(blinn, both, *values, amounts={4: 0.5}, mono="OPAQUE")
        self.assertEqual([opaque.get(key) for key in ('levelmap', 'shinmap', 'glossines', 'shinines')], [None, None, 1.0, 0.75])
        self.assertEqual(self.notes(), [])
        other = self.with_maps(blinn, {3: None, 4: None, 6: None}, *values)
        self.assertEqual((other.get('levelmap'), other.get('glossines'), other.get('shinines')), (None, 0.25, 0.5))
        self.assertEqual((other.get('transmap'), other.get('opacity')), (None, 0.75))
        self.assertEqual(self.notes(), ["specular level map is not imported; the value is used",
                                        "glossiness map is not imported; the value is used",
                                        "opacity map is not imported; the value is used"])

    def test_opacity_map(self):
        def opacity(shader=import_max.SHADER_BLINN, **settings):
            material = self.with_maps(shader, {6: "leaf.tga"}, (9, 6, 0.0), (10, 6, 0.1), **settings)
            return [material.get(key) for key in ('transmap', 'transmap_alpha', 'transmap_amount', 'opacity')]

        # The value of the material is 0.75.
        self.assertEqual(opacity(mono="ALPHA"), ["leaf.tga", True, 1.0, 0.75])
        self.assertEqual(opacity(mono="BRIGHTNESS", amounts={6: 0.5}), ["leaf.tga", False, 0.5, 0.75])
        self.assertEqual(opacity(mono="OPAQUE"), [None, None, None, 1.0])
        self.assertEqual(opacity(amounts={6: 0.0}), [None, None, None, 0.75])
        # An older Bitmap does not tell its channel.
        self.assertEqual(opacity(mono=None), ["leaf.tga", None, 1.0, 0.75])
        self.assertEqual(opacity(shader=None, mono=None), ["leaf.tga", None, 1.0, None])
        self.assertEqual(self.notes(), [])
        # A map that is not read leaves no invisible material behind.
        hidden = self.with_maps(import_max.SHADER_BLINN, {6: None}, (9, 6, 0.0), (10, 6, 0.1), opacity=0.0)
        self.assertEqual((hidden.get('transmap'), hidden.get('opacity')), (None, 1.0))
        self.assertEqual(self.notes(), ["opacity map is not imported; the material is opaque"])
        self.assertEqual(self.standard(import_max.SHADER_BLINN, (10, 6, 0.1), opacity=0.0).get('opacity'), 0.0)

    def test_physical_cutout_map(self):
        info = import_max.max_texmaps.TexmapInfo
        for found, expected in ((info(mono="ALPHA"), ["leaf.tga", True]), (info(mono="BRIGHTNESS"), ["leaf.tga", False]),
                                (info(mono="OPAQUE"), [None, None]), (None, ["leaf.tga", None])):
            block = pblock2((2, 23, (0.25, 0.5, 0.75, 1.0)), (10, 23, (1.0, 1.0, 1.0, 1.0)))
            block.keyed = {24: Node(0x0007)}
            with ExitStack() as stack:
                stub_chunk_access(stack)
                stack.enter_context(patch.object(import_max, "get_bitmap",
                                                 side_effect=lambda chunk: None if chunk is None else "leaf.tga"))
                stack.enter_context(patch.object(import_max, "texmap_info", return_value=found))
                material = import_max.get_physical_material([block])
            self.assertEqual([material.get('transmap'), material.get('transmap_alpha')], expected)
            self.assertEqual(material.get('opacity', 1.0), 1.0)

    def test_physical_maps_can_be_switched_off(self):
        keys = {1: 'bitmap', 2: 'glossmap', 4: 'shinmap', 5: 'metalmap', 16: 'glowmap', 17: 'emitmap', 21: 'normalmap',
                24: 'transmap'}
        # The special maps 21-24 have their switches after a gap.
        switches = {1: 151, 2: 152, 4: 154, 5: 155, 16: 166, 17: 167, 21: 180, 24: 183}

        def maps(*off):
            block = pblock2((2, 23, (0.25, 0.5, 0.75, 1.0)), (10, 23, (1.0, 1.0, 1.0, 1.0)), (50, 0, 1.0),
                            *((switch, 4, int(switch not in off)) for switch in switches.values()))
            block.keyed = {slot: Node(0x0007, data="%d.tga" % slot) for slot in keys}
            with ExitStack() as stack:
                stub_chunk_access(stack)
                stack.enter_context(patch.object(import_max, "get_bitmap", side_effect=lambda chunk: chunk and chunk.data))
                material = import_max.get_physical_material([block])
            return {slot: material.get(key) for slot, key in keys.items()}

        every = {slot: "%d.tga" % slot for slot in keys}
        self.assertEqual(maps(), every)
        for slot, switch in switches.items():
            self.assertEqual(maps(switch), {**every, slot: None})
        self.assertEqual(self.notes(), [])

    def test_only_strauss_is_metallic(self):
        # Parameter 5 of the extended block is the opacity falloff.
        self.assertIsNone(self.standard(import_max.SHADER_BLINN, (1, 2, self.GRAY), (10, 6, 0.25)).get('metallic'))
        strauss = self.standard(import_max.SHADER_STRAUSS, (0, 2, (0.75, 0.5, 0.25)), (1, 6, 0.5), (2, 6, 0.25))
        self.assertEqual(strauss.get('diffuse'), (0.75, 0.5, 0.25))
        self.assertEqual((strauss.get('shinines'), strauss.get('metallic')), (0.5, 0.25))
        self.assertIsNone(strauss.get('specular'))
        self.assertEqual(strauss.get('opacity'), 0.75)

    def test_strauss_metalness_map(self):
        def metalness(path="metal.tga", **settings):
            material = self.with_maps(import_max.SHADER_STRAUSS, {2: path}, (0, 2, self.GRAY), (2, 6, 0.25), **settings)
            return [material.get(key) for key in ('metalmap', 'metalmap_alpha', 'metalmap_amount', 'metallic')]

        self.assertEqual(metalness(), ["metal.tga", False, 1.0, 0.25])
        self.assertEqual(metalness(mono="ALPHA", amounts={2: 0.5}), ["metal.tga", True, 0.5, 0.25])
        self.assertEqual(metalness(mono="OPAQUE", amounts={2: 0.5}), [None, None, None, 0.625])
        self.assertEqual(metalness(enabled=0), [None, None, None, 0.25])
        self.assertEqual([note for note in self.notes() if "metalness" in note], [])
        self.assertEqual(metalness(None), [None, None, None, 0.25])
        self.assertIn("metalness map is not imported; the value is used", self.notes())

    def physical(self, maps=None, **values):
        values = {"reflectivity": 1.0, "roughness": 0.0, "inverted": 0, "metalness": 0.0, "transparency": 0.0, **values}
        block = pblock2((2, 23, (0.25, 0.5, 0.75, 1.0)), (3, 0, values["reflectivity"]), (4, 0, values["roughness"]),
                        (5, 4, values["inverted"]), (6, 0, values["metalness"]), (10, 23, (1.0, 1.0, 1.0, 1.0)),
                        (30, 0, values["transparency"]))
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "get_bitmap", return_value=None))
            block.keyed = maps or {}
            return import_max.get_physical_material([block])

    def test_physical_metal_is_opaque(self):
        metal = self.physical(metalness=1.0, roughness=0.25)
        self.assertEqual((metal.get('metallic'), metal.get('shinines')), (1.0, 0.75))
        self.assertEqual((metal.get('opacity', 1.0), metal.get('transmission')), (1.0, 0.0))
        self.assertEqual(metal.get('glossines'), 0.5)
        self.assertEqual(metal.get('diffuse'), (0.25, 0.5, 0.75))

    def test_physical_transparency_refracts(self):
        glass = self.physical(transparency=1.0)
        self.assertEqual((glass.get('transmission'), glass.get('opacity', 1.0), glass.get('metallic')), (1.0, 1.0, 0.0))

    def test_physical_roughness_may_be_inverted(self):
        self.assertEqual(self.physical(roughness=0.25, inverted=1).get('shinines'), 0.25)
        self.assertEqual(self.physical(reflectivity=0.5).get('glossines'), 0.25)
        self.assertEqual(self.notes(), [])
        self.assertIsNone(self.physical(roughness=0.25).get('shinmap_inverted'))
        self.assertTrue(self.physical(maps={5: Node(0x0008)}, inverted=1).get('shinmap_inverted'))
        self.assertEqual(self.notes(), ["metalness map is not imported; the value is used"])

    def test_physical_roughness_map(self):
        def roughness(found, inverted=0):
            material = import_max.Material()
            with ExitStack() as stack:
                stub_chunk_access(stack)
                stack.enter_context(patch.object(import_max, "get_map_image", return_value=found))
                import_max.set_physical_surface(material, pblock2((4, 0, 0.25), (5, 4, inverted)), {4: Node(0x0007)})
            return [material.get(key) for key in ('shinmap', 'shinmap_alpha', 'shinmap_inverted', 'shinines')]

        self.assertEqual(roughness(("rough.tga", "BRIGHTNESS")), ["rough.tga", False, None, 0.75])
        self.assertEqual(roughness(("rough.tga", "ALPHA"), inverted=1), ["rough.tga", True, True, 0.25])
        # Not every image tells its channel.
        self.assertEqual(roughness(("rough.tga", None)), ["rough.tga", None, None, 0.75])
        # 1 everywhere is fully rough, or fully glossy with the switch.
        self.assertEqual(roughness(("rough.tga", "OPAQUE")), [None, None, None, 0.0])
        self.assertEqual(roughness(("rough.tga", "OPAQUE"), inverted=1), [None, None, True, 1.0])
        self.assertEqual(self.notes(), [])
        self.assertEqual(roughness((None, None)), [None, None, None, 0.75])
        self.assertEqual(self.notes(), ["roughness map is not imported; the value is used"])

    def test_physical_metalness_map(self):
        def metalness(found, switch=1):
            material = import_max.Material()
            with ExitStack() as stack:
                stub_chunk_access(stack)
                stack.enter_context(patch.object(import_max, "get_map_image", return_value=found))
                import_max.set_physical_surface(material, pblock2((6, 0, 0.25), (155, 4, switch)), {5: Node(0x0007)})
            return [material.get(key) for key in ('metalmap', 'metalmap_alpha', 'metallic')]

        self.assertEqual(metalness(("metal.tga", "BRIGHTNESS")), ["metal.tga", False, 0.25])
        self.assertEqual(metalness(("metal.tga", "ALPHA")), ["metal.tga", True, 0.25])
        self.assertEqual(metalness(("metal.tga", "OPAQUE")), [None, None, 1.0])
        self.assertEqual(metalness((None, None), switch=0), [None, None, 0.25])
        self.assertEqual(self.notes(), [])
        self.assertEqual(metalness((None, None)), [None, None, 0.25])
        self.assertEqual(self.notes(), ["metalness map is not imported; the value is used"])

    def raytrace(self, level, glossiness):
        # The antialiasing block holds a quality, a switch, a threshold and another switch in 1-4.
        antialiasing = pblock2((1, 0, 0.5), (2, 4, 0), (3, 0, 0.1), (4, 4, 1))
        colors = Node(0x0001, [legacy_parameter(14, (1.0, 1.0, 1.0)), legacy_parameter(15, level),
                               legacy_parameter(16, glossiness), legacy_parameter(17, 0.25)])
        engine = Node(0x0001, refs=[Node(0x0001, refs=[Node(0x0001)])])
        with ExitStack() as stack:
            stub_chunk_access(stack)
            return import_max.get_raytrace_material([colors, None, engine, engine, None, antialiasing])

    def test_raytrace_highlight(self):
        material = self.raytrace(0.5, 0.75)
        self.assertEqual((material.get('glossines'), material.get('shinines')), (0.5, 0.75))
        self.assertEqual((material.get('metallic', 0.0), material.get('opacity', 1.0)), (0.0, 1.0))
        bright = self.raytrace(1.5, 1.25)
        self.assertEqual((bright.get('glossines'), bright.get('shinines')), (1.0, 1.0))
        self.assertEqual(self.notes(), [])

    def test_unread_maps_are_reported(self):
        def notes():
            texts = self.notes()
            max_report.clear()
            return texts

        self.with_maps(import_max.SHADER_BLINN, {1: None, 8: None}, (9, 6, 0.0), (10, 6, 0.1))
        self.assertEqual(notes(), ["diffuse map (Stub) is not imported; the color is used",
                                   "bump map (Stub) is not imported; the surface is smooth"])
        self.with_maps(import_max.SHADER_BLINN, {1: None, 8: None}, (9, 6, 0.0), (10, 6, 0.1), enabled=0)
        self.with_maps(import_max.SHADER_BLINN, {}, (9, 6, 0.0), (10, 6, 0.1))
        self.assertEqual(notes(), [])
        self.physical(maps={1: Node(0x0007), 2: Node(0x0007), 21: Node(0x0007), 24: Node(0x0007, guid=0x240)})
        self.assertEqual(notes(), ["base color map (Stub) is not imported; the color is used",
                                   "reflectivity map (Stub) is not imported; the value is used",
                                   "bump map (Stub) is not imported; the surface is smooth",
                                   "cutout map (Stub) names no image; the material is opaque"])
        self.physical(maps={3: Node(0x0007)})
        self.assertEqual(notes(), [])

    def test_unsupported_material_is_reported(self):
        obj = SimpleNamespace(data=SimpleNamespace(materials=[]))
        with ExitStack() as stack:
            stub_chunk_access(stack)
            import_max.adjust_material(None, obj, Node(0x0001, guid=0x1234, super_id=0xC00))
            import_max.adjust_material(None, obj, None)
        self.assertEqual(self.notes(), ["Stub is not supported; the object gets no material from it"])

    def test_arnold_roughness_is_the_specular_one(self):
        def socket(name, value):
            return Node(0x0001, [Node(1, data=name.encode("UTF-16-LE")), Node(3, data=bytes(6) + f32(value))])

        tree = [socket("diffuse_roughness", 0.0), socket("specular_roughness", 0.25), socket("metalness", 1.0)]
        with ExitStack() as stack:
            stub_chunk_access(stack)
            material = import_max.get_standard_surface([None, Node(0x0002, refs=tree)])
        self.assertEqual((material.get('shinines'), material.get('metallic')), (0.75, 1.0))

    def test_nodes(self):
        material = import_max.Material()
        for key, value in {'shinines': 0.75, 'metallic': 1.0, 'transmission': 0.5}.items():
            material.set(key, value)
        obj = bpy.data.objects.new("ball", bpy.data.meshes.new("ball"))
        self.addCleanup(bpy.data.meshes.remove, obj.data)
        target = bpy.data.materials.new("ball")
        self.addCleanup(bpy.data.materials.remove, target)
        import_max.build_material(None, obj, target, material)
        inputs = next(node for node in target.node_tree.nodes if node.type == 'BSDF_PRINCIPLED').inputs
        self.assertEqual([inputs[name].default_value for name in ('Roughness', 'Metallic', 'Transmission Weight', 'Alpha')],
                         [0.25, 1.0, 0.5, 1.0])

    def test_specular_nodes(self):
        image = bpy.data.images.new("shine", 4, 4)
        self.addCleanup(bpy.data.images.remove, image)
        obj = bpy.data.objects.new("ball", bpy.data.meshes.new("ball"))
        self.addCleanup(bpy.data.meshes.remove, obj.data)

        class Resolver:
            def load(self, texture, data=False):
                return image if texture == "shine.tga" else None

        for path, linked in ((None, False), ("missing.tga", False), ("shine.tga", True)):
            material = import_max.Material()
            material.set('glossines', 0.25)
            material.set('levelmap', path)
            target = bpy.data.materials.new("ball")
            self.addCleanup(bpy.data.materials.remove, target)
            import_max.build_material(Resolver(), obj, target, material)
            level = next(node for node in target.node_tree.nodes if node.type == 'BSDF_PRINCIPLED').inputs['Specular IOR Level']
            self.assertEqual((level.default_value, level.is_linked), (0.25, linked))
            if linked:
                self.assertEqual(level.links[0].from_node.image, image)

    def test_highlight_map_nodes(self):
        images = {name: bpy.data.images.new(name, 4, 4, alpha=True) for name in ("wall.tga", "gloss.tga")}
        for image in images.values():
            self.addCleanup(bpy.data.images.remove, image)
        obj = bpy.data.objects.new("ball", bpy.data.meshes.new("ball"))
        self.addCleanup(bpy.data.meshes.remove, obj.data)
        loads = []

        def load(texture, data=False):
            loads.append((texture, data))
            return images.get(texture)

        built = []

        def build(**values):
            loads.clear()
            material = import_max.Material()
            for key, value in {'bitmap': "wall.tga", 'shinines': 0.5, 'glossines': 0.25, **values}.items():
                material.set(key, value)
            target = bpy.data.materials.new("ball")
            self.addCleanup(bpy.data.materials.remove, target)
            import_max.build_material(SimpleNamespace(load=load), obj, target, material)
            built.append(target)
            nodes = target.node_tree.nodes
            return next(node for node in nodes if node.type == 'BSDF_PRINCIPLED').inputs, nodes

        # The alpha of the base color image: one image node for both, and its colors stay colors.
        inputs, nodes = build(levelmap="wall.tga", levelmap_alpha=True)
        link = inputs['Specular IOR Level'].links[0]
        self.assertEqual((link.from_socket.name, link.from_node), ("Alpha", inputs['Base Color'].links[0].from_node))
        self.assertEqual(loads, [("wall.tga", False)])
        # A glossiness becomes a roughness: 1 - (0.5 * 0.75 + 0.25 * map).
        inputs, nodes = build(shinmap="gloss.tga", shinmap_inverted=True, shinmap_amount=0.25)
        scale = inputs['Roughness'].links[0].from_node
        self.assertEqual((scale.operation, scale.inputs[1].default_value, scale.inputs[2].default_value),
                         ('MULTIPLY_ADD', -0.25, 0.625))
        self.assertEqual((scale.inputs[0].links[0].from_node.image, scale.inputs[0].links[0].from_socket.name),
                         (images["gloss.tga"], "Color"))
        self.assertEqual(loads, [("wall.tga", False), ("gloss.tga", True)])
        # The opacity takes the channel its Bitmap is set to.
        for channel, socket in ((True, "Alpha"), (False, "Color")):
            for name in ("wall.tga", "gloss.tga"):
                inputs, nodes = build(transmap=name, transmap_alpha=channel)
                link = inputs['Alpha'].links[0]
                self.assertEqual((link.from_socket.name, link.from_node.image), (socket, images[name]))
                self.assertEqual(link.from_node == inputs['Base Color'].links[0].from_node, channel and name == "wall.tga")
                self.assertEqual(loads[1:], [] if channel and name == "wall.tga" else [(name, not channel)])
        # An unused value of 0 does not hide the object when the image is missing, or in Solid view.
        for name, value, expected in (("missing.tga", 0.0, 1.0), ("gloss.tga", 0.0, 1.0), ("missing.tga", 0.5, 0.5),
                                      (None, 0.0, 0.0)):
            inputs, nodes = build(transmap=name, opacity=value)
            self.assertEqual((inputs['Alpha'].is_linked, inputs['Alpha'].default_value), (name == "gloss.tga", expected))
            self.assertEqual(built[-1].diffuse_color[3], expected)
        inputs, nodes = build(transmap="gloss.tga", transmap_alpha=False, transmap_amount=0.25, opacity=0.0)
        self.assertEqual([number.default_value for number in inputs['Alpha'].links[0].from_node.inputs][1:], [0.25, 0.0])
        # Where that is not known, it is the alpha of the base color image, or of an image that has one.
        inputs, nodes = build(transmap="wall.tga")
        self.assertEqual(inputs['Alpha'].links[0].from_socket.name, "Alpha")
        for depth, socket in ((32, "Alpha"), (24, "Color")):
            stand_in = SimpleNamespace(channels=4, depth=depth)
            with patch.object(import_max.max_texmaps, "add_input_image") as add, \
                    patch.object(import_max.max_texmaps, "link_number") as link_number:
                import_max.link_number_map(SimpleNamespace(load=lambda path, data: stand_in), None,
                                           SimpleNamespace(get={'transmap': "leaf.tga"}.get), 'transmap', "Alpha", 1.0, [])
            self.assertIs(add.call_args[0][2], stand_in)
            self.assertEqual(link_number.call_args[0][3], socket == "Alpha")
        # A roughness map drives the input as it is, and a missing one leaves the value.
        inputs, nodes = build(shinmap="gloss.tga")
        self.assertEqual(inputs['Roughness'].links[0].from_node.type, 'TEX_IMAGE')
        inputs, nodes = build(shinmap="missing.tga", shinmap_inverted=True)
        self.assertEqual((inputs['Roughness'].is_linked, inputs['Roughness'].default_value), (False, 0.5))


class EmissionTests(unittest.TestCase):
    """Self-illumination needs its switch, amount and color, not the color alone."""

    BLUE = (0.0, 0.25, 1.0)
    GRAY = (0.5, 0.5, 0.5)

    def setUp(self):
        max_report.clear()

    def tearDown(self):
        max_report.clear()

    def notes(self):
        return [entry[3] for entry in max_report.entries()]

    def emission(self, material):
        return material.get('emissive'), material.get('emission_strength'), bool(material.get('emission_from_base'))

    def standard(self, shader, parameters, mask=0, maps=None):
        given = {parameter[0] for parameter in parameters}
        for index in (import_max.GLOSSINESS_IDS[shader], import_max.SPECULAR_LEVEL_IDS.get(shader)):
            if index is not None and index not in given:
                parameters = (*parameters, (index, 6, 0.1))
        texmaps = Node(0x0005, [Node(import_max.TEXMAP_ENABLED, data=u32(mask))], guid=import_max.LEGACY_TEXMAPS,
                       keyed=maps or {})
        extended = pblock2((1, 6, 1.0), (2, 2, self.GRAY), (5, 6, 0.0), (6, 0, 1.5))
        refs = [None, texmaps, Node(0x0006, guid=shader, refs=[pblock2(*parameters)]), None, extended]
        with ExitStack() as stack:
            stub_chunk_access(stack)
            return import_max.get_standard_material(refs)

    def blinn(self, use_color, amount, color, **kwargs):
        return self.standard(0x38, ((1, 2, self.GRAY), (6, 4, use_color), (7, 6, amount), (8, 2, color)), **kwargs)

    def test_amount_shines_in_the_diffuse_color(self):
        self.assertEqual(self.emission(self.blinn(0, 0.75, (0.0, 0.0, 0.0))), (self.GRAY, 0.75, True))
        # 3ds Max ignores the color while its switch is off.
        self.assertEqual(self.emission(self.blinn(0, 0.75, self.BLUE)), (self.GRAY, 0.75, True))
        self.assertEqual(self.emission(self.blinn(0, 0.0, self.BLUE)), (None, None, False))

    def test_color_ignores_the_amount(self):
        self.assertEqual(self.emission(self.blinn(1, 0.0, self.BLUE)), (self.BLUE, 1.0, False))
        self.assertEqual(self.emission(self.blinn(1, 1.0, self.BLUE)), (self.BLUE, 1.0, False))
        self.assertEqual(self.emission(self.blinn(1, 1.0, (0.0, 0.0, 0.0))), (None, None, False))

    def test_other_shaders_keep_the_values_elsewhere(self):
        # Parameter 8 is Blinn's color, but a diffuse level or a translucent color here.
        oren = ((1, 2, self.GRAY), (3, 2, self.BLUE), (4, 6, 0.5), (8, 6, 1.0))
        self.assertEqual(self.emission(self.standard(0x2857F421, oren + ((13, 4, 1),))), (self.BLUE, 1.0, False))
        self.assertEqual(self.emission(self.standard(0x2857F421, oren + ((13, 4, 0),))), (self.GRAY, 0.5, True))
        anisotropic = ((1, 2, self.GRAY), (3, 2, self.BLUE), (6, 6, 0.0), (8, 6, 0.5), (14, 4, 0))
        self.assertEqual(self.emission(self.standard(0x2857F460, anisotropic)), (None, None, False))
        translucent = ((1, 2, self.GRAY), (3, 2, (0.0, 0.0, 0.0)), (4, 6, 0.0), (8, 2, self.GRAY), (13, 4, 0))
        self.assertEqual(self.emission(self.standard(0x2857F480, translucent)), (None, None, False))
        self.assertEqual(self.emission(self.standard(0x2857F450, ((0, 2, self.GRAY), (1, 6, 0.5)))), (None, None, False))
        self.assertEqual(self.notes(), [])

    def test_map_and_animated_amount_are_reported(self):
        glow = Node(0x0007, guid=0x240, super_id=0xC10)
        material = self.blinn(0, 1.0, (0.0, 0.0, 0.0), mask=1 << 5, maps={11: glow})
        self.assertEqual(self.emission(material), (None, None, False))
        self.assertTrue(any("self-illumination map is not imported" in text for text in self.notes()))
        max_report.clear()
        # A map that is switched off changes nothing.
        self.assertEqual(self.emission(self.blinn(0, 1.0, (0.0, 0.0, 0.0), maps={11: glow})), (self.GRAY, 1.0, True))
        self.assertEqual(self.notes(), [])
        animated = self.standard(0x38, ((1, 2, self.GRAY), (6, 4, 0), (7, 6), (8, 2)))
        self.assertEqual(self.emission(animated), (None, None, False))
        self.assertEqual(self.notes(), ["animated self-illumination is not imported"])

    def mapped(self, use_color, amount, color, path="glow.tga", mono="BRIGHTNESS", mix=1.0):
        """[amount map, color map, share of the map, color, strength, shines in the diffuse color]"""
        slot = Node(0x0007)
        info = import_max.max_texmaps.TexmapInfo(mono=mono)
        with patch.object(import_max, "texmap_info", side_effect=lambda texmap: info if texmap is slot else None), \
                patch.object(import_max, "texmap_path", side_effect=lambda found: path if found is info else None), \
                patch.object(import_max, "get_texmap_amount", return_value=mix):
            material = self.blinn(use_color, amount, color, mask=1 << 5, maps={11: slot})
        glow, emit = material.get('glowmap'), material.get('emitmap')
        return [glow, emit, material.get(('glowmap' if glow else 'emitmap') + '_amount'), *self.emission(material)]

    def test_map_replaces_the_amount_or_the_color(self):
        self.assertEqual(self.mapped(0, 0.0, self.BLUE), ["glow.tga", None, 1.0, self.GRAY, 0.0, True])
        self.assertEqual(self.mapped(0, 0.25, self.BLUE, mix=0.5), ["glow.tga", None, 0.5, self.GRAY, 0.25, True])
        self.assertEqual(self.mapped(1, 0.0, self.BLUE), [None, "glow.tga", 1.0, self.BLUE, 1.0, False])
        # Black is the default color, and a map replaces it.
        black = (0.0, 0.0, 0.0)
        self.assertEqual(self.mapped(1, 0.5, black, mix=0.5), [None, "glow.tga", 0.5, black, 1.0, False])
        # Without an alpha source the alpha is 1 everywhere, so no image is needed.
        self.assertEqual(self.mapped(0, 0.0, self.BLUE, mono="OPAQUE"), [None, None, None, self.GRAY, 1.0, True])
        self.assertEqual(self.mapped(0, 0.5, self.BLUE, mono="OPAQUE", mix=0.5), [None, None, None, self.GRAY, 0.75, True])
        # A map with an amount of 0 leaves the values.
        self.assertEqual(self.mapped(0, 0.5, self.BLUE, mix=0.0), [None, None, None, self.GRAY, 0.5, True])
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.mapped(0, 0.5, self.BLUE, path=None), [None, None, None, None, None, False])
        self.assertEqual(self.notes(), ["self-illumination map is not imported; the material does not glow"])

    def test_older_layout_has_no_color(self):
        slot = Node(0x0007)
        texmaps = Node(0x0005, [Node(import_max.TEXMAP_ENABLED, data=u32(1 << 5))], guid=import_max.LEGACY_TEXMAPS,
                       keyed={11: slot})
        info = import_max.max_texmaps.TexmapInfo()
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "texmap_info", side_effect=lambda texmap: texmap and info))
            stack.enter_context(patch.object(import_max, "texmap_path", side_effect=lambda found: found and "glow.tga"))
            material = import_max.get_legacy_standard_material([legacy_block({5: 0.5}), texmaps])
        self.assertEqual([material.get(key) for key in ('glowmap', 'glowmap_alpha', 'emission_strength')],
                         ["glow.tga", None, 0.5])
        self.assertTrue(material.get('emission_from_base'))

    def physical(self, weight, color, luminance=1500.0, kelvin=6500.0, maps=None, switches=()):
        """The emission; ``maps`` gives {slot: what get_map_image finds}."""
        material = self.last = import_max.Material()
        # 31 is the transparency color, white by default.
        block = pblock2((31, 23, (1.0, 1.0, 1.0, 1.0)), (50, 0, weight), (51, 23, (*color, 1.0)),
                        (52, 0, luminance), (54, 0, kelvin), *switches)
        with patch.object(import_max, "get_map_image", side_effect=lambda found: found):
            import_max.set_physical_emission(material, block, maps or {})
        return self.emission(material)

    def test_physical_material(self):
        self.assertEqual(self.physical(0.0, (1.0, 1.0, 1.0)), (None, None, False))
        self.assertEqual(self.physical(1.0, (0.0, 0.0, 0.0)), (None, None, False))
        self.assertEqual(self.physical(1.0, self.BLUE), (self.BLUE, 1.0, False))
        self.assertEqual(self.physical(0.5, self.BLUE, luminance=3000.0), (self.BLUE, 1.0, False))
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.physical(1.0, self.BLUE, kelvin=10000.0)[1], 1.0)
        self.assertEqual(self.physical(0.0, self.BLUE, maps={16: (None, None)}), (self.BLUE, 0.0, False))
        self.assertEqual(self.notes(), ["emission color temperature of 10000 K is not applied",
                                        "emission map is not imported; the material does not glow"])

    def test_physical_maps(self):
        def maps():
            return [self.last.get(key) for key in ('glowmap', 'glowmap_scale', 'glowmap_alpha', 'emitmap')]

        weight, color = ("weight.tga", "ALPHA"), ("color.tga", "BRIGHTNESS")
        # A map replaces the weight, but not the luminance.
        self.assertEqual(self.physical(0.0, self.BLUE, luminance=3000.0, maps={16: weight}), (self.BLUE, 2.0, False))
        self.assertEqual(maps(), ["weight.tga", 2.0, True, None])
        self.assertEqual(self.physical(0.5, (0.0, 0.0, 0.0), maps={17: color})[1], 0.5)
        self.assertEqual(maps(), [None, None, None, "color.tga"])
        self.physical(0.0, self.BLUE, maps={16: weight, 17: color})
        self.assertEqual(maps(), ["weight.tga", 1.0, True, "color.tga"])
        self.assertEqual(self.physical(0.0, self.BLUE, maps={16: ("weight.tga", "OPAQUE")}), (self.BLUE, 1.0, False))
        self.assertEqual(maps(), [None, None, None, None])
        # The weight is 0, or a map is switched off (150 + its slot).
        self.assertEqual(self.physical(0.0, self.BLUE, maps={17: color}), (None, None, False))
        self.assertEqual(self.physical(0.0, self.BLUE, maps={16: weight}, switches=((166, 4, 0),)), (None, None, False))
        self.assertEqual(self.physical(1.0, self.BLUE, maps={17: color}, switches=((167, 4, 0),)), (self.BLUE, 1.0, False))
        self.assertEqual(maps(), [None, None, None, None])
        self.assertEqual(self.notes(), [])

    def raytrace(self, use_color, amount, color):
        def entry(index, kind, data):
            return Node(0x0002, [Node(0x0003, data=u32(index)), Node(kind, data=data)])

        material = import_max.Material()
        material.set('diffuse', self.GRAY)
        import_max.set_raytrace_luminosity(material, Node(0x0001, [
            Node(0x0001, data=u32(82)), entry(7, 0x0102, color), entry(8, 0x0100, struct.pack("<f", amount)),
            entry(9, 0x0104, u32(use_color))]))
        return self.emission(material)

    def test_raytrace_material(self):
        self.assertEqual(self.raytrace(1, 0.5, self.BLUE), (self.BLUE, 1.0, False))
        self.assertEqual(self.raytrace(1, 0.5, (0.0, 0.0, 0.0)), (None, None, False))
        self.assertEqual(self.raytrace(0, 0.5, self.BLUE), (self.GRAY, 0.5, True))

    def test_vray_material(self):
        def vray(color, multiplier, **maps):
            material = self.last = import_max.Material()
            block = pblock2((0x33, 2, (1.0, 1.0, 1.0)), (0x51, 2, color), (0x52, 4, 1), (0x53, 0, multiplier))
            with patch.object(import_max, "get_map_image", side_effect=lambda path: (path or None, None)):
                import_max.set_vray_self_illumination(material, block, maps.get("map"))
            return self.emission(material)

        self.assertEqual(vray((0.0, 0.0, 0.0), 1.0), (None, None, False))
        self.assertEqual(vray(self.BLUE, 2.5), (self.BLUE, 2.5, False))
        # A map replaces the color, which is black by default, but not the multiplier.
        self.assertEqual(vray((0.0, 0.0, 0.0), 2.5, map="glow.tga")[1:], (2.5, False))
        self.assertEqual(self.last.get('emitmap'), "glow.tga")
        self.assertEqual(self.notes(), [])
        self.assertEqual(vray(self.BLUE, 2.5, map="")[1:], (0.0, False))
        self.assertEqual(self.notes(), ["emission map is not imported; the material does not glow"])

    def arnold(self, **sockets):
        tree = []
        for name, value in sockets.items():
            linked = isinstance(value, Node)
            data = b"" if linked else struct.pack("<%df" % len(value), *value)
            tree.append(Node(0x0001, [Node(1, data=name.replace("__", ".").encode("UTF-16-LE")),
                                      Node(3, data=bytes(6) + data)], refs=[value] if linked else []))
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "get_texmap", side_effect=lambda chunk: chunk.keyed["file"]))
            self.last = import_max.get_standard_surface([None, Node(0x0002, refs=tree)])
            return self.emission(self.last)

    def test_arnold_weight_is_the_strength(self):
        white = (1.0, 1.0, 1.0)
        self.assertEqual(self.arnold(emission=(0.0,), emission_color=white), (white, 0.0, False))
        self.assertEqual(self.arnold(emission=(2.0,), emission_color=self.BLUE), (self.BLUE, 2.0, False))
        image = Node(0x0009, keyed={"file": "map.tga"})
        other = Node(0x0009, keyed={"file": None})
        self.assertEqual(self.arnold(emission=(2.0,), emission_color__shader=other)[1], 0.0)
        self.assertEqual(self.notes(), ["emission map is not imported; the material does not glow"])
        max_report.clear()
        # A shader replaces the value of its socket.
        self.assertEqual(self.arnold(emission=(2.0,), emission_color__shader=image)[1], 2.0)
        self.assertEqual([self.last.get(key) for key in ('emitmap', 'glowmap')], ["map.tga", None])
        self.assertEqual(self.arnold(emission=(0.0,), emission__shader=image, emission_color=self.BLUE)[1], 1.0)
        self.assertEqual([self.last.get(key) for key in ('emitmap', 'glowmap')], [None, "map.tga"])
        self.arnold(emission=(0.0,), emission_color__shader=other, metalness=(0.5,), metalness__shader=image)
        self.assertEqual([self.last.get(key) for key in ('metalmap', 'metallic')], ["map.tga", 0.5])
        self.assertEqual(self.notes(), [])
        self.arnold(metalness=(0.5,), metalness__shader=other)
        self.assertEqual([self.last.get(key) for key in ('metalmap', 'metallic')], [None, 0.5])
        self.assertEqual(self.notes(), ["metalness map is not imported; the value is used"])

    def build(self, resolver=None, **values):
        material = import_max.Material()
        for key, value in values.items():
            material.set(key, value)
        obj = bpy.data.objects.new("lamp", bpy.data.meshes.new("lamp"))
        self.addCleanup(bpy.data.meshes.remove, obj.data)
        target = bpy.data.materials.new("lamp")
        self.addCleanup(bpy.data.materials.remove, target)
        import_max.build_material(resolver, obj, target, material)
        return next(node for node in target.node_tree.nodes if node.type == 'BSDF_PRINCIPLED').inputs

    def test_nodes_glow_with_the_strength(self):
        plain = self.build(diffuse=self.GRAY)
        self.assertEqual(plain['Emission Strength'].default_value, 0.0)
        lamp = self.build(diffuse=self.GRAY, emissive=self.BLUE, emission_strength=2.5)
        self.assertEqual(lamp['Emission Strength'].default_value, 2.5)
        self.assertEqual(tuple(lamp['Emission Color'].default_value), (*self.BLUE, 1.0))
        self.assertFalse(lamp['Emission Color'].is_linked)

    def test_amount_uses_the_diffuse_map(self):
        image = bpy.data.images.new("sign", 4, 4)
        self.addCleanup(bpy.data.images.remove, image)
        resolver = SimpleNamespace(load=lambda path, data=False: image)
        sign = dict(diffuse=self.GRAY, bitmap="sign.tga", emissive=self.GRAY, emission_strength=0.75)
        for tint, source in ((None, 'TEX_IMAGE'), (((0.5, 0.0, 0.0), (0.0, 0.5, 0.0), (0.0, 0.0, 0.5)), 'MIX')):
            inputs = self.build(resolver, emission_from_base=True, tint=tint, **sign)
            self.assertEqual(inputs['Emission Color'].links[0].from_socket, inputs['Base Color'].links[0].from_socket)
            self.assertEqual(inputs['Emission Color'].links[0].from_node.type, source)
            self.assertEqual(inputs['Emission Strength'].default_value, 0.75)
        # A self-illumination color of its own does not take the map.
        self.assertFalse(self.build(resolver, **sign)['Emission Color'].is_linked)

    def test_map_nodes(self):
        images = {name: bpy.data.images.new(name, 4, 4, alpha=True) for name in ("sign.tga", "glow.tga")}
        for image in images.values():
            self.addCleanup(bpy.data.images.remove, image)
        loads = []

        def load(texture, data=False):
            loads.append((texture, data))
            return images.get(texture)

        def build(**values):
            loads.clear()
            return self.build(SimpleNamespace(load=load), diffuse=self.GRAY, bitmap="sign.tga", **values)

        amount = dict(emissive=self.GRAY, emission_from_base=True, emission_strength=0.5)
        # The brightness of the map times the base color. It is light, so it is read as a color.
        inputs = build(glowmap="glow.tga", glowmap_alpha=False, **amount)
        link = inputs['Emission Strength'].links[0]
        self.assertEqual((link.from_node.image, link.from_socket.name), (images["glow.tga"], "Color"))
        self.assertEqual(inputs['Emission Color'].links[0].from_node, inputs['Base Color'].links[0].from_node)
        self.assertEqual(loads, [("sign.tga", False), ("glow.tga", False)])
        # Colors must not vanish where an unused alpha is 0.
        self.assertEqual(images["glow.tga"].alpha_mode, 'CHANNEL_PACKED')
        for alpha, socket in ((True, "Alpha"), (False, "Color")):
            inputs = build(glowmap="sign.tga", glowmap_alpha=alpha, **amount)
            link = inputs['Emission Strength'].links[0]
            self.assertEqual((link.from_node, link.from_socket.name), (inputs['Base Color'].links[0].from_node, socket))
            self.assertEqual(loads, [("sign.tga", False)])
        # 0.5 * 0.75 + 0.25 * map
        numbers = build(glowmap="glow.tga", glowmap_amount=0.25, **amount)['Emission Strength'].links[0].from_node
        self.assertEqual([number.default_value for number in numbers.inputs][1:], [0.25, 0.375])
        # A Physical material multiplies the map by a luminance, which may exceed 1.
        numbers = build(glowmap="glow.tga", glowmap_scale=4.0, emissive=self.BLUE,
                        emission_strength=4.0)['Emission Strength'].links[0].from_node
        self.assertEqual([number.default_value for number in numbers.inputs][1:], [4.0, 0.0])
        self.assertFalse(numbers.use_clamp)
        # A color map, whole or mixed with the color.
        inputs = build(emitmap="glow.tga", emissive=self.BLUE, emission_strength=2.0)
        self.assertEqual(inputs['Emission Color'].links[0].from_node.image, images["glow.tga"])
        self.assertEqual(inputs['Emission Strength'].default_value, 2.0)
        inputs = build(emitmap="glow.tga", emitmap_amount=0.25, emissive=self.BLUE, emission_strength=1.0)
        mix = inputs['Emission Color'].links[0].from_node
        self.assertEqual((mix.type, mix.inputs[0].default_value), ('MIX', 0.25))
        self.assertEqual(tuple(mix.inputs[6].default_value), (*self.BLUE, 1.0))
        self.assertEqual(mix.inputs[7].links[0].from_node.image, images["glow.tga"])
        # A missing image is black, so only the part of the value that the map leaves shines.
        for rest in (0.0, 0.25):
            inputs = build(glowmap="missing.tga", glowmap_amount=1.0 - rest, **amount)
            self.assertFalse(inputs['Emission Strength'].is_linked)
            self.assertEqual(inputs['Emission Strength'].default_value, 0.5 * rest)
            inputs = build(emitmap="missing.tga", emitmap_amount=1.0 - rest, emissive=self.BLUE, emission_strength=1.0)
            self.assertFalse(inputs['Emission Color'].is_linked)
            self.assertEqual(tuple(inputs['Emission Color'].default_value), (*(rest * value for value in self.BLUE), 1.0))
        # Metalness is a number like the roughness; a missing image leaves its value.
        inputs = build(metalmap="glow.tga", metalmap_alpha=False, metallic=0.25)
        self.assertEqual(inputs['Metallic'].links[0].from_socket.name, "Color")
        self.assertEqual(loads, [("sign.tga", False), ("glow.tga", True)])
        self.assertEqual(build(metalmap="missing.tga", metallic=0.25)['Metallic'].default_value, 0.25)


class VRayMaterialTests(unittest.TestCase):
    """VRayMtl maps: the slot order, switches and amounts, and VRayBitmap and Mix in them."""

    GRAY = (0.5, 0.5, 0.5)
    BLUE = (0.0, 0.25, 1.0)
    FLOOR, WALL = b"floor-asset-guid", b"wall-asset-guid."

    def setUp(self):
        max_report.clear()
        self.addCleanup(max_report.clear)

    def notes(self):
        return [entry[3] for entry in max_report.entries()]

    def image(self, asset=FLOOR, tiling=(1.0, 1.0)):
        """A VRayBitmap with the references 3ds Max 2026 saves."""
        block = pblock2((1, 0, 1.0), (2, 1, 4), (9, 0, 1.0), (16, 4, 0))
        block.children.append(Node(0x000F, [Node(0x0002, data=asset)]))
        placement = Node(0x0001, guid=0x0100, super_id=0xC20,
                         refs=[legacy_block({0: 0.0, 1: 0.0, 2: tiling[0], 3: tiling[1], 12: 0.0})])
        return Node(0x0001, guid=import_max.max_texmaps.VRAY_BITMAP, super_id=0xC10, refs=[
            block, pblock2((10, 1, 1000)), placement, pblock2((15, 0, 1.0)), Node(0x0001, guid=0x0100, super_id=0xC40),
            pblock2((41, 1, 0))])

    def mix(self, amount, inner, color=BLUE):
        block = pblock2((0, 6, amount), (3, 4, 0), (4, 2, (0.0, 0.0, 0.0)), (5, 2, color), (9, 4, 1), (10, 4, 1), (11, 4, 1))
        return Node(0x0001, guid=0x0230, super_id=0xC10, refs=[block, inner, None, None, None])

    def other(self):
        return Node(0x0001, guid=0x0234, super_id=0xC10)

    def material(self, maps, *settings, opacity=0.0):
        """The material with ``maps`` {slot: map}; ``settings`` are records of the block of the maps."""
        surface = pblock2((1, 2, self.GRAY), (2, 2, self.BLUE), (3, 0, 0.75), (6, 0, 1.0), (9, 0, 1.6), (0x19, 0, 0.0),
                          (0x1D, 0, opacity), (0x51, 2, (0.0, 0.0, 0.0)), (0x53, 0, 1.0))
        refs = {0: None, 1: surface, 4: pblock2(*settings), 5: pblock2((0x29, 0, 0.25)),
                **{7 + slot: texmap for slot, texmap in maps.items()}}
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "META_DATA", {self.FLOOR: "X:\\floor.jpg", self.WALL: "X:\\wall.jpg"}))
            return import_max.get_vray_material(refs)

    def test_floor_with_a_mixed_vray_bitmap(self):
        # The floor of issue #15: 88% image and 12% of a gray, tiled by its placement.
        material = self.material({0: self.mix(0.12, self.image(tiling=(0.000333, 0.00025)), (0.632, 0.632, 0.632))},
                                 (0x96, 4, 1), (0xC8, 0, 100.0))
        self.assertEqual(material.get('bitmap'), "X:\\floor.jpg")
        color, weight = material.get('mix')
        self.assertAlmostEqual(weight, 0.12, places=6)
        self.assertAlmostEqual(color[0], 0.632, places=6)
        for value, expected in zip(material.get('bitmap_placement').tiling, (0.000333, 0.00025), strict=True):
            self.assertAlmostEqual(value, expected, places=8)
        self.assertEqual(material.get('diffuse'), self.GRAY)
        self.assertEqual(self.notes(), [])

    def test_slot_order(self):
        material = self.material({0: self.image(), 1: self.image(self.WALL)})
        self.assertEqual([material.get(key) for key in ('bitmap', 'glossmap', 'shinmap', 'transmap')],
                         ["X:\\floor.jpg", "X:\\wall.jpg", None, None])
        material = self.material({4: self.image(), 12: self.image(self.WALL)}, (0xCC, 0, 50.0))
        self.assertEqual([material.get(key) for key in ('bitmap', 'glossmap', 'shinmap', 'transmap')],
                         [None, None, "X:\\floor.jpg", "X:\\wall.jpg"])
        # The slot holds a glossiness, like the value beside it.
        self.assertEqual([material.get(key) for key in ('shinmap_inverted', 'shinmap_amount', 'shinines')], [True, 0.5, 0.75])
        self.assertEqual([material.get(key) for key in ('transmap_inverted', 'transmap_amount', 'transmap_alpha')],
                         [False, 1.0, None])
        material = self.material({17: self.image()})
        self.assertEqual((material.get('emitmap'), material.get('emission_strength')), ("X:\\floor.jpg", 1.0))
        self.assertEqual(self.notes(), [])

    def test_switches_and_amounts(self):
        every = {slot: self.image() for slot in (0, 1, 3, 4, 12, 17)}
        off = self.material(every, *((0x96 + slot, 4, 0) for slot in every))
        keys = ('bitmap', 'glossmap', 'bumpmap', 'shinmap', 'transmap', 'emitmap')
        self.assertEqual([off.get(key) for key in keys], [None] * 6)
        none = self.material(every, *((0xC8 + slot, 0, 0.0) for slot in every if slot != 17), (0x96 + 17, 4, 0))
        self.assertEqual([none.get(key) for key in keys], [None] * 6)
        # The rest of the diffuse amount is the diffuse color.
        self.assertEqual(self.material({0: self.image()}, (0xC8, 0, 75.0)).get('mix'), (self.GRAY, 0.25))
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.material({1: self.image()}, (0xC9, 0, 50.0)).get('glossmap'), "X:\\floor.jpg")
        self.assertEqual(self.notes(), ["the reflection map is used without its amount and the colors mixed into it"])

    def test_bump(self):
        # An image is a height map. The amount of the bump slot is 30% by default.
        material = self.material({3: self.image(tiling=(2.0, 4.0))})
        self.assertEqual((material.get('bumpmap'), material.get('bump_amount')), ("X:\\floor.jpg", 0.3))
        self.assertEqual(material.get('bumpmap_placement').tiling, (2.0, 4.0))
        self.assertIsNone(material.get('normalmap'))
        half = self.material({3: self.mix(0.5, self.image())}, (0xCB, 0, 50.0))
        self.assertEqual(half.get('bump_amount'), 0.25)
        normal_bump = Node(0x0001, guid=import_max.max_texmaps.NORMAL_BUMP, super_id=0xC10,
                           refs=[pblock2((0, 0, 0.5)), self.image(), None])
        vray_normal = Node(0x0001, guid=0x1234, super_id=0xC10, refs=[Node(0x0001, guid=0x82, refs=[self.image()])])
        for texmap, strength in ((normal_bump, 0.25), (vray_normal, 0.5)):
            material = self.material({3: texmap}, (0xCB, 0, 50.0))
            self.assertEqual((material.get('normalmap'), material.get('strength')), ("X:\\floor.jpg", strength))
            self.assertIsNone(material.get('bumpmap'))
        self.assertEqual(self.notes(), [])

    def test_unread_maps_are_reported(self):
        def notes(maps, **values):
            max_report.clear()
            self.material(maps, **values)
            return self.notes()

        self.assertEqual(notes({0: self.other()}), ["diffuse map (Stub) is not imported; the color is used"])
        self.assertEqual(notes({0: self.image(b"unlisted-asset..")}), ["diffuse map (Stub) names no image; the color is used"])
        self.assertEqual(notes({1: self.other()}), ["reflection map (Stub) is not imported; the color is used"])
        self.assertEqual(notes({3: self.other()}), ["bump map (Stub) is not imported; the surface is smooth"])
        self.assertEqual(notes({4: self.other()}), ["reflection glossiness map is not imported; the value is used"])
        self.assertEqual(notes({12: self.other()}), ["opacity map is not imported; the value is used"])
        self.assertEqual(notes({12: self.other()}, opacity=1.0), ["opacity map is not imported; the material is opaque"])
        self.assertEqual(notes({17: self.other()}), ["emission map is not imported; the material does not glow"])
        self.assertEqual(notes({2: self.image(), 6: self.other(), 21: self.image()}),
                         ["V-Ray maps not imported: refraction, displacement, slot 22"])

    def test_mixed_number_and_emission_maps(self):
        material = self.material({4: self.mix(0.25, self.image()), 17: self.mix(0.25, self.image())})
        self.assertEqual((material.get('shinmap_mix'), material.get('shinmap_alpha')), ((self.BLUE, 0.25), False))
        self.assertEqual((material.get('emitmap_amount'), material.get('emissive')), (0.75, self.BLUE))
        self.assertEqual(self.notes(), [])
        # Half a map that is 3/4 image and 1/4 blue, and half the material's own gray.
        half = import_max.Material()
        self.assertEqual(import_max.set_emission_color(half, (self.BLUE, 0.25), self.GRAY, 0.5), 0.375)
        for value, expected in zip(half.get('emissive'), (0.4, 0.45, 0.6), strict=True):
            self.assertAlmostEqual(value, expected)

    def test_nodes(self):
        image = bpy.data.images.new("floor", 4, 4)
        self.addCleanup(bpy.data.images.remove, image)
        obj = bpy.data.objects.new("floor", bpy.data.meshes.new("floor"))
        self.addCleanup(bpy.data.meshes.remove, obj.data)
        target = bpy.data.materials.new("floor")
        self.addCleanup(bpy.data.materials.remove, target)
        resolver = SimpleNamespace(load=lambda path, data=False: image)
        # 11 and 24 share a texture with the base color, like many real materials.
        material = self.material({0: self.mix(0.25, self.image(tiling=(2.0, 4.0))),
                                  4: self.mix(0.25, self.image())}, (0xCC, 0, 50.0))
        import_max.build_material(resolver, obj, target, material)
        inputs = next(node for node in target.node_tree.nodes if node.type == 'BSDF_PRINCIPLED').inputs
        mix = inputs['Base Color'].links[0].from_node
        self.assertEqual((mix.type, mix.inputs[0].default_value), ('MIX', 0.25))
        self.assertEqual(tuple(mix.inputs[7].default_value), (*self.BLUE, 1.0))
        texture = mix.inputs[6].links[0].from_node
        self.assertEqual(texture.image, image)
        self.assertEqual(tuple(texture.inputs['Vector'].links[0].from_node.inputs['Scale'].default_value), (2.0, 4.0, 1.0))
        # The glossiness is 0.75 / 2 + (0.75 * image + 0.25 * blue's brightness) / 2, and the roughness the rest to 1.
        numbers = [number.default_value for number in inputs['Roughness'].links[0].from_node.inputs]
        self.assertAlmostEqual(numbers[1], -0.375, places=6)
        self.assertAlmostEqual(numbers[2], 1.0 - 0.375 - 0.125 * 1.25 / 3.0, places=6)


class HierarchyTests(unittest.TestCase):
    """Node transforms are local to the parent node; the import matrix applies once."""

    def setUp(self):
        from mathutils import Matrix

        self.local = {
            "Group01": Matrix.Translation((10.0, 0.0, 0.0)) @ Matrix.Rotation(math.radians(90.0), 4, 'Z')
            @ Matrix.Scale(2.0, 4),
            "Door": Matrix.Translation((1.0, 0.0, 0.0)),
            "Handle": Matrix.Translation((0.0, 1.0, 0.0)) @ Matrix.Scale(0.5, 4),
        }
        self.nodes = {name: Node(0x0001, [Node(0x0962, data=name)], super_id=0x1) for name in self.local}
        self.parents = {"Group01": None, "Door": "Group01", "Handle": "Door"}

    def tearDown(self):
        for collection in (import_max.parent_dict, import_max.matrix_dict, import_max.target_dict,
                           import_max.offset_dict):
            collection.clear()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        max_report.clear()

    def make_scene(self, order, mscale, skipped=()):
        def create_object(context, settings, node, transform):
            name = get_node_name(node)
            parent = self.parents[name]
            import_max.matrix_dict[node] = self.local[name]
            import_max.parent_dict[node] = self.nodes[parent] if parent else None
            if name in skipped:
                return name, []
            obj = bpy.data.objects.new(name, None)
            context.collection.objects.link(obj)
            return name, [obj]

        def get_node_name(node):
            return node.get_first(0x0962).data

        root = Node(0x2000, [self.nodes[name] for name in order])
        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "create_object", side_effect=create_object))
            stack.enter_context(patch.object(import_max, "get_node_name", side_effect=get_node_name))
            stack.enter_context(patch.object(import_max, "SceneChunk", Node))
            import_max.make_scene(bpy.context, ("scene.max", {'EMPTY'}, False, None), mscale, True, root,
                                  {"enabled": False})
        bpy.context.view_layer.update()
        return {name: bpy.data.objects[name] for name in self.local if name not in skipped}

    def assert_world(self, objects, mscale):
        group = mscale @ self.local["Group01"]
        door = group @ self.local["Door"]
        expected = {"Group01": group, "Door": door, "Handle": door @ self.local["Handle"]}
        for name, obj in objects.items():
            for got, want in zip(obj.matrix_world, expected[name]):
                for a, b in zip(got, want):
                    self.assertAlmostEqual(a, b, places=5, msg=name)

    def test_children_follow_parent_transforms(self):
        from mathutils import Matrix

        objects = self.make_scene(("Group01", "Door", "Handle"), Matrix.Identity(4))
        self.assertIs(objects["Handle"].parent, objects["Door"])
        self.assert_world(objects, Matrix.Identity(4))

    def test_import_scale_and_axes_apply_once(self):
        from mathutils import Matrix

        mscale = Matrix.Rotation(math.radians(90.0), 4, 'X') @ Matrix.Scale(0.01, 4)
        self.assert_world(self.make_scene(("Group01", "Door", "Handle"), mscale), mscale)

    def test_children_stored_before_parents(self):
        from mathutils import Matrix

        mscale = Matrix.Scale(0.0254, 4)
        self.assert_world(self.make_scene(("Handle", "Door", "Group01"), mscale), mscale)

    def test_children_of_a_skipped_node_join_its_nearest_imported_ancestor(self):
        from mathutils import Matrix

        mscale = Matrix.Scale(0.0254, 4)
        objects = self.make_scene(("Group01", "Door", "Handle"), mscale, skipped=("Door",))
        self.assertIs(objects["Handle"].parent, objects["Group01"])
        self.assert_world(objects, mscale)

    def test_children_of_a_skipped_root_keep_its_transform(self):
        from mathutils import Matrix

        mscale = Matrix.Scale(0.0254, 4)
        objects = self.make_scene(("Group01", "Door", "Handle"), mscale, skipped=("Group01",))
        self.assertIsNone(objects["Door"].parent)
        self.assert_world(objects, mscale)


class TransformWrapperTests(unittest.TestCase):
    """IK and Link Constraint controllers hold the node's saved transform inside."""

    def setUp(self):
        import_max.reset_file_state()
        max_report.clear()
        self.nodes = []
        self.root = Node(0x2000)

    def tearDown(self):
        import_max.reset_file_state()
        max_report.clear()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)

    @staticmethod
    def prs(x, y=0.0, z=0.0):
        position = Node(0x01, [Node(0x2503, data=(x, y, z))], guid=0x2008)
        return Node(0x02, guid=0x2005, refs=[position, None, None])

    @staticmethod
    def ik(prs, guid=None):
        return Node(0x03, guid=guid or import_max.IK_CONTROL, refs=[Node(0x04), prs, None, None])

    @staticmethod
    def link(prs, *targets):
        return Node(0x05, guid=import_max.LINK_CONSTRAINT, refs=[prs, None, Node(0x06, refs=targets)])

    def node(self, name, controller, parent=None, helper=True):
        index = self.nodes.index(parent) if parent is not None else 0xFFFFFFFF
        dummy = Node(0x07, guid=import_max.DUMMY, super_id=0x50) if helper else None
        node = Node(0x0001, [Node(0x0960, data=u32(index) + u32(0)), Node(0x0962, data=name)],
                    super_id=0x1, refs=[controller, dummy, None, None])
        self.nodes.append(node)
        self.root.children.append(node)
        return node

    def make_scene(self, mscale=None):
        from mathutils import Matrix

        with ExitStack() as stack:
            stub_chunk_access(stack)
            stack.enter_context(patch.object(import_max, "SceneChunk", Node))
            stack.enter_context(patch.object(import_max, "SCENE_LIST", [self.root], create=True))
            import_max.make_scene(bpy.context, ("scene.max", {'EMPTY'}, False, None), mscale or Matrix(), True,
                                  self.root, {"enabled": False})
        bpy.context.view_layer.update()

    def assert_at(self, name, expected):
        for got, want in zip(bpy.data.objects[name].matrix_world.translation, expected, strict=True):
            self.assertAlmostEqual(got, want, places=5, msg=name)

    def report(self):
        return [(node, text) for _file, node, category, text in max_report.entries() if category == "Controller"]

    def test_ik_joints_keep_their_saved_pose(self):
        hip = self.node("Hip", self.ik(self.prs(1.0)))
        knee = self.node("Knee", self.ik(self.prs(2.0)), hip)
        self.node("Foot", self.prs(3.0), knee)
        self.make_scene()
        self.assert_at("Hip", (1.0, 0.0, 0.0))
        self.assert_at("Knee", (3.0, 0.0, 0.0))
        self.assert_at("Foot", (6.0, 0.0, 0.0))
        self.assertEqual(self.report(), [
            ("", "IK is not evaluated; 2 node(s) keep their saved pose and keys: Hip, Knee")])

    def test_children_of_a_goal_without_an_object_keep_their_place(self):
        for guid in (import_max.IK_CHAIN_CONTROL, import_max.SPLINE_IK_CHAIN):
            with self.subTest(guid=hex(guid)):
                self.setUp()
                goal = self.node("Goal", self.ik(self.prs(0.0, 5.0), guid), helper=False)
                self.node("Heel", self.prs(1.0), goal)
                with patch.object(import_max, "create_mesh", side_effect=self.only_helpers(import_max.create_mesh)):
                    self.make_scene()
                self.assert_at("Heel", (1.0, 5.0, 0.0))
                self.assertEqual(self.report(), [])
                self.tearDown()

    @staticmethod
    def only_helpers(create_mesh):
        def create(context, settings, node, msh, *args):
            return create_mesh(context, settings, node, msh, *args) if msh is not None else ([], 0)
        return create

    def test_linked_node_sits_in_the_space_of_its_target(self):
        from mathutils import Matrix

        base = self.node("Base", self.prs(100.0))
        # Stored before its target, as in real files.
        ring = self.node("Ring", None, base)
        target = self.node("Actor", self.prs(0.0, 10.0))
        ring.refs[0] = self.link(self.prs(0.0, 0.0, 2.0), target)
        self.node("Mesh", self.prs(1.0), ring)
        self.make_scene(Matrix.Scale(0.5, 4))
        self.assert_at("Ring", (0.0, 5.0, 1.0))
        self.assert_at("Mesh", (0.5, 5.0, 1.0))
        self.assertIs(bpy.data.objects["Ring"].parent, bpy.data.objects["Actor"])
        self.assertEqual(self.report(), [("Ring", "Link Constraint: placed under its link target 'Actor'")])
        # It follows the target, not the parent.
        bpy.data.objects["Actor"].location.z += 4.0
        bpy.context.view_layer.update()
        self.assert_at("Ring", (0.0, 5.0, 5.0))

    def test_link_inside_an_ik_goal(self):
        target = self.node("Foot", self.prs(0.0, 0.0, 7.0))
        self.node("Goal", self.ik(self.link(self.prs(1.0), target), import_max.IK_CHAIN_CONTROL))
        self.make_scene()
        self.assert_at("Goal", (1.0, 0.0, 7.0))

    def test_later_link_targets_are_reported(self):
        first = self.node("First", self.prs(1.0))
        second = self.node("Second", self.prs(2.0))
        self.node("Box", self.link(self.prs(0.0, 1.0), first, second))
        self.make_scene()
        self.assert_at("Box", (1.0, 1.0, 0.0))
        self.assertEqual(self.report(), [
            ("Box", "Link Constraint: placed under the first of its 2 link targets, 'First'")])

    def test_link_without_a_target_stays_under_the_parent(self):
        base = self.node("Base", self.prs(3.0))
        self.node("Box", self.link(self.prs(1.0)), base)
        self.make_scene()
        self.assert_at("Box", (4.0, 0.0, 0.0))

    def test_link_to_an_own_descendant_is_ignored(self):
        box = self.node("Box", None)
        lid = self.node("Lid", self.prs(1.0), box)
        box.refs[0] = self.link(self.prs(5.0), lid)
        self.make_scene()
        self.assert_at("Box", (5.0, 0.0, 0.0))
        self.assert_at("Lid", (6.0, 0.0, 0.0))
        self.assertEqual(self.report(), [("Box", "Link Constraint to a node below it ignored: 'Lid'")])

    def test_links_to_each_other_do_not_form_a_loop(self):
        first = self.node("First", None)
        second = self.node("Second", self.link(self.prs(1.0), first))
        first.refs[0] = self.link(self.prs(2.0), second)
        self.make_scene()
        self.assertIsNone(bpy.data.objects["First"].parent)
        self.assertIsNone(bpy.data.objects["Second"].parent)

    def test_wrapper_without_a_controller_is_an_identity(self):
        self.node("Bone", self.ik(None))
        self.make_scene()
        self.assert_at("Bone", (0.0, 0.0, 0.0))


class SharedMaterialTests(unittest.TestCase):
    """Blender materials are shared only when name and content agree."""

    def setUp(self):
        import_max.shared_materials.clear()
        self.resolver = SimpleNamespace(resolve=lambda path: path, load=lambda path, data=False: None)
        self.obj = bpy.data.objects.new("obj", bpy.data.meshes.new("mesh"))

    def tearDown(self):
        import_max.shared_materials.clear()
        bpy.data.objects.remove(self.obj)
        for material in list(bpy.data.materials):
            bpy.data.materials.remove(material)

    def append(self, name, **values):
        material = import_max.Material()
        for key, value in values.items():
            material.set(key, value)
        import_max.append_material(self.resolver, self.obj, name, material)
        return self.obj.data.materials[-1]

    def test_equal_materials_are_shared_and_others_stay_apart(self):
        red = self.append("01 - Default", diffuse=(1.0, 0.0, 0.0))
        self.assertIs(self.append("01 - Default", diffuse=(1.0, 0.0, 0.0)), red)
        blue = self.append("01 - Default", diffuse=(0.0, 0.0, 1.0))
        self.assertIsNot(blue, red)
        self.assertEqual(tuple(red.diffuse_color)[:3], (1.0, 0.0, 0.0))
        self.assertEqual(tuple(blue.diffuse_color)[:3], (0.0, 0.0, 1.0))

    def test_materials_already_in_the_file_are_left_alone(self):
        own = bpy.data.materials.new("Metal")
        own.diffuse_color = (0.25, 0.5, 0.75, 1.0)
        imported = self.append("Metal", diffuse=(1.0, 0.0, 0.0))
        self.assertIsNot(imported, own)
        self.assertEqual(tuple(own.diffuse_color), (0.25, 0.5, 0.75, 1.0))


class MissingStreamTests(unittest.TestCase):
    """A damaged or stripped file may lack streams the import can do without."""

    class File:
        def __init__(self, *names):
            self.direntries = [SimpleNamespace(name=name) for name in names]

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def openstream(self, name):
            if name not in {entry.name for entry in self.direntries}:
                raise FileNotFoundError("MAX stream not found: %s" % name)
            return io.BytesIO(b"")

    def setUp(self):
        max_report.clear()

    def tearDown(self):
        max_report.clear()

    def read(self, *names):
        """The animation options read_scene() gets for a file with these streams."""
        options = {"use_scene_fps": True, "fps": 24.0}
        with (patch.object(import_max, "is_maxfile", return_value=True),
              patch.object(import_max, "ImportMaxFile", return_value=self.File(*names)),
              patch.object(import_max, "read_scene") as read_scene):
            import_max.read(bpy.context, "scene.max", None, set(), False, True, "", options)
        read_scene.assert_called_once()
        return read_scene.call_args.args[-1]

    def notes(self):
        return [entry[3] for entry in max_report.entries()]

    def test_unused_streams_may_be_missing(self):
        self.read("Scene", "Config", "DllDirectory", "ClassDirectory3")
        self.assertEqual(self.notes(), [])

    def test_missing_config_keeps_the_chosen_frame_rate(self):
        options = self.read("Scene", "DllDirectory", "ClassDirectory3")
        self.assertEqual((options["fps"], options["start_tick"], options["current_tick"]), (24.0, None, None))
        self.assertEqual(self.notes(), ["Config stream missing; the scene's frame rate, range and current time are unknown"])

    def test_class_directory_is_still_required(self):
        with self.assertRaisesRegex(FileNotFoundError, "class directory"):
            self.read("Scene", "Config", "DllDirectory")


class LoadTests(unittest.TestCase):
    """load() over several files."""

    def load(self, names, read):
        operator = SimpleNamespace(reports=[])
        operator.report = lambda kind, text: operator.reports.append((next(iter(kind)), text))
        with patch.object(import_max, "read", side_effect=read), patch.object(import_max.traceback, "print_exc"):
            result = import_max.load(operator, bpy.context, files=[SimpleNamespace(name=n) for n in names], directory="d")
        return result, operator.reports

    def tearDown(self):
        max_report.clear()

    def test_one_bad_file_does_not_stop_the_others(self):
        seen = []

        def read(context, path, *args, **kwargs):
            # Tables keyed by one file's chunks must be empty for the next.
            self.assertEqual(import_max.parent_dict, {})
            import_max.parent_dict["node"] = path
            seen.append(Path(path).name)
            if path.endswith("bad.max"):
                raise ValueError("broken")

        result, reports = self.load(("a.max", "bad.max", "b.max"), read)
        self.assertEqual((result, seen), ({'FINISHED'}, ["a.max", "bad.max", "b.max"]))
        self.assertTrue(any("1 of 3 MAX files failed: broken" in text for _, text in reports))
        self.assertEqual(import_max.parent_dict, {})

    def test_scene_stream_without_chunks_is_an_error(self):
        with patch.object(import_max, "read_chunks", return_value=[]), \
                self.assertRaisesRegex(ValueError, "no readable data"):
            import_max.read_scene(bpy.context, None, ("zero.max",), None, True, {})

    def test_only_failures_cancel_the_import(self):
        result, reports = self.load(("bad.max",), ValueError("broken"))
        self.assertEqual(result, {'CANCELLED'})
        self.assertEqual(reports[-1], ('ERROR', "MAX import failed: broken"))


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
