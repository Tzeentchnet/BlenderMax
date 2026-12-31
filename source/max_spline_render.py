# SPDX-FileCopyrightText: 2026 BlenderMax contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Render meshes of shapes with Enable In Renderer switched on.

Every shape object keeps its rendering settings in a legacy ParamBlock at
reference 0. When Enable In Renderer is on, 3ds Max renders the shape as a
tube (radial) or a bar (rectangular) swept along its interpolated splines.
Functions here are pure: they read parameter values and sweep sampled
polylines into vertex, face, smoothing group and UV arrays.
"""

import math

import numpy as np

from . import max_splines

# Reference of the shape's rendering ParamBlock on every ShapeObject.
RENDER_PARAMS_REF = 0

# Legacy ParamBlock indices. 3ds Max 7 and earlier save 0-10; 3ds Max 8 adds
# the rectangular section, aspect locks and Auto Smooth (11-22). Viewport
# counterparts (3-5, 9, 10, 15-18) only change what the viewport shows.
THICKNESS, SIDES, ANGLE = 0, 1, 2
RENDERABLE, GEN_UVS, DISPLAY_RENDER_MESH = 6, 7, 8
RECTANGULAR, WIDTH, LENGTH, ANGLE2 = 11, 12, 13, 14
AUTOSMOOTH, THRESHOLD = 20, 21
LEGACY_LAST, PARAMETER_COUNT = 10, 23

MIN_SIDES, MAX_SIDES = 3, 100
# Corner rings are mitered; a corner sharper than this keeps the miter at
# 1 / MIN_MITER_COSINE times the section.
MIN_MITER_COSINE = 0.25


def _finite(value):
    return isinstance(value, float) and math.isfinite(value)


def render_settings(values):
    """Renderer settings from the shape's rendering ParamBlock values.

    Returns None when the block is not a shape rendering block or Enable In
    Renderer is off, so the shape stays a curve. Raises ValueError when the
    shape is renderable but its section cannot be read (an animated
    parameter has no inline value, or a size is out of range).
    """
    # The parametric shapes' own blocks (Rectangle, Circle, NGon, ...) hold
    # at most six parameters and no flags at 6-8.
    if not isinstance(values, dict) or not values or max(values) >= PARAMETER_COUNT or min(values) < 0:
        return None
    if not all(isinstance(values.get(index), int) for index in (RENDERABLE, GEN_UVS, DISPLAY_RENDER_MESH)):
        return None
    if not values[RENDERABLE]:
        return None
    thickness, sides, angle = (values.get(index) for index in (THICKNESS, SIDES, ANGLE))
    if not _finite(thickness) or thickness <= 0.0 or not _finite(angle):
        raise ValueError("unsupported or animated radial section")
    if not isinstance(sides, int) or not MIN_SIDES <= sides <= MAX_SIDES:
        raise ValueError("unsupported or animated radial section")
    settings = {
        'rectangular': False, 'thickness': thickness, 'sides': sides, 'angle': angle,
        'gen_uvs': bool(values[GEN_UVS]), 'threshold': None,
    }
    if max(values) <= LEGACY_LAST:
        # 3ds Max 7 and earlier: no rectangular section and no Auto Smooth.
        return settings
    rectangular, autosmooth = values.get(RECTANGULAR), values.get(AUTOSMOOTH)
    if not isinstance(rectangular, int) or not isinstance(autosmooth, int):
        raise ValueError("unsupported or animated section flags")
    if rectangular:
        width, length, angle2 = (values.get(index) for index in (WIDTH, LENGTH, ANGLE2))
        if not all(_finite(value) for value in (width, length, angle2)) or width <= 0.0 or length <= 0.0:
            raise ValueError("unsupported or animated rectangular section")
        settings.update(rectangular=True, width=width, length=length, angle=angle2)
    if autosmooth:
        threshold = values.get(THRESHOLD)
        if not _finite(threshold) or threshold < 0.0:
            raise ValueError("unsupported or animated Auto Smooth threshold")
        settings['threshold'] = threshold
    return settings


def shown_as_mesh(values):
    """Whether Enable In Viewport is on in a shape's rendering ParamBlock values.

    The modifiers above then get the swept mesh instead of the filled shape.
    """
    if not isinstance(values, dict):
        return False
    return (all(isinstance(values.get(index), int) for index in (RENDERABLE, GEN_UVS, DISPLAY_RENDER_MESH))
            and bool(values[DISPLAY_RENDER_MESH]))


def section(settings):
    """Section outline as (N, 2) offsets along the (up, side) axes.

    Radial sections start at the up axis and turn toward the side axis;
    the Angle setting (degrees) rotates them. Rectangular sections are
    Length along the up axis by Width along the side axis.
    """
    rotation = math.radians(settings['angle'])
    if settings['rectangular']:
        half_length, half_width = settings['length'] / 2.0, settings['width'] / 2.0
        corners = np.array([(half_length, half_width), (-half_length, half_width),
                            (-half_length, -half_width), (half_length, -half_width)])
        cosine, sine = math.cos(rotation), math.sin(rotation)
        return corners @ np.array([[cosine, sine], [-sine, cosine]])
    angles = rotation + np.arange(settings['sides']) * (2.0 * math.pi / settings['sides'])
    return (settings['thickness'] / 2.0) * np.column_stack([np.cos(angles), np.sin(angles)])


def _unit(vectors):
    lengths = np.linalg.norm(vectors, axis=-1, keepdims=True)
    return vectors / np.where(lengths > 1e-12, lengths, 1.0)


def _rotate(vector, start, end):
    """Rotate ``vector`` by the smallest rotation taking ``start`` to ``end``."""
    axis = np.cross(start, end)
    sine = float(np.linalg.norm(axis))
    cosine = float(np.dot(start, end))
    if sine <= 1e-12:
        # Parallel directions keep the normal; a full reversal turns about
        # the normal itself, which also keeps it.
        return vector
    axis = axis / sine
    return (vector * cosine + np.cross(axis, vector) * sine
            + axis * float(np.dot(axis, vector)) * (1.0 - cosine))


def _initial_normal(direction):
    for reference in ((0.0, 0.0, 1.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)):
        reference = np.asarray(reference)
        normal = reference - direction * float(np.dot(direction, reference))
        if np.linalg.norm(normal) > 1e-3:
            return normal / np.linalg.norm(normal)
    raise ValueError("degenerate spline direction")


def _segment_normals(directions, lengths, closed):
    """Up axis per segment, carried along the path without twisting.

    The first segment's up axis is the shape's local Z made perpendicular to
    it, so planar shapes keep Z as up everywhere. A closed path spreads the
    twist left after one turn evenly along its length.
    """
    normals = [_initial_normal(directions[0])]
    for index in range(1, len(directions)):
        normal = _rotate(normals[-1], directions[index - 1], directions[index])
        normal = normal - directions[index] * float(np.dot(directions[index], normal))
        normals.append(normal / np.linalg.norm(normal))
    normals = np.asarray(normals)
    if closed and len(directions) > 1:
        carried = _rotate(normals[-1], directions[-1], directions[0])
        twist = math.atan2(float(np.dot(np.cross(carried, normals[0]), directions[0])),
                           float(np.dot(carried, normals[0])))
        if abs(twist) > 1e-9:
            along = np.concatenate([[0.0], np.cumsum(lengths)[:-1]]) / float(np.sum(lengths))
            for index, fraction in enumerate(along):
                angle = twist * fraction
                direction, normal = directions[index], normals[index]
                normals[index] = (normal * math.cos(angle) + np.cross(direction, normal) * math.sin(angle))
    return normals


def _rings(points, closed, outline):
    """Section vertices at every polyline point, mitered at corners.

    Returns the rings (P, S, 3), the incoming and outgoing segment
    directions per point (equal at open ends), and the segment lengths.
    """
    edges = (np.roll(points, -1, axis=0) - points) if closed else np.diff(points, axis=0)
    lengths = np.linalg.norm(edges, axis=1)
    if len(edges) == 0 or not (lengths > 1e-12).all():
        raise ValueError("spline has a zero-length segment")
    directions = edges / lengths[:, None]
    normals = _segment_normals(directions, lengths, closed)
    count = len(points)
    incoming = np.arange(count) - 1
    outgoing = np.arange(count)
    if closed:
        incoming %= count
    else:
        incoming[0] = 0
        outgoing[-1] = count - 2
    rings = np.empty((count, len(outline), 3))
    for index in range(count):
        before, after = directions[incoming[index]], directions[outgoing[index]]
        # The ring is built in the plane of the incoming segment and slid
        # along it onto the plane that bisects the corner.
        segment = incoming[index] if (closed or index > 0) else 0
        up = normals[segment]
        side = np.cross(directions[segment], up)
        offsets = outline[:, :1] * up + outline[:, 1:] * side
        bisector = _unit(before + after)
        if np.linalg.norm(bisector) < 1e-9:
            bisector = before
        cosine = max(float(np.dot(before, bisector)), MIN_MITER_COSINE)
        offsets = offsets - np.outer(offsets @ bisector, before) / cosine
        rings[index] = points[index] + offsets
    return rings, directions[incoming], directions[outgoing], lengths


def _groups(turns, threshold, side_count, side_smooth, closed):
    """Smoothing group per face, indexed [segment][side].

    Sides are smoothed together when the section turns by no more than the
    threshold between them, and segments when the path does. Neighbouring
    runs and sides alternate bits so unsmoothed neighbours never share one.
    """
    segment_count = len(turns) if closed else len(turns) - 1
    if threshold is None:
        return np.ones((segment_count, side_count), dtype=np.uint32)
    # Point i joins segments i - 1 and i; a sharp one starts a new run.
    breaks = [index for index in range(0 if closed else 1, segment_count) if turns[index] > threshold + 1e-6]
    runs = np.zeros(segment_count, dtype=np.int64)
    bounds = breaks if closed else [0] + breaks
    for run, begin in enumerate(bounds):
        end = bounds[run + 1] if run + 1 < len(bounds) else (bounds[0] + segment_count if closed else segment_count)
        value = run % 2
        if closed and run == len(bounds) - 1 and value == 0 and run > 0:
            # An odd number of runs around a closed path: the last run
            # meets the first one.
            value = 2
        runs[np.arange(begin, end) % segment_count] = value
    if side_smooth:
        sides = np.zeros(side_count, dtype=np.int64)
    else:
        sides = np.arange(side_count) % 2
        if side_count % 2:
            sides[-1] = 2
    return (np.uint32(1) << (sides[None, :] + 3 * runs[:, None]).astype(np.uint32)).astype(np.uint32)


def _corner_groups(path_corners, outline_corners, closed):
    """Smoothing group per face, indexed [segment][side], broken at every corner.

    Uses one bit for each pair of path run and section run, so faces on
    either side of a corner never share one.
    """
    runs = np.log2(max_splines.smoothing_runs(path_corners, closed)).astype(np.int64)
    sides = np.log2(max_splines.smoothing_runs(outline_corners, True)).astype(np.int64)
    return (np.uint32(1) << (sides[None, :] + 3 * runs[:, None]).astype(np.uint32)).astype(np.uint32)


def _cap(ring, outward):
    """A cap face over ring vertex indices, wound to face ``outward``."""
    face, points = ring
    normal = np.cross(points[1] - points[0], points[2] - points[0])
    for index in range(3, len(points)):
        normal = normal + np.cross(points[index - 1] - points[0], points[index] - points[0])
    return tuple(face) if float(np.dot(normal, outward)) >= 0.0 else tuple(reversed(face))


def sweep_mesh(polylines, settings, outline=None, caps=False, outline_corners=None):
    """Sweep the section along sampled splines.

    ``polylines`` are ``(points (N, 3), sharp, closed)`` tuples in shape
    space (``sharp`` is only used with ``outline_corners``: otherwise Auto
    Smooth decides smoothing). Returns
    (vertices (V, 3), faces, smoothing groups, uv) where ``uv`` is None or
    (coordinates (T, 3), faces) for map channel 1: U wraps once around the
    section and V runs once along each spline.

    ``outline`` replaces the section the settings describe, as (N, 2) offsets
    along the (up, side) axes wound from up toward side. ``caps`` closes the
    ends of open splines with one flat face each (smoothing group 0); it
    needs ``gen_uvs`` off. ``outline_corners`` flags the points of the
    outline where its direction breaks; the smoothing then stops at those
    corners and at the sharp points of each spline.
    """
    if caps and settings['gen_uvs']:
        raise ValueError("capped sweeps generate no mapping")
    outline = section(settings) if outline is None else np.asarray(outline, dtype=np.float64)
    side_count = len(outline)
    side_turn = 2.0 * math.pi / side_count
    threshold = settings['threshold']
    side_smooth = threshold is None or side_turn <= threshold + 1e-6
    vertices, faces, smoothing, uv_coords, uv_faces = [], [], [], [], []
    for points, sharp, closed in polylines:
        points = np.asarray(points, dtype=np.float64)
        if len(points) < (3 if closed else 2):
            continue
        rings, before, after, lengths = _rings(points, closed, outline)
        turns = np.arccos(np.clip(np.einsum('ij,ij->i', before, after), -1.0, 1.0))
        groups = (_groups(turns, threshold, side_count, side_smooth, closed) if outline_corners is None
                  else _corner_groups(sharp, outline_corners, closed))
        base = len(vertices)
        vertices.extend(map(tuple, rings.reshape(-1, 3)))
        uv_base = len(uv_coords)
        distance = np.concatenate([[0.0], np.cumsum(lengths)]) / float(np.sum(lengths))
        if settings['gen_uvs']:
            for v in distance:
                uv_coords.extend((k / side_count, v, 0.0) for k in range(side_count + 1))
        count = len(points)
        for segment in range(count if closed else count - 1):
            lower = base + segment * side_count
            upper = base + ((segment + 1) % count) * side_count
            for side in range(side_count):
                following = (side + 1) % side_count
                faces.append((lower + side, lower + following, upper + following, upper + side))
                smoothing.append(int(groups[segment, side]))
                if settings['gen_uvs']:
                    row, next_row = uv_base + segment * (side_count + 1), uv_base + (segment + 1) * (side_count + 1)
                    uv_faces.append((row + side, row + side + 1, next_row + side + 1, next_row + side))
        if caps and not closed:
            last = base + (count - 1) * side_count
            for start, ring, outward in ((base, rings[0], -before[0]), (last, rings[-1], after[-1])):
                faces.append(_cap((range(start, start + side_count), ring), outward))
                smoothing.append(0)
    if not faces:
        raise ValueError("no renderable spline segments")
    uv = (np.asarray(uv_coords, dtype=np.float64), uv_faces) if settings['gen_uvs'] else None
    return np.asarray(vertices, dtype=np.float64), faces, smoothing, uv
