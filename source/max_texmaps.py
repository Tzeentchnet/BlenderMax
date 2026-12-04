# SPDX-FileCopyrightText: 2026 BlenderMax contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Texmaps that wrap a Bitmap, and the Checker procedural.

RGB Tint and Normal Bump are followed to the Bitmap inside them; the tint
becomes a multiply node after the image, and the Normal Bump strength the
normal-map strength. Checker becomes a Blender Checker Texture. ``resolve`` is
pure apart from its chunk accessors, so it can be tested without a scene; the
``add_*`` functions build shader nodes.
"""

import math
import struct
from dataclasses import dataclass, replace

from .max_report import note

BITMAP = 0x0240
RGB_TINT = 0x0224
NORMAL_BUMP = 0x63F6A014243E22C6
# Checker shares its class ID with the Multi/Sub-Object material (0x0C00).
CHECKER = 0x0200
TEXMAP_SUPER_ID = 0x0C10
PARAMBLOCK2 = 0x0082
LEGACY_PARAMBLOCK = 0x0008

# Header bytes before the value in a ParamBlock2 parameter record.
_RECORD_HEADER = {0x000A: 11, 0x000E: 15, 0x100E: 15}
# ParamBlock2 types stored as floats: float, angle, percent, world, color channel.
_FLOAT_TYPES = {0, 5, 6, 7, 11}
_COLOR_TYPES = {2, 3}  # RGBA, Point3

IDENTITY_TINT = ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0))
MAX_DEPTH = 8


@dataclass(frozen=True)
class TexmapInfo:
    """What a texmap slot shows: an inner Bitmap and how it is modified."""

    bitmap: object = None
    # Rows for red, green and blue input: out = r*row0 + g*row1 + b*row2.
    tint: tuple = None
    normal_strength: float = None
    # (color 1, color 2, (U tiling, V tiling)).
    checker: tuple = None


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
        if kind in _COLOR_TYPES and size == 12:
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


def is_diagonal(rows, tolerance=1e-6):
    return all(abs(rows[i][j]) <= tolerance for i in range(3) for j in range(3) if i != j)


def checker_tiling(placement_values):
    """(U, V) tiling from a legacy StdUVGen ParamBlock (indices 2 and 3)."""
    tiling = []
    for index in (2, 3):
        value = placement_values.get(index)
        tiling.append(value if isinstance(value, float) and value != 0.0 else 1.0)
    return tuple(tiling)


def _enabled(values, index):
    return values.get(index, 1) != 0


def resolve(texmap, get_guid, get_super_id, get_references, legacy_values, depth=0):
    """TexmapInfo for a texmap chunk, or None when nothing usable is inside.

    ``legacy_values`` reads a legacy IParamBlock as {index: value}.
    """
    if texmap is None or depth > MAX_DEPTH:
        return None
    uid = get_guid(texmap)
    if uid == BITMAP:
        return TexmapInfo(bitmap=texmap)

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
        return replace(source, tint=compose_tint(rows, source.tint))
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
        strength = values.get(0, 1.0)
        return replace(source, normal_strength=strength if isinstance(strength, float) else 1.0)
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
CHECKER_NODE = "MAX Checker"
CHECKER_MAPPING_NODE = "MAX Checker Mapping"
CHECKER_UV_NODE = "MAX Checker UV"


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
