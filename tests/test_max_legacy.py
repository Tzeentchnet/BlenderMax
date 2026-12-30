# SPDX-License-Identifier: GPL-3.0-or-later

"""Layouts used by 3ds Max 2-4 era scenes: legacy parameter blocks, Standard
materials, UVW Map modifiers, and tolerant mesh/OLE handling."""

from __future__ import annotations

import io
import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bpy
import numpy as np


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from source import import_max, max_report  # noqa: E402
from source.import_max import (  # noqa: E402
    MaterialSlotMap,
    Mesh3d,
    apply_edit_mesh,
    apply_smoothing_groups,
    apply_unwrap,
    calc_point_3d,
    channel_one_layer,
    create_editable_poly,
    create_mesh,
    create_shape,
    delete_sequence,
    draw_maps,
    draw_shape,
    face_sources,
    get_context_matrix,
    get_edit_mesh,
    get_unwrap_uvs,
    get_legacy_standard_material,
    get_paramblock_values,
    poly_face_size,
    read_mesh_map_channels,
    read_poly_map_channels,
    remap_material_indices,
    sanitize_faces,
)
from source.max_uvwmap import (  # noqa: E402
    MAP_BOX,
    MAP_CYLINDRICAL,
    MAP_FACE,
    MAP_PLANAR,
    UVWMapSettings,
    map_corners,
    object_to_gizmo,
)


class Node:
    """Chunk stand-in: ordered children, keyed references, and a class ID."""

    def __init__(self, types, children=(), data=b"", guid=None, keyed=None):
        self.types = types
        self.children = list(children)
        self.data = data
        self.guid = types if guid is None else guid
        self.keyed = keyed or {}

    def get_first(self, types):
        return next((child for child in self.children if child.types == types), None)


def parameter(index, chunk_type=None, value=None):
    children = [Node(0x0003, data=struct.pack("<i", index)), Node(0x0004)]
    if chunk_type == 0x0100:
        children.append(Node(0x0100, data=struct.pack("<f", value)))
    elif chunk_type == 0x0101:
        children.append(Node(0x0101, data=struct.pack("<i", value)))
    elif chunk_type == 0x0102:
        children.append(Node(0x0102, data=tuple(value)))
    return Node(0x0002, children)


def paramblock(*parameters):
    return Node(
        0x0000,
        [Node(0x0001, data=struct.pack("<I", len(parameters))), *parameters],
        guid=0x0008,
    )


def legacy_bitmap(path):
    info = Node(0x5010, [Node(0x1230, data=path)])
    return Node(0x0004, [info], guid=0x0240)


class LegacyMaterialTests(unittest.TestCase):
    def test_decodes_legacy_paramblock_inline_values(self):
        block = paramblock(
            parameter(0, 0x0101, 4),
            parameter(1, 0x0100, 1.5),
            parameter(2, 0x0102, (0.25, 0.5, 0.75)),
            parameter(3),  # animated: value lives in a controller
        )

        self.assertEqual(
            get_paramblock_values(block),
            {0: 4, 1: 1.5, 2: (0.25, 0.5, 0.75)},
        )

    def _material(self, mask, chunks=(), keyed=None):
        block = paramblock(
            parameter(1, 0x0102, (0.5, 0.25, 0.125)),
            parameter(3, 0x0100, 0.25),
            parameter(4, 0x0100, 0.05),
            parameter(5, 0x0100, 0.0),
            parameter(6, 0x0100, 0.5),
            parameter(10, 0x0100, 1.5),
        )
        texmaps = Node(
            0x0005,
            [Node(0x5003, data=struct.pack("<I", mask)), *chunks],
            guid=0x1200,
            keyed=keyed or {3: legacy_bitmap("X:\\Depot\\Textures\\wall.bmp")},
        )
        with (
            patch.object(import_max, "get_guid", side_effect=lambda chunk: chunk.guid),
            patch.object(import_max, "get_reference", side_effect=lambda chunk: chunk.keyed),
        ):
            return get_legacy_standard_material([block, texmaps])

    def test_decodes_legacy_standard_material(self):
        material = self._material(mask=1 << 1)

        self.assertEqual(material.get("diffuse"), (0.5, 0.25, 0.125))
        self.assertAlmostEqual(material.get("shinines"), 0.25)
        self.assertAlmostEqual(material.get("glossines"), 0.05)
        self.assertAlmostEqual(material.get("opacity"), 0.5)
        self.assertAlmostEqual(material.get("refraction"), 1.5)
        self.assertIsNone(material.get("emissive"))
        self.assertEqual(material.get("bitmap"), "X:\\Depot\\Textures\\wall.bmp")
        self.assertIsNone(material.get("bumpmap"))

    def test_bump_bitmap_is_a_height_map_scaled_by_its_amount(self):
        bump = legacy_bitmap("X:\\Depot\\Textures\\wall_bump.bmp")
        amount = Node(0x5108, data=struct.pack("<f", 1.72))
        material = self._material(mask=1 << 8, chunks=[amount], keyed={17: bump})
        self.assertEqual(material.get("bumpmap"), "X:\\Depot\\Textures\\wall_bump.bmp")
        self.assertAlmostEqual(material.get("bump_amount"), 1.72, places=5)
        self.assertIsNone(material.get("normalmap"))
        # Max saves no amount chunk for 100%.
        self.assertEqual(self._material(mask=1 << 8, keyed={17: bump}).get("bump_amount"), 1.0)
        self.assertIsNone(self._material(mask=1 << 1, keyed={17: bump}).get("bumpmap"))

    def _standard_material(self, mask, infos, chunks=()):
        """A 3ds Max 5+ Standard material whose slots resolve to ``infos``."""
        texmaps = Node(0x0005, [Node(0x5003, data=struct.pack("<I", mask)), *chunks], guid=0x1200,
                       keyed={key: key for key in infos})
        with (
            patch.object(import_max, "get_guid", side_effect=lambda chunk: chunk.guid),
            patch.object(import_max, "get_reference", side_effect=lambda chunk: chunk.keyed),
            patch.object(import_max, "get_references", return_value=["parameters"]),
            patch.object(import_max, "texmap_info", side_effect=lambda key: infos.get(key)),
            patch.object(import_max, "texmap_path", side_effect=lambda info: info.bitmap if info else None),
            patch.object(import_max, "get_color", return_value=(1.0, 1.0, 1.0)),
            patch.object(import_max, "get_value", return_value=0.5),
        ):
            return import_max.get_standard_material([None, texmaps, Node(0, guid=0x38), None, "pblock"])

    def test_standard_material_keeps_stored_texture_paths(self):
        # The directories let the resolver re-root textures whose tree moved.
        stored = "C:\\halox\\atlas\\data\\levels\\atlas\\shared\\bitmaps\\floor.tif"
        TexmapInfo = import_max.max_texmaps.TexmapInfo
        material = self._standard_material(0x102, {3: TexmapInfo(bitmap=stored), 17: TexmapInfo(bitmap="bump.tif")})
        self.assertEqual(material.get("bitmap"), stored)
        self.assertEqual(material.get("bumpmap"), "bump.tif")
        self.assertEqual(material.get("bump_amount"), 1.0)
        self.assertIsNone(material.get("normalmap"))
        self.assertIsNone(material.get("glossmap"))

    def test_standard_material_skips_switched_off_maps(self):
        TexmapInfo = import_max.max_texmaps.TexmapInfo
        material = self._standard_material(0x002, {3: TexmapInfo(bitmap="d.tif"), 17: TexmapInfo(bitmap="b.tif")})
        self.assertEqual(material.get("bitmap"), "d.tif")
        self.assertIsNone(material.get("bumpmap"))
        material = self._standard_material(0x100, {3: TexmapInfo(bitmap="d.tif"), 17: TexmapInfo(bitmap="b.tif")})
        self.assertIsNone(material.get("bitmap"))

    def test_normal_bump_strength_is_scaled_by_the_bump_amount(self):
        TexmapInfo = import_max.max_texmaps.TexmapInfo
        amount = Node(0x5108, data=struct.pack("<f", 0.5))
        material = self._standard_material(0x100, {17: TexmapInfo(bitmap="n.tif", normal_strength=2.0)}, [amount])
        self.assertEqual(material.get("normalmap"), "n.tif")
        self.assertAlmostEqual(material.get("strength"), 1.0)
        self.assertIsNone(material.get("bumpmap"))

    def test_skips_texmaps_disabled_in_slot_mask(self):
        self.assertIsNone(self._material(mask=0).get("bitmap"))

    def test_dense_multi_material_ids_wrap_around(self):
        slots = MaterialSlotMap({0: 0, 1: 1})
        slots.cycle = 2

        np.testing.assert_array_equal(
            remap_material_indices(np.asarray((0, 1, 2, 3, 5)), slots),
            (0, 1, 0, 1, 1),
        )


