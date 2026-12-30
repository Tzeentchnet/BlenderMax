# SPDX-FileCopyrightText: 2026 BlenderMax contributors
#
# SPDX-License-Identifier: GPL-3.0-or-later

"""Object-space modifiers reproduced from their saved parameters.

XForm, Material, Normal, Smooth and Symmetry are baked into the mesh data;
TurboSmooth, MeshSmooth, an Editable Poly's own NURMS subdivision and Shell
become Blender Subdivision Surface and Solidify modifiers, which keep the base
mesh editable. Decoders are pure so they can be tested without a scene; the
``apply_*`` functions take Blender meshes.
"""

import math
import struct

import bmesh
import bpy
import mathutils
import numpy as np

MATERIAL = 0x000F8612
SMOOTH = 0x000F8613
NORMAL = 0x000F8614
XFORM = 0x25215824
SYMMETRY = 0x0BE41A6E2D7E702B
TURBOSMOOTH = 0x491D29A70D727B3E
SHELL = 0x6D84E8D03B9B1A16
MESHSMOOTH = 0x00007F9E00000032
MIRROR = 0x511BBE75EF92AA7C
MESH_SELECT = 0x73D8FF93
STL_CHECK = 0x2FB417A142CF5F9D

BAKED = {MATERIAL, SMOOTH, NORMAL, XFORM, SYMMETRY, MIRROR}
LIVE = {TURBOSMOOTH, MESHSMOOTH, SHELL}
NURMS = 'NURMS'  # an Editable Poly setting, not a modifier class

# Subdivision levels above these are capped: each level quadruples the faces.
MAX_VIEWPORT_LEVELS = 3
MAX_RENDER_LEVELS = 5


def _int(raw):
    return struct.unpack('<i', raw)[0] if raw is not None and len(raw) == 4 else None


def _float(raw):
    if raw is None or len(raw) != 4:
        return None
    value = struct.unpack('<f', raw)[0]
    return value if math.isfinite(value) else None


# ParamBlock2 value types stored as 4-byte floats: float, angle, percent
# fraction, world unit, color channel. The other 4-byte types are integers.
_FLOAT_TYPES = {0, 5, 6, 7, 11}


def paramblock2_values(block):
    """{parameter ID: int or float} from a ParamBlock2's 4-byte records."""
    values = {}
    for record in getattr(block, 'children', ()) or ():
        raw = record.data
        if not isinstance(raw, bytes) or (record.types, len(raw)) not in {(0x000A, 15), (0x000E, 19), (0x100E, 19)}:
            continue
        index, kind = struct.unpack_from('<HI', raw)
        if kind in _FLOAT_TYPES:
            value = _float(raw[-4:])
            if value is not None:
                values[index] = value
        else:
            values[index] = _int(raw[-4:])
    return values


# Decoders ----------------------------------------------------------------

def material_id(values):
    """0-based material ID from a Material modifier's legacy ParamBlock."""
    value = values.get(0)
    if not isinstance(value, int) or not 1 <= value <= 0xFFFF:
        return None
    return value - 1


def normal_settings(values):
    """(unify, flip) from a Normal modifier's legacy ParamBlock."""
    unify, flip = values.get(0, 0), values.get(1, 0)
    if not isinstance(unify, int) or not isinstance(flip, int):
        return None
    return bool(unify), bool(flip)


def smooth_settings(values):
    """(auto smooth, threshold in radians, smoothing bits) from a Smooth modifier."""
    auto, threshold, bits = values.get(0, 0), values.get(1, math.radians(30.0)), values.get(2, 0)
    if not isinstance(auto, int) or not isinstance(bits, int) or not isinstance(threshold, float):
        return None
    if not math.isfinite(threshold):
        return None
    return bool(auto), min(max(threshold, 0.0), math.pi), bits & 0xFFFFFFFF


