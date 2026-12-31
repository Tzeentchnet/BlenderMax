# SPDX-FileCopyrightText: 2026 BlenderMax contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Texmaps that wrap a Bitmap or a VRayBitmap, and the Checker procedural.

RGB Tint, Normal Bump, Mix and Color Correction are followed to the image inside
them. The tint becomes a multiply node after the image, the Normal Bump strength
the normal-map strength, and a color in a Mix a mix node. Checker becomes a
Blender Checker Texture. ``resolve`` is pure apart from its chunk accessors, so
it can be tested without a scene; the ``add_*`` functions build shader nodes.
"""

import math
import struct
from dataclasses import dataclass, replace

from .max_report import note

BITMAP = 0x0240
VRAY_BITMAP = 0x02C1017D6769144B  # called VRayHDRI before V-Ray 5
RGB_TINT = 0x0224
MIX = 0x0230
COLOR_CORRECTION = 0x02D0
NORMAL_BUMP = 0x63F6A014243E22C6
# Checker shares its class ID with the Multi/Sub-Object material (0x0C00).
CHECKER = 0x0200
TEXMAP_SUPER_ID = 0x0C10
OUTPUT_SUPER_ID = 0x0C40
PARAMBLOCK2 = 0x0082
LEGACY_PARAMBLOCK = 0x0008

# Header bytes before the value in a ParamBlock2 parameter record.
_RECORD_HEADER = {0x000A: 11, 0x000E: 15, 0x100E: 15}
# ParamBlock2 types stored as floats: float, angle, percent, world, color channel.
_FLOAT_TYPES = {0, 5, 6, 7, 11}
# Color types and their size: RGBA, Point3, and fRGBA, which ends with an alpha.
_COLOR_SIZES = {2: 12, 3: 12, 23: 16}

IDENTITY_TINT = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
MAX_DEPTH = 8

# What a Bitmap gives a slot that takes a number.
BRIGHTNESS, ALPHA, OPAQUE = 'BRIGHTNESS', 'ALPHA', 'OPAQUE'


@dataclass(frozen=True)
class TexmapInfo:
    """What a texmap slot shows: an inner Bitmap or VRayBitmap and how it is modified."""

    bitmap: object = None
    # Rows for red, green and blue input: out = r*row0 + g*row1 + b*row2.
    tint: tuple = None
    # (color, weight): the color a Mix blends over the tinted image, by 0 to 1.
    mix: tuple = None
    normal_strength: float = None
    # (color 1, color 2, (U tiling, V tiling)).
    checker: tuple = None
    # The Bitmap's placement (StdUVGen), or None.
    placement: object = None
    # Its value in a number slot: BRIGHTNESS, ALPHA or OPAQUE (always 1), or None
    # for a Bitmap without a ParamBlock2 and a VRayBitmap, whose setting is not known.
    mono: str = None


def paramblock2_params(block):
    """{parameter ID: float, int or RGB tuple} from a ParamBlock2's records."""
    values = {}
    for record in getattr(block, 'children', ()) or ():
        header = _RECORD_HEADER.get(record.types)
        raw = record.data
        if header is None or not isinstance(raw, bytes) or len(raw) < header + 4:
            continue
        index, kind = struct.unpack_from('<HI', raw)
        size = len(raw) - header
        if kind in _COLOR_SIZES and size == _COLOR_SIZES[kind]:
            color = struct.unpack_from('<3f', raw, header)
            if all(math.isfinite(c) for c in color):
                values[index] = color
        elif size == 4:
            if kind in _FLOAT_TYPES:
                value = struct.unpack_from('<f', raw, header)[0]
                if math.isfinite(value):
                    values[index] = value
            else:
                values[index] = struct.unpack_from('<i', raw, header)[0]
    return values


def tint_rows(values):
    """RGB Tint red, green and blue colors; a missing one keeps its default."""
    return tuple(
        tuple(values[i]) if isinstance(values.get(i), tuple) else IDENTITY_TINT[i]
        for i in range(3)
    )


def compose_tint(outer, inner):
    """Tint ``outer`` applied after ``inner``."""
    if inner is None:
        return outer
    return tuple(
        tuple(sum(inner[i][k] * outer[k][j] for k in range(3)) for j in range(3))
        for i in range(3)
    )


