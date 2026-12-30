# SPDX-License-Identifier: GPL-3.0-or-later

"""RGB Tint, Normal Bump and Checker texmaps.

Run with:
    blender --background --factory-startup --python tests/test_max_texmaps.py
"""

from __future__ import annotations

import math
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
    BITMAP, CHECKER, LEGACY_PARAMBLOCK, NORMAL_BUMP, PARAMBLOCK2, RGB_TINT, STD_UVGEN, TEXMAP_SUPER_ID,
    UVGEN_SUPER_ID, Placement,
)


def record(index, kind, value, chunk_type=0x000E):
    """A ParamBlock2 parameter record as saved by 3ds Max 2008 and later."""
    header = struct.pack('<HI', index, kind)
    header += b'\x01\x00\x82\x00\x00\x00\x00\x00\xc0' if chunk_type == 0x000E else b'\x00\x00\x00\x00\x40'
    if isinstance(value, tuple):
        payload = struct.pack('<%df' % len(value), *value)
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

    def test_color_with_alpha_keeps_its_color(self):
        block = chunk(PARAMBLOCK2, children=[record(51, 23, (0.25, 0.5, 1.0, 1.0)), record(52, 0, 1500.0)])
        self.assertEqual(max_texmaps.paramblock2_params(block), {51: (0.25, 0.5, 1.0), 52: 1500.0})


def uvgen(values, flags=0x50000003, channel=None, channel_chunk=0x900B):
    """A StdUVGen placement chunk with a legacy parameter block."""
    children = [SimpleNamespace(types=0x9002, data=struct.pack('<I', flags))]
    if channel is not None:
        children.append(SimpleNamespace(types=channel_chunk, data=struct.pack('<I', channel)))
    return chunk(STD_UVGEN, [chunk(LEGACY_PARAMBLOCK, values=values)], children, super_id=UVGEN_SUPER_ID)


DEFAULT_UVGEN = {0: 0.0, 1: 0.0, 2: 1.0, 3: 1.0, 4: 0.0, 5: 0.0, 6: 0.0, 7: 1.0, 8: 1.0, 9: 1.0, 10: 1,
                 11: 0.0, 12: 0.0}


def read_placement(placement):
    return max_texmaps.read_placement(placement, lambda c: c.uid, lambda c: c.super_id, lambda c: c.refs,
                                      lambda c: c.values or {})


def apply_steps(placement, uv):
    """Run ``uv`` through placement_steps as Blender Point mappings would."""
    u, v = uv
    for kind, value, (lu, lv) in max_texmaps.placement_steps(placement):
        if kind == 'ROTATE':
            u, v = math.cos(value) * u - math.sin(value) * v, math.sin(value) * u + math.cos(value) * v
        else:
            u, v = value[0] * u, value[1] * v
        u, v = u + lu, v + lv
    return u, v


