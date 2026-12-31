# What is and is not imported

This page lists what BlenderMax reads from a `.max` file, what it reads only in
part, and what it does not cover yet. It describes version 2.4.1. How the import
works is explained in [how BlenderMax imports a `.max` file](how-import-works.md).

**Yes** means the feature is imported as 3ds Max has it, apart from anything the
last column says. **Partly** means you get something usable that differs from
3ds Max. **No** means the information is lost.

## The biggest gaps

- **Biped animation** is not decoded. Biped parts are helpers without movement.
- **IK and most constraints** are not evaluated. IK joints keep their saved pose
  and keys. A node with a position, path, orientation or look-at constraint can
  end up in the wrong place, and
  [the report does not say so](#losses-the-report-does-not-mention).
- **Most modifiers outside the list below** (Bend, FFD, Taper, Noise, Displace,
  Flex, Projection and so on) are not applied, and neither are the
  geometry-dependent modifiers above them.
- **Edit Poly** modelling operations such as extrude, chamfer, weld, cut and
  attach are not replayed. One of them in the history leaves the whole modifier
  out.
- **Booleans** are not computed. Every operand is imported whole.
- **Shell Material, Blend, Composite** and other unlisted material types are not
  read, and neither are procedural textures except Checker.
- **Renderer materials** (V-Ray, Corona, Arnold, Raytrace) are simplified to a
  Principled BSDF. An exact match is not possible.

## Files

| | Status | Details |
|---|---|---|
| Scenes from before 3ds Max 3 up to 2019 | Yes | Most test scenes come from 3ds Max 3 to 2011 |
| Scenes from releases after 2019 | Untested | Nothing blocks them, but no such scene was available |
| Scenes saved with compression | Yes | Recognized by the gzip header 3ds Max writes. Another header would not be recognized |
| Damaged scenes | Partly | Damaged Editable Poly faces, a cut-off directory and zero-filled parts are survived: the rest of the damaged chunk or stream is skipped, and the report names the loss. A file without a readable header, class directory or `Scene` stream is refused |
| `.3ds`, `.fbx`, `.chr`, `.mat` | No | |
| Writing `.max` files | No | BlenderMax only imports |

## Scene structure

| | Status | Details |
|---|---|---|
| Names, hierarchy, transforms, pivots | Yes | For nodes with [supported controllers](#animation-and-controllers) |
| Instances | Yes | Share one Blender mesh when the material and object offset are the same too |
| References (one object below different modifier stacks) | Partly | Imported as separate meshes |
| Layers | Partly | Become collections. Their settings, such as color, hidden or frozen, are not read |
| Groups | Yes | The head is an empty marked `max_group_head` |
| Hidden nodes | Yes | Hidden in the viewport and render. Hidden lights keep lighting the scene |
| XRef objects and materials | Partly | Built from the source scene when it is found. Skin, Physique and Morpher of the source object are not imported |
| Dummy, Point, bones, targets | Yes | Empties. Bones are marked `max_bone` |
| Other helpers (Grid, Tape, IK chain objects, plug-in helpers) | No | |
| Space warps | No | |
| Units, custom properties, wire color, selection sets, notes | No | Set **Scale** by hand if the scene uses other units |

## Geometry

| | Status | Details |
|---|---|---|
| Editable Mesh | Yes | Triangles stay triangles. Edges hidden in 3ds Max are joined only below TurboSmooth and MeshSmooth |
| Editable Poly, PolyMesh | Yes | Faces with holes are split into triangles |
| Mapping channels, vertex color, alpha, illumination | Yes | Blender has at most eight UV maps. Further channels become corner attributes |
| Material IDs, smoothing groups | Yes | |
| Saved normals | Yes | |
| Boolean | Partly | Every operand is imported whole, on top of each other |
| ProBoolean, Loft, Scatter, Pyramid, Teapot and other geometry classes | Partly | The mesh saved in the object, when it is a standard one. Otherwise an empty with the class name in `max_class` |
| Patches, NURBS surfaces | No | An empty, or skipped with a note |
| Particle systems, V-Ray proxies and planes | No | An empty, or skipped with a note |

### Primitives

| | Status | Details |
|---|---|---|
| Box | Yes | Same vertices, faces, material IDs, smoothing and mapping as 3ds Max |
| ChamferBox, ChamferCyl | Partly | As in 3ds Max, but without the slice of a ChamferCyl and without real-world map size |
| GeoSphere | Partly | Same shape and segments, but another vertex order |
| Capsule, Tube | Partly | Same size and segments, without the slice |
| Sphere, Cylinder, Cone, Torus, Plane | Partly | Only the size is right. Segments, sides, slice, material IDs and mapping are Blender's defaults, so a 6-sided cylinder becomes a 32-sided one, and the shading is flat. Hemisphere and Base To Pivot of a Sphere are ignored |

### Shapes

| | Status | Details |
|---|---|---|
| Line, Editable Spline, Circle, Ellipse, Rectangle, NGon, Star, Donut | Yes | Curves. A shape without saved knots is rebuilt from its settings, without the NGon's and Star's corner rounding, the Star's distortion or a second Ellipse outline |
| Enable In Renderer | Partly | A mesh, without real-world map size, material IDs per segment or the end caps of 3ds Max 2022 and later. A modifier between the shape and the render mesh is ignored |
| Shape below a Shell, Edit Poly or UVW Map | Partly | A mesh: closed splines are filled, with splines inside them as holes. Open splines are left out, and a shape with nothing but open splines stays a curve. So does a shape with Enable In Viewport on but Enable In Renderer off, which 3ds Max turns into a tube. Other modifiers that need a mesh, such as Edit Mesh or Symmetry, leave the curve as it is |
| Text, TextPlus | Partly | Text objects with the string, plus the size and font name of a Text. Font, layout, kerning and extrusion are Blender's defaults |
| Helix, Arc, Section and other shapes | No | Skipped with a note |

## Modifiers

A modifier that is not applied is named in the import report. Everything above
it that needs the exact mesh is then left out too (see
[how the stack is evaluated](how-import-works.md#7-evaluate-the-modifier-stack)).

| | Status | Details |
|---|---|---|
| Edit Mesh | Partly | On Editable Mesh and Box. Moves, deletions, rebuilt faces and smoothing. Files with the later layout also give created vertices and faces, and material IDs. Not read: created geometry, material IDs and mapping edits in the 3ds Max 3 layout, and mapping edits of existing faces. On an Editable Poly only vertex moves of the later layout are applied. Not applied above a mesh made by Lathe, Extrude, Bevel or Sweep |
| Edit Poly | Partly | Only when every operation in its history is a vertex move, a vertex or face deletion, a flip, Connect between vertices, a material ID or a smoothing group. On Editable Poly, Box, ChamferBox and ChamferCyl. On a shape the filled face is imported, but none of the edits. On an Editable Mesh, edits to selected faces are left out, because 3ds Max joins its triangles into polygons first. See [the operations](scene-data.md#edit-poly-modifier) |
| UVW Map | Partly | Planar, box and cylindrical. Not spherical, shrink wrap or face. The result always goes to mapping channel 1 |
| Unwrap UVW | Partly | Triangles only, when its faces match the mesh or the face selection below it. Not above Mirror, Symmetry or a live modifier, and not on primitives other than Box |
| XForm | Partly | Not with a moved gizmo center |
| Material, Normal, Smooth | Partly | Not above an Edit Poly. Normal and Smooth are not applied above a face selection |
| Mirror | Partly | Along one axis, not two |
| Symmetry | Yes | Above a live modifier it becomes a Mirror modifier |
| TurboSmooth, MeshSmooth, Use NURMS Subdivision | Partly | Subdivision Surface, at most 3 levels in the viewport and 5 in renders. Classic and Quad Output become Catmull-Clark; MeshSmooth's smoothness and separation are ignored. Separation by material does nothing when the object has a single material |
| Shell | Partly | Solidify with the inner and outer amount, also on a closed shape. No segments, bevels or edge options |
| Lathe, Extrude, Bevel | Partly | On shapes, also above Edit Spline. No mapping coordinates or material IDs from the shape. Patch and NURBS output become a mesh, and curved Bevel sides are straight |
| Sweep | Partly | Only the built-in Bar and Cylinder sections without offset, angle or mirror. No mapping coordinates, and no material IDs from the section |
| Edit Spline | Partly | Only below Lathe, Extrude, Bevel, Sweep, Shell, Edit Poly or UVW Map |
| Mesh Select, STL-Check | Partly | Mesh Select on vertices or the whole object, STL-Check when it is switched off. Neither changes the mesh |
| Edit Normals | Partly | Not above a modifier that changes the faces |
| Everything else | No | Among them Bend, Taper, Noise, Displace, FFD, Push, Flex, Slice, Tessellate, Cap Holes, Turn to Poly, UVW XForm, VertexPaint, Projection, MultiRes, Path Deform and all plug-in modifiers |

XForm, Mirror, Symmetry and Shell are not applied on Sphere, Cylinder, Cone, Torus,
Plane and GeoSphere. XForm and Mirror are not applied above a selection of
vertices, edges or faces.

### Deformers

| | Status | Details |
|---|---|---|
| Skin | Partly | Weights and bind pose. Only the topmost Skin of an object. Envelopes are not evaluated: a vertex without saved weights follows its closest bone. Every bone must be an imported node, and the mesh must have the vertices Skin was made for |
| Physique | Partly | Weights and initial pose. Vertices follow their link rigidly instead of bending along it. Only the topmost Physique |
| Morpher | Partly | Channels and their animated weights as shape keys. No progressive targets, and no channels limited to a vertex selection. Bezier weight curves use Blender's automatic handles |
| Skin Wrap, Skin Morph, Bones Pro and others | No | |

## Materials and textures

| Material | Status | Details |
|---|---|---|
| Standard | Partly | Colors, specular level, glossiness, opacity and IOR, and the maps listed below; metalness and its map for the Strauss shader. The rest of the shader's behavior, soften, and the wire and two-sided options are ignored |
| Physical | Partly | Base color, reflectivity, roughness, metalness, transparency and emission, and the images for base color, reflectivity, roughness, metalness, emission, cutout and normal. Not the base weight, IOR, transparency color, coating, sheen, subsurface scattering or anisotropy |
| V-Ray | Partly | Main colors and values, and the maps for diffuse, reflection, reflection glossiness, bump, opacity and self-illumination, with their switches and amounts. The report names the other maps that are in use |
| Arnold Standard Surface, Corona (standard, Physical, Skin, Hair) | Partly | Main colors and values, and the images for base color, roughness, specular, opacity and normal; emission and metalness images for Arnold. No sample was available |
| Raytrace, Arch & Design | Partly | Colors and values without images. The transparency of Raytrace is not read |
| Multi/Sub-Object | Yes | Sparse IDs included |
| V-Ray 2-Sided, Shellac, Corona Layered | Partly | Each inner material becomes a slot of its own. They are not mixed |
| Scripted materials (such as Halo's `BM!` and `!Phoenix Material`) | Partly | The standard material inside them. The diffuse, normal, gloss and opacity images of `!Phoenix Material` fill in what is missing there, and its emissive image replaces the self-illumination |
| Shell Material, Blend, Composite, Advanced Lighting Override, mental ray, DirectX Shader, OpenPBR, V-Ray Switch and others | No | The object gets no material, and the report names the type. Inside a Multi/Sub-Object the slot holds a `BlenderMax Missing Material` |

Highlights, roughness and metalness have these limits:

- The specular level becomes Specular, where 100% and more is a value of 1. Many
  Standard materials have a level of 0, the 3ds Max default. They have no
  highlight in 3ds Max and get none in Blender.
- An animated specular level or glossiness of a Standard material is not
  imported. The material gets the default, a level of 0 or a glossiness of 0.1,
  and the report says so.
- A map of the metalness, the specular level, the glossiness or the opacity
  replaces the value by its amount. The alpha of the image is used where the
  Bitmap is set to it. A map other than a Bitmap is left out, and the report says
  so.
- Roughness and metalness maps of a Physical or Arnold material replace the value.
  No local scene has an image there, so this is not checked against a file.
  Metalness maps of V-Ray and Corona are not read. For Corona there is no note.
- Maps that are switched off in a Physical, Standard or V-Ray material are left out.
- When a Physical material has its roughness switched to glossiness, the value and
  its map are converted.
- V-Ray, Corona and Corona Skin maps in the glossiness slot are inverted into a
  roughness, as the value is. No local scene has an image there, so this is not
  checked, and neither is V-Ray's option to use roughness instead.
- Up to version 2.4.1 the reflection and the glossiness image of a V-Ray material
  were swapped. The order now follows V-Ray's own list of the maps.
- The image in the reflection slot of a V-Ray material tints the highlight. Its
  amount and the colors mixed into it are left out, and the report says so.
- The transparency of a Physical material becomes Transmission, so glass
  refracts and keeps its reflections. Only the cutout map makes a surface vanish.
- Glossiness is taken as one minus roughness. The look of a highlight has not
  been compared with a 3ds Max render.
- The channel of an opacity map is not known for 3ds Max 3 Bitmaps and Phoenix
  materials, and not read for V-Ray, Corona and Arnold. The alpha is used there if
  the image is also the base color or has an alpha, and otherwise the brightness.
- An opacity of 0 does not count where a map replaces it. If the map is not read or
  its image is missing, the material is opaque and not invisible.
- The Multi-Layer shader gets the default glossiness and Blender's default
  Specular of 0.5, without a note, and its maps are read in Blinn's order, which
  is not its own. Strauss has no specular level and gets 0.5 too.

Self-illumination becomes emission:

| Material | Status | Details |
|---|---|---|
| Standard | Yes | A self-illumination color, or an amount of the diffuse color and its map; and the map of either. Not for the Multi-Layer shader. Strauss has none |
| Raytrace | Partly | Luminosity color or amount, without a note for a map. Every local sample has it off, so this is not checked against a glowing material |
| Physical | Partly | Weight, color and their maps, and luminance, where 1500 cd/m² is a strength of 1. The color temperature is reported, but not applied |
| V-Ray | Partly | Color or its map, and multiplier. Every local sample has it off and none has a map, so this is not checked against a glowing material |
| Arnold Standard Surface | Partly | Weight, color and their maps. Not checked against a scene |
| `!Phoenix Material` | Partly | Its emissive image, at a strength of 1. Its other glow settings are not read |
| Corona | No | The color is set, but the strength stays 0: where Corona saves the level is not known |

A self-illumination map works like the setting it belongs to:

- With "Color" on, the image is the color of the glow. With it off, the brightness
  or the alpha of the image, as the Bitmap is set, is the amount of the diffuse
  color. On a Standard material the map replaces the value by its amount, and
  otherwise all of it. The luminance and the V-Ray multiplier still apply.
- The brightness is read as a color, not as a plain value, because it is light.
  Middle gray in the image is a strength of about 0.2.
- If the map holds no image, the material does not glow. A missing image counts as
  black, so only what the amount of the map leaves of the value glows. The report
  names both.
- In many Halo Wars scenes the standard material inside a `!Phoenix Material` has
  its opacity image in the self-illumination slot. That is not taken as a glow.

Animated self-illumination is left out and reported too. Blender adds the emission
to the light the surface reflects, while 3ds Max replaces shading with it, so a lit
scene can look brighter than in 3ds Max.

| Texture | Status | Details |
|---|---|---|
| Bitmap | Yes | Including UDIM sets and paths from the asset table. Cropping and output settings are ignored, without a note. The mono channel and alpha source count for the metalness, specular level, glossiness, self-illumination and opacity of Standard materials and the roughness, metalness, emission weight and cutout of Physical ones only |
| VRayBitmap (VRayHDRI) | Partly | The image, in every material type, and its tiling as below. Cropping, multipliers, output settings and environment mapping are reported, but not applied. Which channel it gives a number slot is not read. Checked against two scenes |
| Slots of a Standard material | Partly | Diffuse, metalness, specular level, glossiness, self-illumination, opacity and bump, in the order of each shader. Not ambient, specular color, filter, reflection, refraction and displacement |
| Tiling, offset, W angle, mirror, mapping channel | Partly | Standard and V-Ray materials only. Not U and V angles, environment or planar mapping. Tiling or mirroring on one axis is applied to both |
| RGB Tint, Normal Bump | Partly | Standard and V-Ray materials only. No channel mixing, flips or second bump map |
| Mix | Partly | Standard and V-Ray materials only. One image blended with a color, by the amount. Of two maps only the stronger one is used, and with a mask only the first; the report says so. The mixing curve is not applied |
| Color Correction | Partly | Standard and V-Ray materials only. Its image without the correction, which the report says |
| Checker | Partly | In the diffuse slot of Standard and V-Ray materials. The two colors, without the maps in them or soften |
| Gradient, Noise, Mask, Falloff, Cellular, Tiles, Output, Reflect/Refract and all other maps | No | Also when they contain a Bitmap. The report names the map and its slot |

Images that cannot be found are listed in the report. Set **Texture Directory**
and import again, or relink them in Blender.

## Cameras and lights

| | Status | Details |
|---|---|---|
| Free and target cameras | Partly | Field of view, orthographic view, clipping, target. No depth of field or roll |
| Physical camera | Partly | Focal length and film width. No exposure or lens effects |
| Omni, spot and direct lights | Partly | Color, multiplier, cone, on or off. No decay, shadow settings, projector map or exclude list |
| Photometric lights | Partly | Shape, color, cone. Intensity is approximate; the original values are kept as custom properties. No IES files |
| Skylight, sun and daylight systems, V-Ray and mental ray lights | No | |
| Animated camera and light settings | No | |

## Animation and controllers

Only the movement of nodes and Morpher weights are imported.

| | Status | Details |
|---|---|---|
| Bezier and TCB keys, Linear Scale keys | Yes | Use **Bake Every Frame** for the exact curves. **Source Keys** draws straight lines between the keys |
| Position XYZ, Euler XYZ, Scale XYZ | Yes | With Bezier Float curves. Another kind of float controller (such as Noise or TCB Float) gives only its current value |
| Weighted handles | Partly | On Bezier Float keys, not on Bezier Position and Scale keys |
| TCB rotation over more than one turn | Partly | Takes the shortest way |
| Linear Position and Linear Rotation | Yes | |
| Position, Rotation and Scale lists | Partly | Only the first controller of the list, whatever its weight. An animated Scale List is not read |
| Look At controller | Partly | A Track To constraint on cameras and lights. Other objects keep their position, but not their rotation. Roll is ignored |
| Position, Path, Orientation, LookAt and other constraints, Spring, Noise, scripts and expressions | No | The value counts as zero, or as no rotation |
| IK, Spline IK | Partly | Joints keep their saved pose and their own keys. IK is not solved, so movement that comes only from the goal is lost, and a joint can be off where the goal has moved since. Goals are not imported |
| Link Constraint | Partly | The node becomes a child of its link target, so it follows it. Its place in the 3ds Max hierarchy is not kept, and only the first of several link targets is used |
| Biped | No | A Physique mesh is posed as it was when Physique was applied |
| Visibility, materials, modifiers and other animated values | No | |
| Motion Mixer, motion flow, animation layers | No | |

Animated scale along a rotated axis is approximated, because Blender's
location, rotation and scale channels cannot hold shear. A static one is exact.

## Not read at all

Render settings, environment, atmosphere and effects, exposure control, Video
Post, scene states, unused materials in the Material Editor, custom attributes
and scripts stored in the scene.

## Losses the report does not mention

The import report lists modifiers, textures and most objects that were left
out. These losses are silent, so check for them if a scene looks wrong:

| You see | Because |
|---|---|
| An object at its parent's origin, or without rotation | Its position or rotation is a constraint, Spring or script |
| An object that ignores a constraint | The constraint is not the first entry of its controller list |
| A mesh with a Look At controller that points the wrong way | The rotation is applied to cameras and lights only |
| A helper or space warp that is missing | Only Dummy, Point, bones and markers are imported |
| An object without a material | Its material type is not read |
| A material without a texture | The slot holds a map other than the supported ones, or the slot itself is not read |
| Round primitives with the wrong number of sides | Sphere, Cylinder, Cone, Torus and Plane use Blender's segments |
| A scene that is too large or small | Units are not read |

## If something is missing

- Open the **MAX Import Report** text first. It names the object and the reason.
- In 3ds Max, collapsing the stack to an Editable Poly removes almost every
  limit on geometry, and baking constraints and IK to keys those on animation.
- To help decode something new, see the [research workflow](research-workflow.md).
  Open questions about the format itself are listed under
  [Known gaps](scene-data.md#known-gaps).