def tint_color(rows, color):
    return tuple(sum(color[k] * rows[k][j] for k in range(3)) for j in range(3))


def blend_colors(color1, color2, weight):
    """``color2`` over ``color1`` by ``weight``."""
    return tuple(a + (b - a) * weight for a, b in zip(color1, color2, strict=True))


def mix_color(info, color, weight):
    """``info`` with ``color`` blended over all it shows, by ``weight`` (0 to 1)."""
    if weight <= 0.0:
        return info
    if info.checker is not None:
        color1, color2, tiling = info.checker
        return replace(info, checker=(blend_colors(color1, color, weight), blend_colors(color2, color, weight), tiling))
    if info.mix is not None:
        # What the inner color still counts for below the outer one.
        inner = info.mix[1] * (1.0 - weight)
        color, weight = blend_colors(info.mix[0], color, weight / (weight + inner)), weight + inner
    return replace(info, mix=(tuple(color), weight))


def is_diagonal(rows, tolerance=1e-6):
    return all(abs(rows[i][j]) <= tolerance for i in range(3) for j in range(3) if i != j)


def checker_tiling(placement_values):
    """(U, V) tiling from a legacy StdUVGen ParamBlock (indices 2 and 3)."""
    tiling = []
    for index in (2, 3):
        value = placement_values.get(index)
        tiling.append(value if isinstance(value, float) and value != 0.0 else 1.0)
    return tuple(tiling)


STD_UVGEN = 0x0100
UVGEN_SUPER_ID = 0x0C20
# StdUVGen 0x9002 tiling flags.
U_WRAP, V_WRAP, U_MIRROR, V_MIRROR = 0x1, 0x2, 0x4, 0x8


@dataclass(frozen=True)
class Placement:
    """Bitmap placement (StdUVGen): how a texmap maps onto a UV channel."""

    offset: tuple = (0.0, 0.0)
    tiling: tuple = (1.0, 1.0)
    # W angle in radians, around the map center.
    angle: float = 0.0
    tile: tuple = (True, True)
    mirror: tuple = (False, False)
    channel: int = 1

    def moves_uv(self):
        """True when the placement changes texture coordinates."""
        return (self.offset != (0.0, 0.0) or self.tiling != (1.0, 1.0) or bool(self.angle)
                or any(self.mirror))


def _number(values, index, default):
    value = values.get(index, default)
    return value if isinstance(value, (int, float)) and math.isfinite(value) else default


def _chunk_int(placement, chunk_type):
    for child in getattr(placement, 'children', ()) or ():
        data = getattr(child, 'data', None)
        if child.types == chunk_type and isinstance(data, bytes) and len(data) >= 4:
            return struct.unpack_from('<I', data)[0]
    return None


def read_placement(placement, get_guid, get_super_id, get_references, legacy_values):
    """Placement of a StdUVGen chunk, or None when it is not one.

    Its legacy parameter block holds 0-1 U/V offset and 2-3 U/V tiling,
    then the angles: 4-6 U, V and W in the 13-parameter layout, or the W
    angle alone at 4 in the older 11-parameter one (no index above 10).
    ``0x9002`` holds the tile and mirror flags, ``0x9005`` the mapping
    source (0: explicit map channel; others give None), and ``0x900B`` the
    map channel; files without it keep the channel in ``0x9004``, where the
    11-parameter layout stores 0 or 1 for UVW 1 or UVW 2.
    """
    if placement is None or get_guid(placement) != STD_UVGEN or get_super_id(placement) != UVGEN_SUPER_ID:
        return None
    source = _chunk_int(placement, 0x9005)
    if source:
        note("Texmap", "Bitmap mapping source %d (not an explicit map channel) is read as channel 1" % source)
        return None
    refs = list(get_references(placement))
    values = legacy_values(refs[0]) if refs and refs[0] is not None else {}
    old_layout = bool(values) and max(values) <= 10
    if old_layout:
        angle = _number(values, 4, 0.0)
    else:
        angle = _number(values, 6, 0.0)
        if _number(values, 4, 0.0) or _number(values, 5, 0.0):
            note("Texmap", "Bitmap U/V angles are not reproduced")
    flags = _chunk_int(placement, 0x9002)
    flags = U_WRAP | V_WRAP if flags is None else flags
    channel = _chunk_int(placement, 0x900B)
    if channel is None:
        channel = _chunk_int(placement, 0x9004)
        if channel is not None and old_layout:
            channel += 1  # the 11-parameter layout's UVW 1 / UVW 2 switch
    if channel is not None and not 0 < channel < 100:
        note("Texmap", "Bitmap map channel %d is read as channel 1" % channel)
        channel = 1
    return Placement(
        offset=(float(_number(values, 0, 0.0)), float(_number(values, 1, 0.0))),
        tiling=tuple(float(_number(values, i, 1.0) or 1.0) for i in (2, 3)),
        angle=float(angle),
        tile=(bool(flags & U_WRAP), bool(flags & V_WRAP)),
        mirror=(bool(flags & U_MIRROR), bool(flags & V_MIRROR)),
        channel=channel or 1,
    )


