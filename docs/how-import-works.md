# How BlenderMax imports a `.max` file

This page follows one file from **File > Import** to the finished Blender
scene: which files are read, what happens in which order, and where the code
for each step lives. For what is left out, see
[what is and is not imported](coverage.md). For byte layouts, see
[file structure](file-structure.md), [scene data](scene-data.md) and
[animation](animation.md).

## In short

A `.max` file is not an exchange format like FBX. It is 3ds Max's own saved
state: a graph of objects, each written by the plug-in class that owns it, in
whatever layout that class uses. Modifiers and primitives are mostly saved as
settings, not as the mesh they produce.

BlenderMax reads the file directly, without 3ds Max, its SDK or an export step.
It has to do two jobs:

1. **Decode** the classes it knows from their saved bytes.
2. **Recompute** what 3ds Max would have built from them: primitives, modifier
   stacks, controller curves.

Anything it recognizes but cannot reproduce is listed in the **MAX Import
Report**. The file itself is never changed, and BlenderMax cannot write `.max`
files.

## Which files it reads

BlenderMax reads native scenes with the `.max` extension. Other 3ds Max formats
(`.3ds`, `.chr`, `.mat` material libraries, `.fbx`) are not supported.

A native scene is an OLE compound file, the container that old Office documents
also use. It holds named streams, much like files in a folder:

| Stream | Used for | If it is missing |
|---|---|---|
| `ClassDirectory3`, `ClassDirectory2` or `ClassDirectory` | Which 3ds Max class each object in the scene belongs to | The import fails |
| `Scene` | Every node, mesh, modifier, material and controller | The import fails: "MAX file has no Scene stream" |
| `Config` | Frame rate, active frame range, current time | The import continues with the chosen frame rate, with a note. Animated nodes can be slightly off, because the time their pose was saved at is unknown |
| `DllDirectory` | Names of the plug-ins that own the classes | The import continues, with a note |
| `FileAssetMetaData2` or `FileAssetMetaData3` | Texture and XRef paths (3ds Max 2010 and later) | Paths come from the objects themselves |

### Differences between 3ds Max releases

BlenderMax does not ask which release saved a file. It looks at what is there
and picks the matching decoder, so one file can mix old and new layouts.

| Saved by | What differs | Handled |
|---|---|---|
| Before 3ds Max 3 | Class table in `ClassDirectory` or `ClassDirectory2`; no version string | Yes |
| 3 | `ClassDirectory3` from here on; one mapping channel per mesh; parameters in legacy blocks; Edit Mesh saves its result as a delta | Yes |
| 4 to 7 | Bone objects, layers (from 5), more mapping channels, XYZ controllers | Yes |
| 8 to 2009 | Numbered mapping channels; nested XRef records; scenes may be gzip-compressed | Yes |
| 2010 and later | Texture and XRef paths moved to an asset table and are referenced by GUID | Yes |

The scenes used for testing go from before 3ds Max 3 to 3ds Max 2019. Most were
saved by 3ds Max 3 to 2011, few by anything newer, and none by a release after
2019. Newer files may well import, but that is untested.

## The import, step by step

### 1. Start

The operator hands its options to `load()` in
[`source/import_max.py`](../source/import_max.py). With several files selected,
each is imported on its own: everything remembered about one file is cleared
before the next, and a file that fails does not stop the others. With
**Collection** on, each file gets a new collection named after it.

### 2. Open the container

`ImportMaxFile` checks the OLE signature, reads the allocation tables and the
directory, and can then return any stream by name. A file with another
signature, such as a renamed or zero-filled one, is refused with "not an
Autodesk 3ds Max OLE scene".

### 3. Read the chunks

Each stream is a tree of chunks: a type number, a size, and either data or more
chunks. `ChunkReader` turns the stream into that tree, unpacking it first when
it is gzip-compressed. A few chunk types are decoded right away as text, integers
or floats; everything else stays as bytes until a decoder asks for it.

A chunk whose size cannot be right, as in a zero-filled part of a damaged file,
ends the sequence it is in. The chunks before it are kept, and the report says
how many bytes were skipped.

### 4. Identify the classes

