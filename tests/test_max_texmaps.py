# SPDX-License-Identifier: GPL-3.0-or-later

"""RGB Tint, Normal Bump and Checker texmaps.

Run with:
    blender --background --factory-startup --python tests/test_max_texmaps.py
"""

from __future__ import annotations

import struct
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

import bpy
from bpy_extras.node_shader_utils import PrincipledBSDFWrapper


REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from source import max_texmaps  # noqa: E402
from source.max_texmaps import (  # noqa: E402
    BITMAP, CHECKER, LEGACY_PARAMBLOCK, NORMAL_BUMP, PARAMBLOCK2, RGB_TINT, TEXMAP_SUPER_ID,
)


def record(index, kind, value, chunk_type=0x000E):
    """A ParamBlock2 parameter record as saved by 3ds Max 2008 and later."""
    header = struct.pack('<HI', index, kind)
    header += b'\x01\x00\x82\x00\x00\x00\x00\x00\xc0' if chunk_type == 0x000E else b'\x00\x00\x00\x00\x40'
    if isinstance(value, tuple):
        payload = struct.pack('<3f', *value)
    elif isinstance(value, float):
        payload = struct.pack('<f', value)
    else:
        payload = struct.pack('<i', value)
    return SimpleNamespace(types=chunk_type, data=header + payload)


def chunk(uid, refs=(), children=(), super_id=TEXMAP_SUPER_ID, values=None):
    return SimpleNamespace(uid=uid, refs=list(refs), children=list(children), super_id=super_id, values=values)


def resolve(texmap):
    return max_texmaps.resolve(
        texmap,
        lambda c: c.uid,
        lambda c: c.super_id,
        lambda c: c.refs,
        lambda c: c.values or {},
    )


class ParamBlockTests(unittest.TestCase):
    def test_reads_colors_floats_ints_in_both_record_layouts(self):
        block = chunk(PARAMBLOCK2, children=[
            record(0, 2, (0.5, 0.25, 1.0)),
            record(1, 0, 0.75, 0x000A),
            record(4, 4, 1),
            record(3, 15, -1, 0x000A),
        ])
        values = max_texmaps.paramblock2_params(block)
        self.assertEqual(values[0], (0.5, 0.25, 1.0))
        self.assertEqual(values[1], 0.75)
        self.assertEqual(values[4], 1)
        self.assertEqual(values[3], -1)


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.bitmap = chunk(BITMAP)

    def tint(self, rows=None, enabled=1, inner=None):
        children = [record(i, 2, row) for i, row in enumerate(rows or ())]
        children.append(record(4, 4, enabled))
        return chunk(RGB_TINT, [chunk(PARAMBLOCK2, children=children), inner or self.bitmap])

    def test_plain_bitmap(self):
        self.assertIs(resolve(self.bitmap).bitmap, self.bitmap)

    def test_rgb_tint_keeps_inner_bitmap_and_colors(self):
        rows = ((0.75, 0.0, 0.0), (0.0, 0.5, 0.0), (0.0, 0.0, 0.25))
        info = resolve(self.tint(rows))
        self.assertIs(info.bitmap, self.bitmap)
        self.assertEqual(info.tint, rows)
        self.assertTrue(max_texmaps.is_diagonal(info.tint))

    def test_nested_tints_multiply(self):
        inner = self.tint(((0.5, 0.0, 0.0), (0.0, 0.5, 0.0), (0.0, 0.0, 0.5)))
        info = resolve(self.tint(((0.5, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 2.0)), inner=inner))
        self.assertEqual([info.tint[i][i] for i in range(3)], [0.25, 0.5, 1.0])

    def test_switched_off_tint_has_no_map(self):
        self.assertIsNone(resolve(self.tint(enabled=0)))

    def test_normal_bump_strength(self):
        block = chunk(PARAMBLOCK2, children=[record(0, 0, 0.5, 0x000A), record(4, 4, 1, 0x000A)])
        info = resolve(chunk(NORMAL_BUMP, [block, self.bitmap, None]))
        self.assertIs(info.bitmap, self.bitmap)
        self.assertEqual(info.normal_strength, 0.5)

    def checker(self, tiling=(10.0, 20.0), super_id=TEXMAP_SUPER_ID):
        placement = chunk(0x0100, [chunk(LEGACY_PARAMBLOCK, values={2: tiling[0], 3: tiling[1]})])
        block = chunk(PARAMBLOCK2, children=[
            record(1, 2, (0.0, 0.0, 0.0), 0x000A), record(2, 2, (1.0, 0.5, 0.25), 0x000A)])
        return chunk(CHECKER, [placement, block, None, None], super_id=super_id)

    def test_checker_colors_and_tiling(self):
        info = resolve(self.checker())
        self.assertIsNone(info.bitmap)
        self.assertEqual(info.checker, ((0.0, 0.0, 0.0), (1.0, 0.5, 0.25), (10.0, 20.0)))

    def test_multi_sub_material_class_id_is_not_a_checker(self):
        self.assertIsNone(resolve(self.checker(super_id=0x0C00)))

    def test_tint_over_checker_tints_its_colors(self):
        rows = ((0.5, 0.0, 0.0), (0.0, 0.5, 0.0), (0.0, 0.0, 0.5))
        info = resolve(self.tint(rows, inner=self.checker()))
        self.assertEqual(info.checker[1], (0.5, 0.25, 0.125))
        self.assertIsNone(info.tint)