def _enabled(values, index):
    return values.get(index, 1) != 0


def mono_output(values):
    """What a Bitmap with these parameters gives a number slot.

    9 is the mono channel output (0 RGB intensity, 1 alpha) and 11 the alpha
    source (0 image alpha, 1 RGB intensity, 2 none, which is opaque).
    """
    if values.get(9, 0) != 1:
        return BRIGHTNESS
    return {1: BRIGHTNESS, 2: OPAQUE}.get(values.get(11, 0), ALPHA)


def note_output(label, refs, get_super_id, get_references, legacy_values):
    """Report an Output rollout that changes the colors: 0 output amount, 1 RGB offset, 2 RGB level."""
    output = next((ref for ref in refs if ref is not None and get_super_id(ref) == OUTPUT_SUPER_ID), None)
    block = next(iter(get_references(output)), None) if output is not None else None
    values = legacy_values(block) if block is not None else {}
    if any(abs(_number(values, index, default) - default) > 1e-4 for index, default in ((0, 1.0), (1, 0.0), (2, 1.0))):
        note("Texmap", "the Output settings of a %s are not applied; its colors may differ" % label)


def vray_bitmap_info(texmap, block, placement):
    """TexmapInfo of a VRayBitmap; ``placement`` counts only for its "3ds Max standard" mapping.

    Parameters: 1 and 9 multipliers, 2 mapping type (0 angular, 1 cubic, 2
    spherical, 3 mirrored ball, 4 3ds Max standard), 16 crop or place on.
    """
    values = paramblock2_params(block)
    if values.get(2, 4) != 4:
        note("Texmap", "the environment mapping of a VRayBitmap is not reproduced; its image is mapped by the UVs")
        placement = None
    if values.get(16, 0):
        note("Texmap", "the crop of a VRayBitmap is not applied; the whole image is used")
    if any(abs(_number(values, i, 1.0) - 1.0) > 1e-4 for i in (1, 9)):
        note("Texmap", "the multiplier of a VRayBitmap is not applied")
    return TexmapInfo(bitmap=texmap, placement=placement)


def mix_info(refs, inner):
    """TexmapInfo of a Mix, or None; ``inner`` resolves a map in it.

    Parameters: 0 amount (0 shows side 1, 1 side 2), 3 curve on, 4-5 colors,
    9-10 maps on, 11 mask on. References 1 and 2 hold the maps, which replace
    the colors, and 3 the mask, which replaces the amount.
    """
    values = paramblock2_params(refs[0])
    colors = values.get(4, (0.0, 0.0, 0.0)), values.get(5, (1.0, 1.0, 1.0))
    maps = [refs[1 + side] if _enabled(values, 9 + side) else None for side in (0, 1)]
    if refs[3] is not None and _enabled(values, 11):
        info = next((found for found in map(inner, maps) if found is not None), None)
        if info is not None:
            note("Texmap", "the mask of a Mix is not reproduced; one of its maps is shown alone")
        return info
    amount = min(max(float(_number(values, 0, 0.0)), 0.0), 1.0)
    if values.get(3, 0) and 0.0 < amount < 1.0:
        note("Texmap", "the mixing curve of a Mix is not applied")
    weights = (1.0 - amount, amount)
    found = {side: inner(maps[side]) for side in (0, 1) if weights[side] > 0.0}
    shown = [side for side, info in found.items() if info is not None]
    if not shown:
        return None
    side = max(shown, key=lambda index: weights[index])
    if maps[1 - side] is None:
        return mix_color(found[side], colors[1 - side], weights[1 - side])
    if weights[1 - side] > 0.0:
        note("Texmap", "a Mix of two maps is not reproduced; only one of them is used")
    return found[side]


