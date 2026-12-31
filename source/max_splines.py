# SPDX-FileCopyrightText: 2026 BlenderMax contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Meshes generated from spline shapes by Lathe, Extrude and Bevel, and filled shapes.

These modifiers turn a shape into a mesh, so the shape's saved Bezier knots
are sampled the way 3ds Max interpolates splines (uniform steps per segment,
none on straight segments when optimized) and the mesh is rebuilt from the
modifier's legacy ParamBlock. A modifier that works on meshes, such as Shell,
fills the shape instead (see ``fill_mesh``). Functions here are pure: they take
knots and parameter values and return vertex, face, material ID and smoothing
group arrays for ``import_max.create_shape``.
"""

import math

import mathutils
import numpy as np

LATHE = 0x000000B0
EXTRUDE = 0x000000A0
BEVEL = 0x7F9E00001017
GENERATORS = {LATHE, EXTRUDE, BEVEL}

# BezierShape interpolation chunks: steps per segment (0xFFFFFFFF when
# Adaptive is on) and Optimize.
SHAPE_STEPS = 0x1050
SHAPE_OPTIMIZE = 0x1060
SPLINE_KNOT_COUNT = 0x2900
DEFAULT_STEPS = 6
MAX_STEPS = 100
# Adaptive interpolation: subdivide a segment until each step turns at most
# this much. Straight segments get no steps.
ADAPTIVE_ANGLE = math.radians(7.5)
# A knot whose in and out tangents differ by more than this splits smoothing.
SHARP_ANGLE = math.radians(5.0)
# Patch and NURBS output are tessellated like a patch at its default 5 steps.
PATCH_DIVISIONS = 6
MAX_SEGMENTS = 10000
# Bevel and Extrude caps project the shape on its XY plane; a miter longer
# than this many outline distances is clamped.
MAX_MITER = 3.0
# A closed spline covering less than this part of its squared size on the XY
# plane is seen edge-on and cannot be filled there.
MIN_FILL = 1e-6
# Material IDs (0-based) of generated faces: start cap, end cap, sides.
CAP_START_ID, CAP_END_ID, SIDE_ID = 0, 1, 2


def _int_value(chunk):
    data = chunk.data if chunk is not None else None
    if isinstance(data, tuple) and len(data) == 1 and isinstance(data[0], int):
        return data[0] & 0xFFFFFFFF
    if isinstance(data, bytes) and len(data) == 4:
        return int.from_bytes(data, 'little')
    return None


def _bezier_shape(chunk):
    """The container whose children are the saved splines, or None."""
    stack = [chunk]
    while stack:
        container = stack.pop()
        children = getattr(container, 'children', None) or ()
        if any(getattr(child, 'children', None) and child.get_first(SPLINE_KNOT_COUNT) is not None
               for child in children):
            return container
        stack.extend(reversed([child for child in children if getattr(child, 'children', None)]))
    return None


def interpolation(chunk):
    """(steps, optimize) of a shape's saved BezierShape; steps is None for Adaptive.

    Shapes rebuilt from parameters keep 3ds Max's defaults (6 steps, optimized).
    """
    shape = _bezier_shape(chunk)
    if shape is None:
        return DEFAULT_STEPS, True
    steps_chunk = shape.get_first(SHAPE_STEPS)
    steps = _int_value(steps_chunk) if steps_chunk is not None else DEFAULT_STEPS
    if steps == 0xFFFFFFFF:
        steps = None
    elif steps is None or steps > MAX_STEPS:
        raise ValueError("unsupported spline interpolation steps")
    optimize_chunk = shape.get_first(SHAPE_OPTIMIZE)
    optimize = _int_value(optimize_chunk) if optimize_chunk is not None else 1
    if optimize not in (0, 1):
        raise ValueError("unsupported spline interpolation flags")
    return steps, bool(optimize)


# Sampling -----------------------------------------------------------------

def _first_nonzero(*vectors):
    for vector in vectors:
        if vector.length > 1e-9:
            return vector.normalized()
    return None


def _segment(knots, index):
    """Control points of the segment starting at knot ``index``."""
    co, _, right, straight = knots[index]
    next_co, left, _, _ = knots[(index + 1) % len(knots)]
    if straight:
        # Line segments ignore their handles.
        return co, co.lerp(next_co, 1 / 3), co.lerp(next_co, 2 / 3), next_co, True
    chord = next_co - co
    straight = chord.length > 1e-9 and all(
        (point - co).cross(chord).length <= 1e-6 * chord.length ** 2
        and -1e-6 <= (point - co).dot(chord) / chord.length_squared <= 1 + 1e-6
        for point in (right, left))
    return co, right, left, next_co, straight


def _segment_steps(points, straight, steps, optimize):
    if straight and (optimize or steps is None):
        return 0
    if steps is not None:
        return steps
    p0, p1, p2, p3 = points
    turn = 0.0
    previous = None
    for start, end in ((p0, p1), (p1, p2), (p2, p3)):
        direction = _first_nonzero(end - start)
        if direction is None:
            continue
        if previous is not None:
            turn += previous.angle(direction, 0.0)
        previous = direction
    return min(MAX_STEPS, max(0, math.ceil(turn / ADAPTIVE_ANGLE - 1e-6) - 1))


def sample_spline(knots, closed, steps, optimize):
    """Interpolate one spline: (points (N, 3) float64, sharp (N,) bool).

    ``knots`` are ``(point, in, out, straight)`` tuples as returned by
    ``max_scene_objects.compact_splines``. ``steps`` None means Adaptive.
    ``sharp`` marks knots whose tangent changes direction.
    """
    count = len(knots)
    if count < 2:
        raise ValueError("spline with fewer than two knots")
    segments = [_segment(knots, index) for index in range(count if closed else count - 1)]
    points, sharp = [], []
    for index, (p0, p1, p2, p3, straight) in enumerate(segments):
        if closed or index > 0:
            before = segments[index - 1]
            incoming = _first_nonzero(before[3] - before[2], before[3] - before[1], before[3] - before[0])
            outgoing = _first_nonzero(p1 - p0, p2 - p0, p3 - p0)
            corner = incoming is not None and outgoing is not None and incoming.angle(outgoing) > SHARP_ANGLE
        else:
            corner = False
        points.append(tuple(p0))
        sharp.append(corner)
        divisions = _segment_steps((p0, p1, p2, p3), straight, steps, optimize) + 1
        for step in range(1, divisions):
            t = step / divisions
            u = 1.0 - t
            point = u * u * u * p0 + 3 * u * u * t * p1 + 3 * u * t * t * p2 + t * t * t * p3
            points.append(tuple(point))
            sharp.append(False)
    if not closed:
        points.append(tuple(knots[-1][0]))
        sharp.append(False)
    points = np.asarray(points, dtype=np.float64)
    sharp = np.asarray(sharp, dtype=np.bool_)
    if not np.isfinite(points).all():
        raise ValueError("non-finite spline knot")
    # Drop repeated points (zero-length segments), keeping corner marks.
    keep = np.ones(len(points), dtype=np.bool_)
    tolerance = 1e-6 * max(1.0, float(np.abs(points).max()))
    for index in range(1, len(points)):
        if np.linalg.norm(points[index] - points[index - 1]) <= tolerance:
            keep[index] = False
            sharp[index - 1] |= sharp[index]
    if closed and len(points) > 2 and np.linalg.norm(points[-1] - points[0]) <= tolerance:
        keep[-1] = False
        sharp[0] |= sharp[-1]
    points, sharp = points[keep], sharp[keep]
    if len(points) < 2:
        raise ValueError("spline collapses to a point")
    return points, sharp


def sample_splines(curves, steps, optimize):
    """[(points, sharp, closed)] for every saved spline."""
    return [(*sample_spline(knots, closed, steps, optimize), closed) for knots, closed in curves]


def smoothing_runs(sharp, closed):
    """Smoothing group per polyline edge; edge i runs from point i to i + 1.

    Edges between two corners share a group and neighbouring runs alternate
    between groups 1 and 2; a closed polyline with an odd number of runs
    gives its last run group 4 so it does not share a group with the first.
    """
    edge_count = len(sharp) if closed else len(sharp) - 1
    groups = np.ones(edge_count, dtype=np.uint32)
    corners = [index for index in range(1 if not closed else 0, edge_count) if sharp[index]]
    if not corners:
        return groups
    if not closed:
        corners = [0] + corners
    for run, start in enumerate(corners):
        end = corners[run + 1] if run + 1 < len(corners) else (corners[0] + edge_count if closed else edge_count)
        bit = 2 if run % 2 else 1
        if closed and run == len(corners) - 1 and run % 2 == 0 and run > 0:
            bit = 4
        for index in range(start, end):
            groups[index % edge_count] = bit
    return groups


# Lathe --------------------------------------------------------------------

def lathe_settings(values):
    """Lathe legacy ParamBlock: degrees 0, segments 1, cap start 2, cap end 3,
    cap type 4, weld core 5, output 6 (patch, mesh, NURBS), mapping 7, flip
    normals 8, generate material IDs 9, use shape IDs 10, smooth 11.
    """
    degrees = values.get(0, 360.0)
    segments = values.get(1, 16)
    if not isinstance(degrees, float) or not math.isfinite(degrees) or not 0.0 < degrees <= 360.0:
        return None
    if not isinstance(segments, int) or not 3 <= segments <= MAX_SEGMENTS:
        return None
    flags = {name: values.get(index, default) for name, index, default in (
        ('cap_start', 2, 1), ('cap_end', 3, 1), ('weld', 5, 0), ('output', 6, 1), ('mapping', 7, 0),
        ('flip', 8, 0), ('material_ids', 9, 1), ('shape_ids', 10, 0), ('smooth', 11, 1))}
    if not all(isinstance(value, int) for value in flags.values()) or flags['output'] not in (0, 1, 2):
        return None
    settings = {name: bool(value) for name, value in flags.items() if name != 'output'}
    settings.update(degrees=degrees, segments=segments, output=flags['output'])
    return settings


def _polygon_area(points):
    x, y = points[:, 0], points[:, 1]
    return 0.5 * float(np.sum(x * np.roll(y, -1) - np.roll(x, -1) * y))


def lathe_mesh(polylines, settings, to_axis):
    """Revolve sampled splines about the Z axis of the lathe axis space.

    ``to_axis`` maps object space to axis space (4x4, column vectors); the
    result is returned in object space as (vertices (N, 3), faces, material
    IDs, smoothing groups).
    """
    columns = settings['segments'] * (PATCH_DIVISIONS if settings['output'] != 1 else 1)
    full = settings['degrees'] >= 360.0 - 1e-4
    sweep = math.radians(settings['degrees'])
    angles = np.linspace(0.0, sweep, columns if full else columns + 1, endpoint=not full)
    cosines, sines = np.cos(angles), np.sin(angles)
    rotation_count = len(angles)
    side_id = SIDE_ID if settings['material_ids'] else 0
    start_id = CAP_START_ID if settings['material_ids'] else 0
    end_id = CAP_END_ID if settings['material_ids'] else 0
    vertices, faces, materials, smoothing = [], [], [], []
    for points, sharp, closed in polylines:
        local = (to_axis @ np.hstack([points, np.ones((len(points), 1))]).T).T[:, :3]
        radius = np.hypot(local[:, 0], local[:, 1])
        tolerance = 1e-4 * max(1e-6, float(np.abs(local).max()))
        rows = []
        for (x, y, z), r in zip(local, radius):
            if settings['weld'] and r <= tolerance:
                rows.append([len(vertices)] * rotation_count)
                vertices.append((0.0, 0.0, z))
                continue
            rows.append(list(range(len(vertices), len(vertices) + rotation_count)))
            vertices.extend(zip(x * cosines - y * sines, x * sines + y * cosines, [z] * rotation_count))
        groups = (smoothing_runs(sharp, closed) if settings['smooth']
                  else np.zeros(len(points) if closed else len(points) - 1, dtype=np.uint32))
        # 3ds Max winds a profile on the -X side of the axis the other way
        # round from the same profile mirrored to +X; Flip Normals inverts both.
        mean_x, mean_y = local[:, 0].mean(), local[:, 1].mean()
        reverse = (mean_x < -abs(mean_y)) != settings['flip']
        for row in range(len(rows) if closed else len(rows) - 1):
            lower, upper = rows[row], rows[(row + 1) % len(rows)]
            for column in range(columns):
                after = (column + 1) % rotation_count
                quad = (lower[column], lower[after], upper[after], upper[column])
                face = tuple(dict.fromkeys(quad))
                if len(face) < 3:
                    continue
                faces.append(face[::-1] if reverse else face)
                materials.append(side_id)
                smoothing.append(int(groups[row]))
        if not full and closed:
            # The start cap runs along the profile and the end cap against it,
            # which keeps both wound like the sides they close.
            for cap, column, material, order in ((settings['cap_start'], 0, start_id, 1),
                                                 (settings['cap_end'], rotation_count - 1, end_id, -1)):
                face = tuple(dict.fromkeys(row[column] for row in rows[::order]))
                if cap and len(face) >= 3:
                    faces.append(face[::-1] if reverse else face)
                    materials.append(material)
                    smoothing.append(0)
    if not faces:
        raise ValueError("lathe produced no faces")
    vertices = np.asarray(vertices, dtype=np.float64)
    to_object = np.linalg.inv(to_axis)
    vertices = (to_object @ np.hstack([vertices, np.ones((len(vertices), 1))]).T).T[:, :3]
    return vertices, faces, materials, smoothing


# Extrude and Bevel --------------------------------------------------------

def extrude_settings(values):
    """Extrude legacy ParamBlock: amount 0, segments 1, cap start 2, cap end
    3, cap type 4, output 5, mapping 6, generate material IDs 7, use shape IDs
    8, smooth 9. Returns the levels/caps description used by ``sweep_mesh``.
    """
    amount = values.get(0, 0.0)
    segments = values.get(1, 1)
    if not isinstance(amount, float) or not math.isfinite(amount) or amount == 0.0:
        return None
    if not isinstance(segments, int) or not 1 <= segments <= MAX_SEGMENTS:
        return None
    flags = {name: values.get(index, default) for name, index, default in (
        ('cap_start', 2, 1), ('cap_end', 3, 1), ('output', 5, 1), ('mapping', 6, 0),
        ('material_ids', 7, 1), ('shape_ids', 8, 0), ('smooth', 9, 1))}
    if not all(isinstance(value, int) for value in flags.values()) or flags['output'] not in (0, 1, 2):
        return None
    settings = {name: bool(value) for name, value in flags.items() if name != 'output'}
    settings.update(
        output=flags['output'], curved=False, smooth_levels=True,
        levels=[(amount * index / segments, 0.0) for index in range(segments + 1)],
        level_breaks=[])
    return settings


def bevel_settings(values):
    """Bevel legacy ParamBlock: cap start 0, cap end 1, cap type 2, curved
    sides 3, segments 4, smooth across levels 5, mapping 6, keep lines from
    crossing 7, separation 8, start outline 9, then height and outline of
    level 1 (10, 11), level 2 (enabled 12, 13, 14) and level 3 (15, 16, 17).
    Outlines are relative to the level below.
    """
    floats = [values.get(index, 0.0) for index in (9, 10, 11, 13, 14, 16, 17)]
    flags = [values.get(index, default) for index, default in
             ((0, 1), (1, 1), (3, 0), (4, 1), (5, 0), (6, 0), (12, 0), (15, 0))]
    if not all(isinstance(value, float) and math.isfinite(value) for value in floats):
        return None
    if not all(isinstance(value, int) for value in flags):
        return None
    cap_start, cap_end, curved, segments, smooth_levels, mapping, level2, level3 = flags
    if not 1 <= segments <= MAX_SEGMENTS:
        return None
    start, height1, outline1, height2, outline2, height3, outline3 = floats
    steps = [(height1, outline1)]
    if level2:
        steps.append((height2, outline2))
    if level3:
        steps.append((height3, outline3))
    levels, level_breaks = [(0.0, start)], []
    for height, outline in steps:
        base_height, base_outline = levels[-1]
        for index in range(1, segments + 1):
            levels.append((base_height + height * index / segments, base_outline + outline * index / segments))
        level_breaks.append(len(levels) - 1)
    if abs(levels[-1][0]) <= 0.0:
        return None
    return {
        'cap_start': bool(cap_start), 'cap_end': bool(cap_end), 'curved': bool(curved),
        'smooth_levels': bool(smooth_levels), 'mapping': bool(mapping), 'material_ids': True,
        'shape_ids': False, 'smooth': True, 'output': 1, 'levels': levels, 'level_breaks': level_breaks[:-1],
    }


def _inside(point, polygon):
    """Even-odd test of a 2D point against a closed 2D polyline."""
    x, y = point
    inside = False
    for (x1, y1), (x2, y2) in zip(polygon, np.roll(polygon, -1, axis=0)):
        if (y1 > y) != (y2 > y) and x < x1 + (y - y1) * (x2 - x1) / (y2 - y1):
            inside = not inside
    return inside


def _offset(points, delta, closed, sign):
    """Move a 2D polyline ``delta`` along its edge normals (miter joins).

    ``sign`` +1 offsets to the right of the direction of travel.
    """
    if delta == 0.0:
        return points.copy()
    edges = (np.roll(points, -1, axis=0) - points) if closed else np.diff(points, axis=0)
    lengths = np.linalg.norm(edges, axis=1)
    lengths[lengths <= 1e-12] = 1.0
    normals = sign * np.column_stack([edges[:, 1], -edges[:, 0]]) / lengths[:, None]
    if closed:
        before, after = np.roll(normals, 1, axis=0), normals
    else:
        before = np.vstack([normals[:1], normals])
        after = np.vstack([normals, normals[-1:]])
    miter = before + after
    length = np.linalg.norm(miter, axis=1)
    miter = np.where(length[:, None] > 1e-9, miter / np.maximum(length, 1e-12)[:, None], before)
    cosine = np.maximum(np.einsum('ij,ij->i', miter, after), 1.0 / MAX_MITER)
    return points + miter * (delta / cosine)[:, None]


def _filled_regions(flats):
    """Split closed 2D polylines into the regions they fill, as lists of indices.

    A region is an outline (a polyline inside an even number of others) and
    its holes: the polylines whose innermost outline it is.
    """
    starts = np.array([flat[0] for flat in flats])
    low = np.array([flat.min(axis=0) for flat in flats])
    high = np.array([flat.max(axis=0) for flat in flats])
    around = [[int(other) for other in np.flatnonzero(((low <= start) & (start <= high)).all(axis=1))
               if other != index and _inside(start, flats[other])]
              for index, start in enumerate(starts)]
    regions = {index: [index] for index, others in enumerate(around) if len(others) % 2 == 0}
    for index, others in enumerate(around):
        if index in regions:
            continue
        outlines = [other for other in others if other in regions]
        if outlines:
            regions[max(outlines, key=lambda other: len(around[other]))].append(index)
        else:
            # Crossing polylines can each start inside the other.
            regions[index] = [index]
    return [sorted(region) for region in regions.values()]


def _cap_faces(rings, upward):
    """Cap faces over closed 2D-projected rings given as lists of vertex indices.

    ``rings`` is [(indices, coordinates (N, 3))]; nested rings are filled even-odd.
    A ring without holes gives one face, and one with holes gives triangles.
    Faces are wound to face +Z when ``upward`` and -Z otherwise.
    """
    if not rings:
        return []
    projected = [coords[:, :2] for _, coords in rings]
    faces = []
    # tessellate_polygon joins outlines that lie apart, so each region is filled alone.
    for region in _filled_regions(projected):
        flat_index = [index for ring in region for index in rings[ring][0]]
        flat_coords = np.vstack([projected[ring] for ring in region])
        if len(region) == 1:
            filled = [range(len(flat_index))]
        else:
            filled = mathutils.geometry.tessellate_polygon(
                [[mathutils.Vector((x, y, 0.0)) for x, y in projected[ring]] for ring in region])
        for corners in filled:
            face = [flat_index[corner] for corner in corners]
            if (_polygon_area(flat_coords[list(corners)]) > 0.0) != upward:
                face.reverse()
            faces.append(tuple(face))
    return faces


def fill_mesh(polylines):
    """Fill the closed splines, as 3ds Max does below a modifier that needs a mesh.

    Splines inside others are holes. The faces look along local +Z. Open
    splines enclose nothing and are left out. Returns (vertices (N, 3), faces,
    material IDs, smoothing groups); raises ValueError when nothing is filled.
    """
    vertices, rings = [], []
    for points, _, closed in polylines:
        if not closed or len(points) < 3:
            continue
        if abs(_polygon_area(points[:, :2])) <= MIN_FILL * float(np.ptp(points, axis=0).max()) ** 2:
            raise ValueError("a spline stands upright on the shape's XY plane")
        rings.append((list(range(len(vertices), len(vertices) + len(points))), points))
        vertices.extend(map(tuple, points))
    faces = _cap_faces(rings, upward=True)
    if not faces:
        raise ValueError("no closed spline to fill")
    return np.asarray(vertices, dtype=np.float64), faces, [0] * len(faces), [0] * len(faces)


def sweep_mesh(polylines, settings):
    """Extrude or bevel sampled splines along local Z through ``levels``.

    Each level is (height, outline); outlines grow the filled region of the
    shape, so holes (splines inside an odd number of others) shrink. Returns
    (vertices (N, 3), faces, material IDs, smoothing groups).
    """
    levels = settings['levels']
    rising = levels[-1][0] > levels[0][0]
    closed_rings = [(index, points[:, :2]) for index, (points, _, closed) in enumerate(polylines) if closed]
    side_id = SIDE_ID if settings['material_ids'] else 0
    vertices, faces, materials, smoothing = [], [], [], []
    start_caps, end_caps = [], []
    breaks = set(settings['level_breaks'])
    for spline, (points, sharp, closed) in enumerate(polylines):
        if closed and len(points) < 3:
            continue
        flat = points[:, :2]
        if closed:
            depth = sum(_inside(flat[0], ring) for index, ring in closed_rings if index != spline)
            # Right of travel is outside for a counter-clockwise outline.
            ccw = _polygon_area(flat) > 0.0
            sign = 1.0 if ccw != (depth % 2 == 1) else -1.0
        else:
            sign = 1.0
        rings = []
        for height, outline in levels:
            offset = _offset(flat, outline, closed, sign)
            ring = np.column_stack([offset, points[:, 2] + height])
            rings.append((list(range(len(vertices), len(vertices) + len(ring))), ring))
            vertices.extend(map(tuple, ring))
        groups = (smoothing_runs(sharp, closed) if settings['smooth']
                  else np.zeros(len(points) if closed else len(points) - 1, dtype=np.uint32))
        # Outward-facing sides need the ring to run counter-clockwise around
        # the filled region while rising; flip otherwise.
        reverse = (sign < 0) != (not rising) if closed else not rising
        level_shift = 0
        for level in range(len(rings) - 1):
            lower, upper = rings[level][0], rings[level + 1][0]
            for edge in range(len(lower) if closed else len(lower) - 1):
                after = (edge + 1) % len(lower)
                face = (lower[edge], lower[after], upper[after], upper[edge])
                faces.append(face[::-1] if reverse else face)
                materials.append(side_id)
                smoothing.append(int(groups[edge]) << level_shift)
            if not settings['smooth_levels'] and level + 1 in breaks:
                level_shift = 3 - level_shift
        if closed:
            start_caps.append(rings[0])
            end_caps.append(rings[-1])
    if settings['cap_start']:
        for face in _cap_faces(start_caps, upward=not rising):
            faces.append(face)
            materials.append(CAP_START_ID if settings['material_ids'] else 0)
            smoothing.append(0)
    if settings['cap_end']:
        for face in _cap_faces(end_caps, upward=rising):
            faces.append(face)
            materials.append(CAP_END_ID if settings['material_ids'] else 0)
            smoothing.append(0)
    if not faces:
        raise ValueError("no faces generated")
    return np.asarray(vertices, dtype=np.float64), faces, materials, smoothing
