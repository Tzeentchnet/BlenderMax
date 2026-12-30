# SPDX-FileCopyrightText: 2026 Blender MAX Importer contributors (FengLvv/io_scene_max)
#                         2026 BlenderMax contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Extended primitives rebuilt from their parameter blocks.

GeoSphere, Capsule and Tube are ported from FengLvv/io_scene_max
(``geosphere.py`` and ``extra_primitives.py``, GPL-2.0-or-later) and adapted
to BlenderMax's mesh builder and import report. ChamferBox and ChamferCyl
follow the vertex, face, smoothing and mapping layout of meshes MAX saved
after collapsing those primitives.
"""

import math
import struct

import bmesh
import bpy

from .max_report import note

GEOSPHERE = 0x00007F9E00000000
CAPSULE = 0x79C939A96D3D77AC
TUBE = 0x0000000000007B21
CHAMFER_BOX = 0x48EA0F971AD73F40
CHAMFER_CYL = 0x21A446A17B9A546E

# Packed legacy primitive parameter: index, int, 2 shorts, byte, 2 floats.
_PACKED_PARAMETER_SIZE = struct.calcsize('<HIHHBff')


def get_primitive_parameters(primitive, get_references, get_reference):
    """Parameter ID -> raw 4-byte value from a primitive's first block."""
    references = get_references(primitive)
    block = references[0] if references else get_reference(primitive).get(0)
    if block is None:
        return {}
    parameters = {}
    for child in block.children:
        data = child.data
        if isinstance(data, bytes) and (child.types, len(data)) in {(0x000A, 15), (0x000E, 19)}:
            # Legacy ParamBlock2 records keep the parameter ID and end in the value.
            parameters[struct.unpack_from('<H', data)[0]] = data[-4:]
        elif child.types == 0x100E and isinstance(data, bytes) and len(data) >= 11:
            parameters[struct.unpack_from('<H', data)[0]] = data[-4:]
        elif child.types == 0x0002:
            index = child.get_first(0x0003)
            value = child.get_first(0x0100) or child.get_first(0x0101)
            if (index is not None and value is not None and isinstance(index.data, bytes)
                    and len(index.data) == 4 and isinstance(value.data, bytes)
                    and len(value.data) == 4):
                parameters[struct.unpack('<i', index.data)[0]] = value.data
    if not parameters:
        for index, child in enumerate(block.children[1:]):
            if isinstance(child.data, bytes) and len(child.data) == _PACKED_PARAMETER_SIZE:
                parameters[index] = child.data[-4:]
    return parameters


def get_primitive_float(parameters, index, default=0.0):
    data = parameters.get(index)
    value = struct.unpack('<f', data)[0] if data is not None else default
    if not math.isfinite(value):
        raise ValueError("non-finite primitive parameter %d" % index)
    return value


def get_primitive_int(parameters, index, default):
    data = parameters.get(index)
    return struct.unpack('<i', data)[0] if data is not None else default


def get_primitive_segments(parameters, index, default, minimum=1):
    value = get_primitive_int(parameters, index, default)
    return value if minimum <= value <= 1024 else default


def get_flag(parameters, index, default):
    return get_primitive_int(parameters, index, int(default)) != 0


# Box ---------------------------------------------------------------------

# Per side in MAX's face order (bottom, top, front, right, back, left).
BOX_MATERIAL_IDS = (1, 0, 4, 3, 5, 2)
BOX_SMOOTHING = (2, 4, 32, 16, 32, 64)