In the `Scene` stream a chunk's type is only an index into this file's own class
table. `get_guid()` and `get_super_id()` look up the real 3ds Max class ID and
its superclass (geometry, light, material, modifier and so on). All later
decisions use those IDs, never the index.

Objects point to each other by their position in the `Scene` stream, through
reference chunks (`get_references()`, `get_reference()`).

### 5. Walk the nodes

`make_scene()` goes through every scene node in file order. A node has four
references that matter here:

| Reference | Gives |
|---:|---|
| 0 | Transform controller |
| 1 | Object: a mesh, primitive, light, or a modifier stack on top of one |
| 3 | Material |
| 6 | Layer |

For each node, `create_object()`:

1. remembers its parent and its local transform. An IK joint uses the pose saved
   in its IK controller, and a node with a Link Constraint gets its link target
   as its parent;
2. reads the object offset (the difference between the pivot and the geometry);
3. reuses an existing Blender mesh when another node has the same object,
   material and offset, which is how MAX instances stay linked;
4. builds the object otherwise.

If one node raises an error, the error goes to the report and the next node is
imported.

### 6. Build the object

`create_mesh()` chooses a decoder by class ID:

| 3ds Max object | How it is read | Blender result |
|---|---|---|
| Editable Mesh, Editable Poly, PolyMesh | Saved vertices, faces, mapping channels, material IDs, smoothing groups | Mesh |
| Box, ChamferBox, ChamferCyl | Rebuilt from settings in 3ds Max's own vertex and face order | Mesh |
| GeoSphere, Capsule, Tube | Rebuilt from settings, with 3ds Max's segments | Mesh |
| Sphere, Cylinder, Cone, Torus, Plane | Blender's primitive of the same size | Mesh |
| Boolean | Each operand on its own | Meshes |
| Another geometry class with a standard mesh saved in it | That saved mesh | Mesh |
| Another geometry class | Name and transform only | Empty with a `max_class` property |
| Line, Circle, Rectangle and other shapes | Saved knots, or rebuilt from settings | Curve, or a mesh when Enable In Renderer is on or a modifier needs one |
| Text, TextPlus | String, size and font name | Text object |
| Camera, light | Settings | Camera, light |
| Dummy, Point, bone, Biped part, target | Name and transform | Empty |
| XRef object | The source scene is found, read, and its object built from there | Same as the source object |

### 7. Evaluate the modifier stack

An object with modifiers is saved as a wrapper that lists them from the top of
the stack down, with the base object last. `create_shell()` builds the base, and
`evaluate_stack()` then works upwards from the lowest modifier. Each modifier
takes one of four routes:

- **Baked.** Edit Mesh, Edit Poly, UVW Map, Unwrap UVW, XForm, Material, Normal,
  Smooth, Mirror and Symmetry change the mesh data. Lathe, Extrude, Bevel and
  Sweep turn a shape into a mesh. A Shell, Edit Poly or UVW Map directly on a
  closed shape works on the filled shape.
- **Live.** TurboSmooth and MeshSmooth become a Subdivision Surface modifier and
  Shell a Solidify modifier, so the base mesh stays editable. A Symmetry above
  one of them becomes a Mirror modifier. Use NURMS Subdivision in an Editable
  Poly becomes a Subdivision Surface modifier too.
- **Handled later.** Skin, Physique, Morpher and Edit Normals are read once the
  mesh is finished.
- **Not applied.** The modifier is named in the report.

The rule behind this is that a wrong mesh is worse than an unmodified one:

- Many modifiers refer to vertices and faces by number. They are applied only
  while the mesh still has the numbering 3ds Max had at that point, and only
  when the element counts they saved match.
- After the first modifier that cannot be reproduced, the modifiers above it
  that depend on the geometry are not applied either. Unwrap UVW is still
  applied when its faces match the mesh.
- After a live modifier, only more live modifiers and Symmetry can follow.
- A face selection limits the UVW Map, Unwrap UVW and Material modifiers above
  it, as in 3ds Max.

### 8. Finish the mesh

- Faces with invalid vertex numbers or without three different corners are
  dropped, together with their material IDs, smoothing groups and mapping.
  Double-sided walls made of two opposite faces are kept.
- Mapping channel 1 becomes `UVMap`, channel *n* `UVMap_n`, and vertex color
  `Color`.