# Color Correction parameters whose default is not 0: 4-6 channels, 18-21 gain, 22-25 gamma, 26-29 pivot.
CORRECTION_DEFAULTS = {4: 1, 5: 2, 6: 3, **dict.fromkeys(range(18, 22), 100.0), **dict.fromkeys(range(22, 30), 1.0)}


def is_corrected(values):
    """True when a Color Correction with these parameters changes its map.

    2 is the rewire mode and 3-6 its channels, 7 the hue, 8 the saturation and 10
    the tint strength. With 11 off, 12-13 are the brightness and the contrast;
    with it on, 18-33 are the gain, gamma, pivot and lift instead.
    """
    lightness = range(18, 34) if values.get(11) else (12, 13)
    for index in (*range(2, 9), 10, *lightness):
        default = CORRECTION_DEFAULTS.get(index, 0.0)
        if abs(_number(values, index, default) - default) > 1e-4:
            return True
    return False


def resolve(texmap, get_guid, get_super_id, get_references, legacy_values, depth=0):
    """TexmapInfo for a texmap chunk, or None when nothing usable is inside.

    ``legacy_values`` reads a legacy IParamBlock as {index: value}.
    """
    if texmap is None or depth > MAX_DEPTH:
        return None
    uid = get_guid(texmap)
    if uid == BITMAP:
        refs = list(get_references(texmap))
        placement = read_placement(refs[0] if refs else None, get_guid, get_super_id, get_references,
                                   legacy_values)
        block = refs[1] if len(refs) > 1 else None
        known = block is not None and get_guid(block) == PARAMBLOCK2
        return TexmapInfo(bitmap=texmap, placement=placement,
                          mono=mono_output(paramblock2_params(block)) if known else None)
    if uid == VRAY_BITMAP:
        refs = [ref for ref in get_references(texmap) if ref is not None]
        block = next((ref for ref in refs if get_guid(ref) == PARAMBLOCK2), None)
        placement = next((ref for ref in refs if get_super_id(ref) == UVGEN_SUPER_ID), None)
        note_output("VRayBitmap", refs, get_super_id, get_references, legacy_values)
        return vray_bitmap_info(texmap, block, read_placement(placement, get_guid, get_super_id, get_references,
                                                              legacy_values))

    def inner(chunk):
        return resolve(chunk, get_guid, get_super_id, get_references, legacy_values, depth + 1)

    refs = list(get_references(texmap))
    refs += [None] * (4 - len(refs))
    if uid == RGB_TINT:
        values = paramblock2_params(refs[0])
        if not _enabled(values, 4):
            note("Texmap", "RGB Tint map is switched off; tint ignored")
            return None
        source = inner(refs[1])
        if source is None:
            return None
        rows = tint_rows(values)
        if source.checker is not None:
            color1, color2, tiling = source.checker
            return replace(source, checker=(tint_color(rows, color1), tint_color(rows, color2), tiling))
        mix = source.mix and (tint_color(rows, source.mix[0]), source.mix[1])
        return replace(source, tint=compose_tint(rows, source.tint), mix=mix, mono=BRIGHTNESS)
    if uid == MIX:
        source = mix_info(refs, inner)
        if source is None:
            return None
        note_output("Mix", refs, get_super_id, get_references, legacy_values)
        return replace(source, mono=BRIGHTNESS)
    if uid == COLOR_CORRECTION:
        source = inner(refs[1])
        if source is None:
            return None
        if is_corrected(paramblock2_params(refs[0])):
            note("Texmap", "the Color Correction of a map is not applied")
        return replace(source, mono=BRIGHTNESS)
    if uid == NORMAL_BUMP:
        values = paramblock2_params(refs[0])
        if values.get(6, 0) != 0:
            note("Texmap", "Normal Bump method %s is read as tangent space" % values.get(6))
        if any(values.get(i, 0) for i in (7, 8, 9)):
            note("Texmap", "Normal Bump channel flips are not reproduced")
        if refs[2] is not None and _enabled(values, 5):
            note("Texmap", "Normal Bump additional bump map is not reproduced")
        source = inner(refs[1]) if _enabled(values, 4) else None
        if source is None or source.bitmap is None:
            return None
        if source.mix is not None:
            note("Texmap", "a color mixed into the normal map of a Normal Bump is not reproduced")
        strength = values.get(0, 1.0)
        return replace(source, mix=None, normal_strength=strength if isinstance(strength, float) else 1.0)
    if uid == CHECKER and get_super_id(texmap) == TEXMAP_SUPER_ID:
        if refs[1] is None or get_guid(refs[1]) != PARAMBLOCK2:
            note("Texmap", "Checker without a ParamBlock2 is not reproduced")
            return None
        values = paramblock2_params(refs[1])
        color1 = values.get(1, (0.0, 0.0, 0.0))
        color2 = values.get(2, (1.0, 1.0, 1.0))
        if (refs[2] is not None and _enabled(values, 5)) or (refs[3] is not None and _enabled(values, 6)):
            note("Texmap", "Checker sub-maps are not reproduced; their colors are used")
        tiling = (1.0, 1.0)
        placement = get_references(refs[0]) if refs[0] is not None else []
        block = placement[0] if placement else None
        if block is not None and get_guid(block) == LEGACY_PARAMBLOCK:
            tiling = checker_tiling(legacy_values(block))
        elif block is not None:
            note("Texmap", "Checker placement in a ParamBlock2 is not read; tiling 1")
        return TexmapInfo(checker=(tuple(color1), tuple(color2), tiling))
    return None