def build_box(mesh, parameters, build_uvs, triangles=False):
    """Fill a Mesh3d with MAX's own vertex and face order.

    ParamBlock: length (y), width (x), height, width, length and height
    segments, generate mapping coordinates. The bottom and top grids come
    first, then the rings between them; the faces go bottom, top, front,
    right, back, left. ``triangles`` splits each quad as MAX does, which
    modifiers that store data per face need.
    """
    if not {0, 1, 2} <= parameters.keys():
        return False
    length, width = (abs(get_primitive_float(parameters, index)) for index in (0, 1))
    height = get_primitive_float(parameters, 2)
    columns, rows, layers = (get_primitive_segments(parameters, index, 1) for index in (3, 4, 5))
    mapping = build_uvs and get_flag(parameters, 6, True)

    xs = [_cut(-width / 2, width / 2, i, columns) for i in range(columns + 1)]
    ys = [_cut(-length / 2, length / 2, i, rows) for i in range(rows + 1)]
    # Around the box from the front left corner, as (column, row).
    around = ([(i, 0) for i in range(columns)] + [(columns, i) for i in range(rows)]
              + [(columns - i, rows) for i in range(columns)] + [(0, rows - i) for i in range(rows)])
    grid = (columns + 1) * (rows + 1)
    points = [(x, y, z) for z in (0.0, height) for y in ys for x in xs]
    for layer in range(1, layers):
        points.extend((xs[i], ys[j], _cut(0.0, height, layer, layers)) for i, j in around)

    def ring_vertex(layer, step):
        i, j = around[step % len(around)]
        if layer in (0, layers):
            return (grid if layer else 0) + j * (columns + 1) + i
        return 2 * grid + (layer - 1) * len(around) + step % len(around)

    quads = []  # (side, four vertices, four UVs)
    for side in (0, 1):
        for j in range(rows):
            for i in range(columns):
                corners = [(i, j), (i, j + 1), (i + 1, j + 1), (i + 1, j)]
                if side:
                    corners = [corners[0], corners[3], corners[2], corners[1]]
                quads.append((side, [side * grid + b * (columns + 1) + a for a, b in corners],
                              [(a / columns if side else 1.0 - a / columns, b / rows) for a, b in corners]))
    start = 0
    for side, count in enumerate((columns, rows, columns, rows), start=2):
        for layer in range(layers):
            for step in range(count):
                corners = [(step, layer), (step + 1, layer), (step + 1, layer + 1), (step, layer + 1)]
                quads.append((side, [ring_vertex(b, start + a) for a, b in corners],
                              [(a / count, b / layers) for a, b in corners]))
        start += count

    # A negative height turns the box over, so the faces run the other way.
    if height < 0.0:
        pieces = ((1, 0, 2), (3, 2, 0)) if triangles else ((1, 0, 3, 2),)
    else:
        pieces = ((0, 1, 2), (2, 3, 0)) if triangles else ((0, 1, 2, 3),)
    faces = [(side, [vertices[k] for k in piece], [uvs[k] for k in piece])
             for side, vertices, uvs in quads for piece in pieces]
    mesh.verts = [value for point in points for value in point]
    mesh.faces = [vertices for _side, vertices, _uvs in faces]
    # The grid at the pivot is the top of a box with a negative height.
    material_ids = (0, 1, *BOX_MATERIAL_IDS[2:]) if height < 0.0 else BOX_MATERIAL_IDS
    mesh.mats = [material_ids[side] for side, _vertices, _uvs in faces]
    mesh.smoothing = [BOX_SMOOTHING[side] for side, _vertices, _uvs in faces]
    if mapping:
        coords = [value for _side, _vertices, uvs in faces for u, v in uvs for value in (u, v, 0.0)]
        size = len(pieces[0])
        mesh.maps[1] = coords, [list(range(k, k + size)) for k in range(0, len(faces) * size, size)]
    return True


# GeoSphere ---------------------------------------------------------------

def _subdivide_base(mesh, base_type, segments):
    if base_type == 2:
        bmesh.ops.create_icosphere(mesh, subdivisions=1, radius=1.0)
    else:
        # A regular tetrahedron has one north pole and three vertices at
        # z = -1/3. The octahedron's middle ring lies on the equator.
        z = -1 / 3 if base_type == 0 else 0.0
        count = 3 if base_type == 0 else 4
        r = math.sqrt(1 - z * z)
        mesh.verts.new((0, 0, 1))
        for i in range(count):
            angle = math.tau * i / count
            mesh.verts.new((r * math.cos(angle), r * math.sin(angle), z))
        if base_type == 1:
            mesh.verts.new((0, 0, -1))
        bmesh.ops.convex_hull(mesh, input=list(mesh.verts))
    if segments > 1:
        bmesh.ops.subdivide_edges(mesh, edges=list(mesh.edges), cuts=segments - 1, use_grid_fill=True)
    for vertex in mesh.verts:
        vertex.co.normalize()


