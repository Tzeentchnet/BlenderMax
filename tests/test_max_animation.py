# SPDX-License-Identifier: GPL-3.0-or-later

from __future__ import annotations

import hashlib
import math
import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import bpy
import numpy as np
from mathutils import Euler, Matrix, Vector


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from source import import_max  # noqa: E402
from source.import_max import (  # noqa: E402
    Mesh3d,
    apply_smoothing_groups,
    calc_point_3d,
    draw_shape,
    get_multi_material_ids,
    get_mesh_polys,
    remap_material_indices,
)
from source.max_animation import (  # noqa: E402
    ActionBuilder,
    TICKS_PER_SECOND,
    euler_quaternion,
    extract_transform_tracks,
    max_quaternion,
    max_scale_matrix,
    sample_transform,
)
from tools.blender_import import validate_scene_stats  # noqa: E402
from tools.inspect_max import (  # noqa: E402
    data_summary,
    derived_stack_summaries,
)


class Chunk:
    def __init__(self, guid: int, chunks=None, references=None, data=b""):
        self.guid = guid
        self.types = guid
        self.chunks = chunks or {}
        self.children = list(self.chunks.values())
        self.references = references or []
        self.data = data

    def get_first(self, chunk_type: int):
        return self.chunks.get(chunk_type)


def key_data(
    record_size: int,
    values: list[tuple[int, tuple[float, ...]]],
    *,
    flags: list[int] | None = None,
    fields: list[dict[int, tuple[float, ...]]] | None = None,
) -> bytes:
    data = bytearray(record_size * len(values))
    for index, (time, value) in enumerate(values):
        offset = index * record_size
        struct.pack_into("<iI", data, offset, time, flags[index] if flags else 0)
        struct.pack_into("<%df" % len(value), data, offset + 8, *value)
        if fields:
            for field_offset, field_value in fields[index].items():
                struct.pack_into(
                    "<%df" % len(field_value),
                    data,
                    offset + field_offset,
                    *field_value,
                )
    return bytes(data)