# Shader nodes -------------------------------------------------------------

TINT_NODE = "MAX RGB Tint"
MIX_NODE = "MAX Mix"
CHECKER_NODE = "MAX Checker"
CHECKER_MAPPING_NODE = "MAX Checker Mapping"
CHECKER_UV_NODE = "MAX Checker UV"
BUMP_NODE = "MAX Bump"
BUMP_IMAGE_NODE = "MAX Bump Map"


def _node(nodes, name, kind, location):
    node = nodes.get(name)
    if node is None or node.bl_idname != kind:
        node = nodes.new(kind)
        node.name = node.label = name
    node.location = location
    return node


def detach_tint(shader):
    """Link a tinted image straight to Base Color again.

    PrincipledBSDFWrapper finds the base-color image only through a direct
    link; call this before using the wrapper on a material that has a tint.
    """
    tree = shader.material.node_tree
    mix = tree.nodes.get(TINT_NODE)
    if mix is None:
        return
    links = mix.inputs[6].links
    if links:
        tree.links.new(links[0].from_socket, shader.node_principled_bsdf.inputs['Base Color'])
    tree.nodes.remove(mix)


def add_tint(shader, rows):
    """Multiply the base-color image by a diagonal RGB Tint.

    Call it after every other use of the wrapper's base-color texture.
    """
    detach_tint(shader)
    image_node = shader.base_color_texture.node_image
    if image_node is None:
        return
    if not is_diagonal(rows):
        note("Texmap", "RGB Tint mixes channels; only its diagonal is applied")
    tree = shader.material.node_tree
    bsdf = shader.node_principled_bsdf
    mix = _node(tree.nodes, TINT_NODE, 'ShaderNodeMix', (bsdf.location.x - 200, bsdf.location.y + 100))
    mix.data_type = 'RGBA'
    mix.blend_type = 'MULTIPLY'
    mix.inputs[0].default_value = 1.0
    mix.inputs[7].default_value = (rows[0][0], rows[1][1], rows[2][2], 1.0)
    tree.links.new(image_node.outputs['Color'], mix.inputs[6])
    tree.links.new(mix.outputs[2], bsdf.inputs['Base Color'])


def add_mix(shader, color, weight):
    """Blend ``color`` over what drives the base color, by ``weight``.

    Call it after ``add_tint`` and every other use of the wrapper's base-color texture.
    """
    tree = shader.material.node_tree
    bsdf = shader.node_principled_bsdf
    base = bsdf.inputs['Base Color']
    if not base.links:
        return
    mix = _node(tree.nodes, MIX_NODE, 'ShaderNodeMix', (bsdf.location.x - 200, bsdf.location.y + 350))
    mix.data_type = 'RGBA'
    mix.inputs[0].default_value = weight
    mix.inputs[7].default_value = (*color, 1.0)
    tree.links.new(base.links[0].from_socket, mix.inputs[6])
    tree.links.new(mix.outputs[2], base)