- Smoothing groups become smooth faces and sharp edges. The original values stay
  in the `max_smoothing_group` face attribute.
- The object offset is applied to the mesh data, and saved normals are set as
  custom split normals.

### 9. Build the materials

`adjust_material()` reduces every material class it knows to the same small set
of values, and `build_material()` sets up a Principled BSDF from them:

| Read from the MAX material | Principled BSDF input |
|---|---|
| Diffuse or base color, and its map | Base Color |
| Roughness, or one minus the glossiness, and its map | Roughness |
| Specular level and its map, or reflectivity | Specular |
| Specular color, and its map (renderer materials) or the gloss map of a Phoenix material | Specular Tint |
| Opacity, and its map | Alpha |
| Metalness, and its map | Metallic |
| Transparency of a Physical material | Transmission |
| Index of refraction | IOR |
| Self-illumination color and its map, or amount of the diffuse color and its map | Emission Color and Emission Strength |
| Normal map, or bump map | Normal, through a Normal Map or Bump node |

A map of a number, such as the opacity, gives the alpha or the brightness of its
image, as its Bitmap is set. In a Standard material the amount of the map mixes it
with the value, through a Math node, or a Mix node for a self-illumination color.
Maps that are switched off in a Standard or Physical material are left out.

A Multi/Sub-Object material becomes one slot per sub-material. Material names get
the name of their base-color image added, and equal materials are shared between
the objects of one import. Materials already in the `.blend` file are never
changed. A Phoenix material that brings a gloss map to a standard material
without a highlight gets the default Specular, or the map would not show. Its
emissive image replaces the self-illumination of that material.

`TextureResolver` in [`source/max_materials.py`](../source/max_materials.py)
looks for each image in this order and takes the first match:

1. in the **Texture Directory**, if one is set (and its subfolders with **Image
   Search** on);
2. by file name beside the `.max` file, if **Check Import Folder First** is on;
3. at the stored path;
4. at the stored path's last folders under any parent folder of the scene, for
   project trees that moved;
5. in the Texture Directory, the scene's folder and, with **Image Search** on, in
   `materialsrc`, `materials`, `textures` and `maps` folders beside any parent
   folder;
6. by file name anywhere below those folders, with **Image Search** on.

A file used for color and for a value, such as a base color image that is also a
specular level map, becomes two images in Blender, because the color space belongs
to the image. Reading only the alpha needs no second one, and neither does a
self-illumination map, whose brightness is read as a color.

XRef source scenes are found the same way.

### 10. Put the scene together

Once every node has its object, `make_scene()`:

1. moves the objects into collections named after their layers;
2. marks group heads, and hides what was hidden in 3ds Max;
3. sets parents and transforms. **Scale**, **Forward** and **Up** are applied
   once, to the top of each hierarchy. The children of a node that has no Blender
   object keep their place;
4. points cameras and lights that have a Look At target at it, with a Track To
   constraint;
5. sets the camera lens and clipping, which need the final scale;
6. adds Morpher channels as shape keys;
7. builds one armature named `MAX Skin` for all Skin and Physique modifiers of
   the file. Its bones follow the imported node objects through Child Of
   constraints, so animation stays on those objects;
8. adds animation.

### 11. Add the animation

[`source/max_animation.py`](../source/max_animation.py) reads the position,
rotation and scale keys of each node, evaluates the curves the way 3ds Max does,
and writes one Action per file, named `<file name>|MAX`, with a slot for each
animated object. **Bake Every Frame** writes one key per frame; **Source Keys**
writes only the original key times, with straight lines between them.

The scene's frame rate and frame range are set from the file. With **Transform
Animation** off, none of this happens and the scene timing is left alone.

### 12. Report

Every note made along the way goes to the console and to a text datablock named
**MAX Import Report**, one block per file, in the order things were read. Open it
in Blender's Text Editor. Each line starts with a category, then names the node
if there is one:

```text
scene.max
X:\project\scene.max
  [Modifier] Column01: not applied: 'Bend'
  [Texture] not found: X:\project\maps\stone.tga
  [XRef] Door02: source scene not found: X:\project\doors.max
```