class MeshRobustnessTests(unittest.TestCase):
    def test_sanitize_keeps_double_sided_faces_and_aligns_face_data(self):
        mesh = Mesh3d()
        mesh.verts = np.zeros(12, dtype=np.float32)
        mesh.faces = np.asarray(
            ((0, 1, 2), (2, 1, 0), (0, 0, 1), (0, 1, 9), (1, 2, 3)),
            dtype=np.uint32,
        )
        mesh.mats = np.arange(5, dtype=np.int32)
        mesh.smoothing = np.arange(10, 15, dtype=np.uint32)
        mesh.maps = {
            1: (np.zeros(45, dtype=np.float32), np.arange(15).reshape(5, 3)),
            0: (np.zeros(3, dtype=np.float32), np.zeros((2, 3), dtype=np.uint32)),
        }

        self.assertEqual(sanitize_faces(mesh), 2)
        np.testing.assert_array_equal(mesh.faces, ((0, 1, 2), (2, 1, 0), (1, 2, 3)))
        np.testing.assert_array_equal(mesh.mats, (0, 1, 4))
        np.testing.assert_array_equal(mesh.smoothing, (10, 11, 14))
        np.testing.assert_array_equal(mesh.maps[1][1], ((0, 1, 2), (3, 4, 5), (12, 13, 14)))
        # A channel whose face list never matched is left for draw_maps to reject.
        self.assertEqual(len(mesh.maps[0][1]), 2)

        shape = draw_shape("double sided", mesh, mesh.faces)
        shape.update(calc_edges=True)
        self.assertEqual(len(shape.polygons), 3)
        bpy.data.meshes.remove(shape)

    def test_sanitize_filters_polygon_lists(self):
        mesh = Mesh3d()
        mesh.verts = np.zeros(12, dtype=np.float32)
        mesh.faces = [(0, 1, 2, 3), (0, 1, 1), (0, 1, 2, 7)]
        mesh.mats = [1, 2, 3]

        self.assertEqual(sanitize_faces(mesh), 2)
        self.assertEqual(mesh.faces, [(0, 1, 2, 3)])
        self.assertEqual(mesh.mats, [1])

    @staticmethod
    def _holed_square(clockwise=False):
        # A 4 x 4 square with a 2 x 2 hole, saved as one boundary that runs
        # from vertex 0 along a bridge edge to the hole, around it, and back.
        mesh = Mesh3d()
        mesh.verts = np.asarray(
            ((0, 0, 0), (4, 0, 0), (4, 4, 0), (0, 4, 0), (1, 1, 0), (3, 1, 0), (3, 3, 0), (1, 3, 0)),
            dtype=np.float32,
        ).ravel()
        face = (0, 1, 2, 3, 0, 4, 7, 6, 5, 4)
        return mesh, tuple(reversed(face)) if clockwise else face

    @staticmethod
    def _filled_area(mesh, faces):
        points = np.asarray(mesh.verts, dtype=np.float64).reshape(-1, 3)
        corners = points[np.asarray(faces, dtype=np.int64)]
        return np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]) / 2

    def test_sanitize_triangulates_face_with_hole(self):
        mesh, face = self._holed_square()
        mesh.faces = [face, (0, 1, 0, 1), (0, 1, 2)]
        mesh.mats = [7, 8, 9]
        mesh.smoothing = np.asarray((1, 2, 4), dtype=np.uint32)
        mesh.maps = {
            1: (np.zeros(39, dtype=np.float32), [tuple(range(10)), (10, 11, 10, 11), (10, 11, 12)]),
            # A split face whose map face has another corner count cannot be mapped.
            0: (np.zeros(9, dtype=np.float32), [(0, 1, 2), (0, 1, 2), (0, 1, 2)]),
        }

        self.assertEqual(sanitize_faces(mesh), 1)
        self.assertEqual(len(mesh.faces), 9)
        self.assertEqual(mesh.faces[-1], (0, 1, 2))
        self.assertTrue(all(len(set(triangle)) == 3 for triangle in mesh.faces))
        area = self._filled_area(mesh, mesh.faces[:8])
        # Every triangle faces +Z like the saved face, and the hole stays open.
        self.assertTrue((area[:, 2] > 0).all())
        self.assertAlmostEqual(area[:, 2].sum(), 12.0, places=5)
        self.assertEqual(mesh.mats, [7] * 8 + [9])
        np.testing.assert_array_equal(mesh.smoothing, [1] * 8 + [4])
        self.assertEqual(mesh.face_source[0], 3)
        np.testing.assert_array_equal(mesh.face_source[1], [0] * 8 + [2])
        # Map corners follow the face corners they came from.
        for triangle, corners in zip(mesh.faces[:8], mesh.maps[1][1]):
            self.assertEqual(tuple(face[corner] for corner in corners), triangle)
        self.assertNotIn(0, mesh.maps)

        shape = draw_shape("holed", mesh, mesh.faces)
        draw_maps(shape, mesh.maps, "holed")
        self.assertEqual(len(shape.polygons), 9)
        self.assertIn("UVMap", shape.uv_layers)
        bpy.data.meshes.remove(shape)

    def test_sanitize_uses_saved_triangulation_of_face_with_hole(self):
        mesh, face = self._holed_square()
        mesh.faces = [face]
        # The seven diagonals an Editable Poly face of ten corners saves.
        mesh.diagonals = [(0, 8, 1, 8, 2, 8, 2, 7, 3, 7, 3, 6, 4, 6)]
        mesh.maps = {1: (np.zeros(30, dtype=np.float32), [tuple(range(10))])}

        self.assertEqual(sanitize_faces(mesh), 0)
        corners = sorted(tuple(sorted(triangle)) for triangle in mesh.maps[1][1])
        self.assertEqual(corners, [(0, 1, 8), (0, 8, 9), (1, 2, 8), (2, 3, 7), (2, 7, 8), (3, 4, 6), (3, 6, 7),
                                   (4, 5, 6)])
        area = self._filled_area(mesh, mesh.faces)
        self.assertTrue((area[:, 2] > 0).all())
        self.assertAlmostEqual(area[:, 2].sum(), 12.0, places=5)

    def test_sanitize_drops_zero_area_triangles_of_face_with_hole(self):
        # Vertex 8 sits halfway along the bottom edge, a float error inside it,
        # so the saved diagonal from corner 0 to corner 2 cuts off a triangle of
        # three nearly collinear points that winds the wrong way.
        mesh, _face = self._holed_square()
        mesh.verts = np.concatenate((mesh.verts, np.asarray((2, 1e-5, 0), dtype=np.float32)))
        mesh.faces = [(0, 8, 1, 2, 3, 0, 4, 7, 6, 5, 4)]
        mesh.diagonals = [(0, 2, 0, 9, 2, 9, 3, 9, 3, 8, 4, 8, 4, 7, 5, 7)]
        mesh.smoothing = np.asarray((1,), dtype=np.uint32)

        self.assertEqual(sanitize_faces(mesh), 0)
        area = self._filled_area(mesh, mesh.faces)
        self.assertEqual(len(area), 8)
        self.assertTrue((area[:, 2] > 0).all())
        self.assertAlmostEqual(area[:, 2].sum(), 12.0, places=4)

        # A zero-area triangle has no reliable direction; kept, its normal
        # flips the smooth normals of the flat face around it.
        shape = draw_shape("collinear", mesh, mesh.faces)
        apply_smoothing_groups(shape, mesh.smoothing)
        normals = np.asarray([corner.vector[:] for corner in shape.corner_normals])
        np.testing.assert_allclose(normals, np.tile((0.0, 0.0, 1.0), (len(normals), 1)), atol=1e-5)
        bpy.data.meshes.remove(shape)

    def test_sanitize_refills_face_with_hole_when_saved_triangles_fold_over(self):
        # Vertex 7 was moved after MAX saved the triangulation, so its saved
        # triangle (corners 4, 5, 6: vertices 0, 4, 7) now winds backwards.
        mesh, face = self._holed_square()
        mesh.verts = mesh.verts.copy()
        mesh.verts[7 * 3:7 * 3 + 2] = (2.5, 2.0)
        mesh.faces = [face]
        mesh.diagonals = [(0, 8, 1, 8, 2, 8, 2, 7, 3, 7, 3, 6, 4, 6)]

        self.assertEqual(sanitize_faces(mesh), 0)
        area = self._filled_area(mesh, mesh.faces)
        self.assertTrue((area[:, 2] > 0).all())
        # The 4 x 4 square minus the moved hole, (1, 1) (2.5, 2) (3, 3) (3, 1).
        self.assertAlmostEqual(area[:, 2].sum(), 14.5, places=5)

    def test_sanitize_fills_face_with_hole_when_saved_diagonals_are_invalid(self):
        for diagonals in ((0, 1) * 7, (0, 8, 1, 8)):
            with self.subTest(diagonals=diagonals):
                mesh, face = self._holed_square()
                mesh.faces = [face]
                mesh.diagonals = [diagonals]

                self.assertEqual(sanitize_faces(mesh), 0)
                area = self._filled_area(mesh, mesh.faces)
                self.assertEqual(len(area), 8)
                self.assertAlmostEqual(area[:, 2].sum(), 12.0, places=5)

    def test_sanitize_keeps_winding_of_clockwise_face_with_hole(self):
        mesh, face = self._holed_square(clockwise=True)
        mesh.faces = [face]

        self.assertEqual(sanitize_faces(mesh), 0)
        area = self._filled_area(mesh, mesh.faces)
        self.assertTrue((area[:, 2] < 0).all())
        self.assertAlmostEqual(area[:, 2].sum(), -12.0, places=5)

    def test_sanitize_splits_face_pinched_at_a_vertex(self):
        mesh, _face = self._holed_square()
        # Two triangles sharing vertex 2, walked as one boundary without a bridge edge.
        mesh.faces = [(0, 1, 2, 3, 7, 2)]

        self.assertEqual(sanitize_faces(mesh), 0)
        self.assertEqual(sorted(sorted(triangle) for triangle in mesh.faces), [[0, 1, 2], [2, 3, 7]])
        self.assertTrue((self._filled_area(mesh, mesh.faces)[:, 2] > 0).all())

    def test_sanitize_fills_face_with_two_holes(self):
        mesh = Mesh3d()
        mesh.verts = np.asarray(
            ((0, 0, 0), (6, 0, 0), (6, 3, 0), (0, 3, 0),
             (1, 1, 0), (2, 1, 0), (2, 2, 0), (1, 2, 0),
             (4, 1, 0), (5, 1, 0), (5, 2, 0), (4, 2, 0)),
            dtype=np.float32,
        ).ravel()
        mesh.faces = [(0, 1, 2, 3, 0, 4, 7, 6, 5, 4, 0, 8, 11, 10, 9, 8)]

        self.assertEqual(sanitize_faces(mesh), 0)
        area = self._filled_area(mesh, mesh.faces)
        self.assertTrue((area[:, 2] > 0).all())
        self.assertAlmostEqual(area[:, 2].sum(), 16.0, places=5)

    def test_draws_mesh_without_vertices(self):
        mesh = Mesh3d()
        mesh.verts = np.empty(0, dtype=np.float32)
        shape = draw_shape("empty", mesh, [])
        self.assertEqual(len(shape.vertices), 0)
        bpy.data.meshes.remove(shape)

    def test_skips_directory_entries_past_truncated_stream(self):
        entry = object.__new__(import_max.MaxFileDirEntry)
        entry.maxfile = SimpleNamespace(direntries=[None, None])
        entry.kids = []
        entry.kids_dict = {}

        entry.append_kids(16)

        self.assertEqual(entry.kids, [])

    def test_rejects_zeroed_ole_header(self):
        with self.assertRaisesRegex(ValueError, "header signature"):
            import_max.ImportMaxFile(io.BytesIO(bytes(2048)))

    def test_dll_index_skips_directory_header(self):
        header = SimpleNamespace(types=0x21C0)
        entries = [SimpleNamespace(types=0x2038, name=name) for name in ("viewport", "mtl")]
        material_class = SimpleNamespace(get_first=lambda types: SimpleNamespace(data=(1, 0x2, 0xC00)))
        with patch.object(import_max, "read_chunks", return_value=[header, *entries]):
            import_max.read_directory(None, "scene.max")
        self.assertIs(import_max.get_dll(material_class).name, "mtl")

    def test_missing_dll_directory_is_not_fatal(self):
        with patch.object(import_max, "read_chunks", side_effect=FileNotFoundError("DllDirectory")):
            import_max.read_directory(None, "scene.max")
        self.assertEqual(import_max.DLL_DIR_LIST, [])

    def test_creates_marker_helper_as_empty(self):
        marker = Node(0x001E, guid=import_max.MARKER)
        node = Node(0x0001, guid=0x0001)
        sentinel = object()

        with (
            patch.object(import_max, "get_guid", side_effect=lambda chunk: chunk.guid),
            patch.object(import_max, "create_dummy_object", return_value=sentinel) as dummy,
        ):
            created, uid = create_mesh(
                object(),
                ("legacy.max", {"EMPTY"}, True, object()),
                node,
                marker,
                None,
                object(),
            )

        self.assertEqual(created, [sentinel])
        self.assertEqual(uid, import_max.MARKER)
        dummy.assert_called_once()


