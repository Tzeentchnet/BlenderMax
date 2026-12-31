# SPDX-FileCopyrightText: 2026 BlenderMax contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Meshes generated from spline shapes by the Sweep modifier.

Sweep moves a section shape along the shape below it. Its main ParamBlock2
(reference 0) picks a built-in section or a custom shape. Each built-in
section is a shape object of its own, kept at reference 2 + its index in the
built-in list. Only the built-in Bar and Cylinder are supported so far, and
only without section offsets, angle or mirroring: those are the Sweeps seen in
sample scenes (a frame, a cake stand and a wine rack). Anything else raises
ValueError so the importer keeps the shape and reports the modifier.

Functions here are pure: they take parameter values and sampled polylines
and return vertex, face, material ID and smoothing group arrays for
``import_max.create_shape``.
"""

import math
import struct

import numpy as np

from . import max_spline_render

SWEEP = 0x1F88220F25EBC866

# Built-in sections in the order of the Sweep panel's list.
BUILTIN_SECTIONS = ("Angle", "Bar", "Channel", "Cylinder", "Half Round", "Pipe",
                    "Quarter Round", "Tee", "Tube", "Wide Flange")
SUPPORTED_SECTIONS = {"Bar", "Cylinder"}
SECTION_SLOT_BASE = 2

# Main ParamBlock2 IDs: use custom section, built-in section index, mirror
# on XZ and XY, X and Y offset, angle.
CUSTOM, BUILTIN, MIRROR_XZ, MIRROR_XY, OFFSET_X, OFFSET_Y, ANGLE = 1, 3, 5, 6, 7, 8, 9

# A section shape's interpolation ParamBlock: steps, optimize, adaptive.
INTERPOLATION_REF = 2

# ParamBlock2 value types stored as 4-byte floats: float, angle, percent
# fraction, world unit, color channel. The other 4-byte types are integers.
_FLOAT_TYPES = {0, 5, 6, 7, 11}
# Sweep saves its records as chunk 0x000E; other blocks use 0x000A or 0x100E.
_RECORDS = {(0x000A, 15), (0x000E, 19), (0x100E, 19)}


def paramblock2_values(block):
    """{parameter ID: int or float} from a ParamBlock2's 4-byte records."""
    values = {}
    for record in getattr(block, 'children', ()) or ():
        raw = record.data
        if not isinstance(raw, bytes) or (record.types, len(raw)) not in _RECORDS:
            continue
        index, kind = struct.unpack_from('<HI', raw)
        if kind in _FLOAT_TYPES:
            value = struct.unpack('<f', raw[-4:])[0]
            if math.isfinite(value):
                values[index] = value
        else:
            values[index] = struct.unpack('<i', raw[-4:])[0]
    return values


def sweep_settings(values):
    """The supported part of a Sweep's main ParamBlock2.

    Returns {'section': name, 'section_slot': reference index}. Raises
    ValueError for settings this module cannot reproduce.
    """
    if values.get(CUSTOM, 0) != 0:
        raise ValueError("custom section")
    index = values.get(BUILTIN)
    if not isinstance(index, int) or not 0 <= index < len(BUILTIN_SECTIONS):
        raise ValueError("unreadable section choice")
    name = BUILTIN_SECTIONS[index]
    if name not in SUPPORTED_SECTIONS:
        raise ValueError(f"built-in {name} section")
    if any(values.get(key, 0) for key in (MIRROR_XZ, MIRROR_XY, OFFSET_X, OFFSET_Y, ANGLE)):
        raise ValueError("section offset, angle or mirror")
    return {'section': name, 'section_slot': SECTION_SLOT_BASE + index}


def section_interpolation(values):
    """(steps, optimize) from a section shape's interpolation block, or None.

    ``steps`` is None when Adaptive is on, as in ``max_splines.interpolation``.
    """
    steps, optimize = values.get(0), values.get(1)
    if not isinstance(steps, int) or optimize not in (0, 1):
        return None
    return (None if values.get(2) else steps), bool(optimize)


def section_outline(polylines):
    """Section offsets (N, 2) along the (up, side) axes of the path frame, and
    which of them (N,) are corners.

    The section must be a single closed spline; its local Y runs along the
    up axis and its local X along the side axis, so the Length of a Bar is
    its height. The outline is wound like ``max_spline_render.section`` (from
    up toward side) so side faces point out whichever way the shape was drawn.
    """
    if len(polylines) != 1 or not polylines[0][2] or len(polylines[0][0]) < 3:
        raise ValueError("section is not one closed spline")
    points = np.asarray(polylines[0][0], dtype=np.float64)
    outline, corners = points[:, 1::-1].copy(), np.asarray(polylines[0][1], dtype=np.bool_)
    up, side = outline[:, 0], outline[:, 1]
    if float(np.dot(up, np.roll(side, -1)) - np.dot(np.roll(up, -1), side)) < 0.0:
        outline, corners = outline[::-1], corners[::-1]
    return outline, corners


def sweep_mesh(polylines, outline, corners=None):
    """Sweep ``outline`` along the path polylines, capping open paths.

    With the ``corners`` of the outline, edges are hard there and at the
    corners of the path; without them the sides are one smoothing group.
    Returns (vertices (V, 3), faces, material IDs, smoothing groups).
    """
    settings = {'threshold': None, 'gen_uvs': False}
    vertices, faces, smoothing, _ = max_spline_render.sweep_mesh(
        polylines, settings, outline=outline, caps=True, outline_corners=corners)
    return vertices, faces, [0] * len(faces), smoothing