def symmetry_settings(params):
    """Symmetry ParamBlock2: axis 0, slice 1, weld 2, threshold 3, flip 4."""
    axis = _int(params.get(0, b'\0\0\0\0'))
    threshold = _float(params.get(3, struct.pack('<f', 0.1)))
    if axis not in (0, 1, 2) or threshold is None or threshold < 0.0:
        return None
    return {
        'axis': axis,
        'slice': bool(_int(params.get(1, b'\1\0\0\0'))),
        'weld': bool(_int(params.get(2, b'\1\0\0\0'))),
        'threshold': threshold,
        'flip': bool(_int(params.get(4, b'\0\0\0\0'))),
    }


def mirror_settings(values):
    """Decode Mirror's parameter block, or None. Axes 3-5 are plane pairs (XY, YZ, ZX)."""
    axis, copy, offset = values.get(0), values.get(1), values.get(2)
    if axis not in (0, 1, 2) or not isinstance(offset, (int, float)) or not np.isfinite(offset):
        return None
    return {'axis': axis, 'copy': bool(copy), 'offset': float(offset)}


def mirror_matrix(frame, settings):
    """Object-space matrix of a Mirror: a reflection, then a shift along its axis."""
    reflect = np.eye(4)
    reflect[settings['axis'], settings['axis']] = -1.0
    reflect[settings['axis'], 3] = settings['offset']
    return np.linalg.inv(frame) @ reflect @ frame


def stl_check_is_off(values):
    """Whether STL-Check leaves the mesh and its selection alone.

    Values 3 and 4 are its check boxes (Change Mat-ID and Check, order
    unknown); only with one of them on can it select or mark faces.
    """
    return values is not None and not values.get(3) and not values.get(4)


def turbosmooth_settings(params):
    """TurboSmooth ParamBlock2: iterations 0, use render iterations 1,
    render iterations 2, smooth result 4, separate by materials 5 and by
    smoothing groups 6."""
    iterations = _int(params.get(0, b'\1\0\0\0'))
    render = _int(params.get(2, b'\0\0\0\0'))
    if iterations is None or render is None or not 0 <= iterations <= 10 or not 0 <= render <= 10:
        return None
    return {
        'iterations': iterations,
        'render_iterations': render if _int(params.get(1, b'\0\0\0\0')) else iterations,
        'smooth_result': bool(_int(params.get(4, b'\1\0\0\0'))),
        'separate_materials': bool(_int(params.get(5, b'\0\0\0\0'))),
        'separate_smoothing': bool(_int(params.get(6, b'\0\0\0\0'))),
    }


# MeshSmooth subdivision method 2; the bake scenes' high-poly meshes use it.
MESHSMOOTH_NURMS = 2


def meshsmooth_settings(params):
    """MeshSmooth ParamBlock2: iterations 4, smoothness 2, subdivision method 9.

    Operate On 3 is 0 for triangles and 1 for polygons, the default. Render
    iterations 14 count when their switch 13 is on. Observed on 543
    Archmodels and 49 Halo modifiers, not on synthetic scenes. Smooth Result
    and the separation switches differ from their defaults in none of them,
    so the defaults (on, off) are assumed.
    """
    iterations = _int(params.get(4, struct.pack('<i', 1)))
    render = _int(params.get(14, b'\0\0\0\0')) if _int(params.get(13, b'\0\0\0\0')) else iterations
    if iterations is None or render is None or not 0 <= iterations <= 10 or not 0 <= render <= 10:
        return None
    smoothness = _float(params.get(2, struct.pack('<f', 1.0)))
    return {
        'iterations': iterations,
        'render_iterations': render,
        'smooth_result': True,
        'method': _int(params.get(9, struct.pack('<i', MESHSMOOTH_NURMS))),
        'smoothness': 1.0 if smoothness is None else smoothness,
        'polygons': _int(params.get(3, b'\1\0\0\0')) != 0,
    }