class PlacementTests(unittest.TestCase):
    def test_reads_offset_tiling_angle_flags_and_channel(self):
        values = {**DEFAULT_UVGEN, 0: -0.25, 1: 0.25, 2: 3.0, 3: 4.0, 6: 0.5}
        placement = read_placement(uvgen(values, flags=0x50000006, channel=2))
        self.assertEqual(placement, Placement(offset=(-0.25, 0.25), tiling=(3.0, 4.0), angle=0.5,
                                              tile=(False, True), mirror=(True, False), channel=2))

    def test_default_placement_does_not_move_uvs(self):
        placement = read_placement(uvgen(DEFAULT_UVGEN, channel=1))
        self.assertEqual(placement, Placement())
        self.assertFalse(placement.moves_uv())

    def test_old_layout_keeps_w_angle_at_index_4_and_channel_in_9004(self):
        values = {0: 0.0, 1: 0.0, 2: 2.0, 3: 2.0, 4: 1.5, 5: 1.0, 6: 1.0, 7: 1.0, 8: 1, 9: 0.0, 10: 0.0}
        placement = read_placement(uvgen(values, flags=0x40000003, channel=1, channel_chunk=0x9004))
        self.assertEqual((placement.angle, placement.tiling, placement.channel), (1.5, (2.0, 2.0), 2))
        placement = read_placement(uvgen(DEFAULT_UVGEN, channel=3, channel_chunk=0x9004))
        self.assertEqual(placement.channel, 3)

    def test_non_channel_mapping_sources_and_channel_zero(self):
        source = uvgen(DEFAULT_UVGEN, channel=1)
        source.children.append(SimpleNamespace(types=0x9005, data=struct.pack('<I', 1)))
        self.assertIsNone(read_placement(source))
        self.assertEqual(read_placement(uvgen(DEFAULT_UVGEN, channel=0)).channel, 1)

    def test_not_a_placement(self):
        self.assertIsNone(read_placement(chunk(STD_UVGEN, super_id=0x0C40)))
        self.assertIsNone(read_placement(None))

    def test_steps_match_the_max_uv_transform(self):
        placement = Placement(offset=(0.1, -0.2), tiling=(3.0, 0.5), angle=0.7)
        for uv in ((0.0, 0.0), (1.0, 0.25), (0.3, 0.9)):
            cu, cv = uv[0] - 0.5, uv[1] - 0.5
            ru = math.cos(0.7) * cu - math.sin(0.7) * cv
            rv = math.sin(0.7) * cu + math.cos(0.7) * cv
            expected = (3.0 * (ru - 0.1) + 0.5, 0.5 * (rv + 0.2) + 0.5)
            for got, want in zip(apply_steps(placement, uv), expected):
                self.assertAlmostEqual(got, want, places=6)

    def test_origin_anchored_tiling_offsets_give_plain_scaling(self):
        # Offsets artists use to keep tiles on the UV origin: -(1 - 1/t) / 2.
        placement = Placement(offset=(-1 / 3, 1 / 3), tiling=(3.0, 3.0))
        u, v = apply_steps(placement, (0.25, 0.25))
        self.assertAlmostEqual(u, 0.75)
        self.assertAlmostEqual(v % 1.0, 0.75)

    def test_mirror_doubles_tiling_and_extension(self):
        placement = Placement(mirror=(True, True))
        self.assertEqual(max_texmaps.placement_steps(placement)[-1][1], (2.0, 2.0))
        self.assertEqual(max_texmaps.placement_extension(placement), 'MIRROR')
        self.assertEqual(max_texmaps.placement_extension(Placement(tile=(False, False))), 'CLIP')
        self.assertEqual(max_texmaps.placement_extension(Placement()), 'REPEAT')