def placement_steps(placement):
    """(rotation, location) Mapping steps that reproduce a StdUVGen placement.

    3ds Max maps ``uv`` to ``S (R (uv - c) - offset) + c`` with ``c`` the map
    center (0.5, 0.5), ``R`` the W angle and ``S`` the tiling, doubled on a
    mirrored axis. Each step is a Blender Point mapping, ``R x + location``
    or ``S x + location``: a rotation about the center (only for a nonzero
    angle), then the scale step.
    """
    c = 0.5
    steps = []
    if placement.angle:
        cos, sin = math.cos(placement.angle), math.sin(placement.angle)
        steps.append(('ROTATE', placement.angle, (c - (cos * c - sin * c), c - (sin * c + cos * c))))
    (ou, ov), (su, sv) = placement.offset, placement.tiling
    # A mirrored axis shows the map and its mirror image per tiling unit.
    su *= 2.0 if placement.mirror[0] else 1.0
    sv *= 2.0 if placement.mirror[1] else 1.0
    steps.append(('SCALE', (su, sv), (c - su * (c + ou), c - sv * (c + ov))))
    return steps


def placement_extension(placement):
    """Blender image extension for the tiling flags (both axes share one)."""
    if any(placement.mirror):
        if not all(placement.mirror):
            note("Texmap", "Bitmap mirrored on one axis only is mirrored on both")
        return 'MIRROR'
    if not any(placement.tile):
        return 'CLIP'
    if not all(placement.tile):
        note("Texmap", "Bitmap tiled on one axis only is tiled on both")
    return 'REPEAT'


def add_placement(tree, image_node, placement, uv_map=""):
    """Feed ``image_node`` through its UV map and placement mapping."""
    if image_node is None or placement is None:
        return
    image_node.extension = placement_extension(placement)
    if not placement.moves_uv() and not uv_map:
        return
    x, y = image_node.location.x, image_node.location.y
    prefix = "MAX Placement %s" % image_node.name
    coords = _node(tree.nodes, prefix + " UV", 'ShaderNodeUVMap', (x - 600, y))
    coords.uv_map = uv_map
    socket = coords.outputs['UV']
    for index, (kind, value, location) in enumerate(placement_steps(placement)):
        mapping = _node(tree.nodes, "%s %d" % (prefix, index), 'ShaderNodeMapping', (x - 400 + 180 * index, y))
        mapping.vector_type = 'POINT'
        if kind == 'ROTATE':
            mapping.inputs['Rotation'].default_value = (0.0, 0.0, value)
        else:
            mapping.inputs['Scale'].default_value = (value[0], value[1], 1.0)
        mapping.inputs['Location'].default_value = (location[0], location[1], 0.0)
        tree.links.new(socket, mapping.inputs['Vector'])
        socket = mapping.outputs['Vector']
    tree.links.new(socket, image_node.inputs['Vector'])


def bump_settings(amount):
    """(strength, distance, invert) of a Bump node for a Standard bump amount.

    Amounts up to 100% scale the strength and larger ones the distance, so the
    effect grows linearly with the amount; a negative amount inverts.
    """
    size = abs(amount)
    return min(size, 1.0), max(size, 1.0), amount < 0.0


def add_bump(shader, image, amount):
    """Perturb the normal with a height-map ``image``; return its image node.

    A normal map already linked to the shader is kept under the bump.
    """
    tree = shader.material.node_tree
    bsdf = shader.node_principled_bsdf
    x, y = bsdf.location.x, bsdf.location.y
    texture = _node(tree.nodes, BUMP_IMAGE_NODE, 'ShaderNodeTexImage', (x - 600, y - 800))
    texture.image = image
    bump = _node(tree.nodes, BUMP_NODE, 'ShaderNodeBump', (x - 250, y - 800))
    strength, distance, bump.invert = bump_settings(amount)
    bump.inputs['Strength'].default_value = strength
    bump.inputs['Distance'].default_value = distance
    below = bsdf.inputs['Normal'].links
    if below and below[0].from_node != bump:
        tree.links.new(below[0].from_socket, bump.inputs['Normal'])
    tree.links.new(texture.outputs['Color'], bump.inputs['Height'])
    tree.links.new(bump.outputs['Normal'], bsdf.inputs['Normal'])
    return texture