def nurms_settings(values):
    """Use NURMS Subdivision from an Editable Poly's ParamBlock2 values.

    Use NURMS 23, iterations 25, render iterations 27 and their switch 29,
    separate by smoothing groups 31 and by materials 32. Smooth Result (24)
    is not saved in the files seen, so its default (on) is assumed. Returns
    None when the mesh is not subdivided.
    """
    iterations, render = values.get(25, 1), values.get(27, 0)
    if not values.get(23) or not 0 <= iterations <= 10 or not 0 <= render <= 10:
        return None
    if not values.get(29):
        render = iterations
    if not iterations and not render:
        return None
    return {
        'iterations': iterations,
        'render_iterations': render,
        'separate_smoothing': bool(values.get(31)),
        'separate_materials': bool(values.get(32)),
    }


def shell_settings(params):
    """Shell ParamBlock2: inner amount 0 and outer amount 1."""
    inner, outer = _float(params.get(0, b'\0\0\0\0')), _float(params.get(1, b'\0\0\0\0'))
    if inner is None or outer is None or inner < 0.0 or outer < 0.0:
        return None
    return {'inner': inner, 'outer': outer}


def xform_matrix(gizmo, center, context):
    """Column-vector object-space matrix of an XForm modifier.

    The gizmo transform acts in modifier-context space: object -> context,
    gizmo, context -> object. A moved gizmo center is not supported.
    """
    if center is not None and any(abs(value) > 1e-6 for value in center):
        return None
    context = np.asarray(context, dtype=np.float64)
    matrix = np.linalg.inv(context) @ np.asarray(gizmo, dtype=np.float64) @ context
    return matrix if np.isfinite(matrix).all() and abs(np.linalg.det(matrix[:3, :3])) > 1e-12 else None


def symmetry_frame(gizmo, context):
    """Object -> mirror-gizmo space matrix, or None when it is singular."""
    frame = np.linalg.inv(np.asarray(gizmo, dtype=np.float64)) @ np.asarray(context, dtype=np.float64)
    if not np.isfinite(frame).all() or abs(np.linalg.det(frame[:3, :3])) < 1e-12:
        return None
    return frame


def symmetry_plane(frame, settings):
    """Object-space matrix of a mirror plane: X axis its normal, on the kept side.

    ``frame`` maps object space to mirror-gizmo space (see symmetry_frame).
    The origin is the point of the plane nearest the object's, and the other
    axes are arbitrary. Returns None for a degenerate gizmo.
    """
    row = np.asarray(frame, dtype=np.float64)[settings['axis']]
    length = float(np.linalg.norm(row[:3]))
    if length < 1e-12:
        return None
    normal = mathutils.Vector((row[:3] / length).tolist())
    point = normal * (-float(row[3]) / length)
    if settings['flip']:
        normal.negate()
    matrix = normal.to_track_quat('X', 'Z').to_matrix().to_4x4()
    matrix.translation = point
    return matrix


# Baked modifiers ----------------------------------------------------------

def apply_xform(mesh, matrix):
    mesh.transform(mathutils.Matrix(matrix.tolist()))
    mesh.update()


def apply_material(mesh, indices):
    """Assign remapped material slot ``indices`` (one per polygon)."""
    indices = np.asarray(indices, dtype=np.int32)
    if len(indices) != len(mesh.polygons):
        return False
    mesh.polygons.foreach_set("material_index", indices)
    return True


def _ensure_edges(mesh):
    """BMesh cannot read polygons whose edges were never calculated."""
    if len(mesh.polygons) and not len(mesh.edges):
        mesh.update(calc_edges=True)


def apply_normal(mesh, unify, flip):
    if unify:
        _ensure_edges(mesh)
        bm = bmesh.new()
        bm.from_mesh(mesh)
        bmesh.ops.recalc_face_normals(bm, faces=bm.faces[:])
        bm.to_mesh(mesh)
        bm.free()
    if flip:
        mesh.flip_normals()
    mesh.update()


def apply_smooth(mesh, auto, threshold, bits, apply_smoothing_groups):
    """Rewrite smoothing: by angle when ``auto``, else every face gets ``bits``."""
    if auto:
        mesh.shade_smooth()
        mesh.set_sharp_from_angle(angle=threshold)
        groups = mesh.attributes.get("max_smoothing_group")
        if groups is not None:
            mesh.attributes.remove(groups)
    else:
        apply_smoothing_groups(mesh, np.full(len(mesh.polygons), bits, dtype=np.uint32))
    mesh.update()