def poly_vertices(*vertices):
    """An Editable Poly 0x0100 payload; None marks a dead (MN_DEAD) vertex."""
    data = struct.pack("<I", len(vertices))
    for vertex in vertices:
        if vertex is None:
            data += struct.pack("<I", 0x04000002)  # dead, with an unrelated flag bit
        else:
            data += struct.pack("<I3f", 0x8, *vertex)
    return data


def poly_faces(*faces):
    """An Editable Poly 0x011A payload of faces with no optional fields."""
    data = struct.pack("<I", len(faces))
    for face in faces:
        data += struct.pack("<I%dIH" % len(face), len(face), *face, 0)
    return data


class DamagedStreamTests(unittest.TestCase):
    """A chunk that leads nowhere ends its sequence; the chunks before it are kept."""

    def setUp(self):
        max_report.clear()

    tearDown = setUp

    @staticmethod
    def chunk(types, payload, container=False):
        size = len(payload) + 6
        return struct.pack("<HI", types, size | (0x80000000 if container else 0)) + payload

    def read(self, data):
        chunks = import_max.ChunkReader("Test").get_chunks(
            None, data, 1, import_max.ContainerChunk, import_max.ByteArrayChunk)
        return [chunk.types for chunk in chunks], chunks

    def notes(self):
        return [text for _file, _node, category, text in max_report.entries() if category == "File"]

    def test_zero_filled_tail_ends_the_stream(self):
        types, _ = self.read(self.chunk(0x10, b"abcd") + self.chunk(0x20, b"") + bytes(4096))
        self.assertEqual(types, [0x10, 0x20])
        self.assertEqual(len(self.notes()), 1)
        self.assertIn("a chunk of type 0x0000 has the size 0", self.notes()[0])
        self.assertIn("the remaining 4096 of its 4112 bytes", self.notes()[0])

    def test_damage_inside_a_container_keeps_the_chunks_after_it(self):
        damaged = self.chunk(0x30, self.chunk(0x31, b"ok") + bytes(64), container=True)
        types, chunks = self.read(damaged + self.chunk(0x40, b"next"))
        self.assertEqual(types, [0x30, 0x40])
        self.assertEqual([child.types for child in chunks[0].children], [0x31])
        self.assertEqual(len(self.notes()), 1)

    def test_sizes_smaller_than_the_header_are_damage(self):
        for header in (struct.pack("<Hi", 1, 5), struct.pack("<HI", 1, 0x80000000),
                       struct.pack("<Hiq", 1, 0, 13)):
            with self.subTest(header=header.hex()):
                max_report.clear()
                self.assertEqual(self.read(self.chunk(0x10, b"") + header + bytes(32))[0], [0x10])
                self.assertEqual(len(self.notes()), 1)

    def test_cut_off_header_is_damage(self):
        for tail in (b"\x01", b"\x01\x00\x20\x00\x00", bytes(6), bytes(13)):
            with self.subTest(length=len(tail)):
                max_report.clear()
                self.assertEqual(self.read(self.chunk(0x10, b"") + tail)[0], [0x10])
                self.assertIn("cut off", self.notes()[0])

    def test_valid_empty_and_64_bit_chunks_are_read(self):
        wide = struct.pack("<Hiq", 0x50, 0, 14 + 3) + b"xyz"
        types, chunks = self.read(self.chunk(0x10, b"") + wide + self.chunk(0x60, b"", container=True))
        self.assertEqual(types, [0x10, 0x50, 0x60])
        self.assertEqual(chunks[1].data, b"xyz")
        self.assertEqual(self.notes(), [])


class EditablePolyVertexTests(unittest.TestCase):
    QUAD = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0))

    def setUp(self):
        import_max.object_list.clear()
        self.settings = ("poly.max", {"MESH"}, False, None)

    def tearDown(self):
        import_max.object_list.clear()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def create(self, vertices, faces):
        poly = Node(0x08FE, [Node(0x0100, data=vertices), Node(0x011A, data=faces)])
        return import_max.create_editable_poly(
            bpy.context, self.settings, Node(0x0001), Node(0x0000, [poly]), None)

    def test_dead_vertices_store_no_coordinates(self):
        a, b, c, d = self.QUAD
        points, dead = import_max.get_poly_vertices(poly_vertices(a, None, b, None, None, c, d))

        np.testing.assert_array_equal(dead, (False, True, False, True, True, False, False))
        np.testing.assert_array_equal(
            points.reshape(-1, 3)[~dead], self.QUAD)

    def test_fixed_records_keep_every_vertex(self):
        data = struct.pack("<I", 2) + struct.pack("<I3f", 0x200, 1, 2, 3) + struct.pack("<I3f", 0, 4, 5, 6)
        points, dead = import_max.get_poly_vertices(data)

        np.testing.assert_array_equal(points, (1, 2, 3, 4, 5, 6))
        self.assertFalse(dead.any())

    def test_rejects_vertex_records_that_do_not_fill_the_chunk(self):
        complete = poly_vertices((0, 0, 0), None, (1, 0, 0))
        for data in (
            b"",
            complete[:-4],  # last vertex truncated
            complete + bytes(4),  # bytes after the last vertex
            struct.pack("<I", 1000) + complete[4:],  # count past the data
            struct.pack("<I", 1) + complete[4:],  # count below the records
        ):
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                import_max.get_poly_vertices(data)

    def test_faces_index_vertices_after_dead_ones(self):
        a, b, c, d = self.QUAD
        vertices = poly_vertices(a, None, b, None, None, c, d)
        created = self.create(vertices, poly_faces((0, 2, 5, 6), (0, 1, 2)))

        self.assertEqual(len(created), 1)
        mesh = created[0].data
        self.assertEqual(len(mesh.vertices), 4)
        # The face through dead vertex 1 is dropped; the quad keeps its corners.
        self.assertEqual(len(mesh.polygons), 1)
        corners = [tuple(mesh.vertices[index].co) for index in mesh.polygons[0].vertices]
        self.assertEqual(corners, list(self.QUAD))

    def test_unreadable_vertices_skip_the_object(self):
        vertices = poly_vertices(*self.QUAD)[:-6]
        self.assertEqual(self.create(vertices, poly_faces((0, 1, 2, 3))), [])
        self.assertEqual(len(bpy.data.meshes), 0)