class ResolveTests(unittest.TestCase):
    def setUp(self):
        self.bitmap = chunk(BITMAP)

    def tint(self, rows=None, enabled=1, inner=None):
        children = [record(i, 2, row) for i, row in enumerate(rows or ())]
        children.append(record(4, 4, enabled))
        return chunk(RGB_TINT, [chunk(PARAMBLOCK2, children=children), inner or self.bitmap])

    def test_plain_bitmap(self):
        self.assertIs(resolve(self.bitmap).bitmap, self.bitmap)
        self.assertIsNone(resolve(self.bitmap).placement)

    def test_bitmap_number_output(self):
        # 9 is the mono channel output and 11 the alpha source.
        for output, source, expected in ((0, 0, max_texmaps.BRIGHTNESS), (0, 2, max_texmaps.BRIGHTNESS),
                                         (1, 0, max_texmaps.ALPHA), (1, 1, max_texmaps.BRIGHTNESS),
                                         (1, 2, max_texmaps.OPAQUE)):
            block = chunk(PARAMBLOCK2, children=[record(9, 1, output), record(11, 1, source)])
            bitmap = chunk(BITMAP, [None, block])
            self.assertEqual(resolve(bitmap).mono, expected)
            # A tint gives the brightness of its color.
            self.assertEqual(resolve(self.tint(((1.0, 0.0, 0.0),), inner=bitmap)).mono, max_texmaps.BRIGHTNESS)
        self.assertEqual(resolve(self.bitmap).mono, max_texmaps.BRIGHTNESS)

    def test_bitmap_placement_survives_a_tint(self):
        bitmap = chunk(BITMAP, [uvgen({**DEFAULT_UVGEN, 2: 10.0, 3: 10.0})])
        info = resolve(self.tint(((0.5, 0.0, 0.0), (0.0, 0.5, 0.0), (0.0, 0.0, 0.5)), inner=bitmap))
        self.assertIs(info.bitmap, bitmap)
        self.assertEqual(info.placement.tiling, (10.0, 10.0))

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

    def test_bump_settings_grow_with_the_amount(self):
        self.assertEqual(max_texmaps.bump_settings(0.3), (0.3, 1.0, False))
        self.assertEqual(max_texmaps.bump_settings(2.0), (1.0, 2.0, False))
        self.assertEqual(max_texmaps.bump_settings(-0.5), (0.5, 1.0, True))

    def test_bump_map_drives_the_shader_normal(self):
        image = bpy.data.images.new("bump test", 4, 4)
        image_node = max_texmaps.add_bump(self.shader, image, 1.5)
        self.assertEqual(image_node.image, image)
        bump = self.shader.node_principled_bsdf.inputs['Normal'].links[0].from_node
        self.assertEqual(bump.bl_idname, 'ShaderNodeBump')
        self.assertEqual(bump.inputs['Height'].links[0].from_node, image_node)
        self.assertEqual(bump.inputs['Strength'].default_value, 1.0)
        self.assertEqual(bump.inputs['Distance'].default_value, 1.5)
        max_texmaps.add_bump(self.shader, image, 1.5)  # reused, not duplicated
        nodes = self.material.node_tree.nodes
        self.assertEqual(sum(n.bl_idname == 'ShaderNodeBump' for n in nodes), 1)
        self.assertFalse(bump.inputs['Normal'].is_linked)

    def test_bump_keeps_a_normal_map_beneath_it(self):
        self.shader.normalmap_texture.image = bpy.data.images.new("normal test", 4, 4)
        normal_map = self.shader.node_normalmap
        max_texmaps.add_bump(self.shader, bpy.data.images.new("bump test", 4, 4), 0.3)
        bump = self.shader.node_principled_bsdf.inputs['Normal'].links[0].from_node
        self.assertEqual(bump.bl_idname, 'ShaderNodeBump')
        self.assertEqual(bump.inputs['Normal'].links[0].from_node, normal_map)

    def test_placement_maps_image_through_uv_map(self):
        self.shader.base_color_texture.image = bpy.data.images.new("placement test", 4, 4)
        image_node = self.shader.base_color_texture.node_image
        tree = self.material.node_tree
        max_texmaps.add_placement(tree, image_node, Placement(tiling=(4.0, 2.0), mirror=(True, True)), "UVMap_2")
        self.assertEqual(image_node.extension, 'MIRROR')
        mapping = image_node.inputs['Vector'].links[0].from_node
        self.assertEqual(mapping.vector_type, 'POINT')
        self.assertEqual(tuple(mapping.inputs['Scale'].default_value), (8.0, 4.0, 1.0))
        self.assertEqual(tuple(mapping.inputs['Location'].default_value)[:2], (-3.5, -1.5))
        coords = mapping.inputs['Vector'].links[0].from_node
        self.assertEqual((coords.bl_idname, coords.uv_map), ('ShaderNodeUVMap', 'UVMap_2'))
        max_texmaps.add_placement(tree, image_node, Placement(tiling=(4.0, 2.0), mirror=(True, True)), "UVMap_2")
        self.assertEqual(sum(n.bl_idname == 'ShaderNodeMapping' for n in tree.nodes), 1)

    def test_default_placement_on_first_channel_adds_no_nodes(self):
        self.shader.base_color_texture.image = bpy.data.images.new("placement test", 4, 4)
        image_node = self.shader.base_color_texture.node_image
        max_texmaps.add_placement(self.material.node_tree, image_node, Placement(tile=(False, False)))
        self.assertEqual(image_node.extension, 'CLIP')
        self.assertFalse(image_node.inputs['Vector'].is_linked)


if __name__ == "__main__":
    unittest.main(argv=[sys.argv[0]])