def apply_symmetry(mesh, frame, settings):
    """Slice the mesh at the mirror plane, mirror the kept half and weld the seam.

    ``frame`` maps object space to mirror-gizmo space, where the plane is
    ``axis == 0``. Without flip the positive side is kept.

    Faces come out in MAX's order, as Edit Poly face selections above a
    Symmetry show it: the kept faces in their input order, except that a
    sliced face whose first corner was cut away moves after all the others,
    then the mirrored copies in the same order. Vertices follow the same
    pattern (kept, slice points, mirrored copies), but which vertex of a
    welded pair MAX keeps is not known, nor the order of slice points.

    Returns None when not applied, else (face order known, vertex order known).
    """
    axis = settings['axis']
    row = frame[axis, :3]
    length = float(np.linalg.norm(row))
    if length < 1e-12:
        return None
    normal = mathutils.Vector((row / length).tolist())
    point = normal * (-float(frame[axis, 3]) / length)
    keep = -1.0 if settings['flip'] else 1.0
    # The weld threshold is measured in the gizmo's units along its axis.
    threshold = settings['threshold'] / length

    def distance(co):
        return (co - point).dot(normal)

    _ensure_edges(mesh)
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        extent = max((max(abs(value) for value in vert.co) for vert in bm.verts), default=1.0)
        epsilon = 1e-6 * max(extent, 1.0)
        vertex_key = bm.verts.layers.int.new("max_symmetry_order")
        face_key = bm.faces.layers.int.new("max_symmetry_order")
        vertex_count, face_count = len(bm.verts), len(bm.faces)
        side = {}
        for index, vert in enumerate(bm.verts):
            vert[vertex_key] = index
            offset = distance(vert.co) * keep
            side[vert] = 1 if offset > epsilon else (-1 if offset < -epsilon else 0)
        faces_ordered = vertices_ordered = True
        for index, face in enumerate(bm.faces):
            signs = [side[loop.vert] for loop in face.loops]
            face[face_key] = index
            if settings['slice'] and 1 in signs and -1 in signs:
                vertices_ordered = False  # slice points: their order is not known
                if signs[0] < 0:
                    face[face_key] = face_count + index
                elif signs[0] == 0:
                    faces_ordered = False
            elif settings['slice'] and not any(signs):
                faces_ordered = False  # a face in the plane: kept or not is unknown
        if settings['slice']:
            on_plane = {vert for vert, sign in side.items() if sign == 0}
            cut = bmesh.ops.bisect_plane(
                bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:], dist=epsilon,
                plane_co=point, plane_no=normal * keep, clear_inner=True,
            )
            # New slice points interpolate their neighbours' keys; put them after the kept vertices.
            for item in cut['geom_cut']:
                if isinstance(item, bmesh.types.BMVert) and item.is_valid and item not in on_plane:
                    item[vertex_key] = vertex_count + item[vertex_key]
            pieces = [face[face_key] for face in bm.faces]
            if len(pieces) != len(set(pieces)):
                faces_ordered = False  # a face sliced into several kept pieces
        if settings['weld']:
            for vert in bm.verts:
                offset = distance(vert.co)
                if abs(offset) <= max(threshold, epsilon):
                    vert.co -= normal * offset
        reflection = mathutils.Matrix.Identity(4) - 2.0 * mathutils.Matrix((
            (normal.x * normal.x, normal.x * normal.y, normal.x * normal.z, 0.0),
            (normal.y * normal.x, normal.y * normal.y, normal.y * normal.z, 0.0),
            (normal.z * normal.x, normal.z * normal.y, normal.z * normal.z, 0.0),
            (0.0, 0.0, 0.0, 0.0),
        ))
        reflection = mathutils.Matrix.Translation(point) @ reflection @ mathutils.Matrix.Translation(-point)
        duplicate = bmesh.ops.duplicate(bm, geom=bm.verts[:] + bm.edges[:] + bm.faces[:])
        verts = [item for item in duplicate['geom'] if isinstance(item, bmesh.types.BMVert)]
        faces = [item for item in duplicate['geom'] if isinstance(item, bmesh.types.BMFace)]
        for vert in verts:
            vert[vertex_key] += 2 * vertex_count
        for face in faces:
            face[face_key] += 2 * face_count
        bmesh.ops.transform(bm, matrix=reflection, verts=verts)
        bmesh.ops.reverse_faces(bm, faces=faces)
        if settings['weld']:
            on_plane = [vert for vert in bm.verts if abs(distance(vert.co)) <= 2.0 * epsilon]
            if on_plane:
                vertices_ordered = False  # MAX keeps either vertex of a welded pair
                bmesh.ops.remove_doubles(bm, verts=on_plane, dist=4.0 * epsilon)
        bm.verts.sort(key=lambda vert: vert[vertex_key])
        bm.faces.sort(key=lambda face: face[face_key])
        bm.verts.layers.int.remove(vertex_key)
        bm.faces.layers.int.remove(face_key)
        bm.to_mesh(mesh)
    finally:
        bm.free()
    mesh.update()
    return faces_ordered, vertices_ordered