Not every loss is noted. [Losses the report does not
mention](coverage.md#losses-the-report-does-not-mention) lists the known ones.

## Names and properties the import creates

These are useful in scripts, or to find imported data again:

| Name | On | Meaning |
|---|---|---|
| `UVMap`, `UVMap_n` | UV map | Mapping channel 1, channel *n* |
| `UVMap_n_W` | Corner attribute | The channel's W coordinate, when used |
| `Color`, `Illumination` | Color attribute | Vertex color, vertex illumination |
| `max_vertex_alpha` | Corner attribute | Vertex alpha |
| `max_smoothing_group` | Face attribute | Smoothing-group bits |
| `max_class` | Empty | Class name of an object that could not be read |
| `max_group_head` | Empty | Head of a MAX group |
| `max_bone` | Empty | A 3ds Max bone |
| `max_font` | Text data | Font name |
| `max_multiplier`, `max_light_off` | Light data | Standard light intensity, and whether it was off |
| `max_intensity`, `max_intensity_unit`, `max_intensity_at_distance`, `max_flux_lumens`, `max_temperature_kelvin` | Light data | Photometric values |
| `MAX TurboSmooth`, `MAX MeshSmooth`, `MAX NURMS`, `MAX Shell`, `MAX Symmetry` | Modifier | The live modifiers |
| `MAX Skin`, `MAX Physique` | Armature modifier | Deformation by the `MAX Skin` armature |
| `source_file`, `source_fps` | Action | Path and frame rate the action came from |
| `BlenderMax Missing Material n` | Material | Empty or unreadable sub-material *n* |

## When something goes wrong

| Problem | What happens |
|---|---|
| Not an OLE file, or no readable `Scene` stream | That file fails; other selected files are still imported |
| Damaged or zero-filled data in a stream | The rest of the damaged chunk or stream is skipped and the loss is reported; everything else is imported |
| One node raises an error | The node is left out and reported; the rest is imported |
| A modifier raises an error | The object keeps the mesh the modifiers below it made |
| Damaged Editable Poly face list | The faces before the damage are kept, and the loss is reported |
| Unknown object class | An empty for geometry, nothing for other kinds |
| Missing texture | The material is built without that image, and the path is reported |
| Every selected file fails | The operator reports an error and is cancelled |

## Where the code lives

| Module | Contains |
|---|---|
| [`source/__init__.py`](../source/__init__.py) | Operator, options, preference, drag and drop, reloading of the other modules |
| [`source/import_max.py`](../source/import_max.py) | Container, chunks, classes, nodes, meshes, stack evaluation, materials, XRefs, scene assembly |
| [`source/max_animation.py`](../source/max_animation.py) | Controllers, key layouts, curve evaluation, Actions |
| [`source/max_editpoly.py`](../source/max_editpoly.py) | Replay of an Edit Poly modifier's saved operations |
| [`source/max_materials.py`](../source/max_materials.py) | Texture search and image loading |
| [`source/max_modifiers.py`](../source/max_modifiers.py) | XForm, Material, Normal, Smooth, Mirror, Symmetry, TurboSmooth, MeshSmooth, NURMS, Shell |
| [`source/max_normals.py`](../source/max_normals.py) | Saved normals and Edit Normals |
| [`source/max_primitives.py`](../source/max_primitives.py) | Box, GeoSphere, Capsule, Tube, ChamferBox, ChamferCyl |
| [`source/max_report.py`](../source/max_report.py) | The import report |
| [`source/max_rig.py`](../source/max_rig.py) | Skin, Physique, Morpher |
| [`source/max_scene_objects.py`](../source/max_scene_objects.py) | Cameras, lights, shapes, text |
| [`source/max_spline_render.py`](../source/max_spline_render.py) | Meshes of renderable splines |
| [`source/max_splines.py`](../source/max_splines.py) | Spline sampling, Lathe, Extrude, Bevel |
| [`source/max_sweep.py`](../source/max_sweep.py) | Sweep |
| [`source/max_texmaps.py`](../source/max_texmaps.py) | VRayBitmap, RGB Tint, Normal Bump, Mix, Color Correction, Checker, bitmap placement, the channel of a Bitmap, and the nodes for these, bump, and maps of a number or a color |
| [`source/max_uvwmap.py`](../source/max_uvwmap.py) | UVW Map projections |
| [`source/max_xref.py`](../source/max_xref.py) | XRef records |