def poly_face(indices, flags=0x10, smoothing=1):
    """One Editable Poly 0x011A face record with a smoothing mask."""
    record = struct.pack("<I%dIH" % len(indices), len(indices), *indices, flags)
    return record + (struct.pack("<I", smoothing) if flags & 0x10 else b"")


class PolyFaceRecordTests(unittest.TestCase):
    QUADS = poly_face((0, 1, 2, 3)) + poly_face((3, 2, 1, 0))

    def setUp(self):
        max_report.clear()

    def tearDown(self):
        max_report.clear()

    def faces(self, data):
        mesh = Mesh3d()
        mesh.set(calc_point_3d(Node(0x011A, data=data)))
        return mesh.faces

    def damage_notes(self):
        return [entry[3] for entry in max_report.entries()
                if entry[2] == "Mesh" and "damaged" in entry[3]]

    def test_reads_intact_records(self):
        data = struct.pack("<I", 2) + self.QUADS
        self.assertEqual(self.faces(data), [(0, 1, 2, 3), (3, 2, 1, 0)])
        self.assertEqual(self.damage_notes(), [])

    def test_stops_at_a_degree_past_the_chunk_end(self):
        # A damaged sector of a real scene put degree 0xF4BE2F39 here; a smaller
        # one keeps the unfixed reader from allocating the whole format string.
        data = struct.pack("<I", 5) + self.QUADS + struct.pack("<I", 1000000) + bytes(64)
        self.assertEqual(self.faces(data), [(0, 1, 2, 3), (3, 2, 1, 0)])
        self.assertEqual(self.damage_notes(), ["face data is damaged after 2 of 5 faces; the rest are not imported"])

    def test_stops_at_a_flag_field_past_the_chunk_end(self):
        data = struct.pack("<I", 3) + self.QUADS + poly_face((0, 1, 2))[:-2]
        self.assertEqual(self.faces(data), [(0, 1, 2, 3), (3, 2, 1, 0)])
        self.assertEqual(len(self.damage_notes()), 1)

    def test_record_sizes(self):
        self.assertEqual(poly_face_size(poly_face((0, 1, 2, 3)), 0), 4 + 16 + 2 + 4)
        diagonals = struct.pack("<5IH2I", 4, 0, 1, 2, 3, 0x20, 0, 2)
        self.assertEqual(poly_face_size(diagonals, 0), len(diagonals))
        self.assertIsNone(poly_face_size(struct.pack("<I", 0xF4BE2F39) + bytes(32), 0))
        # Diagonals of a face with fewer than three corners would have a negative size.
        self.assertIsNone(poly_face_size(struct.pack("<3IH", 2, 0, 1, 0x20) + bytes(16), 0))
        self.assertIsNone(poly_face_size(b"\x04\x00", 0))

    def test_damaged_editable_poly_keeps_the_faces_before_the_damage(self):
        vertices = b"".join(struct.pack("<I3f", 0, *point) for point in ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)))
        faces = struct.pack("<I", 3) + self.QUADS + struct.pack("<I", 1000000) + bytes(8)
        poly = Node(0x08FE, [
            Node(0x0100, data=struct.pack("<I", 4) + vertices),
            Node(0x011A, data=faces),
        ])
        node = Node(0x0001, [Node(0x0962, data="Damaged")])
        context = SimpleNamespace(view_layer=bpy.context.view_layer)
        import_max.object_list.clear()

        created = create_editable_poly(context, ("damaged.max", set(), False, None), node, Node(0x0, [poly]), None)

        self.assertEqual(len(created), 1)
        obj = created[0]
        self.assertEqual(len(obj.data.polygons), 2)
        self.assertEqual(len(self.damage_notes()), 1)
        bpy.data.objects.remove(obj)
        import_max.object_list.clear()


def unwrap_modifier(vertices, faces):
    vertices = np.asarray(vertices, dtype="<f4")
    faces = np.asarray(faces, dtype="<u4")
    return Node(
        0x0011,
        [
            Node(0x0100, data=struct.pack("<I", len(vertices))),
            Node(0x0110, data=vertices.tobytes()),
            Node(0x0230, data=struct.pack("<I", len(faces))),
            Node(0x0240, data=faces.tobytes()),
        ],
    )


class UnwrapTests(unittest.TestCase):
    def setUp(self):
        face_sources.clear()

    def tearDown(self):
        face_sources.clear()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)

    def _triangle_pair(self, extra_degenerate=False):
        mesh = Mesh3d()
        mesh.verts = np.asarray(
            ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)), dtype=np.float32
        ).ravel()
        faces = [(0, 1, 2), (2, 3, 0)]
        if extra_degenerate:
            faces.insert(1, (0, 0, 1))
        mesh.faces = np.asarray(faces, dtype=np.uint32)
        node = SimpleNamespace(get_first=lambda chunk_type: None)
        settings = ("scene.max", {"UV"}, False, None)
        return create_shape(bpy.context, settings, node, mesh, None)[-1]

    def test_decodes_unwrap_payload(self):
        vertices, faces = get_unwrap_uvs(
            unwrap_modifier(((0, 0, 0), (1, 0, 0), (1, 1, 0)), ((0, 1, 2),))
        )

        np.testing.assert_allclose(vertices[2], (1, 1, 0))
        np.testing.assert_array_equal(faces, ((0, 1, 2),))

    def test_small_later_chunk_does_not_hide_the_early_layout(self):
        modifier = unwrap_modifier(((0, 0, 0), (1, 0, 0), (1, 1, 0)), ((0, 1, 2),))
        modifier.children.append(Node(0x0270, data=u32s(0)))
        vertices, faces = get_unwrap_uvs(modifier)
        self.assertEqual((len(vertices), len(faces)), (3, 1))

    def test_rejects_inconsistent_unwrap_payload(self):
        modifier = unwrap_modifier(((0, 0, 0),), ((0, 1, 2),))
        self.assertIsNone(get_unwrap_uvs(modifier))

    def test_applies_unwrap_by_source_face_index(self):
        obj = self._triangle_pair(extra_degenerate=True)
        vertices = ((0.1, 0.1, 0), (0.9, 0.1, 0), (0.9, 0.9, 0), (0.1, 0.9, 0), (0.5, 0.5, 0))
        # The degenerate middle face is dropped on import; its Unwrap face
        # must be skipped rather than shifting the faces after it.
        faces = ((0, 1, 2), (4, 4, 4), (2, 3, 0))

        self.assertTrue(apply_unwrap(obj, get_unwrap_uvs(unwrap_modifier(vertices, faces))))
        uv = np.empty(len(obj.data.loops) * 2)
        obj.data.uv_layers[0].data.foreach_get("uv", uv)
        np.testing.assert_allclose(
            uv.reshape(-1, 2),
            ((0.1, 0.1), (0.9, 0.1), (0.9, 0.9), (0.9, 0.9), (0.1, 0.9), (0.1, 0.1)),
            atol=1e-6,
        )

    def test_unwrap_of_a_face_selection_fills_only_those_faces(self):
        obj = self._triangle_pair(extra_degenerate=True)
        before = np.full(12, 0.5, dtype=np.float32)
        channel_one_layer(obj.data).data.foreach_set("uv", before)
        # MAX faces 1 (degenerate, dropped on import) and 2 are selected.
        unwrap = get_unwrap_uvs(unwrap_modifier(
            ((0, 0, 0), (1, 0, 0), (1, 1, 0)), ((0, 0, 0), (2, 1, 0))))

        self.assertFalse(apply_unwrap(obj, unwrap))
        self.assertFalse(apply_unwrap(obj, unwrap, np.array([False, False, True])))
        self.assertTrue(apply_unwrap(obj, unwrap, np.array([False, True, True])))
        uv = np.empty(12)
        obj.data.uv_layers[0].data.foreach_get("uv", uv)
        np.testing.assert_allclose(
            uv.reshape(-1, 2), ((0.5, 0.5),) * 3 + ((1, 1), (1, 0), (0, 0)), atol=1e-6)

    def _later_unwrap(self, vertices, faces, variable=False):
        """An Unwrap UVW as saved after 3ds Max 3."""
        table = b"".join(struct.pack("<3f2I", *vertex, 0, 1) for vertex in vertices)
        if variable:
            records = Node(0x0310, data=b"".join(
                struct.pack("<10I", 3, *face, number, 0, 16, 7, 8, 9) for number, face in enumerate(faces)))
        else:
            records = Node(0x0280, data=b"".join(
                struct.pack("<4I2iI12f", *face, 0, number, 0, 1, *([0.0] * 12)) for number, face in enumerate(faces)))
        return Node(0x001A, [Node(0x0100, data=u32s(len(vertices))), Node(0x0270, data=table),
                             Node(0x0230, data=u32s(len(faces))), records])

    def test_decodes_later_unwrap_layouts(self):
        vertices, faces = ((0, 0, 0), (1, 0, 0), (1, 0.5, 0)), ((0, 1, 2), (2, 1, 0))
        for variable in (False, True):
            with self.subTest(variable=variable):
                coords, corners = get_unwrap_uvs(self._later_unwrap(vertices, faces, variable))
                np.testing.assert_allclose(coords, vertices)
                np.testing.assert_array_equal(corners, faces)

    def test_later_unwrap_with_broken_data_is_left_out(self):
        nan = float("nan")
        with patch.object(import_max, "note") as note:
            # Saved scenes do hold unset coordinates; an unused one is harmless.
            self.assertIsNone(get_unwrap_uvs(self._later_unwrap(((nan, 0, 0), (1, 0, 0)), ((0, 1, 1),))))
            self.assertIn("non-finite", note.call_args.args[1])
            self.assertIsNone(get_unwrap_uvs(self._later_unwrap(((0, 0, 0),), ((0, 0, 1),))))
            short = self._later_unwrap(((0, 0, 0),), ((0, 0, 0),))
            short.get_first(0x0280).data += bytes(4)
            self.assertIsNone(get_unwrap_uvs(short))
        self.assertIsNotNone(get_unwrap_uvs(self._later_unwrap(((nan, 0, 0), (1, 0, 0)), ((1, 1, 1),))))
        quads = self._later_unwrap(((0, 0, 0),), ((0, 0, 0),), variable=True)
        quads.get_first(0x0310).data = u32s(4) + quads.get_first(0x0310).data[4:]
        self.assertIsNone(get_unwrap_uvs(quads))

    def test_skips_unwrap_with_different_face_count(self):
        obj = self._triangle_pair()
        unwrap = get_unwrap_uvs(unwrap_modifier(((0, 0, 0),), ((0, 0, 0),)))

        self.assertFalse(apply_unwrap(obj, unwrap))
        self.assertEqual(len(obj.data.uv_layers), 0)