def _next_loops(mesh):
    """For each face corner, the loop of the next corner of its face."""
    starts = np.empty(len(mesh.polygons), dtype=np.int64)
    totals = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("loop_start", starts)
    mesh.polygons.foreach_get("loop_total", totals)
    following = np.arange(1, len(mesh.loops) + 1, dtype=np.int64)
    following[starts + totals - 1] = starts
    return following


def _loop_edges(mesh):
    edges = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("edge_index", edges)
    return edges


def _set_creases(mesh, creases):
    attribute = mesh.attributes.get("crease_edge")
    if attribute is None:
        attribute = mesh.attributes.new("crease_edge", 'FLOAT', 'EDGE')
    attribute.data.foreach_set("value", creases)


def separates(settings):
    return bool(settings.get('separate_smoothing') or settings.get('separate_materials'))


def separate_faces(mesh, settings):
    """Separate by Smoothing Groups / Materials; returns the edges separated.

    MAX smooths each side of an edge on its own when its faces share no
    smoothing group, or have different materials. A full crease does the same.
    It must run before Smooth Result replaces the smoothing groups.
    """
    if not separates(settings) or not len(mesh.polygons):
        return np.empty(0, dtype=np.int64)
    count = len(mesh.polygons)
    totals = np.empty(count, dtype=np.int64)
    mesh.polygons.foreach_get("loop_total", totals)
    faces = np.repeat(np.arange(count), totals)
    edges = _loop_edges(mesh)
    order = np.argsort(edges, kind='stable')
    faces, edges = faces[order], edges[order]
    pairs = np.flatnonzero(edges[1:] == edges[:-1])
    first, second = faces[pairs], faces[pairs + 1]
    apart = np.zeros(len(pairs), dtype=bool)
    if settings.get('separate_smoothing'):
        groups = np.zeros(count, dtype=np.int32)
        attribute = mesh.attributes.get("max_smoothing_group")
        if attribute is not None:
            attribute.data.foreach_get("value", groups)
        apart |= (groups[first] & groups[second]) == 0
    if settings.get('separate_materials'):
        materials = np.empty(count, dtype=np.int32)
        mesh.polygons.foreach_get("material_index", materials)
        apart |= materials[first] != materials[second]
    separated = np.unique(edges[pairs[apart]])
    if len(separated):
        creases = np.zeros(len(mesh.edges), dtype=np.float32)
        existing = mesh.attributes.get("crease_edge")
        if existing is not None:
            existing.data.foreach_get("value", creases)
        creases[separated] = 1.0
        _set_creases(mesh, creases)
    return separated


