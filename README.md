![3ds Max Importer](docs/images/maximporterbanner-wide.webp)

# BlenderMax

BlenderMax is a native Autodesk 3ds Max (`.max`) importer for Blender 5.2 LTS.
It is a modernized fork of
[nrgsille76/io_scene_max](https://github.com/nrgsille76/io_scene_max), with
NumPy-accelerated geometry decoding, Blender 5.2 layered actions, improved
texture discovery, and researcher-facing format documentation.

- [How BlenderMax imports a `.max` file](docs/how-import-works.md)
- [What is and is not imported](docs/coverage.md)
- [Notes on the `.max` format](docs/README.md)

## Features

### File and scene decoding

- Native OLE Compound File parsing without an Autodesk 3ds Max installation.
- Support for `ClassDirectory`, `ClassDirectory2`, and `ClassDirectory3`
  scene variants.
- Editable Mesh, Editable Poly, and PolyMeshObject geometry, alone or under a
  modifier stack, and the operands of a Boolean.
- Box, ChamferBox, and ChamferCyl primitives in MAX's own vertex and face
  order, with per-side material IDs, smoothing groups and mapping; GeoSphere,
  Capsule, and Tube with MAX's segments; Sphere, Cylinder, Cone, Torus, and
  Plane as Blender primitives of the same size, with Blender's default
  segments. Other mesh-producing classes fall back to the mesh cached in the
  scene when one is stored.
- Line, Circle, Rectangle, Ellipse, NGon, Star, Donut, and Editable Spline
  shapes as Blender curves; Text and TextPlus as Blender text objects that
  keep the string, size, and font name.
- Shapes with Enable In Renderer as meshes: the radial or rectangular section
  swept along the interpolated splines, with Auto Smooth and the generated
  mapping coordinates.
- Lathe, Extrude, and Bevel modifiers on those shapes as meshes, with the
  spline interpolation steps, caps, material IDs and smoothing groups MAX
  generates; modifiers above them are evaluated like on any other mesh.
- Closed shapes below a Shell, Edit Poly or UVW Map as filled meshes, as in MAX.
- Sweep modifiers with the built-in Bar or Cylinder section as capped meshes
  along the shape's splines, using the section's own interpolation.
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
- UVW Map modifiers with planar, box, and cylindrical projections, gizmo
  transforms, tiling, and flips, anywhere in the stack while the mesh still
  matches the one MAX had there.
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
- In Standard and V-Ray materials, RGB Tint, Normal Bump, Mix and Color
  Correction texmaps followed to their Bitmap or VRayBitmap: the tint
  multiplies the base-color image, a color in a Mix is blended over it, and
  Normal Bump drives the normal map at its saved strength times the bump
  amount. A Checker texmap becomes a Checker Texture with its two colors and
  UV tiling.
- A plain image in the bump slot of a Standard or V-Ray material is a height
  map: it drives a Bump node scaled by the slot's bump amount.
- Specular level, glossiness, metalness, self-illumination, and opacity maps of
  Standard materials in the slot order of each shader, mixed with the value by
  the slot's amount, through the alpha or the brightness of the image as the
  Bitmap is set. Roughness, metalness, emission weight, and cutout maps of
  Physical materials follow the Bitmap too. Maps switched off in either material
  are skipped.
- Bitmap placement in Standard and V-Ray materials: UV offset, tiling, W rotation, tile
  and mirror flags, and the map channel the Bitmap reads, as a UV Map and
  Mapping node in front of each image.
- Scripted materials imported through their delegate material, including
  the Halo `BM!` material and the Halo Wars `!Phoenix Material`, whose
  diffuse, normal, gloss, opacity and emissive paths are read from its parameter
  block.
- Multi/Sub-Object materials with preserved reference holes, sparse
  material-ID tables, and wrap-around of out-of-range dense IDs.
- External texture lookup beside the MAX file, from an explicit texture root,
  from nearby `materialsrc`, `materials`, `textures`, or `maps`
  directories, and by re-rooting the stored absolute path's trailing
  directories under the scene's parent folders when a source depot moved.
- Asset paths read from `FileAssetMetaData2` and `FileAssetMetaData3`
  (UTF-16, including non-Latin paths), and UDIM tile sets loaded as tiled
  images.
- Base-color, roughness, specular, opacity, normal, metallic, transmission, and
  refraction inputs mapped to Blender's Principled BSDF where available.
- Self-illumination of Standard, Raytrace, Physical, V-Ray, and Arnold
  materials as emission color and strength, with its maps except for Raytrace.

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
Support is necessarily class- and version-specific. The main gaps:

- Character Studio Biped animation is not decoded; Biped parts are helpers at a
  fixed pose.
- IK, constraints, and procedural controllers are not evaluated. IK joints keep
  the pose and keys saved for them; movement that comes only from the IK goal is
  lost.
- Only the modifiers listed above are applied. Others, such as Bend, FFD, or
  Displace, are left out together with the geometry-dependent modifiers above
  them.
- Edit Poly modifiers that use extrude, chamfer, weld, cut, attach, or other
  modeling operations are not applied.
- Booleans are not evaluated: every operand is imported whole.
- Renderer-specific materials are approximated with a Principled BSDF. Shell
  Material, Blend, and Composite materials, and procedural textures other than
  Checker, are not read. The import report names them.
- Particles, renderer proxies, space warps, patches, and NURBS surfaces are not
  reconstructed.
- Scene units are not read; use **Scale** when a scene is not in the units you
  expect.
- Scenes saved by releases after 3ds Max 2019 are untested.

Most losses are named in the **MAX Import Report** text datablock. [What is and
is not imported](docs/coverage.md) has the full list, including the [losses the
report does not mention](docs/coverage.md#losses-the-report-does-not-mention).

## Format research

Researcher-facing notes on the observed MAX container, chunk grammar, class
indirection, scene data, geometry, materials, transforms, and animation are
indexed in [docs/README.md](docs/README.md). The step-by-step description of an
import is in [docs/how-import-works.md](docs/how-import-works.md).

## Installation

1. Build the extension:

   ```powershell
   & "D:\Blender Foundation\Blender 5.2\blender.exe" -c extension build `
     --source-dir="D:\Github\BlenderMax\source" `
     --output-dir="D:\Github\BlenderMax\dist"
   ```

2. In Blender 5.2, open **Edit > Preferences > Get Extensions**, use
   **Install from Disk**, and select `dist\blender_3dsmax-2.4.2.zip`.
   Up to version 2.0.4 the extension ID was `blender_max`. Blender keeps such a
   copy beside the new one, and both register the same operator, so remove it.
3. Import a file with **File > Import > BlenderMax / Autodesk MAX (.max)**.

The Python operator is `bpy.ops.import_scene.blender_max`.

## Import options

- **Scale** (1.0), **Forward** (Y) and **Up** (Z) scale and reorient the whole
  scene. They apply once, to the top of each hierarchy; children inherit them
  from their parent.
- **Image Search** (on) searches recursively for texture basenames.
- **Texture Directory** supplies an explicit texture root.
- **Check Import Folder First** (add-on preference, on) looks for each external
  texture by name in the folder the `.max` file was imported from before trying
  the stored path or a recursive search. An explicitly set **Texture Directory**
  (including its subfolders when Image Search is on) always wins. Useful for
  source depots that keep textures beside the scenes.
- **Object Filter** (everything on) chooses what is imported: materials, UV
  maps, primitives, shapes, empties, armature helpers, cameras, and lights.
- **Collection** (off) puts each imported file in a new collection named after
  it.
- **Layers as Collections** (on) puts each object in a collection named after
  its MAX layer.
- **Apply Matrix** (on) applies MAX object/pivot transforms.
- **Transform Animation** (on) enables supported PRS animation.
- **Sampling**
  - **Bake Every Frame** (default) evaluates supported Bezier and TCB curves and
    gives reliable quaternion playback.
  - **Source Keys** creates smaller actions at native key times, with linear
    interpolation between the written keys.
- **Use Scene FPS** (on) reads the frame rate and active range from the MAX
  Config stream.
- **Source FPS** (30) is the fallback when scene timing is unavailable or disabled;
  it converts 3ds Max ticks (4,800 per second) to Blender frames.
- **Frame Offset** (0) shifts imported animation in the Blender timeline.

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
  dist\blender_3dsmax-2.4.2.zip
```

To raise the version, change it in `source\blender_manifest.toml`,
`source\__init__.py`, this file and `docs\coverage.md`.
`tests\test_registration.py` fails while they differ.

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