def _cut_hemisphere(mesh):
    bmesh.ops.bisect_plane(mesh, geom=[*mesh.verts, *mesh.edges, *mesh.faces],
                           dist=1e-6, plane_co=(0, 0, 0), plane_no=(0, 0, 1), clear_inner=True)
    rim = [vertex for vertex in mesh.verts if vertex.is_boundary]
    for vertex in rim:
        vertex.co.z = 0.0
        vertex.co.normalize()
    quads = [face for face in mesh.faces if len(face.verts) > 3]
    if quads:
        bmesh.ops.triangulate(mesh, faces=quads)
    # Seen from above, the downward-facing cap winds clockwise.
    rim.sort(key=lambda v: math.atan2(v.co.y, v.co.x), reverse=True)
    return mesh.faces.new(rim)


def _spherical_uvs(mesh, cap):
    uv_layer = mesh.loops.layers.uv.new("UVMap")
    for face in mesh.faces:
        if face == cap:
            for loop in face.loops:
                x, y, _ = loop.vert.co
                loop[uv_layer].uv = ((x + 1) / 2, (y + 1) / 2)
            continue
        corners = [loop.vert.co for loop in face.loops]
        longitudes = [math.atan2(co.y, co.x) / math.tau + 0.5 if math.hypot(co.x, co.y) > 1e-6
                      else None for co in corners]
        valid = [u for u in longitudes if u is not None]
        if max(valid) - min(valid) > 0.5:
            longitudes = [u + 1 if u is not None and u < 0.5 else u for u in longitudes]
            valid = [u for u in longitudes if u is not None]
        for loop, co, u in zip(face.loops, corners, longitudes):
            v = 0.5 + math.asin(max(-1.0, min(1.0, co.z))) / math.pi
            loop[uv_layer].uv = (sum(valid) / len(valid) if u is None else u, v)


def build_geosphere(name, parameters, build_uvs):
    """Return a Blender mesh, or None when the parameters are not usable."""
    # SDK GEOSPHERE_RADIUS .. GEOSPHERE_GENUVS.
    if not all(index in parameters for index in range(7)):
        return None
    radius = get_primitive_float(parameters, 0)
    segments, base_type, hemisphere, smooth, base_pivot, mapping = (
        get_primitive_int(parameters, i, 0) for i in range(1, 7)
    )
    if radius <= 0 or not 1 <= segments <= 200 or base_type not in (0, 1, 2):
        return None
    if any(flag not in (0, 1) for flag in (hemisphere, smooth, base_pivot, mapping)):
        return None
    mesh = bmesh.new()
    try:
        _subdivide_base(mesh, base_type, segments)
        cap = _cut_hemisphere(mesh) if hemisphere else None
        for face in mesh.faces:
            face.smooth = bool(smooth) and face != cap
        if mapping and build_uvs:
            _spherical_uvs(mesh, cap)
        offset = -min(v.co.z for v in mesh.verts) if base_pivot and not hemisphere else 0.0
        for vertex in mesh.verts:
            vertex.co.z += offset
            vertex.co *= radius
        shape = bpy.data.meshes.new(name)
        mesh.to_mesh(shape)
    finally:
        mesh.free()
    return shape


# Capsule and Tube --------------------------------------------------------

