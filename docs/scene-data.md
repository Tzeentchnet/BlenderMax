# Scene data, geometry, and materials

This page records what the objects in the `Scene` stream look like and how each
layout was established. For the order in which the importer uses them, see
[how BlenderMax imports a `.max` file](how-import-works.md); for a list of what is
supported, see [what is and is not imported](coverage.md).

## Scene nodes

The importer recognizes scene-node chunks by their resolved class and
superclass IDs. The node class observed by BlenderMax uses combined class ID
`0x0000000000000001` and superclass ID `0x00000001`. Chunks with a valid
parent reference are also considered node candidates.

Known node-local chunks:

| Chunk | Interpretation | Status |
|---|---|---|
| `0x0960` | Parent Scene child index (`uint32`), node flags (`uint32`) | Confirmed |
| `0x0962` | Node name (UTF-16LE) | Confirmed |
| `0x096A` | Object/pivot translation (`float32[3]`) | Confirmed |
| `0x096B` | Object/pivot quaternion (`float32[4]`, `x y z w`) | Confirmed |
| `0x096C` | Object/pivot scale and optional scale-axis quaternion | Confirmed |

For node references, both keyed `0x2035` mappings and positional `0x2034`
arrays occur. The slots currently observed are:

| Slot | Meaning |
|---:|---|
| `0` | Transform controller |
| `1` | Object or mesh |
| `3` | Material |
| `6` | Layer |

Unlisted slots must be preserved. They may contain modifiers, constraints,
application data, or plug-in-specific state.

## Known object class IDs

The table uses the combined 64-bit form
`(PartB << 32) | PartA`.

