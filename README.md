# BlenderMax

BlenderMax is a native Autodesk 3ds Max (`.max`) importer for Blender 5.2 LTS.
It is a modernized fork of
[nrgsille76/io_scene_max](https://github.com/nrgsille76/io_scene_max), with
NumPy-accelerated geometry decoding, Blender 5.2 layered actions, improved
texture discovery, and researcher-facing format documentation.

## Features

### File and scene decoding

- Native OLE Compound File parsing without an Autodesk 3ds Max installation.
- Support for `ClassDirectory`, `ClassDirectory2`, and `ClassDirectory3`
  scene variants.
- Editable Mesh, Editable Poly, PolyMeshObject, Boolean, and Shell geometry.
- Box, sphere, cylinder, torus, cone, plane, GeoSphere, Capsule, Tube,
  ChamferBox, and ChamferCyl primitives. Box has MAX's own vertex and face
  order, per-side material IDs, smoothing groups and mapping. Other
  mesh-producing classes fall back to the triangle mesh cached in the scene
  when one is stored.
- Line, Circle, Rectangle, Ellipse, NGon, Star, Donut, and Editable Spline
  shapes as Blender curves; Text and TextPlus as Blender text objects that
  keep the string, size, and font name.
- Shapes with Enable In Renderer as meshes: the radial or rectangular section
  swept along the interpolated splines, with Auto Smooth and the generated
  mapping coordinates.
- Lathe, Extrude, and Bevel modifiers on those shapes as meshes, with the
  spline interpolation steps, caps, material IDs and smoothing groups MAX
  generates; modifiers above them are evaluated like on any other mesh.
- Sweep modifiers with the built-in Cylinder section as capped tubes along
  the shape's splines, using the section circle's own interpolation.
- Layers as Blender collections, shared instance meshes for MAX instances,
  and the `max_group_head` flag on group-head dummies.
- Hidden nodes and members of hidden groups imported hidden in the viewport
  and the render (Alt+H shows them); hidden lights keep lighting the scene,
  as in MAX.
- XRef objects built from their source scene, found through the stored path
  or the Max 2010+ asset table like a texture, with one shared mesh per
  source object; XRef materials as the material of the source object they
  name.
- Object names, hierarchy, pivots, object offsets, and per-face material IDs.
- Every stored map channel under its MAX channel number: channel 1 as
  `UVMap`, channel *n* as `UVMap_n` (W in `UVMap_n_W`), vertex color and
  illumination as `Color` and `Illumination` color attributes, and vertex
  alpha as `max_vertex_alpha`.
- UVW Map modifiers applied directly to the base object, with planar, box,
  and cylindrical projections, gizmo transforms, tiling, and flips.
- Unwrap UVW and UnwrapUVW+ texture coordinates when the Unwrap's faces still
  match the incoming mesh, or the face selection it was applied to.
- Edit Mesh vertex moves, vertex and face deletions, rebuilt faces, and
  smoothing groups on Editable Mesh and Box bases, evaluated bottom-up with
  the UVW Map and Unwrap modifiers around them. The later MeshDelta layout
  adds created and cloned vertices, created faces with their UVs, detached
  corners and material IDs, and its vertex moves also apply above an Editable
  Poly.
- Face selections of an Editable Mesh or Edit Mesh, which limit the UVW Map,
  Unwrap UVW and Material modifiers above them.
- Edit Poly modifiers whose saved history holds only vertex moves, vertex and
  face deletions, flipped faces, connected vertices, material IDs and
  smoothing groups, replayed on the incoming mesh and checked against the
  element counts MAX saved.
- XForm, Material, Normal, Smooth, Mirror, and Symmetry modifiers baked into
  the mesh; TurboSmooth and MeshSmooth as a Subdivision Surface modifier and
  Shell as a Solidify modifier, so the base mesh stays editable. A Symmetry
  above one of these becomes a Mirror modifier.
- Use NURMS Subdivision of an Editable Poly, with its viewport and render
  iterations, as a Subdivision Surface modifier.
- Coincident double-sided faces are kept; only faces with invalid vertex
  indices or no area are dropped, together with their per-face data.
  Editable Poly faces with holes, saved as one boundary that passes a bridge
  edge twice, are triangulated with the triangulation MAX saved for them.
- Editable Poly face records that run past their chunk, as in a damaged
  file, end the face list there: the faces before them are imported and the
  loss is listed in the import report.
- Editable Mesh and Editable Poly smoothing masks, preserved as the
  `max_smoothing_group` face attribute and reconstructed as Blender smooth
  faces, sharp edges, and split normals.
- Saved explicit normals from Editable Mesh and Editable Poly normal
  specifications and the Edit Normals modifier, as custom split normals.
- Free, target, and Physical cameras with field of view, orthographic
  projection, clipping, and Physical lens focal length, plus look-at
  constraints.
- Omni, spot, direct, and photometric lights with color, multiplier, spot
  cone, and on/off state.
- Native Skin weights as vertex groups on one `MAX Skin` armature per file,
  with the bind pose read from the Skin modifier when its matrices agree
  with the scene.
- Morpher channels as shape keys, with animated channel weights.
- A **MAX Import Report** text datablock that lists every warning by node
  and category.

### Performance and transforms

- NumPy decoding for vertex, face, triangle, UV, material-index, and animation
  buffers.
- Blender bulk-data APIs for mesh and keyframe creation.
- MAX row-vector transforms converted to Blender's column-vector convention.
- Quaternion component/sign conversion and arbitrary static scale-axis
  matrices.

### Materials and textures

- Standard, legacy Standard, Physical, Arnold Standard Surface, Arch,
  Raytrace, V-Ray, and Corona material families where their native chunks are
  understood, including 3ds Max 3-era Standard materials that use legacy
  parameter blocks and Texmaps slots.
- RGB Tint and Normal Bump texmaps followed to their Bitmap: the tint
  multiplies the base-color image and Normal Bump drives the normal map at
  its saved strength times the bump amount. A Checker texmap becomes a
  Checker Texture with its two colors and UV tiling.
- A plain Bitmap in a Standard material's bump slot is a height map: it
  drives a Bump node scaled by the slot's bump amount. Maps switched off in
  the material are skipped.
- Bitmap placement: UV offset, tiling, W rotation, tile and mirror flags,
  and the map channel the Bitmap reads, as a UV Map and Mapping node in
  front of each diffuse, gloss, opacity, normal and bump image.
- Scripted materials imported through their delegate material, including
  the Halo `BM!` material and the Halo Wars `!Phoenix Material`, whose
  normal, gloss and opacity paths are read from its parameter block.
- Multi/Sub-Object materials with preserved reference holes, sparse
  material-ID tables, and wrap-around of out-of-range dense IDs.
- External texture lookup beside the MAX file, from an explicit texture root,
  from nearby `materialsrc`, `materials`, `textures`, or `maps`
  directories, and by re-rooting the stored absolute path's trailing
  directories under the scene's parent folders when a source depot moved.
- Asset paths read from `FileAssetMetaData2` and `FileAssetMetaData3`
  (UTF-16, including non-Latin paths), and UDIM tile sets loaded as tiled
  images.
- Base-color, roughness, specular, opacity, normal, emission, metallic, and
  refraction inputs mapped to Blender's Principled BSDF where available.

### Animation and Blender integration

- Linear Position/Rotation/Scale, legacy and modern Bezier Position/Scale, and
  TCB Position/Rotation/Scale key layouts, including Bezier tangent and TCB
  parameter evaluation during baked sampling.
- Position XYZ, Euler XYZ, and Scale XYZ controllers built from Bezier Float
  tracks, including weighted handle lengths and the Euler axis order.
- Scene FPS and active-frame-range decoding from the MAX `Config` stream.
- Source-key and baked-per-frame sampling modes.
- One Blender 5.2 layered/slotted Action per imported MAX file, with one slot
  per animated object.
- Blender 5.2 extension packaging, file-handler integration, and drag-and-drop
  support.

## Current limitations

The `.max` format is a proprietary serialization of 3ds Max plug-in objects.
Support is necessarily class- and version-specific.

### Objects and geometry

- Unknown geometry plug-ins without a saved mesh (for example Halo Marker,
  Pathfinding and Skydome helpers, or Pyramid) are imported as empties
  with a `max_class` property, so their name, transform and children
  survive; other unsupported classes are skipped. Both are listed
  in the import report.
- Modifier stacks are evaluated bottom-up for Edit Mesh, Edit Poly, UVW Map,
  Unwrap UVW, XForm, Material, Normal, Smooth, Mirror, Symmetry, TurboSmooth,
  MeshSmooth, and Shell, and for a Lathe, Extrude, Bevel, or Sweep on a
  shape, directly or above Edit Spline modifiers (built from the shape the
  topmost Edit Spline saved).
  Evaluation of geometry stops at the first other modifier; all modifiers
  that were not applied are listed in the import report. Once a TurboSmooth,
  MeshSmooth or Shell becomes a Blender modifier, only further modifiers of
  those three kinds and Symmetry are reproduced above it. TurboSmooth and MeshSmooth on an
  Editable Mesh first join its triangles across the edges hidden in 3ds Max,
  as 3ds Max does; above an Edit Mesh modifier the triangles stay.
- Normal and Smooth above a face selection, XForm and Mirror above any
  sub-object selection, and Material, Normal and Smooth above an Edit Poly
  (whose selection is not read) are not applied. XForm with
  a moved gizmo center, Mirror across two axes, MeshSmooth's Classic and Quad
  Output methods (subdivided as Catmull-Clark), its smoothness below 1 and
  separation, and Shell segments and edge options are not reproduced.
  TurboSmooth, MeshSmooth and NURMS are capped at 3 viewport and 5 render
  levels. TurboSmooth and NURMS separation by smoothing group or material
  becomes edge creases and sharp edges; under a single material the material
  IDs are not kept, so they separate nothing.
- Edit Mesh vertex/face creation, material IDs and map edits in the 3ds Max 3
  layout, MeshDelta map edits, and Edit Mesh on primitives other than Box or
  (beyond MeshDelta vertex moves) on Editable Poly bases are not reproduced.
- Booleans are not evaluated: every operand is imported whole.
- An Edit Poly is applied only if every operation in its history is one of
  the decoded ones (see [scene data](docs/scene-data.md#edit-poly-modifier));
  extrude, chamfer, bevel, weld, edge connect, cut, attach, clone and the
  other modeling operations leave the modifier unapplied and reported.
  Connected vertices split faces in an order MAX may not share, so face
  edits after them, and modifiers above that need MAX's face order, are not
  reproduced. Edit Poly on
  primitives other than Box, and edits to a selection of faces over an Editable Mesh
  base (whose triangles MAX joins into polygons first), are not reproduced.
- Unwrap UVW is skipped on primitives other than Box, on faces with more than
  three corners, above a Mirror or Symmetry, and when unevaluated modifiers
  below it change the face count.
- UVW Map spherical, shrink-wrap, and face projections are not evaluated.
- Lathe, Extrude, and Bevel do not generate mapping coordinates or read
  shape material IDs; patch and NURBS output become a mesh tessellated at the
  patch default of 5 steps, Bevel's curved sides are straight levels, and
  Edit Mesh above a generated mesh is not applied. Other modifiers on shapes
  (Edit Spline with nothing generating a mesh above it, Cap Holes, or a mesh
  modifier directly on a shape) are not reproduced.
- Sweep is built only with the built-in Cylinder section and no section
  offset, angle or mirror; custom sections and the other built-ins keep the
  shape as a curve and are reported. Sweep generates no mapping coordinates,
  and banking, Smooth Section/Path, Pivot Alignment and Union Intersections
  are not read.
- Renderable splines use the shape's own splines, so a modifier between the
  shape and the render mesh (Edit Spline, Normalize Spline) is ignored;
  Helix and other shapes without a decoded outline stay out, and
  Real-World Map Size, per-segment material IDs and 3ds Max 2022+ end caps
  are not reproduced.
- Particles and renderer proxies are not reconstructed.
- Deformers (Skin, Physique, Morpher) on an XRef source object are not
  imported.
- Character Studio Physique is imported as armature weights: deformable
  vertices follow their link rigidly instead of bending along it, only the
  topmost Physique is imported, and a Physique above modifiers that change
  the vertex count is skipped.
- Skin, Morpher, and saved-normal decoding are confirmed on real scenes.
  Skin bones must be imported scene nodes; a vertex without stored weights is
  bound to its closest bone instead of evaluating envelopes; only the topmost
  Skin is imported. A skinned mesh follows bones posed by Biped or by
  Orientation/LookAt constraints only as well as those bones are imported.
  Bezier Morpher weight keys use Blender's automatic handles, and progressive
  or vertex-selection Morpher channels are skipped.
- Edit Normals is skipped when an Edit Mesh, Edit Poly or another modifier
  that changes topology sits below it.
- Sliced Tube, Capsule, and ChamferCyl primitives are built whole, without
  the slice; each is listed in the import report.
- Sphere primitives are built whole and centered on their pivot; their
  Hemisphere and Base To Pivot options are not read.
- Text objects use the stored string, size, and font name; MAX's own glyph
  layout, kerning, and spline outlines are not reproduced.
- Character Studio Biped objects are imported as helpers at a placeholder
  pose; those that drive a Physique mesh are placed at the pose Physique saved
  for them, so the mesh imports undeformed. Biped parts are not converted into
  a complete Blender armature.

### Animation

- Character Studio Biped's proprietary monolithic animation stream is
  detected but not decoded.
- General constraints, procedural controllers, and unsupported controller
  classes are not reconstructed.
- **Source Keys** writes only native key times with linear Blender
  interpolation; use **Bake Every Frame** to reproduce evaluated Bezier and
  TCB curve shapes.
- Weighted handle lengths on Bezier Position and Scale keys, and TCB rotation
  metadata for multi-revolution segments, are not evaluated yet.
- XYZ sub-controllers other than Bezier Float (for example TCB or Noise
  Float) contribute only their current value and are listed in the import
  report.
- Animated scale-axis shear is decomposed into Blender location, quaternion,
  and scale channels. Static scale-axis matrices retain the full affine
  transform.

### Materials and rendering

- Renderer-specific materials are approximated with a Principled BSDF graph;
  exact V-Ray, Corona, Arnold, or legacy renderer parity is not possible.
- Procedural textures other than Checker, Checker sub-maps and soften,
  Bitmap U/V angles, environment or planar Bitmap mapping, tiling or
  mirroring on one axis only (Blender applies it to both), RGB Tint channel
  mixing (only the
  diagonal is applied), Normal Bump flips and additional bump maps,
  complex layered shader behavior, and
  renderer-specific camera or light parameters beyond those listed above are
  not reconstructed.
- Missing external image files remain unresolved and must be relinked
  manually or supplied through the texture-directory option; each one is
  listed in the import report.

## Format research

Researcher-facing notes on the observed MAX container, chunk grammar, class
indirection, scene data, geometry, materials, transforms, and animation are
indexed in [docs/README.md](docs/README.md).

## Installation

1. Build the extension:

   ```powershell
   & "D:\Blender Foundation\Blender 5.2\blender.exe" -c extension build `
     --source-dir="D:\Github\BlenderMax\source" `
     --output-dir="D:\Github\BlenderMax\dist"
   ```

2. In Blender 5.2, open **Edit > Preferences > Get Extensions**, use
**Install from Disk**, and select `dist\blender_3dsmax-2.3.0.zip`.
   Up to version 2.0.4 the extension ID was `blender_max`. Blender keeps such a
   copy beside the new one, and both register the same operator, so remove it.
3. Import a file with **File > Import > BlenderMax / Autodesk MAX (.max)**.

The Python operator is `bpy.ops.import_scene.blender_max`.

## Import options

- **Image Search** searches recursively for texture basenames.
- **Texture Directory** supplies an explicit texture root.
- **Check Import Folder First** (add-on preference, on by default) looks for
  each external texture by name in the folder the `.max` file was imported
  from before trying the stored path or a recursive search. An explicitly set
  **Texture Directory** (including its subfolders when Image Search is on)
  always wins. Useful for source depots that keep textures beside the scenes.
- **Object Filter** controls materials, UV maps, primitives, shapes,
  empties, and armature helpers.
- **Layers as Collections** puts each object in a collection named after its
  MAX layer (on by default).
- **Scale**, **Forward** and **Up** scale and reorient the whole scene. They
  apply once, to the top of each hierarchy; children inherit them from their
  parent.
- **Apply Matrix** applies MAX object/pivot transforms.
- **Transform Animation** enables supported PRS animation.
- **Sampling**
  - **Bake Every Frame** evaluates supported Bezier and TCB curves and gives
    reliable quaternion playback.
  - **Source Keys** creates smaller actions at native key times, with linear
    interpolation between the written keys.
- **Use Scene FPS** reads the frame rate and active range from the MAX Config
  stream.
- **Source FPS** is the fallback when scene timing is unavailable or disabled;
  it converts 3ds Max ticks (4,800 per second) to Blender frames.
- **Frame Offset** shifts imported animation in the Blender timeline.

## Development checks

```powershell
# Every test suite; each prints OK, and Blender exits with 1 when a test fails
Get-ChildItem tests\test_*.py | ForEach-Object {
  & "D:\Blender Foundation\Blender 5.2\blender.exe" `
    --background --factory-startup --python $_.FullName
}

# Build and validate the extension
& "D:\Blender Foundation\Blender 5.2\blender.exe" -c extension build `
  --source-dir=source --output-dir=dist
& "D:\Blender Foundation\Blender 5.2\blender.exe" -c extension validate `
  dist\blender_3dsmax-2.3.0.zip
```

`tools\inspect_max.py` can dump bounded scene-node, geometry, modifier, and
controller evidence for format research:

```powershell
& "D:\Blender Foundation\Blender 5.2\blender.exe" `
  --background --factory-startup `
  --python tools\inspect_max.py -- input.max --output scene.inspect.json
```

`tools\run_corpus.py` imports a folder of scenes one Blender process at a time
and writes a report for each. An import that takes longer than `--timeout`
seconds or more memory than `--memory-limit` GB (4 by default) is stopped and
counted in `summary.json`:

```powershell
python tools\run_corpus.py --corpus scenes --output results --all
```

## Credits and license

BlenderMax remains based on work by Sebastian Schrand, Jens M. Plonka, and
Philippe Lagadec, including code derived from FreeCAD Importer3D and the
`olefile` parser. The saved-normal, GeoSphere, Capsule, Tube, shape, camera,
and light decoders are adapted from FengLvv's
[io_scene_max](https://github.com/FengLvv/io_scene_max).

See [LICENSE](LICENSE). The project is licensed under GPL-3.0-or-later.
Contributions must remain compatible with this license.