def copy_creases(mesh, new, corner_loops):
    """Carry edge creases to a rebuilt mesh whose corners came from ``corner_loops``.

    Edges both fully creased and sharp, as separate_faces leaves them, stay sharp.
    """
    attribute = mesh.attributes.get("crease_edge")
    if attribute is None or not len(new.loops):
        return
    old = np.empty(len(mesh.edges), dtype=np.float32)
    attribute.data.foreach_get("value", old)
    # A side of a new face is an old side when both its corners were neighbours
    # there, in either direction (a mirrored face runs the other way).
    old_next, following = _next_loops(mesh), corner_loops[_next_loops(new)]
    kept = old_next[corner_loops] == following
    flipped = (old_next[following] == corner_loops) & ~kept
    sides = np.where(flipped, following, corner_loops)
    kept = (kept | flipped) & (corner_loops >= 0) & (following >= 0)
    sources, targets = _loop_edges(mesh)[sides[kept]], _loop_edges(new)[kept]
    creases = np.zeros(len(new.edges), dtype=np.float32)
    np.maximum.at(creases, targets, old[sources])
    _set_creases(new, creases)
    sharp = np.empty(len(mesh.edges), dtype=bool)
    mesh.edges.foreach_get("use_edge_sharp", sharp)
    set_sharp(new, targets[sharp[sources] & (old[sources] == 1.0)])


# Live modifiers -----------------------------------------------------------

def add_turbosmooth(obj, settings, label="TurboSmooth"):
    """Subdivision Surface modifier; returns notes for settings left out."""
    notes = []
    levels = settings['iterations']
    render = settings['render_iterations']
    modifier = obj.modifiers.new(name="MAX " + label, type='SUBSURF')
    modifier.levels = min(levels, MAX_VIEWPORT_LEVELS)
    modifier.render_levels = min(render, MAX_RENDER_LEVELS)
    modifier.use_creases = separates(settings)  # see separate_faces
    if levels > MAX_VIEWPORT_LEVELS or render > MAX_RENDER_LEVELS:
        notes.append("%s iterations capped at %d viewport / %d render"
                     % (label, MAX_VIEWPORT_LEVELS, MAX_RENDER_LEVELS))
    return notes


def add_meshsmooth(obj, settings):
    notes = add_turbosmooth(obj, settings, "MeshSmooth")
    if settings['method'] != MESHSMOOTH_NURMS:
        notes.append("MeshSmooth subdivision method %s approximated by Catmull-Clark" % settings['method'])
    if settings['smoothness'] < 1.0:
        notes.append("MeshSmooth smoothness %.2f not reproduced; every vertex is smoothed"
                     % settings['smoothness'])
    return notes


def add_nurms(obj, settings):
    notes = add_turbosmooth(obj, settings, "NURMS")
    # MAX stops after the given iterations instead of moving to the limit surface.
    obj.modifiers[-1].use_limit_surface = False
    return notes


def merge_hidden_edges(mesh, hidden):
    """Join the faces of ``mesh`` across hidden edges; returns the faces removed.

    TurboSmooth and MeshSmooth subdivide an Editable Mesh's polygons, which
    are its triangles without the edges hidden in the viewport. ``hidden``
    holds the (first, second) vertices of each triangle side marked hidden;
    an edge goes when both its faces mark it and share a material. A group
    of triangles that is not one simple polygon is left alone.
    """
    hidden = {tuple(side) for side in np.asarray(hidden).reshape(-1, 2).tolist()}
    if not hidden:
        return 0
    bm = bmesh.new()
    try:
        bm.from_mesh(mesh)
        bm.faces.ensure_lookup_table()
        neighbours = {}
        for edge in bm.edges:
            if len(edge.link_loops) != 2:
                continue
            one, two = edge.link_loops
            if (one.face.material_index == two.face.material_index
                    and (one.vert.index, one.link_loop_next.vert.index) in hidden
                    and (two.vert.index, two.link_loop_next.vert.index) in hidden):
                neighbours.setdefault(one.face.index, []).append(two.face.index)
                neighbours.setdefault(two.face.index, []).append(one.face.index)
        groups = []
        seen = set()
        for start in neighbours:
            if start in seen:
                continue
            seen.add(start)
            group = [start]
            for face in group:
                for other in neighbours[face]:
                    if other not in seen:
                        seen.add(other)
                        group.append(other)
            joints = sum(len(neighbours[face]) for face in group) // 2
            corners = sum(len(bm.faces[face].verts) for face in group) - 2 * joints
            vertices = {vertex for face in group for vertex in bm.faces[face].verts}
            if joints == len(group) - 1 and len(vertices) == corners:
                groups.append([bm.faces[face] for face in group])
        removed = 0
        for group in groups:
            if bmesh.utils.face_join(group) is not None:
                removed += len(group) - 1
        if removed:
            bm.to_mesh(mesh)
    finally:
        bm.free()
    if removed:
        mesh.update()
    return removed