class AnimationTests(unittest.TestCase):
    def setUp(self):
        bpy.ops.wm.read_factory_settings(use_empty=True)

    def test_static_xyz_components_keep_their_axis_and_default(self):
        x = Chunk(0x2007, chunks={0x2501: Chunk(0x2501, data=struct.pack("<f", 1.5))})
        wired = Chunk(0x71F11549498702E7, references=[
            Chunk(0x2007, chunks={0x2501: Chunk(0x2501, data=struct.pack("<f", 2.5))})])
        unsaved = Chunk(0x2007)  # e.g. a script or expression float
        xyz = Chunk(0xFFEE238A118F7E02, references=[x, None, unsaved])
        with patch.object(import_max, "get_references", lambda c: c.references if c is not None else []), \
                patch.object(import_max, "get_guid", lambda c: c.guid):
            self.assertEqual(import_max.get_bezier_floats(xyz), [1.5, 0.0, 0.0])
            self.assertEqual(import_max.get_bezier_floats(xyz, 1.0), [1.5, 1.0, 1.0])
            xyz.references = [unsaved, wired]
            self.assertEqual(import_max.get_bezier_floats(xyz), [0.0, 2.5, 0.0])

    def test_linear_controllers_have_a_static_value(self):
        position = Chunk(0x2002, chunks={0x2503: Chunk(0x2503, data=(1.0, -2.0, 3.0))})
        # A half turn about Z, as 3ds Max saves it.
        rotation = Chunk(0x2003, chunks={0x2504: Chunk(0x2504, data=(-0.0, -0.0, -1.0, 0.0))})
        prs = Chunk(0x2005, references=[position, rotation, None])
        with patch.object(import_max, "get_references", lambda c: c.references if c is not None else []), \
                patch.object(import_max, "get_guid", lambda c: c.guid):
            self.assertEqual(tuple(import_max.get_position(position)), (1.0, -2.0, 3.0))
            matrix = import_max.create_matrix(prs)
        self.assertEqual(tuple(matrix.translation), (1.0, -2.0, 3.0))
        for got, want in zip(matrix.to_3x3() @ Vector((1.0, 2.0, 0.0)), (-1.0, -2.0, 0.0)):
            self.assertAlmostEqual(got, want, places=6)

    def test_extracts_numpy_accelerated_prs_tracks(self):
        position = Chunk(
            0x2008,
            chunks={
                0x2524: Chunk(
                    0x2524,
                    data=key_data(
                        56,
                        [(0, (0.0, 0.0, 0.0)), (160, (1.0, 2.0, 3.0))],
                    ),
                )
            },
        )
        rotation = Chunk(
            0x442313,
            chunks={
                0x2522: Chunk(
                    0x2522,
                    data=key_data(
                        92,
                        [(0, (0.0, 0.0, 0.0, 1.0)), (160, (0.0, 0.0, 1.0, 0.0))],
                    ),
                )
            },
        )
        scale = Chunk(
            0x2010,
            chunks={
                0x2519: Chunk(
                    0x2519,
                    data=key_data(
                        92,
                        [(0, (1.0, 1.0, 1.0)), (160, (2.0, 2.0, 2.0))],
                    ),
                )
            },
        )
        prs = Chunk(0x2005, references=[position, rotation, scale])

        tracks = extract_transform_tracks(
            prs,
            lambda chunk: chunk.guid,
            lambda chunk: chunk.references,
        )

        self.assertTrue(tracks.animated)
        np.testing.assert_array_equal(tracks.position.times, (0.0, 160.0))
        np.testing.assert_allclose(tracks.position.values[1], (1.0, 2.0, 3.0))
        np.testing.assert_allclose(tracks.rotation.values[0], (1.0, 0.0, 0.0, 0.0))
        np.testing.assert_allclose(tracks.scale.values[1, :3], (2.0, 2.0, 2.0))

    def test_uvw_face_indices_with_and_without_count_header(self):
        faces = [[0, 1, 2], [2, 3, 0]]
        headerless = SimpleNamespace(data=np.asarray(faces, dtype="<u4").tobytes())
        headed = SimpleNamespace(
            data=np.asarray([2] + sum(faces, []), dtype="<u4").tobytes()
        )

        np.testing.assert_array_equal(
            import_max.get_uvw_coords(headerless, face_count=2), faces
        )
        np.testing.assert_array_equal(
            import_max.get_uvw_coords(headed, face_count=2), faces
        )
        np.testing.assert_array_equal(import_max.get_uvw_coords(headed), faces)

    def test_missing_ole_stream_raises_file_not_found(self):
        maxfile = object.__new__(import_max.ImportMaxFile)
        maxfile.root = SimpleNamespace(
            sid=0,
            name="Root Entry",
            kids=[SimpleNamespace(sid=1, name="Scene", kids=[])],
        )

        self.assertEqual(maxfile._find("scene"), 1)
        with self.assertRaisesRegex(FileNotFoundError, "ClassDirectory3"):
            maxfile._find("ClassDirectory3")

    def test_reads_legacy_class_directory_2(self):
        class_directory = Chunk(0)
        calls = []

        def fake_read_chunks(_maxfile, name, *_args, **_kwargs):
            calls.append(name)
            if name == "ClassDirectory3":
                raise FileNotFoundError(name)
            return [class_directory]

        previous = import_max.CLS_DIR3_LIST
        self.addCleanup(setattr, import_max, "CLS_DIR3_LIST", previous)
        with patch.object(import_max, "read_chunks", side_effect=fake_read_chunks):
            import_max.read_class_directory(object(), "legacy.max")

        self.assertEqual(calls, ["ClassDirectory3", "ClassDirectory2"])
        self.assertIs(import_max.CLS_DIR3_LIST[0], class_directory)

    def test_rejects_empty_corpus_imports(self):
        with self.assertRaisesRegex(ValueError, "empty scene"):
            validate_scene_stats(
                {
                    "finite_transforms": True,
                    "objects": 0,
                }
            )

    def test_extracts_supported_modern_key_layouts(self):
        cases = (
            ("position", 0x2002, 0x2513, 20, (1.0, 2.0, 3.0)),
            ("position", 0x442312, 0x2521, 64, (1.0, 2.0, 3.0)),
            ("position", 0x2008, 0x2526, 80, (1.0, 2.0, 3.0)),
            ("rotation", 0x2003, 0x2514, 24, (0.0, 0.0, 0.0, 1.0)),
            ("scale", 0x2004, 0x2515, 36, (1.0, 2.0, 3.0)),
            ("scale", 0x442315, 0x2523, 112, (1.0, 2.0, 3.0)),
            ("scale", 0x2010, 0x2528, 148, (1.0, 2.0, 3.0)),
        )
        for track_name, controller_guid, chunk_type, record_size, value in cases:
            with self.subTest(track=track_name, chunk=hex(chunk_type)):
                controller = Chunk(
                    controller_guid,
                    chunks={
                        chunk_type: Chunk(
                            chunk_type,
                            data=key_data(record_size, [(0, value), (160, value)]),
                        )
                    },
                )
                references = [None, None, None]
                references[{"position": 0, "rotation": 1, "scale": 2}[track_name]] = controller
                tracks = extract_transform_tracks(
                    Chunk(0x2005, references=references),
                    lambda chunk: chunk.guid,
                    lambda chunk: chunk.references,
                )
                track = getattr(tracks, track_name)
                self.assertIsNotNone(track)
                np.testing.assert_array_equal(track.times, (0.0, 160.0))
                expected = (1.0, 0.0, 0.0, 0.0) if track_name == "rotation" else value
                np.testing.assert_allclose(track.values[0, :len(expected)], expected)

    def test_evaluates_legacy_and_modern_bezier_tangents(self):
        cases = (
            ("position", 0x2008, 0x2524, 56, 20, 32, 3),
            ("position", 0x2008, 0x2526, 80, 20, 32, 3),
            ("scale", 0x2010, 0x2519, 92, 36, 64, 7),
            ("scale", 0x2010, 0x2528, 148, 36, 64, 7),
        )
        for track_name, controller_guid, chunk_type, record_size, in_offset, out_offset, components in cases:
            with self.subTest(track=track_name, chunk=hex(chunk_type)):
                start = (0.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0)[:components]
                end = (1.0, 1.0, 1.0, 0.0, 0.0, 0.0, 1.0)[:components]
                tangent = 0.03 if track_name == "position" else 0.03 * TICKS_PER_SECOND
                data = key_data(
                    record_size,
                    [(0, start), (100, end)],
                    fields=[
                        {out_offset: (tangent, 0.0, 0.0)},
                        {in_offset: (-tangent, 0.0, 0.0)},
                    ],
                )
                controller = Chunk(
                    controller_guid,
                    chunks={chunk_type: Chunk(chunk_type, data=data)},
                )
                references = [None, None, None]
                references[0 if track_name == "position" else 2] = controller
                track = getattr(
                    extract_transform_tracks(
                        Chunk(0x2005, references=references),
                        lambda chunk: chunk.guid,
                        lambda chunk: chunk.references,
                    ),
                    track_name,
                )

                self.assertEqual(track.interpolation, "BEZIER")
                np.testing.assert_allclose(
                    track.evaluate_vectors(np.asarray((25.0,)))[:, 0],
                    (0.4375,),
                )

    def test_evaluates_bezier_step_tangent(self):
        position = Chunk(
            0x2008,
            chunks={
                0x2526: Chunk(
                    0x2526,
                    data=key_data(
                        80,
                        [(0, (0.0, 0.0, 0.0)), (100, (1.0, 0.0, 0.0))],
                        flags=[2 << 10, 0],
                    ),
                )
            },
        )
        track = extract_transform_tracks(
            Chunk(0x2005, references=[position, None, None]),
            lambda chunk: chunk.guid,
            lambda chunk: chunk.references,
        ).position

        np.testing.assert_allclose(
            track.evaluate_vectors(np.asarray((25.0, 99.0, 100.0)))[:, 0],
            (0.0, 0.0, 1.0),
        )

    def test_evaluates_tcb_tension_continuity_bias_and_ease(self):
        def position_track(
            values: list[tuple[int, tuple[float, ...]]],
            parameters: list[tuple[float, ...]],
        ):
            position = Chunk(
                0x442312,
                chunks={
                    0x2521: Chunk(
                        0x2521,
                        data=key_data(
                            64,
                            values,
                            fields=[{20: value} for value in parameters],
                        ),
                    )
                },
            )
            return extract_transform_tracks(
                Chunk(0x2005, references=[position, None, None]),
                lambda chunk: chunk.guid,
                lambda chunk: chunk.references,
            ).position

        tension = position_track(
            [(0, (0.0, 0.0, 0.0)), (100, (1.0, 0.0, 0.0))],
            [(1.0, 0.0, 0.0, 0.0, 0.0)] * 2,
        )
        continuity = position_track(
            [
                (0, (0.0, 0.0, 0.0)),
                (100, (1.0, 0.0, 0.0)),
                (200, (3.0, 0.0, 0.0)),
            ],
            [
                (0.0, 0.0, 0.0, 0.0, 0.0),
                (0.0, 1.0, 0.0, 0.0, 0.0),
                (0.0, 0.0, 0.0, 0.0, 0.0),
            ],
        )
        bias = position_track(
            [
                (0, (0.0, 0.0, 0.0)),
                (100, (1.0, 0.0, 0.0)),
                (200, (3.0, 0.0, 0.0)),
            ],
            [
                (0.0, 0.0, 0.0, 0.0, 0.0),
                (0.0, 0.0, 1.0, 0.0, 0.0),
                (0.0, 0.0, 0.0, 0.0, 0.0),
            ],
        )
        ease = position_track(
            [(0, (0.0, 0.0, 0.0)), (100, (1.0, 0.0, 0.0))],
            [
                (0.0, 0.0, 0.0, 0.0, 0.5),
                (0.0, 0.0, 0.0, 0.0, 0.0),
            ],
        )

        self.assertEqual(tension.interpolation, "TCB")
        np.testing.assert_allclose(
            tension.evaluate_vectors(np.asarray((25.0,)))[:, 0],
            (0.15625,),
        )
        np.testing.assert_allclose(
            continuity.evaluate_vectors(np.asarray((50.0,)))[:, 0],
            (0.3125,),
        )
        np.testing.assert_allclose(
            bias.evaluate_vectors(np.asarray((50.0,)))[:, 0],
            (0.5,),
        )
        np.testing.assert_allclose(
            ease.evaluate_vectors(np.asarray((25.0,)))[:, 0],
            (1.0 / 12.0,),
        )

    def test_evaluates_tcb_quaternion_ease_with_squad(self):
        half_angle = np.sqrt(0.5)
        rotation = Chunk(
            0x442313,
            chunks={
                0x2522: Chunk(
                    0x2522,
                    data=key_data(
                        92,
                        [
                            (0, (0.0, 0.0, 0.0, 1.0)),
                            (100, (0.0, 0.0, half_angle, half_angle)),
                        ],
                        fields=[
                            {24: (0.0, 0.0, 0.0, 0.0, 0.5)},
                            {24: (0.0, 0.0, 0.0, 0.0, 0.0)},
                        ],
                    ),
                )
            },
        )
        track = extract_transform_tracks(
            Chunk(0x2005, references=[None, rotation, None]),
            lambda chunk: chunk.guid,
            lambda chunk: chunk.references,
        ).rotation

        quaternion = track.evaluate_quaternions(np.asarray((25.0,)))[0]
        self.assertAlmostEqual(quaternion.angle, np.deg2rad(7.5), places=5)
        self.assertAlmostEqual(quaternion.magnitude, 1.0, places=6)

    def test_converts_max_quaternion_and_scale_axis(self):
        quaternion = max_quaternion((1.0, 2.0, 3.0, 4.0))
        expected = np.asarray((4.0, -1.0, -2.0, -3.0), dtype=np.float64)
        expected /= np.linalg.norm(expected)
        np.testing.assert_allclose(tuple(quaternion), expected)

        half_angle = np.sqrt(0.5)
        matrix = max_scale_matrix(
            (2.0, 3.0, 4.0, 0.0, 0.0, half_angle, half_angle)
        )
        np.testing.assert_allclose(
            np.asarray(matrix),
            np.diag((3.0, 2.0, 4.0, 1.0)),
            atol=1e-6,
        )

    def test_rejects_malformed_key_payload(self):
        position = Chunk(
            0x2002,
            chunks={0x2513: Chunk(0x2513, data=b"\0" * 19)},
        )
        prs = Chunk(0x2005, references=[position, None, None])
        with self.assertRaisesRegex(ValueError, "expected a multiple of 20"):
            extract_transform_tracks(
                prs,
                lambda chunk: chunk.guid,
                lambda chunk: chunk.references,
            )

    def test_reads_scene_timing_from_config(self):
        import_max.CONFIG = [
            Chunk(
                0x20B0,
                chunks={
                    0x0010: Chunk(0x0010, data=struct.pack("<i", 24)),
                    0x0050: Chunk(0x0050, data=struct.pack("<i", 160)),
                    0x0060: Chunk(0x0060, data=struct.pack("<i", 4960)),
                    0x0070: Chunk(0x0070, data=struct.pack("<i", 320)),
                },
            )
        ]

        self.assertEqual(
            import_max.get_scene_timing(),
            {
                "fps": 24,
                "start_tick": 160,
                "end_tick": 4960,
                "current_tick": 320,
            },
        )

    def test_decodes_and_remaps_sparse_multi_material_ids(self):
        for chunk_type, header_size in ((0x000A, 11), (0x000E, 15)):
            with self.subTest(chunk=hex(chunk_type)):
                data = bytearray(header_size + 4 + 10)
                struct.pack_into("<HH", data, 0, 3, 0x0801)
                struct.pack_into("<I", data, header_size, 2)
                data[header_size + 4] = 0x40
                struct.pack_into("<i", data, header_size + 5, 1)
                data[header_size + 9] = 0x40
                struct.pack_into("<i", data, header_size + 10, 3)
                parameter_block = Chunk(
                    0x82,
                    chunks={chunk_type: Chunk(chunk_type, data=bytes(data))},
                )

                self.assertEqual(
                    get_multi_material_ids(parameter_block, 2),
                    [0, 2],
                )
                np.testing.assert_array_equal(
                    remap_material_indices(
                        np.asarray((0, 2, 2), dtype=np.int32),
                        {0: 0, 2: 1},
                    ),
                    (0, 1, 1),
                )

    def test_summarizes_bounded_binary_evidence(self):
        data = bytes(range(256))

        summary = data_summary(data)

        self.assertEqual(summary["length"], 256)
        self.assertEqual(summary["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(
            summary["hex"],
            data[:128].hex(" "),
        )

    def test_pairs_derived_modifier_and_mod_app_slots(self):
        modifiers = [
            SimpleNamespace(types=0x100),
            None,
        ]
        mod_apps = [
            SimpleNamespace(types=0x2500),
            SimpleNamespace(types=0x2500),
        ]
        base_object = SimpleNamespace(types=0x0914)
        wrapper = SimpleNamespace(
            types=0x2032,
            children=mod_apps,
        )

        def summarize(chunk, _depth, _seen):
            return None if chunk is None else {"type": chunk.types}

        with (
            patch(
                "tools.inspect_max.import_max.get_references",
                return_value=[*modifiers, base_object],
            ),
            patch("tools.inspect_max.import_max.get_guid", return_value=0),
            patch("tools.inspect_max.chunk_summary", side_effect=summarize),
        ):
            stacks = derived_stack_summaries(wrapper, 4)

        self.assertEqual(len(stacks), 1)
        self.assertEqual(stacks[0]["slots"][0]["modifier"]["type"], 0x100)
        self.assertEqual(stacks[0]["slots"][0]["mod_app"]["type"], 0x2500)
        self.assertIsNone(stacks[0]["slots"][1]["modifier"])
        self.assertEqual(
            stacks[0]["base_object"]["type"],
            base_object.types,
        )

    def test_decodes_editable_mesh_smoothing_groups(self):
        face_flags = (7 << 16) | 5
        data = struct.pack(
            "<6I",
            1,
            0,
            1,
            2,
            0x80000001,
            face_flags,
        )

        faces, materials, smoothing = get_mesh_polys(data)

        np.testing.assert_array_equal(faces, ((0, 1, 2),))
        np.testing.assert_array_equal(materials, (7,))
        np.testing.assert_array_equal(smoothing, (0x80000001,))

    def test_decodes_editable_poly_smoothing_groups(self):
        data = struct.pack(
            "<5IHI",
            1,
            3,
            0,
            1,
            2,
            0x10,
            0x40000002,
        )
        points = calc_point_3d(Chunk(0x011A, data=data))
        mesh = Mesh3d()
        mesh.set(points)

        self.assertEqual(mesh.faces, [(0, 1, 2)])
        self.assertEqual(mesh.smoothing, [0x40000002])

    def test_applies_smoothing_groups_to_blender_edges_and_normals(self):
        vertices = np.asarray(
            (
                (0.0, 0.0, 0.0),
                (1.0, 0.0, 0.0),
                (0.0, 1.0, 0.0),
                (0.0, 0.0, 1.0),
            ),
            dtype=np.float32,
        )
        faces = [(0, 1, 2), (0, 3, 1)]

        smooth_shape = draw_shape(
            "OverlappingGroups",
            SimpleNamespace(verts=vertices),
            faces,
        )
        apply_smoothing_groups(smooth_shape, (1, 3))
        smooth_shape.update()

        split_shape = draw_shape(
            "DisjointGroups",
            SimpleNamespace(verts=vertices),
            faces,
        )
        apply_smoothing_groups(split_shape, (0x80000001, 2))
        split_shape.update()

        flat_shape = draw_shape(
            "ZeroGroup",
            SimpleNamespace(verts=vertices),
            faces,
        )
        apply_smoothing_groups(flat_shape, (0, 1))

        def shared_edge(shape):
            return next(
                edge
                for edge in shape.edges
                if set(edge.vertices) == {0, 1}
            )

        self.assertFalse(shared_edge(smooth_shape).use_edge_sharp)
        self.assertTrue(shared_edge(split_shape).use_edge_sharp)
        self.assertTrue(shared_edge(flat_shape).use_edge_sharp)
        self.assertTrue(all(polygon.use_smooth for polygon in split_shape.polygons))
        self.assertFalse(flat_shape.polygons[0].use_smooth)

        stored = np.empty(2, dtype=np.int32)
        split_shape.attributes["max_smoothing_group"].data.foreach_get(
            "value",
            stored,
        )
        np.testing.assert_array_equal(
            stored.view(np.uint32),
            (0x80000001, 2),
        )

        smooth_normals = [
            smooth_shape.corner_normals[0].vector,
            smooth_shape.corner_normals[3].vector,
        ]
        split_normals = [
            split_shape.corner_normals[0].vector,
            split_shape.corner_normals[3].vector,
        ]
        np.testing.assert_allclose(smooth_normals[0], smooth_normals[1])
        self.assertLess(split_normals[0].dot(split_normals[1]), 0.1)

    @staticmethod
    def _bezier_float(
        keys: list[tuple[int, float, float, float]],
        *,
        legacy: bool = False,
        flags: list[int] | None = None,
        lengths: list[tuple[float, float]] | None = None,
    ) -> Chunk:
        """Bezier Float controller from (tick, value, in_tangent, out_tangent) keys."""
        record_size = 20 if legacy else 28
        chunk_type = 0x2516 if legacy else 0x2525
        fields = []
        for index, (_time, _value, in_tangent, out_tangent) in enumerate(keys):
            field = {12: (in_tangent, out_tangent)}
            if not legacy:
                field[20] = lengths[index] if lengths else (1.0 / 3.0, 1.0 / 3.0)
            fields.append(field)
        data = key_data(
            record_size,
            [(time, (value,)) for time, value, _in, _out in keys],
            flags=flags,
            fields=fields,
        )
        return Chunk(0x2007, chunks={chunk_type: Chunk(chunk_type, data=data)})

    def _extract(self, position=None, rotation=None, scale=None):
        return extract_transform_tracks(
            Chunk(0x2005, references=[position, rotation, scale]),
            lambda chunk: chunk.guid,
            lambda chunk: chunk.references,
        )

    def test_decodes_position_xyz_bezier_float_tracks(self):
        x = self._bezier_float([(0, 0.0, 0.0, 0.0), (160, 10.0, 0.0, 0.0)])
        y = self._bezier_float(
            [(0, 0.0, 0.0, 0.0), (160, 10.0, 0.0, 0.0)],
            legacy=True,
        )
        z = Chunk(0x2007, chunks={0x2501: Chunk(0x2501, data=(5.0,))})
        position = Chunk(0xFFEE238A118F7E02, references=[x, y, z])

        tracks = self._extract(position=position)

        self.assertTrue(tracks.animated)
        np.testing.assert_array_equal(tracks.key_times(), (0.0, 160.0))
        values = tracks.position.evaluate_vectors(np.array([0.0, 40.0, 80.0, 160.0]))
        # Flat tangents with one-third handles: B(0.25) = 10 * (3 * 0.75 * 0.0625 + 0.015625).
        np.testing.assert_allclose(values[:, 0], (0.0, 1.5625, 5.0, 10.0))
        np.testing.assert_allclose(values[:, 1], values[:, 0])
        np.testing.assert_allclose(values[:, 2], 5.0)

    def test_bezier_float_tangents_are_value_per_tick(self):
        slope = 10.0 / 160.0
        track = self._extract(
            position=Chunk(
                0xFFEE238A118F7E02,
                references=[
                    self._bezier_float([(0, 0.0, -slope, slope), (160, 10.0, -slope, slope)]),
                    None,
                    None,
                ],
            )
        ).position
        np.testing.assert_allclose(
            track.evaluate_vectors(np.array([40.0, 120.0]))[:, 0],
            (2.5, 7.5),
        )

    def test_bezier_float_weighted_handle_lengths(self):
        lengths = [(0.5, 0.5), (0.5, 0.5)]
        track = self._extract(
            position=Chunk(
                0xFFEE238A118F7E02,
                references=[
                    self._bezier_float(
                        [(0, 0.0, 0.0, 0.0), (160, 10.0, 0.0, 0.0)],
                        lengths=lengths,
                    ),
                    None,
                    None,
                ],
            )
        ).position

        # Reference: densely sample the 2D Bezier (time, value) and interpolate.
        u = np.linspace(0.0, 1.0, 200001)
        inverse = 1.0 - u
        time = 160.0 * (3 * inverse**2 * u * 0.5 + 3 * inverse * u**2 * 0.5 + u**3)
        value = 10.0 * (3 * inverse * u**2 + u**3)
        sample_times = np.array([20.0, 40.0, 80.0, 130.0])
        np.testing.assert_allclose(
            track.evaluate_vectors(sample_times)[:, 0],
            np.interp(sample_times, time, value),
            atol=1e-4,
        )
        # Longer handles than one third make the ease visibly stronger.
        self.assertLess(track.evaluate_vectors(np.array([40.0]))[0, 0], 1.5625)

    def test_bezier_float_linear_and_step_tangent_types(self):
        linear = (1 << 7) | (1 << 10)
        step = 2 << 10
        x = self._bezier_float(
            [(0, 0.0, 99.0, 99.0), (160, 10.0, 99.0, 99.0)],
            flags=[linear, linear],
        )
        y = self._bezier_float(
            [(0, 1.0, 0.0, 0.0), (160, 3.0, 0.0, 0.0)],
            legacy=True,
            flags=[step, 0],
        )
        track = self._extract(
            position=Chunk(0xFFEE238A118F7E02, references=[x, y, None])
        ).position
        values = track.evaluate_vectors(np.array([40.0, 159.0, 160.0]))
        # Linear tangent types ignore the stale stored tangents.
        np.testing.assert_allclose(values[:, 0], (2.5, 159.0 / 16.0, 10.0))
        np.testing.assert_allclose(values[:, 1], (1.0, 1.0, 3.0))

    def test_decodes_euler_xyz_and_scale_xyz_tracks(self):
        linear = (1 << 7) | (1 << 10)
        z = self._bezier_float(
            [(0, 0.0, 0.0, 0.0), (160, math.pi / 2.0, 0.0, 0.0)],
            flags=[linear, linear],
        )
        rotation = Chunk(
            0x2012,
            chunks={0x1003: Chunk(0x1003, data=struct.pack("<i", 0))},
            references=[None, None, z],
        )
        sx = self._bezier_float([(0, 1.0, 0.0, 0.0), (160, 2.0, 0.0, 0.0)])
        scale = Chunk(0xFEEE238B118F7C01, references=[sx, None, None])

        tracks = self._extract(rotation=rotation, scale=scale)

        quaternion = tracks.rotation.evaluate_quaternions(np.array([80.0]))[0]
        expected = Euler((0.0, 0.0, math.pi / 4.0), "XYZ").to_quaternion()
        self.assertAlmostEqual(abs(quaternion.dot(expected)), 1.0, places=6)
        np.testing.assert_allclose(
            tracks.scale.evaluate_vectors(np.array([0.0, 160.0])),
            ((1.0, 1.0, 1.0), (2.0, 1.0, 1.0)),
        )

    def test_euler_xyz_order_matches_blender(self):
        angles = (0.3, -0.7, 1.1)
        self.assertAlmostEqual(
            abs(euler_quaternion(angles, 0).dot(Euler(angles, "XYZ").to_quaternion())),
            1.0,
            places=6,
        )

    def test_position_xyz_wrapping_vector_controller_is_unwrapped(self):
        inner = Chunk(
            0x2008,
            chunks={
                0x2526: Chunk(
                    0x2526,
                    data=key_data(80, [(0, (0.0, 0.0, 0.0)), (160, (1.0, 2.0, 3.0))]),
                )
            },
        )
        tracks = self._extract(
            position=Chunk(0xFFEE238A118F7E02, references=[inner])
        )
        np.testing.assert_allclose(tracks.position.values[1], (1.0, 2.0, 3.0))

    def test_reports_unsupported_float_controllers(self):
        unknown = Chunk(0x12345678, chunks={0x9999: Chunk(0x9999, data=b"\0" * 4)})
        tracks = self._extract(
            position=Chunk(0xFFEE238A118F7E02, references=[unknown, None, None])
        )
        self.assertFalse(tracks.animated)
        self.assertEqual(tracks.unsupported_floats, frozenset({0x12345678}))

    def test_rejects_malformed_float_key_payload(self):
        bad = Chunk(0x2007, chunks={0x2525: Chunk(0x2525, data=b"\0" * 30)})
        with self.assertRaisesRegex(ValueError, "multiple of 28"):
            self._extract(
                position=Chunk(0xFFEE238A118F7E02, references=[bad, None, None])
            )

    def test_anchors_samples_at_current_tick(self):
        x = self._bezier_float(
            [(0, 0.0, 0.0, 0.0), (160, 10.0, 0.0, 0.0)],
            flags=[(1 << 7) | (1 << 10)] * 2,
        )
        tracks = self._extract(
            position=Chunk(0xFFEE238A118F7E02, references=[x, None, None])
        )
        # The imported static pose was cached at the current tick (160).
        target = Matrix.Translation((10.0, 0.0, 0.0))
        samples = sample_transform(
            tracks,
            target,
            target,
            fps=30.0,
            frame_offset=0.0,
            sampling="KEYS",
            anchor_tick=160.0,
        )
        np.testing.assert_allclose(samples.locations[:, 0], (0.0, 10.0))

    def test_samples_frames_and_writes_layered_action(self):
        position = Chunk(
            0x2008,
            chunks={
                0x2524: Chunk(
                    0x2524,
                    data=key_data(
                        56,
                        [(0, (0.0, 0.0, 0.0)), (640, (2.0, 0.0, 0.0))],
                    ),
                )
            },
        )
        prs = Chunk(0x2005, references=[position, None, None])
        tracks = extract_transform_tracks(
            prs,
            lambda chunk: chunk.guid,
            lambda chunk: chunk.references,
        )
        samples = sample_transform(
            tracks,
            Matrix.Identity(4),
            Matrix.Identity(4),
            fps=30.0,
            frame_offset=1.0,
            sampling="BAKE",
        )

        np.testing.assert_allclose(samples.frames, (1.0, 2.0, 3.0, 4.0, 5.0))
        np.testing.assert_allclose(
            samples.locations[:, 0],
            (0.0, 0.3125, 1.0, 1.6875, 2.0),
        )

        obj = bpy.data.objects.new("Animated", None)
        bpy.context.scene.collection.objects.link(obj)
        builder = ActionBuilder("Layered")
        builder.add_object(obj, samples)
        action = builder.finish()

        self.assertIsNotNone(action)
        self.assertEqual(len(action.slots), 1)
        channelbag = action.layers[0].strips[0].channelbag(action.slots[0])
        self.assertEqual(len(channelbag.fcurves), 10)
        self.assertEqual(
            sum(len(fcurve.keyframe_points) for fcurve in channelbag.fcurves),
            50,
        )


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