def build_capsule(mesh, parameters, build_uvs):
    """Fill a Mesh3d; return False when the parameters are not usable."""
    # Autodesk CAPSULE_* parameter IDs.
    if not {0, 1} <= parameters.keys():
        return False
    radius = abs(get_primitive_float(parameters, 0))
    height = get_primitive_float(parameters, 1)
    if not radius:
        return False
    sides = get_primitive_segments(parameters, 3, 24, minimum=3)
    height_segments = get_primitive_segments(parameters, 4, 1)
    smooth = get_flag(parameters, 5, True)
    sliced = get_flag(parameters, 6, False)
    build_uvs = build_uvs and get_flag(parameters, 9, False)
    center_height = abs(height) if get_flag(parameters, 2, False) else max(0.0, abs(height) - 2 * radius)
    total_height = center_height + 2 * radius
    cap_segments = max(2, sides // 4)
    direction = -1.0 if height < 0.0 else 1.0

    # Radial profile as (distance from the axis, height above the base).
    profile = [(0.0, 0.0)]
    for index in range(1, cap_segments + 1):
        angle = math.pi / 2 * (index / cap_segments - 1)
        profile.append((radius * math.cos(angle), radius * (1 + math.sin(angle))))
    if center_height > 0:
        profile.extend((radius, radius + center_height * index / height_segments)
                       for index in range(1, height_segments + 1))
    for index in range(1, cap_segments):
        angle = math.pi / 2 * index / cap_segments
        profile.append((radius * math.cos(angle), radius + center_height + radius * math.sin(angle)))
    profile.append((0.0, total_height))

    rows = []
    for r, z in profile:
        count = sides if r else 1
        start = len(mesh.verts) // 3
        rows.append(range(start, start + count))
        for column in range(count):
            angle = math.tau * column / sides
            mesh.verts.extend((r * math.cos(angle), r * math.sin(angle), direction * z))

    uv_coords, uv_faces = [], []
    for row, (lower, upper) in enumerate(zip(rows, rows[1:])):
        low_v, high_v = profile[row][1] / total_height, profile[row + 1][1] / total_height
        for column in range(sides):
            following = (column + 1) % sides
            u, next_u = column / sides, (column + 1) / sides
            if len(lower) == 1:
                face = [lower[0], upper[following], upper[column]]
                uv = [((u + next_u) / 2, low_v), (next_u, high_v), (u, high_v)]
            elif len(upper) == 1:
                face = [lower[column], lower[following], upper[0]]
                uv = [(u, low_v), (next_u, low_v), ((u + next_u) / 2, high_v)]
            else:
                face = [lower[column], lower[following], upper[following], upper[column]]
                uv = [(u, low_v), (next_u, low_v), (next_u, high_v), (u, high_v)]
            if direction < 0.0:
                face.reverse()
                uv.reverse()
            mesh.faces.append(face)
            mesh.smoothing.append(int(smooth))
            if build_uvs:
                start = len(uv_coords) // 3
                uv_faces.append(list(range(start, start + len(uv))))
                for u_coord, v_coord in uv:
                    uv_coords.extend((u_coord, v_coord, 0.0))
    if build_uvs:
        mesh.maps[1] = uv_coords, uv_faces
    if sliced:
        note("Primitive", "Capsule was rebuilt without its slice")
    return True


def build_tube(mesh, parameters, build_uvs):
    """Fill a Mesh3d; return False when the parameters are not usable."""
    if not {0, 1, 2} <= parameters.keys():
        return False
    inner, outer = sorted(abs(get_primitive_float(parameters, i)) for i in (0, 1))
    if outer == 0:
        return False
    signed_height = get_primitive_float(parameters, 2)
    height = abs(signed_height)
    # Indices of the saved ParamBlock2 records, not the SDK parameter IDs.
    sides = get_primitive_segments(parameters, 3, 24, minimum=3)
    cap_segments = get_primitive_segments(parameters, 4, 1)
    height_segments = get_primitive_segments(parameters, 5, 1)
    smooth = get_flag(parameters, 6, True)
    sliced = get_flag(parameters, 7, False)
    mapping = build_uvs and get_flag(parameters, 10, False)

    width = outer - inner
    if not height and not width:
        return False
    profile = []
    if height:
        profile.extend((outer, height * i / height_segments, True) for i in range(height_segments))
    if width:
        profile.extend((outer - width * i / cap_segments, height, False) for i in range(cap_segments))
        profile.append((inner, height, True))
    else:
        profile.append((outer, height, True))
    if height and width:
        if inner:
            profile.extend((inner, height * (1 - i / height_segments), True)
                           for i in range(1, height_segments))
        profile.extend((inner + width * i / cap_segments, 0.0, False) for i in range(cap_segments))
    circle = [(math.cos(math.tau * i / sides), math.sin(math.tau * i / sides)) for i in range(sides)]

    rings = []
    for radius, z, _wall in profile:
        count = sides if radius else 1
        start = len(mesh.verts) // 3
        rings.append(range(start, start + count))
        for x, y in circle[:count]:
            mesh.verts.extend((radius * x, radius * y, -z if signed_height < 0 else z))
    uv_coords, uv_faces = [], []
    closed = bool(height and width)
    for row in range(len(profile) if closed else len(profile) - 1):
        _radius, z, wall = profile[row]
        next_row = (row + 1) % len(profile)
        next_z = profile[next_row][1]
        lower, upper = rings[row], rings[next_row]
        if len(lower) == len(upper) == 1:
            continue
        for column in range(sides):
            following = (column + 1) % sides
            face = ([lower[0]] if len(lower) == 1 else [lower[column], lower[following]])
            face.extend([upper[0]] if len(upper) == 1 else [upper[following], upper[column]])
            uv = None
            if mapping and wall:
                u, next_u = column / sides, (column + 1) / sides
                v, next_v = (z / height, next_z / height) if height else (0.0, 0.0)
                uv = [(u, v), (next_u, v), (next_u, next_v), (u, next_v)][:len(face)]
            elif mapping:
                uv = [(0.5 + mesh.verts[3 * i] / (2 * outer),
                       0.5 + mesh.verts[3 * i + 1] / (2 * outer)) for i in face]
            if signed_height < 0:
                face.reverse()
                if uv is not None:
                    uv.reverse()
            mesh.faces.append(face)
            mesh.smoothing.append(int(smooth and wall))
            if uv is not None:
                start = len(uv_coords) // 3
                uv_faces.append(list(range(start, start + len(uv))))
                for u, v in uv:
                    uv_coords.extend((u, v, 0.0))
    if mapping:
        mesh.maps[1] = uv_coords, uv_faces
    if sliced:
        note("Primitive", "Tube was rebuilt without its slice")
    return True


# ChamferBox and ChamferCyl -----------------------------------------------
#
# Both are built from the top down as rings joined row by row, the way MAX
# numbers their vertices and faces: a ChamferBox's top grid, its fillet and
# side rings, then its bottom grid; a ChamferCyl's top center, its cap,
# fillet and side rings, then its bottom center. Corner arcs and cap centers
# collapse onto one vertex, which turns the faces that meet them into
# triangle fans.

class _WeldedMesh:
    """Vertices merged by exact position, faces without repeated corners."""

    def __init__(self):
        self.points = []
        self.index = {}
        self.faces = []

    def vertex(self, x, y, z):
        key = (x, y, z)
        found = self.index.get(key)
        if found is None:
            found = self.index[key] = len(self.points)
            self.points.append(key)
        return found

    def face(self, corners, smoothing, uvs):
        # A corner that repeats its predecessor collapses; the rest keep MAX's order.
        keep = [i for i in range(len(corners)) if i == 0 or corners[i] != corners[i - 1]]
        if len(keep) > 1 and corners[keep[-1]] == corners[keep[0]]:
            keep.pop()
        corners = [corners[i] for i in keep]
        if len(corners) < 3 or len(set(corners)) != len(corners):
            return
        self.faces.append((corners, smoothing, [uvs[i] for i in keep] if uvs else None))

    def bridge(self, upper, lower, smoothing, uv=None):
        """Join two rings of equal length; ``uv(column, is_lower)`` maps a corner."""
        count = len(upper)
        for column in range(count):
            following = (column + 1) % count
            corners = [upper[column], lower[column], lower[following], upper[following]]
            uvs = None
            if uv is not None:
                uvs = [uv(corners[0], column, False), uv(corners[1], column, True),
                       uv(corners[2], column + 1, True), uv(corners[3], column + 1, False)]
            self.face(corners, smoothing, uvs)

    def fill(self, mesh, flip, mapping):
        """Copy into a Mesh3d; ``flip`` mirrors z for a negative height."""
        for x, y, z in self.points:
            mesh.verts.extend((x, y, -z if flip else z))
        uv_coords, uv_faces = [], []
        for corners, smoothing, uvs in self.faces:
            if flip:
                corners = corners[::-1]
                uvs = uvs[::-1] if uvs else uvs
            mesh.faces.append(corners)
            mesh.smoothing.append(smoothing)
            if mapping:
                start = len(uv_coords) // 3
                uv_faces.append(list(range(start, start + len(uvs))))
                for u, v in uvs:
                    uv_coords.extend((u, v, 0.0))
        if mapping:
            mesh.maps[1] = uv_coords, uv_faces


def _quarter(step, steps):
    """Cosine and sine of step / steps of a quarter turn, exact at both ends."""
    if step == 0:
        return 1.0, 0.0
    if step == steps:
        return 0.0, 1.0
    angle = math.pi / 2 * step / steps
    return math.cos(angle), math.sin(angle)


def _cut(start, end, step, steps):
    """The point step / steps of the way from start to end, exact at both ends."""
    if step == 0:
        return start
    if step == steps:
        return end
    return start + (end - start) * step / steps


def _box_ring_layout(xs, ys, fillet_segments):
    """(x, y, direction x, direction y) of one rounded-rectangle ring.

    ``xs`` and ``ys`` are the flat grid's coordinates in increasing order.
    The ring runs counter-clockwise from above, starting on the corner at
    (-x, +y) where its arc leaves the +y side; each corner arc has
    fillet_segments + 1 points and each side its interior grid points.
    """
    layout = []
    # Corner (x, y, direction the arc starts in), then the side after it.
    corners = ((xs[0], ys[-1], 0.0, 1.0), (xs[0], ys[0], -1.0, 0.0),
               (xs[-1], ys[0], 0.0, -1.0), (xs[-1], ys[-1], 1.0, 0.0))
    for x, y, start_x, start_y in corners:
        for step in range(fillet_segments + 1):
            c, s = _quarter(step, fillet_segments)
            layout.append((x, y, start_x * c - start_y * s, start_y * c + start_x * s))
        # The arc ends facing the side, which runs on to the next corner.
        normal_x, normal_y = -start_y, start_x
        if normal_x:
            side = ys[-2:0:-1] if normal_x < 0 else ys[1:-1]
            layout.extend((x, side_y, normal_x, 0.0) for side_y in side)
        else:
            side = xs[1:-1] if normal_y < 0 else xs[-2:0:-1]
            layout.extend((side_x, y, 0.0, normal_y) for side_x in side)
    return layout


def build_chamfer_box(mesh, parameters, build_uvs):
    """Fill a Mesh3d; return False when the parameters are not usable."""
    # ParamBlock: length, width, height, fillet, length/width/height
    # segments, fillet segments, smooth, generate mapping coordinates.
    if not {0, 1, 2, 3} <= parameters.keys():
        return False
    length = abs(get_primitive_float(parameters, 0))
    width = abs(get_primitive_float(parameters, 1))
    signed_height = get_primitive_float(parameters, 2)
    height = abs(signed_height)
    if not (length and width and height):
        return False
    fillet = min(max(0.0, get_primitive_float(parameters, 3)), length / 2, width / 2, height / 2)
    y_segments = get_primitive_segments(parameters, 4, 1)
    x_segments = get_primitive_segments(parameters, 5, 1)
    height_segments = get_primitive_segments(parameters, 6, 1)
    fillet_segments = get_primitive_segments(parameters, 7, 3)
    smooth = get_flag(parameters, 8, True)
    mapping = build_uvs and get_flag(parameters, 9, True)

    half_x, half_y = width / 2 - fillet, length / 2 - fillet
    upper_z, lower_z = height - fillet, fillet
    top_z = upper_z + fillet
    xs = [_cut(-half_x, half_x, i, x_segments) for i in range(x_segments + 1)]
    ys = [_cut(-half_y, half_y, i, y_segments) for i in range(y_segments + 1)]
    layout = _box_ring_layout(xs, ys, fillet_segments)
    welded = _WeldedMesh()

    def grid(z, top):
        # The top grid runs from +y down and -x across, the bottom one from -y up and +x across.
        return [[welded.vertex(x, y, z) for x in (xs if top else xs[::-1])] for y in (ys[::-1] if top else ys)]

    def ring(offset, z):
        return [welded.vertex(x + offset * dx, y + offset * dy, z) for x, y, dx, dy in layout]

    # (offset from the inner box, z) of every ring below the top grid.
    upper = [(fillet * _quarter(k, fillet_segments)[1], upper_z + fillet * _quarter(k, fillet_segments)[0])
             for k in range(1, fillet_segments + 1)]
    band = [(fillet, _cut(upper_z, lower_z, row, height_segments)) for row in range(1, height_segments + 1)]
    lower = [(fillet * _quarter(k, fillet_segments)[1], lower_z - fillet * _quarter(k, fillet_segments)[0])
             for k in range(fillet_segments - 1, 0, -1)]
    top = grid(top_z, True)
    rings = [ring(offset, z) for offset, z in upper + band + lower]
    bottom = grid(lower_z - fillet, False)
    # The grids' borders, walked like a ring, close the fillets.
    rings.insert(0, ring(0.0, top_z))
    rings.append(ring(0.0, lower_z - fillet))

    # A single fillet segment is a flat chamfer; it gets its own smoothing group.
    flat, rounded = (1, 1 if fillet_segments > 1 else 2) if smooth else (0, 0)
    size_x, size_y = 2 * (half_x + fillet), 2 * (half_y + fillet)

    def planar(index, flip_v):
        x, y, _z = welded.points[index]
        u, v = (x + size_x / 2) / size_x, (y + size_y / 2) / size_y
        return u, 1.0 - v if flip_v else v

    # Around the sides, u follows the ring's chord length. MAX divides it by
    # the perimeter plus four fillet radii, then closes the seam at u = 1.
    equator = rings[fillet_segments]
    chords = [math.dist(welded.points[a][:2], welded.points[b][:2])
              for a, b in zip(equator, equator[1:] + equator[:1])]
    perimeter = sum(chords) + 4 * fillet
    around = [0.0]
    for chord in chords[:-1]:
        around.append(around[-1] + chord / perimeter)
    around.append(1.0)

    def faces_between(row, upper_ring, lower_ring):
        if not mapping:
            uv = None
        elif row < fillet_segments:
            def uv(index, _column, _is_lower):
                return planar(index, False)
        elif row < fillet_segments + height_segments:
            band_row = row - fillet_segments

            def uv(_index, column, is_lower):
                return around[column], 1.0 - (band_row + is_lower) / height_segments
        else:
            def uv(index, _column, _is_lower):
                return planar(index, True)
        in_band = fillet_segments <= row < fillet_segments + height_segments
        welded.bridge(upper_ring, lower_ring, flat if in_band else rounded, uv)

    def grid_faces(rows, flip_v):
        for row in range(y_segments):
            for column in range(x_segments):
                if flip_v:
                    corners = [rows[row + 1][column], rows[row][column],
                               rows[row][column + 1], rows[row + 1][column + 1]]
                else:
                    corners = [rows[row][column], rows[row + 1][column],
                               rows[row + 1][column + 1], rows[row][column + 1]]
                welded.face(corners, flat, [planar(i, flip_v) for i in corners] if mapping else None)

    grid_faces(top, False)
    for row, (upper_ring, lower_ring) in enumerate(zip(rings, rings[1:])):
        faces_between(row, upper_ring, lower_ring)
    grid_faces(bottom, True)
    welded.fill(mesh, signed_height < 0, mapping)
    return True


def build_chamfer_cylinder(mesh, parameters, build_uvs):
    """Fill a Mesh3d; return False when the parameters are not usable."""
    # ParamBlock: radius, height, fillet, height segments, fillet segments,
    # sides, cap segments, smooth, slice on, slice from, slice to,
    # generate mapping coordinates.
    if not {0, 1, 2} <= parameters.keys():
        return False
    radius = abs(get_primitive_float(parameters, 0))
    signed_height = get_primitive_float(parameters, 1)
    height = abs(signed_height)
    if not (radius and height):
        return False
    fillet = min(max(0.0, get_primitive_float(parameters, 2)), radius, height / 2)
    height_segments = get_primitive_segments(parameters, 3, 1)
    fillet_segments = get_primitive_segments(parameters, 4, 1)
    sides = get_primitive_segments(parameters, 5, 12, minimum=3)
    cap_segments = get_primitive_segments(parameters, 6, 1)
    smooth = get_flag(parameters, 7, True)
    sliced = get_flag(parameters, 8, False)
    mapping = build_uvs and get_flag(parameters, 11, True)

    inner = radius - fillet
    # Profile rows from the top center to the bottom center: (radius, z).
    profile = [(_cut(0.0, inner, i, cap_segments), height) for i in range(cap_segments + 1)]
    profile.extend((inner + fillet * _quarter(k, fillet_segments)[1],
                    height - fillet + fillet * _quarter(k, fillet_segments)[0])
                   for k in range(1, fillet_segments + 1))
    profile.extend((radius, _cut(height - fillet, fillet, i, height_segments))
                   for i in range(1, height_segments + 1))
    profile.extend((inner + fillet * _quarter(k, fillet_segments)[1],
                    fillet - fillet * _quarter(k, fillet_segments)[0])
                   for k in range(fillet_segments - 1, -1, -1))
    profile.extend((_cut(0.0, inner, i, cap_segments), 0.0) for i in range(cap_segments - 1, -1, -1))

    circle = [(math.cos(math.tau * i / sides), math.sin(math.tau * i / sides)) for i in range(sides)]
    welded = _WeldedMesh()
    rings = [[welded.vertex(r * x, r * y, z) for x, y in circle] for r, z in profile]

    # Caps, fillets and sides: one smoothing group, or three when a single
    # fillet segment makes the fillet a flat chamfer.
    cap_group, fillet_group, side_group = ((4, 4, 4) if fillet_segments > 1 else (4, 8, 16)) if smooth else (0, 0, 0)
    top_equator = cap_segments + fillet_segments
    bottom_equator = top_equator + height_segments

    def planar(index, _column, _is_lower):
        x, y, _z = welded.points[index]
        return 0.5 + x / (2 * radius), 0.5 + y / (2 * radius)

    for row, (upper_ring, lower_ring) in enumerate(zip(rings, rings[1:])):
        uv = planar if mapping else None
        if row < cap_segments or row >= bottom_equator + fillet_segments:
            group = cap_group
        elif top_equator <= row < bottom_equator:
            group = side_group
            if mapping:
                band_row = row - top_equator

                def uv(_index, column, is_lower, band_row=band_row):
                    return column / sides, 1.0 - (band_row + is_lower) / height_segments
        else:
            group = fillet_group
        welded.bridge(upper_ring, lower_ring, group, uv)
    welded.fill(mesh, signed_height < 0, mapping)
    if sliced:
        note("Primitive", "ChamferCyl was rebuilt without its slice")
    return True