def set_sharp(mesh, edges):
    """Mark ``edges`` (indices) sharp in addition to those that already are."""
    if not len(edges):
        return
    sharp = np.empty(len(mesh.edges), dtype=bool)
    mesh.edges.foreach_get("use_edge_sharp", sharp)
    sharp[edges] = True
    mesh.edges.foreach_set("use_edge_sharp", sharp)


def smooth_result(mesh, apply_smoothing_groups, separated=()):
    """Smooth Result of TurboSmooth, MeshSmooth and NURMS: every face in group 1.

    The ``separated`` edges stay sharp: MAX smooths each side of them on its
    own, so a flat pane keeps flat shading.
    """
    apply_smoothing_groups(mesh, np.ones(len(mesh.polygons), dtype=np.uint32))
    set_sharp(mesh, separated)
    mesh.update()


def add_symmetry(obj, settings):
    """A Mirror modifier that cuts, mirrors and welds like a Symmetry."""
    modifier = obj.modifiers.new(name="MAX Symmetry", type='MIRROR')
    modifier.use_axis = (True, False, False)
    modifier.use_bisect_axis = (settings['slice'], False, False)
    modifier.use_mirror_merge = settings['weld']
    modifier.merge_threshold = settings['threshold']
    modifier.use_mirror_vertex_groups = False
    return []


def place_symmetry(obj, modifier, plane):
    """Move a Mirror modifier from the object's YZ plane to ``plane``.

    ``plane`` is an object-space matrix as symmetry_plane returns it. The
    object's own planes need nothing more; any other is carried by an empty
    parented to the object, which Blender mirrors about instead.
    """
    normal = plane.col[0].xyz.normalized()
    axis = max(range(3), key=lambda index: abs(normal[index]))
    size = max((max(abs(value) for value in corner) for corner in obj.bound_box), default=1.0)
    if abs(normal[axis]) > 1.0 - 1e-9 and abs(plane.translation[axis]) <= 1e-6 * max(size, 1.0):
        flags = [index == axis for index in range(3)]
        modifier.use_bisect_axis = [flag and modifier.use_bisect_axis[0] for flag in flags]
        modifier.use_bisect_flip_axis = [flag and normal[axis] < 0.0 for flag in flags]
        modifier.use_axis = flags
        return
    empty = bpy.data.objects.new("%s Symmetry" % obj.name, None)
    empty.empty_display_type = 'PLAIN_AXES'
    empty.empty_display_size = 0.1 * size
    empty.hide_render = True
    for collection in obj.users_collection:
        collection.objects.link(empty)
    empty.parent = obj
    empty.matrix_local = plane
    modifier.mirror_object = empty


def add_shell(obj, settings):
    modifier = obj.modifiers.new(name="MAX Shell", type='SOLIDIFY')
    thickness = settings['inner'] + settings['outer']
    modifier.thickness = thickness
    modifier.offset = (settings['outer'] - settings['inner']) / thickness if thickness else 0.0
    modifier.use_rim = True
    return []


def add_live(obj, spec):
    kind, settings = spec
    if kind == TURBOSMOOTH:
        return add_turbosmooth(obj, settings)
    if kind == MESHSMOOTH:
        return add_meshsmooth(obj, settings)
    if kind == NURMS:
        return add_nurms(obj, settings)
    if kind == SHELL:
        return add_shell(obj, settings)
    if kind == SYMMETRY:
        return add_symmetry(obj, settings)
    return []