def u32s(*values):
    return struct.pack("<%dI" % len(values), *values)


def edit_mesh_app(vertex_count, face_count, *, offsets=None, vertex_deletes=None,
                  face_deletes=None, faces=None, smoothing=None, output_vertices=None):
    delta = [Node(0x2810, data=u32s(face_count)), Node(0x2820, data=u32s(vertex_count))]
    if vertex_deletes is not None:
        delta.append(Node(0x2790, data=u32s(*vertex_deletes)))
    if face_deletes is not None:
        delta.append(Node(0x2800, data=u32s(*face_deletes)))
    if faces is not None:
        delta.append(Node(0x2780, data=u32s(*np.asarray(faces).ravel().tolist())))
    if smoothing is not None:
        delta.append(Node(0x2840, data=u32s(*smoothing)))
    local = [Node(0x2740, data=u32s(4)), Node(0x2765, delta)]
    if offsets is not None:
        local.append(Node(0x2760, data=np.asarray(offsets, dtype="<f4").tobytes()))
    if output_vertices is not None:
        local.append(Node(0x3000, data=u32s(output_vertices)))
    return Node(0x2500, [Node(0x2512, local)])


class EditMeshTests(unittest.TestCase):
    def setUp(self):
        face_sources.clear()

    def tearDown(self):
        face_sources.clear()
        for obj in list(bpy.data.objects):
            bpy.data.objects.remove(obj)

    def _two_quads(self):
        """Two separate quads (8 vertices, 4 triangles) with UVs and smoothing."""
        mesh = Mesh3d()
        mesh.verts = np.asarray(
            ((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0),
             (5, 0, 0), (6, 0, 0), (6, 1, 0), (5, 1, 0)), dtype=np.float32
        ).ravel()
        mesh.faces = np.asarray(((0, 1, 2), (2, 3, 0), (4, 5, 6), (6, 7, 4)), dtype=np.uint32)
        mesh.smoothing = np.asarray((1, 1, 2, 2), dtype=np.uint32)
        coords = np.asarray([(i / 10, i / 20, 0) for i in range(8)], dtype=np.float32).ravel()
        colors = np.asarray([(i / 8, 0.5, 2.0) for i in range(8)], dtype=np.float32).ravel()
        mesh.maps = {1: (coords, mesh.faces.copy()), 0: (colors, mesh.faces.copy())}
        node = SimpleNamespace(get_first=lambda chunk_type: None)
        settings = ("scene.max", {"UV"}, False, None)
        return create_shape(bpy.context, settings, node, mesh, None)[-1]

    def test_deletions_apply_to_the_shrinking_list(self):
        np.testing.assert_array_equal(delete_sequence(5, [3, 3]), (0, 1, 2))
        np.testing.assert_array_equal(delete_sequence(6, [0, 0, 2]), (2, 3, 5))
        self.assertIsNone(delete_sequence(2, [2]))
        self.assertIsNone(delete_sequence(2, [0, 0, 0]))
        rng = np.random.default_rng(7)
        for count in (1, 2, 17, 300):
            alive = list(range(count))
            deletions = []
            for _ in range(int(rng.integers(0, count + 1))):
                position = int(rng.integers(0, len(alive)))
                deletions.append(position)
                del alive[position]
            np.testing.assert_array_equal(delete_sequence(count, deletions), alive)

    def test_stale_input_counts_are_rejected_before_allocation(self):
        # A corrupt 0x2820 count must not size any array.
        app = edit_mesh_app(0xFFFFFFF0, 4, vertex_deletes=(0,))
        self.assertIsNone(get_edit_mesh(app, 8, 4))

    def test_vertex_offsets_move_input_vertices(self):
        obj = self._two_quads()
        offsets = np.zeros((8, 3)); offsets[1] = (0, 0, 3)
        edit = get_edit_mesh(edit_mesh_app(8, 4, offsets=offsets), 8, 4)

        self.assertTrue(apply_edit_mesh(obj, edit))
        self.assertEqual(tuple(obj.data.vertices[1].co), (1.0, 0.0, 3.0))
        self.assertEqual(len(obj.data.polygons), 4)

    def test_deletes_faces_and_vertices_and_carries_face_data(self):
        obj = self._two_quads()
        # Delete the first quad: vertices 0-3 and faces 0-1. Output faces use
        # the renumbered vertices 0-3 (former 4-7) and new smoothing groups.
        edit = get_edit_mesh(edit_mesh_app(
            8, 4,
            vertex_deletes=(0, 0, 0, 0),
            face_deletes=(0, 0),
            faces=((0, 1, 2), (2, 3, 0)),
            smoothing=(4, 4),
            output_vertices=4,
        ), 8, 4)

        self.assertTrue(apply_edit_mesh(obj, edit))
        mesh = obj.data
        self.assertEqual(len(mesh.vertices), 4)
        self.assertEqual(tuple(mesh.vertices[0].co), (5.0, 0.0, 0.0))
        uv = np.empty(len(mesh.loops) * 2); mesh.uv_layers[0].data.foreach_get("uv", uv)
        np.testing.assert_allclose(uv.reshape(-1, 2)[0], (0.4, 0.2), atol=1e-6)
        # Vertex color (channel 0) follows the same corners, saved values intact.
        self.assertEqual(mesh.color_attributes.active_color.name, "Color")
        color = np.empty(len(mesh.loops) * 4, dtype=np.float32)
        mesh.color_attributes["Color"].data.foreach_get("color", color)
        np.testing.assert_allclose(color.reshape(-1, 4)[0], (0.5, 0.5, 2.0, 1.0), atol=1e-6)
        groups = np.empty(2, dtype=np.int32)
        mesh.attributes["max_smoothing_group"].data.foreach_get("value", groups)
        np.testing.assert_array_equal(groups, (4, 4))
        # An Unwrap above pairs with the two output faces.
        self.assertEqual(face_sources[mesh.as_pointer()][0], 2)

    def test_rejects_mismatched_input_and_unknown_operations(self):
        obj = self._two_quads()
        self.assertIsNone(get_edit_mesh(edit_mesh_app(9, 4), 8, 4))
        self.assertIsNone(get_edit_mesh(edit_mesh_app(8, 4, output_vertices=7), 8, 4))
        app = edit_mesh_app(8, 4)
        app.children[0].children[1].children.append(Node(0x2771, data=bytes(12)))
        self.assertIsNone(get_edit_mesh(app, 8, 4))

    def test_mesh_delta_moves_input_vertices(self):
        obj = self._two_quads()
        edit = get_edit_mesh(mesh_delta_app(8, 4, moves=((1, (0, 0, 3)), (1, (0, 0, 1)))), 8, 4)

        self.assertTrue(apply_edit_mesh(obj, edit))
        self.assertEqual(tuple(obj.data.vertices[1].co), (1.0, 0.0, 4.0))
        self.assertEqual(len(obj.data.vertices), 8)
        self.assertEqual(len(obj.data.polygons), 4)

    def test_mesh_delta_moves_apply_over_a_triangulated_face_count(self):
        # Above an Editable Poly the delta stores the triangle count.
        obj = self._two_quads()
        edit = get_edit_mesh(mesh_delta_app(8, 7, moves=((2, (0, 0, 1)),)), 8, 4)

        self.assertTrue(apply_edit_mesh(obj, edit))
        self.assertEqual(tuple(obj.data.vertices[2].co), (1.0, 1.0, 1.0))
        self.assertEqual(len(obj.data.polygons), 4)

    def test_mesh_delta_appends_created_vertices_and_faces(self):
        obj = self._two_quads()
        # A new triangle on three created vertices (8-10); vertex 9 is then
        # moved, as vertex moves index the output list.
        edit = get_edit_mesh(mesh_delta_app(
            8, 4,
            creates=((0, 0, 5), (1, 0, 5), (0, 1, 5)),
            moves=((9, (1, 0, 0)),),
            faces=(((8, 9, 10), 4, 0x00000007), ((8, 8, 9), 4, 0x00000007)),
        ), 8, 4)

        self.assertTrue(apply_edit_mesh(obj, edit))
        mesh = obj.data
        self.assertEqual(len(mesh.vertices), 11)
        self.assertEqual(tuple(mesh.vertices[9].co), (2.0, 0.0, 5.0))
        # The degenerate second face is skipped; the first follows the input faces.
        self.assertEqual(len(mesh.polygons), 5)
        self.assertEqual(tuple(mesh.polygons[4].vertices), (8, 9, 10))
        self.assertEqual(mesh.attributes["max_smoothing_group"].data[4].value, 4)
        uv = np.empty(len(mesh.loops) * 2)
        mesh.uv_layers[0].data.foreach_get("uv", uv)
        np.testing.assert_array_equal(uv.reshape(-1, 2)[12:15], np.zeros((3, 2)))
        count, kept = face_sources[mesh.as_pointer()]
        self.assertEqual(count, 6)
        np.testing.assert_array_equal(kept, (0, 1, 2, 3, 4))

    def test_mesh_delta_rejects_unknown_or_malformed_data(self):
        self.assertIsNone(get_edit_mesh(mesh_delta_app(9, 4), 8, 4))
        # A face count of another shape (an Editable Poly's triangles) only
        # matters once faces are created.
        self.assertIsNone(get_edit_mesh(mesh_delta_app(8, 5, faces=(((0, 1, 2), 0, 0),)), 8, 4))
        # An undecoded chunk disables evaluation.
        app = mesh_delta_app(8, 4)
        app.children[0].children[1].children.append(Node(0x0290, data=u32s(1, 0)))
        self.assertIsNone(get_edit_mesh(app, 8, 4))
        # A clone, move, face or changed corner past the lists it refers to.
        self.assertIsNone(get_edit_mesh(mesh_delta_app(8, 4, clones=((8, (0, 0, 0)),)), 8, 4))
        self.assertIsNone(get_edit_mesh(mesh_delta_app(8, 4, remaps=((4, 1, (0, 1, 2)),)), 8, 4))
        self.assertIsNone(get_edit_mesh(mesh_delta_app(8, 4, remaps=((0, 1, (8, 1, 2)),)), 8, 4))
        self.assertIsNone(get_edit_mesh(mesh_delta_app(8, 4, smooths=((4, 1, 1),)), 8, 4))
        # A deletion list sized for another mesh.
        self.assertIsNone(get_edit_mesh(mesh_delta_app(8, 4, extra=[delete_bits(0x0270, 5, (0,))]), 8, 4))
        self.assertIsNone(get_edit_mesh(mesh_delta_app(8, 4, moves=((8, (0, 0, 1)),)), 8, 4))
        self.assertIsNone(get_edit_mesh(mesh_delta_app(8, 4, faces=(((0, 1, 8), 0, 0),)), 8, 4))
        # A table whose length disagrees with its count.
        short = mesh_delta_app(8, 4, moves=((1, (0, 0, 1)),))
        short.children[0].children[1].get_first(0x0140).data += bytes(4)
        self.assertIsNone(get_edit_mesh(short, 8, 4))


    def test_mesh_delta_clones_are_offsets_from_the_unmoved_original(self):
        obj = self._two_quads()
        edit = get_edit_mesh(mesh_delta_app(
            8, 4, clones=((2, (0, 0, 1)),), moves=((2, (0, 0, 9)),)), 8, 4)

        self.assertTrue(apply_edit_mesh(obj, edit))
        self.assertEqual(tuple(obj.data.vertices[2].co), (1.0, 1.0, 9.0))
        self.assertEqual(tuple(obj.data.vertices[8].co), (1.0, 1.0, 1.0))

    def test_mesh_delta_changes_corners_smoothing_and_deletes(self):
        obj = self._two_quads()
        # Weld vertex 3 to 2's clone: only corner 1 of face 1 (2, 3, 0) moves
        # to vertex 4 (the other corners in the record are ignored). Then the
        # last face and the vertices only it used go.
        edit = get_edit_mesh(mesh_delta_app(
            8, 4,
            remaps=((1, 0b010, (99, 4, 99)),),
            smooths=((0, 0b110, 0b111), (2, 0xFFFFFFFF, 0x80000000)),
            extra=[delete_bits(0x0170, 8, (3, 7)), delete_bits(0x0270, 4, (3,))],
        ), 8, 4)

        self.assertTrue(apply_edit_mesh(obj, edit))
        mesh = obj.data
        self.assertEqual(len(mesh.vertices), 6)
        # Former vertex 4 is now vertex 3.
        self.assertEqual([tuple(p.vertices) for p in mesh.polygons], [(0, 1, 2), (2, 3, 0), (3, 4, 5)])
        # The changed corner keeps the map vertex it had.
        uv = np.empty(len(mesh.loops) * 2)
        mesh.uv_layers[0].data.foreach_get("uv", uv)
        np.testing.assert_allclose(uv.reshape(-1, 2)[4], (0.3, 0.15), atol=1e-6)
        groups = np.empty(3, dtype=np.int32)
        mesh.attributes["max_smoothing_group"].data.foreach_get("value", groups)
        np.testing.assert_array_equal(groups.view(np.uint32), (0b111, 1, 0x80000000))
        count, kept = face_sources[mesh.as_pointer()]
        self.assertEqual(count, 3)
        np.testing.assert_array_equal(kept, (0, 1, 2))

    def test_mesh_delta_refuses_a_face_left_on_a_deleted_vertex(self):
        obj = self._two_quads()
        edit = get_edit_mesh(mesh_delta_app(8, 4, extra=[delete_bits(0x0170, 8, (0,))]), 8, 4)

        self.assertFalse(apply_edit_mesh(obj, edit))
        self.assertEqual(len(obj.data.vertices), 8)

    def test_mesh_delta_sets_material_ids(self):
        obj = self._two_quads()
        for name in ("First", "Second"):
            obj.data.materials.append(bpy.data.materials.new(name))
        import_max.material_slot_maps[obj.as_pointer()] = MaterialSlotMap({0: 0, 1: 1})
        # Face change values keep the material ID above five other bits; the
        # second record only hides an edge.
        edit = get_edit_mesh(mesh_delta_app(
            8, 4, changes=((1, 0x10, 1 << 5 | 7), (2, 0x01, 1 << 5))), 8, 4)
        try:
            self.assertTrue(apply_edit_mesh(obj, edit))
        finally:
            import_max.material_slot_maps.clear()
        self.assertEqual([p.material_index for p in obj.data.polygons], [0, 1, 0, 0])

    def test_mesh_delta_created_faces_take_their_created_uvs(self):
        obj = self._two_quads()
        uvs = ((0.5, 0.25, 0), (0.75, 0.25, 0), (0.5, 0.75, 0))
        edit = get_edit_mesh(mesh_delta_app(
            8, 4, faces=(((0, 1, 4), 1, 0), ((1, 2, 5), 1, 0)),
            maps=((1, 8, uvs, ((10, 8, 9), (0, 8, 9))),)), 8, 4)

        self.assertTrue(apply_edit_mesh(obj, edit))
        uv = np.empty(len(obj.data.loops) * 2)
        obj.data.uv_layers[0].data.foreach_get("uv", uv)
        np.testing.assert_allclose(
            uv.reshape(-1, 2)[12:],
            # The second face uses input map vertex 0, whose place is not kept.
            ((0.5, 0.75), (0.5, 0.25), (0.75, 0.25), (0, 0), (0, 0), (0, 0)), atol=1e-6)

    def test_mesh_delta_without_counts_or_edits_changes_nothing(self):
        obj = self._two_quads()
        edit = get_edit_mesh(mesh_delta_app(0, 0), 8, 4)
        self.assertTrue(apply_edit_mesh(obj, edit))
        self.assertEqual((len(obj.data.vertices), len(obj.data.polygons)), (8, 4))
        self.assertIsNone(get_edit_mesh(mesh_delta_app(0, 0, moves=((1, (0, 0, 1)),)), 8, 4))


    def test_edit_mesh_hands_up_its_face_selection(self):
        select = import_max.edit_mesh_selection
        bits = delete_bits(0x2755, 4, (1, 3))
        old = Node(0x2500, [Node(0x2512, [bits])])
        new = mesh_delta_app(8, 4)
        new.children[0].children[1].get_first(0x0420).children = delete_bits(0x0420, 4, (2,)).children

        def modifier(level):
            return Node(0x0014, [Node(0x2800, data=struct.pack("<H", level))])

        self.assertEqual(select(modifier(0), old, 4), import_max.WHOLE_OBJECT)
        kind, faces = select(modifier(2), old, 4)
        self.assertEqual((kind, faces.tolist()), ('FACE', [False, True, False, True]))
        kind, faces = select(modifier(3), new, 4)
        self.assertEqual((kind, faces.tolist()), ('FACE', [False, False, True, False]))
        # Level 2 is edges once the delta is a MeshDelta.
        self.assertEqual(select(modifier(2), new, 4), import_max.OTHER_SELECTION)
        # Another face count, a level never seen, or none at all.
        for unknown in (select(modifier(2), old, 5), select(modifier(3), old, 4), select(Node(0x0014), old, 4)):
            self.assertEqual(unknown, import_max.UNKNOWN_SELECTION)

    def test_saved_mesh_hands_up_its_face_selection(self):
        def chunk(level):
            return Node(0x08FE, [Node(0x092A, data=u32s(level)), delete_bits(0x092D, 4, (0,))])

        self.assertEqual(import_max.get_mesh_selection(chunk(1), 4), import_max.WHOLE_OBJECT)
        self.assertEqual(import_max.get_mesh_selection(chunk(2), 4), import_max.OTHER_SELECTION)
        kind, faces = import_max.get_mesh_selection(chunk(4), 4)
        self.assertEqual((kind, faces.tolist()), ('FACE', [True, False, False, False]))
        self.assertEqual(import_max.get_mesh_selection(chunk(4), 3), import_max.UNKNOWN_SELECTION)

    def test_uvw_map_above_a_face_selection_keeps_the_other_faces(self):
        obj = self._two_quads()
        layer = obj.data.uv_layers[0]
        before = np.empty(24, dtype=np.float32)
        layer.data.foreach_get("uv", before)
        settings = UVWMapSettings(map_type=MAP_PLANAR)
        import_max.apply_uvw_mappings(obj, [(settings, np.eye(4))], np.array([False, True, False, False]))
        after = np.empty(24, dtype=np.float32)
        obj.data.uv_layers[0].data.foreach_get("uv", after)
        before, after = before.reshape(-1, 3, 2), after.reshape(-1, 3, 2)
        np.testing.assert_array_equal(after[[0, 2, 3]], before[[0, 2, 3]])
        np.testing.assert_allclose(after[1], ((1.5, 1.5), (0.5, 1.5), (0.5, 0.5)), atol=1e-6)

    def test_smoothing_group_32_survives_an_edit_mesh(self):
        obj = self._two_quads()
        apply_smoothing_groups(obj.data, np.array((1, 0x80000000, 2, 2), dtype=np.uint32))
        self.assertTrue(apply_edit_mesh(obj, get_edit_mesh(mesh_delta_app(8, 4), 8, 4)))
        groups = np.empty(4, dtype=np.int32)
        obj.data.attributes["max_smoothing_group"].data.foreach_get("value", groups)
        np.testing.assert_array_equal(groups.view(np.uint32), (1, 0x80000000, 2, 2))


