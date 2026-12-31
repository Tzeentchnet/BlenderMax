# SPDX-FileCopyrightText: 2023-2026 Sebastian Schrand
#                         2017-2022 Jens M. Plonka
#                         2005-2018 Philippe Lagadec
#
# SPDX-License-Identifier: GPL-3.0-or-later

# Import is based on using information from `olefile` IO source-code
# and the FreeCAD Autodesk 3DS Max importer ImportMAX.
#
# `olefile` (formerly OleFileIO_PL) is copyright Philippe Lagadec.
# (https://www.decalage.info)
#
# ImportMAX is copyright Jens M. Plonka.
# (https://www.github.com/jmplonka/Importer3D)

import io
import os
import re
import sys
import bpy
import math
import zlib
import array
import struct
import traceback
import mathutils
import numpy as np
from dataclasses import replace
from pathlib import Path, PureWindowsPath
from types import SimpleNamespace
from typing import NamedTuple
from bpy_extras.node_shader_utils import PrincipledBSDFWrapper

from .max_animation import (
    TICKS_PER_SECOND,
    EULER_ORDERS,
    ActionBuilder,
    euler_order,
    euler_quaternion,
    extract_transform_tracks,
    max_quaternion,
    max_scale_matrix,
    sample_transform,
    static_float_value,
)
from .max_materials import TextureResolver, clear_texture_cache
from .max_primitives import (
    CAPSULE,
    CHAMFER_BOX,
    CHAMFER_CYL,
    GEOSPHERE,
    TUBE,
    build_box,
    build_capsule,
    build_chamfer_box,
    build_chamfer_cylinder,
    build_geosphere,
    build_tube,
    get_primitive_parameters,
)
from . import max_report
from .max_report import note
from . import max_editpoly
from . import max_modifiers
from . import max_normals
from . import max_rig
from . import max_scene_objects
from . import max_spline_render
from . import max_splines
from . import max_sweep
from . import max_texmaps
from . import max_xref
from .max_scene_objects import (
    CAMERA_TYPES,
    PHOTOMETRIC_SHAPES,
    SHAPE_TYPES,
    STANDARD_LIGHTS,
    TEXT_PLUS,
)
from .max_uvwmap import (
    PB_MAPTYPE,
    SUPPORTED_MAP_TYPES,
    UVWMapSettings,
    map_corners,
    object_to_gizmo,
)


###################
# DATA STRUCTURES #
###################

MAGIC = b'\xD0\xCF\x11\xE0\xA1\xB1\x1A\xE1'

MIN_FILE_SIZE = 1536
UNKNOWN_SIZE = 0x7FFFFFFF
MAXFILE_SIZE = 0x7FFFFFFFFFFFFFFF
MAXREGSECT = 0xFFFFFFFA  # (-6) maximum SECT
DIFSECT = 0xFFFFFFFC  # (-4) denotes a DIFAT sector in a FAT
FATSECT = 0xFFFFFFFD  # (-3) denotes a FAT sector in a FAT
ENDOFCHAIN = 0xFFFFFFFE  # (-2) end of a virtual stream chain
FREESECT = 0xFFFFFFFF  # (-1) unallocated sector
MAX_STREAM = 2  # element is a stream object
ROOT_STORE = 5  # element is a root storage

TYP_REFS = {0x9, 0x1040, 0x2034, 0x2035}
TYP_SHORT = {0x103, 0x105, 0x99C, 0x2500, 0x3005}
TYP_LINK = {0x1020, 0x1030, 0x1050, 0x1080, 0x3002, 0x4003}
TYP_NAME = {0x340, 0x456, 0x962, 0x10A0, 0x1010, 0x1230, 0x4001}
TYP_ARRAY = {0x102, 0x96A, 0x96B, 0x96C, 0x9ED, 0x2501, 0x2503, 0x2504, 0x2505, 0x2511}
UNPACK_BOX_DATA = struct.Struct('<HIHHBff').unpack_from  # Index, int, 2short, byte, 2float
INVALID_NAME = re.compile('^[0-9].*')

MATRIX_POS = 0xFFEE238A118F7E02  # Position XYZ
MATRIX_ROT = 0x3A90416731381913  # Rotation Wire
MATRIX_SCL = 0xFEEE238B118F7C01  # Scale XYZ
BIPED_OBJ = 0x0000000000009125  # Biped Object
BIPED_ANIM = 0x78C6B2A6B147369  # Biped SubAnim
IK_CONTROL = 0x717F99A40E6F5815  # IK joint
IK_CHAIN_CONTROL = 0x008A4FD978724378  # IK chain goal
SPLINE_IK_CHAIN = 0x692D0DD721C71167  # Spline IK chain goal
LINK_CONSTRAINT = 0xAABE8601873FE764  # Link Constraint
LINEAR_POSITION = 0x2002
LINEAR_ROTATION = 0x2003
BIPED_CONTROLS = {0x9154, 0x9156}  # BipSlave and Vertical/Horizontal/Turn (Biped root)
EDIT_MESH = 0x00000000E44F10B3  # Editable Mesh
EDIT_POLY = 0x192F60981BF8338D  # Editable Poly
POLY_MESH = 0x000000005D21369A  # PolyMeshObject
CAMERA_TARGET = 0x0000000000001020  # Camera Target
NODE_GROUP_HEAD = 0x00000040  # node flag: heads a group
NODE_HIDDEN = 0x00100000  # node flag: hidden
LAYER_MTL = 0x8425554E65486584  # CoronaLayeredMtl
COPHY_MTL = 0x871517206912AB89  # CoronaPhysicalMtl
SURF_MTL = 0x62F74B4C7E73161F  # Standard Surface
SKIN_MTL = 0x44CFDE95bEC41C73  # CoronaSkinMtl
HAIR_MTL = 0xCA41F54622C05DD6  # CoronaHairMtl
SKIN_MODIFIER = 0x000156660095C723  # SDK SKIN_CLASSID, Class_ID(9815843, 87654)
PHYSIQUE_MODIFIER = 0x0000000000000100
EDIT_NORMALS_MODIFIER = 0x35CA1CDE4AA52AE3
UVW_MAP_MODIFIER = 0x00000000000F72B1
EDIT_MESH_MODIFIER = 0x0000000000000050
# Edit Spline keeps the edited BezierShape in its local data (ModApp 0x2512).
EDIT_SPLINE = 0x0000000000000060
# Edit Mesh mesh-delta chunks this decoder does not understand (vertex and
# face creation, map-channel edits). Their presence disables evaluation.
EDIT_MESH_UNSUPPORTED = {0x2770, 0x2771, 0x2772, 0x2775, 0x2776, 0x2781}
# Later Edit Mesh local data stores a MeshDelta (ModApp 0x2512 -> 0x4000)
# instead of the 0x2765 delta. Each table is a u32 count and that many
# records; names follow the MeshDelta class of the 3ds Max SDK.
MESH_DELTA_VERTEX_COUNT = 0x0100  # vnum
MESH_DELTA_FACE_COUNT = 0x0110  # fnum
MESH_DELTA_VERTEX_CREATE_OLD = 0x0120  # Point3, before creates and clones shared a table
MESH_DELTA_VERTEX_CREATE = 0x0130  # vClone: u32 original, Point3 (an offset when there is an original)
MESH_DELTA_VERTEX_MOVE = 0x0140  # vMove: u32 vertex, Point3 offset
MESH_DELTA_VERTEX_DELETE = 0x0170  # vDelete: bit array over the input vertices
MESH_DELTA_FACE_CREATE_OLD = 0x0200  # u32 v[3], u32 smoothing, u32 flags
MESH_DELTA_FACE_CREATE = 0x0208  # fCreate: u32 original, then as above
MESH_DELTA_FACE_REMAP = 0x0210  # fRemap: u32 face, u32 corner flags, u32 v[3]
MESH_DELTA_FACE_CHANGE = 0x0220  # fChange: u32 face, u32 flags, u32 value
MESH_DELTA_FACE_SMOOTH = 0x0230  # fSmooth: u32 face, u32 mask, u32 value
MESH_DELTA_FACE_DELETE = 0x0270  # fDelete: bit array over the input faces
MESH_DELTA_MAP = 0x0300  # one MapDelta per channel, flat: 0x0320 starts each
MESH_DELTA_MAP_CHANNEL = 0x0320
MESH_DELTA_MAP_VERTEX_COUNT = 0x0324
MESH_DELTA_MAP_FACE_COUNT = 0x0328
MESH_DELTA_MAP_VERTEX_CREATE = 0x0334  # UVVert (3 floats)
MESH_DELTA_MAP_FACE_CREATE = 0x0338  # u32 map vertex[3] of each created face
MESH_DELTA_KNOWN = {
    MESH_DELTA_VERTEX_COUNT, MESH_DELTA_FACE_COUNT, MESH_DELTA_VERTEX_CREATE_OLD, MESH_DELTA_VERTEX_CREATE,
    MESH_DELTA_VERTEX_MOVE, MESH_DELTA_VERTEX_DELETE, MESH_DELTA_FACE_CREATE_OLD, MESH_DELTA_FACE_CREATE,
    MESH_DELTA_FACE_REMAP, MESH_DELTA_FACE_CHANGE, MESH_DELTA_FACE_SMOOTH, MESH_DELTA_FACE_DELETE,
    MESH_DELTA_MAP, MESH_DELTA_MAP_CHANNEL, MESH_DELTA_MAP_VERTEX_COUNT, MESH_DELTA_MAP_FACE_COUNT,
    MESH_DELTA_MAP_VERTEX_CREATE, MESH_DELTA_MAP_FACE_CREATE,
    0x0340,  # vertex data support bits
    0x0400, 0x0410, 0x0420, 0x0430,  # output vertex, edge and face selection, hidden vertices
}
MESH_DELTA_OPERATIONS = {
    MESH_DELTA_VERTEX_CREATE_OLD, MESH_DELTA_VERTEX_CREATE, MESH_DELTA_VERTEX_MOVE, MESH_DELTA_VERTEX_DELETE,
    MESH_DELTA_FACE_CREATE_OLD, MESH_DELTA_FACE_CREATE, MESH_DELTA_FACE_REMAP, MESH_DELTA_FACE_CHANGE,
    MESH_DELTA_FACE_SMOOTH, MESH_DELTA_FACE_DELETE,
}
MESH_DELTA_NONE = 0xFFFFFFFF  # "original" of a created vertex or face
FACE_CHANGE_MATERIAL = 0x10  # fChange flag: value bits 5-20 hold the material ID
UNWRAP_MODIFIERS = {
    0x72BA4E1F02DF2E3A: 'Unwrap UVW',
    0x72BA4F2902DF2E3A: 'UnwrapUVW+',
}
RAYT_MTL = 0x329B106E27190FF4  # RaytraceMtl
PHYS_MTL = 0xDEADC0013D6B1CEC  # PhysicalMtl
CORO_MTL = 0x448931DD70BE6506  # CoronaMtl
ARCH_MTL = 0x4A16365470B05735  # ArchMtl
VRAY_MTL = 0x7034695C37BF3F2F  # VRayMtl
VTWO_MTL = 0x11731B4B6066686A  # VRay2SidedMtl
SHEL_MTL = 0x0000000046EE536A  # Shellac
PHOENIX_MTL = 0x5C7B0E6C05BBE670  # !Phoenix Material (Halo Wars scripted material)
BOOLEAN = 0x1BBAC5F7BC209AF  # Boolean
DUMMY = 0x0000000000876234  # Dummy
LAYER = 0x1DBA1DF07E9858FE  # Layer (Max 5 and later)
BONE_OBJECT = 0x2ECCA84028BF6E8D  # Bone (Max 4 and later)
LEGACY_BONE = 0x00000000008A63C0  # Bone helper (Max 3 and earlier)
MARKER = 0x06AAFA23024C2C25  # Marker helper
POINT_HELPER = 0x0000000000002013  # Point helper
PLANE = 0x77566F65081F1DFC  # Plane
CONE = 0x00000000A86C23DD  # Cone

SKIPPABLE = {
    0x0000000000001040: 'Line',
    0x0000000000001065: 'Rectangle',
    0x0000000000001097: 'Ellipse',
    0x0000000000001999: 'Circle',
    0x0000000000002013: 'Point',
    0x05622B0D69011E82: 'Compass',
    0x12A822FB76A11646: 'CV Surface',
    0x1EB3430074F93B07: 'Particle View',
    0x2ECCA84028BF6E8D: 'Bone',
    0x3BDB0E0C628140F6: 'VRayPlane',
    0x4E9B599047DB14EF: 'Slider',
    0x522E47057BF61478: 'Sky',
    0x5FD602DF3C5575A1: 'VRayLight',
}

CONFIG = []
DLL_DIR_LIST = []
CLS_DIR3_LIST = []
SCENE_LIST = []

object_list = []
face_sources = {}  # Blender mesh pointer -> (MAX face count, MAX face index of each polygon)
camera_sources = {}  # Blender camera object name -> (MAX camera object, class ID)
offset_dict = {}  # object name -> MAX object offset kept outside the data (text)
instance_meshes = {}  # (MAX object, material, offset) -> shared Blender mesh
edit_mesh_outputs = set()  # pointers of meshes no longer shaped like their base object
xref_scenes = {}  # resolved source path (casefolded) -> (scene state, node by name) or None
xref_meshes = {}  # (source path, object name, offset) -> shared Blender mesh
xref_stack = []  # source paths being built, to stop XRef cycles
material_slot_maps = {}  # Blender object pointer -> MAX material ID to slot map
live_modifiers = {}  # Blender mesh pointer -> Blender modifiers to add to each user
decoded_materials = {}  # (MAX material, name, fallback maps) -> (MAX material, name, Material)
shared_materials = {}  # (name, content) -> Blender material built by this import
unordered_meshes = set()  # pointers of rebuilt primitives whose element order is not MAX's
mesh_selections = {}  # Blender mesh pointer -> selection saved in an Editable Mesh
hidden_edges = {}  # Blender mesh pointer -> Editable Mesh triangle sides hidden in MAX
import_options = {"use_layers": True}
parent_dict = {}  # MAX node -> parent node
matrix_dict = {}  # MAX node -> local transform matrix
target_dict = {}  # MAX node -> Look At target node
ik_nodes = []  # names of imported IK joints, which keep their saved pose


def get_valid_name(name):
    if (INVALID_NAME.match(name)):
        return "_%s" % (name.encode('utf8'))
    return "%s" % (name.encode('utf8'))


def i8(data):
    return data if data.__class__ is int else data[0]


def i16(data, offset=0):
    return struct.unpack("<H", data[offset:offset + 2])[0]


def i32(data, offset=0):
    return struct.unpack("<I", data[offset:offset + 4])[0]


def get_byte(data, offset=0):
    size = offset + 1
    value = struct.unpack('<B', data[offset:size])[0]
    return value, size


def get_short(data, offset=0):
    size = offset + 2
    value = struct.unpack('<H', data[offset:size])[0]
    return value, size


def get_long(data, offset=0):
    size = offset + 4
    value = struct.unpack('<I', data[offset:size])[0]
    return value, size


def get_float(data, offset=0):
    size = offset + 4
    value = struct.unpack('<f', data[offset:size])[0]
    return value, size


def get_bytes(data, offset=0, count=1):
    size = offset + count
    values = struct.unpack('<' + 'B' * count, data[offset:size])
    return values, size


def get_shorts(data, offset=0, count=1):
    size = offset + count * 2
    values = struct.unpack('<' + 'H' * count, data[offset:size])
    return values, size


def get_longs(data, offset=0, count=1):
    size = offset + count * 4
    values = struct.unpack('<' + 'I' * count, data[offset:size])
    return values, size


def get_floats(data, offset=0, count=1):
    size = offset + count * 4
    values = struct.unpack('<' + 'f' * count, data[offset:size])
    return values, size


def _clsid(clsid):
    """Converts a CLSID to a readable string."""
    assert len(clsid) == 16
    if not clsid.strip(b"\0"):
        return ""
    return (("%08X-%04X-%04X-%02X%02X-" + "%02X" * 6) %
            ((i32(clsid, 0), i16(clsid, 4), i16(clsid, 6)) +
            tuple(map(i8, clsid[8:16]))))


###############
# DATA IMPORT #
###############

def is_maxfile(filename):
    """Test if file is a MAX OLE2 container."""
    if hasattr(filename, 'read'):
        header = filename.read(len(MAGIC))
        filename.seek(0)
    elif isinstance(filename, bytes) and len(filename) >= MIN_FILE_SIZE:
        header = filename[:len(MAGIC)]
    else:
        with open(filename, 'rb') as fp:
            header = fp.read(len(MAGIC))
    if header == MAGIC:
        return True
    else:
        return False


class MaxStream(io.BytesIO):
    """Returns an instance of the BytesIO class as read-only file object."""
    def __init__(self, fp, sect, size, offset, sectorsize, fat, filesize):
        if size == UNKNOWN_SIZE:
            size = len(fat) * sectorsize
        nb_sectors = (size + (sectorsize - 1)) // sectorsize

        data = []
        for i in range(nb_sectors):
            try:
                fp.seek(offset + sectorsize * sect)
            except:
                break
            sector_data = fp.read(sectorsize)
            data.append(sector_data)
            try:
                sect = fat[sect] & FREESECT
            except IndexError:
                break
        data = b"".join(data)
        if len(data) >= size:
            data = data[:size]
            self.size = size
        else:
            self.size = len(data)
        io.BytesIO.__init__(self, data)


class MaxFileDirEntry:
    """Directory Entry for a stream or storage."""
    STRUCT_DIRENTRY = '<64sHBBIII16sIQQIII'
    DIRENTRY_SIZE = 128
    assert struct.calcsize(STRUCT_DIRENTRY) == DIRENTRY_SIZE

    def __init__(self, entry, sid, maxfile):
        self.sid = sid
        self.maxfile = maxfile
        self.kids = []
        self.kids_dict = {}
        self.used = False
        (
            self.name_raw,
            self.namelength,
            self.entry_type,
            self.color,
            self.sid_left,
            self.sid_right,
            self.sid_child,
            clsid,
            self.dwUserFlags,
            self.createTime,
            self.modifyTime,
            self.isectStart,
            self.sizeLow,
            self.sizeHigh
        ) = struct.unpack(MaxFileDirEntry.STRUCT_DIRENTRY, entry)

        if self.namelength > 64:
            self.namelength = 64
        self.name_utf16 = self.name_raw[:(self.namelength - 2)]
        self.name = maxfile._decode_utf16_str(self.name_utf16)
        # print('DirEntry SID=%d: %s' % (self.sid, repr(self.name)))
        if maxfile.sectorsize == 512:
            self.size = self.sizeLow
        else:
            self.size = self.sizeLow + (int(self.sizeHigh) << 32)
        self.clsid = _clsid(clsid)
        self.is_minifat = False
        if self.entry_type in (ROOT_STORE, MAX_STREAM) and self.size > 0:
            if self.size < maxfile.minisectorcutoff \
                    and self.entry_type == MAX_STREAM:  # only streams can be in MiniFAT
                self.is_minifat = True
            else:
                self.is_minifat = False
            maxfile._check_duplicate_stream(self.isectStart, self.is_minifat)
        self.sect_chain = None

    def build_sect_chain(self, maxfile):
        if self.sect_chain:
            return
        if self.entry_type not in (ROOT_STORE, MAX_STREAM) or self.size == 0:
            return
        self.sect_chain = list()
        if self.is_minifat and not maxfile.minifat:
            maxfile.loadminifat()
        next_sect = self.isectStart
        while next_sect != ENDOFCHAIN:
            self.sect_chain.append(next_sect)
            if self.is_minifat:
                next_sect = maxfile.minifat[next_sect]
            else:
                next_sect = maxfile.fat[next_sect]

    def build_storage_tree(self):
        if self.sid_child != FREESECT:
            self.append_kids(self.sid_child)
            self.kids.sort()

    def append_kids(self, child_sid):
        if child_sid == FREESECT:
            return
        elif child_sid >= len(self.maxfile.direntries):
            # Truncated directory stream: the sibling tree points past the
            # last stored entry. Keep the entries that are readable.
            note("OLE", "directory entry %d out of range (%d entries)"
                 % (child_sid, len(self.maxfile.direntries)), node="")
            return
        else:
            child = self.maxfile._load_direntry(child_sid)
            if child.used:
                return
            child.used = True
            self.append_kids(child.sid_left)
            name_lower = child.name.lower()
            self.kids.append(child)
            self.kids_dict[name_lower] = child
            self.append_kids(child.sid_right)
            child.build_storage_tree()

    def __eq__(self, other):
        return self.name == other.name

    def __lt__(self, other):
        return self.name < other.name

    def __ne__(self, other):
        return not self.__eq__(other)

    def __le__(self, other):
        return self.__eq__(other) or self.__lt__(other)