class ShaderTests(unittest.TestCase):
    def setUp(self):
        self.material = bpy.data.materials.new("texmap test")
        self.shader = PrincipledBSDFWrapper(self.material, is_readonly=False)

    def tearDown(self):
        bpy.data.materials.remove(self.material)

    def base_color_source(self):
        links = self.shader.node_principled_bsdf.inputs['Base Color'].links
        return links[0].from_node if links else None

    def test_tint_multiplies_image(self):
        self.shader.base_color_texture.image = bpy.data.images.new("tint test", 4, 4)
        image_node = self.shader.base_color_texture.node_image
        rows = ((0.5, 0.0, 0.0), (0.0, 0.25, 0.0), (0.0, 0.0, 1.0))
        max_texmaps.add_tint(self.shader, rows)
        max_texmaps.add_tint(self.shader, rows)  # reused, not duplicated
        mix = self.base_color_source()
        self.assertEqual(mix.name, max_texmaps.TINT_NODE)
        self.assertEqual(mix.blend_type, 'MULTIPLY')
        self.assertEqual(tuple(mix.inputs[7].default_value), (0.5, 0.25, 1.0, 1.0))
        self.assertEqual(mix.inputs[6].links[0].from_node, image_node)
        nodes = self.material.node_tree.nodes
        self.assertEqual(sum(n.bl_idname == 'ShaderNodeMix' for n in nodes), 1)
        self.assertEqual(sum(n.bl_idname == 'ShaderNodeTexImage' for n in nodes), 1)

    def test_detach_restores_wrapper_image(self):
        self.shader.base_color_texture.image = bpy.data.images.new("detach test", 4, 4)
        image_node = self.shader.base_color_texture.node_image
        max_texmaps.add_tint(self.shader, ((0.5, 0.0, 0.0), (0.0, 0.5, 0.0), (0.0, 0.0, 0.5)))
        max_texmaps.detach_tint(self.shader)
        self.assertEqual(self.base_color_source(), image_node)
        self.assertIsNone(self.material.node_tree.nodes.get(max_texmaps.TINT_NODE))

    def test_checker_on_uv_with_tiling(self):
        max_texmaps.add_checker(self.shader, ((0.0, 0.0, 0.0), (1.0, 1.0, 1.0), (10.0, 20.0)))
        texture = self.base_color_source()
        self.assertEqual(texture.bl_idname, 'ShaderNodeTexChecker')
        self.assertEqual(texture.inputs['Scale'].default_value, 2.0)
        self.assertEqual(tuple(texture.inputs['Color2'].default_value), (0.0, 0.0, 0.0, 1.0))
        mapping = texture.inputs['Vector'].links[0].from_node
        self.assertEqual(tuple(mapping.inputs['Scale'].default_value), (10.0, 20.0, 1.0))
        self.assertEqual(mapping.inputs['Vector'].links[0].from_socket.name, 'UV')


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