def delete_bits(chunk_type, count, indices):
    """A MeshDelta bit array chunk."""
    bits = np.zeros(count, dtype=np.uint8)
    bits[list(indices)] = 1
    packed = np.packbits(bits, bitorder='little').tobytes()
    return Node(chunk_type, [Node(0x2700, data=u32s(count) + packed.ljust((len(packed) + 3) // 4 * 4, bytes(1)))])


def mesh_delta_app(vertex_count, face_count, *, creates=(), clones=(), moves=(), faces=(), remaps=(),
                   changes=(), smooths=(), maps=(), extra=()):
    """Edit Mesh ModApp in the MeshDelta layout (0x2512 -> 0x4000)."""
    blob = [Node(0x0100, data=u32s(vertex_count)), Node(0x0110, data=u32s(face_count)), *extra]
    creates = [(0xFFFFFFFF, co) for co in creates] + list(clones)
    for chunk_type, records in ((0x0210, [(face, flags, *v) for face, flags, v in remaps]),
                                (0x0220, changes), (0x0230, smooths)):
        if records:
            blob.append(Node(chunk_type, data=u32s(len(records), *[value for record in records for value in record])))
    if moves:
        blob.append(Node(0x0140, data=u32s(len(moves)) + b"".join(
            struct.pack("<I3f", index, *offset) for index, offset in moves)))
    if creates:
        blob.append(Node(0x0130, data=u32s(len(creates)) + b"".join(
            struct.pack("<I3f", original, *co) for original, co in creates)))
    if faces:
        blob.append(Node(0x0208, data=u32s(len(faces)) + b"".join(
            struct.pack("<6I", 0xFFFFFFFF, *face, group, flags) for face, group, flags in faces)))
    # Bookkeeping the decoder must tolerate: a map-support container and a
    # face selection bit array.
    blob.append(Node(0x0300, [Node(0x0340, [Node(0x2700, data=u32s(0, 0))])], data=u32s(2)))
    # The map tables of all channels follow each other.
    for channel, count, coords, map_faces in maps:
        blob += [Node(0x0320, data=u32s(channel)), Node(0x0324, data=u32s(count)), Node(0x0328, data=u32s(face_count)),
                 Node(0x0334, data=u32s(len(coords)) + b"".join(struct.pack("<3f", *co) for co in coords)),
                 Node(0x0338, data=u32s(len(map_faces), *[v for face in map_faces for v in face]))]
    blob.append(Node(0x0420, [Node(0x2700, data=u32s(face_count, 0))]))
    local = [Node(0x2740, data=u32s(4)), Node(0x4000, blob)]
    return Node(0x2500, [Node(0x2512, local)])


def points(*xyz):
    return struct.pack("<I", len(xyz)) + b"".join(struct.pack("<3f", *p) for p in xyz)


def tri_faces(*faces, header=True):
    body = b"".join(struct.pack("<3I", *face) for face in faces)
    return (struct.pack("<I", len(faces)) + body) if header else body


def u32(value):
    return struct.pack("<i", value)


class MapChannelTests(unittest.TestCase):
    TRI = ((0, 1, 2),)
    UV = ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0))

    def tearDown(self):
        for mesh in list(bpy.data.meshes):
            bpy.data.meshes.remove(mesh)

    def test_max3_legacy_channel_ignores_0924(self):
        geometry = Node(0x08FE, [
            Node(0x0916, data=points(*self.UV)),
            Node(0x0918, data=tri_faces(*self.TRI, header=False)),
            Node(0x0924, data=u32(1065353216)),
        ])
        maps = read_mesh_map_channels(geometry, 1)
        self.assertEqual(sorted(maps), [1])
        np.testing.assert_array_equal(maps[1][1], self.TRI)

    def test_max5_legacy_color_and_unnumbered_group(self):
        geometry = Node(0x08FE, [
            Node(0x0916, data=points(*self.UV)),
            Node(0x0918, data=tri_faces(*self.TRI, header=False)),
            Node(0x0938, data=points((1, 0, 0), (0, 1, 0), (0, 0, 1))),
            Node(0x0942, data=tri_faces(*self.TRI, header=False)),
            Node(0x0924, data=u32(-65536)),
            Node(0x0956, data=u32(4)),
            Node(0x0958, data=u32(1)),
            Node(0x2398, data=u32(1)),
            Node(0x2394, data=points(*self.UV)),
            Node(0x2396, data=tri_faces(*self.TRI)),
        ])
        self.assertEqual(sorted(read_mesh_map_channels(geometry, 1)), [0, 1, 3])

    def test_numbered_groups(self):
        children = [Node(0x0956, data=u32(3))]
        for channel in (0, 1, 2):
            children += [
                Node(0x0959, data=u32(channel)),
                Node(0x2398, data=u32(1)),
                Node(0x2394, data=points(*self.UV)),
                Node(0x2396, data=tri_faces(*self.TRI)),
            ]
        maps = read_mesh_map_channels(Node(0x08FE, children), 1)
        self.assertEqual(sorted(maps), [0, 1, 2])

    def test_poly_channels(self):
        polygon = struct.pack("<4I", 3, 0, 1, 2)
        geometry = Node(0x08FE, [
            Node(0x0124, data=u32(-2)),
            Node(0x0128, data=points((0.5, 0.5, 0.5), (1, 1, 1), (0, 0, 0))),
            Node(0x012B, data=polygon),
            Node(0x0124, data=u32(1)),
            Node(0x0128, data=points(*self.UV)),
            Node(0x012B, data=polygon),
            Node(0x0124, data=u32(2)),  # incomplete: no faces
            Node(0x0128, data=points(*self.UV)),
        ])
        self.assertEqual(sorted(read_poly_map_channels(geometry)), [-2, 1])

    def _triangle(self, maps):
        mesh = Mesh3d()
        mesh.verts = np.asarray(self.UV, dtype=np.float32).ravel()
        mesh.faces = np.asarray(self.TRI, dtype=np.uint32)
        shape = draw_shape("maps", mesh, mesh.faces)
        draw_maps(shape, maps, "maps")
        return shape

    def test_draws_each_channel_kind(self):
        faces = np.asarray(self.TRI, dtype=np.uint32)
        uvw = np.asarray(((0, 0, 0), (1, 0, 0.5), (0, 1, 0)), dtype=np.float32).ravel()
        shape = self._triangle({
            3: (uvw, faces),
            -1: (np.full(9, 0.25, dtype=np.float32), faces),
            0: (np.asarray(((1, 0, 0), (0, 1, 0), (0, 0, 1)), dtype=np.float32).ravel(), faces),
            -2: (np.asarray(((0.5,) * 3, (1.75,) * 3, (0,) * 3), dtype=np.float32).ravel(), faces),
            1: (uvw, faces),
            -5: (uvw, faces),
            2: (uvw, np.zeros((2, 3), dtype=np.uint32)),  # wrong face count
        })
        self.assertEqual([layer.name for layer in shape.uv_layers], ["UVMap", "UVMap_3"])
        self.assertIn("UVMap_W", shape.attributes)
        self.assertIn("UVMap_3_W", shape.attributes)
        self.assertNotIn("UVMap_2", shape.attributes)
        color = [tuple(item.color) for item in shape.color_attributes["Color"].data]
        self.assertEqual(color, [(1, 0, 0, 0.5), (0, 1, 0, 1.75), (0, 0, 1, 0)])
        self.assertEqual(shape.color_attributes.active_color.name, "Color")
        self.assertEqual(tuple(shape.color_attributes["Illumination"].data[0].color), (0.25, 0.25, 0.25, 1))
        self.assertEqual([item.value for item in shape.attributes["max_vertex_alpha"].data], [0.5, 1.75, 0])

    def test_channels_past_uv_limit_become_vector_attributes(self):
        faces = np.asarray(self.TRI, dtype=np.uint32)
        uvw = np.asarray(self.UV, dtype=np.float32).ravel()
        shape = self._triangle({channel: (uvw, faces) for channel in range(1, 11)})
        self.assertEqual(len(shape.uv_layers), 8)
        self.assertEqual(shape.attributes["UVMap_10"].data_type, 'FLOAT_VECTOR')

    def test_channel_one_layer_is_found_by_name(self):
        faces = np.asarray(self.TRI, dtype=np.uint32)
        shape = self._triangle({2: (np.asarray(self.UV, dtype=np.float32).ravel(), faces)})
        layer = channel_one_layer(shape)
        self.assertEqual(layer.name, "UVMap")
        self.assertEqual(len(shape.uv_layers), 2)
        self.assertEqual(shape.uv_layers.active.name, "UVMap")


class UVWMapTests(unittest.TestCase):
    QUAD = (
        np.asarray(((-1, -2, 0), (1, -2, 0), (1, 2, 0), (-1, 2, 0)), dtype=np.float64),
        np.asarray((0, 1, 2, 3)),
        np.asarray((0,)),
        np.asarray((4,)),
    )

    def test_context_matrix_from_row_vector_mod_app(self):
        # Rotate 90 degrees about Z, then translate by (10, 20, 30).
        rows = (0.0, 1.0, 0.0, -1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 10.0, 20.0, 30.0, 4)
        matrix = get_context_matrix(Node(0x2500, [Node(0x2510, data=rows)]))

        np.testing.assert_allclose(matrix @ (1.0, 0.0, 0.0, 1.0), (10.0, 21.0, 30.0, 1.0))

    def test_planar_mapping_applies_icon_rotation_size_and_tiling(self):
        settings = UVWMapSettings(map_type=MAP_PLANAR, width=2.0, length=4.0, tile=(2.0, 1.0, 1.0))
        transform = object_to_gizmo(settings, np.eye(4), np.eye(4))

        uvw = map_corners(settings, transform, *self.QUAD)

        # The icon pre-rotation turns the gizmo 180 degrees about Z.
        np.testing.assert_allclose(uvw[:, 0], (2.0, 0.0, 0.0, 2.0), atol=1e-12)
        np.testing.assert_allclose(uvw[:, 1], (1.0, 1.0, 0.0, 0.0), atol=1e-12)

    def test_planar_mapping_follows_gizmo_and_context(self):
        settings = UVWMapSettings(map_type=MAP_PLANAR, width=2.0, length=4.0)
        gizmo = np.eye(4)
        gizmo[:3, 3] = (1.0, 0.0, 0.0)
        context = np.eye(4)
        context[:3, 3] = (-1.0, 0.0, 0.0)
        transform = object_to_gizmo(settings, gizmo, context, rotate_icon=False)

        uvw = map_corners(settings, transform, *self.QUAD)

        # Object x -> context x - 1 -> gizmo (x - 2) / width.
        np.testing.assert_allclose(uvw[:, 0], (-1.0, 0.0, 0.0, -1.0))

    def test_box_mapping_projects_each_side_unmirrored(self):
        settings = UVWMapSettings(map_type=MAP_BOX)
        transform = object_to_gizmo(settings, np.eye(4), np.eye(4), rotate_icon=False)
        point = (0.2, 0.3, 0.1)
        expected = {
            (1, 0, 0): (0.3, 0.1),
            (-1, 0, 0): (-0.3, 0.1),
            (0, 1, 0): (-0.2, 0.1),
            (0, -1, 0): (0.2, 0.1),
            (0, 0, 1): (0.2, 0.3),
            (0, 0, -1): (-0.2, 0.3),
        }
        for normal, (u, v) in expected.items():
            with self.subTest(normal=normal):
                normal = np.asarray(normal, dtype=np.float64)
                tangent = np.roll(np.abs(normal), 1)
                bitangent = np.cross(normal, tangent)
                corners = np.asarray((point, point + tangent * 0.1, point + bitangent * 0.1))
                uvw = map_corners(
                    settings,
                    transform,
                    corners,
                    np.asarray((0, 1, 2)),
                    np.asarray((0,)),
                    np.asarray((3,)),
                )
                np.testing.assert_allclose(uvw[0, :2], (u + 0.5, v + 0.5), atol=1e-12)

    def test_cylindrical_mapping_seam_and_height(self):
        settings = UVWMapSettings(map_type=MAP_CYLINDRICAL, height=2.0)
        transform = object_to_gizmo(settings, np.eye(4), np.eye(4), rotate_icon=False)
        angles = np.radians((170.0, -170.0, -170.0, 170.0))
        heights = (0.0, 0.0, 1.0, 1.0)
        corners = np.c_[np.cos(angles), np.sin(angles), heights]

        uvw = map_corners(
            settings,
            transform,
            corners,
            np.arange(4),
            np.asarray((0,)),
            np.asarray((4,)),
        )

        self.assertLess(np.ptp(uvw[:, 0]), 0.1)
        np.testing.assert_allclose(uvw[:, 1], (0.5, 0.5, 1.0, 1.0))
        point = map_corners(
            settings,
            transform,
            np.asarray(((0.0, 1.0, 0.0), (0.0, 1.0, 0.1), (0.0, 1.1, 0.0))),
            np.arange(3),
            np.asarray((0,)),
            np.asarray((3,)),
        )
        self.assertAlmostEqual(point[0, 0], 0.75)

    def test_flip_mirrors_before_tiling(self):
        settings = UVWMapSettings(
            map_type=MAP_PLANAR, width=2.0, flip=(True, False, False), tile=(3.0, 1.0, 1.0)
        )
        transform = object_to_gizmo(settings, np.eye(4), np.eye(4), rotate_icon=False)

        uvw = map_corners(settings, transform, *self.QUAD)

        np.testing.assert_allclose(uvw[:, 0], (3.0, 0.0, 0.0, 3.0))

    def test_rejects_unverified_map_types(self):
        settings = UVWMapSettings(map_type=MAP_FACE)
        with self.assertRaises(ValueError):
            map_corners(settings, np.eye(4), *self.QUAD)

    def test_settings_from_legacy_paramblock(self):
        settings = UVWMapSettings.from_paramblock(
            {0: 4, 1: 2.0, 2: 3.0, 3: 1.0, 4: 1, 5: 0, 6: 0, 7: 0, 8: 0,
             9: 10.0, 10: 20.0, 11: 30.0, 12: 1}
        )

        self.assertEqual(settings.map_type, MAP_BOX)
        self.assertEqual(settings.tile, (2.0, 3.0, 1.0))
        self.assertEqual(settings.flip, (True, False, False))
        self.assertEqual((settings.length, settings.width, settings.height), (10.0, 20.0, 30.0))
        self.assertEqual(settings.axis, 1)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