# Height of the nodes of a mapped input, relative to the Principled BSDF.
INPUT_ROWS = {"Alpha": 250, "Metallic": 0, "Roughness": -250, "Specular IOR Level": -500,
              "Emission Color": -1650, "Emission Strength": -1950}


def add_input_image(shader, name, image):
    """An image node for the input ``name``, to link with ``link_number`` or ``link_color``."""
    bsdf = shader.node_principled_bsdf
    node = _node(shader.material.node_tree.nodes, "MAX %s Map" % name, 'ShaderNodeTexImage',
                 (bsdf.location.x - 600, bsdf.location.y + INPUT_ROWS[name]))
    node.image = image
    return node


def link_number(shader, name, image_node, alpha=False, factor=1.0, offset=0.0):
    """Drive the number input ``name`` with ``image * factor + offset``.

    ``alpha`` takes the alpha of the image instead of its brightness.
    """
    tree = shader.material.node_tree
    bsdf = shader.node_principled_bsdf
    socket = image_node.outputs['Alpha' if alpha else 'Color']
    if (factor, offset) != (1.0, 0.0):
        scale = _node(tree.nodes, "MAX " + name, 'ShaderNodeMath',
                      (bsdf.location.x - 250, bsdf.location.y + INPUT_ROWS[name]))
        scale.operation = 'MULTIPLY_ADD'
        scale.use_clamp = name != "Emission Strength"  # the only number that may exceed 1
        scale.inputs[1].default_value = factor
        scale.inputs[2].default_value = offset
        tree.links.new(socket, scale.inputs[0])
        socket = scale.outputs[0]
    tree.links.new(socket, bsdf.inputs[name])


def link_color(shader, name, image_node, amount=1.0, color=(0.0, 0.0, 0.0)):
    """Drive the color input ``name`` with the image, mixed with ``color`` by ``amount``."""
    tree = shader.material.node_tree
    bsdf = shader.node_principled_bsdf
    socket = image_node.outputs['Color']
    if amount < 1.0:
        mix = _node(tree.nodes, "MAX " + name, 'ShaderNodeMix',
                    (bsdf.location.x - 250, bsdf.location.y + INPUT_ROWS[name]))
        mix.data_type = 'RGBA'
        mix.inputs[0].default_value = amount
        mix.inputs[6].default_value = (*color, 1.0)
        tree.links.new(socket, mix.inputs[7])
        socket = mix.outputs[2]
    tree.links.new(socket, bsdf.inputs[name])


def add_checker(shader, checker):
    """Drive the base color with a Checker Texture on the active UV map.

    3ds Max tiling 1 shows 2 x 2 squares per UV unit. Color 1 is placed on the
    square at the UV origin.
    """
    color1, color2, (u_tiling, v_tiling) = checker
    tree = shader.material.node_tree
    bsdf = shader.node_principled_bsdf
    x, y = bsdf.location.x, bsdf.location.y
    coords = _node(tree.nodes, CHECKER_UV_NODE, 'ShaderNodeTexCoord', (x - 800, y))
    mapping = _node(tree.nodes, CHECKER_MAPPING_NODE, 'ShaderNodeMapping', (x - 600, y))
    texture = _node(tree.nodes, CHECKER_NODE, 'ShaderNodeTexChecker', (x - 350, y))
    mapping.inputs['Scale'].default_value = (u_tiling, v_tiling, 1.0)
    texture.inputs['Scale'].default_value = 2.0
    # Blender's Color2 fills the square at the origin.
    texture.inputs['Color2'].default_value = (*color1, 1.0)
    texture.inputs['Color1'].default_value = (*color2, 1.0)
    tree.links.new(coords.outputs['UV'], mapping.inputs['Vector'])
    tree.links.new(mapping.outputs['Vector'], texture.inputs['Vector'])
    tree.links.new(texture.outputs['Color'], bsdf.inputs['Base Color'])