class ImportMaxFile:
    """Representing an interface for importing .max files."""
    def __init__(self, filename=None):
        self._filesize = None
        self.byte_order = None
        self.directory_fp = None
        self.direntries = None
        self.dll_version = None
        self.fat = None
        self.first_difat_sector = None
        self.first_dir_sector = None
        self.first_mini_fat_sector = None
        self.fp = None
        self.header_clsid = None
        self.header_signature = None
        self.mini_sector_shift = None
        self.mini_sector_size = None
        self.mini_stream_cutoff_size = None
        self.minifat = None
        self.minifatsect = None
        self.minisectorcutoff = None
        self.minisectorsize = None
        self.ministream = None
        self.minor_version = None
        self.nb_sect = None
        self.num_difat_sectors = None
        self.num_dir_sectors = None
        self.num_fat_sectors = None
        self.num_mini_fat_sectors = None
        self.reserved1 = None
        self.reserved2 = None
        self.root = None
        self.sector_shift = None
        self.sector_size = None
        self.transaction_signature_number = None
        if filename:
            self.open(filename)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _decode_utf16_str(self, utf16_str, errors='replace'):
        unicode_str = utf16_str.decode('UTF-16LE', errors)
        return unicode_str

    def open(self, filename):
        if hasattr(filename, 'read'):
            self.fp = filename
        elif isinstance(filename, bytes) and len(filename) >= MIN_FILE_SIZE:
            self.fp = io.BytesIO(filename)
        else:
            self.fp = open(filename, 'rb')
        filesize = 0
        self.fp.seek(0, os.SEEK_END)
        try:
            filesize = self.fp.tell()
        finally:
            self.fp.seek(0)
        self._filesize = filesize
        self._used_streams_fat = []
        self._used_streams_minifat = []
        header = self.fp.read(512)
        if len(header) < 512 or header[:len(MAGIC)] != MAGIC:
            raise ValueError("Not an Autodesk 3ds Max OLE scene (bad header signature)")
        fmt_header = '<8s16sHHHHHHLLLLLLLLLL'
        header_size = struct.calcsize(fmt_header)
        header1 = header[:header_size]
        (
            self.header_signature,
            self.header_clsid,
            self.minor_version,
            self.dll_version,
            self.byte_order,
            self.sector_shift,
            self.mini_sector_shift,
            self.reserved1,
            self.reserved2,
            self.num_dir_sectors,
            self.num_fat_sectors,
            self.first_dir_sector,
            self.transaction_signature_number,
            self.mini_stream_cutoff_size,
            self.first_mini_fat_sector,
            self.num_mini_fat_sectors,
            self.first_difat_sector,
            self.num_difat_sectors
        ) = struct.unpack(fmt_header, header1)

        self.sector_size = 2**self.sector_shift
        self.mini_sector_size = 2**self.mini_sector_shift
        if self.mini_stream_cutoff_size != 0x1000:
            self.mini_stream_cutoff_size = 0x1000
        self.nb_sect = ((filesize + self.sector_size - 1) // self.sector_size) - 1

        # file clsid
        self.header_clsid = _clsid(header[8:24])
        self.sectorsize = self.sector_size  # i16(header, 30)
        self.minisectorsize = self.mini_sector_size   # i16(header, 32)
        self.minisectorcutoff = self.mini_stream_cutoff_size  # i32(header, 56)
        self._check_duplicate_stream(self.first_dir_sector)
        if self.num_mini_fat_sectors:
            self._check_duplicate_stream(self.first_mini_fat_sector)
        if self.num_difat_sectors:
            self._check_duplicate_stream(self.first_difat_sector)

        # Load file allocation tables
        self.loadfat(header)
        self.loaddirectory(self.first_dir_sector)
        self.minifatsect = self.first_mini_fat_sector

    def close(self):
        self.fp.close()

    def _check_duplicate_stream(self, first_sect, minifat=False):
        if minifat:
            used_streams = self._used_streams_minifat
        else:
            if first_sect in (DIFSECT, FATSECT, ENDOFCHAIN, FREESECT):
                return
            used_streams = self._used_streams_fat
        if first_sect in used_streams:
            pass
        else:
            used_streams.append(first_sect)

    def sector_array(self, sect):
        ary = array.array('I', sect)
        if sys.byteorder == 'big':
            ary.byteswap()
        return ary

    def loadfat_sect(self, sect):
        if isinstance(sect, array.array):
            fat1 = sect
        else:
            fat1 = self.sector_array(sect)
        isect = None
        for isect in fat1:
            isect = isect & FREESECT
            if isect == ENDOFCHAIN or isect == FREESECT:
                break
            sector = self.getsect(isect)
            nextfat = self.sector_array(sector)
            self.fat = self.fat + nextfat
        return isect

    def loadfat(self, header):
        sect = header[76:512]
        self.fat = array.array('I')
        self.loadfat_sect(sect)
        if self.num_difat_sectors != 0:
            nb_difat_sectors = (self.sectorsize // 4) - 1
            nb_difat = (self.num_fat_sectors - 109 + nb_difat_sectors - 1) // nb_difat_sectors
            isect_difat = self.first_difat_sector
            for i in range(nb_difat):
                sector_difat = self.getsect(isect_difat)
                difat = self.sector_array(sector_difat)
                self.loadfat_sect(difat[:nb_difat_sectors])
                isect_difat = difat[nb_difat_sectors]
        if len(self.fat) > self.nb_sect:
            self.fat = self.fat[:self.nb_sect]

    def loadminifat(self):
        stream_size = self.num_mini_fat_sectors * self.sector_size
        nb_minisectors = (self.root.size + self.mini_sector_size - 1) // self.mini_sector_size
        used_size = nb_minisectors * 4
        sect = self._open(self.minifatsect, stream_size, force_FAT=True).read()
        self.minifat = self.sector_array(sect)
        self.minifat = self.minifat[:nb_minisectors]

    def getsect(self, sect):
        try:
            self.fp.seek(self.sectorsize * (sect + 1))
        except:
            note("OLE", "sector index %d out of range" % sect, node="")
        sector = self.fp.read(self.sectorsize)
        return sector

    def loaddirectory(self, sect):
        self.directory_fp = self._open(sect, force_FAT=True)
        max_entries = self.directory_fp.size // 128
        self.direntries = [None] * max_entries
        root_entry = self._load_direntry(0)
        self.root = self.direntries[0]
        self.root.build_storage_tree()

    def _load_direntry(self, sid):
        if self.direntries[sid] is not None:
            return self.direntries[sid]
        self.directory_fp.seek(sid * 128)
        entry = self.directory_fp.read(128)
        self.direntries[sid] = MaxFileDirEntry(entry, sid, self)
        return self.direntries[sid]

    def _open(self, start, size=UNKNOWN_SIZE, force_FAT=False):
        if size < self.minisectorcutoff and not force_FAT:
            if not self.ministream:
                self.loadminifat()
                size_ministream = self.root.size
                self.ministream = self._open(self.root.isectStart,
                                             size_ministream, force_FAT=True)
            return MaxStream(fp=self.ministream, sect=start, size=size,
                             offset=0, sectorsize=self.minisectorsize,
                             fat=self.minifat, filesize=self.ministream.size)
        else:
            return MaxStream(fp=self.fp, sect=start, size=size,
                             offset=self.sectorsize, sectorsize=self.sectorsize,
                             fat=self.fat, filesize=self._filesize)

    def _find(self, filename):
        if isinstance(filename, str):
            filename = filename.split('/')
        node = self.root
        for name in filename:
            node = next(
                (kid for kid in node.kids if kid.name.casefold() == name.casefold()),
                None,
            )
            if node is None:
                raise FileNotFoundError(
                    "MAX stream not found: %s" % "/".join(filename)
                )
        return node.sid

    def openstream(self, filename):
        sid = self._find(filename)
        entry = self.direntries[sid]
        return self._open(entry.isectStart, entry.size)


###################
# DATA PROCESSING #
###################

class MaxChunk(object):
    """Representing a chunk of a .max file."""
    __slots__ = "superid", "types", "level", "number", "size", "data"

    def __init__(self, superid, types, level, number, size, data=None):
        self.superid = superid
        self.types = types
        self.data = data
        self.number = 0
        self.level = 0
        self.size = 0
        
    def __str__(self):
        return "%s[%4x]%04X:%s" % ("" * self.level, self.number, self.types, self.data)


class ByteArrayChunk(MaxChunk):
    """A byte array of a .max chunk."""
    def __init__(self, superid, types, level, number, size, data):
        MaxChunk.__init__(self, superid, types, level, number, size, data)
        self.superid = superid
        self.children = []

    def get_first(self, types):
        return None

    def set(self, data, fmt, start, end):
        try:
            self.data = struct.unpack(fmt, data[start:end])
        except Exception as exc:
            self.data = data
            # print('\tStructError: %s' % exc)

    def set_string(self, data):
        try:
            self.data = data.decode('UTF-16LE')
        except:
            self.data = data.decode('UTF-8', 'replace')
        finally:
            self.data = data.decode('UTF-16LE', 'ignore')

    def set_meta_data(self, data):
        metadict = {}
        try:
            mdatazip = list(zip(*[iter(data.split(b'\x00\x00\x00'))]*2))
            metadata = list(filter(lambda tpl: b'' not in tpl, mdatazip))
            for mdata in metadata:
                header = mdata[0]
                imgkey = header[-1]
                mtitle = b''.join(mdata[1].split(b'\x00')).decode('UTF-8', 'ignore')
                if (len(header) > ROOT_STORE):
                    size = len(header[:-ROOT_STORE])
                    head = struct.unpack('<' + 'IH' * int(size / 6), header[:size])
                    meta = get_longs(header, size, len(header[size:]) // 4)[0]
                    print("  metadata: %s '%s'...%s" % (hex(head[-1]), imgkey, mtitle))
                    metakey = meta[0]
                    metadict[metakey] = [(head[0], head[1])]
                elif metadict and metakey:
                    metadict[metakey].insert(-imgkey, (imgkey, mtitle))
                    print("  imgpath: %s -> '%s: %s'" % (hex(metakey), imgkey, mtitle))
        except:
            self.data = data
            # print('\tStructError: %s' % exc)
        finally:
            self.data = metadict

    def set_data(self, data):
        self.raw_data = data
        if (self.types in TYP_NAME):
            self.set_string(data)
        elif (self.types in TYP_LINK):
            self.set(data, '<I', 0, len(data))
        elif (self.types in TYP_REFS):
            self.set(data, '<' + 'I' * int(len(data) / 4), 0, len(data))
        elif (self.types in TYP_SHORT):
            self.set(data, '<' + 'H' * int(len(data) / 2), 0, len(data))
        elif (self.types in TYP_ARRAY):
            self.set(data, '<' + 'f' * int(len(data) / 4), 0, len(data))
        elif (self.types == 0x2510):
            self.set(data, '<' + 'f' * int(len(data) / 4 - 1) + 'I', 0, len(data))
        else:
            self.data = data


class ClassIDChunk(ByteArrayChunk):
    """The class ID subchunk of a .max chunk."""
    def __init__(self, superid, types, level, number, size, data):
        MaxChunk.__init__(self, superid, types, level, number, size, data)
        self.superid = 0x5
        self.dll = None

    def set_data(self, data):
        if (self.types == 0x2042):
            self.set_string(data)  # ClsName
        elif (self.types == 0x2060):
            self.set(data, '<IQI', 0, 16)  # DllIndex, ID, SuperID
        else:
            self.data = ":".join("%02x" % (c) for c in data)


class DirectoryChunk(ByteArrayChunk):
    """The directory chunk of a .max file."""
    def __init__(self, superid, types, level, number, size, data):
        MaxChunk.__init__(self, superid, types, level, number, size, data)
        self.superid = 0x4

    def set_data(self, data):
        if (self.types in (0x2037, 0x2039)):
            self.set_string(data)


class ContainerChunk(MaxChunk):
    """A container chunk in a .max file wich includes byte arrays."""
    def __init__(self, superid, types, level, number, size, data, primReader=ByteArrayChunk):
        MaxChunk.__init__(self, superid, types, level, number, size, data)
        self.primReader = primReader
        self.superid = superid

    def __str__(self):
        return "%s[%4x]%04X" % ("" * self.level, self.number, self.types)

    def get_first(self, types):
        for child in self.children:
            if (child.types == types):
                return child
        return None

    def set_data(self, data):
        reader = ChunkReader()
        self.children = reader.get_chunks(self.superid, data, self.level + 1, ContainerChunk, self.primReader)


class SceneChunk(ContainerChunk):
    """The scene chunk of a .max file wich includes the relevant data for blender."""
    def __init__(self, superid, types, data, number, level, size, primReader=ByteArrayChunk):
        MaxChunk.__init__(self, superid, types, data, number, level, size)
        self.primReader = primReader
        self.superid = 0x2

    def __str__(self):
        return "%s[%4x]%s" % ("" * self.level, self.number, get_cls_name(self))

    def set_data(self, data):
        # print('Scene', "%s %s" % (hex(self.types), self))
        reader = ChunkReader()
        self.children = reader.get_chunks(self.superid, data, self.level + 1, SceneChunk, ByteArrayChunk)


class DamagedChunk(ValueError):
    """A chunk header that does not lead to another chunk."""


class ChunkReader(object):
    """The chunk reader class for decoding the byte arrays."""
    def __init__(self, name=None):
        self.name = name

    def get_chunks(self, superid, data, level, conReader, primReader):
        chunks = []
        offset = 0
        if (len(data) > ROOT_STORE and level == 0):
            root, step = get_short(data, 0)
            long, step = get_long(data, step)
            print("  reading '%s'..." % self.name, len(data))
            if (root == 0x8B1F):
                long, step = get_long(data, step)
                if (long in (0xB000000, 0xA040000, 0x8000001E)):
                    data = zlib.decompress(data, zlib.MAX_WBITS | 32)
            elif (superid in (0xA, 0xB)):
                chunk = primReader(superid, root, level, 1, len(data), data)
                chunk.set_meta_data(data)
                return [chunk]
        while offset < len(data):
            try:
                offset, chunk = self.get_next_chunk(superid, data, offset, level,
                                                    len(chunks), conReader, primReader)
            except DamagedChunk as exc:
                # The next chunk cannot be located; keep those before it.
                note("File", "damaged data in %s: %s; the remaining %d of its %d bytes are skipped"
                     % ("stream '%s'" % self.name if level == 0 else "a nested chunk", exc,
                        len(data) - offset, len(data)), node="")
                break
            chunks.append(chunk)
        return chunks

    def get_next_chunk(self, superid, data, offset, level, number, conReader, primReader):
        header = 6
        if len(data) - offset < header:
            raise DamagedChunk("the last chunk header is cut off")
        typ, siz = struct.unpack("<Hi", data[offset:offset + header])
        chunksize = siz & UNKNOWN_SIZE
        if (siz == 0):
            if len(data) - offset < header + 8:
                raise DamagedChunk("the last chunk header is cut off")
            siz, = struct.unpack("<q", data[offset + header:offset + header + 8])
            header += 8
            chunksize = siz & MAXFILE_SIZE
        # The size counts the header. Zero-filled data would otherwise be read
        # as an endless run of empty chunks at the same offset.
        if chunksize < header:
            raise DamagedChunk("a chunk of type 0x%04X has the size %d" % (typ, chunksize))
        if (siz < 0):
            chunk = conReader(superid, typ, level, number, chunksize, data, primReader)
        else:
            chunk = primReader(superid, typ, level, number, chunksize, data)
        chunkdata = data[offset + header:offset + chunksize]
        chunk.set_data(chunkdata)
        return offset + chunksize, chunk


class Mesh3d(object):
    """Class representing a editable poly mesh object."""
    def __init__(self):
        self.verts = []
        self.faces = []
        self.polys = []
        # Map channel number -> (flat XYZ coordinates, per-face corner indices).
        # 1 is the first UV channel, 0 vertex color, -1 illumination, -2 alpha.
        self.maps = {}
        self.mats = []
        self.smoothing = []
        # Per face: an Editable Poly face's saved triangulation, as flattened
        # corner-index pairs (empty when not saved).
        self.diagonals = []
        self.points = None
        self.tris = None
        self.face_source = None

    def __str__(self):
        channels = sorted(self.maps)
        return "[%d-%s][%d][%d-%s]" % (len(self.verts) // 3,
                                       '/'.join("%d" % (len(self.maps[c][0]) // 3) for c in channels),
                                       len(self.polys) // 2, len(self.faces),
                                       '/'.join("%d" % len(self.maps[c][1]) for c in channels))

    def set(self, indices):
        for point in indices:
            ply = point.points
            key = point.group
            self.mats.append(key)
            self.faces.append(ply)
            self.smoothing.append(point.flag3)
            self.diagonals.append(point.fbits)


class Point3d(object):
    """Class representing a three dimensional vector plus pointflag."""
    def __init__(self):
        self.points = None
        self.flags = 0
        self.group = 0
        self.flag1 = 0
        self.flag2 = 0
        self.flag3 = 0
        self.fbits = []

    def __str__(self):
        return "[%s]:'%X'%x,%x,%x[%s]" % ('/'.join("%d" % p for p in self.points),
                                         self.group, self.flag1, self.flag2, self.flag3,
                                         ','.join("%x" % f for f in self.fbits))


class Material(object):
    """Representing a material chunk of a scene chunk."""
    def __init__(self):
        self.data = {}

    def set(self, name, value):
        self.data[name] = value

    def get(self, name, default=None):
        value = None
        if (name in self.data):
            value = self.data[name]
        if (value is None):
            return default
        return value


def get_node(index):
    if isinstance(index, tuple):
        index = index[0]
    global SCENE_LIST
    if (index < len(SCENE_LIST[0].children)):
        return SCENE_LIST[0].children[index]
    return None


def get_node_parent(node):
    parent = None
    if (node):
        chunk = node.get_first(0x0960)
        if (chunk and len(chunk.data) > 3):
            idx, offset = get_long(chunk.data, 0)
            parent = get_node(idx)
    return parent


def get_node_name(node):
    if (node):
        name = node.get_first(0x0962)
        if (name):
            return name.data
    return node.__class__.__name__


def get_class(chunk):
    global CLS_DIR3_LIST
    if chunk and (chunk.types < len(CLS_DIR3_LIST)):
        return CLS_DIR3_LIST[chunk.types]
    return None


def get_dll(chunk):
    global DLL_DIR_LIST
    dll = chunk.get_first(0x2060)
    if (dll):
        idx = dll.data[0]
        if (idx < len(DLL_DIR_LIST)):
            return DLL_DIR_LIST[idx]
    return None


def get_metadata(reference):
    """Asset path for a bitmap's asset reference, or None.

    ``reference`` is the raw reference (16-byte asset GUID or a 4-byte
    word) or a legacy integer index.
    """
    global META_DATA
    if isinstance(META_DATA, dict):
        if not isinstance(reference, bytes):
            return None
        if len(reference) >= 16 and reference[:16] in META_DATA:
            return META_DATA[reference[:16]]
        # Some layouts keep one GUID word; use it only when unambiguous.
        word = reference[-4:]
        matches = {path for uid, path in META_DATA.items() if word in (uid[:4], uid[-4:])}
        return matches.pop() if len(matches) == 1 else None
    if isinstance(reference, bytes):
        if len(reference) < 4:
            return None
        reference = struct.unpack_from("<I", reference, len(reference) - 4)[0]
    pathdata = META_DATA[0].data if META_DATA else None
    if isinstance(pathdata, dict):
        pathname = pathdata.get(reference)
        if pathname is None:
            for key, uid in pathdata.items():
                if len(uid) > 2 and reference in uid[2]:
                    return uid[0][1]
        else:
            return pathname[0][1]
    return None


def read_asset_paths(data, version, directory):
    """GUID -> path from FileAssetMetaData2/3 (Max 2010 and later).

    Each record is a 16-byte asset GUID followed by ``version`` counted
    UTF-16 strings (u32 character count, characters, NUL). Field 1 is the
    stored path; version 3 adds a resolved path in field 2, used when it
    exists and the stored path does not. Ported from FengLvv/io_scene_max.
    """
    paths = {}
    offset = 0
    while offset < len(data):
        asset_id = data[offset:offset + 16]
        if len(asset_id) != 16:
            raise ValueError("truncated asset GUID")
        offset += 16
        fields = []
        for _ in range(version):
            if offset + 4 > len(data):
                raise ValueError("truncated asset path table")
            length = struct.unpack_from('<I', data, offset)[0]
            offset += 4
            end = offset + length * 2
            if end + 2 > len(data) or data[end:end + 2] != b'\0\0':
                raise ValueError("invalid length or terminator in asset path table")
            fields.append(data[offset:end].decode('utf-16-le', errors='replace'))
            offset = end + 2
        path = fields[1] if len(fields) > 1 else ""
        if version == 3 and fields[2]:
            resolved = Path(fields[2].replace('\\', '/'))
            if not path or (resolved.is_absolute() and resolved.is_file()
                            and not (directory / path.replace('\\', '/')).is_file()):
                path = fields[2]
        if path:
            paths[asset_id] = path
    return paths


def read_meta_data(maxfile, filename):
    """Asset paths: FileAssetMetaData3/2 by name, else the legacy table."""
    names = {entry.name.casefold(): entry.name for entry in maxfile.direntries if entry is not None}
    for version in (3, 2):
        name = names.get("fileassetmetadata%d" % version)
        if name is None:
            continue
        try:
            with maxfile.openstream(name) as stream:
                return read_asset_paths(stream.read(), version, Path(filename).absolute().parent)
        except (OSError, ValueError, struct.error) as exc:
            note("Texture", "asset path table unreadable: %s" % exc, node="")
            break
    metasid = min(max(entry.sid for entry in maxfile.direntries if entry is not None), 11)
    if metasid < 0xA:
        return []
    return read_chunks(maxfile, maxfile.direntries[metasid].name, superId=metasid)


def get_guid(chunk):
    clid = get_class(chunk)
    if (clid):
        guid = clid.get_first(0x2060)
        if guid is not None:
            return guid.data[1]
    return chunk.types if chunk else 0


def get_super_id(chunk):
    clid = get_class(chunk)
    if (clid):
        suid = clid.get_first(0x2060)
        if suid is not None:
            return suid.data[2]
    return 0x0


def get_cls_name(chunk):
    clid = get_class(chunk)
    if (clid and clid.get_first(0x2042)):
        cls_name = clid.get_first(0x2042).data
        try:
            return "'%s'" % (cls_name)
        except:
            return "'%r'" % (cls_name)
    return u"%04X" % (chunk.types)


def get_references(chunk):
    references = []
    if chunk is None:
        return references
    refs = chunk.get_first(0x2034)
    if (refs):
        references = [get_node(idx) for idx in refs.data]
    return references


def get_reference(chunk):
    references = {}
    refs = chunk.get_first(0x2035)
    if (refs):
        offset = 1
        while offset < len(refs.data):
            key = refs.data[offset]
            offset += 1
            idx = refs.data[offset]
            offset += 1
            references[key] = get_node(idx)
    return references


def read_chunks(maxfile, name, conReader=ContainerChunk, primReader=ByteArrayChunk, superId=None):
    with maxfile.openstream(name) as file:
        scene = file.read()
        reader = ChunkReader(name)
        return reader.get_chunks(superId, scene, 0, conReader, primReader)


def read_class_directory(maxfile, filename):
    global CLS_DIR3_LIST
    for stream_name in ('ClassDirectory3', 'ClassDirectory2', 'ClassDirectory'):
        try:
            CLS_DIR3_LIST = read_chunks(
                maxfile,
                stream_name,
                ContainerChunk,
                ClassIDChunk,
            )
            break
        except FileNotFoundError:
            continue
    else:
        raise FileNotFoundError(
            "MAX class directory stream not found in %s" % filename
        )
    for clsdir in CLS_DIR3_LIST:
        clsdir.dll = get_dll(clsdir)


def read_config(maxfile, filename):
    """Scene timing (see get_scene_timing). Every intact file has the stream."""
    global CONFIG
    try:
        CONFIG = read_chunks(maxfile, 'Config', superId=7)
    except FileNotFoundError:
        note("File", "Config stream missing; the scene's frame rate, range and current time are unknown", node="")
        CONFIG = []


def get_scene_timing():
    timing = {
        "fps": None,
        "start_tick": None,
        "end_tick": None,
        "current_tick": None,
    }
    root = next((chunk for chunk in CONFIG if chunk.types == 0x20B0), None)
    if root is None:
        return timing

    for name, chunk_type in (
        ("fps", 0x0010),
        ("start_tick", 0x0050),
        ("end_tick", 0x0060),
        ("current_tick", 0x0070),
    ):
        chunk = root.get_first(chunk_type)
        if chunk is not None and isinstance(chunk.data, bytes) and len(chunk.data) >= 4:
            timing[name] = struct.unpack_from("<i", chunk.data)[0]

    if timing["fps"] is not None and not 1 <= timing["fps"] <= 1000:
        timing["fps"] = None
    if (
        timing["start_tick"] is not None
        and timing["end_tick"] is not None
        and timing["start_tick"] > timing["end_tick"]
    ):
        timing["start_tick"] = None
        timing["end_tick"] = None
    return timing


def read_directory(maxfile, filename):
    """DLL entries (0x2038) of the DllDirectory stream, which may be absent."""
    global DLL_DIR_LIST
    try:
        chunks = read_chunks(maxfile, 'DllDirectory', ContainerChunk, DirectoryChunk)
    except FileNotFoundError:
        note("File", "DllDirectory stream missing; plug-in DLL names unknown")
        chunks = []
    # Class entries index the DLL entries only, not the 0x21C0 version header.
    DLL_DIR_LIST = [chunk for chunk in chunks if chunk.types == 0x2038]


MN_DEAD = 0x2  # MNVert flag of a deleted vertex
POLY_VERTEX = np.dtype({
    "names": ("flags", "point"),
    "formats": ("<u4", ("<f4", 3)),
    "offsets": (0, 4),
    "itemsize": 16,
})


def get_poly_vertices(data):
    """Editable Poly vertices (0x0100): flat XYZ coordinates and a dead mask.

    Each vertex is a uint32 flag word followed by float32 x, y, z, except that
    a vertex flagged MN_DEAD is saved as its flag word alone. Faces index every
    saved vertex, dead ones included, so a dead vertex keeps its slot (at the
    origin) and is marked in the mask. Raises ValueError when the records do
    not fill the chunk exactly.
    """
    if not isinstance(data, bytes) or len(data) < 4:
        raise ValueError("vertex chunk has no count")
    count = struct.unpack_from("<I", data)[0]
    size = len(data) - 4
    if size == count * POLY_VERTEX.itemsize:
        records = np.frombuffer(data, dtype=POLY_VERTEX, count=count, offset=4)
        return records["point"].reshape(-1), (records["flags"] & MN_DEAD) != 0
    if not count * 4 <= size < count * POLY_VERTEX.itemsize:
        raise ValueError("%d bytes do not hold %d vertices" % (size, count))
    points = np.zeros((count, 3), dtype=np.float32)
    dead = np.zeros(count, dtype=np.bool_)
    offset = 4
    for index in range(count):
        if offset + 4 > len(data):
            raise ValueError("vertex %d of %d is truncated" % (index, count))
        flags = struct.unpack_from("<I", data, offset)[0]
        offset += 4
        if flags & MN_DEAD:
            dead[index] = True
            continue
        if offset + 12 > len(data):
            raise ValueError("vertex %d of %d is truncated" % (index, count))
        points[index] = struct.unpack_from("<3f", data, offset)
        offset += 12
    if offset != len(data):
        raise ValueError("%d bytes follow %d vertices" % (len(data) - offset, count))
    return points.reshape(-1), dead


def drop_dead_vertices(mesh, dead):
    """Remove dead vertices and renumber the face corners that follow them.

    MAX does not draw a dead vertex and no live face uses one; a face that
    does gets an out-of-range corner here, so sanitize_faces removes it.
    """
    if dead is None or not dead.any():
        return
    live = np.flatnonzero(~dead)
    # Corners on a dead vertex or past the saved vertices map to len(live).
    remap = np.full(len(dead) + 1, len(live), dtype=np.int64)
    remap[live] = np.arange(len(live))
    mesh.verts = np.asarray(mesh.verts, dtype=np.float32).reshape(-1, 3)[live].reshape(-1)
    sizes = [len(face) for face in mesh.faces]
    corners = np.fromiter(
        (index for face in mesh.faces for index in face), dtype=np.int64, count=sum(sizes))
    corners[(corners < 0) | (corners > len(dead))] = len(dead)
    corners = remap[corners].tolist()
    ends = np.cumsum(sizes).tolist()
    mesh.faces = [tuple(corners[end - size:end]) for size, end in zip(sizes, ends)]


def calc_point_float(data):
    count, offset = get_long(data, 0)
    available = (len(data) - offset) // 12
    return np.frombuffer(
        data,
        dtype="<f4",
        count=min(count, available) * 3,
        offset=offset,
    )


def poly_face_size(data, offset):
    """Byte length of the Editable Poly face record at ``offset``, or None.

    A record is a u32 degree, that many u32 vertex indices and u16 flags,
    followed by the fields the flags select: 0x01 two u16, 0x08 a u16
    material ID, 0x10 a u32 smoothing mask and 0x20 2 * (degree - 3) u32
    diagonals. None means the record does not fit in the chunk, so the
    degree is not trusted to size a read.
    """
    end = len(data)
    if offset + 4 > end:
        return None
    degree = struct.unpack_from('<I', data, offset)[0]
    flags_at = offset + 4 + 4 * degree
    if flags_at + 2 > end:
        return None
    flags = struct.unpack_from('<H', data, flags_at)[0]
    if flags & 0x20 and degree < 3:
        return None
    size = 4 + 4 * degree + 2
    size += 4 if flags & 0x01 else 0
    size += 2 if flags & 0x08 else 0
    size += 4 if flags & 0x10 else 0
    size += 8 * (degree - 3) if flags & 0x20 else 0
    return size if offset + size <= end else None


def calc_point_3d(chunk):
    """Editable Poly faces (0x011A): a u32 face count, then one record per face.

    Records are read up to the first one that does not fit in the chunk. The
    faces after a damaged record cannot be located, so only those before it
    are returned and the loss is reported.
    """
    data = chunk.data
    count, offset = get_long(data, 0)
    pointlist = []
    read = 0
    while (offset < len(data)):
        if poly_face_size(data, offset) is None:
            note("Mesh", "face data is damaged after %d of %d faces; the rest are not imported"
                 % (read, count))
            break
        read += 1
        pt = Point3d()
        long, offset = get_long(data, offset)
        pt.points, offset = get_longs(data, offset, long)
        pt.flags, offset = get_short(data, offset)
        if ((pt.flags & 0x01) != 0):
            (pt.flag1, pt.flag2), offset = get_shorts(data, offset, 2)
        if ((pt.flags & 0x08) != 0):
            pt.group, offset = get_short(data, offset)
        if ((pt.flags & 0x10) != 0):
            pt.flag3, offset = get_long(data, offset)
        if ((pt.flags & 0x20) != 0):
            pt.fbits, offset = get_longs(data, offset, 2 * (long - 3))
        if (len(pt.points) > 0):
            pointlist.append(pt)
    return pointlist


def get_point_array(values):
    if len(values) < 4:
        return np.empty(0, dtype=np.float32)
    count, offset = get_long(values, 0)
    available = (len(values) - offset) // 12
    return np.frombuffer(
        values,
        dtype="<f4",
        count=min(count, available) * 3,
        offset=offset,
    )


def get_mesh_polys(data):
    count, offset = get_long(data, 0)
    dtype = np.dtype({
        "names": ("vertices", "smoothing", "flags", "material"),
        "formats": (("<u4", 3), "<u4", "<u2", "<u2"),
        "offsets": (0, 12, 16, 18),
        "itemsize": 20,
    })
    available = (len(data) - offset) // dtype.itemsize
    records = np.frombuffer(data, dtype=dtype, count=min(count, available), offset=offset)
    return (
        records["vertices"],
        records["material"].astype(np.int32),
        records["smoothing"].astype(np.uint32),
    )


def get_hidden_edges(data):
    """(N, 2) vertex indices of the Editable Mesh triangle sides not marked visible."""
    count, offset = get_long(data, 0)
    dtype = np.dtype({"names": ("vertices", "flags"), "formats": (("<u4", 3), "<u2"),
                      "offsets": (0, 16), "itemsize": 20})
    available = (len(data) - offset) // dtype.itemsize
    records = np.frombuffer(data, dtype=dtype, count=min(count, available), offset=offset)
    sides = records["vertices"][:, ((0, 1), (1, 2), (2, 0))]
    return sides[(records["flags"][:, None] & np.array((1, 2, 4))) == 0].astype(np.int64)


def get_face_chunks(chunk):
    faceflags = get_long(chunk.data)
    facechunk = chunk.get_first(0x0110)
    matlchunk = chunk.get_first(0x0130)
    size, step = get_long(facechunk.data)
    face, step = get_longs(facechunk.data, step, size)
    matid = get_short(matlchunk.data)[0] if matlchunk else 0
    return face, matid


def get_poly_data(chunk):
    offset = 0
    polylist = []
    data = chunk.data
    while (offset < len(data)):
        count, offset = get_long(data, offset)
        points, offset = get_longs(data, offset, count)
        polylist.append(points)
    return polylist


def get_poly_loops(chunk):
    looplist = []
    data = chunk.data
    counts, offset = get_long(data)
    while (offset < len(data)):
        count, offset = get_long(data, offset)
        point, offset = get_longs(data, offset, 2)
        (lp, sp), offset = get_longs(data, offset, 2)
        flags, offset = get_long(data, offset)
        loops = (*point, lp) if sp == FREESECT else point + (lp, sp)
        looplist.append(loops)
    return looplist


def get_uvw_coords(chunk, face_count=None):
    data = np.frombuffer(chunk.data, dtype="<u4")
    # Most UV-face chunks start with a face count, but legacy Editable Mesh
    # 0x0918 chunks hold exactly three indices per face with no header.
    start = 0 if (face_count is not None and len(data) == face_count * 3) else 1
    return data[start:start + ((len(data) - start) // 3) * 3].reshape(-1, 3)


def get_tri_data(chunk):
    data = chunk.data
    head, offset = get_long(data)
    count = max(0, min((head - offset) // 4, (len(data) - offset) // 4))
    indices = np.frombuffer(data, dtype="<u4", count=count, offset=offset)
    return indices[:(len(indices) // 3) * 3].reshape(-1, 3)


def get_property(properties, idx):
    for child in properties.children:
        if len(child.data) > 5 and not isinstance(child.data, tuple):
            if (get_short(child.data, 0)[0] == idx):
                return child
    return None


def get_vray_bitmap_path(texmap):
    """The file of a VRayBitmap: its first block keeps the asset GUID in ``0x000F`` > ``0x0002``."""
    for block in get_references(texmap):
        asset = block.get_first(0x000F) if block is not None else None
        guid = asset.get_first(0x0002) if asset is not None and hasattr(asset, 'get_first') else None
        if guid is not None:
            return get_metadata(guid.data)
    return None


def get_bitmap(chunk):
    if chunk is not None and get_guid(chunk) == max_texmaps.VRAY_BITMAP:
        return get_vray_bitmap_path(chunk)
    if (chunk is not None):
        pathstring = matlib = None
        parameters = get_references(chunk)
        if (len(parameters) >= 2) and parameters[1]:
            custom = parameters[1].get_first(0x3)
            if (custom is not None):
                pathchunk = custom.get_first(0x1230)
                pathlink = custom.get_first(0x1260)
                if (pathchunk and pathchunk.data):
                    pathstring = pathchunk.data
                elif (pathlink and pathlink.children):
                    matlib = pathlink.children[0]
            else:
                references = get_references(parameters[1])
                for reference in references:
                    if reference is not None:
                        for ref in reference.children:
                            imglink = ref.get_first(0x1260)
                            if imglink and imglink.children:
                                matlib = imglink.children[0]
                if matlib is None:
                    for block in parameters[1].children:
                        if (block.children and get_guid(block) == 0x3333):
                            matlib = block.children[0]
        if (matlib and matlib.data):
            pathstring = get_metadata(matlib.data) if isinstance(matlib.data, bytes) else None
        return pathstring
    return None


def get_texmap(chunk):
    texpath = None
    parameters = get_references(chunk)
    attributes = get_references(parameters[0])
    properties = get_references(attributes[1])
    for prop in properties:
        propname = next(
            (pc.data.decode("UTF-16", "ignore") for pc in prop.children if pc.types == 1), None)
        if propname == "filename":
            view = next(
                (ck.children[3] for ck in prop.children if ck.types == 3), None)
            if view:
                texpath = get_metadata(view.children[0].data)
    return texpath


def get_material_name(reference):
    mtlname = ""
    name_chunk = reference.get_first(0x100)
    if name_chunk:
        split_data = name_chunk.data.split(b'@')
        if len(split_data) >= 2:
            splitname = b''.join(split_data[1].split(b'\x00'))
            mtlname = splitname.decode("UTF-8", "ignore")
    return mtlname


def get_rgb(colors, idx):
    prop = get_property(colors, idx)
    if (prop is not None):
        if not isinstance(prop.data, bytes) or len(prop.data) < 16:
            note("Material", "RGB property 0x%X has no inline color" % idx)
            return None
        siz = len(prop.data) - 16
        rgb, offset = get_floats(prop.data, siz, 3)
        return (rgb[0], rgb[1], rgb[2])
    return None


def get_color(colors, idx):
    prop = get_property(colors, idx)
    if (prop is not None):
        if not isinstance(prop.data, bytes) or len(prop.data) < 12:
            note("Material", "color property 0x%X has no inline color" % idx)
            return None
        siz = len(prop.data) - 12
        col, offset = get_floats(prop.data, siz, 3)
        return (col[0], col[1], col[2])
    return None


def get_value(value, idx):
    prop = get_property(value, idx)
    if (prop is not None):
        if not isinstance(prop.data, bytes) or len(prop.data) < 4:
            note("Material", "value property 0x%X has no inline value" % idx)
            return None
        siz = len(prop.data) - 4
        val, offset = get_float(prop.data, siz)
        return val
    return None


def get_parameter(values, fmt):
    if (fmt == 0x1):
        if not isinstance(values.data, bytes) or len(values.data) < 12:
            return None
        siz = len(values.data) - 12
        para, offset = get_floats(values.data, siz, 3)
    else:
        if not isinstance(values.data, bytes) or len(values.data) < 4:
            return None
        siz = len(values.data) - 4
        para, offset = get_float(values.data, siz)
    return para


# Shaders of the Standard material. Each keeps its parameters under IDs of its
# own; no Multi-Layer sample was available.
SHADER_PHONG, SHADER_BLINN, SHADER_METAL = 0x37, 0x38, 0x39
SHADER_OREN_NAYAR_BLINN = 0x2857F421
SHADER_STRAUSS = 0x2857F450
SHADER_ANISOTROPIC = 0x2857F460
SHADER_TRANSLUCENT = 0x2857F480

GLOSSINESS_IDS = {
    SHADER_PHONG: 10,
    SHADER_BLINN: 10,
    SHADER_METAL: 10,
    SHADER_OREN_NAYAR_BLINN: 5,
    SHADER_STRAUSS: 1,
    SHADER_ANISOTROPIC: 7,
    SHADER_TRANSLUCENT: 5,
}
# Strauss has no specular level: its highlight follows from the other two values.
SPECULAR_LEVEL_IDS = {
    SHADER_PHONG: 9,
    SHADER_BLINN: 9,
    SHADER_METAL: 9,
    SHADER_OREN_NAYAR_BLINN: 6,
    SHADER_ANISOTROPIC: 5,
    SHADER_TRANSLUCENT: 6,
}
DEFAULT_GLOSSINESS, DEFAULT_SPECULAR_LEVEL = 0.1, 0.0

# Self-illumination: (use color, amount, color). Strauss has none.
SELF_ILLUM_IDS = {
    SHADER_PHONG: (6, 7, 8),
    SHADER_BLINN: (6, 7, 8),
    SHADER_METAL: (6, 7, 8),
    SHADER_OREN_NAYAR_BLINN: (13, 4, 3),
    SHADER_ANISOTROPIC: (14, 6, 3),
    SHADER_TRANSLUCENT: (13, 4, 3),
}


class MapSlots(NamedTuple):
    """Texmaps slots of a Standard material; None for a map the shader does not have."""

    diffuse: int = 1
    metal: int | None = None
    level: int | None = 3
    gloss: int = 4
    self_illum: int | None = 5
    opacity: int = 6
    bump: int = 8


# Every shader has its own order: "Map Channels for Standard Material Shaders" in
# the MAXScript help, counted from 0. Blinn, Phong and Metal share the first one.
SHADER_SLOTS = {
    SHADER_OREN_NAYAR_BLINN: MapSlots(level=4, gloss=3, bump=10),
    SHADER_TRANSLUCENT: MapSlots(level=4, gloss=3, bump=10),
    SHADER_ANISOTROPIC: MapSlots(level=4, gloss=5, self_illum=8, opacity=9, bump=11),
    SHADER_STRAUSS: MapSlots(diffuse=0, metal=2, level=None, gloss=1, self_illum=None, opacity=3, bump=5),
}
# Before the shaders, the slots followed the ID_ constants of the SDK.
LEGACY_SLOTS = MapSlots(level=4, gloss=3)


def get_shader_fraction(values, index, label, default):
    """A shader value limited to 0-1; one driven by a controller becomes ``default``."""
    value = values.get(index)
    if not isinstance(value, float):
        note("Material", "animated %s is not imported; the default is used" % label)
        return default
    return min(max(value, 0.0), 1.0)


def set_standard_gloss(material, shader, parameter):
    """Highlight of a Standard material, and the color and metalness of Strauss."""
    uid = get_guid(shader)
    values = max_texmaps.paramblock2_params(parameter)
    if uid in GLOSSINESS_IDS:
        material.set('shinines', get_shader_fraction(values, GLOSSINESS_IDS[uid], "glossiness", DEFAULT_GLOSSINESS))
    else:
        material.set('shinines', DEFAULT_GLOSSINESS)
    if uid in SPECULAR_LEVEL_IDS:
        material.set('glossines', get_shader_fraction(values, SPECULAR_LEVEL_IDS[uid], "specular level",
                                                      DEFAULT_SPECULAR_LEVEL))
    if uid == SHADER_STRAUSS:
        # 0 color, 1 glossiness, 2 metalness; it has no ambient or specular color.
        material.set('diffuse', values.get(0))
        material.set('metallic', values.get(2))
        material.set('ambient', None)
        material.set('specular', None)


def set_self_illumination(material, use_color, amount, color):
    """Emission of a material with a self-illumination color or amount.

    With "use color" on, 3ds Max adds ``color`` and ignores the amount. With
    it off, the material shines in its diffuse color, map included, by
    ``amount`` (1.0 = 100%), and a leftover color is ignored.
    """
    if use_color:
        if color is not None and any(value > 0.0 for value in color):
            material.set('emissive', color)
            material.set('emission_strength', 1.0)
    elif amount is not None and amount > 0.0:
        material.set('emissive', material.get('diffuse', (0.8, 0.8, 0.8)))
        material.set('emission_strength', amount)
        material.set('emission_from_base', True)


def set_standard_self_illumination(material, texmaps, slots, shader, parameter):
    """Self-illumination of a Standard material with a ParamBlock2 shader."""
    ids = SELF_ILLUM_IDS.get(get_guid(shader))
    if ids is None:
        return
    values = max_texmaps.paramblock2_params(parameter)
    use_color, amount, color = (values.get(index) for index in ids)
    if set_self_illumination_map(material, texmaps, slots.self_illum, use_color, amount, color):
        return
    if use_color is not None and (color if use_color else amount) is None:
        note("Material", "animated self-illumination is not imported")
    set_self_illumination(material, use_color, amount, color)


def set_self_illumination_map(material, texmaps, slot, use_color, amount, color):
    """Self-illumination of a Standard material with a map; False when there is none.

    The map replaces the color or, with "use color" off, the amount of the
    diffuse color, by the amount of its slot.
    """
    texmap = get_texmap_slot(texmaps, slot)
    mix = min(get_texmap_amount(texmaps, slot), 1.0) if texmap is not None else 0.0
    if mix <= 0.0:
        return False
    info = texmap_info(texmap)
    path = texmap_path(info)
    if path is None:
        note("Material", "self-illumination map is not imported; the material does not glow")
        return True
    amount = amount or 0.0
    if use_color:
        key = 'emitmap'
        material.set(key, path)
        mix = set_emission_color(material, info.mix, color, mix)
        material.set('emission_strength', 1.0)
    else:
        key = 'glowmap'
        if not set_number_map(material, key, path, info.mono, info.mix):
            set_self_illumination(material, use_color, amount + (1.0 - amount) * mix, color)
            return True
        material.set('emissive', material.get('diffuse', (0.8, 0.8, 0.8)))
        material.set('emission_strength', amount)
        material.set('emission_from_base', True)
    material.set(key + '_amount', mix)
    set_placement(material, key, info)
    return True


def set_emission_color(material, mix, color, amount=1.0):
    """Keep the color that shows beside an emission map; return the share of the map.

    That is the ``mix`` of a TexmapInfo and, where the amount of the slot is
    below 1, the material's own ``color``.
    """
    if mix is not None:
        shade, weight = mix
        rest = weight * amount + 1.0 - amount
        color = max_texmaps.blend_colors(shade, color or (0.0, 0.0, 0.0), (1.0 - amount) / rest)
        amount = 1.0 - rest
    material.set('emissive', color)
    return amount


def get_map_image(texmap):
    """(path, number channel, mixed color) of a renderer material's map; the path is None if it is not read."""
    info = texmap_info(texmap)
    return texmap_path(info) or get_legacy_bitmap_path(texmap), info and info.mono, info and info.mix


def set_emission_maps(material, weight_map, color_map):
    """Let maps replace the weight and the color of an emission that is set already.

    A map is None or what ``get_map_image`` returns. One that is not read
    leaves the material dark, as its value would be the wrong one.
    """
    if any(found is not None and found[0] is None for found in (weight_map, color_map)):
        note("Material", "emission map is not imported; the material does not glow")
        material.set('emission_strength', 0.0)
        return
    if weight_map is not None and set_number_map(material, 'glowmap', *weight_map):
        material.set('glowmap_scale', material.get('emission_strength'))
    if color_map is not None:
        path, _, *mix = color_map
        material.set('emitmap', path)
        if any(mix):
            material.set('emitmap_amount', set_emission_color(material, mix[0], None))


def get_standard_material(refs):
    material = None
    try:
        if (len(refs) > 2):
            texmaps = refs[1]
            colors = refs[2]
            material = Material()
            parameter = get_references(colors)[0]
            slots = SHADER_SLOTS.get(get_guid(colors), MapSlots())
            set_diffuse_map(material, get_texmap_slot(texmaps, slots.diffuse))
            set_bump(material, texmaps, slots.bump)
            material.set('ambient', get_color(parameter, 0x00))
            material.set('diffuse', get_color(parameter, 0x01))
            material.set('specular', get_color(parameter, 0x02))
            set_standard_gloss(material, colors, parameter)
            set_standard_self_illumination(material, texmaps, slots, colors, parameter)
            parablock = refs[4]  # ParameterBlock2
            material.set('refraction', get_value(parablock, 0x06))
            material.set('opacity', get_value(parablock, 0x01))
            set_number_maps(material, texmaps, slots)
    except Exception as exc:
        note("Material", "StandardMtl could not be read: %s" % exc)
    return material


def set_value_map(material, key, found, label, value_key, full=1.0):
    """Let a map, given as for ``set_emission_maps``, replace a number.

    ``full`` is the number for a map that is 1 everywhere.
    """
    if found is None:
        return
    if found[0] is None:
        note("Material", "%s map is not imported; the value is used" % label)
    elif not set_number_map(material, key, *found):
        material.set(value_key, full)


def get_arnold_path(chunk):
    """The file of the image shader on an Arnold socket, or None for another shader."""
    try:
        return get_texmap(chunk)
    except (AttributeError, IndexError, TypeError):
        return None


def get_standard_surface(arnold):
    material = None
    try:
        if (len(arnold) >= 2):
            shader = arnold[1]
            material = Material()
            shadertree = get_references(shader)
            maps = {}
            for shade in shadertree:
                socket_name = next(
                    (sk.data.decode("UTF-16", "ignore") for sk in shade.children if sk.types == 1), None)
                if socket_name == "base_color":
                    socket_color = next(
                        (get_parameter(sk, 1) for sk in shade.children if sk.types == 3), (0.0, 0.0, 0.0))
                    material.set('diffuse', socket_color)
                elif socket_name == "specular_color":
                    socket_color = next(
                        (get_parameter(sk, 1) for sk in shade.children if sk.types == 3), (0.0, 0.0, 0.0))
                    material.set("specular", socket_color)
                elif socket_name == "emission_color":
                    socket_color = next(
                        (get_parameter(sk, 1) for sk in shade.children if sk.types == 3), (0.0, 0.0, 0.0))
                    material.set("emissive", socket_color)
                elif socket_name == "emission":  # the weight, 0 by default
                    material.set("emission_strength", next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.0))
                elif socket_name in {"emission.shader", "emission_color.shader", "metalness.shader"}:
                    linked = next((ref for ref in get_references(shade) if ref is not None), None)
                    if linked is not None:
                        maps[socket_name] = (get_arnold_path(linked), None)
                elif socket_name == "specular_roughness":
                    socket_value = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.2)
                    material.set("shinines", 1.0 - socket_value)
                elif socket_name == "specular":
                    socket_color = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.0)
                    material.set("glossines", socket_color)
                elif socket_name == "metalness":
                    socket_color = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.0)
                    material.set("metallic", socket_color)
                elif socket_name == "opacity":
                    socket_color = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 0.0)
                    material.set("opacity", socket_color)
                elif socket_name == "specular_IOR":
                    socket_color = next(
                        (get_parameter(sk, 2) for sk in shade.children if sk.types == 3), 1.45)
                    material.set("refraction", socket_color)
                elif socket_name == "base_color.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        bitmap = get_texmap(mtldata[0])
                        if bitmap:
                            material.set('bitmap', bitmap)
                elif socket_name == "specular_color.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        specmap = get_texmap(mtldata[0])
                        if specmap:
                            material.set('glossmap', specmap)
                elif socket_name == "specular_roughness.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        shinmap = get_texmap(mtldata[0])
                        if shinmap:
                            material.set('shinmap', shinmap)
                elif socket_name == "opacity.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        opacmap = get_texmap(mtldata[0])
                        if opacmap:
                            material.set('transmap', opacmap)
                elif socket_name == "normal.shader":
                    mtldata = get_references(shade)
                    if mtldata:
                        normalmap = get_texmap(mtldata[0])
                        if normalmap:
                            material.set('normalmap', normalmap)
            set_value_map(material, 'metalmap', maps.get("metalness.shader"), "metalness", 'metallic')
            weight_map, color_map = maps.get("emission.shader"), maps.get("emission_color.shader")
            if weight_map is not None:
                material.set("emission_strength", 1.0)
            if material.get("emission_strength"):
                set_emission_maps(material, weight_map, color_map)
    except Exception as exc:
        note("Material", "StandardSurface could not be read: %s" % exc)
    return material


# Physical Material: emission weight, color, luminance in cd/m2 and temperature,
# and the map slots of the weight and the color.
PHYS_EMISSION, PHYS_EMIT_COLOR, PHYS_EMIT_LUMINANCE, PHYS_EMIT_KELVIN = 50, 51, 52, 54
PHYS_EMISSION_MAPS = (16, 17)
# The default luminance, which is also the luminance 3ds Max gives to 100%
# self-illumination (the "Physical Scale" of its exposure controls).
PHYS_UNIT_LUMINANCE = 1500.0


def is_physical_map_on(values, slot):
    """The switch of a map: 150-170 for the generic maps 0-20, 180-183 for the special maps 21-24."""
    return values.get(slot + (150 if slot <= 20 else 159), 1) != 0


def get_physical_map(values, textures, slot):
    """``get_map_image`` of a map slot, or None when it is empty or switched off."""
    texmap = textures.get(slot)
    return get_map_image(texmap) if texmap is not None and is_physical_map_on(values, slot) else None


def set_physical_emission(material, block, textures):
    """Emission of a Physical Material; its weight is 0 and its color white by default."""
    values = max_texmaps.paramblock2_params(block)
    weight_map, color_map = (get_physical_map(values, textures, slot) for slot in PHYS_EMISSION_MAPS)
    weight = values.get(PHYS_EMISSION, 0.0) if weight_map is None else 1.0
    strength = weight * values.get(PHYS_EMIT_LUMINANCE, PHYS_UNIT_LUMINANCE) / PHYS_UNIT_LUMINANCE
    color = values.get(PHYS_EMIT_COLOR, (1.0, 1.0, 1.0))
    if strength <= 0.0 or (color_map is None and not any(color)):
        return
    kelvin = values.get(PHYS_EMIT_KELVIN, 6500.0)
    if abs(kelvin - 6500.0) > 1.0:
        note("Material", "emission color temperature of %d K is not applied" % kelvin)
    material.set('emissive', color)
    material.set('emission_strength', strength)
    set_emission_maps(material, weight_map, color_map)


# Physical Material: reflectivity, roughness and its "inverted" switch,
# metalness and transparency, and the map slots of roughness, metalness and cutout.
PHYS_REFLECTIVITY, PHYS_ROUGHNESS, PHYS_ROUGHNESS_INV, PHYS_METALNESS, PHYS_TRANSPARENCY = 3, 4, 5, 6, 30
PHYS_ROUGHNESS_MAP, PHYS_METALNESS_MAP, PHYS_CUTOUT_MAP = 4, 5, 24


def set_physical_surface(material, block, textures):
    """Roughness, metalness, reflectivity and transparency of a Physical Material."""
    values = max_texmaps.paramblock2_params(block)
    roughness = values.get(PHYS_ROUGHNESS, 0.0)
    inverted = bool(values.get(PHYS_ROUGHNESS_INV))
    if inverted:
        roughness = 1.0 - roughness
        material.set('shinmap_inverted', True)
    material.set('shinines', 1.0 - roughness)
    set_value_map(material, 'shinmap', get_physical_map(values, textures, PHYS_ROUGHNESS_MAP),
                  "roughness", 'shinines', full=float(inverted))
    material.set('metallic', values.get(PHYS_METALNESS, 0.0))
    set_value_map(material, 'metalmap', get_physical_map(values, textures, PHYS_METALNESS_MAP),
                  "metalness", 'metallic')
    # Full reflectivity is the plain Fresnel reflection, 0.5 in Blender.
    material.set('glossines', 0.5 * values.get(PHYS_REFLECTIVITY, 1.0))
    # Transparency refracts, so it is no opacity; that comes from the cutout map.
    material.set('transmission', values.get(PHYS_TRANSPARENCY, 0.0))


def get_physical_material(phys):
    material = None
    try:
        colors = phys[0]
        material = Material()
        textures = get_reference(colors)
        values = max_texmaps.paramblock2_params(colors)

        def read_map(index, label, rest="the value is used"):
            if not is_physical_map_on(values, index):
                return None
            try:
                return get_noted_bitmap(textures.get(index), label, rest)
            except Exception as exc:
                # The other maps and the colors are still read.
                note("Material", "PhysicalMtl map %d could not be read: %s" % (index, exc))
                return None

        bitmap = read_map(1, "base color", "the color is used")
        glossmap = read_map(2, "reflectivity")
        normalmap = read_map(21, "bump", "the surface is smooth")
        transmap = read_map(PHYS_CUTOUT_MAP, "cutout", "the material is opaque")
        material.set('diffuse', get_rgb(colors, 0x02))
        material.set('specular', get_rgb(colors, 0x0A))
        set_physical_surface(material, colors, textures)
        set_physical_emission(material, colors, textures)
        if (bitmap is not None):
            material.set('bitmap', bitmap)
        if (glossmap is not None):
            material.set('glossmap', glossmap)
        if (transmap is not None):
            cutout = texmap_info(textures.get(PHYS_CUTOUT_MAP))
            set_number_map(material, 'transmap', transmap, cutout and cutout.mono)
        if (normalmap is not None):
            material.set('normalmap', normalmap)
    except Exception as exc:
        note("Material", "PhysicalMtl could not be read: %s" % exc)
    return material


def set_raytrace_luminosity(material, block):
    """Luminosity of a Raytrace material: 7 color, 8 amount, 9 "use color" (0x0104)."""
    values = get_paramblock_values(block)
    use_color = True
    for entry in block.children:
        flag = entry.get_first(0x0104) if entry.types == 0x0002 else None
        if flag is not None and entry.get_first(0x0003).data == struct.pack("<i", 9):
            use_color = any(flag.data)
    set_self_illumination(material, use_color, values.get(8), values.get(7))


def get_raytrace_material(rays):
    material = None
    try:
        if (len(rays) >= 2):
            colors = rays[0]
            texmap = rays[2]
            material = Material()
            parameter = get_references(texmap)[0]
            attributes = get_references(parameter)[0]
            properties = get_references(attributes)
            for color in colors.children:
                if (color.types == 0x2) and color.get_first(0x3).data[0] == 0:
                    material.set('ambient', color.get_first(0x102).data)
                if (color.types == 0x2) and color.get_first(0x3).data[0] == 3:
                    material.set('diffuse', color.get_first(0x102).data)
                if (color.types == 0x2) and color.get_first(0x3).data[0] == 14:
                    material.set('specular', color.get_first(0x102).data)
            set_raytrace_luminosity(material, colors)
            # 14 specular color, 15 specular level, 16 glossiness, 17 soften
            values = get_paramblock_values(colors)
            material.set('glossines', min(max(values.get(15, 0.5), 0.0), 1.0))
            material.set('shinines', min(max(values.get(16, 0.4), 0.0), 1.0))
    except Exception as exc:
        note("Material", "RaytraceMtl could not be read: %s" % exc)
    return material


# VRayMtl keeps map i in reference 7 + i. Its block in reference 4 holds a switch
# for each, 0x96 + i, and an amount in percent, 0xC8 + i.
VRAY_FIRST_MAP, VRAY_MAP_BLOCK, VRAY_MAP_ON, VRAY_MAP_AMOUNT = 7, 4, 0x96, 0xC8
VRAY_DIFFUSE, VRAY_REFLECTION, VRAY_BUMP, VRAY_GLOSSINESS, VRAY_OPACITY, VRAY_SELF_ILLUM = 0, 1, 3, 4, 12, 17
# The other maps, which are not imported. Those after 17 are not known by name.
VRAY_OTHER_MAPS = {2: "refraction", 5: "refraction glossiness", 6: "displacement", 7: "environment",
                   8: "translucency", 9: "refraction IOR", 10: "highlight glossiness", 11: "reflection IOR",
                   13: "roughness", 14: "anisotropy", 15: "anisotropy rotation", 16: "fog color"}


def get_vray_maps(vray):
    """{index: (map, amount)} of the maps a VRayMtl uses; an amount of 1.0 is 100%."""
    values = max_texmaps.paramblock2_params(vray.get(VRAY_MAP_BLOCK))
    maps = {}
    for reference, texmap in sorted(vray.items()):
        index = reference - VRAY_FIRST_MAP
        if index < 0 or texmap is None or get_super_id(texmap) != max_texmaps.TEXMAP_SUPER_ID:
            continue
        amount = values.get(VRAY_MAP_AMOUNT + index, 30.0 if index == VRAY_BUMP else 100.0) / 100.0
        if values.get(VRAY_MAP_ON + index, 1) and amount:
            maps[index] = texmap, amount
    return maps


def set_vray_self_illumination(material, block, color_map=None):
    """Self-illumination of a VRayMtl: 0x51 color, 0x53 multiplier. A map replaces the color."""
    values = max_texmaps.paramblock2_params(block)
    set_self_illumination(material, True, None, values.get(0x51) if color_map is None else (1.0, 1.0, 1.0))
    if material.get('emission_strength') is not None:
        material.set('emission_strength', values.get(0x53, 1.0))
    if color_map is not None:
        set_emission_maps(material, None, get_map_image(color_map))


def set_vray_reflection_map(material, texmap, amount):
    """The reflection map colors the highlight."""
    info = texmap_info(texmap)
    path = texmap_path(info)
    if path is None:
        note_unread_map("reflection", texmap)
        return
    if amount < 1.0 or info.tint is not None or info.mix is not None:
        note("Material", "the reflection map is used without its amount and the colors mixed into it")
    material.set('glossmap', path)
    set_placement(material, 'glossmap', info)


def set_vray_bump_map(material, texmap, amount):
    """The bump map: also a VRayNormalMap, whose first block refers to its image."""
    info = texmap_info(texmap)
    if info is None:
        block = next(iter(get_references(texmap)), None)
        image = texmap_info(next(iter(get_references(block)), None))
        if texmap_path(image) is not None:
            info = replace(image, normal_strength=1.0)
    set_bump_map(material, texmap, info, amount)


def get_vray_material(vray):
    material = Material()
    try:
        parameter = vray.get(1)
        maps = get_vray_maps(vray)
        material.set('diffuse', get_color(parameter, 0x01))
        material.set('specular', get_color(parameter, 0x02))
        material.set('shinines', get_value(parameter, 0x03))
        material.set('glossines', get_value(parameter, 0x06))
        material.set('metallic', get_value(parameter, 0x19))
        material.set('refraction', get_value(parameter, 0x09))
        material.set('opacity', 1.0 - get_value(parameter, 0x1D))
        set_vray_self_illumination(material, parameter, maps.pop(VRAY_SELF_ILLUM, (None,))[0])
        for index, read in ((VRAY_DIFFUSE, set_diffuse_map), (VRAY_REFLECTION, set_vray_reflection_map),
                            (VRAY_BUMP, set_vray_bump_map)):
            if index in maps:
                read(material, *maps.pop(index))
        for index, target in ((VRAY_GLOSSINESS, ('shinmap', 'shinines', 1.0, "reflection glossiness")),
                              (VRAY_OPACITY, ('transmap', 'opacity', 1.0, "opacity"))):
            if index in maps:
                texmap, amount = maps.pop(index)
                info = texmap_info(texmap)
                if info is not None and info.bitmap is texmap:
                    # Which channel V-Ray takes from an image is not known.
                    info = replace(info, mono=None)
                replace_number(material, target, info, min(amount, 1.0))
        if maps:
            names = [VRAY_OTHER_MAPS.get(index, "slot %d" % (index + 1)) for index in sorted(maps)]
            note("Material", "V-Ray maps not imported: %s" % ", ".join(names))
    except Exception as exc:
        note("Material", "VrayMtl could not be read: %s" % exc)
    return material


def get_corona_material(mtl):
    material = Material()
    try:
        corona = mtl[0].children
        parameter = get_reference(mtl[0])
        bitmap = get_noted_bitmap(parameter.get(0), "diffuse", "the color is used")
        shinmap = get_noted_bitmap(parameter.get(1), "glossiness")
        material.set('shinmap_inverted', True)  # a glossiness, as the value is
        glossmap = get_noted_bitmap(parameter.get(2), "reflection")
        transmap = get_noted_bitmap(parameter.get(5), "opacity")
        normal = get_references(parameter.get(6))
        material.set('diffuse', get_parameter(corona[0x03], 1))
        material.set('specular', get_parameter(corona[0x05], 1))
        material.set('shinines', get_parameter(corona[0x0D], 2))
        material.set('emissive', get_parameter(corona[0x08], 1))
        material.set('glossines', get_parameter(corona[0x0A], 2))
        material.set('metallic', get_parameter(corona[0x0E], 2))
        material.set('refraction', get_parameter(corona[0x3F], 2))
        material.set('opacity', 1.0 - get_parameter(corona[0x0B], 2))
        if (bitmap is not None):
            material.set('bitmap', bitmap)
        if (shinmap is not None):
            material.set('shinmap', shinmap)
        if (glossmap is not None):
            material.set('glossmap', glossmap)
        if (transmap is not None):
            material.set('transmap', transmap)
        if (normal and len(normal) > 0):
            values = normal[0].children
            refs = get_references(normal[0])
            if refs:
                normalmap = get_noted_bitmap(refs[0], "normal", "the surface is smooth")
                material.set('strength', get_parameter(values[0x03], 2))
                if (normalmap is not None):
                    material.set('normalmap', normalmap)
    except Exception as exc:
        note("Material", "CoronaMtl could not be read: %s" % exc)
    return material


def get_skinhair_material(mtl):
    material = Material()
    try:
        corona = mtl[0].children
        parameter = get_reference(mtl[0])
        bitmap = get_noted_bitmap(parameter.get(0), "diffuse", "the color is used")
        shinmap = get_noted_bitmap(parameter.get(1), "glossiness")
        material.set('shinmap_inverted', True)  # a glossiness, as the value is
        glossmap = get_noted_bitmap(parameter.get(5), "reflection")
        transmap = get_noted_bitmap(parameter.get(2), "opacity")
        normal = get_references(parameter.get(6))
        material.set('diffuse', get_parameter(corona[0x03], 1))
        material.set('specular', get_parameter(corona[0x0A], 1))
        material.set('shinines', get_parameter(corona[0x0C], 2))
        material.set('glossines', get_parameter(corona[0x08], 2))
        material.set('refraction', get_parameter(corona[0x0B], 2))
        material.set('opacity', 1.0 - get_parameter(corona[0x15], 2))
        if (bitmap is not None):
            material.set('bitmap', bitmap)
        if (shinmap is not None):
            material.set('shinmap', shinmap)
        if (glossmap is not None):
            material.set('glossmap', glossmap)
        if (transmap is not None):
            material.set('transmap', transmap)
        if (normal and len(normal) > 0):
            values = normal[0].children
            refs = get_references(normal[0])
            if refs:
                normalmap = get_noted_bitmap(refs[0], "normal", "the surface is smooth")
                material.set('strength', get_parameter(values[0x03], 2))
                if (normalmap is not None):
                    material.set('normalmap', normalmap)
    except Exception as exc:
        note("Material", "CoronaSkinMtl could not be read: %s" % exc)
    return material


def get_corophysical_material(mtl):
    material = Material()
    try:
        corona = mtl[0].children
        parameter = get_reference(mtl[0])
        ambient = get_references(parameter.get(0))
        color = get_references(parameter.get(2))
        bitmap = get_bitmap(ambient[0])
        if bitmap is None:
            bitmap = get_noted_bitmap(parameter.get(0), "base color", "the color is used")
        shinmap = get_noted_bitmap(parameter.get(18), "roughness")
        specmap = get_bitmap(get_reference(color[0]).get(0)) if color else None
        normal = get_references(parameter.get(20))
        material.set('diffuse', get_parameter(corona[0x52], 1))
        material.set('specular', get_parameter(corona[0x09], 1))
        material.set('shinines', 1.0 - get_parameter(corona[0x0F], 2))
        material.set('glossines', get_parameter(corona[0x3B], 2))
        material.set('metallic', get_parameter(corona[0x56], 2))
        material.set('refraction', get_parameter(corona[0x1B], 2))
        material.set('opacity', get_parameter(corona[0x36], 2))
        if (bitmap is not None):
            material.set('bitmap', bitmap)
        if (shinmap is not None):
            material.set('shinmap', shinmap)
        if (specmap is not None):
            material.set('glossmap', specmap)
        if (normal and len(normal) > 0):
            values = normal[0].children
            material.set('strength', get_parameter(values[0x03], 2))
            refs = get_references(normal[0])
            if refs:
                normalmap = get_noted_bitmap(refs[0], "normal", "the surface is smooth")
                if (normalmap is not None):
                    material.set('normalmap', normalmap)
    except Exception as exc:
        note("Material", "CoronaPhysicalMtl could not be read: %s" % exc)
    return material


def get_legacy_material(mtl):
    material = None
    try:
        if (len(mtl) > 1):
            colors = mtl[0]
            texmap = mtl[1]
            material = Material()
            color = colors.children
            parameter = get_reference(texmap)
            bitmap = parameter.get(3)
            material.set('ambient', color[2].get_first(0x102).data)
            material.set('diffuse', color[3].get_first(0x102).data)
            material.set('specular', color[4].get_first(0x102).data)
            material.set('glossines', get_float(color[5].get_first(0x100).data)[0])
            material.set('shinines', 1.0 - get_float(color[6].get_first(0x100).data)[0])
            material.set('opacity', 1.0 - get_float(color[7].get_first(0x100).data)[0])
            if (bitmap is not None):
                texchunk = bitmap.get_first(0x5010)
                if texchunk:
                    namechunk = texchunk.get_first(0x1230)
                    if namechunk:
                        material.set('bitmap', namechunk.data)
    except:
        pass
    return material


LEGACY_PARAMBLOCK = 0x0008  # IParamBlock (pre-ParamBlock2)
LEGACY_BITMAP = 0x0240  # Bitmap texture
LEGACY_TEXMAPS = 0x1200  # StdMtl Texmaps container

# StdMtl Texmaps slots: keyed reference 2 * slot + 1 is the map, 2 * slot
# its amount controller. Bit ``slot`` of chunk 0x5003 switches a map on;
# chunk 0x5100 + slot caches the amount and is saved only when it is not 1.0.
# MapSlots tells which map a slot holds.
TEXMAP_ENABLED = 0x5003
TEXMAP_AMOUNT = 0x5100


def get_paramblock_values(pblock):
    """Return {index: value} from a legacy IParamBlock's inline values.

    Each parameter is a 0x0002 container holding its index (0x0003) and one
    inline value: float 0x0100, int 0x0101, or Point3/colour 0x0102.
    Parameters driven by a controller carry no inline value and are omitted.
    """
    values = {}
    if pblock is None:
        return values
    for entry in pblock.children:
        if entry.types != 0x0002 or not getattr(entry, "children", None):
            continue
        index_chunk = entry.get_first(0x0003)
        if index_chunk is None or len(index_chunk.data) < 4:
            continue
        index = struct.unpack_from("<i", index_chunk.data)[0]
        for child in entry.children:
            data = child.data
            if child.types == 0x0100 and isinstance(data, bytes) and len(data) >= 4:
                values[index] = struct.unpack_from("<f", data)[0]
            elif child.types == 0x0101 and isinstance(data, bytes) and len(data) >= 4:
                values[index] = struct.unpack_from("<i", data)[0]
            elif child.types == 0x0102 and isinstance(data, tuple) and len(data) >= 3:
                values[index] = tuple(data[:3])
    return values


def get_legacy_bitmap_path(bitmap):
    """Return the stored file path of a Bitmap texmap, legacy or ParamBlock2."""
    if bitmap is None:
        return None
    if get_guid(bitmap) == LEGACY_BITMAP:
        info = bitmap.get_first(0x5010)
        name = info.get_first(0x1230) if info is not None else None
        if name is not None and isinstance(name.data, str) and name.data:
            return name.data
    try:
        return get_bitmap(bitmap)
    except Exception:
        return None


def texmap_info(texmap):
    """Follow RGB Tint, Normal Bump, Mix and Color Correction to their image; decode a Checker."""
    return max_texmaps.resolve(texmap, get_guid, get_super_id, get_references, get_paramblock_values)


def texmap_path(info):
    """Stored file path of the Bitmap a TexmapInfo leads to, or None."""
    if info is None or info.bitmap is None:
        return None
    return get_legacy_bitmap_path(info.bitmap)


def note_unread_map(label, texmap, rest="the color is used"):
    """Report a map of the material that gives no image; ``texmap`` may be None."""
    if texmap is None:
        return
    name = get_cls_name(texmap).strip("'")
    if get_guid(texmap) in {max_texmaps.BITMAP, max_texmaps.VRAY_BITMAP}:
        note("Material", "%s map (%s) names no image; %s" % (label, name, rest))
    else:
        note("Material", "%s map (%s) is not imported; %s" % (label, name, rest))


def get_noted_bitmap(texmap, label, rest="the value is used"):
    """``get_bitmap`` of a renderer material's map, reported when it gives no image."""
    path = get_bitmap(texmap)
    if path is None:
        note_unread_map(label, texmap, rest)
    return path


def set_diffuse_map(material, texmap, amount=1.0):
    """Keep the map of the base color: an image with its tint and mix, or a Checker.

    It replaces the diffuse color, which must be set for an ``amount`` below 1.
    """
    if texmap is None:
        return
    info = texmap_info(texmap)
    path = texmap_path(info)
    if path is None and (info is None or info.checker is None):
        note_unread_map("diffuse", texmap)
        return
    if amount < 1.0:
        info = max_texmaps.mix_color(info, material.get('diffuse', (0.8, 0.8, 0.8)), 1.0 - amount)
    material.set('bitmap', path)
    material.set('tint', info.tint)
    material.set('mix', info.mix)
    material.set('checker', info.checker)
    set_placement(material, 'bitmap', info)


def set_placement(material, key, info):
    """Keep the placement of the Bitmap behind map ``key`` as ``key + '_placement'``."""
    placement = info.placement if info is not None else None
    if placement is not None and texmap_path(info) is not None:
        material.set(key + '_placement', placement)


def apply_placement(shader, material, key, image_node, obj=None):
    """Map ``image_node`` through the placement kept for ``key``.

    A map channel other than 1 is used by name when ``obj`` has it.
    """
    placement = material.get(key + '_placement')
    if placement is None:
        return
    uv_map = ""
    if placement.channel != 1:
        name = uv_map_name(placement.channel)
        layers = getattr(getattr(obj, 'data', None), 'uv_layers', None)
        if layers is not None and name in layers:
            uv_map = name
        else:
            note("Texmap", "map channel %d of %s is missing; channel 1 used" % (placement.channel, key))
    max_texmaps.add_placement(shader.material.node_tree, image_node, placement, uv_map)


def get_texmap_slot(texmaps, slot):
    """Return the map in a StdMtl Texmaps slot, or None when it is empty or off."""
    if slot is None or texmaps is None or get_guid(texmaps) != LEGACY_TEXMAPS:
        return None
    mask = texmaps.get_first(TEXMAP_ENABLED)
    if mask is not None and isinstance(mask.data, bytes) and len(mask.data) >= 4:
        if not (struct.unpack_from("<I", mask.data)[0] >> slot) & 1:
            return None
    return get_reference(texmaps).get(2 * slot + 1)


def get_texmap_amount(texmaps, slot):
    """The amount of a StdMtl Texmaps slot (1.0 = 100%)."""
    chunk = texmaps.get_first(TEXMAP_AMOUNT + slot) if texmaps is not None else None
    if chunk is not None and isinstance(chunk.data, bytes) and len(chunk.data) == 4:
        value = struct.unpack("<f", chunk.data)[0]
        if math.isfinite(value):
            return value
    return 1.0


# Maps that replace a number: the MapSlots field, the Material keys of the map and
# of the number, the number's default, and its name in notes.
NUMBER_MAPS = (
    ('metal', 'metalmap', 'metallic', 0.0, "metalness"),
    ('level', 'levelmap', 'glossines', 0.0, "specular level"),
    ('gloss', 'shinmap', 'shinines', DEFAULT_GLOSSINESS, "glossiness"),
    ('opacity', 'transmap', 'opacity', 1.0, "opacity"),
)


def set_number_map(material, key, path, mono, mix=None):
    """Keep map ``key``, the channel its Bitmap gives and a color mixed into it.

    False when the channel is always 1.
    """
    if mono == max_texmaps.OPAQUE:
        return False
    material.set(key, path)
    material.set(key + '_mix', mix)
    if mono is not None:
        material.set(key + '_alpha', mono == max_texmaps.ALPHA)
    return True


def set_number_maps(material, texmaps, slots):
    """Keep the maps of the metalness, the specular level, the glossiness and the opacity.

    A map replaces the value by the amount of its slot, all of it at 100%. Call
    it when the values are set.
    """
    for field, key, value_key, default, label in NUMBER_MAPS:
        slot = getattr(slots, field)
        texmap = get_texmap_slot(texmaps, slot)
        if texmap is None:
            continue
        amount = min(get_texmap_amount(texmaps, slot), 1.0)
        if amount > 0.0:
            replace_number(material, (key, value_key, default, label), texmap_info(texmap), amount)


def replace_number(material, target, info, amount):
    """Let the map ``info`` replace a number by ``amount``; ``target`` is a row of NUMBER_MAPS without its slot."""
    key, value_key, default, label = target
    path = texmap_path(info)
    if path is None and key == 'transmap' and material.get(value_key) == 0.0:
        # The map replaces this 0, which would hide the object without it.
        material.set(value_key, 1.0)
        note("Material", "opacity map is not imported; the material is opaque")
    elif path is None:
        note("Material", "%s map is not imported; the value is used" % label)
    elif set_number_map(material, key, path, info.mono, info.mix):
        material.set(key + '_amount', amount)
        material.set(key + '_inverted', key == 'shinmap')
        set_placement(material, key, info)
    else:
        value = material.get(value_key, default)
        material.set(value_key, value + (1.0 - value) * amount)


def set_bump(material, texmaps, slot):
    """Keep the bump slot of a Standard material."""
    texmap = get_texmap_slot(texmaps, slot)
    set_bump_map(material, texmap, texmap_info(texmap), get_texmap_amount(texmaps, slot))


def set_bump_map(material, texmap, info, amount):
    """Keep a bump map: a Normal Bump as a normal map, an image as a height map.

    3ds Max scales both by the slot amount.
    """
    path = texmap_path(info)
    if path is None:
        note_unread_map("bump", texmap, "the surface is smooth")
        return
    if info.mix is not None:
        amount *= 1.0 - info.mix[1]  # a plain color has no slope
    if info.normal_strength is not None:
        key = 'normalmap'
        material.set('strength', info.normal_strength * amount)
    else:
        key = 'bumpmap'
        material.set('bump_amount', amount)
    material.set(key, path)
    set_placement(material, key, info)


def get_legacy_standard_material(refs):
    """Decode a 3ds Max 2-4 Standard material: IParamBlock + Texmaps.

    ParamBlock indices: 0 ambient, 1 diffuse, 2 specular, 3 shininess,
    4 shininess strength, 5 self-illumination, 6 opacity, 10 IOR.
    """
    values = get_paramblock_values(refs[0])
    texmaps = refs[1] if len(refs) > 1 else None
    material = Material()
    diffuse = values.get(1)
    material.set('ambient', values.get(0))
    material.set('diffuse', diffuse)
    material.set('specular', values.get(2))
    material.set('shinines', values.get(3))
    strength = values.get(4)
    if strength is not None:
        material.set('glossines', min(max(strength, 0.0), 1.0))
    opacity = values.get(6)
    if opacity is not None:
        material.set('opacity', min(max(opacity, 0.0), 1.0))
    if not set_self_illumination_map(material, texmaps, LEGACY_SLOTS.self_illum, False, values.get(5), None):
        set_self_illumination(material, False, values.get(5), None)
    ior = values.get(10)
    if ior is not None and ior > 0.0:
        material.set('refraction', ior)
    set_diffuse_map(material, get_texmap_slot(texmaps, LEGACY_SLOTS.diffuse))
    set_number_maps(material, texmaps, LEGACY_SLOTS)
    set_bump(material, texmaps, LEGACY_SLOTS.bump)
    return material


def get_arch_material(ad):
    material = Material()
    try:
        material.set('diffuse', get_rgb(ad, 0x1A))
        material.set('specular', get_color(ad, 0x05))
        material.set('shinines', get_value(ad, 0x0B))
    except:
        pass
    return material


def get_multi_material_ids(parameter_block, count):
    if parameter_block is None:
        return list(range(count))

    for chunk in parameter_block.children:
        if chunk.types == 0x000A:
            header_size = 11
        elif chunk.types == 0x000E:
            header_size = 15
        else:
            continue
        if not isinstance(chunk.data, bytes) or len(chunk.data) < header_size + 4:
            continue

        _, parameter_type = struct.unpack_from("<HH", chunk.data)
        if parameter_type != 0x0801:
            continue
        stored_count = struct.unpack_from("<I", chunk.data, header_size)[0]
        if stored_count != count:
            continue

        offset = header_size + 4
        material_ids = []
        for _ in range(stored_count):
            if offset + 5 > len(chunk.data):
                material_ids = []
                break
            material_id = struct.unpack_from("<i", chunk.data, offset + 1)[0]
            if material_id <= 0:
                material_ids = []
                break
            material_ids.append(material_id - 1)
            offset += 5
        if material_ids:
            return material_ids

    return list(range(count))


class MaterialSlotMap(dict):
    """Material-ID to slot mapping; ``cycle`` is set for dense ID tables."""

    cycle = None


def remap_material_indices(indices, slot_map):
    indices = np.asarray(indices, dtype=np.int32)
    if not len(indices) or not slot_map:
        return indices

    fallback = slot_map.get(0, min(slot_map.values()))
    remapped = np.full(indices.shape, fallback, dtype=np.int32)
    missing = []
    cycle = getattr(slot_map, "cycle", None)
    for material_id in np.unique(indices):
        slot = slot_map.get(int(material_id))
        if slot is None and cycle:
            # Dense Multi/Sub materials repeat: face ID n uses sub-material
            # n modulo the sub-material count.
            slot = slot_map.get(int(material_id) % cycle)
        if slot is None:
            missing.append(int(material_id))
        else:
            remapped[indices == material_id] = slot
    if missing:
        note(
            "Material",
            "no Multi/Sub material for face IDs %s"
            % ", ".join(str(material_id + 1) for material_id in missing),
        )
    return remapped


def adjust_multi_material(resolver, obj, mat):
    references = get_references(mat)
    parameter_block = references[0] if references and get_guid(references[0]) == 0x82 else None
    count_chunk = mat.get_first(0x4002)
    if (
        count_chunk is None
        or not isinstance(count_chunk.data, bytes)
        or len(count_chunk.data) < 4
    ):
        count = len(references) - (1 if parameter_block is not None else 0)
    else:
        count = struct.unpack_from("<I", count_chunk.data)[0]

    submaterials = references[1:] if parameter_block is not None else references
    material_ids = get_multi_material_ids(parameter_block, count)
    slot_map = MaterialSlotMap()
    if count and material_ids == list(range(count)):
        slot_map.cycle = count
    for index in range(count):
        material_id = material_ids[index]
        submaterial = submaterials[index] if index < len(submaterials) else None
        before = len(obj.data.materials)
        nested_map = (
            adjust_material(resolver, obj, submaterial)
            if submaterial is not None
            else None
        )
        if len(obj.data.materials) == before:
            placeholder_name = "BlenderMax Missing Material %d" % (material_id + 1)
            placeholder = bpy.data.materials.get(placeholder_name)
            if placeholder is None:
                placeholder = bpy.data.materials.new(placeholder_name)
            obj.data.materials.append(placeholder)
        slot = (
            nested_map.get(material_id, before)
            if isinstance(nested_map, dict)
            else before
        )
        slot_map.setdefault(material_id, slot)
    return slot_map


def remember_slot_map(obj, slot_map):
    """Keep a Multi/Sub-Object slot map for modifiers that set material IDs."""
    if obj is not None and isinstance(slot_map, dict):
        material_slot_maps[obj.as_pointer()] = slot_map
    return slot_map


MATERIAL_MAPS = ("bitmap", "metalmap", "shinmap", "glossmap", "levelmap", "transmap", "normalmap", "bumpmap",
                 "emitmap", "glowmap")


def material_content(resolver, obj, material):
    """What makes two materials of one name the same: their decoded values.

    Maps compare by the file they resolve to, and a map on a channel other
    than 1 also by whether ``obj`` has that channel (see apply_placement).
    """
    layers = getattr(getattr(obj, 'data', None), 'uv_layers', None) or ()
    content = []
    for key, value in sorted(material.data.items()):
        if value is None:
            continue
        if key in MATERIAL_MAPS:
            value = str(resolver.resolve(str(value)) or value).casefold()
        elif isinstance(value, max_texmaps.Placement) and value.channel != 1:
            value = (value, uv_map_name(value.channel) in layers)
        content.append((key, repr(value)))
    return tuple(content)


def append_material(resolver, obj, matname, material):
    """Append the Blender material for a decoded one to ``obj``.

    Equal materials of one name share a Blender material. Materials that only
    share the name stay apart, and so do those already in the .blend file,
    which an import must not rewire; Blender numbers the duplicates.
    """
    key = (matname, material_content(resolver, obj, material))
    shared = shared_materials.get(key)
    if shared is None:
        shared = shared_materials[key] = bpy.data.materials.new(matname)
        obj.data.materials.append(shared)
        build_material(resolver, obj, shared, material)
    else:
        obj.data.materials.append(shared)


def fill_maps(material, maps):
    """Fill the maps a wrapped material leaves empty with those of its wrapper."""
    glowmap, transmap = (PureWindowsPath(path or "").name.casefold()
                         for path in (material.get('glowmap'), maps.get('transmap')))
    if 'emitmap' in maps or (glowmap and glowmap == transmap):
        # The wrapped material may have the opacity image in its self-illumination
        # slot. The wrapper labels its images, so it knows better which one glows.
        for key in ('glowmap', 'emitmap', 'emissive', 'emission_strength', 'emission_from_base'):
            material.set(key, None)
    for key, path in maps.items():
        if material.get(key) is None:
            material.set(key, path)
            if key == 'glossmap' and not material.get('glossines'):
                # Without a highlight the wrapper's gloss map would not show.
                material.set('glossines', None)
            elif key == 'emitmap':
                material.set('emission_strength', 1.0)


def adjust_material(resolver, obj, mat, name=None, fallback_maps=None, depth=0):
    """Decode ``mat`` and append it to ``obj``.

    ``name`` replaces the material's own name and ``fallback_maps`` fills
    texture keys it leaves empty; both come from a scripted wrapper.
    """
    material = mtl_id = mtl_name = None
    cache_key = (id(mat), name, tuple(sorted((fallback_maps or {}).items())))
    decoded = decoded_materials.get(cache_key)
    if decoded is not None and obj is not None:
        append_material(resolver, obj, *decoded[1:])
        return None
    if (mat is not None):
        uid = get_guid(mat)
        if (uid == 0x0002):  # Standard
            mtl_id = mat.get_first(0x4000)
            refs = get_references(mat)
            if refs and get_guid(refs[0]) == LEGACY_PARAMBLOCK:
                material = get_legacy_standard_material(refs)
            else:
                material = get_standard_material(refs)
        elif (uid == 0x0006):  # Legacy
            mtl_id = mat.get_first(0x4000)
            refs = get_references(mat)
            material = get_legacy_material(refs)
        elif (uid == VRAY_MTL):  # VRayMtl
            mtl_id = mat.get_first(0x5431)
            refs = get_reference(mat)
            if refs:
                material = get_vray_material(refs)
        elif (uid == CORO_MTL):  # CoronaMtl
            mtl_id = mat.get_first(0x0FA0)
            refs = get_references(mat)
            material = get_corona_material(refs)
        elif (uid == PHYS_MTL):  # PhysicalMtl
            id_chunk = mat.get_first(0x100)
            mtl_name = id_chunk.get_first(0x4001).data
            refs = get_references(mat)
            material = get_physical_material(refs)
        elif (uid == RAYT_MTL):  # RaytraceMtl
            mtl_name = get_material_name(mat)
            refs = get_references(mat)
            material = get_raytrace_material(refs)
        elif (uid == SURF_MTL):  # StandardSurface
            mtl_name = get_material_name(mat)
            refs = get_references(mat)
            shaders = get_references(refs[0])
            material = get_standard_surface(shaders)
        elif (uid in {HAIR_MTL, SKIN_MTL}):  # CoronaSkinMtl
            mtl_id = mat.get_first(0x0FA0)
            refs = get_references(mat)
            material = get_skinhair_material(refs)
        elif (uid == COPHY_MTL):  # CoronaPhysicalMtl
            refs = get_references(mat)
            mtl_id = mat.get_first(0x0FA0)
            material = get_corophysical_material(refs)
        elif (uid == LAYER_MTL):  # CoronaLayeredMtl
            refs = get_references(mat)
            layers = get_reference(refs[0])
            mtl_id = mat.get_first(0x0FA0)
            for layer in layers.values():
                material = adjust_material(resolver, obj, layer)
        elif (uid in {SHEL_MTL, VTWO_MTL}):  # VRay2SidedMtl
            sides = get_references(mat)
            for side in sides:
                material = adjust_material(resolver, obj, side)
        elif (uid == ARCH_MTL):  # Arch
            mtl_name = get_material_name(mat)
            refs = get_references(mat)
            material = get_arch_material(refs[0])
        elif (uid == 0x0200):  # Multi/Sub-Object
            return adjust_multi_material(resolver, obj, mat)
        elif uid == max_xref.XREF_MATERIAL and depth < 4:
            return adjust_xref_material(resolver, obj, mat, name=name, depth=depth)
        elif depth < 4 and get_super_id(mat) == 0xC00 and get_scripted_delegate(mat) is not None:
            # Scripted materials (BM!, !Phoenix Material, ...) render through
            # the material in their first reference.
            maps = get_phoenix_maps(mat) if uid == PHOENIX_MTL else None
            return adjust_material(resolver, obj, get_scripted_delegate(mat),
                                   name=name or get_material_label(mat), fallback_maps=maps or fallback_maps,
                                   depth=depth + 1)
        elif obj is not None:
            note("Material", "%s is not supported; the object gets no material from it" % get_cls_name(mat).strip("'"))
        if isinstance(material, Material):
            if fallback_maps:
                fill_maps(material, fallback_maps)
            if name is not None:
                mtl_name = name
        if (obj is not None) and isinstance(material, Material):
            if mtl_name is None:
                matname = mtl_id.children[0].data if mtl_id else get_cls_name(mat)
            else:
                matname = mtl_name
            # Make material name unique by appending bitmap name if available
            # This prevents multiple different materials with the same name from being treated as one
            texname = material.get('bitmap', None)
            if texname is not None:
                matname = f"{matname}_{PureWindowsPath(texname).stem}"
            # Keeping mat here also keeps its id from being reused.
            decoded_materials[cache_key] = (mat, matname, material)
            append_material(resolver, obj, matname, material)


def load_color_image(resolver, path):
    """The image of a map that shows its colors, whatever its alpha holds; None if it is missing."""
    image = resolver.load(str(path))
    if image is not None and image.depth in {32, 16}:
        image.alpha_mode = 'CHANNEL_PACKED'
    return image


def link_number_map(resolver, shader, material, key, name, value, placed):
    """Drive the number input ``name`` with map ``key``, mixed with ``value`` by its amount."""
    path = material.get(key)
    if path is None:
        return
    same_file = path == material.get('bitmap')
    alpha = material.get(key + '_alpha')
    if alpha is None and key == 'transmap' and same_file:
        alpha = True  # the colors of the base color image are hardly its opacity
    same_place = material.get(key + '_placement') == material.get('bitmap_placement')
    # The brightness of a glow is light, so it is read as a color, like the base color.
    glow = key == 'glowmap' and not alpha
    if (alpha or glow) and same_file and same_place and any(kept == 'bitmap' for kept, _ in placed):
        image_node = shader.base_color_texture.node_image
    else:
        image = load_color_image(resolver, path) if glow else resolver.load(str(path), data=not alpha)
        if image is None:
            return
        if alpha is None:
            # The channel is not known: an opacity image with an alpha most likely means that.
            alpha = key == 'transmap' and image.channels == 4 and image.depth not in {8, 24}
        image_node = max_texmaps.add_input_image(shader, name, image)
        placed.append((key, image_node))
    amount = material.get(key + '_amount', 1.0)
    factor = amount * material.get(key + '_scale', 1.0)
    offset = value * (1.0 - amount)
    mix = material.get(key + '_mix')
    if mix is not None:
        color, weight = mix
        offset += factor * weight * sum(color) / 3.0
        factor *= 1.0 - weight
    if material.get(key + '_inverted'):
        factor, offset = -factor, 1.0 - offset
    max_texmaps.link_number(shader, name, image_node, alpha, factor, offset)


def build_material(resolver, obj, objMaterial, material):
    """Set up the nodes of a new Blender material from a decoded one."""
    shader = PrincipledBSDFWrapper(objMaterial, is_readonly=False)
    shader.base_color = objMaterial.diffuse_color[:3] = material.get('diffuse', (0.8, 0.8, 0.8))
    shader.specular_tint = objMaterial.specular_color[:3] = material.get('specular', (1, 1, 1))
    shader.specular = objMaterial.specular_intensity = material.get('glossines', 0.5)
    shader.roughness = objMaterial.roughness = 1.0 - material.get('shinines', 0.6)
    opacity = material.get('opacity', 1.0)
    if opacity <= 0.0 and material.get('transmap') is not None:
        # The map replaces the value; with its image missing, or in Solid view,
        # a leftover 0 would only hide the object.
        opacity = 1.0
    shader.alpha = objMaterial.diffuse_color[3] = opacity
    shader.metallic = objMaterial.metallic = material.get('metallic', 0.0)
    shader.transmission = material.get('transmission', 0.0)
    emissive = material.get('emissive', (0.0, 0.0, 0.0))
    emission_strength = material.get('emission_strength', 0.0)
    # What a map leaves of the values, which is all there is when its image is missing.
    color_rest, strength_rest = (1.0 - material.get(key + '_amount', 1.0) if material.get(key) is not None else 1.0
                                 for key in ('emitmap', 'glowmap'))
    shader.emission_color = tuple(color_rest * value for value in emissive)
    shader.emission_strength = strength_rest * emission_strength
    shader.ior = material.get('refraction', 1.45)
    texname = material.get('bitmap', None)
    glossmap = material.get('glossmap', None)
    transmap = material.get('transmap', None)
    normalmap = material.get('normalmap', None)
    has_base_image = False
    placed = []  # (Material key, image node) of each loaded map
    if (texname is not None):
        image = load_color_image(resolver, texname)
        if (image is not None):
            shader.base_color_texture.image = image
            has_base_image = True
            placed.append(('bitmap', shader.base_color_texture.node_image))
    elif material.get('checker', None) is not None:
        max_texmaps.add_checker(shader, material.get('checker'))
    link_number_map(resolver, shader, material, 'metalmap', "Metallic", material.get('metallic', 0.0), placed)
    link_number_map(resolver, shader, material, 'shinmap', "Roughness", material.get('shinines', 0.6), placed)
    if (glossmap is not None):
        image = resolver.load(str(glossmap), data=True)
        if (image is not None):
            shader.specular_tint_texture.image = image
            placed.append(('glossmap', shader.specular_tint_texture.node_image))
    link_number_map(resolver, shader, material, 'levelmap', "Specular IOR Level", material.get('glossines', 0.5), placed)
    if (normalmap is not None):
        shader.normalmap_strength = material.get('strength', 0.8)
        image = resolver.load(str(normalmap), data=True)
        if (image is not None):
            shader.normalmap_texture.image = image
            placed.append(('normalmap', shader.normalmap_texture.node_image))
    bumpmap = material.get('bumpmap', None)
    if (bumpmap is not None):
        image = resolver.load(str(bumpmap), data=True)
        if (image is not None):
            image_node = max_texmaps.add_bump(shader, image, material.get('bump_amount', 1.0))
            placed.append(('bumpmap', image_node))
    link_number_map(resolver, shader, material, 'transmap', "Alpha", material.get('opacity', 1.0), placed)
    if (transmap or shader.node_principled_bsdf.inputs["Alpha"].default_value < 1.0):
        shader.material.surface_render_method = 'DITHERED'
    tint = material.get('tint', None)
    if has_base_image and tint is not None and tint != max_texmaps.IDENTITY_TINT:
        max_texmaps.add_tint(shader, tint)
    if has_base_image and material.get('mix') is not None:
        max_texmaps.add_mix(shader, *material.get('mix'))
    link_number_map(resolver, shader, material, 'glowmap', "Emission Strength", emission_strength, placed)
    emitmap = material.get('emitmap')
    if emitmap is not None:
        image = load_color_image(resolver, emitmap)
        if image is not None:
            image_node = max_texmaps.add_input_image(shader, "Emission Color", image)
            max_texmaps.link_color(shader, "Emission Color", image_node, material.get('emitmap_amount', 1.0), emissive)
            placed.append(('emitmap', image_node))
    elif material.get('emission_from_base'):
        inputs = shader.node_principled_bsdf.inputs
        if inputs['Base Color'].is_linked:
            objMaterial.node_tree.links.new(inputs['Base Color'].links[0].from_socket, inputs['Emission Color'])
    for key, image_node in placed:
        apply_placement(shader, material, key, image_node, obj)


# Phoenix texture labels and the Material keys their paths fill.
PHOENIX_MAPS = {"diffuse": "bitmap", "normal": "normalmap", "gloss": "glossmap", "opacity": "transmap",
                "emissive": "emitmap"}
IMAGE_SUFFIXES = (".tga", ".dds", ".bmp", ".png", ".jpg", ".jpeg", ".tif", ".tiff", ".psd")


def get_material_label(mat):
    """The name of a material: ``0x4000`` > ``0x4001``, or a top-level ``0x4001``."""
    holder = mat.get_first(0x4000)
    chunk = holder.get_first(0x4001) if holder is not None else mat.get_first(0x4001)
    name = getattr(chunk, 'data', None)
    return name if isinstance(name, str) and name else None


def get_scripted_delegate(mat):
    """The delegate of a scripted material: a material in its first reference."""
    refs = get_references(mat)
    delegate = refs[0] if refs else None
    if delegate is None or delegate is mat or get_super_id(delegate) != 0xC00:
        return None
    return delegate


def get_string_parameters(pblock):
    """(ID, text) of the string parameters in a ParamBlock2's 0x000A records.

    A record is the u16 parameter ID, u32 type (8 string, 9 filename),
    four bytes, a 0x40 tag, a u32 byte count and the NUL-ended text.
    """
    strings = []
    for chunk in getattr(pblock, 'children', None) or ():
        raw = getattr(chunk, 'raw_data', None)
        if chunk.types != 0x000A or not isinstance(raw, bytes) or len(raw) < 15:
            continue
        index, kind = struct.unpack_from('<HI', raw)
        if kind in {8, 9} and raw[10] == 0x40:
            size = struct.unpack_from('<I', raw, 11)[0]
            text = raw[15:15 + size].split(b'\x00', 1)[0].decode('cp1252', errors='replace')
            strings.append((index, text))
    return strings


def get_phoenix_maps(mat):
    """Texture paths of a Halo Wars Phoenix material, keyed like Material.

    Its parameter block lists a label ("diffuse", "Normal", "Gloss", ...)
    before each texture path; parameter IDs differ between versions.
    """
    refs = get_references(mat)
    maps = {}
    label = None
    for index, text in get_string_parameters(refs[1] if len(refs) > 1 else None):
        if text.casefold().endswith(IMAGE_SUFFIXES):
            key = PHOENIX_MAPS.get(label)
            if key is not None and key not in maps:
                maps[key] = text
        elif text:
            label = text.casefold()
    return maps


def get_bezier_floats(pos, default=0.0):
    """X, Y, Z cached values of an XYZ controller's float sub-controllers.

    A missing component, or one without a saved value, keeps ``default``.
    """
    refs = list(get_references(pos))[:3]
    refs += [None] * (3 - len(refs))
    return [static_float_value(ref, default, get_guid, get_references) for ref in refs]


def get_position(pos):
    position = mathutils.Vector()
    if (pos):
        uid = get_guid(pos)
        if (uid == MATRIX_POS):  # Position XYZ
            position = mathutils.Vector(get_bezier_floats(pos))
        elif (uid == 0x2008):  # Bezier Position
            position = mathutils.Vector(pos.get_first(0x2503).data)
        elif (uid in (0x442312, LINEAR_POSITION)):  # TCB Position, Linear Position
            position = mathutils.Vector(pos.get_first(0x2503).data)
        elif (uid == 0x4B4B1002):  # Position List
            refs = get_references(pos)
            if (len(refs) >= 3):
                return get_position(refs[0])
    return position


def get_rotation(pos):
    rotation = mathutils.Quaternion()
    if (pos):
        uid = get_guid(pos)
        if (uid == 0x2012):  # Euler XYZ
            rot = get_bezier_floats(pos)
            order = euler_order(pos)
            if not 0 <= order < len(EULER_ORDERS):
                note("Controller", "unknown Euler axis order %d; using XYZ" % order)
            if len(rot) >= 3:
                rotation = euler_quaternion(rot[:3], order)
        elif (uid in (0x442313, LINEAR_ROTATION)):  # TCB Rotation, Linear Rotation
            rot = pos.get_first(0x2504).data
            rotation = max_quaternion(rot)
        elif (uid == MATRIX_ROT):  # Rotation Wire
            return get_rotation(get_references(pos)[0])
        elif (uid == 0x4B4B1003):  # Rotation List
            refs = get_references(pos)
            if (len(refs) > 3):
                return get_rotation(refs[0])
    return rotation


def get_scale(pos):
    scale = mathutils.Vector((1.0, 1.0, 1.0))
    if (pos):
        uid = get_guid(pos)
        if (uid == MATRIX_SCL):  # ScaleXYZ
            pos = get_bezier_floats(pos, 1.0)
        elif (uid == 0x2010):  # Bezier Scale
            scl = pos.get_first(0x2501)
            if (scl is None):
                scl = pos.get_first(0x2505)
            pos = scl.data
        elif (uid == 0x442315):  # TCB Zoom
            scl = pos.get_first(0x2501)
            if (scl is None):
                scl = pos.get_first(0x2505)
            pos = scl.data
        elif (uid == 0x4B4B1004):  # Scale List
            refs = get_references(pos)
            if (len(refs) >= 3):
                return get_scale(refs[0])
        else:
            pos = (1.0, 1.0, 1.0)
        scale = mathutils.Vector(pos[:3])
    return scale


def get_scale_matrix(pos):
    values = (1.0, 1.0, 1.0)
    if pos:
        uid = get_guid(pos)
        if uid == MATRIX_SCL:
            values = get_bezier_floats(pos, 1.0)
        elif uid in {0x2010, 0x442315, 0x2004}:
            chunk = pos.get_first(0x2505) or pos.get_first(0x2501)
            if chunk is not None:
                values = chunk.data
        elif uid == 0x4B4B1004:
            refs = get_references(pos)
            if refs:
                return get_scale_matrix(refs[0])
    return max_scale_matrix(values)


def unwrap_transform(prs):
    """(controller with a node's saved transform, link target nodes).

    An IK joint or goal keeps its pose in the PRS controller at reference 1,
    in the space of the parent node. A Link Constraint has its own at
    reference 0, in the space of the link target, which takes the place of
    the parent; the targets are referenced by its ParamBlock2 (reference 2).
    Any other controller is returned as it is. The list of targets is empty
    without a Link Constraint.
    """
    targets = []
    seen = set()
    while prs is not None and id(prs) not in seen:
        seen.add(id(prs))
        uid = get_guid(prs)
        if uid in {IK_CONTROL, IK_CHAIN_CONTROL, SPLINE_IK_CHAIN}:
            slot = 1
        elif uid == LINK_CONSTRAINT:
            slot = 0
        else:
            break
        refs = get_references(prs)
        if uid == LINK_CONSTRAINT and not targets and len(refs) > 2:
            targets = [ref for ref in get_references(refs[2]) if ref is not None and get_super_id(ref) == 0x1]
        prs = refs[slot] if len(refs) > slot else None
    return prs, targets


def link_parent(node, parent, targets):
    """The node to place ``node`` under: its link target, else its parent."""
    if not targets:
        return parent
    # MAX refuses a link to one of the node's own descendants; a damaged file may not.
    ancestor = targets[0]
    seen = set()
    while ancestor is not None and id(ancestor) not in seen:
        if ancestor is node:
            note("Controller", "Link Constraint to a node below it ignored: '%s'" % get_node_name(targets[0]))
            return parent
        seen.add(id(ancestor))
        linked = unwrap_transform(get_matrix_mesh_material(ancestor)[0])[1]
        ancestor = linked[0] if linked else get_node_parent(ancestor)
    first = "the first of its %d link targets," % len(targets) if len(targets) > 1 else "its link target"
    note("Controller", "Link Constraint: placed under %s '%s'" % (first, get_node_name(targets[0])))
    return targets[0]


def create_matrix(prc):
    uid = get_guid(prc)
    mtx = mathutils.Matrix.Identity(4)
    if (uid == 0x2005):  # Position/Rotation/Scale
        pos = get_position(get_references(prc)[0])
        rot = get_rotation(get_references(prc)[1])
        scl = get_scale_matrix(get_references(prc)[2])
        mtx = (
            mathutils.Matrix.Translation(pos)
            @ rot.to_matrix().to_4x4()
            @ scl
        )
    elif (uid == 0x9154):  # BipSlave Control
        biped = get_references(prc)[-1]
        if biped and (get_guid(biped) == BIPED_ANIM):
            ref = get_references(biped)
            scl = get_scale_matrix(get_references(ref[1])[0])
            rot = get_rotation(get_references(ref[2])[0])
            pos = get_position(get_references(ref[3])[0])
            mtx = (
                mathutils.Matrix.Translation(pos)
                @ rot.to_matrix().to_4x4()
                @ scl
            )
    elif (uid == 0x2006):  # Look At
        refs = get_references(prc)
        pos = get_position(refs[1]) if len(refs) > 1 else mathutils.Vector()
        scl = get_scale_matrix(refs[3]) if len(refs) > 3 else mathutils.Matrix.Identity(4)
        mtx = mathutils.Matrix.Translation(pos) @ scl
    return mtx


def get_matrix_mesh_material(node):
    refs = get_reference(node)
    if (refs):
        prs = refs.get(0, None)
        msh = refs.get(1, None)
        mat = refs.get(3, None)
        lyr = refs.get(6, None)
    else:
        refs = get_references(node)
        prs = refs[0] if len(refs) else None
        msh = refs[1] if len(refs) > 1 else None
        mat = refs[3] if len(refs) > 3 else None
        lyr = refs[6] if len(refs) > 6 else None
    return prs, msh, mat, lyr


def adjust_matrix(obj, node):
    mtx = create_matrix(node)
    obj.matrix_world = mtx @ obj.matrix_world.copy()
    return mtx


def slit_face_loops(face):
    """Split a polygon that passes a vertex twice into its boundary loops.

    3ds Max stores a polygon with holes as a single boundary that runs along
    a bridge edge to each hole, around it, and back along the same edge in
    the opposite direction. Cutting every such pair of opposite edges, and
    then splitting at any vertex a loop still passes twice, leaves the outer
    boundary and the holes. Returns the loops as lists of corner indices
    into ``face``; edge ``i`` runs from corner ``i`` to the next corner.
    """
    count = len(face)
    following = [(edge + 1) % count for edge in range(count)]
    preceding = [(edge - 1) % count for edge in range(count)]
    alive = [True] * count
    unpaired = {}

    def link(first, second):
        following[first] = second
        preceding[second] = first

    for edge in range(count):
        start, end = face[edge], face[(edge + 1) % count]
        if start == end:
            alive[edge] = False
            link(preceding[edge], following[edge])
            continue
        partners = unpaired.get((end, start))
        if not partners:
            unpaired.setdefault((start, end), []).append(edge)
            continue
        other = partners.pop()
        alive[edge] = alive[other] = False
        before, after = preceding[edge], following[edge]
        other_before, other_after = preceding[other], following[other]
        # The edge before one of the pair ends where the edge after the other starts.
        if after == other and other_after == edge:
            continue
        if after == other:
            link(before, other_after)
        elif other_after == edge:
            link(other_before, after)
        else:
            link(before, other_after)
            link(other_before, after)

    pending = []
    for first in range(count):
        loop = []
        edge = first
        while alive[edge]:
            alive[edge] = False
            loop.append(edge)
            edge = following[edge]
        if loop:
            pending.append(loop)
    loops = []
    while pending:
        loop = pending.pop()
        seen = {}
        for position, corner in enumerate(loop):
            vertex = face[corner]
            if vertex in seen:
                start = seen[vertex]
                pending.append(loop[start:position])
                pending.append(loop[:start] + loop[position:])
                break
            seen[vertex] = position
        else:
            if len(loop) >= 3:
                loops.append(loop)
    return loops


def diagonal_triangles(count, diagonals):
    """Cut a polygon of ``count`` corners along saved diagonals.

    ``diagonals`` holds ``count - 3`` corner-index pairs, flattened, as an
    Editable Poly face saves its triangulation. Returns ``count - 2``
    corner-index triples in the polygon's winding, or None when the pairs
    do not triangulate the polygon.
    """
    if count < 4 or len(diagonals) != 2 * (count - 3):
        return None
    pieces = [list(range(count))]
    for first, second in zip(diagonals[0::2], diagonals[1::2]):
        for index, piece in enumerate(pieces):
            if first in piece and second in piece:
                start, end = sorted((piece.index(first), piece.index(second)))
                if end - start < 2 or start + len(piece) - end < 2:
                    return None  # Neighbouring corners: not a diagonal.
                pieces[index] = piece[start:end + 1]
                pieces.append(piece[end:] + piece[:start + 1])
                break
        else:
            return None
    return [tuple(piece) for piece in pieces]


COLLINEAR_HEIGHT = 1e-5  # Triangle height, relative to its longest edge, below which it has no area.


def has_area(positions, face, triangle):
    """Whether a triangle of ``face`` corners is more than a collinear sliver.

    A polygon with holes often has corners on a straight edge, and its saved
    triangulation can cut off a triangle of three such corners. Its area is
    float noise, and so is its normal, which can point anywhere; 3ds Max
    gives such a face no normal, while Blender weights it by its corner
    angle of nearly 180 degrees, so it flips the smooth normals around it.
    """
    first, second, third = (positions[face[corner]] for corner in triangle)
    longest = max(np.linalg.norm(second - first), np.linalg.norm(third - second), np.linalg.norm(first - third))
    doubled = np.linalg.norm(np.cross(second - first, third - first))
    # Twice the area over the longest edge is the height on that edge.
    return doubled > COLLINEAR_HEIGHT * longest * longest


def triangulate_slit_face(positions, face, diagonals=()):
    """Triangles, as corner-index triples, covering a polygon that passes a vertex twice.

    The polygon's saved triangulation (``diagonals``, see
    ``diagonal_triangles``) is used when it is complete and none of its
    triangles winds against the polygon. A saved triangle that does is
    folded over its neighbours, as when vertices were moved after MAX
    triangulated the face; its normal opposes the face's, and Blender's
    smooth normals around it flip. Otherwise the outer boundary and holes found by
    ``slit_face_loops`` are filled in the polygon's plane. ``positions`` is
    an (N, 3) vertex array. Triangles without three distinct vertices, or
    whose corners are collinear (see ``has_area``), are left out; an empty
    list means nothing with area is left.
    """
    # The bridge edges cancel in the whole boundary's Newell normal, which
    # leaves the outer boundary's winding.
    vertices = np.asarray(face, dtype=np.int64)
    boundary = positions[vertices]
    normal = np.cross(boundary, np.roll(boundary, -1, axis=0)).sum(axis=0)
    triangles = diagonal_triangles(len(face), diagonals)
    if triangles is not None:
        saved = [triangle for triangle in triangles
                 if len({face[corner] for corner in triangle}) == 3 and has_area(positions, face, triangle)]
        if not saved or not normal.any():
            return saved
        corners = positions[vertices[np.asarray(saved, dtype=np.int64)]]
        facing = np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]) @ normal
        if (facing > 0).all():
            return saved
    loops = slit_face_loops(face)
    if not loops or not normal.any():
        return []
    # tessellate_polygon is given the polygon flattened into its plane.
    plane = mathutils.Vector(normal).to_track_quat('Z', 'Y').to_matrix().transposed()
    corners = [corner for loop in loops for corner in loop]
    points = [[(plane @ mathutils.Vector(positions[face[corner]])).to_2d() for corner in loop] for loop in loops]
    triangles = [
        (corners[a], corners[b], corners[c])
        for a, b, c in mathutils.geometry.tessellate_polygon(points)
        if len({face[corners[a]], face[corners[b]], face[corners[c]]}) == 3
        and has_area(positions, face, (corners[a], corners[b], corners[c]))
    ]
    if not triangles:
        return []
    filled = positions[vertices[np.asarray(triangles, dtype=np.int64)]]
    filled = np.cross(filled[:, 1] - filled[:, 0], filled[:, 2] - filled[:, 0]).sum(axis=0)
    if np.dot(normal, filled) < 0:
        triangles = [(a, c, b) for a, b, c in triangles]
    return triangles


def has_split_faces(face_source):
    """Whether some MAX face was imported as several polygons."""
    kept = face_source[1]
    return len(np.unique(kept)) != len(kept)


def sanitize_faces(mesh):
    """Drop faces Blender cannot represent and keep per-face data aligned.

    Faces with out-of-range vertex indices, or without three distinct
    vertices, are removed together with their material ID, smoothing mask,
    and map-channel faces. A polygon that passes a vertex twice is usually a
    face with holes (see ``slit_face_loops``). It is triangulated by
    ``triangulate_slit_face``, with its saved diagonals from
    ``mesh.diagonals`` when present; the triangles share its material ID
    and smoothing mask and take its map-channel corners. A map channel whose
    face for it has another corner count is dropped. Coincident faces, such
    as the opposite-facing copies used for double-sided walls, are kept:
    ``Mesh.validate()`` would delete them and leave the per-face arrays
    longer than the polygon list.

    Sets ``mesh.face_source`` to (MAX face count, MAX face index of each
    polygon) and returns the number of faces removed.
    """
    faces = mesh.faces
    face_count = len(faces)
    mesh.face_source = (face_count, np.arange(face_count))
    if not face_count:
        return 0
    vertex_count = np.asarray(mesh.verts).size // 3
    split = {}  # MAX face index -> corner triples of its triangles
    if isinstance(faces, np.ndarray) and faces.ndim == 2:
        keep = (
            (faces < vertex_count).all(axis=1)
            & (faces[:, 0] != faces[:, 1])
            & (faces[:, 1] != faces[:, 2])
            & (faces[:, 0] != faces[:, 2])
        )
    else:
        positions = None
        diagonals = mesh.diagonals if len(mesh.diagonals) == face_count else None
        keep = np.zeros(face_count, dtype=np.bool_)
        for index, face in enumerate(faces):
            if len(face) < 3 or not all(0 <= vertex < vertex_count for vertex in face):
                continue
            if len(set(face)) == len(face):
                keep[index] = True
                continue
            if positions is None:
                positions = np.asarray(mesh.verts, dtype=np.float64).reshape(-1, 3)
            triangles = triangulate_slit_face(positions, face, diagonals[index] if diagonals else ())
            if triangles:
                split[index] = triangles
                keep[index] = True
    removed = face_count - int(keep.sum())
    if not removed and not split:
        return 0

    kept = np.flatnonzero(keep)
    source = np.repeat(kept, [len(split.get(int(index), (None,))) for index in kept])

    def per_polygon(values):
        if len(values) != face_count:
            return values
        if isinstance(values, np.ndarray):
            return values[source]
        return [values[index] for index in source]

    def per_corner(values):
        """Corner lists per polygon, or None when a split face's corners do not line up."""
        if len(values) != face_count or not split:
            return per_polygon(values)
        result = []
        for index in kept.tolist():
            face = values[index]
            if index not in split:
                result.append(face)
            elif len(face) != len(faces[index]):
                return None
            else:
                result.extend(tuple(face[corner] for corner in triangle) for triangle in split[index])
        return result

    maps = {}
    for channel, (coords, map_faces) in mesh.maps.items():
        map_faces = per_corner(map_faces)
        if map_faces is None:
            note("Map", "skipped map channel %d: map faces have a different corner count" % channel)
        else:
            maps[channel] = (coords, map_faces)
    mesh.face_source = (face_count, source)
    mesh.faces = per_corner(faces)
    mesh.mats = per_polygon(mesh.mats)
    mesh.smoothing = per_polygon(mesh.smoothing)
    mesh.maps = maps
    return removed


def draw_shape(name, mesh, faces):
    vertices = np.asarray(mesh.verts, dtype=np.float32).reshape(-1, 3)
    counts = np.fromiter((len(face) for face in faces), dtype=np.int32, count=len(faces))
    looplines = int(counts.sum())
    loopstart = np.empty(len(faces), dtype=np.int32)
    if len(loopstart):
        loopstart[0] = 0
        np.cumsum(counts[:-1], out=loopstart[1:])
    indices = (
        np.concatenate([np.asarray(face, dtype=np.int32) for face in faces])
        if looplines
        else np.empty(0, dtype=np.int32)
    )
    shape = bpy.data.meshes.new(name)
    shape.vertices.add(len(vertices))
    shape.loops.add(looplines)
    shape.polygons.add(len(faces))
    if len(vertices):
        # A mesh without vertices has no position attribute in Blender 5.
        shape.attributes["position"].data.foreach_set("vector", vertices.ravel())
    shape.polygons.foreach_set("loop_start", loopstart)
    shape.polygons.foreach_set("loop_total", counts)
    shape.loops.foreach_set("vertex_index", indices)
    return shape


def apply_smoothing_groups(shape, smoothing_groups):
    groups = np.asarray(smoothing_groups, dtype=np.uint32).reshape(-1)
    if not len(groups):
        return shape
    if len(groups) != len(shape.polygons):
        note(
            "Smoothing",
            "%d smoothing groups for %d polygons; smoothing skipped"
            % (len(groups), len(shape.polygons)),
        )
        return shape

    existing = shape.attributes.get("max_smoothing_group")
    if existing is not None:
        shape.attributes.remove(existing)
    attribute = shape.attributes.new(
        name="max_smoothing_group",
        type='INT',
        domain='FACE',
    )
    attribute.data.foreach_set("value", groups.view(np.int32))
    shape.polygons.foreach_set("use_smooth", groups != 0)
    shape.update(calc_edges=True)

    edge_groups = {}
    for polygon, group in zip(shape.polygons, groups):
        vertices = tuple(polygon.vertices)
        for index, first in enumerate(vertices):
            second = vertices[(index + 1) % len(vertices)]
            edge = (min(first, second), max(first, second))
            edge_groups.setdefault(edge, []).append(int(group))

    sharp_edges = set()
    for edge, adjacent in edge_groups.items():
        for first_index, first_group in enumerate(adjacent):
            if any(
                first_group == 0
                or second_group == 0
                or not (first_group & second_group)
                for second_group in adjacent[first_index + 1:]
            ):
                sharp_edges.add(edge)
                break

    edge_sharp = np.fromiter(
        (
            (min(edge.vertices), max(edge.vertices)) in sharp_edges
            for edge in shape.edges
        ),
        dtype=np.bool_,
        count=len(shape.edges),
    )
    shape.edges.foreach_set("use_edge_sharp", edge_sharp)
    return shape


MAP_ALPHA = -2
MAP_ILLUM = -1
MAP_COLOR = 0


def uv_map_name(channel):
    """Blender layer name for a positive MAX map channel."""
    return "UVMap" if channel == 1 else "UVMap_%d" % channel


def map_draw_order(channel):
    # Channel 1 first so it becomes the active and rendered UV map; alpha
    # before color so it can fill the color attribute's alpha component.
    if channel > 0:
        return (0, channel)
    return (1, {MAP_ALPHA: 0, MAP_COLOR: 1, MAP_ILLUM: 2}.get(channel, 3))


def map_corner_values(coords, faces, polygon_sizes):
    """Return one XYZ row per mesh corner, or a reason the channel does not fit."""
    points = np.asarray(coords, dtype=np.float32)
    if points.size % 3:
        return None, "coordinate buffer is not XYZ triples"
    points = points.reshape(-1, 3)
    if len(faces) != len(polygon_sizes):
        return None, "%d map faces for %d polygons" % (len(faces), len(polygon_sizes))
    if isinstance(faces, np.ndarray) and faces.ndim == 2:
        if (polygon_sizes != faces.shape[1]).any():
            return None, "map faces have a different corner count"
        corners = faces.reshape(-1).astype(np.int64)
    else:
        if any(len(face) != size for face, size in zip(faces, polygon_sizes)):
            return None, "map faces have a different corner count"
        corners = (
            np.concatenate([np.asarray(face, dtype=np.int64) for face in faces])
            if len(faces)
            else np.empty(0, dtype=np.int64)
        )
    if corners.size and (corners.min() < 0 or corners.max() >= len(points)):
        return None, "map face refers past %d map vertices" % len(points)
    values = points[corners]
    if not np.isfinite(values).all():
        return None, "non-finite map coordinates"
    return values, None


def draw_map(shape, channel, values, alpha=None):
    """Write one map channel's per-corner values to Blender mesh data.

    Channel 1 and up become UV maps (W, when used, in ``<name>_W``); vertex
    color (0) and illumination (-1) become float color attributes holding the
    saved values unchanged, and alpha (-2) the ``max_vertex_alpha`` attribute.
    Returns a short description of what was skipped, or None.
    """
    if channel == MAP_ALPHA:
        layer = shape.attributes.new(name="max_vertex_alpha", type='FLOAT', domain='CORNER')
        layer.data.foreach_set("value", values[:, 0])
        return None
    if channel in (MAP_COLOR, MAP_ILLUM):
        rgba = np.ones((len(values), 4), dtype=np.float32)
        rgba[:, :3] = values
        if channel == MAP_COLOR and alpha is not None:
            rgba[:, 3] = alpha
        name = "Color" if channel == MAP_COLOR else "Illumination"
        layer = shape.color_attributes.new(name=name, type='FLOAT_COLOR', domain='CORNER')
        layer.data.foreach_set("color", rgba.ravel())
        if channel == MAP_COLOR:
            shape.color_attributes.active_color = layer
            shape.color_attributes.render_color_index = shape.color_attributes.find(name)
        return None
    if channel < 0:
        return "hidden map channel %d is not imported" % channel
    name = uv_map_name(channel)
    try:
        layer = shape.uv_layers.new(name=name, do_init=False)
    except RuntimeError:
        layer = None
    if layer is None:
        # Blender caps UV maps at eight; keep the rest as plain corner data.
        attribute = shape.attributes.new(name=name, type='FLOAT_VECTOR', domain='CORNER')
        attribute.data.foreach_set("vector", values.ravel())
        return "map channel %d stored as a corner vector attribute (UV map limit)" % channel
    layer.data.foreach_set("uv", values[:, :2].ravel())
    if values[:, 2].any():
        depth = shape.attributes.new(name=name + "_W", type='FLOAT', domain='CORNER')
        depth.data.foreach_set("value", values[:, 2])
    return None


def draw_maps(shape, maps, meshname):
    polygon_sizes = np.empty(len(shape.polygons), dtype=np.int32)
    shape.polygons.foreach_get("loop_total", polygon_sizes)
    alpha = None
    for channel in sorted(maps, key=map_draw_order):
        coords, faces = maps[channel]
        values, problem = map_corner_values(coords, faces, polygon_sizes)
        if values is None:
            note("Map", "skipped map channel %d: %s" % (channel, problem))
            continue
        problem = draw_map(shape, channel, values, alpha)
        if channel == MAP_ALPHA:
            alpha = values[:, 0]
        if problem:
            note("Map", problem)
    return shape


def channel_one_layer(mesh):
    """The UV map that holds MAX map channel 1, created when missing."""
    layer = mesh.uv_layers.get("UVMap")
    if layer is None:
        layer = mesh.uv_layers.new(name="UVMap")
    if layer is not None:
        mesh.uv_layers.active = layer
        layer.active_render = True
    return layer


def create_shape(context, settings, node, mesh, mat):
    meshname = ""
    filename, obtypes, search, resolver = settings
    name = node.get_first(0x0962)
    if name is not None:
        meshname = name.data
    removed = sanitize_faces(mesh)
    if removed:
        note("Mesh", "removed %d degenerate faces" % removed)
    meshobject = draw_shape(meshname, mesh, mesh.faces)
    face_sources[meshobject.as_pointer()] = mesh.face_source
    if ('UV' in obtypes and mesh.maps):
        draw_maps(meshobject, mesh.maps, meshname)
    meshobject.update(calc_edges=True)
    apply_smoothing_groups(meshobject, mesh.smoothing)
    meshobject.update()
    obj = bpy.data.objects.new(meshname, meshobject)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    if ('MATERIAL' in obtypes):
        material_slot_map = remember_slot_map(obj, adjust_material(resolver, obj, mat))
        if (len(mesh.mats) > 0):
            try:
                material_indices = (
                    remap_material_indices(mesh.mats, material_slot_map)
                    if isinstance(material_slot_map, dict)
                    else mesh.mats
                )
                obj.data.polygons.foreach_set("material_index", material_indices)
            except Exception as exc:
                note("Material", "material IDs not applied: %s" % exc)
    object_list.append(obj)
    return object_list


def create_dummy_object(context, node, uid):
    dummy = bpy.data.objects.new(get_node_name(node), None)
    dummy.empty_display_type = 'SINGLE_ARROW' if uid == BIPED_OBJ else 'PLAIN_AXES'
    if uid in {BONE_OBJECT, LEGACY_BONE}:
        dummy["max_bone"] = True
    context.view_layer.active_layer_collection.collection.objects.link(dummy)
    return dummy


# Built-in primitives, left out on purpose when 'PRIMITIVE' is not imported.
PRIMITIVE_CLASSES = {
    0x10, 0x11, 0x12, 0x14, 0x19, 0x20, CONE, PLANE, GEOSPHERE, CAPSULE, TUBE, CHAMFER_BOX, CHAMFER_CYL,
}


def create_placeholder_object(context, node, msh):
    """An empty for a geometry class whose data is not decoded."""
    name = get_cls_name(msh).strip("'")
    note("Object", "%s imported as an empty" % name)
    placeholder = create_dummy_object(context, node, get_guid(msh))
    placeholder["max_class"] = name
    return placeholder


def create_camera_object(context, node, source, uid):
    name = get_node_name(node)
    obj = bpy.data.objects.new(name, max_scene_objects.create_camera(name))
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    camera_sources[obj.name] = (source, uid)
    return obj


def create_light_object(context, node, source, uid):
    name = get_node_name(node)
    light = max_scene_objects.create_light(name, source, uid)
    obj = bpy.data.objects.new(name, light)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    return obj


def create_shape_object(context, node, source, uid):
    name = get_node_name(node)
    try:
        data = max_scene_objects.create_shape_data(name, source, uid)
    except (ValueError, TypeError, IndexError) as exc:
        note("Shape", "skipped: %s" % exc)
        return []
    obj = bpy.data.objects.new(name, data)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    return [obj]


def shape_polylines(base, shape=None):
    """A shape's splines sampled the way 3ds Max interpolates them.

    ``shape`` is an Edit Spline's saved shape to use instead of the base
    shape. Raises ValueError when no spline geometry can be read.
    """
    source = base if shape is None else shape
    curves = max_scene_objects.compact_splines(source)
    if not curves and shape is None:
        curves = max_scene_objects.parametric_splines(base, get_guid(base))
    if not curves:
        raise ValueError("no supported saved spline geometry")
    steps, optimize = max_splines.interpolation(source)
    return max_splines.sample_splines(curves, steps, optimize)


def shape_render_values(source):
    """Values of a shape's rendering ParamBlock, or None."""
    if get_guid(source) not in SHAPE_TYPES or get_guid(source) == max_scene_objects.TEXT:
        return None
    refs = get_references(source)
    block = refs[max_spline_render.RENDER_PARAMS_REF] if refs else None
    if block is None or get_guid(block) != LEGACY_PARAMBLOCK:
        return None
    return get_paramblock_values(block)


def shape_render_settings(source):
    """Renderer settings of a shape with Enable In Renderer on, else None.

    Raises ValueError when the shape is renderable but its section cannot
    be read.
    """
    return max_spline_render.render_settings(shape_render_values(source))


def is_render_spline(source):
    """Whether Enable In Renderer is on, readable section or not."""
    try:
        return shape_render_settings(source) is not None
    except ValueError:
        return True


def create_render_spline(context, settings, node, source, mat):
    """A mesh object for a renderable shape; [] when it is not renderable or
    its render mesh cannot be built (the shape then imports as a curve)."""
    try:
        render = shape_render_settings(source)
        if render is None:
            return []
        vertices, faces, smoothing, uv = max_spline_render.sweep_mesh(shape_polylines(source), render)
    except (ValueError, TypeError, IndexError) as exc:
        note("Shape", "render mesh not built: %s" % exc)
        return []
    mesh = Mesh3d()
    mesh.verts = vertices.astype(np.float32).ravel()
    mesh.faces = faces
    mesh.mats = [0] * len(faces)
    mesh.smoothing = smoothing
    if uv is not None:
        mesh.maps[1] = (uv[0].astype(np.float32).ravel(), uv[1])
    object_list.clear()
    return create_shape(context, settings, node, mesh, mat)


def lowest_shape_modifier(stack, base, classes):
    """Stack index of the lowest modifier on a shape if it is in ``classes``, or None.

    Edit Spline does not count: its saved shape (see ``edited_shape``) takes
    the place of the base shape.
    """
    uid = get_guid(base) if base is not None else None
    if uid not in SHAPE_TYPES or uid == max_scene_objects.TEXT or get_super_id(base) != 0x40:
        return None
    for index in range(len(stack) - 1, -1, -1):
        if stack[index] is not None:
            uid = get_guid(stack[index])
            if uid == EDIT_SPLINE:
                continue
            return index if uid in classes else None
    return None


def spline_generator(stack, base):
    """Stack index of a Lathe, Extrude, Bevel or Sweep on a shape, or None."""
    return lowest_shape_modifier(stack, base, {*max_splines.GENERATORS, max_sweep.SWEEP})


# Modifiers that work on meshes: 3ds Max fills a shape below them.
SHAPE_FILLERS = {max_editpoly.EDIT_POLY, max_modifiers.SHELL, UVW_MAP_MODIFIER}


def shape_filler(stack, base):
    """Stack index of a Shell, Edit Poly or UVW Map on a shape, or None.

    A shape with Enable In Renderer on is left to ``create_render_spline``.
    """
    index = lowest_shape_modifier(stack, base, SHAPE_FILLERS)
    return None if index is None or is_render_spline(base) else index


def edited_shape(stack, mod_apps, generator):
    """The BezierShape an Edit Spline below ``generator`` saved, or None.

    Edit Spline stores its whole output shape in its local data, so the one
    directly below the generator stands for every edit beneath it. Returns
    None when no Edit Spline sits below; raises ValueError when one does but
    its shape was not saved.
    """
    below = next((index for index in range(generator + 1, len(stack)) if stack[index] is not None), None)
    if below is None:
        return None
    local = mod_apps[below].get_first(0x2512) if len(mod_apps) == len(stack) else None
    if local is None or not max_scene_objects.compact_splines(local):
        raise ValueError("Edit Spline saved no shape")
    return local


def spline_generator_mesh(base, modifier, mod_app, shape=None):
    """(vertices, faces, material IDs, smoothing groups) of a generated mesh.

    ``shape`` is an Edit Spline's saved shape to use instead of the base
    shape. Raises ValueError when the shape or the modifier cannot be read.
    """
    uid = get_guid(modifier)
    if uid == max_sweep.SWEEP:
        return sweep_generator_mesh(base, modifier, shape)
    refs = get_references(modifier)
    polylines = shape_polylines(base, shape)
    if uid == max_splines.LATHE:
        # Reference 0 is the axis sub-object, 1 the parameters.
        values = get_modifier_values(refs[1:])
        settings = max_splines.lathe_settings(values) if values is not None else None
        if settings is None:
            raise ValueError("unsupported parameters")
        if mod_app is None or mod_app.get_first(0x2510) is None or not refs or refs[0] is None:
            raise ValueError("no saved axis")
        axis = np.array(create_matrix(refs[0]), dtype=np.float64)
        to_axis = np.linalg.inv(axis) @ get_context_matrix(mod_app)
        result = max_splines.lathe_mesh(polylines, settings, to_axis)
        name = "Lathe"
    else:
        values = get_modifier_values(refs)
        decode = max_splines.extrude_settings if uid == max_splines.EXTRUDE else max_splines.bevel_settings
        settings = decode(values) if values is not None else None
        if settings is None:
            raise ValueError("unsupported parameters")
        result = max_splines.sweep_mesh(polylines, settings)
        name = "Extrude" if uid == max_splines.EXTRUDE else "Bevel"
        if settings['curved']:
            note("Modifier", "Bevel curved sides imported as straight levels")
    if settings['output'] != 1:
        note("Modifier", "%s %s output imported as a mesh"
             % (name, "patch" if settings['output'] == 0 else "NURBS"))
    if settings['mapping']:
        note("Modifier", "%s mapping coordinates not generated" % name)
    if settings['shape_ids']:
        note("Modifier", "%s shape material IDs not read; generated IDs used" % name)
    return result


def sweep_section_polylines(section):
    """A Sweep section shape sampled with its own interpolation block.

    Raises ValueError when no spline geometry can be read.
    """
    curves = max_scene_objects.compact_splines(section)
    if not curves:
        curves = max_scene_objects.parametric_splines(section, get_guid(section))
    if not curves:
        raise ValueError("no supported section geometry")
    refs = get_references(section)
    block = refs[max_sweep.INTERPOLATION_REF] if len(refs) > max_sweep.INTERPOLATION_REF else None
    interpolation = None
    if block is not None and get_guid(block) == LEGACY_PARAMBLOCK:
        interpolation = max_sweep.section_interpolation(get_paramblock_values(block))
    steps, optimize = interpolation or max_splines.interpolation(section)
    return max_splines.sample_splines(curves, steps, optimize)


def sweep_generator_mesh(base, modifier, shape=None):
    """(vertices, faces, material IDs, smoothing groups) of a Sweep.

    ``shape`` is an Edit Spline's saved path shape to use instead of the
    base shape. Raises ValueError when the shape, the section or the
    settings cannot be reproduced.
    """
    refs = get_reference(modifier)
    settings = max_sweep.sweep_settings(max_sweep.paramblock2_values(refs.get(0)))
    section = refs.get(settings['section_slot'])
    if section is None or get_guid(section) not in SHAPE_TYPES:
        raise ValueError(f"no {settings['section']} section shape")
    outline, corners = max_sweep.section_outline(sweep_section_polylines(section))
    if settings['section'] == "Cylinder":
        corners = None  # Whether its sides break at corners of the path was not seen.
    return max_sweep.sweep_mesh(shape_polylines(base, shape), outline, corners)


def create_spline_mesh(context, settings, node, base, modifier, mod_app, mat, edits=None):
    """A mesh object for a shape below a Lathe, Extrude, Bevel or Sweep; [] if refused.

    ``edits`` is (stack, mod_apps, generator index), to find an Edit Spline's
    saved shape below the generator.
    """
    try:
        shape = edited_shape(*edits) if edits is not None else None
        vertices, faces, materials, smoothing = spline_generator_mesh(base, modifier, mod_app, shape)
    except (ValueError, TypeError, IndexError, np.linalg.LinAlgError) as exc:
        note("Modifier", "%s not applied: %s" % (get_cls_name(modifier).strip("'"), exc))
        return []
    return create_generated_mesh(context, settings, node, mat, vertices, faces, materials, smoothing)


def create_filled_shape(context, settings, node, base, mat, edits):
    """A mesh object that fills a shape below one of SHAPE_FILLERS; [] if refused.

    ``edits`` is (stack, mod_apps, index of that modifier), to find an Edit
    Spline's saved shape below it.
    """
    try:
        if max_spline_render.shown_as_mesh(shape_render_values(base)):
            raise ValueError("Enable In Viewport gives its modifiers a swept mesh")
        polylines = shape_polylines(base, edited_shape(*edits))
        filled = max_splines.fill_mesh(polylines)
    except (ValueError, TypeError, IndexError) as exc:
        note("Shape", "not turned into a mesh: %s" % exc)
        return []
    open_count = sum(not closed for _, _, closed in polylines)
    if open_count:
        note("Shape", "%d open spline(s) left out of the filled mesh" % open_count)
    return create_generated_mesh(context, settings, node, mat, *filled)


def create_generated_mesh(context, settings, node, mat, vertices, faces, materials, smoothing):
    """A mesh object from the arrays ``max_splines`` and ``max_sweep`` return."""
    mesh = Mesh3d()
    mesh.verts = vertices.astype(np.float32).ravel()
    mesh.faces = faces
    mesh.mats = materials
    mesh.smoothing = smoothing
    object_list.clear()
    return create_shape(context, settings, node, mesh, mat)


def _chunk_int(chunk):
    data = chunk.data if chunk is not None else None
    if isinstance(data, bytes) and len(data) == 4:
        return struct.unpack("<i", data)[0]
    return None


def _read_map(channel, read_coords, coords_chunk, read_faces, faces_chunk):
    try:
        return read_coords(coords_chunk), read_faces(faces_chunk)
    except (struct.error, ValueError, TypeError) as exc:
        note("Map", "unreadable map channel %d: %s" % (channel, exc))
        return None


def read_mesh_map_channels(meshchunk, face_count):
    """Map channels of an Editable Mesh geometry chunk (0x08FE).

    Layouts seen across the Max 3-era ONI and Max 5-2013 corpora:

    * 0x0916/0x0918 hold channel 1 and 0x0938/0x0942 channel 0 (vertex
      color). Their face chunks may omit the leading count.
    * 0x0956 holds the number of channels. Each further channel is a
      0x2398 (support flag), 0x2394 (vertices), 0x2396 (faces) group.
      Newer files open every group with 0x0959 holding its channel number,
      channels 0 and 1 included.
    * Max 5-7 files write no 0x0959; their single extra group always sits
      at 0x0956 - 1 (0x0958 then holds 0x0956 - 3). Unnumbered groups are
      therefore numbered so the last one is channel 0x0956 - 1.

    0x0924 follows the channel 1 chunks but is not a channel number.
    """
    def read_faces(chunk):
        return get_uvw_coords(chunk, face_count)

    maps = {}
    children = meshchunk.children
    for channel, coords_type, faces_type in ((1, 0x0916, 0x0918), (MAP_COLOR, 0x0938, 0x0942)):
        coords = meshchunk.get_first(coords_type)
        faces = meshchunk.get_first(faces_type)
        if coords is not None and faces is not None:
            entry = _read_map(channel, get_point_array, coords.data, read_faces, faces)
            if entry is not None:
                maps[channel] = entry

    groups = []  # [channel number or None, vertices chunk, faces chunk]
    for chunk in children:
        if chunk.types == 0x0959:
            groups.append([_chunk_int(chunk), None, None])
        elif chunk.types in (0x2398, 0x2394):
            # Without 0x0959, a group starts at its support flag or vertices.
            if not groups or groups[-1][1] is not None:
                groups.append([None, None, None])
            if chunk.types == 0x2394:
                groups[-1][1] = chunk
        elif chunk.types == 0x2396 and groups:
            groups[-1][2] = chunk
    channel_count = _chunk_int(meshchunk.get_first(0x0956))
    unnumbered = [group for group in groups if group[0] is None]
    if unnumbered:
        if channel_count is None or channel_count - len(unnumbered) < 0:
            note("Map", "%d map channel groups without a channel number" % len(unnumbered))
        else:
            first = channel_count - len(unnumbered)
            for offset, group in enumerate(unnumbered):
                group[0] = first + offset
    for channel, coords, faces in groups:
        if channel is None or coords is None or faces is None:
            continue
        entry = _read_map(channel, get_point_array, coords.data, read_faces, faces)
        if entry is not None:
            maps[channel] = entry
    return maps


def read_poly_map_channels(polychunk):
    """Editable Poly map channels: 0x0124 channel, 0x0128 vertices, 0x012B faces."""
    maps = {}
    channel = coords = faces = None

    def flush():
        if channel is not None and coords is not None and faces is not None:
            entry = _read_map(channel, calc_point_float, coords.data, get_poly_data, faces)
            if entry is not None:
                maps[channel] = entry

    for chunk in polychunk.children:
        if chunk.types == 0x0124:
            flush()
            channel, coords, faces = _chunk_int(chunk), None, None
        elif chunk.types == 0x0128:
            coords = chunk
        elif chunk.types == 0x012B:
            faces = chunk
    flush()
    return maps


def subdivide_editable_poly(created, source):
    """Reproduce Use NURMS Subdivision, saved in the Editable Poly itself.

    It becomes the first Blender modifier, so the modifiers above it that are
    baked into the mesh act on the control cage.
    """
    if get_guid(source) != EDIT_POLY:
        return
    block = next((ref for ref in get_references(source) if ref is not None and get_guid(ref) == 0x82), None)
    settings = max_modifiers.nurms_settings(max_modifiers.paramblock2_values(block))
    if settings is None:
        return
    spec = (max_modifiers.NURMS, settings)
    for obj in dict.fromkeys(created):
        separated = max_modifiers.separate_faces(obj.data, settings)
        max_modifiers.smooth_result(obj.data, apply_smoothing_groups, separated)
        edit_mesh_outputs.add(obj.data.as_pointer())
        for message in max_modifiers.add_live(obj, spec):
            note("Object", message)
        live_modifiers.setdefault(obj.data.as_pointer(), []).append(spec)


def create_editable_poly(context, settings, node, msh, mat):
    polychunk = msh.get_first(0x08FE)
    created = []
    if (polychunk):
        mesh = Mesh3d()
        mesh.maps = read_poly_map_channels(polychunk)
        dead = None
        for child in polychunk.children:
            if isinstance(child.data, tuple):
                created = create_shape(context, settings, node, mesh, mat)
            elif (child.types == 0x0100):
                try:
                    mesh.verts, dead = get_poly_vertices(child.data)
                except ValueError as exc:
                    note("Mesh", "Editable Poly vertices unreadable, object skipped: %s" % exc)
                    return created
            elif (child.types == 0x0108):
                mesh.polys = get_poly_loops(child)
            elif (child.types == 0x010A):
                mesh.tris = get_tri_data(child)
            elif (child.types == 0x011A):
                mesh.points = calc_point_3d(child)
            elif (child.types == 0x0118):
                face, matid = get_face_chunks(child) 
                mesh.faces.append(face)
                mesh.mats.append(matid)
            elif (child.types == 0x0310):
                mesh.polys = get_poly_data(child)
        if (mesh.points is not None):
            mesh.set(mesh.points)
        drop_dead_vertices(mesh, dead)
        if (mesh.points is not None):
            created += create_shape(context, settings, node, mesh, mat)
        elif (mesh.faces is not None):
            created += create_shape(context, settings, node, mesh, mat)
        elif (mesh.tris is not None) and 'UV' not in settings[1]:
            created += create_shape(context, settings, node, mesh, mat)
        subdivide_editable_poly(created, msh)
    return created


def create_editable_mesh(context, settings, node, msh, mat):
    meshchunk = msh.get_first(0x08FE)
    created = []
    if (meshchunk):
        editmesh = Mesh3d()
        vertex_chunk = meshchunk.get_first(0x0914)
        faceid_chunk = meshchunk.get_first(0x0912)
        if (vertex_chunk and faceid_chunk):
            editmesh.verts = get_point_array(vertex_chunk.data)
            editmesh.faces, editmesh.mats, editmesh.smoothing = get_mesh_polys(
                faceid_chunk.data
            )
            editmesh.maps = read_mesh_map_channels(meshchunk, len(editmesh.faces))
            created += create_shape(context, settings, node, editmesh, mat)
            pointer = created[-1].data.as_pointer()
            hidden_edges[pointer] = get_hidden_edges(faceid_chunk.data)
            mesh_selections[pointer] = get_mesh_selection(meshchunk, len(editmesh.faces))
    return created


def get_context_matrix(mod_app):
    """Column-vector ModContext matrix (object to modifier-context space)."""
    matrix = np.eye(4)
    chunk = mod_app.get_first(0x2510) if mod_app is not None else None
    if chunk is not None and isinstance(chunk.data, tuple) and len(chunk.data) >= 12:
        rows = np.asarray(chunk.data[:12], dtype=np.float64).reshape(4, 3)
        matrix[:3, :3] = rows[:3].T
        matrix[:3, 3] = rows[3]
    return matrix


def get_uvw_mapping(modifier, mod_app):
    """Decode a legacy UVW Map modifier into (settings, object-to-gizmo matrix)."""
    refs = get_references(modifier)
    if len(refs) < 2 or refs[1] is None or get_guid(refs[1]) != LEGACY_PARAMBLOCK:
        return None
    values = get_paramblock_values(refs[1])
    if PB_MAPTYPE not in values:
        return None
    mapping = UVWMapSettings.from_paramblock(values)
    if mapping.map_type not in SUPPORTED_MAP_TYPES or mapping.channel != 0:
        return None
    gizmo = np.array(create_matrix(refs[0])) if refs[0] is not None else np.eye(4)
    # 3ds Max 3+ UVW Maps pre-rotate the gizmo icon (A_PLUGIN1): 180 degrees
    # about Z for planar and box, 90 degrees for cylindrical.
    transform = object_to_gizmo(
        mapping,
        gizmo,
        get_context_matrix(mod_app),
        rotate_icon=True,
    )
    return mapping, transform


def get_unwrap_uvs(modifier):
    """Decode Unwrap UVW local data: (texture vertices (N, 3), faces (F, 3)).

    The 3ds Max 3 Unwrap UVW and UnwrapUVW+ classes store a copy of the
    channel, limited to the face selection below if there is one: 0x0100
    vertex count, 0x0110 Point3 texture vertices, 0x0230 face count, and
    0x0240 three uint32 vertex indices per face. See get_later_unwrap_uvs for
    the layouts that followed.
    """
    # 0x0270 beside 0x0110 is a 4-byte setting of UnwrapUVW+.
    if modifier.get_first(0x0110) is None and modifier.get_first(0x0270) is not None:
        return get_later_unwrap_uvs(modifier)
    chunks = [modifier.get_first(t) for t in (0x0100, 0x0110, 0x0230, 0x0240)]
    if any(c is None or not isinstance(c.data, bytes) for c in chunks):
        return None
    count_chunk, vertex_chunk, face_count_chunk, face_chunk = chunks
    if len(count_chunk.data) < 4 or len(face_count_chunk.data) < 4:
        return None
    count = struct.unpack_from("<I", count_chunk.data)[0]
    face_count = struct.unpack_from("<I", face_count_chunk.data)[0]
    if len(vertex_chunk.data) != count * 12 or len(face_chunk.data) != face_count * 12:
        note("Modifier", "inconsistent Unwrap UVW payload sizes")
        return None
    vertices = np.frombuffer(vertex_chunk.data, dtype="<f4").reshape(-1, 3)
    faces = np.frombuffer(face_chunk.data, dtype="<u4").reshape(-1, 3)
    if len(faces) and faces.max() >= count:
        note("Modifier", "Unwrap UVW face index out of range")
        return None
    return vertices, faces


UNWRAP_VERTEX = np.dtype([("co", "<f4", 3), ("flags", "<u4"), ("influence", "<u4")])
UNWRAP_FACE = np.dtype([
    ("v", "<u4", 4), ("face", "<i4"), ("material", "<i4"), ("flags", "<u4"), ("points", "<f4", (4, 3)),
])


def get_later_unwrap_uvs(modifier):
    """Unwrap UVW data after 3ds Max 3, as get_unwrap_uvs returns it, or None.

    0x0270 holds 20-byte texture vertices. Faces are 76-byte records with
    room for quads (0x0280), or variable ones (0x0310): corner count, texture
    vertices, face index, material ID, flags and geometry vertices.
    """
    vertex_chunk, face_chunk = modifier.get_first(0x0270), modifier.get_first(0x0280)
    count, face_count = _u32(modifier.get_first(0x0100)), _u32(modifier.get_first(0x0230))
    if count is None or face_count is None or not isinstance(vertex_chunk.data, bytes) or (
            len(vertex_chunk.data) != count * UNWRAP_VERTEX.itemsize):
        note("Modifier", "inconsistent Unwrap UVW payload sizes")
        return None
    vertices = np.frombuffer(vertex_chunk.data, dtype=UNWRAP_VERTEX)["co"]
    if face_chunk is not None:
        if not isinstance(face_chunk.data, bytes) or len(face_chunk.data) != face_count * UNWRAP_FACE.itemsize:
            note("Modifier", "inconsistent Unwrap UVW payload sizes")
            return None
        faces = np.frombuffer(face_chunk.data, dtype=UNWRAP_FACE)["v"][:, :3]
    else:
        records = _u32_array(modifier.get_first(0x0310))
        # Only triangles without curve handles: ten words each.
        if records is None or len(records) != face_count * 10 or (records[::10] != 3).any():
            return None
        faces = records.reshape(-1, 10)[:, 1:4]
    if len(faces) and faces.max() >= count:
        note("Modifier", "Unwrap UVW face index out of range")
        return None
    if not np.isfinite(vertices[np.unique(faces), :2]).all():
        note("Modifier", "Unwrap UVW holds non-finite map coordinates")
        return None
    return vertices, faces


def selected_polygons(mesh, selection):
    """Mask of the polygons made from MAX faces in ``selection``."""
    return selection[face_sources[mesh.as_pointer()][1]]


def apply_unwrap(obj, unwrap, selection=None):
    """Replace map channel 1 with Unwrap UVW coordinates.

    Unwrap faces pair with the incoming mesh's faces by index, or with those
    of ``selection`` (a mask of MAX faces) in order when they are as many, so
    this only applies when a count matches and every polygon is a triangle.
    Returns True when applied.
    """
    mesh = obj.data
    source = face_sources.get(mesh.as_pointer())
    vertices, faces = unwrap
    if obj.type != 'MESH' or source is None:
        return False
    partial = source[0] != len(faces)
    if partial and (selection is None or int(selection.sum()) != len(faces)):
        return False
    kept = source[1]
    loop_total = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("loop_total", loop_total)
    if len(kept) != len(mesh.polygons) or (loop_total != 3).any() or has_split_faces(source):
        return False
    layer = channel_one_layer(mesh)
    if layer is None:
        return False
    if not partial:
        layer.data.foreach_set("uv", vertices[faces[kept].reshape(-1), :2].astype(np.float32).ravel())
        return True
    mapped = selected_polygons(mesh, selection)
    order = np.cumsum(selection) - 1
    uvs = np.empty(len(mesh.loops) * 2, dtype=np.float32)
    layer.data.foreach_get("uv", uvs)
    uvs = uvs.reshape(-1, 3, 2)
    uvs[mapped] = vertices[faces[order[kept[mapped]]], :2]
    layer.data.foreach_set("uv", uvs.ravel())
    return True


def _u32_array(chunk):
    if chunk is None or not isinstance(chunk.data, bytes) or len(chunk.data) % 4:
        return None
    return np.frombuffer(chunk.data, dtype="<u4")


def _u32(chunk):
    values = _u32_array(chunk)
    return int(values[0]) if values is not None and len(values) else None


def delete_sequence(count, deletions):
    """Indices of range(count) surviving deletion at each position in turn.

    Edit Mesh records deletions as positions in the list as it shrinks, so
    deleting [3, 3] from five items removes the original items 3 and 4.
    A Fenwick tree finds each position in O(log n), keeping large meshes
    linear in memory and fast. Returns None for an out-of-range position.
    """
    deletions = np.asarray(deletions, dtype=np.int64).ravel()
    if len(deletions) > count:
        return None
    if not len(deletions):
        return np.arange(count, dtype=np.int64)
    tree = np.ones(count + 1, dtype=np.int64)
    tree[0] = 0
    for index in range(1, count + 1):
        parent = index + (index & -index)
        if parent <= count:
            tree[parent] += tree[index]
    removed = np.zeros(count, dtype=np.bool_)
    remaining = count
    top = 1 << count.bit_length()
    for position in deletions.tolist():
        if position < 0 or position >= remaining:
            return None
        node, rank, step = 0, position + 1, top
        while step:
            candidate = node + step
            if candidate <= count and tree[candidate] < rank:
                node = candidate
                rank -= tree[candidate]
            step >>= 1
        removed[node] = True
        index = node + 1
        while index <= count:
            tree[index] -= 1
            index += index & -index
        remaining -= 1
    return np.flatnonzero(~removed)


def get_edit_mesh(mod_app, vertex_count, face_count):
    """Decode 3ds Max 3 Edit Mesh local data (ModApp 0x2512), or None.

    ``vertex_count`` and ``face_count`` describe the incoming mesh. The data
    is only decoded when its stored input counts match them, so corrupt or
    stale counts never size an allocation. Returns per-vertex offsets,
    surviving input vertices and faces, output faces in output vertex
    indices, and output smoothing groups.
    """
    local = mod_app.get_first(0x2512) if mod_app is not None else None
    delta = local.get_first(0x2765) if local is not None else None
    if delta is None:
        blob = local.get_first(0x4000) if local is not None else None
        return get_mesh_delta(blob, vertex_count, face_count) if blob is not None else None
    if any(child.types in EDIT_MESH_UNSUPPORTED for child in delta.children):
        return None
    if (
        _u32(delta.get_first(0x2820)) != vertex_count
        or _u32(delta.get_first(0x2810)) != face_count
    ):
        return None
    moves = local.get_first(0x2760)
    offsets = None
    if moves is not None:
        # One Point3 per input vertex. Shorter arrays occur but are not
        # understood (padding them with zero offsets was wrong for most
        # objects checked against exported geometry), so they are rejected.
        if not isinstance(moves.data, bytes) or len(moves.data) != vertex_count * 12:
            return None
        offsets = np.frombuffer(moves.data, dtype="<f4").reshape(-1, 3)
    vertex_deletes = _u32_array(delta.get_first(0x2790))
    face_deletes = _u32_array(delta.get_first(0x2800))
    alive_vertices = delete_sequence(
        vertex_count, [] if vertex_deletes is None else vertex_deletes.tolist()
    )
    alive_faces = delete_sequence(
        face_count, [] if face_deletes is None else face_deletes.tolist()
    )
    if alive_vertices is None or alive_faces is None:
        return None
    output_vertices = _u32(local.get_first(0x3000))
    if output_vertices is not None and output_vertices != len(alive_vertices):
        return None
    faces = _u32_array(delta.get_first(0x2780))
    if faces is not None:
        if len(faces) != len(alive_faces) * 3:
            return None
        faces = faces.reshape(-1, 3).astype(np.int64)
        if len(faces) and faces.max() >= len(alive_vertices):
            return None
    smoothing = _u32_array(delta.get_first(0x2840))
    if smoothing is not None and len(smoothing) != len(alive_faces):
        smoothing = None
    return {
        "vertex_count": vertex_count,
        "face_count": face_count,
        "offsets": offsets,
        "alive_vertices": alive_vertices,
        "alive_faces": alive_faces,
        "faces": faces,
        "smoothing": smoothing,
    }


def _mesh_delta_table(blob, chunk_type, fields):
    """Records of a MeshDelta table as a structured array, empty when absent.

    Raises ValueError unless the chunk holds exactly the records it counts.
    """
    dtype = np.dtype(fields)
    chunk = blob.get_first(chunk_type)
    if chunk is None:
        return np.empty(0, dtype=dtype)
    data = chunk.data
    if not isinstance(data, bytes) or len(data) < 4:
        raise ValueError("table 0x%04X has no count" % chunk_type)
    count = struct.unpack_from("<I", data)[0]
    if len(data) != 4 + count * dtype.itemsize:
        raise ValueError("table 0x%04X does not hold %d records" % (chunk_type, count))
    return np.frombuffer(data, dtype=dtype, offset=4)


def _mesh_delta_bits(blob, chunk_type, size):
    """A MeshDelta bit array (chunk -> 0x2700: u32 bit count, then the bits)."""
    chunk = blob.get_first(chunk_type)
    if chunk is None:
        return np.zeros(size, dtype=np.bool_)
    bits = chunk.get_first(0x2700)
    data = bits.data if bits is not None else None
    if not isinstance(data, bytes) or len(data) < 4 + (size + 7) // 8 or struct.unpack_from("<I", data)[0] != size:
        raise ValueError("bit array 0x%04X does not cover %d elements" % (chunk_type, size))
    return np.unpackbits(np.frombuffer(data, dtype=np.uint8, offset=4), count=size, bitorder='little').astype(np.bool_)


def _check_indices(indices, limit, what):
    if len(indices) and int(np.max(indices)) >= limit:
        raise ValueError("%s index out of range" % what)


def _mesh_delta_maps(blob, created_faces):
    """{channel: (created faces x 3 x 2) UVs} of the faces the delta creates.

    The MapDelta chunks of all channels follow each other in 0x4000. Their
    map faces index the input channel's vertices, then the created ones.
    Blender keeps no table of the input map vertices, so a face that uses one
    gets zero UVs, like a face in a channel without usable map faces.
    """
    sections = []
    for chunk in blob.children:
        if chunk.types == MESH_DELTA_MAP_CHANNEL:
            sections.append({})
        if sections and MESH_DELTA_MAP_CHANNEL <= chunk.types <= MESH_DELTA_MAP_FACE_CREATE:
            sections[-1].setdefault(chunk.types, chunk)
    maps = {}
    for section in sections:
        channel = _u32(section.get(MESH_DELTA_MAP_CHANNEL))
        count = _u32(section.get(MESH_DELTA_MAP_VERTEX_COUNT))
        table = SimpleNamespace(get_first=section.get)
        coords = _mesh_delta_table(table, MESH_DELTA_MAP_VERTEX_CREATE, [("co", "<f4", 3)])["co"]
        faces = _mesh_delta_table(table, MESH_DELTA_MAP_FACE_CREATE, [("v", "<u4", 3)])["v"].astype(np.int64)
        if channel is None or count is None or not created_faces or len(faces) != created_faces:
            continue
        faces -= count
        known = ((faces >= 0) & (faces < len(coords))).all(axis=1)
        uvs = np.zeros((created_faces, 3, 2), dtype=np.float32)
        uvs[known] = coords[faces[known]][:, :, :2]
        maps[channel] = uvs
    return maps


def get_mesh_delta(blob, vertex_count, face_count):
    """Decode MeshDelta Edit Mesh local data (0x2512 -> 0x4000), or None.

    MAX appends created and cloned vertices to the input ones and moves the
    input vertices, remaps corners and changes smoothing and materials of
    input faces, appends created faces, and deletes marked input vertices
    and faces last; so every index here counts the input elements, then the
    new ones. Returns the get_edit_mesh() layout plus

    - ``new_vertices`` (N x 3) and ``vertex_originals`` (N, -1 for none):
      a clone's position is an offset from its original;
    - ``corner_changes``: (face, corner, vertex) triples;
    - ``smoothing_changes`` {face: (mask, groups)};
    - ``material_changes`` {face: 0-based material ID};
    - ``new_faces``: (vertex triple, smoothing groups, material ID) each;
    - ``new_maps``: see _mesh_delta_maps.

    None means the delta holds an unknown chunk or a malformed table, or was
    made for another mesh. Edit Mesh works on a triangle mesh, so above an
    Editable Poly its face count is the triangle count. Vertex order survives
    that conversion, so a delta of moves alone still applies there.
    """
    if any(chunk.types not in MESH_DELTA_KNOWN for chunk in blob.children):
        return None
    counts = _u32(blob.get_first(MESH_DELTA_VERTEX_COUNT)), _u32(blob.get_first(MESH_DELTA_FACE_COUNT))
    if counts == (0, 0):
        # MAX has not evaluated this Edit Mesh yet, so it holds no edit.
        if any(chunk.types in MESH_DELTA_OPERATIONS for chunk in blob.children):
            return None
    elif counts[0] != vertex_count:
        return None
    try:
        return _read_mesh_delta(blob, vertex_count, face_count)
    except ValueError:
        return None


def _read_mesh_delta(blob, vertex_count, face_count):
    faces_match = _u32(blob.get_first(MESH_DELTA_FACE_COUNT)) == face_count
    point, triple = ("co", "<f4", 3), ("v", "<u4", 3)
    old_creates = _mesh_delta_table(blob, MESH_DELTA_VERTEX_CREATE_OLD, [point])
    creates = _mesh_delta_table(blob, MESH_DELTA_VERTEX_CREATE, [("original", "<u4"), point])
    originals = creates["original"].astype(np.int64)
    originals[creates["original"] == MESH_DELTA_NONE] = -1
    _check_indices(originals, vertex_count, "original vertex")
    originals = np.concatenate((np.full(len(old_creates), -1, dtype=np.int64), originals))
    new_vertices = np.vstack((old_creates["co"], creates["co"])).astype(np.float64)
    total = vertex_count + len(new_vertices)

    moves = _mesh_delta_table(blob, MESH_DELTA_VERTEX_MOVE, [("vertex", "<u4"), point])
    _check_indices(moves["vertex"], total, "vertex")
    offsets = None
    if len(moves):
        offsets = np.zeros((total, 3), dtype=np.float64)
        np.add.at(offsets, moves["vertex"].astype(np.int64), moves["co"].astype(np.float64))

    face_fields = [triple, ("smoothing", "<u4"), ("flags", "<u4")]
    old_faces = _mesh_delta_table(blob, MESH_DELTA_FACE_CREATE_OLD, face_fields)
    faces = _mesh_delta_table(blob, MESH_DELTA_FACE_CREATE, [("original", "<u4"), *face_fields])
    new_faces = []
    for table in (old_faces, faces):
        _check_indices(table["v"], total, "created face vertex")
        # Face flags keep edge visibility in the low bits, the material ID high.
        new_faces.extend(
            (tuple(vertices), smoothing, flags >> 16) for vertices, smoothing, flags in
            zip(table["v"].tolist(), table["smoothing"].tolist(), table["flags"].tolist()))

    remaps = _mesh_delta_table(blob, MESH_DELTA_FACE_REMAP, [("face", "<u4"), ("flags", "<u4"), triple])
    changes = _mesh_delta_table(blob, MESH_DELTA_FACE_CHANGE, [("face", "<u4"), ("flags", "<u4"), ("value", "<u4")])
    smooths = _mesh_delta_table(blob, MESH_DELTA_FACE_SMOOTH, [("face", "<u4"), ("mask", "<u4"), ("groups", "<u4")])
    if not faces_match:
        # Without the faces the delta was made for, only vertex moves mean anything.
        if len(new_vertices) or new_faces or len(remaps) or len(changes) or len(smooths) or any(
                blob.get_first(kind) is not None for kind in (MESH_DELTA_VERTEX_DELETE, MESH_DELTA_FACE_DELETE)):
            return None
    for table in (remaps, changes, smooths):
        _check_indices(table["face"], face_count, "face")
    corner_changes = [
        (face, corner, vertices[corner])
        for face, flags, vertices in zip(remaps["face"].tolist(), remaps["flags"].tolist(), remaps["v"].tolist())
        for corner in range(3) if flags >> corner & 1
    ]
    _check_indices([vertex for _, _, vertex in corner_changes], total, "remapped vertex")
    dead_vertices = _mesh_delta_bits(blob, MESH_DELTA_VERTEX_DELETE, vertex_count)
    alive_vertices = np.concatenate((np.flatnonzero(~dead_vertices), np.arange(vertex_count, total)))
    return {
        "vertex_count": vertex_count,
        "face_count": face_count,
        "offsets": offsets,
        "alive_vertices": alive_vertices.astype(np.int64),
        "alive_faces": np.flatnonzero(~_mesh_delta_bits(blob, MESH_DELTA_FACE_DELETE, face_count)),
        "faces": None,
        "smoothing": None,
        "new_vertices": new_vertices,
        "vertex_originals": originals,
        "corner_changes": corner_changes,
        "smoothing_changes": {
            face: (mask, groups) for face, mask, groups in
            zip(smooths["face"].tolist(), smooths["mask"].tolist(), smooths["groups"].tolist())},
        "material_changes": {
            face: value >> 5 & 0xFFFF for face, flags, value in
            zip(changes["face"].tolist(), changes["flags"].tolist(), changes["value"].tolist())
            if flags & FACE_CHANGE_MATERIAL},
        "new_faces": new_faces,
        "new_maps": _mesh_delta_maps(blob, len(new_faces)),
    }


CORNER_DATA_FIELDS = {
    'FLOAT': ("value", 1, np.float32),
    'INT': ("value", 1, np.int32),
    'FLOAT2': ("vector", 2, np.float32),
    'FLOAT_VECTOR': ("vector", 3, np.float32),
    'FLOAT_COLOR': ("color", 4, np.float32),
    'BYTE_COLOR': ("color", 4, np.float32),
}


def copy_corner_data(mesh, new, corner_loops):
    """Copy UV maps, color and other face-corner attributes to a rebuilt mesh.

    ``corner_loops`` gives, for each corner of ``new``, the source loop, or
    -1 for a corner without one, which gets zeros.
    UV maps are copied first and in order so channel 1 keeps index 0.
    """
    uv_names = [layer.name for layer in mesh.uv_layers]
    names = uv_names + [
        attribute.name for attribute in mesh.attributes
        if attribute.domain == 'CORNER'
        and not attribute.name.startswith(".")
        and attribute.name not in uv_names
    ]
    for name in names:
        attribute = mesh.attributes[name]
        field = CORNER_DATA_FIELDS.get(attribute.data_type)
        if field is None:
            continue
        key, width, dtype = field
        values = np.empty(len(mesh.loops) * width, dtype=dtype)
        attribute.data.foreach_get(key, values)
        # A trailing zero row serves corners without a source loop (-1).
        rows = np.vstack((values.reshape(-1, width), np.zeros((1, width), dtype=dtype)))
        target = new.attributes.new(name=name, type=attribute.data_type, domain='CORNER')
        target.data.foreach_set(key, rows[corner_loops].ravel())
    if mesh.uv_layers.active is not None and mesh.uv_layers.active.name in new.uv_layers:
        new.uv_layers.active = new.uv_layers[mesh.uv_layers.active.name]
    active_color = mesh.color_attributes.active_color
    if active_color is not None and active_color.name in new.color_attributes:
        new.color_attributes.active_color = new.color_attributes[active_color.name]
    render = mesh.color_attributes.render_color_index
    if 0 <= render < len(mesh.color_attributes):
        found = new.color_attributes.find(mesh.color_attributes[render].name)
        if found >= 0:
            new.color_attributes.render_color_index = found


def set_created_uvs(new, created, maps):
    """Map the faces an Edit Mesh created, the last ones of ``new``.

    ``created`` lists which of the delta's faces were built.
    """
    if not created:
        return
    for channel, created_uvs in maps.items():
        layer = new.uv_layers.get(uv_map_name(channel)) if channel > 0 else None
        if layer is None:
            continue
        uvs = np.empty(len(new.loops) * 2, dtype=np.float32)
        layer.uv.foreach_get("vector", uvs)
        uvs[-len(created) * 6:] = created_uvs[created].ravel()
        layer.uv.foreach_set("vector", uvs)


def apply_edit_mesh(obj, edit):
    """Rebuild obj's mesh as the Edit Mesh output. Returns True when applied.

    Output face i comes from surviving input face i: its material, UVs, and
    (unless the Edit Mesh stores new ones) smoothing groups are carried over.
    Faces a MeshDelta creates follow them, with their stored smoothing group
    and material ID, and the UVs created for them, or zero UVs.
    """
    mesh = obj.data
    source = face_sources.get(mesh.as_pointer()) if obj.type == 'MESH' else None
    if (
        source is None
        or source[0] != edit["face_count"]
        or has_split_faces(source)
        or len(mesh.vertices) != edit["vertex_count"]
    ):
        return False
    new_faces = edit.get("new_faces", ())
    corner_changes = {}
    for face, corner, vertex in edit.get("corner_changes", ()):
        corner_changes.setdefault(face, []).append((corner, vertex))
    smoothing_changes = edit.get("smoothing_changes", {})
    material_changes = edit.get("material_changes", {})
    material_slot = edit_poly_material_slot(obj)
    if (new_faces or material_changes) and len(mesh.materials) > 1 and material_slot(0) is None:
        return False
    positions = np.empty(len(mesh.vertices) * 3, dtype=np.float64)
    mesh.vertices.foreach_get("co", positions)
    positions = positions.reshape(-1, 3)
    new_vertices = edit.get("new_vertices")
    if new_vertices is not None and len(new_vertices):
        originals = edit["vertex_originals"]
        cloned = originals >= 0
        new_vertices = new_vertices.copy()
        new_vertices[cloned] += positions[originals[cloned]]
        positions = np.vstack((positions, new_vertices))
    if edit["offsets"] is not None:
        positions = positions + edit["offsets"]
    alive_vertices = edit["alive_vertices"]
    remap = -np.ones(len(positions), dtype=np.int64)
    remap[alive_vertices] = np.arange(len(alive_vertices))

    loop_start = np.empty(len(mesh.polygons), dtype=np.int32)
    loop_total = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", loop_start)
    mesh.polygons.foreach_get("loop_total", loop_total)
    loop_vertices = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", loop_vertices)
    material_index = np.zeros(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("material_index", material_index)
    groups = mesh.attributes.get("max_smoothing_group")
    old_smoothing = np.zeros(len(mesh.polygons), dtype=np.int32)
    if groups is not None and groups.domain == 'FACE':
        groups.data.foreach_get("value", old_smoothing)
    old_smoothing = old_smoothing.view(np.uint32)  # group 32 is the attribute's sign bit
    polygon_of = {int(face): index for index, face in enumerate(source[1])}

    faces, face_materials, corner_loops, smoothing, kept = [], [], [], [], []
    for out_index, in_face in enumerate(edit["alive_faces"]):
        poly = polygon_of.get(int(in_face))
        if poly is None:
            continue
        start, total = int(loop_start[poly]), int(loop_total[poly])
        loops = range(start, start + total)
        if edit["faces"] is not None:
            face = edit["faces"][out_index]
        else:
            face = loop_vertices[start:start + total].astype(np.int64)
            for corner, vertex in corner_changes.get(int(in_face), ()):
                if total != 3:
                    return False
                face[corner] = vertex
            face = remap[face]
            if (face < 0).any():
                return False
        if len(set(face.tolist())) != len(face):
            continue
        if edit["faces"] is None:
            corners = loops  # a remapped corner keeps its map vertex
        else:
            corners = []
            for vertex in face:
                match = next((loop for loop in loops if remap[loop_vertices[loop]] == vertex), None)
                corners.append(start if match is None else match)
        faces.append(face)
        kept.append(out_index)
        corner_loops.extend(corners)
        groups = int(edit["smoothing"][out_index]) if edit["smoothing"] is not None else int(old_smoothing[poly])
        mask, value = smoothing_changes.get(int(in_face), (0, 0))
        smoothing.append(groups & ~mask | value & mask)
        material_id = material_changes.get(int(in_face))
        if material_id is None or len(mesh.materials) <= 1:
            face_materials.append(int(material_index[poly]))
        else:
            face_materials.append(material_slot(material_id))

    # MeshDelta-created faces follow the surviving input faces. Their corners
    # have no source loop (-1); set_created_uvs maps them.
    created = []
    for number, (vertices, group, material_id) in enumerate(new_faces):
        face = remap[np.asarray(vertices, dtype=np.int64)]
        if (face < 0).any() or len(set(face.tolist())) != len(face):
            continue
        faces.append(face)
        kept.append(len(edit["alive_faces"]) + number)
        created.append(number)
        corner_loops.extend((-1,) * len(face))
        smoothing.append(group)
        face_materials.append(material_slot(material_id) if len(mesh.materials) > 1 else 0)

    shape = Mesh3d()
    shape.verts = positions[alive_vertices].astype(np.float32).ravel()
    new = draw_shape(mesh.name, shape, faces)
    corner_loops = np.asarray(corner_loops, dtype=np.int64)
    copy_corner_data(mesh, new, corner_loops)
    set_created_uvs(new, created, edit.get("new_maps", {}))
    for material in mesh.materials:
        new.materials.append(material)
    new.update(calc_edges=True)
    if len(face_materials):
        new.polygons.foreach_set("material_index", np.asarray(face_materials, dtype=np.int32))
    apply_smoothing_groups(new, np.asarray(smoothing, dtype=np.uint32))
    new.update()
    max_modifiers.copy_creases(mesh, new, corner_loops)
    face_sources[new.as_pointer()] = (
        len(edit["alive_faces"]) + len(new_faces), np.asarray(kept, dtype=np.int64)
    )
    edit_mesh_outputs.add(new.as_pointer())
    replace_mesh(obj, new)
    return True


def edit_poly_state(mesh):
    """A max_editpoly.PolyState of ``mesh``, whose vertices and faces are MAX's."""
    count = len(mesh.vertices)
    positions = np.empty(count * 3, dtype=np.float64)
    mesh.vertices.foreach_get("co", positions)
    loop_start = np.empty(len(mesh.polygons), dtype=np.int64)
    loop_total = np.empty(len(mesh.polygons), dtype=np.int64)
    mesh.polygons.foreach_get("loop_start", loop_start)
    mesh.polygons.foreach_get("loop_total", loop_total)
    loop_vertices = np.empty(len(mesh.loops), dtype=np.int64)
    mesh.loops.foreach_get("vertex_index", loop_vertices)
    materials = np.zeros(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("material_index", materials)
    smoothing = np.zeros(len(mesh.polygons), dtype=np.int32)
    groups = mesh.attributes.get("max_smoothing_group")
    if groups is not None and groups.domain == 'FACE' and groups.data_type == 'INT':
        groups.data.foreach_get("value", smoothing)
    corners = [np.arange(start, start + total) for start, total in zip(loop_start, loop_total)]
    faces = [loop_vertices[corner] for corner in corners]
    state = max_editpoly.PolyState(positions, faces, corners, materials, smoothing.view(np.uint32))
    state.has_smoothing = groups is not None
    return state


def edit_poly_material_slot(obj):
    """Function mapping a 0-based MAX material ID to obj's material index."""
    slot_map = material_slot_maps.get(obj.as_pointer())

    def slot(material_id):
        if slot_map is None:
            # One material or none: every face already uses it.
            return 0 if len(obj.data.materials) <= 1 else None
        return int(remap_material_indices(np.array([material_id]), slot_map)[0])
    return slot


def apply_edit_poly(obj, mod_app, node_name, ordered=True, faces_ordered=None):
    """Replay an Edit Poly modifier's history on obj's mesh.

    ``ordered`` says the mesh still has MAX's vertex and face order, and
    ``faces_ordered`` (default: ``ordered``) its face order alone; with only
    face order, operations that select or move vertices are not replayed.
    Without either, only a history that changes nothing is accepted. Returns
    'APPLIED', 'FACES' (applied; only the face order is known to be MAX's),
    'REORDERED' (applied, but the output's element order is not known to be
    MAX's) or None when the modifier is left out.
    """
    if faces_ordered is None:
        faces_ordered = ordered
    kept_order = 'APPLIED' if ordered else 'FACES'
    mesh = obj.data
    source = face_sources.get(mesh.as_pointer())
    local = mod_app.get_first(max_editpoly.LOCAL_DATA) if mod_app is not None else None
    if local is None:
        return None
    try:
        history = max_editpoly.read_history(local)
        noop = history is not None and max_editpoly.is_noop(history, node_name)
    except ValueError as exc:
        note("Modifier", "Edit Poly not applied: %s" % exc)
        return None
    if history is None:
        return None
    if noop:
        # The output equals the input; it is MAX's only if MAX saw the same mesh.
        if not faces_ordered or source is None:
            return 'REORDERED'
        return 'REORDERED' if max_editpoly.count_mismatch(edit_poly_state(mesh), history) else kept_order
    # Primitives are rebuilt here, not read: their vertex order is not MAX's.
    if not faces_ordered or source is None:
        return None
    state = edit_poly_state(mesh)
    state.vertex_order_known = ordered
    moves_only = max_editpoly.moves_only(history)
    if has_split_faces(source) and not moves_only:
        note("Modifier", "Edit Poly not applied: faces with holes were triangulated on import")
        return None
    if source[0] != len(mesh.polygons) and not moves_only:
        # Degenerate faces were dropped on import: face selections no longer line up.
        note("Modifier", "Edit Poly not applied: %d of %d MAX faces imported"
             % (len(mesh.polygons), source[0]))
        return None
    if not state.has_smoothing and any(
            op.id in (max_editpoly.OP_SET_SMOOTHING, max_editpoly.OP_AUTOSMOOTH)
            and max_editpoly.acts(op) for op in history['operations']):
        note("Modifier", "Edit Poly not applied: the mesh has no smoothing groups to edit")
        return None
    reason = max_editpoly.replay(state, history, node_name, edit_poly_material_slot(obj))
    if reason is not None:
        note("Modifier", "Edit Poly not applied: %s" % reason)
        return None
    if state.topology_changed:
        rebuild_edit_poly_mesh(obj, state)
    else:
        mesh.vertices.foreach_set("co", state.positions.astype(np.float32).ravel())
        mesh.polygons.foreach_set("material_index", state.materials)
        if state.smoothing_changed:
            apply_smoothing_groups(mesh, state.smoothing)
        mesh.update()
    edit_mesh_outputs.add(obj.data.as_pointer())
    if not state.face_order_known:
        # Split faces were appended in an order MAX may not share.
        return 'REORDERED'
    if moves_only and max_editpoly.count_mismatch(state, history):
        # Moved in place, but MAX's mesh had other faces (joined triangles,
        # faces dropped on import), so its face order is not ours.
        return 'REORDERED'
    return kept_order


def replace_mesh(obj, new):
    """Give obj the rebuilt mesh ``new``, under the old mesh's name.

    The old mesh is removed unless another object still uses it. Its live
    modifiers go with obj to the new mesh.
    """
    mesh = obj.data
    name = mesh.name
    obj.data = new
    if mesh.as_pointer() in live_modifiers:
        live_modifiers[new.as_pointer()] = list(live_modifiers[mesh.as_pointer()])
    if mesh.users == 0:
        face_sources.pop(mesh.as_pointer(), None)
        live_modifiers.pop(mesh.as_pointer(), None)
        hidden_edges.pop(mesh.as_pointer(), None)
        mesh_selections.pop(mesh.as_pointer(), None)
        bpy.data.meshes.remove(mesh)
        new.name = name


def rebuild_edit_poly_mesh(obj, state):
    """Replace obj's mesh with the replayed Edit Poly output."""
    mesh = obj.data
    shape = Mesh3d()
    shape.verts = state.positions.astype(np.float32).ravel()
    new = draw_shape(mesh.name, shape, state.faces)
    corner_loops = (np.concatenate(state.corners) if state.corners
                    else np.empty(0, dtype=np.int64))
    copy_corner_data(mesh, new, corner_loops)
    for material in mesh.materials:
        new.materials.append(material)
    new.update(calc_edges=True)
    if state.face_count:
        new.polygons.foreach_set("material_index", state.materials)
    if state.has_smoothing:
        apply_smoothing_groups(new, state.smoothing)
    new.update()
    max_modifiers.copy_creases(mesh, new, corner_loops)
    face_sources[new.as_pointer()] = (state.face_count, np.arange(state.face_count))
    edit_mesh_outputs.add(new.as_pointer())
    replace_mesh(obj, new)


# What the modifiers above work on, as (kind, mask of MAX faces for 'FACE').
WHOLE_OBJECT = 'OBJECT', None
OTHER_SELECTION = 'OTHER', None  # vertices or edges: face operations ignore it
UNKNOWN_SELECTION = 'UNKNOWN', None


def edit_mesh_selection(modifier, mod_app, face_count):
    """The selection an Edit Mesh hands up its stack.

    Its level is in the modifier (0x2800, a uint16): 0 is the whole object. Faces are
    level 2 in the 3ds Max 3 layout, where only 0 and 2 were seen, and 3 or
    above with a MeshDelta (then vertices and edges are 1 and 2).
    """
    chunk = modifier.get_first(0x2800)
    level = struct.unpack("<H", chunk.data[:2])[0] if chunk is not None and isinstance(chunk.data, bytes) and (
        len(chunk.data) >= 2) else None
    if level == 0:
        return WHOLE_OBJECT
    local = mod_app.get_first(0x2512) if mod_app is not None else None
    blob = local.get_first(0x4000) if local is not None else None
    if level is None or local is None:
        return UNKNOWN_SELECTION
    if blob is not None and level in (1, 2):
        return OTHER_SELECTION
    if blob is None and level != 2:
        return UNKNOWN_SELECTION
    owner, chunk_type = (blob, 0x0420) if blob is not None else (local, 0x2755)
    if owner.get_first(chunk_type) is None:
        return UNKNOWN_SELECTION
    try:
        return 'FACE', _mesh_delta_bits(owner, chunk_type, face_count)
    except ValueError:
        return UNKNOWN_SELECTION


def get_mesh_selection(meshchunk, face_count):
    """The selection a saved mesh (0x08FE) hands up its stack: 0x092A is the
    SDK's MESH_OBJECT, VERTEX, FACE, EDGE flag and 0x092D the face selection.
    """
    level = _u32(meshchunk.get_first(0x092A))
    if level is None or level == 1:
        return WHOLE_OBJECT
    if level != 4:
        return OTHER_SELECTION
    try:
        return 'FACE', _mesh_delta_bits(meshchunk, 0x092D, face_count)
    except ValueError:
        return UNKNOWN_SELECTION


def evaluate_stack(obj, stack, mod_apps, uv_enabled, node_name=None, generated=None, used=None):
    """Evaluate supported modifiers bottom-up; return the stack indices used.

    A caller's ``used`` set is filled as modifiers are applied, so it is right
    even when a modifier raises.

    ``generated`` is the index of the modifier obj's mesh was built from: a
    Lathe, Extrude, Bevel or Sweep, or the Edit Spline whose shape was filled
    (``len(stack)`` when that was the base shape). Evaluation continues above
    it, with the stack's shape but neither MAX's vertex nor face order.

    Modifiers are reproduced only while the mesh still equals the stack's
    state at that point; after any modifier that is not evaluated,
    geometry-dependent modifiers stop. ``ordered`` also requires MAX's
    vertex and face order, which Edit Mesh and Edit Poly need; Edit Poly can
    also replay face operations with ``faces_ordered`` alone (above a
    Symmetry, whose welded vertex order is not known). Unwrap UVW replaces the
    whole channel by face index, so it applies whenever its faces match and
    the order is still MAX's. Once a Blender modifier (TurboSmooth, Shell) is
    added, only further Blender modifiers can follow it.
    """
    used = set() if used is None else used
    shaped = ordered = faces_ordered = len(mod_apps) == len(stack)
    live = False
    reordered = False  # vertex or face order no longer MAX's, whatever follows
    pointer = obj.data.as_pointer() if obj.data is not None else None  # an empty has no data
    if pointer in unordered_meshes:
        ordered = faces_ordered = False
        reordered = True
    # Sub-object selections limit the modifiers above them.
    selection = mesh_selections.get(pointer, WHOLE_OBJECT)
    first = len(stack) - 1
    if generated is not None:
        if generated < len(stack):
            used.add(generated)
        first = generated - 1
        ordered = faces_ordered = False
        reordered = True
    for index in range(first, -1, -1):
        modifier = stack[index]
        uid = get_guid(modifier) if modifier is not None else None
        mod_app = mod_apps[index] if len(mod_apps) == len(stack) else None
        if uid == EDIT_MESH_MODIFIER and ordered and not live and obj.type == 'MESH':
            source = face_sources.get(obj.data.as_pointer())
            edit = (
                get_edit_mesh(mod_app, len(obj.data.vertices), source[0])
                if source is not None
                else None
            )
            if edit is not None and apply_edit_mesh(obj, edit):
                used.add(index)
                selection = edit_mesh_selection(modifier, mod_app, face_sources[obj.data.as_pointer()][0])
                continue
        elif uid == max_editpoly.EDIT_POLY and shaped and not live and obj.type == 'MESH':
            result = apply_edit_poly(obj, mod_app, node_name, ordered, faces_ordered)
            if result is not None:
                used.add(index)
                selection = UNKNOWN_SELECTION
                if result != 'APPLIED':
                    ordered = False
                if result == 'REORDERED':
                    faces_ordered = False
                continue
        elif uid == UVW_MAP_MODIFIER and shaped and not live and obj.type == 'MESH':
            if not uv_enabled:
                continue
            mapping = get_uvw_mapping(modifier, mod_app)
            if mapping is not None:
                apply_uvw_mappings(obj, [mapping], selection[1])
                used.add(index)
                continue
        elif uid in UNWRAP_MODIFIERS:
            if not uv_enabled:
                continue
            if not live and not reordered:
                unwrap = get_unwrap_uvs(modifier)
                if unwrap is not None and apply_unwrap(obj, unwrap, selection[1]):
                    used.add(index)
            continue
        elif uid in max_modifiers.BAKED and shaped and not live and obj.type == 'MESH':
            result = apply_baked_modifier(obj, modifier, mod_app, uid, selection)
            if result is not None:
                used.add(index)
                if uid in (max_modifiers.SYMMETRY, max_modifiers.MIRROR) and selection != WHOLE_OBJECT:
                    selection = UNKNOWN_SELECTION
                if result != 'APPLIED':
                    ordered = False
                if result == 'REORDERED':
                    faces_ordered = False
                if result != 'APPLIED' or uid in (max_modifiers.SYMMETRY, max_modifiers.MIRROR):
                    # Unwrap pairs corners too; a mirrored face's first corner is not known.
                    reordered = True
                continue
        elif uid == max_modifiers.MESH_SELECT and _u32(modifier.get_first(0x0100)) in (0, 1):
            # The mesh itself stays as it is; levels above vertices were not seen.
            used.add(index)
            selection = OTHER_SELECTION if _u32(modifier.get_first(0x0100)) else WHOLE_OBJECT
            continue
        elif uid == max_modifiers.STL_CHECK and max_modifiers.stl_check_is_off(
                get_modifier_values(get_references(modifier)[:1])):
            used.add(index)
            continue
        elif uid in max_modifiers.LIVE and shaped and obj.type == 'MESH':
            spec = get_live_modifier(obj, modifier, uid)
            if spec is not None:
                if uid != max_modifiers.SHELL and spec[1].get('polygons', True) and ordered:
                    merge_hidden_edges(obj.data)
                for message in max_modifiers.add_live(obj, spec):
                    note("Modifier", message)
                live_modifiers.setdefault(obj.data.as_pointer(), []).append(spec)
                used.add(index)
                live = reordered = True
                continue
        elif uid == max_modifiers.SYMMETRY and live and shaped and obj.type == 'MESH':
            # The mesh below is only known once Blender subdivides it, so the
            # Symmetry becomes a Mirror modifier (see place_symmetry_planes).
            spec = get_live_symmetry(modifier, mod_app)
            if spec is not None:
                max_modifiers.add_live(obj, spec)
                live_modifiers.setdefault(obj.data.as_pointer(), []).append(spec)
                used.add(index)
                continue
        shaped = ordered = faces_ordered = False
        selection = UNKNOWN_SELECTION
    return used


def merge_hidden_edges(mesh):
    """Turn an Editable Mesh's triangles into the polygons MAX smooths."""
    hidden = hidden_edges.pop(mesh.as_pointer(), None)
    if hidden is not None and max_modifiers.merge_hidden_edges(mesh, hidden):
        face_sources[mesh.as_pointer()] = (len(mesh.polygons), np.arange(len(mesh.polygons)))
        edit_mesh_outputs.add(mesh.as_pointer())


def get_live_symmetry(modifier, mod_app):
    """(class ID, settings) of a Symmetry above a Blender modifier, or None."""
    settings = max_modifiers.symmetry_settings(get_primitive_parameters(modifier, get_references, get_reference))
    refs = get_references(modifier)
    if settings is None or len(refs) < 2:
        return None
    gizmo = np.array(create_matrix(refs[1])) if refs[1] is not None else np.eye(4)
    frame = max_modifiers.symmetry_frame(gizmo, get_context_matrix(mod_app))
    plane = max_modifiers.symmetry_plane(frame, settings) if frame is not None else None
    if plane is None:
        return None
    return max_modifiers.SYMMETRY, dict(settings, plane=plane)


def place_symmetry_planes(imported_nodes):
    """Give each Mirror modifier its plane, once objects are in their collections."""
    for node, nodename, objects in imported_nodes:
        for obj in objects:
            if obj.type != 'MESH':
                continue
            planes = [settings['plane'] for kind, settings in live_modifiers.get(obj.data.as_pointer(), ())
                      if kind == max_modifiers.SYMMETRY]
            mirrors = [modifier for modifier in obj.modifiers if modifier.type == 'MIRROR']
            for modifier, plane in zip(mirrors, planes):
                max_modifiers.place_symmetry(obj, modifier, plane)


def get_live_modifier(obj, modifier, uid):
    """(class ID, settings) of a TurboSmooth, MeshSmooth or Shell, or None."""
    params = get_primitive_parameters(modifier, get_references, get_reference)
    if uid in (max_modifiers.TURBOSMOOTH, max_modifiers.MESHSMOOTH):
        decode = (max_modifiers.turbosmooth_settings if uid == max_modifiers.TURBOSMOOTH
                  else max_modifiers.meshsmooth_settings)
        settings = decode(params)
        if settings is None:
            return None
        separated = max_modifiers.separate_faces(obj.data, settings)
        # Without iterations there is no result to smooth.
        if settings['smooth_result'] and (settings['iterations'] or settings['render_iterations']):
            max_modifiers.smooth_result(obj.data, apply_smoothing_groups, separated)
            edit_mesh_outputs.add(obj.data.as_pointer())
    else:
        settings = max_modifiers.shell_settings(params)
        if settings is None or face_sources.get(obj.data.as_pointer()) is None:
            return None  # primitives keep their size in the object scale
    return uid, settings


def get_modifier_values(refs):
    """Inline values of a modifier's legacy IParamBlock or ParamBlock2."""
    block = refs[0] if refs else None
    uid = get_guid(block) if block is not None else None
    if uid == LEGACY_PARAMBLOCK:
        return get_paramblock_values(block)
    if uid == 0x82:
        return max_modifiers.paramblock2_values(block)
    return None


def apply_mirror(obj, matrix, copy):
    """Reflect obj's mesh by ``matrix``, or add the reflection to it.

    The input vertices and faces come first and their mirrored copies follow
    in the same order. A reflected face runs the other way round, starting
    at the same corner; which corner MAX starts it at is not known.
    """
    state = edit_poly_state(obj.data)
    total, kept = face_sources[obj.data.as_pointer()]
    homogeneous = np.column_stack((state.positions, np.ones(state.vertex_count)))
    mirrored = (homogeneous @ matrix.T)[:, :3]
    shift = state.vertex_count if copy else 0
    faces = [np.roll(face[::-1], 1) + shift for face in state.faces]
    corners = [np.roll(corner[::-1], 1) for corner in state.corners]
    if copy:
        state.positions = np.vstack((state.positions, mirrored))
        state.faces, state.corners = state.faces + faces, state.corners + corners
        state.materials = np.tile(state.materials, 2)
        state.smoothing = np.tile(state.smoothing, 2)
        total, kept = total * 2, np.concatenate((kept, kept + total))
    else:
        state.positions, state.faces, state.corners = mirrored, faces, corners
    rebuild_edit_poly_mesh(obj, state)
    face_sources[obj.data.as_pointer()] = (total, kept)


def apply_baked_modifier(obj, modifier, mod_app, uid, selection):
    """Bake XForm, Material, Normal, Smooth, Symmetry or Mirror into obj's mesh.

    Returns None when not applied, 'REORDERED' when the mesh no longer has
    MAX's vertex and face order, 'FACES' when only its face order is still
    MAX's, and 'APPLIED' otherwise. ``selection`` is what the stack below
    hands up: Material sets only its faces, Normal and Smooth are skipped
    above a face selection, and XForm and Mirror above any sub-object level.
    """
    kind, selected = selection
    mesh = obj.data
    refs = get_references(modifier)
    if uid == max_modifiers.MATERIAL:
        values = get_modifier_values(refs)
        if kind == 'UNKNOWN' or values is None:
            return None
        material_id = max_modifiers.material_id(values)
        if material_id is None:
            return None
        slot_map = material_slot_maps.get(obj.as_pointer())
        if slot_map is None:
            # A single material: every face already uses it.
            return 'APPLIED' if len(mesh.materials) <= 1 else None
        indices = remap_material_indices(np.full(len(mesh.polygons), material_id), slot_map)
        if selected is not None:
            before = np.zeros(len(mesh.polygons), dtype=np.int32)
            mesh.polygons.foreach_get("material_index", before)
            indices = np.where(selected_polygons(mesh, selected), indices, before)
        return 'APPLIED' if max_modifiers.apply_material(mesh, indices) else None
    if uid in {max_modifiers.NORMAL, max_modifiers.SMOOTH}:
        values = get_modifier_values(refs)
        if kind in {'UNKNOWN', 'FACE'} or values is None:
            return None
        if uid == max_modifiers.NORMAL:
            settings = max_modifiers.normal_settings(values)
            if settings is None:
                return None
            max_modifiers.apply_normal(mesh, *settings)
            edit_mesh_outputs.add(mesh.as_pointer())
            return 'REORDERED' if any(settings) else 'APPLIED'
        settings = max_modifiers.smooth_settings(values)
        if settings is None:
            return None
        max_modifiers.apply_smooth(mesh, *settings, apply_smoothing_groups)
        edit_mesh_outputs.add(mesh.as_pointer())
        return 'APPLIED'
    # XForm, Symmetry and Mirror move vertices, which only primitives do not
    # store in object space (their size lives in the object scale).
    if face_sources.get(mesh.as_pointer()) is None:
        return None
    context = get_context_matrix(mod_app)
    if uid in {max_modifiers.XFORM, max_modifiers.MIRROR} and kind in {'FACE', 'OTHER'}:
        return None  # they would only take the selected vertices
    if uid == max_modifiers.XFORM:
        if not refs or refs[0] is None:
            return None
        center = get_position(refs[1]) if len(refs) > 1 and refs[1] is not None else None
        matrix = max_modifiers.xform_matrix(np.array(create_matrix(refs[0])), center, context)
        if matrix is None:
            note("Modifier", "XForm with a moved gizmo center not applied")
            return None
        max_modifiers.apply_xform(mesh, matrix)
        edit_mesh_outputs.add(mesh.as_pointer())
        return 'APPLIED'
    if uid == max_modifiers.MIRROR:
        values = get_modifier_values(refs[1:])
        settings = max_modifiers.mirror_settings(values) if values is not None else None
        if settings is None:
            return None
        gizmo = np.array(create_matrix(refs[0])) if refs[0] is not None else np.eye(4)
        frame = max_modifiers.symmetry_frame(gizmo, context)
        if frame is None:
            return None
        apply_mirror(obj, max_modifiers.mirror_matrix(frame, settings), settings['copy'])
        return 'APPLIED'
    settings = max_modifiers.symmetry_settings(get_primitive_parameters(modifier, get_references, get_reference))
    if settings is None or len(refs) < 2:
        return None
    gizmo = np.array(create_matrix(refs[1])) if refs[1] is not None else np.eye(4)
    frame = max_modifiers.symmetry_frame(gizmo, context)
    source = face_sources[mesh.as_pointer()]
    # MAX's face order follows the input's only if every MAX face was imported
    # as one polygon.
    complete = source[0] == len(mesh.polygons) == len(source[1]) and not has_split_faces(source)
    result = max_modifiers.apply_symmetry(mesh, frame, settings) if frame is not None else None
    if result is None:
        return None
    edit_mesh_outputs.add(mesh.as_pointer())
    faces_ordered, vertices_ordered = result
    if not (complete and faces_ordered):
        return 'REORDERED'
    face_sources[mesh.as_pointer()] = (len(mesh.polygons), np.arange(len(mesh.polygons)))
    return 'APPLIED' if vertices_ordered else 'FACES'


def apply_uvw_mappings(obj, mappings, selection=None):
    """Write UVW Map results, bottom of the stack first, to map channel 1.

    With a ``selection`` (a mask of MAX faces) the other faces keep theirs.
    """
    mesh = obj.data
    if obj.type != 'MESH' or not len(mesh.polygons):
        return
    positions = np.empty(len(mesh.vertices) * 3, dtype=np.float64)
    mesh.vertices.foreach_get("co", positions)
    loop_vertices = np.empty(len(mesh.loops), dtype=np.int32)
    mesh.loops.foreach_get("vertex_index", loop_vertices)
    loop_start = np.empty(len(mesh.polygons), dtype=np.int32)
    loop_total = np.empty(len(mesh.polygons), dtype=np.int32)
    mesh.polygons.foreach_get("loop_start", loop_start)
    mesh.polygons.foreach_get("loop_total", loop_total)
    for mapping, transform in mappings:
        uvw = map_corners(mapping, transform, positions, loop_vertices, loop_start, loop_total)
        layer = channel_one_layer(mesh)
        if layer is None:
            return
        uvs = uvw[:, :2].astype(np.float32)
        if selection is not None:
            kept = np.repeat(~selected_polygons(mesh, selection), loop_total)
            before = np.empty(len(mesh.loops) * 2, dtype=np.float32)
            layer.data.foreach_get("uv", before)
            uvs[kept] = before.reshape(-1, 2)[kept]
        layer.data.foreach_set("uv", uvs.ravel())


def create_shell(context, settings, node, shell, mat, mtx):
    refs = get_references(shell)
    created = []
    if refs:
        stack = refs[:-1]
        mod_apps = [child for child in shell.children if child.types == 0x2500]
        msh = refs[-1]
        # A Lathe, Extrude or Bevel on a shape makes the mesh the rest of
        # the stack works on.
        generator = spline_generator(stack, msh)
        if generator is not None:
            mod_app = mod_apps[generator] if len(mod_apps) == len(stack) else None
            created = create_spline_mesh(context, settings, node, msh, stack[generator], mod_app, mat,
                                         (stack, mod_apps, generator))
            if not created:
                generator = None
        else:
            # A Shell, Edit Poly or UVW Map works on the filled shape and is
            # evaluated below, so the mesh stands for the stack beneath it.
            filler = shape_filler(stack, msh)
            if filler is not None:
                created = create_filled_shape(context, settings, node, msh, mat, (stack, mod_apps, filler))
                if created:
                    generator = filler + 1
        if generator is None:
            object_list.clear()
            if (get_guid(msh) in {0x10, 0x14, 0x19} and 'PRIMITIVE' in settings[1] and not msh.get_first(0x08FE)
                    and any(get_guid(modifier) in TRIANGLE_MODIFIERS for modifier in stack if modifier is not None)):
                created, uid = create_box(context, settings, node, msh, mat, mtx, triangles=True), get_guid(msh)
            else:
                created, uid = create_mesh(context, settings, node, msh, mat, mtx)
        # Modifiers are stored top of the stack first; evaluate_stack walks
        # them bottom-up and reports which ones it could reproduce.
        applied = None
        for obj in created:
            used = set()
            try:
                evaluate_stack(obj, stack, mod_apps, 'UV' in settings[1], get_node_name(node), generator, used)
            except Exception as exc:
                # Keep the object, its transform and children: the mesh stays
                # as the last modifier that succeeded left it.
                note("Modifier", "stack evaluation stopped by an error: %s: %s" % (type(exc).__name__, exc))
            applied = used if applied is None else applied & used
        applied = applied or set()
        if generator is not None:
            # Edit Splines below the generator are in the shape it was built from.
            applied |= set(range(generator + 1, len(stack)))
        modifiers = [
            ref for index, ref in enumerate(stack)
            if ref is not None and index not in applied
        ]
        if modifiers:
            labels = []
            for modifier in modifiers:
                uid = get_guid(modifier)
                if uid == SKIN_MODIFIER:
                    if 'ARMATURE' in settings[1]:
                        continue  # Imported by max_rig.import_skins.
                    labels.append("Skin weights")
                elif uid == max_rig.MORPHER:
                    continue  # Imported by max_rig.import_morphers.
                elif (
                    uid == PHYSIQUE_MODIFIER
                    and get_super_id(modifier) == 0x810
                ):
                    if 'ARMATURE' in settings[1]:
                        continue  # Imported by max_rig.import_physiques.
                    labels.append("Physique weights")
                elif uid == EDIT_NORMALS_MODIFIER:
                    continue  # Reported by apply_saved_normals.
                else:
                    labels.append(get_cls_name(modifier))
            if labels:
                note("Modifier", "not applied: %s" % ", ".join(labels))
    return created


def add_primitive(context, operator, base_height=0.0, **size):
    """A Blender primitive at the world origin, its base raised to the pivot.

    The add operators otherwise place the object at the 3D cursor, and the
    node transform is applied on top of that location. MAX builds Box,
    Cylinder and Cone upward from the pivot (downward for a negative height)
    while Blender centers them, so their mesh is moved by half the signed
    height. Sphere, Torus and Plane are centered in both.
    """
    operator(align='WORLD', location=(0.0, 0.0, 0.0), rotation=(0.0, 0.0, 0.0), **size)
    obj = context.selected_objects[0]
    if base_height:
        obj.data.transform(mathutils.Matrix.Translation((0.0, 0.0, base_height / 2)))
    return obj


def create_plane(context, settings, node, plane, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search, resolver = settings
    parablock = get_references(plane)[0]
    if len(parablock.children[1].data) > 11:
        values = parablock.children
        length = get_float(values[1].data, len(values[1].data)-4)[0]
        width = get_float(values[2].data, len(values[2].data)-4)[0]
    else:
        try:
            length = get_float(parablock.children[2].get_first(0x100).data)[0]
            width = get_float(parablock.children[3].get_first(0x100).data)[0]    
        except:
            length = UNPACK_BOX_DATA(parablock.children[1].data)[6]
            width = UNPACK_BOX_DATA(parablock.children[2].data)[6]
    obj = add_primitive(context, bpy.ops.mesh.primitive_plane_add, size=1.0, scale=(width, length, 0.0))
    if name is not None:
        obj.name = name.data
    if ('MATERIAL' in obtypes):
        remember_slot_map(obj, adjust_material(resolver, obj, mat))
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def create_box(context, settings, node, box, mat, mtx, triangles=False):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search, resolver = settings
    mesh = Mesh3d()
    if build_box(mesh, get_primitive_parameters(box, get_references, get_reference), 'UV' in obtypes, triangles):
        return create_shape(context, settings, node, mesh, mat)[-1:]
    parablock = get_references(box)
    if parablock:
        values = parablock[0].children
        if len(parablock[0].children[1].data) > 11:
            length = get_float(values[1].data, len(values[1].data)-4)[0]
            width = get_float(values[2].data, len(values[2].data)-4)[0]
            depth = get_float(values[3].data, len(values[3].data)-4)[0]
        else:
            try:
                length = get_float(values[2].get_first(0x100).data)[0]
                width = get_float(values[3].get_first(0x100).data)[0]
                depth = get_float(values[4].get_first(0x100).data)[0]
            except:
                length = UNPACK_BOX_DATA(values[1].data)[6]
                width  = UNPACK_BOX_DATA(values[2].data)[6]
                depth = UNPACK_BOX_DATA(values[3].data)[6]
        height = -depth if (depth < 0) else depth
        obj = add_primitive(context, bpy.ops.mesh.primitive_cube_add, depth,
                            size=1.0, scale=(width, length, height))
        if name is not None:
            obj.name = name.data
        if ('MATERIAL' in obtypes):
            remember_slot_map(obj, adjust_material(resolver, obj, mat))
    else:
        obj = bpy.data.objects.new(name.data, None)
        context.view_layer.active_layer_collection.collection.objects.link(obj)
        obj.empty_display_type = 'CUBE'
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def create_sphere(context, settings, node, sphere, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search, resolver = settings
    parablock = get_references(sphere)[0]
    if len(parablock.children[1].data) > 11:
        values = parablock.children[1]
        rd = get_float(values.data, len(values.data)-4)[0]
    else:
        value = parablock.children[2].get_first(0x100)
        if value is None:
           value = parablock.children[3].get_first(0x100) 
        try:
            rd = get_float(value.data)[0]
        except:
            rd = UNPACK_BOX_DATA(parablock.children[1].data)[6]
    obj = add_primitive(context, bpy.ops.mesh.primitive_uv_sphere_add, radius=rd)
    if name is not None:
        obj.name = name.data
    if ('MATERIAL' in obtypes):
        remember_slot_map(obj, adjust_material(resolver, obj, mat))
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def create_torus(context, settings, node, torus, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search, resolver = settings
    parablock = get_references(torus)[0]
    if len(parablock.children[1].data) > 11:
        values = parablock.children
        rd1 = get_float(values[1].data, len(values[1].data)-4)[0]
        rd2 = get_float(values[2].data, len(values[2].data)-4)[0]
    else:
        try:
            rd1 = get_float(parablock.children[2].get_first(0x100).data)[0]
            rd2 = get_float(parablock.children[3].get_first(0x100).data)[0]
        except:
            rd1 = UNPACK_BOX_DATA(parablock.children[1].data)[6]
            rd2 = UNPACK_BOX_DATA(parablock.children[2].data)[6]
    obj = add_primitive(context, bpy.ops.mesh.primitive_torus_add, major_radius=rd1, minor_radius=rd2)
    if name is not None:
        obj.name = name.data
    if ('MATERIAL' in obtypes):
        remember_slot_map(obj, adjust_material(resolver, obj, mat))
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def create_cylinder(context, settings, node, cylinder, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search, resolver = settings
    parablock = get_references(cylinder)
    if parablock:
        values = parablock[0].children
        if len(values[1].data) > 11:
            rd = get_float(values[1].data, len(values[1].data)-4)[0]
            hg = get_float(values[2].data, len(values[2].data)-4)[0]
        else:
            try:
                rd = get_float(values[2].get_first(0x100).data)[0]
                hg = get_float(values[3].get_first(0x100).data)[0]
            except:
                rd = UNPACK_BOX_DATA(values[1].data)[6]
                hg = UNPACK_BOX_DATA(values[2].data)[6]
        rad = -rd if (rd < 0) else rd
        height = -hg if (hg < 0) else hg
        obj = add_primitive(context, bpy.ops.mesh.primitive_cylinder_add, hg, radius=rad, depth=height)
        if name is not None:
            obj.name = name.data
        if ('MATERIAL' in obtypes):
            remember_slot_map(obj, adjust_material(resolver, obj, mat))
    else:
        obj = bpy.data.objects.new(name.data, None)
        context.view_layer.active_layer_collection.collection.objects.link(obj)
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def create_cone(context, settings, node, cone, mat, mtx):
    created = []
    name = node.get_first(0x0962)
    filename, obtypes, search, resolver = settings
    parablock = get_references(cone)[0]
    if len(parablock.children[1].data) > 11:
        values = parablock.children
        rd1 = get_float(values[1].data, len(values[1].data)-4)[0]
        rd2 = get_float(values[2].data, len(values[2].data)-4)[0]
        hgt = get_float(values[3].data, len(values[3].data)-4)[0]
    else:
        try:
            rd1 = get_float(parablock.children[2].get_first(0x100).data)[0]
            rd2 = get_float(parablock.children[3].get_first(0x100).data)[0]
            hgt = get_float(parablock.children[4].get_first(0x100).data)[0] 
        except:
            rd1 = UNPACK_BOX_DATA(parablock.children[1].data)[6]
            rd2 = UNPACK_BOX_DATA(parablock.children[2].data)[6]
            hgt = UNPACK_BOX_DATA(parablock.children[3].data)[6]
    height = -hgt if (hgt < 0) else hgt
    if hgt < 0:
        # Radius 1 stays at the pivot, now the top of the downward cone.
        rd1, rd2 = rd2, rd1
    obj = add_primitive(context, bpy.ops.mesh.primitive_cone_add, hgt, radius1=rd1, radius2=rd2, depth=height)
    if name is not None:
        obj.name = name.data
    if ('MATERIAL' in obtypes):
        remember_slot_map(obj, adjust_material(resolver, obj, mat))
    adjust_matrix(obj, mtx)
    created.append(obj)
    return created


def create_geosphere(context, settings, node, geosphere, mat):
    filename, obtypes, search, resolver = settings
    parameters = get_primitive_parameters(geosphere, get_references, get_reference)
    shape = build_geosphere(get_node_name(node), parameters, 'UV' in obtypes)
    if shape is None:
        note("Primitive", "GeoSphere parameters were not recognized")
        return []
    obj = bpy.data.objects.new(get_node_name(node), shape)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    if 'MATERIAL' in obtypes:
        remember_slot_map(obj, adjust_material(resolver, obj, mat))
    return [obj]


def create_rebuilt_primitive(context, settings, node, primitive, mat, builder, label, max_order=False):
    """Build a primitive's mesh; ``max_order`` tells whether in MAX's vertex and face order."""
    parameters = get_primitive_parameters(primitive, get_references, get_reference)
    mesh = Mesh3d()
    if not builder(mesh, parameters, 'UV' in settings[1]):
        note("Primitive", "%s parameters were not recognized" % label)
        return []
    created = create_shape(context, settings, node, mesh, mat)
    if not max_order:
        unordered_meshes.add(created[-1].data.as_pointer())
    return created


def stored_mesh_layout(source):
    """'TRI' or 'POLY' when another geometry class saves a standard mesh.

    Some plug-in objects serialize their cached mesh with the Editable Mesh
    (0x0914 vertices, 0x0912 faces) or Editable Poly (0x0100 vertices plus
    face records) chunks inside 0x08FE. Ported from FengLvv/io_scene_max.
    """
    if get_super_id(source) != 0x10 or get_guid(source) == BONE_OBJECT:
        return None
    geometry = source.get_first(0x08FE)
    if not getattr(geometry, 'children', None):
        return None

    def counted_records(kind, stride, minimum):
        chunk = geometry.get_first(kind)
        data = chunk.data if chunk is not None else None
        if not isinstance(data, bytes) or len(data) < 4:
            return False
        count = struct.unpack_from('<I', data)[0]
        return count >= minimum and len(data) == 4 + count * stride

    if counted_records(0x0914, 12, 3) and counted_records(0x0912, 20, 1):
        return 'TRI'
    vertices = geometry.get_first(0x0100)
    try:
        if vertices is None or len(get_poly_vertices(vertices.data)[1]) < 3:
            return None
    except ValueError:
        return None
    faces = geometry.get_first(0x011A)
    if faces is not None and isinstance(faces.data, bytes) and len(faces.data) >= 22:
        count, degree = struct.unpack_from('<II', faces.data)
        if 0 < count <= (len(faces.data) - 4) // 18 and 3 <= degree <= (len(faces.data) - 10) // 4:
            return 'POLY'
    if counted_records(0x0108, 24, 1):
        return 'POLY'
    for chunk in geometry.children:
        if chunk.types == 0x0118 and getattr(chunk, 'children', None):
            indices = chunk.get_first(0x0110)
            if (indices is not None and isinstance(indices.data, bytes) and len(indices.data) >= 16
                    and len(indices.data) == 4 + struct.unpack_from('<I', indices.data)[0] * 4):
                return 'POLY'
        if chunk.types == 0x0310 and isinstance(chunk.data, bytes) and len(chunk.data) >= 16:
            if 3 <= struct.unpack_from('<I', chunk.data)[0] <= (len(chunk.data) - 4) // 4:
                return 'POLY'
    return None


def create_stored_mesh(context, settings, node, msh, mat):
    layout = stored_mesh_layout(msh)
    if layout is None:
        return []
    reader = create_editable_poly if layout == 'POLY' else create_editable_mesh
    created = reader(context, settings, node, msh, mat)
    if created:
        note("Object", "read the standard saved mesh of %s" % get_cls_name(msh))
    return created


def create_skipable(context, node, skip):
    name = node.get_first(0x0962)
    if name is not None:
        name = name.data
        note("Object", "skipped unsupported %s" % skip)
    return []


def create_mesh(context, settings, node, msh, mat, mtx):
    created = []
    uid = get_guid(msh)
    if msh is not None:
        object_list.clear()
        if (uid in {POLY_MESH, EDIT_POLY}):
            created = create_editable_poly(context, settings, node, msh, mat)
        elif msh.get_first(0x08FE) and (uid in {0x10, 0x11, 0x12, 0x16, 0x19, EDIT_MESH}):
            created = create_editable_mesh(context, settings, node, msh, mat)
        elif (uid in {0x10, 0x14, 0x19} and 'PRIMITIVE' in settings[1]):
            created = create_box(context, settings, node, msh, mat, mtx)
        elif (uid == 0x011 and 'PRIMITIVE' in settings[1]):
            created = create_sphere(context, settings, node, msh, mat, mtx)
        elif (uid == 0x012 and 'PRIMITIVE' in settings[1]):
            created = create_cylinder(context, settings, node, msh, mat, mtx)
        elif (uid == 0x020 and 'PRIMITIVE' in settings[1]):
            created = create_torus(context, settings, node, msh, mat, mtx)
        elif (uid == CONE and 'PRIMITIVE' in settings[1]):
            created = create_cone(context, settings, node, msh, mat, mtx)
        elif (uid == PLANE and 'PRIMITIVE' in settings[1]):
            created = create_plane(context, settings, node, msh, mat, mtx)
        elif (uid == GEOSPHERE and 'PRIMITIVE' in settings[1]):
            created = create_geosphere(context, settings, node, msh, mat)
        elif (uid == CAPSULE and 'PRIMITIVE' in settings[1]):
            created = create_rebuilt_primitive(
                context, settings, node, msh, mat, build_capsule, "Capsule")
        elif (uid == TUBE and 'PRIMITIVE' in settings[1]):
            created = create_rebuilt_primitive(
                context, settings, node, msh, mat, build_tube, "Tube")
        elif (uid == CHAMFER_BOX and 'PRIMITIVE' in settings[1]):
            created = create_rebuilt_primitive(
                context, settings, node, msh, mat, build_chamfer_box, "ChamferBox", max_order=True)
        elif (uid == CHAMFER_CYL and 'PRIMITIVE' in settings[1]):
            created = create_rebuilt_primitive(
                context, settings, node, msh, mat, build_chamfer_cylinder, "ChamferCyl", max_order=True)
        elif (uid in {0x2032, 0x2033}):
            created = create_shell(context, settings, node, msh, mat, mtx)
        elif (uid in {DUMMY, MARKER, POINT_HELPER} and 'EMPTY' in settings[1]):
            created = [create_dummy_object(context, node, uid)]
        elif (uid in {BIPED_OBJ, BONE_OBJECT, LEGACY_BONE} and 'ARMATURE' in settings[1]):
            created = [create_dummy_object(context, node, uid)]
        elif (uid in CAMERA_TYPES and get_super_id(msh) == 0x20 and 'CAMERA' in settings[1]):
            created = [create_camera_object(context, node, msh, uid)]
        elif (uid == CAMERA_TARGET and 'CAMERA' in settings[1]):
            created = [create_dummy_object(context, node, uid)]
        elif ((uid in STANDARD_LIGHTS or uid in PHOTOMETRIC_SHAPES)
              and get_super_id(msh) == 0x30 and 'LIGHT' in settings[1]):
            created = [create_light_object(context, node, msh, uid)]
        elif (((uid in SHAPE_TYPES and get_super_id(msh) == 0x40) or uid == TEXT_PLUS)
              and ('SHAPE' in settings[1] or is_render_spline(msh))):
            # Enable In Renderer makes a shape render as a swept mesh, which
            # is imported like other geometry whether or not shapes are.
            created = create_render_spline(context, settings, node, msh, mat)
            if not created and 'SHAPE' in settings[1]:
                created = create_shape_object(context, node, msh, uid)
        elif (uid == BOOLEAN):
            # Every operand is imported whole; the operation is not evaluated.
            operands = []
            for ref in get_references(get_references(msh)[0]):
                parts, uid = create_mesh(context, settings, node, ref, mat, mtx)
                operands.extend(parts)
            created = operands
        else:
            created = create_stored_mesh(context, settings, node, msh, mat)
            skip = SKIPPABLE.get(uid)
            if not created and skip is not None:
                created = create_skipable(context, node, skip)
            elif (not created and get_super_id(msh) == 0x10 and 'EMPTY' in settings[1]
                  and uid not in PRIMITIVE_CLASSES):
                # Plug-in helpers and markers saved as geometry classes keep
                # their name, transform and children as a placeholder.
                created = [create_placeholder_object(context, node, msh)]
            elif not created and get_super_id(msh) in {0x10, 0x20, 0x30, 0x40}:
                note("Object", "skipped unsupported class %s" % get_cls_name(msh))
    return created, uid


# These save data per triangle, so a Box below them keeps MAX's triangles.
TRIANGLE_MODIFIERS = {EDIT_MESH_MODIFIER, *UNWRAP_MODIFIERS}
TOPOLOGY_KEEPING_MODIFIERS = {
    UVW_MAP_MODIFIER, EDIT_NORMALS_MODIFIER, *UNWRAP_MODIFIERS,
}


def saved_base_object(msh):
    """The base object under derived-object (modifier) wrappers."""
    seen = set()
    while msh is not None and get_guid(msh) in {0x2032, 0x2033}:
        if id(msh) in seen:
            return None
        seen.add(id(msh))
        refs = get_references(msh)
        msh = refs[-1] if refs else None
    return msh


def apply_saved_normals(obj, msh, offset):
    """Custom split normals from Edit Normals or the base normal spec.

    A mirroring object offset, already applied to the mesh data, turns its
    polygons inside out; their winding is reversed here, after the saved
    normals (stored in MAX corner order) are mapped.
    """
    mirrored = offset is not None and offset.determinant() < 0
    applied = False
    base = saved_base_object(msh)
    if base is not None and base.get_first(0x08FE) is not None:
        uid = get_guid(base)
        poly = uid in {EDIT_POLY, POLY_MESH} or (
            uid != EDIT_MESH and stored_mesh_layout(base) == 'POLY')
        pointer = obj.data.as_pointer()
        try:
            applied, message = max_normals.apply_saved_normals(
                obj.data, msh, base, poly,
                offset if offset is not None else mathutils.Matrix.Identity(4),
                face_sources.get(pointer), pointer not in edit_mesh_outputs,
                get_guid, get_references, TOPOLOGY_KEEPING_MODIFIERS, mirrored,
            )
        except (AttributeError, IndexError, TypeError, ValueError, RuntimeError) as exc:
            applied, message = False, "saved normals not applied: %s" % exc
        if message:
            note("Normals", message)
    if mirrored and not applied:
        max_normals.flip_winding(obj.data)
    return applied


def object_offset(node):
    """The node's object offset (pivot) matrix, applied to its geometry."""
    nodeloca = node.get_first(0x96A)
    noderota = node.get_first(0x96B)
    nodesize = node.get_first(0x96C)
    quats = noderota.data if noderota else (0.0, 0.0, 0.0, 1.0)
    pivot = mathutils.Vector(nodeloca.data if nodeloca else (0.0, 0.0, 0.0))
    angle = max_quaternion(quats)
    scale = max_scale_matrix(nodesize.data if nodesize else (1.0, 1.0, 1.0))
    return mathutils.Matrix.Translation(pivot) @ angle.to_matrix().to_4x4() @ scale


def get_layer_name(layer):
    """Name of a Max 5+ layer (0x1010 holds UTF-8, older files UTF-16)."""
    if layer is None or get_guid(layer) != LAYER:
        return None
    chunk = layer.get_first(0x1010)
    raw = getattr(chunk, 'raw_data', None) if chunk is not None else None
    if not isinstance(raw, bytes) or not raw:
        return None
    if len(raw) % 2 == 0 and raw[1::2].count(0) == len(raw) // 2:
        name = raw.decode('utf-16-le', errors='replace')
    else:
        try:
            name = raw.decode('utf-8')
        except UnicodeDecodeError:
            name = raw.decode('cp1252', errors='replace')
    name = name.split('\0', 1)[0].strip()
    return name if name and name != '0' else None


def assign_layers(context, imported_nodes):
    """Move objects on named layers into child collections of that name."""
    parent = context.view_layer.active_layer_collection.collection
    collections = {}
    for node, nodename, objects in imported_nodes:
        layer = get_matrix_mesh_material(node)[3]
        name = get_layer_name(layer)
        if name is None or not objects:
            continue
        collection = collections.get(id(layer))
        if collection is None:
            collection = bpy.data.collections.new(name)
            parent.children.link(collection)
            collections[id(layer)] = collection
        for obj in objects:
            if obj.name not in collection.objects:
                collection.objects.link(obj)
            if obj.name in parent.objects:
                parent.objects.unlink(obj)
    return collections


def get_node_flags(node):
    """The node flag word, the second ``uint32`` of ``0x0960``; 0 when absent."""
    chunk = node.get_first(0x0960) if node is not None else None
    data = getattr(chunk, 'raw_data', None) if chunk is not None else None
    if isinstance(data, bytes) and len(data) >= 8:
        return struct.unpack_from('<I', data, 4)[0]
    return 0


def is_node_hidden(node):
    """Whether MAX hides the node: its own hidden flag, or that of a group it is in.

    Hiding a linked parent does not hide its children in MAX, so only group
    heads pass their state down.
    """
    seen = set()
    while node is not None and id(node) not in seen:
        seen.add(id(node))
        if get_node_flags(node) & NODE_HIDDEN:
            return True
        node = get_node_parent(node)
        if not get_node_flags(node) & NODE_GROUP_HEAD:
            return False
    return False


def mark_group_heads(imported_nodes):
    """Flag the empties that head a MAX group (node flag 0x40)."""
    for node, nodename, objects in imported_nodes:
        if get_node_flags(node) & NODE_GROUP_HEAD:
            for obj in objects:
                if obj.type == 'EMPTY':
                    obj['max_group_head'] = True


def hide_hidden_nodes(context, imported_nodes):
    """Hide objects of nodes hidden in MAX in the viewport and the render.

    Hidden lights keep rendering, as MAX still lights the scene with them.
    Objects outside the view layer are disabled in viewports instead.
    """
    view_layer = context.view_layer
    for node, nodename, objects in imported_nodes:
        if not is_node_hidden(node):
            continue
        for obj in objects:
            try:
                obj.hide_set(True, view_layer=view_layer)
            except RuntimeError:
                obj.hide_viewport = True
            if obj.type != 'LIGHT':
                obj.hide_render = True


_SCENE_STATE = ("CONFIG", "DLL_DIR_LIST", "CLS_DIR3_LIST", "SCENE_LIST", "META_DATA")


def scene_state():
    """The module globals that tie chunks to their file's class directory."""
    return {name: globals().get(name) for name in _SCENE_STATE}


def set_scene_state(state):
    globals().update(state)


def read_xref_scene(path):
    """Scene state and first node by name of an XRef source scene, or None.

    Each source is read once per import; the importing scene's state is
    restored afterwards.
    """
    key = str(path).casefold()
    if key in xref_scenes:
        return xref_scenes[key]
    outer = scene_state()
    loaded = None
    try:
        filename = str(path)
        if not is_maxfile(filename):
            raise ValueError("not a 3ds Max scene")
        with ImportMaxFile(filename) as maxfile:
            read_config(maxfile, filename)
            read_directory(maxfile, filename)
            read_class_directory(maxfile, filename)
            set_scene_state({
                "SCENE_LIST": read_chunks(maxfile, 'Scene', SceneChunk),
                "META_DATA": read_meta_data(maxfile, filename),
            })
        names = {}
        for chunk in SCENE_LIST[0].children:
            if get_super_id(chunk) == 0x1:
                names.setdefault(get_node_name(chunk), chunk)
        loaded = (scene_state(), names)
    except (OSError, EOFError, ValueError, IndexError, KeyError, TypeError, AttributeError,
            struct.error, zlib.error) as exc:
        note("XRef", "source scene unreadable: %s (%s)" % (path, exc))
    finally:
        set_scene_state(outer)
    xref_scenes[key] = loaded
    return loaded


def scene_resolver(scene_path, resolver=None):
    """A resolver for files referenced from ``scene_path`` with the import's search settings."""
    if resolver is None:
        return TextureResolver(scene_path, "", False)
    return TextureResolver(
        scene_path,
        str(resolver.override_root) if resolver.override_root else "",
        resolver.recursive,
        prefer_source_directory=resolver.prefer_source_directory,
    )


def xref_source(scene_path, msh, resolver=None):
    """Resolved source path and object name of an XRef object or material, or None.

    Relative and relocated source paths are found from ``scene_path``, the
    scene the record was read from. Max finds XRef scenes through the same
    external-file paths as bitmaps, so with ``resolver`` the import's Texture
    Directory and Image Search apply too (a library that ships its source
    scenes in a maps folder).
    """
    record = max_xref.xref_record(msh)
    stored = record.path
    if stored is None and record.asset_id is not None:
        stored = get_metadata(record.asset_id)
    if not stored or not record.name:
        note("XRef", "record has no source %s" % ("scene" if record.name else "object name"))
        return None
    resolved = scene_resolver(scene_path, resolver).resolve(stored)
    if resolved is None:
        note("XRef", "source scene not found: %s" % stored)
        return None
    return resolved, record.name


GEOMETRY_SUPER_ID = 0x10


def xref_source_node(state, names, name, path, what="object"):
    """The node an XRef record names in its source scene, or None.

    A source object renamed after the XRef was made no longer matches the
    record. When the source scene holds exactly one geometry object, that
    object is used and the substitution is reported; otherwise the XRef is
    reported as unresolved.
    """
    src_node = names.get(name)
    if src_node is not None:
        return src_node
    outer = scene_state()
    set_scene_state(state)
    try:
        geometry = [(node_name, node) for node_name, node in names.items()
                    if get_super_id(saved_base_object(get_matrix_mesh_material(node)[1])) == GEOMETRY_SUPER_ID]
    finally:
        set_scene_state(outer)
    if len(geometry) == 1:
        only_name, only_node = geometry[0]
        note("XRef", "%s %r not found in %s; using its only geometry object %r"
             % (what, name, path.name, only_name))
        return only_node
    note("XRef", "%s %r not found in %s" % (what, name, path.name))
    return None


def create_xref_object(context, settings, node, msh, p_mtx, offset_key):
    """The source object of an XRef, built from its own scene.

    The XRef node keeps its own transform and object offset (the source's,
    copied when the XRef was made); material comes from the source node.
    """
    source = xref_source(settings[0], msh, settings[3])
    if source is None:
        return []
    path, name = source
    key = str(path).casefold()
    nodename = get_node_name(node)
    shared = xref_meshes.get((key, name, offset_key))
    if shared is not None:
        return [link_shared_mesh(context, nodename, shared)]
    if key in xref_stack:
        note("XRef", "skipped: %s refers back to itself" % path.name)
        return []
    loaded = read_xref_scene(path)
    if loaded is None:
        return []
    state, names = loaded
    src_node = xref_source_node(state, names, name, path)
    if src_node is None:
        return []
    outer = scene_state()
    set_scene_state(state)
    xref_stack.append(key)
    try:
        src_prs, src_msh, src_mat, _ = get_matrix_mesh_material(src_node)
        if src_msh is not None and get_guid(src_msh) == max_xref.XREF_OBJECT:
            created = create_xref_object(context, (str(path), *settings[1:]),
                                         src_node, src_msh, p_mtx, offset_key)
        else:
            src_settings = (str(path), settings[1], settings[2], scene_resolver(str(path), settings[3]))
            created = build_object(context, src_settings, src_node, src_msh, src_mat, src_prs, p_mtx, nodename)
    finally:
        xref_stack.pop()
        set_scene_state(outer)
    if len(created) == 1 and created[0].type == 'MESH':
        xref_meshes[(key, name, offset_key)] = created[0].data
    return created


def adjust_xref_material(resolver, obj, mat, name=None, depth=0):
    """Append the material an XRef Material stands for to ``obj``.

    The record names an object in the source scene, not a material: the
    XRef material renders as that object's material, decoded with the
    source's class directory and with textures found from the source.
    """
    source = xref_source(str(resolver.source_file), mat, resolver)
    if source is None:
        return None
    path, objname = source
    key = str(path).casefold()
    if key in xref_stack:
        note("XRef", "material skipped: %s refers back to itself" % path.name)
        return None
    loaded = read_xref_scene(path)
    if loaded is None:
        return None
    state, names = loaded
    src_node = xref_source_node(state, names, objname, path, "material object")
    if src_node is None:
        return None
    outer = scene_state()
    set_scene_state(state)
    xref_stack.append(key)
    try:
        src_mat = get_matrix_mesh_material(src_node)[2]
        if src_mat is None:
            note("XRef", "material object %r in %s has no material" % (objname, path.name))
            return None
        return adjust_material(scene_resolver(str(path), resolver), obj, src_mat, name=name, depth=depth + 1)
    finally:
        xref_stack.pop()
        set_scene_state(outer)


def link_shared_mesh(context, nodename, mesh):
    obj = bpy.data.objects.new(nodename, mesh)
    context.view_layer.active_layer_collection.collection.objects.link(obj)
    for spec in live_modifiers.get(mesh.as_pointer(), ()):
        max_modifiers.add_live(obj, spec)
    return obj


def build_object(context, settings, node, msh, mat, prs, p_mtx, name=None):
    """Blender objects for a node's object, with the object offset applied."""
    created, uid = create_mesh(context, settings, node, msh, mat, prs)
    created = [obj for index, obj in enumerate(created) if obj not in created[:index]]
    for obj in created:
        if name is not None:
            obj.name = name
        if p_mtx is not None and obj.type in {'MESH', 'CURVE', 'FONT'}:
            if obj.type == 'FONT':
                offset_dict[obj.name] = p_mtx
            else:
                obj.data.transform(p_mtx)
                for kind, live in live_modifiers.get(obj.data.as_pointer(), ()) if obj.type == 'MESH' else ():
                    if kind == max_modifiers.SYMMETRY:
                        live['plane'] = p_mtx @ live['plane']
        if obj.type == 'MESH' and msh is not None:
            apply_saved_normals(obj, msh, p_mtx)
    return created


def create_object(context, settings, node, transform):
    parent = get_node_parent(node)
    nodename = get_node_name(node)
    max_report.set_node(nodename)
    controller, msh, mat, lyr = get_matrix_mesh_material(node)
    prs, link_targets = unwrap_transform(controller)
    # Kept first, so children stay in place even if this object fails.
    parent_dict[node] = link_parent(node, parent, link_targets)
    matrix_dict[node] = create_matrix(prs)
    p_mtx = object_offset(node) if transform else None
    # Instances reference the same object; with the same material and object
    # offset they share one Blender mesh.
    instance_key = None
    offset_key = tuple(round(v, 6) for row in p_mtx for v in row) if p_mtx else None
    if msh is not None:
        instance_key = (id(msh), id(mat), offset_key)
    shared = instance_meshes.get(instance_key)
    if shared is not None:
        created = [link_shared_mesh(context, nodename, shared)]
    elif msh is not None and get_guid(msh) == max_xref.XREF_OBJECT:
        created = create_xref_object(context, settings, node, msh, p_mtx, offset_key)
    else:
        created = build_object(context, settings, node, msh, mat, prs, p_mtx)
        if instance_key is not None and len(created) == 1 and created[0].type == 'MESH':
            instance_meshes[instance_key] = created[0].data
    if get_guid(prs) == 0x2006:
        refs = get_references(prs)
        if refs and refs[0] is not None:
            target_dict[node] = refs[0]
    if created and get_guid(controller) in {IK_CONTROL, IK_CHAIN_CONTROL, SPLINE_IK_CHAIN}:
        ik_nodes.append(nodename)
    return nodename, created


def import_animations(context, settings, imported_nodes, animation_options):
    if not animation_options["enabled"]:
        return None

    action_builder = ActionBuilder("%s|MAX" % Path(settings[0]).stem)
    unsupported = set()
    for node, nodename, objects in imported_nodes:
        prs = unwrap_transform(get_matrix_mesh_material(node)[0])[0]
        uid = get_guid(prs)
        if uid in BIPED_CONTROLS | {0x3011}:
            unsupported.add(get_cls_name(prs))
            continue
        try:
            tracks = extract_transform_tracks(prs, get_guid, get_references)
        except ValueError as exc:
            note("Animation", "transform animation skipped: %s" % exc, node=nodename)
            continue
        for float_class in tracks.unsupported_floats:
            unsupported.add("float controller 0x%016X" % float_class)
        if not tracks.animated:
            continue

        source_anchor = create_matrix(prs)
        for obj in objects:
            samples = sample_transform(
                tracks,
                obj.matrix_basis.copy(),
                source_anchor,
                animation_options["fps"],
                animation_options["frame_offset"],
                animation_options["sampling"],
                animation_options.get("current_tick") or 0,
            )
            if samples is not None:
                action_builder.add_object(obj, samples)

    action = action_builder.finish()
    scene = context.scene
    fps = animation_options["fps"]
    scene.render.fps = round(fps)
    scene.render.fps_base = scene.render.fps / fps
    if action is not None:
        action["source_file"] = settings[0]
        action["source_fps"] = fps
        print(
            "\tAnimation: %d objects, frames %g-%g"
            % (
                action_builder.animated_objects,
                action_builder.frame_start,
                action_builder.frame_end,
            )
        )

    ticks_per_frame = TICKS_PER_SECOND / fps
    start_tick = animation_options.get("start_tick")
    end_tick = animation_options.get("end_tick")
    if start_tick is not None and end_tick is not None:
        scene.frame_start = math.floor(
            start_tick / ticks_per_frame + animation_options["frame_offset"]
        )
        scene.frame_end = math.ceil(
            end_tick / ticks_per_frame + animation_options["frame_offset"]
        )
    elif action is not None:
        scene.frame_start = math.floor(action_builder.frame_start)
        scene.frame_end = math.ceil(action_builder.frame_end)
    if action is not None or (start_tick is not None and end_tick is not None):
        scene.frame_set(scene.frame_start)
    if unsupported:
        note(
            "Animation",
            "unsupported transform controllers: %s" % ", ".join(sorted(unsupported)),
            node="",
        )
    return action


def imported_ancestor(node, objects):
    """(objects of the nearest ancestor that was imported, transform from the node's parent space to it).

    Ancestors without a Blender object (skipped or filtered classes) still
    place their descendants, so their matrices are accumulated.
    """
    matrix = mathutils.Matrix()
    seen = set()
    ancestor = parent_dict.get(node)
    while ancestor is not None and id(ancestor) not in seen:
        parents = objects.get(ancestor)
        if parents:
            return parents, matrix
        seen.add(id(ancestor))
        matrix = matrix_dict.get(ancestor, mathutils.Matrix()) @ matrix
        ancestor = parent_dict.get(ancestor)
    return None, matrix


def make_scene(context, settings, mscale, transform, parent, animation_options):
    imported_nodes = []
    for chunk in parent.children:
        if (
            isinstance(chunk, SceneChunk)
            and get_guid(chunk) == 0x1
            and get_super_id(chunk) == 0x1
        ) or get_node_parent(chunk):
            try:
                nodename, created = create_object(context, settings, chunk, transform)
                imported_nodes.append((chunk, nodename, created))
            except Exception as exc:
                traceback.print_exc()
                note("Error", "import failed: %s" % exc, node=get_node_name(chunk))

    max_report.set_node(None)
    if ik_nodes:
        note("Controller", "IK is not evaluated; %d node(s) keep their saved pose and keys: %s"
             % (len(ik_nodes), ", ".join(ik_nodes)), node="")
    if import_options.get("use_layers", True):
        assign_layers(context, imported_nodes)
    mark_group_heads(imported_nodes)
    hide_hidden_nodes(context, imported_nodes)

    # Apply matrix and assign parents to objects. Nodes, not names, are the
    # keys: several MAX nodes may share a name.
    objects = {node: objs for node, nodename, objs in imported_nodes}
    for node, nodename, objs in imported_nodes:
        parent_node = parent_dict.get(node)
        parents, skipped_mtx = imported_ancestor(node, objects)
        obj_mtx = skipped_mtx @ matrix_dict.get(node, mathutils.Matrix())
        prt_mtx = matrix_dict.get(parent_node, mathutils.Matrix()) if objects.get(parent_node) else mathutils.Matrix()
        for obj in objs:
            if parents:
                try:
                    obj.parent = parents[0]
                except TypeError as te:
                    note("Hierarchy", "parent %r not assigned: %s"
                         % (get_node_name(parent_node), te), node=nodename)
            if obj_mtx:
                relative = obj.parent and obj.parent.empty_display_type != 'SINGLE_ARROW'
                if relative:
                    trans_mtx = obj.parent.matrix_world @ obj_mtx
                else:
                    trans_mtx = prt_mtx @ obj_mtx
                if transform:
                    offset = offset_dict.get(obj.name)
                    obj.matrix_world = trans_mtx if offset is None else trans_mtx @ offset
                # A matrix built on the parent's world matrix already carries
                # the import scale and axes; applying them again would scale
                # every level of the hierarchy once more.
                if not (transform and relative):
                    obj.matrix_world = mscale @ obj.matrix_world

    for source_node, target_node in target_dict.items():
        sources = objects.get(source_node, ())
        targets = objects.get(target_node, ())
        if not targets:
            continue
        for obj in sources:
            if obj.type not in {'CAMERA', 'LIGHT'}:
                continue
            constraint = obj.constraints.new('TRACK_TO')
            constraint.name = "MAX Look At"
            constraint.target = targets[0]
            constraint.track_axis = 'TRACK_NEGATIVE_Z'
            constraint.up_axis = 'UP_Y'
    finalize_cameras(objects, mscale)
    place_symmetry_planes(imported_nodes)
    import_deformers(context, settings, objects, transform, animation_options, mscale)
    import_animations(context, settings, imported_nodes, animation_options)


def import_deformers(context, settings, objects, transform, animation_options, mscale=None):
    """Morpher shape keys and the Skin/Physique armature, once objects are placed."""
    animation = None
    if animation_options.get("enabled"):
        animation = (animation_options["fps"], animation_options["frame_offset"])
    for node, objs in objects.items():
        msh = get_matrix_mesh_material(node)[1]
        if msh is None or get_guid(msh) not in {0x2032, 0x2033}:
            continue
        max_report.set_node(get_node_name(node))
        try:
            for obj in objs:
                if obj.type == 'MESH':
                    max_rig.import_morphers(
                        obj, msh, object_offset(node) if transform else None, animation,
                        get_guid, get_super_id, get_references, get_reference,
                    )
        except (AttributeError, IndexError, TypeError, ValueError, RuntimeError) as exc:
            note("Morpher", "shape keys skipped: %s" % exc)
    max_report.set_node(None)
    if 'ARMATURE' in settings[1] and transform:
        context.view_layer.update()
        rig = max_rig.SkinRig(context)
        access = (get_guid, get_super_id, get_references, get_matrix_mesh_material, get_node_name, object_offset)
        max_rig.import_skins(context, objects, *access, rig=rig)
        max_rig.import_physiques(context, objects, *access, rig=rig, global_matrix=mscale,
                                 unposed=lambda node: get_guid(get_matrix_mesh_material(node)[0]) in BIPED_CONTROLS)


def finalize_cameras(objects, mscale):
    """Lens, projection and clipping, once positions and scale are known."""
    length_scale = mscale.col[0].xyz.length
    for node, objs in objects.items():
        nodename = get_node_name(node)
        for obj in objs:
            entry = camera_sources.get(obj.name) if obj.type == 'CAMERA' else None
            if entry is None:
                continue
            source, uid = entry
            target_distance = None
            targets = objects.get(target_dict.get(node), ())
            if targets:
                target_distance = (
                    targets[0].matrix_world.translation - obj.matrix_world.translation
                ).length
            try:
                max_report.set_node(nodename)
                max_scene_objects.finalize_camera(
                    obj.data, source, uid, target_distance, length_scale)
            except (AttributeError, IndexError, TypeError, ValueError) as exc:
                note("Camera", "parameters unreadable: %s" % exc)
            finally:
                max_report.set_node(None)


def read_scene(context, maxfile, settings, mscale, transform, animation_options):
    global SCENE_LIST, META_DATA
    SCENE_LIST = read_chunks(maxfile, 'Scene', SceneChunk)
    if not SCENE_LIST or not getattr(SCENE_LIST[0], 'children', None):
        raise ValueError("the Scene stream holds no readable data: %s" % settings[0])
    META_DATA = read_meta_data(maxfile, settings[0])
    make_scene(context, settings, mscale, transform, SCENE_LIST[0], animation_options)
    # For debug: Print directory
    # print('Directory', maxfile.direntries[0].kids_dict.keys())


def read(context, filename, mscale, obtypes, search, transform, texture_directory, animation_options,
         prefer_source_textures=False):
    if not is_maxfile(filename):
        raise ValueError("File is not an Autodesk 3ds Max OLE scene: %s" % filename)

    resolver = TextureResolver(
        filename,
        texture_directory,
        search,
        prefer_source_directory=prefer_source_textures,
    )
    settings = filename, obtypes, search, resolver
    max_report.begin_file(filename)
    with ImportMaxFile(filename) as maxfile:
        if not any(entry is not None and entry.name == 'Scene' for entry in maxfile.direntries):
            raise ValueError("MAX file has no Scene stream; it is empty or damaged: %s" % filename)
        read_config(maxfile, filename)
        file_animation_options = animation_options.copy()
        timing = get_scene_timing()
        if file_animation_options["use_scene_fps"] and timing["fps"] is not None:
            file_animation_options["fps"] = float(timing["fps"])
        file_animation_options["start_tick"] = timing["start_tick"]
        file_animation_options["end_tick"] = timing["end_tick"]
        file_animation_options["current_tick"] = timing["current_tick"]
        read_directory(maxfile, filename)
        read_class_directory(maxfile, filename)
        read_scene(
            context,
            maxfile,
            settings,
            mscale,
            transform,
            file_animation_options,
        )


def reset_file_state():
    """Forget everything keyed by the chunks of one .max file.

    Several of these tables use id() of a chunk, which Python reuses once the
    file is released, so they must not outlive it.
    """
    for table in (parent_dict, matrix_dict, target_dict, ik_nodes, face_sources, camera_sources, offset_dict,
                  instance_meshes, edit_mesh_outputs, material_slot_maps, live_modifiers, hidden_edges, mesh_selections, unordered_meshes,
                  decoded_materials, xref_scenes, xref_meshes, xref_stack):
        table.clear()


def load(operator, context, files=None, directory="", filepath="", scale_objects=1.0, use_collection=False,
         use_image_search=True, texture_directory="", object_filter=None, use_apply_matrix=True,
         use_animation=True, use_scene_fps=True, animation_fps=30.0,
         animation_sampling='BAKE', frame_offset=0.0, global_matrix=None,
         prefer_source_textures=False, use_layers=True):

    reset_file_state()
    shared_materials.clear()
    max_report.clear()
    import_options["use_layers"] = use_layers

    if context.window:
        context.window.cursor_set('WAIT')
    mscale = mathutils.Matrix.Scale(scale_objects, 4)
    if global_matrix is not None:
        mscale = global_matrix @ mscale

    if not object_filter:
        object_filter = {
            'MATERIAL',
            'UV',
            'PRIMITIVE',
            'EMPTY',
            'ARMATURE',
            'CAMERA',
            'LIGHT',
            'SHAPE',
        }

    default_layer = context.view_layer.active_layer_collection.collection
    animation_options = {
        "enabled": use_animation,
        "use_scene_fps": use_scene_fps,
        "fps": animation_fps,
        "sampling": animation_sampling,
        "frame_offset": frame_offset,
    }

    if not files:
        files = [Path(filepath)]
        directory = Path(filepath).parent
    failures = []

    try:
        for fl in files:
            if use_collection:
                collection = bpy.data.collections.new(Path(fl.name).stem)
                context.scene.collection.children.link(collection)
                context.view_layer.active_layer_collection = (
                    context.view_layer.layer_collection.children[collection.name]
                )
            reset_file_state()
            try:
                read(
                    context,
                    os.path.join(directory, fl.name),
                    mscale,
                    obtypes=object_filter,
                    search=use_image_search,
                    transform=use_apply_matrix,
                    texture_directory=texture_directory,
                    animation_options=animation_options,
                    prefer_source_textures=prefer_source_textures,
                )
            except Exception as exc:
                # The other files are still imported.
                failures.append(exc)
                traceback.print_exc()
                note("Error", "import failed: %s" % exc, node="")
        if len(failures) == len(files):
            raise failures[0]
        report = max_report.publish()
        if report is not None:
            operator.report(
                {'WARNING'},
                "MAX import finished with %d notes; see the '%s' text"
                % (len(max_report.entries()), report.name),
            )
        if failures:
            # A warning: an error would make scripts treat the other files as failed too.
            operator.report({'WARNING'}, "%d of %d MAX files failed: %s" % (len(failures), len(files), failures[0]))
        return {'FINISHED'}
    except Exception as exc:
        if exc not in failures:
            traceback.print_exc()
            note("Error", "import failed: %s" % exc, node="")
        max_report.publish()
        operator.report({'ERROR'}, "MAX import failed: %s" % exc)
        return {'CANCELLED'}
    finally:
        reset_file_state()
        shared_materials.clear()
        clear_texture_cache()
        active = context.view_layer.layer_collection.children.get(default_layer.name)
        if active is not None:
            context.view_layer.active_layer_collection = active
        if context.window:
            context.window.cursor_set('DEFAULT')