| Combined class ID | Current interpretation |
|---:|---|
| `0x00000000E44F10B3` | Editable Mesh |
| `0x192F60981BF8338D` | Editable Poly |
| `0x000000005D21369A` | PolyMeshObject |
| `0x0000000000001001` | Free camera |
| `0x0000000000001002` | Target camera |
| `0x28E8008D46697218` | Physical camera |
| `0x0000000000001011` | Omni light |
| `0x0000000000001012` | Target spot light |
| `0x0000000000001013` | Free direct light |
| `0x0000000000001014` | Free spot light |
| `0x0000000000001015` | Target direct light |
| `0x0000000000001020` | Camera target |
| `0x0000000000876234` | Dummy helper |
| `0x0000000000002013` | Point helper |
| `0x06AAFA23024C2C25` | Marker helper |
| `0x0000000000009125` | Character Studio Biped object |
| `0x2ECCA84028BF6E8D` | Bone object (Max 4 and later) |
| `0x00000000008A63C0` | Bone helper (Max 3 and earlier, superclass `0x50`) |
| `0x1DBA1DF07E9858FE` | Layer (Max 5 and later) |
| `0x0000000000000010` | [Box](#box) primitive |
| `0x0000000000000011` | Sphere primitive |
| `0x0000000000000012` | Cylinder primitive |
| `0x0000000000000020` | Torus primitive |
| `0x77566F65081F1DFC` | Plane primitive |
| `0x00000000A86C23DD` | Cone primitive |
| `0x00007F9E00000000` | GeoSphere primitive |
| `0x79C939A96D3D77AC` | Capsule primitive |
| `0x0000000000007B21` | Tube primitive |
| `0x48EA0F971AD73F40` | ChamferBox primitive |
| `0x21A446A17B9A546E` | ChamferCyl primitive |
| `0x01BBAC5F7BC209AF` | Boolean object |
| `0x000000000000000A` | Editable Spline |
| `0x0000000000001040` | Line |
| `0x0000000000001050` | NGon |
| `0x0000000000001060` | Donut |
| `0x0000000000001065` | Rectangle |
| `0x0000000000001097` | Ellipse |
| `0x0000000000001993` | Text |
| `0x0000000000001995` | Star |
| `0x0000000000001999` | Circle |
| `0x11634EB86C3600A5` | TextPlus |
| `0x0000000092AAB38C` | XRef object (superclass `0x60`) |
| `0x432A414B272C0D4B` | XRef material |

Photometric lights use eight class IDs, two per emitter shape (rectangle,
disk, sphere, point); see `PHOTOMETRIC_SHAPES` in
[`source/max_scene_objects.py`](../source/max_scene_objects.py).

Geometry classes that BlenderMax does not rebuild are imported from their
cached mesh when their `0x08FE` container holds a complete Editable Mesh
(`0x0914` and `0x0912`) or Editable Poly layout (`0x0100` with faces in `0x011A`,
`0x0108`, `0x0118` or `0x0310`). Bone
objects are excluded, because their cached mesh is only the display shape.
Other geometry-superclass (`0x10`) classes with no cached mesh, such as
plug-in helpers saved as geometry objects, become empties carrying the class
name in a `max_class` property; built-in primitives left out by the object
filter stay out.

Several built-in primitive IDs also fit in the low 16 bits and are interpreted
contextually. A class ID alone does not imply that every historical parameter
block layout for that class is supported.

Primitives are built in the object space MAX uses before the object offset is
applied. Box, Cylinder, Cone, Tube and Capsule stand on the pivot: their base
is at `z = 0` and they extend to `z = height`, below the pivot for a negative
height. A Cone keeps radius 1 at the pivot either way. Sphere, Torus and Plane
are centered on the pivot, and GeoSphere is unless its Base To Pivot flag is
set. Box is built in MAX's own order (see [Box](#box)). Blender's add operators
center Cylinder and Cone, so their mesh is moved up by half the signed height;
these objects are also added at the world origin rather than the 3D cursor.
Sphere, Cylinder, Cone, Torus and Plane take only their size from the file:
segments, sides, slice, smoothing and mapping are those of the Blender operator.

**Confirmed** on four models: a stand's pole runs from its foot to the head it
carries, a chaise's crossbars span its legs, a wall lamp's back plate meets the
lamp body, and blocks stand on the scene's floor plane instead of half below
it.

## Editable Mesh

An Editable Mesh payload contains a `0x08FE` mesh container.

### Vertices: `0x0914`

The payload begins with a `uint32` count followed by packed positions:

```text
uint32 count
float32 positions[count][3]
```

The decoder caps `count` to the complete records available.

### Faces, smoothing groups, and material IDs: `0x0912`

The payload begins with a `uint32` count followed by 20-byte records:

```text
offset  size  type       meaning
0       12    uint32[3]  vertex indices
12      4     uint32     smoothing-group mask
16      4     uint32     face flags; material ID occupies bits 16-31
```

Vertex indices, the smoothing mask, and the material ID are **confirmed**.
BlenderMax currently reads the low and high halves of the last word as
`uint16` face flags and material ID respectively. Flag bits 1, 2 and 4 mark the
first-second, second-third and third-first sides as visible (**observed**);
TurboSmooth and MeshSmooth smooth the polygons left when the other sides are
removed. The meanings of the other low bits are not yet documented.

### Mapping channels

**Corroborated** across 14,232 Editable Meshes from the Max 3-era and Max
5-2013 corpora (chunk order per mesh), with the channel-group layout matching
Ryzom Core's corpus-derived `geom_buffers.cpp`:

| Chunk | Meaning |
|---:|---|
| `0x0916` / `0x0918` | Channel 1: texture vertices / per-face indices |
| `0x0938` / `0x0942` | Channel 0 (vertex color): color vertices / per-face indices |
| `0x0956` | `uint32` number of map channels |
| `0x0958` | `uint32`; always `0x0956 - 3` when observed; meaning **Unknown** |
| `0x0959` | `uint32` channel number; opens a channel group |
| `0x2398` | `uint32` support flag, always 1; opens a group when `0x0959` is absent |
| `0x2394` / `0x2396` | Group vertices / per-face indices |

Coordinate payloads use the same count-plus-`float32[3]` form as positions.
`0x0918` and `0x0942` may omit the leading face count and hold exactly three
`uint32` indices per face; `0x2396` always carries the count.

Observed layouts:

- **3ds Max 3:** only `0x0916`/`0x0918`.
- **3ds Max 5-7:** legacy channels 1 and 0, then `0x0956`, `0x0958` and one
  unnumbered group. In all 74 such meshes the group is channel `0x0956 - 1`,
  so unnumbered groups are numbered to end at that channel. A file with
  several unnumbered groups has not been observed.
- **Later releases:** `0x0956`, then one `0x0959`-numbered group per channel,
  channels 0 and 1 included, and no legacy chunks.

`0x0924` follows the channel-1 chunks in every layout but its value is not a
channel number (observed values include the bit pattern of `1.0f`).

Editable Poly stores each channel as `0x0124` (`int32` channel number),
`0x0128` (count plus `float32[3]`) and `0x012B` (per-polygon count and
indices).

BlenderMax imports channel 1 as `UVMap` and channel *n* as `UVMap_n`; a
nonzero W goes to a `<name>_W` corner attribute, and channels past Blender's
eight UV maps become `FLOAT_VECTOR` corner attributes. Channel 0 becomes the
`Color` color attribute and channel -1 `Illumination`, both as float colors
with the saved values unchanged (some exporters store data outside 0-1 there).
Channel -2 (alpha) becomes `max_vertex_alpha` and the alpha of `Color`.

## Editable Poly

Editable Poly and PolyMeshObject payloads also use a `0x08FE` container, but
their topology is distributed across different child chunks.

| Chunk | Current interpretation | Confidence |
|---:|---|---|
| `0x0100` | Count followed by vertex records: `uint32 flags`, then `float32 xyz` unless the vertex is dead | Confirmed |
| `0x0108` | Variable-length polygon-loop records | Tentative |
| `0x010A` | Triangle-index array; first `uint32` is treated as an end offset | Confirmed for known variants |
| `0x0118` | Face container | Confirmed |
| `0x011A` | Variable point/topology records with flags, material group, and smoothing mask | Corroborated |
| `0x0124` | Mapping-channel number | Confirmed |
| `0x0128` | Mapping coordinates as packed `float32[3]` | Confirmed |
| `0x012B` | Variable-length per-face mapping indices | Confirmed for known variants |
| `0x0310` | Variable-length polygon index lists | Tentative |

### Vertex records `0x0100`

```text
uint32 vertex_count
repeat vertex_count:
    uint32 flags
    if not flags & 0x2:
        float32 x, y, z
```

`0x2` is `MN_DEAD`, a deleted vertex that MAX has not yet removed from the
array: it is saved as its flag word alone. Usually no vertex is dead and every
record is 16 bytes. Faces index every saved vertex, dead ones included, so the
importer keeps a slot for each while reading, then removes the dead vertices
and renumbers the faces; no live face was seen to use a dead vertex. A chunk
whose records do not fill it exactly is refused and the object skipped. Seen
in two production scenes: a bowl of cereal (two objects, 6217 of 16259 and
6141 of 16237 vertices dead) and a motor yacht (6 of 42251). Their dead
faces, saved with no corners, still leave the `0x012B` map faces longer than
the polygon list, so their map channel is skipped.

### Face container `0x0118`

Known children:

- `0x0110`: a leading `uint32` count followed by that many `uint32` vertex
  indices.
- `0x0130`: a `uint16` face material ID.

### Variable point record `0x011A`

The current decoder reads:

```text
uint32 point_index_count
uint32 point_indices[point_index_count]
uint16 flags

if flags & 0x01:
    uint16 flag1
    uint16 flag2
if flags & 0x08:
    uint16 material_group
if flags & 0x10:
    uint32 smoothing_group
if flags & 0x20:
    uint32 extra_bits[2 * (point_index_count - 3)]
```

`material_group` is used as a face material ID. The `flags & 0x10` value is
the face's smoothing-group mask. `extra_bits` is the face's triangulation:
`point_index_count - 3` diagonals, each a pair of corner indices into
`point_indices`. Every polygon with more than three corners in the scenes
checked has it; cutting the polygon along its diagonals gives
`point_index_count - 2` triangles in the polygon's winding. The meanings of `flag1` and
`flag2` remain tentative.

The chunk starts with a `uint32` face count. Records have no length of their
own, so each record's size is computed from its degree and flags and checked
against the chunk before it is read. A record that does not fit, or that sets
`0x20` with fewer than three corners, ends the decode: the faces before it are
imported and the import report notes how many of the counted faces were lost.
The faces after a damaged record cannot be located.

In one damaged scene file the `Scene` stream holds unrelated data from
offset 10665984, a 4096-byte sector boundary (olefile reads the same bytes).
A towel object there has 36928 faces; record 25891 runs into that
sector and the next one declares degree 4106104633. Building a format string
for that degree exhausted memory and killed Blender. The decoder now keeps
25890 faces (the damaged record itself has an out-of-range vertex index and is
removed as degenerate) and the rest of the scene imports.

## Smoothing groups and generated normals

3ds Max stores a 32-bit mask on each face. A zero mask makes that face flat.
Two adjacent nonzero faces smooth across their shared edge when their masks
overlap:

```text
(face_a_smoothing & face_b_smoothing) != 0
```

BlenderMax preserves the original bit pattern in the signed 32-bit
`max_smoothing_group` face attribute. Masks with bit 31 set appear negative
through Blender's signed integer API, but the bits are unchanged.

For shading, every nonzero face is marked smooth. An edge is marked sharp when
either adjacent face has group zero or the adjacent masks do not overlap.
Boundary edges are left unmarked; the owning face's smooth/flat setting
controls them. A nonmanifold edge is sharp if any adjacent pair is
incompatible. Blender then derives per-corner split normals from these face
and edge settings.

This reconstructs normals implied by smoothing groups. Normals saved explicitly
in the mesh or by an Edit Normals modifier take precedence; see
[Edit Normals local data](#edit-normals-local-data).

### Modifier-local smoothing changes

The base-object masks above are not the only smoothing data that can affect
the evaluated mesh. The externally documented Edit Mesh ModApp format reports
these additional records:

| Format | Chunk | Layout |
|---|---:|---|
| Modern mesh delta | `0x0230` | Count followed by 12-byte `(face_index, mask, values)` records |
| Legacy topology delta | `0x2840` | `uint32` smoothing masks, one per output face |
| Legacy compact form | `0x3040` | `int32 count`, `uint32 smoothing_mask` |

The modern update is:

```text
new_group = (old_group & ~mask) | (values & mask)
```

In the legacy `0x2830` packed face-attribute stream, bit 28 marks a face whose
value in `0x2840` was edited. Above boxes in 120 scenes, all 494 marked faces
have other groups than the box gives them, and 7,983 of 8,055 unmarked ones
have the same. BlenderMax applies `0x0230` and `0x2840` with the rest of the
[Edit Mesh](#edit-mesh-modifier).

## Shapes

Shape objects save their evaluated BezierShape. Newer files store each spline
in a container holding `0x2900` (knot count), `0x290A` (52-byte knot records:
knot type, line type, auxiliary float, then point, in vector, and out vector),
and `0x290D` (closed flag). 3ds Max 3 splits the same knots across `0x2908`
(12 bytes: knot type, line type, auxiliary float) and `0x290C` (36 bytes:
point, in vector, out vector). Both layouts are **confirmed** on corpus
scenes and become Blender Bezier curves.

The BezierShape container that holds the splines also saves their
interpolation: `0x1050` is the number of steps per segment (0-100, or
`0xFFFFFFFF` when Adaptive is on) and `0x1060` the Optimize flag, which
gives straight segments no steps. A spline's line-type knots draw the
segment that starts at them straight, whatever their handles say. This is
**observed** on production scenes (Optimize on, 6 or 10 steps, one Adaptive
SplineShape in a dryer-stand scene) and used when a shape becomes a mesh (see
[Lathe, Extrude and Bevel](#lathe-extrude-and-bevel)).

### Renderable splines

Every shape keeps its Rendering rollout in a legacy IParamBlock at reference
0 (Rectangle, Circle and the other parametric shapes keep their own
parameters after it). 3ds Max 7 and earlier save 11 parameters, 3ds Max 8
and later 23:

| Index | Parameter |
| ---: | --- |
| 0, 1, 2 | Radial thickness, sides, angle (degrees) |
| 3, 4, 5 | The same for the viewport |
| 6 | Enable In Renderer |
| 7 | Generate Mapping Coords |
| 8 | Enable In Viewport |
| 9 | Use Viewport Settings |
| 10 | Viewport/Renderer display switch (1 = Renderer) |
| 11, 12, 13, 14 | Rectangular, width, length, angle (degrees) |
| 15, 16, 17, 18 | The same for the viewport |
| 19, 22 | Aspect lock, renderer and viewport |
| 20, 21 | Auto Smooth and its threshold (radians) |

Flags 6-10 follow the order of ShapeObject's `GetRenderable`, `GetGenUVs`,
`GetDispRenderMesh`, `GetUseViewport` and `GetViewportOrRenderer`; the
Max 8 additions have MAX's defaults (width 2, length 6, Auto Smooth on at
40 degrees) on unchanged shapes. The layout is **observed** on 259 shapes
in production scenes (227 with 11
parameters, 32 with 23), 56 of them renderable, all radial. Which of flags
6 and 8 is Enable In Renderer is **inferred**: all 56 set both, and the two
lines of a rack scene with only flag 8 set are missing from its reference
render. The rectangular section and the
meaning of 19 and 22 are **unverified** on real renderable shapes.

When Enable In Renderer is on, BlenderMax builds the render mesh instead of a
curve, whether or not shapes are imported: the splines are sampled like a
Lathe's profile and the section is swept along them. A radial section starts
at the shape's local Z axis and turns toward the side of the path; a
rectangular one puts Length along Z and Width across the path; Angle rotates
either. Planar shapes keep Z as their up axis; other paths carry it along
without twisting, and a closed path spreads the remaining twist along its
length. Corners are mitered and open ends stay open, as in 3ds Max before
its capping options. With Auto Smooth on, sides and path corners turning by
more than the threshold get separate smoothing groups; otherwise (and in
Max 7 files) the whole mesh is one smoothing group. Generate Mapping Coords
gives map channel 1 with U once around the section and V once along each
spline. Viewport settings, Real-World Map Size and per-segment material IDs
are not read; every face uses material ID 1.

Text objects do not save a laid-out shape. They store the string in `0x1010`
(`uint16` byte count, then ANSI text), the font name in `0x1000` (`uint32`
count, then text), the size as parameter 0 of the first parameter block, and
a per-glyph outline cache in font units (`0x1030` per character). BlenderMax
creates a Blender text object from the string, size, and font name and keeps
the font name in the `max_font` property.

## Cameras and lights

The camera parameter block holds field of view in radians (0), target
distance (1), and near and far clipping planes (2, 3). The presence of chunk
`0x268C` makes the camera orthographic; the ortho scale is
`2 * distance * tan(fov / 2)`, with the target distance for target cameras.
The presence of `0x2686` enables manual clipping. The Physical camera's film
width and focal length are parameters 4 and 5 of its ParamBlock2.

Standard lights keep color (0), multiplier (1), hotspot (4), and falloff (5)
in their parameter block. A two-byte `0x2580` chunk holding zero marks a light
that is switched off; BlenderMax sets its power to zero and the
`max_light_off` property. Photometric lights keep their intensity, unit, and
color temperature as custom properties, because Blender's power is only an
approximation of them.

## Layers, instances, and groups

From 3ds Max 5 on, each node references a Layer object (`0x1DBA1DF07E9858FE`).
Its `0x1010` chunk holds the name as UTF-8, or as UTF-16 in some files. Layer
`0` is the default layer. BlenderMax creates one collection per other layer.

Instanced nodes share the same geometry object in the reference graph.
BlenderMax reuses one Blender mesh for nodes that share geometry, material,
and object offset. Node flag `0x40` in the second `uint32` of `0x0960` marks a
group head; such empties get the `max_group_head` property.

Node flag `0x00100000` marks a hidden node. Hiding a closed group sets it on
the head and on every member. Some scenes set it on the head of an open group
alone (head flags `0xC0`, members `0x300`); its members count as hidden too.
A hidden parent outside a group does not hide its linked children. BlenderMax
imports hidden nodes hidden in the viewport (the view layer's hide state, so
Alt+H shows them) and in renders. Hidden lights keep rendering, since MAX
still lights the scene with them.

Node names are not unique in MAX scenes. Parent, transform, and target
lookups are keyed by the node itself, never by name.

A node's transform controller is local to its parent node. BlenderMax parents
each object to its parent node's object and places it on the parent's world
matrix, so the import scale and axis conversion are applied to root nodes only
and reach children through the parent. Each child keeps its local transform
relative to the parent object, so the result does not depend on whether a
child is stored before or after its parent. Children of Biped objects are
the exception: they are placed from the Biped's and their own local matrix,
not from the Biped's world matrix.

## XRef objects

An XRef object stores no geometry, only a record that names the source scene
and the source object in it:

| Layout | Path | Object name |
|---|---|---|
| 3ds Max 3 to 7 | `0x0100` (UTF-16) | `0x0110` (UTF-16) |
| 3ds Max 8 to 2009 | `0x0170` > `0x0100` | `0x0170` > `0x0110` |
| 3ds Max 2010 and later | asset GUID in `0x0170` > `0x0150` | `0x0170` > `0x0110` |

`0x0180` holds the same record for the proxy object and is usually empty.
The 2010 asset GUID is looked up in the `FileAssetMetaData` table, like a
texture path.

An XRef material (superclass `0x0C00`) keeps the same record in `0x1001`
(its own name is in `0x1000` > `0x4001`). The record names an object of the
source scene, not a material: Max picks the source by object, and the XRef
material renders as that object's material. BlenderMax resolves it like an
XRef object and decodes the source object's material with the source scene's
class directory, finding its textures from the source scene's folder. It can
stand anywhere a material can, including a Multi/Sub-Object slot. In the
seven corpus scenes holding XRef materials (30 records), none is assigned to
a node: all sit only in the Material Editor or the scene material library,
so this path is covered by unit tests rather than corpus scenes.

BlenderMax finds the source scene like a texture, with the same
[search order](how-import-works.md#9-build-the-materials) and options, reads it
once per import, and builds the named object with its own modifier stack and
material. The class directory, scene list and asset table
of the source scene are swapped in while its object is built. The XRef node
keeps its own transform and object offset: Max copies the source node's
object offset when it creates the XRef, and later pivot edits in the source
do not reach it. XRef nodes with the same record and object offset share one
Blender mesh. Missing scenes and objects are listed in the import report.

## Derived objects and modifier data

Object-space and world-space derived wrappers use fixed Scene chunk types
`0x2032` and `0x2033`. The observed object-space wrapper class ID is
`0x405F22F529263A68`. Its `0x2034` reference array stores modifiers from the
top of the stack down, followed by the base object; the last modifier before
the base object is applied first. A parallel orphaned `0x2500` ModApp
container exists for every modifier position, including modifiers with no
local payload. The ModApp slots pair with modifier references by position.

Common ModApp children are:

| Chunk | Interpretation |
|---:|---|
| `0x2510` | 52-byte modifier-context transform: row-major `Matrix3` plus `uint32` state flags |
| `0x2511` | Optional modifier-context bounding box |
| `0x2512` | Modifier-specific payload |

Relevant modifier class IDs are:

| Combined class ID | Class |
|---:|---|
| `0x000156660095C723` | Native Skin |
| `0x0000000000000100` with superclass `0x810` | Character Studio Physique |
| `0x35CA1CDE4AA52AE3` | Edit Normals |
| `0xA5CBA2A317BB6854` | Morpher |
| `0x00000000000F72B1` | UVW Map |
| `0x72BA4E1F02DF2E3A` | Unwrap UVW (3ds Max 3) |
| `0x72BA4F2902DF2E3A` | UnwrapUVW+ |
| `0x0000000000000050` | Edit Mesh (3ds Max 3) |
| `0x71A075B779AA6E1D` | Edit Poly |
| `0x0000000025215824` | XForm |
| `0x00000000000F8612` | Material |
| `0x00000000000F8613` | Smooth |
| `0x00000000000F8614` | Normal |
| `0x0BE41A6E2D7E702B` | Symmetry |
| `0x511BBE75EF92AA7C` | Mirror |
| `0x0000000073D8FF93` | Mesh Select |
| `0x2FB417A142CF5F9D` | STL-Check |
| `0x491D29A70D727B3E` | TurboSmooth |
| `0x00007F9E00000032` | MeshSmooth |
| `0x6D84E8D03B9B1A16` | Shell |
| `0x0000000000000060` | [Edit Spline](#edit-spline-below-a-generator) |
| `0x00000000000000B0` | [Lathe](#lathe-extrude-and-bevel) |
| `0x00000000000000A0` | [Extrude](#lathe-extrude-and-bevel) |
| `0x00007F9E00001017` | [Bevel](#lathe-extrude-and-bevel) |
| `0x1F88220F25EBC866` | [Sweep](#sweep) |

BlenderMax imports the base object and then evaluates the stack from the
bottom up. Edit Mesh, Edit Poly and UVW Map are applied while the mesh still
equals the stack's state at that point, that is, while every modifier below them
was evaluated. Unwrap UVW replaces the channel by face index, so it is
applied whenever its face count matches the current mesh or the
[face selection](#sub-object-selections) below it. Evaluation of
geometry-dependent modifiers stops at the first modifier that cannot be
reproduced; every modifier that was not applied is listed in the import
report. A modifier that raises an error ends the evaluation there: the object
keeps the mesh the modifiers below it made. Skin, Physique, Morpher, and Edit
Normals are handled separately (see below) and do not stop the evaluation. Native
Skin and Character Studio Physique use different formats and must not share a
decoder merely because both represent deformation weights.

MAX saves `0x2511` as the bounds of the modifier's **input**, in the context
space of `0x2510`. The box of the modifier above therefore shows what a modifier
did, which is an independent check of an evaluated stack that needs no exported
file. A modifier that was applied to several nodes at once has the bounds of all
of them.

### Sub-object selections

A mesh hands its selection level and selection up the stack, and the modifiers
above act on that part of the mesh only.

| Where | Level | Face selection |
|---|---|---|
| Editable Mesh `0x08FE` | `0x092A` `uint32`, the SDK's flags: 1 object, 2 vertex, 4 face, 8 edge | `0x092D` -> `0x2700` |
| Edit Mesh, 3ds Max 3 layout | `0x2800` `uint16` in the modifier itself: 0 object, 2 face | `0x2755` -> `0x2700` in its ModApp's `0x2512` |
| Edit Mesh, MeshDelta layout | `0x2800` in the modifier: 0 object, 1 vertex, 2 edge, 3 and above face, polygon and element | `0x0420` -> `0x2700` in `0x4000` |

Selection arrays are saved whatever the level is, so the level decides whether
one applies. The ModApp's `0x2740` is not that level.

**Corroborated** against meshes that MAX exported from the same scenes: five
objects with a level-2 Edit Mesh match better once the UVW Map or Unwrap above
is limited to the selected faces, and four with a level-0 one that also hold a
partial `0x2755` array are right only without the limit. Over 1,571 compared
objects, UVs improved on six and became worse on none. In 415 cases MAX also
saved the bounds of a UVW Map or Unwrap directly above a partial face selection:
every one equals the bounds of the selected faces of the evaluated mesh.

What BlenderMax does with it: UVW Map, Unwrap UVW and Material change the
selected faces only. Normal and Smooth are skipped above a face selection, and
XForm and Mirror above any sub-object level. Mesh Select (`0x0100` in the
modifier: 0 object, 1 vertex) and an STL-Check with parameters 3 and 4 off
leave the mesh as it is. An Edit Poly's selection is not read, so Material,
Normal and Smooth above one are not applied.

### Native Skin

The Skin layouts were ported from FengLvv/io_scene_max, whose author checked
them against Autodesk sample scenes. **Confirmed** on 130 Skins in 36 Halo
corpus scenes (Halo 2 to Halo Wars): every bone table and weight table parsed
to its exact length, every vertex's weights sum to one, and for character
meshes 73-86% of vertices have their dominant bone among the three bone heads
nearest to them at the bind pose (chance would be 5-25% on those 11-61 bone
rigs), which a wrong bone-slot mapping would not produce.

On the modifier:

| Chunk | Interpretation |
|---:|---|
| `0x0020` | `uint32` bone count |
| `0x0030` | Bone table: per bone, `int32` section count, 12 bytes per section, then a 14-byte record whose first byte holds the deleted flag `0x40` and whose `int32` at offset 2 is the bone's reference slot |
| `0x0480` | One per bone: container with `0x03E8`, the bone's node transform at bind time (`Matrix3`, 12 floats) |
| `0x0025` | One per bone: container with `0x03E8`, the inverse of the bone's object transform (node transform times object offset) at bind time |

In the ModApp `0x2512` payload:

| Chunk | Interpretation |
|---:|---|
| `0x0010` | Container with `0x03E8`: the mesh's object transform at bind time |
| `0x0500` | Container with `0x03E8`: the mesh's node transform at bind time |
| `0x0040` | `uint32` vertex count |
| `0x0490` | Per vertex: `int32` influence count, 4 more bytes, then 44 bytes per influence starting with `int32` bone index and `float` weight |
| `0x0540` | Per vertex `int32` closest bone, used when a vertex has no stored weight |

`0x0010` equals `0x0500` times the mesh's current object offset in 110 of
the 130 corpus Skins, and `inverse(0x0025)` equals `0x0480` times the bone's
current object offset whenever that offset is unchanged. The remaining cases
are rigs whose object offsets were rescaled after binding.

Skin places a deformed point at

    bone object transform(t) @ 0x0025 @ 0x0010 @ point

in world space, whatever the mesh node's transform is now; in 70 of the corpus
Skins the mesh node has moved since binding (cutscene vehicles thousands
of units away, for example). BlenderMax follows each bone's node transform
with a Child Of constraint and applies the mesh's object offset to its data,
so the bind it uses is

    mesh_world @ mesh_offset @ inverse(0x0010) @ inverse(0x0025) @ inverse(bone_offset)

which equals `0x0480` when nothing moved. Only when these chunks are missing
does the imported pose become the bind pose, with a note in the import report.

Distorted skinned meshes in the corpus trace to bone transforms, not to the
Skin data: Character Studio Biped animation is not decoded, and bones driven by
Orientation or LookAt constraints get an identity rotation.

### Morpher

Morpher channels are `0x0200` + *n* containers on the modifier (*n* < 100):

| Chunk | Interpretation |
|---:|---|
| `0x0101` | `uint32` vertex count; zero for an empty channel |
| `0x0120` | Channel name (UTF-16 or ANSI) |
| `0x0130` | 28-byte state: enabled, modded, unknown, use vertex selection, two floats, override |
| `0x0160` | Per-vertex `float32` XYZ deltas, per percent of the channel weight |
| `0x0180` | Progressive target count; non-zero targets are not imported |

Reference *n* + 1 is the channel's weight controller. Linear Float keys
(`0x2511`, 12 bytes: tick, flags, value) and Bezier Float keys (`0x2525`,
28 bytes) give the weight in percent. These layouts are also ported from
FengLvv/io_scene_max. **Confirmed** on the two corpus scenes with a Morpher
(Halo 2 and Halo 3, the same head mesh): the base plus 100 times each
channel's deltas reproduces the two target objects still in the scene to
within 1e-5 (mesh size 22); the third target was deleted and survives only as
Morpher deltas.

### UVW Map modifier

**Corroborated** for 3ds Max 3-era scenes: the decoder below reproduced the
per-corner texture coordinates that 3ds Max itself exported from the same
scenes for most objects (see the evidence note at the end of this section).

The modifier (class `0x000F72B1`, superclass `0x810`) has two references:

| Reference | Content |
|---:|---|
| 0 | Position/Rotation/Scale controller holding the gizmo transform |
| 1 | Legacy parameter block (`0x0008`, see [Legacy parameter blocks](#legacy-parameter-blocks)) |

Observed parameter indices (13 parameters; a 16-parameter variant also
exists and is decoded with the same first 13 indices):

| Index | Type | Meaning |
|---:|---|---|
| 0 | int | Map type: 0 planar, 1 cylindrical, 2 spherical, 3 shrink-wrap, 4 box, 5 face |
| 1-3 | float | U, V, W tile |
| 4-6 | int | U, V, W flip |
| 7 | int | Cylinder cap |
| 8 | int | Channel: 0 map channel, 1 vertex colour |
| 9 | float | Length (gizmo Y) |
| 10 | float | Width (gizmo X) |
| 11 | float | Height (gizmo Z) |
| 12 | int | Alignment axis: 0 X, 1 Y, 2 Z |

The modifier's ModApp `0x2510` supplies the ModContext matrix `C` (object to
context space, row-vector `Matrix3`). In column-vector form, object points map
to the unit gizmo through:

```text
inverse(G @ I @ A @ S) @ C
G  gizmo PRS controller value
I  icon pre-rotation: 180 deg about Z (planar, box), 90 deg (cylindrical)
A  axis alignment: X -> rotate Y by -90 deg; Y -> rotate X by +90 deg
S  scale(width, length, height); planar uses height 1
```

In unit gizmo coordinates `(x, y, z)`:

| Map | U | V |
|---|---|---|
| Planar | `x + 0.5` | `y + 0.5` |
| Box, normal +X / -X | `y + 0.5` / `-y + 0.5` | `z + 0.5` |
| Box, normal +Y / -Y | `-x + 0.5` / `x + 0.5` | `z + 0.5` |
| Box, normal +Z / -Z | `x + 0.5` / `-x + 0.5` | `y + 0.5` |
| Cylindrical | `atan2(y, x) / 2pi + 0.5` | `z + 0.5` |

Box mapping chooses the side from the dominant component of the face normal
in gizmo space. Flip applies `1 - value` before multiplying by the tile
factor.

Evidence: across 851 scenes with matching exporter output, corners matched
exactly for 83% of single box maps, 93-100% of stacked box maps, 78% of
planar maps, and 84% of cylindrical maps; objects with stored UVs matched
99.6%. Per-object results are bimodal (almost all corners or almost none),
consistent with exports made before later scene edits rather than a formula
error. Spherical, shrink-wrap, and face mapping, cylinder caps, and the
16-parameter variant's extra fields are **Tentative** or **Unknown** and are
not evaluated, except that cylinder caps are applied as planar projections.

A UVW Map above an Edit Mesh, or on an Editable Mesh saved in a face level,
maps the [selected faces](#sub-object-selections) only.

### Edit Mesh modifier

**Corroborated** for the 3ds Max 3 Edit Mesh (class `0x50`, superclass
`0x810`). The modifier itself stores only editor settings; the edit lives in
its ModApp's `0x2512` container. It does not store a sequence of operations
but the result relative to the incoming mesh:

| Chunk | Content |
|---:|---|
| `0x2740` | `uint32`; **Unknown** (not the level that limits the modifiers above, see [Sub-object selections](#sub-object-selections)) |
| `0x2750` / `0x2755` / `0x2756` -> `0x2700` | Selection bit arrays (vertex / face / edge); the face array is **Corroborated**, the others **Tentative** |
| `0x2760` | One object-space Point3 offset per incoming vertex |
| `0x3000` | `uint32` output vertex count |
| `0x2765` | Mesh-delta container (below) |

Inside `0x2765`:

| Chunk | Content |
|---:|---|
| `0x2820` / `0x2810` | `uint32` incoming vertex / face count |
| `0x2790` | Vertex deletions |
| `0x2800` | Face deletions |
| `0x2780` | Output faces: three `uint32` output-vertex indices each |
| `0x2840` | `uint32` smoothing groups per output face |
| `0x2830` | `uint32` per output face: **Observed** to hold the 0-based material ID from bit 5 up; bit 28 marks faces whose smoothing was edited. Not read, because it can be stale |
| `0x3010`-`0x3040` | Further counts; **Unknown** |
| `0x2770`-`0x2776`, `0x2781` | Vertex/face creation and map edits; **Unknown** |

Deletions are positions in the list as it shrinks: deleting `[3, 3]` from five
items removes the original items 3 and 4. Output face `i` is surviving input
face `i`; its material ID and texture coordinates carry over, and `0x2780`
gives its corners in the renumbered vertex list. Output vertex `j` is the
`j`-th surviving input vertex plus its `0x2760` offset.

A later layout stores the edit as a MeshDelta: `0x2512` holds `0x2740` and a
`0x4000` container instead of `0x2765`. The chunks match the tables of the
SDK's `MeshDelta` and `MapDelta` classes (names in brackets), each a `uint32`
count followed by its records:

| Chunk | Content |
|---:|---|
| `0x0100` / `0x0110` | `uint32` incoming vertex / face count (`vnum`, `fnum`); above an Editable Poly the face count is its triangle count. Both are 0, with no operation, when MAX had not evaluated the modifier yet |
| `0x0120` | Vertex creates of an older layout: Point3 |
| `0x0130` | Created and cloned vertices (`vClone`): `(uint32 original, Point3)`; original `0xFFFFFFFF` for a new vertex. For a clone the Point3 is an offset from its original, before that one is moved |
| `0x0140` | Vertex moves (`vMove`): `(uint32 vertex, Point3 offset)`. A vertex can occur more than once; the offsets add up |
| `0x0170` -> `0x2700` | Vertex deletions (`vDelete`): bit array over the incoming vertices |
| `0x0200` | Face creates of an older layout: `(uint32 v[3], uint32 smoothing, uint32 flags)` |
| `0x0208` | Face creates (`fCreate`): `(uint32 original, uint32 v[3], uint32 smoothing, uint32 flags)`; flags hold edge visibility in the low bits and the 0-based material ID in the high 16 bits |
| `0x0210` | Corner remaps (`fRemap`): `(uint32 face, uint32 flags, uint32 v[3])`; flag bits 0-2 say which corners move to another vertex |
| `0x0220` | Face changes (`fChange`): `(uint32 face, uint32 flags, uint32 value)`; with flag `0x10`, value bits 5-20 hold the new 0-based material ID |
| `0x0230` | Smoothing changes (`fSmooth`): `(uint32 face, uint32 mask, uint32 groups)`; only the bits in the mask change |
| `0x0270` -> `0x2700` | Face deletions (`fDelete`): bit array over the incoming faces |
| `0x0300` | Start of the map channels. They follow flat: every `0x0320` (channel) opens one with `0x0324` / `0x0328` (vertex / face count), `0x0334` (created map vertices, Point3) and `0x0338` (map face of each created face, `uint32[3]`) |
| `0x0400` / `0x0410` / `0x0420` -> `0x2700` | Vertex / edge / face selection of the output |

The tables use the numbering of the incoming elements followed by the created
ones; the marked elements are deleted last. A remapped corner keeps its map
vertex. Created map faces index the incoming map vertices and then the created
ones; the importer keeps no list of the incoming ones, so a created face that
uses one gets zero UVs.

Evidence: the saved output selections have exactly the predicted number of
vertices and faces in every sample; a part moved by several overlapping moves
keeps its edge lengths only when the offsets add up. In a commercial model
library the results matched the reference renders or the evidently intended
model in the 6 scenes where the delta changed geometry.

Evidence: across 338 scenes with matching exporter output, objects whose
Edit Mesh was applied matched the exported geometry exactly for 99% of
objects (2,232 of 2,265), and the UVs of 92.7% of textured ones, measured
before selections were decoded.

BlenderMax applies an Edit Mesh only when the stored incoming counts equal
the actual incoming mesh, the base is an Editable Mesh or a [Box](#box), and
the delta uses no unknown operation chunk. A `0x2760` array shorter than the vertex count also
occurs; padding it with zero offsets was wrong for most checked objects, so
such data is rejected. The stored counts are compared before any array is
sized from them, because corrupt counts occur. A MeshDelta is applied under
the same rule, except that vertex moves alone also apply above an Editable
Poly: its stored face count is the triangle count, and its vertex order
survives the conversion.

### Edit Poly modifier

**Observed** on 296 Edit Poly modifiers in 31 Halo scenes;
not confirmed with synthetic files. Unlike Edit Mesh, Edit Poly saves no
result: its ModApp `0x2512` holds the operations committed so far, oldest
first, and MAX replays them on the incoming mesh.

| Chunk | Content |
|---:|---|
| `0x0230` | `uint32` operation ID; starts an operation |
| `0x0234` -> `0x0600` | The operation's settings (below) |
| `0x0238` | The operation's own data, for some operations |
| `0x0200` / `0x0210` / `0x0220` -> `0x2700` | Output vertex / edge / face selection |
| `0x0224` / `0x0228` -> `0x2700` | Output vertex / face bit arrays; **Unknown** (hidden?) |
| `0x0260` | `uint32` ID of the uncommitted current operation |
| `0x0268` | Its data; empty in all but one observed file |

Inside `0x0600`, `0x0400` holds the selection the operation acted on as a
`0x2700` bit array (absent for operations without one), and each `0x0410` is
8 bytes: a modifier ParamBlock2 ID and the 4-byte value the operation used.
A `0x2700` bit array is a `uint32` bit count followed by the bits, least
significant first, padded to 32- or 64-bit words.

The bit counts of each selection are the element counts at that step, and
the output selections give the final vertex, edge and face counts. These
make the history checkable: the counts must follow from every operation.

Operation IDs are the SDK's `epolyModButtonOp` enum and parameter IDs its
`epolyModParameters` enum (`iEPolyMod.h`, 3ds Max 2012 SDK, values by
declaration order). Every ID observed in the corpus behaves as its SDK name
says, and every parameter an operation saves is one the SDK names for it.

| ID | SDK name | Replayed as | Evidence |
|---:|---|---|---|
| 10 | `ep_op_delete_vertex` | Delete vertices; parameter 26 (`epm_delete_isolated_verts`) removes vertices left without faces | Vertex selection; the count falls by the selection plus newly isolated vertices |
| 11 | `ep_op_delete_face` | Delete faces; parameter 26 as above | Face selection; the next face selection is shorter by exactly the selected count |
| 30 | `ep_op_flip_face` | Reverse the selected faces' winding | Face selection, no parameters; counts unchanged |
| 31 | `ep_op_flip_element` | Reverse every face connected to a selected face | Face selection, no parameters; counts unchanged |
| 44 | `ep_op_connect_vertex` | Split each face between its two selected vertices | Vertex selection, no parameters; the vertex count is unchanged |
| 53 | `ep_op_transform` | Move vertices | `0x0238` repeats `0x12C3` (`uint32` vertex count), `0x12C4` (one object-space Point3 offset per vertex) and `0x12C5` (UTF-16 node name) per node |
| 65 | `ep_op_clone_face` | Only with no face selected | `k` selected faces append `k` faces and their vertices |
| 68 | `ep_op_autosmooth` | Only with no face selected; parameter 55 threshold | Face selection |
| 69 | `ep_op_smooth` | Set smoothing groups: parameter 56 bits set, 57 bits cleared | Face selection |
| 70 | `ep_op_set_material` | Set material ID; parameter 58, 0-based | Face selection; 0 occurs, so it is not 1-based |

Connect vertex splits a face into the part from the first selected corner to
the second, kept in place, and the rest, appended. MAX's order for the two
parts is not known, so after a split no later operation may select faces,
and the result does not count as MAX's face order. A face with more than two
selected vertices is not replayed.

Other operations observed, with the data they save, are not replayed:
9 `cap`, 13 `detach_face`, 17 `collapse_edge`, 21 `slice_face` (two plane
`Matrix3` chunks `0x03E8`), 22 `weld_vertex` (parameter 27 threshold,
default 0.1), 34 `chamfer_edge` (parameters 35 amount, 86 segments, 101
open), 35 `cut` (`0x0840`), 41 `extrude_face` (36 type, 37 height),
43 `connect_edge` (31 segments), 49 `remove_vertex`, 50 `remove_edge`,
54 `delete_edge`, 58 `attach` (a complete Editable Poly mesh in `0x0E00`),
59 `target_weld_vertex` (vertex pairs in `0x06C0`/`0x06C4`), 64
`clone_edge`, 66 `insert_vertex_edge`, 76-78 `make_planar_x/y/z`, 79
`turn_edge`, 80 `relax` (parameters 72-75), 81 `paint_deform` (`0x1235`
vertex count, `0x1236` per-vertex records), 82 `bridge_edge`. Clone face on
`k` faces appends `n` vertices and `k` faces, and the next transform moves
exactly the appended vertex range; the order of the appended vertices is not
yet known. Detach face sometimes appends the selected faces and sometimes
leaves every count unchanged.

The transform offsets match their node: a forge platform's physics box,
moved only by Edit Poly transforms, comes out with the bounds of the
separately modelled collision mesh.

BlenderMax replays a history only when every operation is one of the
decoded ones and the mesh still has MAX's vertex and face order. Above a
Symmetry that cut or welded vertices, only the face order is known, so
operations that select or move vertices are not replayed there. Each
selection must match the element count at its step, the result must match
the saved output counts, and an uncommitted operation with data stops the
replay. Operations on an empty selection, and transforms that move nothing,
change nothing; a history made only of those is accepted on any incoming mesh.
Material IDs map to slots through the object's Multi/Sub material.

### Unwrap UVW modifier

**Corroborated** for the 3ds Max 3 Unwrap UVW and UnwrapUVW+ classes, which
share one layout. The modifier itself (not its ModApp) stores a complete copy
of map channel 1:

| Chunk | Content |
|---:|---|
| `0x0100` | `uint32` texture-vertex count `N` |
| `0x0110` | `N` Point3 texture vertices (12 bytes each) |
| `0x0230` | `uint32` face count `F` |
| `0x0240` | `F` faces of three `uint32` texture-vertex indices |
| `0x0260` | UnwrapUVW+ only: one further Point3 per texture vertex; **Unknown** |
| `0x0120` -> `0x2700` | Selection bit array |
| `0x0130`-`0x0250` | Editor settings; **Unknown** |

UnwrapUVW+ also references one Point3 controller per texture vertex. In the
observed files the controller values equal the `0x0110` vertices.

Later releases replace `0x0110` and `0x0240` (an UnwrapUVW+ that still has them
can hold a 4-byte `0x0270` with another, **Unknown** meaning):

| Chunk | Content |
|---:|---|
| `0x0270` | `N` 20-byte texture vertices: Point3, `uint32` flags, 4 further bytes |
| `0x0280` | `F` 76-byte faces: `uint32` texture vertices[4], `int32` face index, `int32` material ID, `uint32` flags, and four Point3 geometry points |
| `0x0310` | Instead of `0x0280`: variable records of `uint32` corner count, texture vertices, face index, material ID, flags and geometry vertices; ten words for a triangle |

**Observed**: the geometry points of `0x0280` coincide with the mesh corners in
both distinct samples. Only triangles are read from either form. One widely
copied character holds `NaN` coordinates in the file itself; such an Unwrap is
left out and reported.

Unwrap face `i` supplies the corners of incoming mesh face `i`, so the data
only applies while the modifiers below it keep the face list. BlenderMax uses
it when `F` equals the incoming mesh's face count and every face is a triangle,
pairing faces by their original index even when degenerate faces were
dropped on import. Across the ENV-paired scenes, every Unwrap-sourced object
whose positions matched the export (84 objects, 3,051 corners) matched
exactly. An Unwrap with fewer faces than the mesh holds the faces of the
[selection](#sub-object-selections) below it, in order: in all 37 such cases
`F` equals the size of the nearest saved face selection. The other faces keep
their coordinates.

### Object-space modifiers with parameter blocks

These modifiers keep no ModApp payload; their settings are inline parameter
values. Reference 0 is a legacy IParamBlock (`0x0008`) or a ParamBlock2
(`0x0082`) whose `0x000A` / `0x000E` / `0x100E` records hold the parameter ID
(`uint16`), its type (`uint32`), and end in the 4-byte value; newer files
store Material, Normal, and Smooth in a ParamBlock2 with the legacy indices. Gizmo
controllers act in the ModApp `0x2510` modifier-context space, so a point
`p` in object space becomes `inverse(C) * G * C * p` for the context matrix
`C` and gizmo matrix `G`.

| Modifier | Block | Parameters (index: meaning) | Other references |
|---|---|---|---|
| Material | legacy or ParamBlock2 | 0: 1-based material ID | — |
| Normal | legacy or ParamBlock2 | 0: unify, 1: flip | — |
| Smooth | legacy or ParamBlock2 | 0: auto smooth, 1: threshold in radians, 2: smoothing-group bits, 3: prevent indirect smoothing | — |
| XForm | — | — | 0: gizmo PRS controller, 1: center Position controller |
| Symmetry | ParamBlock2 | 0: axis (X, Y, Z), 1: slice, 2: weld seam, 3: weld threshold, 4: flip | 1: mirror gizmo PRS controller |
| Mirror | legacy | 0: axis (0 X, 1 Y, 2 Z, 3 XY, 4 YZ, 5 ZX), 1: copy, 2: offset | 0: gizmo PRS controller; the block is reference 1 |
| STL-Check | legacy or ParamBlock2 | 3 and 4: Change Mat-ID and Check (order **Unknown**); others unmapped | — |
| TurboSmooth | ParamBlock2 | 0: iterations, 1: use render iterations, 2: render iterations, 3: isoline display, 4: smooth result, 5: separate by materials, 6: separate by smoothing groups, 7: update mode | — |
| MeshSmooth | ParamBlock2 | observed: 0: strength (0.5), 1: relax (0.0), 2: smoothness (1.0), 3: operate on (0 triangles, 1 polygons), 4: iterations, 9: subdivision method (2 on high-poly bake meshes, read as NURMS), 13: use render iterations, 14: render iterations, 22: soft-selection falloff (20.0), 31-32: cage colors; others unmapped | — |
| Shell | ParamBlock2 | 0: inner amount, 1: outer amount, 3: segments; 2 and 4-20 are material, smoothing, and edge-mapping options | — |

An Editable Poly keeps its own subdivision settings in the ParamBlock2 it
references (**observed**): 23: Use NURMS Subdivision, 25: iterations, 27: render
iterations, 29: use render iterations, 31: separate by smoothing groups, 32:
separate by materials. The `0x08FE` container holds the control cage.

Symmetry mirrors across the gizmo plane where the chosen axis is zero.
Without flip the slice keeps the positive side; with flip, the negative side.
All 54 sliced Halo Symmetry modifiers whose input lay entirely on one side
of the plane follow this rule. With slice off the whole input is kept and
mirrored.

Symmetry's output face order is **observed** through Edit Poly face
selections saved directly above it (23 delete-face histories on two Halo
Wars scenes). The kept faces stay in their input order, except that a face
the plane cuts moves after all the others when its first corner lies on the
discarded side. The mirrored copies follow, in the same order: every
observed selection pairs face `i` with face `i + F/2`. Each of the 23
deletions then leaves exactly the vertex and edge counts MAX saved, which
keeping every cut face in place does not. Vertices follow the same pattern
(kept input vertices in order, then slice points, then the mirrored copies),
but the order of slice points and which vertex of a welded seam pair
survives are **Unknown**: in two scenes, three and four seam vertices of the
kept half are dropped in favour of their mirrored copies. MAX also leaves
some seams partly unwelded where every seam vertex lies on the plane (16
vertices in one observed modifier); the cause is **Unknown**. Above a
TurboSmooth or MeshSmooth, a Symmetry becomes a Mirror modifier, because the
mesh it cuts exists only once Blender has subdivided it.

In every observed XForm the center was zero; a moved center is not applied.

Mirror reflects the mesh across the gizmo plane of its axis and then shifts it
by the offset along that axis. With copy on, the incoming vertices and faces
come first and their copies follow in the same order (**Corroborated**: the
bounds MAX saved for the modifier above fit the reflection and the offset, and
an Edit Mesh above that moves the copied half places it exactly on a sibling
part). Which corner a reflected face starts at is **Unknown**, so an Unwrap
above a Mirror is not applied. Axes 3-5 reflect twice and were not seen; they
are **Inferred** from the UI order and not applied.

The MeshSmooth mapping is **observed** on 49 modifiers in 8 Halo scenes and 543
in 510 Archmodels scenes, not confirmed with synthetic files. Parameter 4 is
1-3 on the Halo modifiers and 2-3 on meshes in high-poly bake scenes, so it
is read as iterations. Parameter 9 takes 0, 1 and 2; 2 dominates in those
bake scenes and is read as NURMS. Defaults match the strength, relax,
smoothness and soft-selection falloff readings. Parameter 14 is 0 or a small
count and differs from parameter 4 where 13 is 1; both Archmodels modifiers
with 0 iterations have 13 on and 1-2 in 14, so these are read as the render
iterations and their switch. Smooth Result and the separation switches are not
told apart from other parameters that keep their defaults in every file.

### Lathe, Extrude and Bevel

These modifiers turn a shape into a mesh. Their settings are a legacy
IParamBlock; Lathe's is reference 1, after its axis sub-object (a PRS
controller acting in ModApp `0x2510` space, like a gizmo). The indices below
are **observed** on 23 Lathe, 6 Extrude and 14 Bevel modifiers in
production scenes (glassware, furniture, a dryer stand): flags that every
scene leaves at the same value are matched to the UI default, the rest by
their effect on the imported mesh.

| Modifier | Class ID | Parameters (index: meaning) |
|---|---|---|
| Lathe | `0x00B0` | 0: degrees, 1: segments, 2: cap start, 3: cap end, 4: cap type, 5: weld core, 6: output (patch, mesh, NURBS), 7: generate mapping, 8: flip normals, 9: generate material IDs, 10: use shape IDs, 11: smooth |
| Extrude | `0x00A0` | 0: amount, 1: segments, 2: cap start, 3: cap end, 4: cap type, 5: output, 6: generate mapping, 7: generate material IDs, 8: use shape IDs, 9: smooth |
| Bevel | `0x7F9E00001017` | 0: cap start, 1: cap end, 2: cap type, 3: curved sides, 4: segments, 5: smooth across levels, 6: generate mapping, 7: keep lines from crossing, 8: separation, 9: start outline, 10/11: level 1 height/outline, 12: level 2 on, 13/14: level 2 height/outline, 15: level 3 on, 16/17: level 3 height/outline |

Lathe revolves each spline about the Z axis of its axis matrix `A`: a point
`p` goes to `inverse(A) * C * p` for the context matrix `C`, is rotated, and
returns through `inverse(C) * A`. Patch output comes with few segments (4
to 16 on glassware); it is tessellated like a patch at its default 5
steps, six columns per segment. MAX winds a profile that lies on the axis
space's -X side the other way round from the same profile on +X. Of eleven
glass profiles that close on the axis, nine face outward under that
rule combined with Flip Normals (five of them lie on -X and need the rule),
and two face inward under every rule tried.
Generated material IDs are 1 and 2 for the caps and 3 for the sides.

Extrude and Bevel sweep the splines along their local Z. Bevel outlines
are relative to the level below and grow the filled region of the shape, so
a spline inside an odd number of others (a hole) shrinks. Smoothing groups
follow the spline: the sides between two corners (knots where the tangent
breaks) share a group, and Bevel levels get separate groups unless they are
smoothed across. Each outline gets a cap of its own: an n-gon, or triangles
where it has holes. With Generate Material IDs on, caps get IDs 1 and 2 and
sides 3, as on Lathe; Bevel has no such switch and always gets them
(**Unknown** whether MAX does the same).

### Sweep

Sweep (`0x1F88220F25EBC866`, super class `0x810`) moves a section shape
along the shape below it. Reference 0 is a ParamBlock2 whose records are
chunk `0x000E` (19 bytes, laid out like `0x100E`). Each built-in section is
a shape object of its own at reference 2 + its index in the panel's list:
Angle, Bar, Channel, Cylinder, Half Round, Pipe, Quarter Round, Tee, Tube,
Wide Flange. The Cylinder section is a Circle whose legacy block holds the
radius; its interpolation (steps, optimize, adaptive) is the legacy block
at reference 2 of the Circle. The Bar section is a Rectangle: its legacy
block holds length, width and corner radius (0, 1, 2), and its interpolation
is at reference 2 too. The one sample of a Bar saves only that section and the
Angle, the default.

| ID | Parameter |
| ---: | --- |
| 1 | Use custom section (0 = built-in) |
| 3 | Built-in section index |
| 5, 6 | Mirror on XZ, mirror on XY |
| 7, 8 | X offset, Y offset |
| 9 | Angle |
| 21 | Pivot alignment (2 in every observed Sweep) |

The IDs are **observed** on the 22 Sweeps of two production scenes (a
cake stand and a wine rack), all of them a Cylinder with no offset,
angle or mirror; IDs 5-9 are matched to the UI by their zero defaults
only. A search of 10,120 production models found no other Sweep. A 3ds Max
2026 test scene has one more, a Bar of 200 x 200 on a Rectangle, with the same
values except ID 3.

BlenderMax builds a Sweep only with one of these two sections and no offset,
angle or mirror. The section is sampled with its own interpolation, its local
Y taken as the path's up axis and X as the side axis, and swept along the
path's splines like a renderable spline's section (same frames and miters).
That the section is centered on the path is **observed** in a screenshot of the
Bar. That the Length of a Bar is its height is from the 3ds Max help; the only
sample is square. Open paths get an n-gon cap at each end, facing out along
the path, with smoothing group 0.

The edges of a Bar are hard at the corners of the section and of the path,
even with Smooth Section and Smooth Path on. This is **observed** in the same
screenshot, which shows both settings. The sides of a Cylinder are one group;
how 3ds Max smooths them at a corner of the path is **unknown**. Every face
uses material ID 1 and no mapping channel is generated. A custom section, any
other built-in, a non-zero offset, angle or mirror, or a missing section shape
keeps the shape as a curve and reports the reason.

### Edit Spline below a generator

Edit Spline (class `0x60`, super class `0x810`) saves its whole output shape
in its local data: ModApp `0x2512` holds a `0x1000` container with a flag
word (`0x1020`), a list of sub-object records (`0x1030`), and in `0x1040` a
BezierShape laid out like an Editable Spline's (one `0x1010` container per
spline with `0x2900` knot count, `0x290A` knot records and `0x290D` closed
flag, then `0x1050` steps and `0x1060` optimize). This is **observed** on 42
Edit Splines in a wine-rack scene, each turning a Rectangle base into a
22-knot bottle profile under a Lathe.

When only Edit Splines sit between a shape and a Lathe, Extrude, Bevel or
Sweep, BlenderMax builds the mesh from the shape saved by the Edit Spline
directly below the generator, with that shape's own interpolation; it
stands for every edit beneath it, so the Edit Splines count as applied. An
Edit Spline without a saved shape keeps the curve and reports `Edit Spline
saved no shape`. The sub-object records are not read, so a saved shape that
is stale (the base changed after the edit and was not re-evaluated) would be
used as saved.

### Shapes below mesh modifiers

A modifier that works on meshes makes 3ds Max turn the shape below it into
one. Nothing of that mesh is saved, but an Edit Poly saves the element counts
of its result and the size of each selection. They show two cases:

- **Enable In Viewport off** (flag 8 of the [rendering
  block](#renderable-splines)): the closed splines are filled, one face per
  outline, with the points of the interpolated spline as vertices. This is
  **observed**: an Edit Poly without edits on a Circle saves 28 vertices, 28
  edges and 1 face, and the first edits on two closed Lines select from 10
  and 62 elements, their number of points.
- **Enable In Viewport on**: the modifier gets the swept mesh, even with
  Enable In Renderer off. This is **observed** on two shapes made of open
  splines. For one with 38 points and 18 sides, Edit Poly saves 684 vertices,
  1,320 edges and 642 faces: the tube, plus two faces at each open end.

A UVW Map fills the shape too. This is **observed** in the thumbnail saved in a
3ds Max 2026 scene, which shows a Rectangle with only a UVW Map as a face.

BlenderMax fills a shape when a Shell, Edit Poly or UVW Map is its lowest
modifier other than Edit Spline, whose saved shape is then used. The faces look
along local +Z and get material ID 1 and no smoothing group. The direction is
**inferred** from a screenshot of a 3ds Max 2026 scene, where a Shell on a
Rectangle rises to +Z. Splines inside others are holes, and a spline with holes
is filled with triangles. The vertex order is **unknown**, so no edit of the
Edit Poly is replayed. The swept mesh of the second case is not built: the shape
stays a curve, and the report says so.

### Edit Normals local data

The Edit Normals modifier has one parameter-block reference. Its per-node
ModApp payload distinguishes:

| Chunk | Interpretation |
|---:|---|
| `0x0200` | Named normal-selection sets |
| `0x0240` | Poly-mesh normal specification |
| `0x0250` | Tri-mesh normal specification; mutually exclusive with `0x0240` |
| `0x0260` | Flags; durable bit `0x08` selects tri-mesh mode |

The low three bits of `0x0260` are transient undo state and should not be
treated as durable file semantics. Cached meshes and in-progress editing
buffers are not persisted.

The normal specification inside `0x0240` and `0x0250` has the same layout as
the one an Editable Mesh (`0x23A0`) or Editable Poly (`0x0300`) can save
inside its `0x08FE` geometry:

| Chunk | Interpretation |
|---:|---|
| `0x0130` | `uint32` version, 1; absent in some files (seen in Halo Wars), with the same layout |
| `0x0100` | `uint32` flags; bits `0x03` mean every cached vector is valid |
| `0x0110` | `uint32` count, then XYZ `float32` normal vectors |
| `0x0114` | Container with `0x2700`: `uint32` bit count and the explicit-normal bit array, padded to 4 or 8 bytes; the count can exceed the vector count, and only the first bits are used |
| `0x0120` | `uint32` face count, equal to the mesh's face count |
| `0x0124` | `uint32` face index, followed by its `0x0128` |
| `0x0128` | Container with `0x0200`: per-corner `int32` normal IDs, after a `uint32` degree for poly meshes |

BlenderMax sets these as custom split normals. When the cached vectors were
invalidated before saving, only explicit normals are kept. Edit Normals is
used only when every modifier below it keeps the topology. This layout comes
from FengLvv/io_scene_max. **Confirmed** on 118 Halo Reach and ModelArchive
scenes that use Edit Normals: 294 Edit Normals and the base specifications of
860 meshes decode with every face and corner index in range, no mesh has 5% or
more of its normals facing away from their faces, and unedited specifications
match the mesh's smoothing exactly.

An object offset with a negative determinant mirrors the mesh data it is
applied to, which turns the polygons inside out; 3ds Max compensates when it
renders. BlenderMax reverses their winding after mapping the saved normals,
which are stored in MAX corner order.

### Character Studio Physique

Physique is class `(0x100, 0)` with superclass `0x810`. Its link hierarchy is
in the modifier and its vertex assignments in the ModApp local data. The
layout below was first reported by the draft Ryzom corpus report and then
worked out against corpus scenes (see Validation below).

The modifier's references are the link nodes, one per link, with `None` for
branch links: a node with several children gets one sibling link per child,
and the extra ones have no node of their own. `0x2703 > 0x2704` holds one
`0x3204` per link, in reference order. Each `0x3204 > 0x3206` holds:

| Chunk | Interpretation |
|---:|---|
| `0x2500` | `uint16`, `uint16` (`0xFFFF` for a branch link), then `int32` parent, first child, next sibling and previous sibling link; `-1` for none |
| `0x2501 > 0x3000` | The frame the rigid offsets are saved in: the node's position at initialization, without its rotation |
| `0x2511 > 0x03E8` | Matrix3 rows; see below |
| `0x2513 > 0x3000` | The link node's full transform at initialization |

`0x3000` holds 16 floats, four rows of a 4x4 matrix in MAX order. Early
Physique versions omit `0x2513` or save it as zeros. The initialization
rotation is then `rotation(0x2501) @ transpose(0x2511)`, which equals the
rotation of `0x2513` on every link that has one (3,520 links), except that
on mirrored nodes the two differ in sign.

The local data (`0x2500` ModApp, directly or in a child `0x2500`) holds:

| Chunk | Interpretation |
|---:|---|
| `0x2510` | The mesh's object transform at initialization (Matrix3 rows and an `int32`) |
| `0x2512 > 0x2504` | The vertex table |

The vertex table holds one record per mesh vertex, in vertex order, either
`0x2506 > 0x0989` or, in older files, `0x2503 > 0x0988`:

```text
0x0989: int32 count, then count x (int32 link value, float32 offset[3], float32 weight)
0x0988: int32 link value, float32 offset[3]
```

Its `0x2501` header holds the vertex count as its second `int32`. The other
children of `0x2504` are skipped: cached positions (`0x2807`), selections
and state.

A link value `v < 0` assigns the vertex to link `~v`, moved by that link's
own node. If that link is a leaf (no child), the first named link above
the leaf's nearest branch link moves the vertex instead. A value `v >= 0`
assigns it to link `v`, moved by the node of `v`'s parent link. When the
moving link is a branch link, its named sibling is used. A single link's
weight is not used. Multi-link weights are normalized by their sum. For rigid
vertices the offset is the vertex in the moving link's `0x2501` frame. For
deformable vertices, and in some early files, it is a position along the
link instead.

Physique ignores node scale. A vertex follows its moving link node as
`node_now @ inverse(node_at_initialization) @ vertex_at_initialization`,
with both transforms taken without scale. The vertex's initial position is
`0x2510 @ object-space position`. The mesh node's own current transform
does not enter.

BlenderMax binds each link node as a bone of the shared Skin armature, with
the bind

    mesh_world @ mesh_offset @ inverse(0x2510) @ link transform without scale

and folds the node's own current scale into the bind, so the bone ignores
it as Physique does. Deformable vertices follow their link rigidly, as an
SMD export assigns them; Physique's spline deformation along the link is not
reproduced. Character Studio Biped parts are imported at a placeholder pose,
so a Biped part that is a Physique link is moved to its saved initialization
transform, and the mesh imports in that pose. Only the topmost Physique of a
stack is imported. A Physique whose vertex count differs from the imported
mesh, typically because of modifiers below it, is skipped with a note.

Validation: 191 Physique modifiers in 180 corpus scenes import without error,
and 170 meshes are bound. 69 of these scenes have exports of the same scene
in Valve's SMD format, which give per-vertex bone names, weights and
positions:

- The decoded links and normalized weights match the SMD on the vertices
  that can be compared. On the largest character, they match on 2,749 of
  2,831 vertices, and the rest differ only by weights below 0.002 that the
  exporter drops.
- The stored rigid offsets place each vertex exactly in its moving link's
  `0x2501` frame.
- The saved link transforms match the SMD skeletons.
- The imported, deformed meshes match the SMD positions to within 0.001
  units, including Biped-driven characters and viewmodels. The exceptions
  are scenes whose SMD was exported at a different pose or position.

## Geometry semantics corroborated through the SDK

An independent SDK-based exporter corroborates several interpretations without
describing the serialized chunk layout:

- Evaluated geometry is converted to a triangular mesh before export.
- Object-space vertices are multiplied by the object's evaluated transform.
- Texture vertices are selected per face corner, not per geometric vertex.
- Face material IDs select submaterials.
- A negative orientation test,
  `dot(cross(row0, row1), row2) < 0`, indicates mirrored winding and requires
  reversing the face order.
- Normals are transformed without translation and renormalized.

These are scene-semantic observations. They should not be used to assign chunk
IDs unless a controlled serialized sample independently confirms the mapping.

## Legacy parameter blocks

Pre-ParamBlock2 objects, including 3ds Max 3 Standard materials and UVW Map
modifiers, reference an `IParamBlock` (class `0x0008`). Its children are:

```text
0x0001  uint32 parameter count
0x0005  uint16 version
0x0002  one container per parameter:
          0x0003  int32 parameter index
          0x0004  empty marker
          0x0100  float value      | one inline value, or none when a
          0x0101  int32 value      | controller animates the parameter
          0x0102  Point3 / colour  |
```

**Confirmed** for float, int, and colour parameters.

### Box

A Box stores its settings only: 0 length (y), 1 width (x), 2 height, 3-5 width,
length and height segments, 6 generate mapping coordinates. An Edit Mesh above
it refers to the vertices and faces MAX generates, so the importer builds them
in the same order:

- Vertices: the grid at the pivot (rows from -y up, x ascending), the grid at
  the height, then the rings between them from the bottom up. A ring starts at
  the (-x, -y) corner and runs counter-clockwise.
- Faces: bottom, top, front (-y), right (+x), back (+y), left (-x). Each quad
  is split into corners 0, 1, 2 and 2, 3, 0.
- Material IDs (0-based) in that face order: 1, 0, 4, 3, 5, 2. Smoothing masks:
  2, 4, 32, 16, 32, 64.
- A negative height puts the second grid below the pivot. The faces run the
  other way round, and the grid at the pivot has ID 0, the other one 1.

**Corroborated** by the counts, faces, smoothing masks and material IDs that
Edit Mesh modifiers saved above boxes in 120 scenes, and by exported meshes:
with this order, the UVs of 104 more objects match MAX's export and none match
worse. Two Edit Poly modifiers whose vertex moves are replayed on a box shift
whole sides and give a symmetric taper. The quads are kept unless an Edit Mesh or
Unwrap UVW in the stack needs the triangles. Smoothing masks and IDs saved for a negative height come from two
objects only.

### ChamferBox and ChamferCyl

Both extended primitives keep their settings in a legacy parameter block and
store no mesh. Every sample in the archive uses the legacy block:

| Index | ChamferBox | ChamferCyl |
|---|---|---|
| 0 | length (y) | radius |
| 1 | width (x) | height |
| 2 | height | fillet |
| 3 | fillet | height segments |
| 4 | length segments | fillet segments |
| 5 | width segments | sides |
| 6 | height segments | cap segments |
| 7 | fillet segments | smooth |
| 8 | smooth | slice on |
| 9 | generate mapping coordinates | slice from |
| 10 | | slice to |
| 11 | | generate mapping coordinates |

The ChamferBox indices 8 and 9 are **Inferred**: the one sample that sets
them stores `1` and `0`, and extended primitives put mapping last. The other
indices are **Confirmed** against copies of the same objects that MAX saved
collapsed to Editable Poly. The importer rebuilds both classes so that
vertices, faces, smoothing groups and texture coordinates match those copies:

- The pivot is the center of the base, and z runs from 0 to the signed
  height. A negative height mirrors the mesh and reverses its winding.
- ChamferBox vertices run: top grid (rows from +y down, x ascending), the
  fillet rings, the side rows, the lower fillet rings, then the bottom grid
  rotated half a turn. Each ring starts at the (-x, +y) corner and runs
  counter-clockwise. The grid borders close the fillets, so the corners are
  triangle fans.
- ChamferCyl vertices run: top center, cap rings outward, top fillet, side
  rows, bottom fillet, bottom cap rings inward, bottom center. Each ring
  starts at angle 0 and runs counter-clockwise.
- Smoothing: ChamferBox puts every face in group 1 and ChamferCyl in group 4.
  A ChamferCyl with one fillet segment puts its caps in 4, its chamfer in 8
  and its sides in 16. Smooth off clears every group. The importer gives a
  one-segment ChamferBox chamfer group 2; no sample confirms it.
- Every face of a collapsed chamfer primitive has material ID 1, so the
  importer assigns no per-side IDs.
- Mapping: the caps and fillets are planar over the full size; the bottom
  of a ChamferBox flips v. The side band of a ChamferBox runs u along the
  ring's chord length divided by the perimeter plus four fillet radii, with
  the seam at u = 1. A ChamferCyl's side band runs u = side / sides. Both run
  v from 1 at the top of the band to 0 at its bottom.
- A fillet larger than half the smallest box dimension, or than the radius
  or half the cylinder's height, is clamped. A zero fillet gives a plain box
  or cylinder because coincident vertices are welded.

## Material classes

Known combined class IDs:

| Class ID | Material family |
|---:|---|
| `0x0000000000000002` | Standard |
| `0x0000000000000006` | Legacy Standard variant |
| `0x0000000000000200` | Multi/Sub-Object |
| `0x62F74B4C7E73161F` | Arnold Standard Surface |
| `0xDEADC0013D6B1CEC` | Physical Material |
| `0x329B106E27190FF4` | Raytrace |
| `0x4A16365470B05735` | Arch material |
| `0x7034695C37BF3F2F` | V-Ray material |
| `0x11731B4B6066686A` | V-Ray 2-Sided |
| `0x0000000046EE536A` | Shellac |
| `0x448931DD70BE6506` | Corona material |
| `0x8425554E65486584` | Corona Layered |
| `0x871517206912AB89` | Corona Physical |
| `0x44CFDE95BEC41C73` | Corona Skin |
| `0xCA41F54622C05DD6` | Corona Hair |
| `0x4FC552D749FF567F` | `BM!` scripted material (Halo 3, Reach) |
| `0x5C7B0E6C05BBE670` | `!Phoenix Material` scripted material (Halo Wars) |

### Scripted materials

A scripted material (MAXScript `plugin material ... extends:`) is saved as
its own class with superclass `0x0C00`. Its first reference is the delegate
material that renders it, usually a Standard material with the maps the
script assigned; the second is the script's ParamBlock2. Any `0x0C00` class
that BlenderMax does not decode, and whose first reference is a material, is
imported as that delegate under the wrapper's name (`0x4000` > `0x4001`, or
a top-level `0x4001`).

The rule does not reach these classes, whose first reference is not a material.
They give no material and no line in the import report (**observed** in local
scenes):

| Class ID | Material | First reference | Materials it holds |
|---:|---|---|---|
| `0x0000000000000255` | Shell Material | ParamBlock2 | References 1 and 2 |
| `0x0000000000000250` | Blend | ParamBlock2 | References 1 and 2 |
| `0x13640AF661DC0CD7` | Composite | ParamBlock2 | Not among its references in the samples |
| `0x6CFF42F72914493D` | Advanced Lighting Override | ParamBlock2 | Reference 1 |

`0x0250` is also the class ID of the Reflect/Refract map; the superclass tells
them apart. mental ray and DirectX 9 Shader materials are not read either.

The Halo Wars `!Phoenix Material` keeps its texture paths as string
parameters of its ParamBlock2 (`0x000A` records of type 8: `uint16` ID,
`uint32` type, four bytes, a `0x40` tag, a `uint32` byte count and the
NUL-ended text). A label string (`diffuse`, `Normal`, `Gloss`, `Opacity`,
`Emissive`, ...) precedes each path; parameter IDs shift between versions.
Diffuse, normal, gloss and opacity paths fill the maps the delegate leaves
empty; across 508 corpus materials the delegate lacks 118 of 389 normal
maps and all 338 gloss maps. An emissive path replaces the delegate's
self-illumination: of 517 materials 139 have one, and 117 delegates have an
opacity image in the self-illumination slot.

### 3ds Max 3 Standard material

**Confirmed.** A Standard material (`0x0002`) whose first reference is a legacy
parameter block uses this layout:

| Reference | Content |
|---:|---|
| 0 | Legacy parameter block: 0 ambient, 1 diffuse, 2 specular, 3 glossiness, 4 specular level, 5 self-illumination, 6 opacity, 7 opacity falloff, 8 filter colour, 9 wire size, 10 IOR, 11-16 dynamics and dimming |
| 1 | Texmaps container (class `0x1200`) |

Texmaps stores keyed references `2 * slot` (amount controller) and
`2 * slot + 1` (map) for slots 0 ambient, 1 diffuse, 2 specular, 3 glossiness,
4 specular level, 5 self-illumination, 6 opacity, 7 filter, 8 bump,
9 reflection, 10 refraction, and 11 displacement. These are the `ID_` constants
of the SDK; slots 3 and 4 are **unverified** in this layout, as no sample uses
them. Materials with a shader
[order their slots differently](#map-slots-of-each-shader). Chunk `0x5003` is a
bitmask of enabled slots; in a 10,619-container sample it matched the populated
slots exactly except for one disabled map. `0x5100`-`0x510B` hold per-slot amounts.
A legacy Bitmap (`0x0240`) stores its path in `0x5010 -> 0x1230`.

**Confirmed** for 3ds Max 3 (ONI, 17 bump slots) through Max 2010+ (Halo,
794 bump slots in 50 scenes): Standard materials with a ParamBlock2 keep the
same Texmaps container. Chunk `0x5100 + slot` is a float amount (1.0 =
100%), saved only when it differs from 1.0; it equalled the static value of
the slot's amount controller (Bezier Float, reference `2 * slot`) in all
811 cases, and its absence matched an amount of 1.0. Bump amounts ranged
0.02-9.99. The `0x5003` mask also applies to these materials: 760 of 794
matched the populated slots and most of the rest were maps switched off.

The bump slot holds a plain Bitmap far more often than a Normal Bump (776 of
794); 729 of those images end in `_bump` and are grayscale height maps. The
importer drives a Bump node with a plain Bitmap and a Normal Map node with a
Normal Bump, scaling either by the slot amount: Normal Map strength =
Normal Bump strength x amount; Bump strength = min(amount, 1) and distance =
max(amount, 1), inverted for a negative amount. How the amount compares with
Blender's Bump distance is unverified (no render ground truth).

### Map slots of each shader

In a Standard material with a ParamBlock2, the meaning of a Texmaps slot depends
on the shader. The order is the table "Map Channels for Standard Material
Shaders" in Autodesk's MAXScript help, counted from 0:

| Map | Blinn, Phong, Metal | Oren-Nayar-Blinn, Translucent | Anisotropic | Strauss |
|---|---:|---:|---:|---:|
| Diffuse | 1 | 1 | 1 | 0 |
| Specular color | 2 | 2 | 2 | |
| Specular level | 3 | 4 | 4 | |
| Glossiness | 4 | 3 | 5 | 1 |
| Metalness | | | | 2 |
| Self-illumination | 5 | 5 | 8 | |
| Opacity | 6 | 6 | 9 | 3 |
| Bump | 8 | 10 | 11 | 5 |

**Confirmed** by file names: with Blinn, Phong and Metal, 283 images in slot 3
differ from the diffuse image, 216 of them have "spec" in their name and none
"gloss". Strauss materials keep `_bump` images in slot 5, and Anisotropic ones
`_glow` in slot 8 and `_bump` in slot 11. The help also has a Multi-Layer order,
which BlenderMax does not use, because no sample was available.

The property list on the same help page names `maps[3]` as glossiness and
`maps[4]` as specular level. That is the order of Translucent, not of Blinn.

### Number output of a Bitmap

A slot that takes a number, such as the specular level, reads one channel of a
Bitmap. The ParamBlock2 of the Bitmap tells which one:

| Parameter | Values |
|---:|---|
| 9 mono channel output | 0 RGB intensity, 1 alpha |
| 10 RGB channel output | 0 RGB, 1 alpha as gray |
| 11 alpha source | 0 image alpha, 1 RGB intensity, 2 none (opaque) |

The values are those of the documented properties. The parameter IDs are
**observed**: 792 of 1,058 specular level Bitmaps output their alpha, mostly that
of the diffuse image. Of 471 opacity maps in use, at least 182 are the diffuse image
again: 133 of them output the alpha and 49 the brightness. With an alpha source
of none the alpha is 1 everywhere.

A Bitmap of the 3ds Max 3 layout has no ParamBlock2, and where it keeps this
setting is **unknown**.

### Self-illumination

A **Standard** material keeps a switch, an amount and a color. With the switch on,
3ds Max uses the color and ignores the amount. With it off, the material shines
in its diffuse color, map included, by the amount, and a leftover color is
ignored: 521 of 51,714 materials have one. The parameter IDs depend on the shader:

| Shader | Class ID | Use color | Amount | Color | Status |
|---|---|---:|---:|---:|---|
| Phong, Blinn, Metal | `0x37`, `0x38`, `0x39` | 6 | 7 | 8 | **Confirmed** on 51,636 materials: types, defaults and the documented properties agree |
| Oren-Nayar-Blinn | `0x2857F421` | 13 | 4 | 3 | **Confirmed** by the parameter enum in the SDK's `shaders.h` |
| Anisotropic | `0x2857F460` | 14 | 6 | 3 | **Confirmed** by the same header |
| Translucent | `0x2857F480` | 13 | 4 | 3 | **Observed**; the switch is off in every sample |
| Multi-Layer | | | | | **Unknown**; no sample |

Parameter 8 is the diffuse level in Oren-Nayar-Blinn, the anisotropy in
Anisotropic and a gray color in Translucent, so reading Blinn's IDs there gives
a wrong glow. The older layout has only an amount, in
[parameter 5](#3ds-max-3-standard-material).

A map in the [self-illumination slot](#map-slots-of-each-shader) replaces the
color or, with the switch off, the amount. **Confirmed** by the sample `Illum()`
function of the SDK's `BaseShader`: with the switch off it reads one number from
the channel, and with it on it adds the channel's color. Of 65 such maps in use, 62
have the switch off, all output the RGB intensity and all have an amount of 100%.

The other materials:

| Material | Parameters | Status |
|---|---|---|
| Physical | 50 weight, 51 color (fRGBA), 52 luminance in cd/m², 54 temperature in K; maps in references 16 (weight) and 17 (color), switched by 166 and 167 | **Confirmed** on 162 materials: the defaults 0, white, 1500 and 6500 are those of the documented properties. Parameter 31 is the transparency color |
| Raytrace | Legacy block: 7 color, 8 amount, 9 use color (value chunk `0x0104`) | **Observed**; the defaults agree, but all 64 samples are black |
| VRayMtl | First ParamBlock2: `0x51` color, `0x52` GI, `0x53` multiplier; map in reference 24 | **Observed**; the types and the order match the material's settings, but all 62 samples are black. The map is **unverified**; no sample has one |
| Arnold Standard Surface | Sockets `emission` and `emission_color` | **Unverified**; no sample |
| CoronaMtl | Child 8 of the first block: color. The level is **unknown** | **Unverified**; no sample |

Parameters 150 to 170 of a Physical material switch its maps in references 0 to 20
on, and 180 to 183 those in 21 (bump), 22 (coat bump), 23 (displacement) and 24
(cutout). **Observed** on 177 materials: they are 0 or 1, and their numbers fit the
21 generic and 4 special maps in the order of the documented properties. The
amounts 230 to 232 of bump, coat bump and displacement follow the same order.
**Unverified**: that a map replaces its value and does not multiply it. No sample
has a metalness or emission map, or an image in the roughness slot.

BlenderMax divides the Physical luminance by 1500, the default Physical Scale of
3ds Max's exposure controls, which is the luminance of 100% self-illumination.
The result has not been compared with a 3ds Max render.

### Glossiness, roughness and metalness

The glossiness of a **Standard** material is a fraction (0.25 is 25 in the
interface) in the ParamBlock2 of its shader. As for self-illumination, the ID
depends on the shader:

| Shader | Glossiness | Specular level | Other | Status |
|---|---:|---:|---|---|
| Phong, Blinn, Metal | 10 | 9 | 11 soften | **Confirmed**: across 12,615 used materials parameter 10 has 53 different values, and parameter 11 is the default 0.1 in 12,321 |
| Oren-Nayar-Blinn | 5 | 6 | 7 soften, 8 diffuse level | **Confirmed** by the parameter enum in the SDK's `shaders.h` |
| Anisotropic | 7 | 5 | 4 diffuse level, 8 anisotropy | **Confirmed** by the same header |
| Strauss (`0x2857F450`) | 1 | | 0 color, 2 metalness | **Confirmed** by the same header |
| Translucent | 5 | 6 | 7 diffuse level | **Observed** |
| Multi-Layer | | | | **Unknown**; no sample |

The specular level is a fraction too, but can exceed 1 (100%). It is 0, the
default, in 9,186 of 12,643 used Phong, Blinn and Metal materials and above 1 in
20. BlenderMax limits it to 0-1 and uses it as Specular, for this layout and the
older one, where it is [parameter 4](#3ds-max-3-standard-material). The strength
has not been compared with a 3ds Max render.

An enabled map in the [slot](#map-slots-of-each-shader) of the specular level or
the glossiness replaces the value by the amount of the slot. Of 15,176 used Phong,
Blinn and Metal materials, 1,060 have a level map and 37 a glossiness map.

Parameters 2 and 5 of the extended block in reference 4 of the material are the
filter color and the opacity falloff, not a specular level or a metalness.

A parameter without a value is driven by a controller. **Observed** on 37
materials: the references of the ParamBlock2 are the controllers of these
parameters in record order, a Bezier Color for each color and a Bezier Float for
each number. BlenderMax does not read them.

The other materials:

| Material | Parameters | Status |
|---|---|---|
| Physical | 3 reflectivity, 4 roughness, 5 "roughness is glossiness" switch, 6 metalness, 30 transparency; maps in references 2 (reflectivity), 4 (roughness), 5 (metalness), 9 (transparency) and 24 (cutout) | **Confirmed** on 162 materials: 31 have a metalness of 1, 5 a transparency of 1 and 8 the switch on. The types and the order are those of the documented properties |
| Raytrace | Legacy block: 14 specular color, 15 specular level, 16 glossiness, 17 soften | **Observed** on 64 materials |
| Arnold Standard Surface | Sockets `specular_roughness` and `metalness`; `diffuse_roughness` is the roughness of the diffuse part | **Unverified**; no sample |

The ParamBlock2 in reference 5 of a Raytrace material holds its antialiasing, not
its surface.

### Texmap wrappers and Checker

**Confirmed** on 174 Halo scenes (1,172 RGB Tint, 68 Normal Bump, 403
Checker texmaps). Standard material slots hold these through the Texmaps
container: RGB Tint almost always in diffuse (slot reference 3), Normal
Bump always in bump (17), Checker mostly in diffuse.

| Class ID | Texmap | References | ParamBlock2 parameters |
|---|---|---|---|
| `0x0224` | RGB Tint | 0 ParamBlock2, 1 map | 0-2: red, green, blue output colors; 3: map; 4: map on |
| `0x63F6A014243E22C6` | Normal Bump | 0 ParamBlock2, 1 normal map, 2 bump map | 0: normal strength; 1: bump strength; 2-3: maps; 4-5: maps on; 6: method (0 tangent); 7-9: flip red, flip green, swap red/green |
| `0x0200` | Checker | 0 Placement, 1 ParamBlock2, 2-3 sub-maps | 0: soften; 1-2: colors; 3-4: maps; 5-6: maps on |

RGB Tint's output is `r * red + g * green + b * blue`. Every observed tint
was diagonal; 148 were all black (unanimated, on marker and collision
materials). In ParamBlock2 records, a color value is the record's final 12
bytes (`0x000A` records have an 11-byte header, `0x000E` a 15-byte one).

The next three come from two scenes with V-Ray, one of 2017 and one of 3ds Max 2026.
Both hold Color Correction and VRayBitmap maps, and the newer one a Mix:

| Class ID | Texmap | References | ParamBlock2 parameters | Status |
|---|---|---|---|---|
| `0x0230` | Mix | 0 ParamBlock2, 1-2 maps, 3 mask, 4 Output | 0: amount; 1-2: lower and upper limit of the curve; 3: curve on; 4-5: colors; 6-8: maps and mask; 9-11: maps and mask on; 12: output | **Corroborated**: the types, and the defaults of 1, 2 and 3, are those of the documented properties |
| `0x02D0` | Color Correction | 0 ParamBlock2, 1 map | 0: color; 1: map; 2: rewire mode; 3-6: channels; 7: hue; 8: saturation; 9-10: tint and its strength; 11: lightness mode; 12-13: brightness and contrast; 14-17: exposure mode and channels on; 18-21: gain; 22-25: gamma; 26-29: pivot; 30-33: lift; 34: printer lights | **Corroborated**: untouched settings have the documented defaults. Which of 12 and 13 is the brightness is **unknown** |
| `0x02C1017D6769144B` | VRayBitmap, called VRayHDRI before V-Ray 5 | 0, 1, 3, 5 ParamBlock2; 2 Placement; 4 Output | Block 0: 0 file; 1 and 9 multipliers; 2 mapping type; 3-6 rotations and flips; 8 gamma; 16 crop on; 17 crop or place; 18-21 crop U, V, width, height | **Inferred** from the types and the order of the documented settings. All samples have mapping type 4, the fifth in the list, "3ds Max standard" |

A Mix shows side 1 at an amount of 0 and side 2 at 1. A map replaces the color of
its side, and the mask the amount. With one image, the base color becomes the image
and a mix node with the color of the other side.

A VRayBitmap uses its Placement only with the "3ds Max standard" mapping. Its file
is an asset GUID in block 0, at `0x000F` > `0x0002`; the record of parameter 0
(`0x200E`, type 9) then ends with -2 in place of a length.

Checker shares class ID `0x0200` with the Multi/Sub-Object material; its
superclass is `0x0C10` (texmap) instead of `0x0C00`. Its Placement (StdUVGen
`0x0100`) holds a legacy parameter block whose indices 0-1 are the U/V
offset and 2-3 the U/V tiling. 3ds Max shows 2 x 2 checker squares per
tiling unit. Which color sits on the square at the UV origin is not yet
confirmed; the importer places color 1 there.

### Bitmap placement (StdUVGen)

**Observed** on a 260-scene sample (13,408 placements: 13,162 on
Bitmaps, the rest on Checker, Gradient and Tiles). A Bitmap's reference 0 is
its Placement, class `0x0100` with superclass `0x0C20`, whose only reference
is a legacy parameter block in every version sampled (Max 3 to 2015).

| Index | 13-parameter layout | 11-parameter layout (oldest files) |
|---:|---|---|
| 0-1 | U/V offset | U/V offset |
| 2-3 | U/V tiling | U/V tiling |
| 4 | U angle | W angle |
| 5 | V angle | blur |
| 6 | W angle | noise amount |
| 7-12 | blur, noise amount, size, levels, phase, blur offset | (7-10) noise size, levels, phase, blur offset |

Angles are radians. The placement's own chunks:

| Chunk | Content |
|---|---|
| `0x9002` | Flags: `0x1` U tile, `0x2` V tile, `0x4` U mirror, `0x8` V mirror; `0x08000000` "Use Real-World Scale" (see below); high bits `0x10000000` and `0x40000000` unknown |
| `0x9003` | UV axis: 0 UV in every sample |
| `0x9004` | Map channel in files without `0x900B`; the 11-parameter layout stores 0 or 1 for UVW 1 or UVW 2 |
| `0x9005` | Mapping source: 0 explicit map channel (98%); 1 on about 230 placements |
| `0x9009` | 4, or 1 alongside mapping source 1; meaning unknown |
| `0x900B` | Map channel (Max 5 and later): 1, sometimes 2 or 4 |

3ds Max maps a texture coordinate as `S (R (uv - c) - offset) + c`, with
`c` the map center (0.5, 0.5), `R` the W rotation and `S` the tiling. Artists
often pair tiling `t` with offset `-(1 - 1/t) / 2`, which keeps the tiles on
the UV origin. BlenderMax doubles the tiling on a mirrored axis, so a
mirrored map shows itself and its mirror image per tiling unit; that and
the direction of W rotation have not been checked against 3ds Max renders.
A placement with a mapping source other than 0 is left on map channel 1.

With `0x08000000` set, the tiling is one over the size of the image in scene units.
**Observed** on a floor of 5900 x 3200 mm: its texture coordinates span as many
units, and a tiling of 1/3000 and 1/4000 shows the image about twice. BlenderMax maps
it like any other tiling. Whether 3ds Max keeps the map center there is **unknown**,
so the image may be shifted.

### Maps of a V-Ray material

A VRayMtl keeps map *i* in reference 7 + *i*. The ParamBlock2 in reference 4 holds
the maps in parameters `0x64` + *i*, a switch for each in `0x96` + *i* and an amount
in percent in `0xC8` + *i*:

| Map | Reference | Map | Reference |
|---|---:|---|---:|
| Diffuse | 7 | Translucency | 15 |
| Reflection | 8 | Refraction IOR | 16 |
| Refraction | 9 | Highlight glossiness | 17 |
| Bump | 10 | Reflection IOR | 18 |
| Reflection glossiness | 11 | Opacity | 19 |
| Refraction glossiness | 12 | Roughness | 20 |
| Displacement | 13 | Anisotropy, its rotation | 21, 22 |
| Environment | 14 | Fog color, self-illumination | 23, 24 |

**Corroborated**: the parameters, switches and amounts are **observed** on 43
materials of the same two scenes, and the order is the one in which V-Ray lists the
map properties of the material. It fits the block in two places: only the fourth
amount has the bump default of 30, and only the eighth map, the environment, has no
amount. In the older scene 10 of 13 materials have a Falloff in reference 18, a
common way to give a metal its reflection curve. The names from reference 21 on are
**inferred**, and those after 24, which the older scene does not have, are
**unknown**.

An amount below 100 leaves the rest to the value of the material, as in a Standard
material. That has not been checked for V-Ray. The bump map can be a VRayBitmap or a
Bitmap itself, which is then a height map.

### Renderer materials

Property-block layouts for renderer materials are only partially understood.
The importer extracts a common approximation: base color, specular color,
roughness/shininess, metallic, opacity, emission, refraction/IOR, and selected
texture paths. RGB Tint, Normal Bump, Mix, Color Correction, Checker, bump amounts
and bitmap placement are read for Standard and V-Ray materials only. The resulting
Principled BSDF is not evidence of exact renderer semantics.

## Multi/Sub-Object materials

The parent material's `0x4002` child can contain the submaterial count as a
little-endian `uint32`. References may begin with a parameter block whose class
ID is `0x82`, followed by submaterial references.

Sparse material-ID tables have been observed in parameter chunks `0x000A` and
`0x000E`:

```text
variant  header bytes before count
0x000A   11
0x000E   15
```

At byte zero, the first two `uint16` values include a parameter type. Type
`0x0801` identifies the table handled by BlenderMax. At the variant-specific
header offset:

```text
uint32 stored_count
repeat stored_count times:
    uint8  unknown
    int32  one_based_material_id
```

The importer subtracts one from each positive ID and preserves holes by
creating placeholder slots when needed. Face material IDs are then remapped
through this sparse table rather than assumed to equal the Blender slot index.

Without a sparse table, IDs are dense and face IDs beyond the submaterial
count wrap around: ID `n` uses submaterial `n mod count`.

## Texture paths

Texture paths can be inline strings, linked metadata, or properties reachable
through reference graphs. The importer has observed:

- Inline path strings in `0x1230`.
- Linked metadata under `0x1260`, holding a 16-byte asset GUID in files with
  an asset table and a legacy integer index in older ones.
- Renderer property graphs containing a UTF-16 property named `filename`.

From 3ds Max 2010 on, the `FileAssetMetaData2` or `FileAssetMetaData3` stream
maps asset GUIDs to paths. Each record is the GUID followed by two (version
2) or three (version 3) UTF-16 strings, each a `uint32` character count, the
characters, and a NUL. The second string is the stored path; version 3 adds a
resolved path, used when the stored path is missing.

A path containing `<UDIM>` names a UDIM tile set. The resolver finds the set
through tile 1001, or the lowest tile present, and Blender loads it as a tiled
image.

Absolute source paths usually refer to another machine. The trailing
directories are often still meaningful, because source depots tend to move as
a whole: the resolver tries the stored path's directory tails under each
ancestor of the opened scene, longest tail first, before falling back to
basename searches.

## Coincident faces and faces with holes

Scenes may contain coincident faces with opposite winding, typically to make
walls double-sided. Blender's `Mesh.validate()` deletes such duplicates, which
also breaks the alignment of per-face smoothing, material, and UV arrays. The
importer instead removes only faces with out-of-range vertex indices or fewer
than three distinct vertices, filters the per-face arrays with the same mask,
and keeps coincident faces.

Editable Poly stores a face with holes as one polygon whose boundary runs along
a bridge edge from the outer boundary to each hole, around the hole, and back
along the same edge (a keyhole polygon). Its vertex list repeats the bridge
vertices, which a Blender polygon cannot do; dropping such faces leaves gaps
in plates with cut-out logos, projector fronts, and countertops with sink
holes. The importer replaces such a face with triangles cut along its saved
diagonals (`0x011A` `extra_bits`). Each triangle keeps the face's
material ID and smoothing mask and takes the map-channel corners of the face
corners it uses. When the diagonals are missing or do not triangulate the
polygon, the opposite bridge edges are removed to recover the outer boundary
and the holes, which are filled in the polygon's plane.

Such a polygon often has corners on a straight edge, and its saved
triangulation can cut off a triangle of three of them. These triangles
(height under 1e-5 of their longest edge) are left out: their area is float
noise and their normal can point anywhere. 3ds Max gives a zero-area face no
normal, but Blender weights each face by its corner angle, nearly 180 degrees
here, so a kept sliver flipped the smooth normals of the flat face around it
and showed as dark streaks (a scene of photo frames: 17 slivers, corner normals
tilted up to 180 degrees).

A triangulated face no longer lines up one to one with the MAX face list, so
Edit Poly operations that select faces, Unwrap UVW and Edit Mesh are not
applied to such a mesh, Symmetry treats its face order as unknown, and saved
normals are not mapped onto those triangles. In seven production scenes
(kitchens, electronics and a ship) 191 such faces were recovered, all with saved
diagonals; for each, the triangles' area matches the outer boundary's minus
the holes' to within 1%.

## Known gaps

These are the parts of the format that still need research or a decoder. For the
same question from a user's point of view, including animation, materials and
losses that are not reported, see [what is and is not imported](coverage.md).

- Skin envelopes, Skin bones that are not scene nodes, and more than one Skin
  in a stack.
- Character Studio Physique's spline deformation of deformable vertices,
  Physique above modifiers that change the vertex count, and Biped animation.
- Edit Normals above modifiers that change the topology.
- Tube, Capsule, and ChamferCyl slices, and MAX's own Text glyph layout.
- ChamferBox smoothing with one fillet segment, and the real-world map size
  option of the chamfer primitives.
- Segments, slices and mapping of Sphere, Cylinder, Cone, Torus and Plane, and
  Sphere's Hemisphere and Base To Pivot; spheres import whole and centered.
- Smoothing groups outside the confirmed Editable Mesh `0x0912` and Editable
  Poly `0x011A` variants.
- N-gon boundary and hidden-edge semantics in every Editable Poly version.
- More than one unnumbered `0x2394` channel group in one Editable Mesh.
- Edit Mesh vertex/face creation, map-channel edits and per-face material IDs
  in the 3ds Max 3 `0x2765` delta; MeshDelta map edits of incoming faces, and
  Edit Mesh on primitives other than Box or (beyond MeshDelta vertex moves) on
  Editable Poly bases.
- Normal and Smooth above a face selection, XForm and Mirror above any
  sub-object selection, and the selections of Edit Poly and of Mesh Select's
  edge and face levels.
- Unwrap UVW faces with more than three corners, and Unwrap UVW data on stacks
  whose face list changes below the Unwrap without being evaluated.
- Mirror across two axes; Edit Poly modeling operations other than vertex
  moves, deletions, flips, connects, material IDs and smoothing groups; XForm
  with a moved center.
- Lathe, Extrude and Bevel mapping coordinates, shape material IDs, Bevel's
  curved sides and keep-lines-from-crossing, and MAX's exact patch
  tessellation; Sweep sections other than an unrotated built-in Bar or
  Cylinder; other shape modifiers (Edit Spline without a Lathe, Extrude, Bevel,
  Sweep, Shell, Edit Poly or UVW Map above it, Cap Holes, mesh modifiers other
  than Shell, Edit Poly and UVW Map that convert a shape), and the swept mesh a
  shape with Enable In Viewport hands to its modifiers.
- Skin, Physique or Morpher on an XRef source object.
- Animated material values, the Multi-Layer shader, where a 3ds Max 3 Bitmap or a
  VRayBitmap keeps the channel it gives a number slot, the V-Ray maps after
  reference 24, and the level of Corona's self-illumination.
- Exact renderer-material parity, and the material classes without a decoder
  listed under [Scripted materials](#scripted-materials).
- Procedural textures other than Checker, Bitmap U/V angles and
  environment or planar Bitmap mapping, and renderer plug-in objects.
- Boolean evaluation (every operand is imported whole) and robust Boolean
  operand/reference variants.
