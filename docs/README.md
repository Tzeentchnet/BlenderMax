# BlenderMax documentation

## Using the importer

- [How BlenderMax imports a `.max` file](how-import-works.md) follows a file from
  **File > Import** to the finished scene, and shows where the code for each
  step lives.
- [What is and is not imported](coverage.md) lists what is supported, what is
  supported in part, and what is missing.

## 3ds Max format research notes

The other documents describe the `.max` structures observed while developing
BlenderMax. They are intended to help format researchers reproduce findings,
compare files from different 3ds Max generations, and add narrowly verified
decoders.

This is not an Autodesk specification. A `.max` file serializes a graph of
3ds Max and plug-in objects, so layouts can vary by release, object class, and
installed plug-in. Treat every table here as evidence about known variants,
not a promise that all files use the same layout.

### Evidence labels

- **Confirmed**: implemented in the importer and covered by a focused test or
  repeatedly observed in imported files.
- **Corroborated**: agrees with both serialized data and behavior observed
  through the 3ds Max SDK.
- **Observed**: seen consistently in the scenes named beside it, but not checked
  with a controlled comparison.
- **Inferred**: deduced from related evidence, such as the order of options in
  the 3ds Max interface, without a sample that proves it.
- **Tentative**: sufficient for a known variant, but field meaning or version
  coverage remains incomplete.
- **Unknown** or **unverified**: preserved, skipped or read with a guess because
  its semantics have not been established.

### Documents

- [File structure and chunks](file-structure.md) describes the Compound File
  container, standard streams, chunk framing, class directories, and reference
  encoding.
- [Scene data, geometry, and materials](scene-data.md) describes node
  references, known class IDs, Editable Mesh and Editable Poly payloads, mapping
  channels, smoothing groups, shapes, cameras, lights, layers, XRefs, modifier
  stacks and each decoded modifier, Skin, Physique, Morpher, saved normals,
  primitives, materials, and texture paths.
- [Transforms and animation](animation.md) describes MAX matrix conventions,
  pivot data, controller classes, key record layouts, scene timing, controllers
  that are not decoded yet, and what is known about Character Studio Biped.
- [Research workflow](research-workflow.md) describes how to inspect a file,
  design controlled comparison scenes, record evidence, and contribute a new
  decoder safely.

### High-level model

Every decoder relies on the same path through the file:

1. Open the file as an OLE Compound File Binary container.
2. Locate named streams such as `DllDirectory`, a class-directory variant,
   `Config`, and `Scene`.
3. Decode each stream as a tree of signed-size chunks.
4. Resolve a Scene chunk's small type number through the class directory.
5. Resolve positional or keyed references into the Scene root's child array.
6. Interpret the referenced class-specific payload.

The class-directory step is essential. In the `Scene` stream, a chunk type is
often an index into a per-file class table, not a globally stable object class
ID.

What the importer then does with the decoded objects is described in
[how BlenderMax imports a `.max` file](how-import-works.md).

### Primary implementation references

[Where the code lives](how-import-works.md#where-the-code-lives) lists every
module of the importer. For format research, start with:

- [`source/import_max.py`](../source/import_max.py): container, chunks, classes,
  nodes, geometry, modifier-stack evaluation, and materials.
- [`source/max_animation.py`](../source/max_animation.py): controller classes,
  key layouts, and transform sampling.
- [`tools/inspect_max.py`](../tools/inspect_max.py): writes bounded JSON evidence
  for scene nodes, geometry, modifier stacks, and controller graphs.
- [`tools/run_corpus.py`](../tools/run_corpus.py): imports a folder of scenes, one
  Blender process at a time with a time and a memory limit, and writes a report
  for each. It runs [`tools/blender_import.py`](../tools/blender_import.py)
  inside Blender.

The test suites build exact bytes and check what is decoded from them, so they
double as executable layout examples:

| Suite | Covers |
|---|---|
| [`test_max_animation.py`](../tests/test_max_animation.py) | Key layouts, controllers, curve evaluation, scene timing, smoothing groups, Actions |
| [`test_max_editpoly.py`](../tests/test_max_editpoly.py) | Edit Poly history and its replay |
| [`test_max_legacy.py`](../tests/test_max_legacy.py) | 3ds Max 3 materials and parameter blocks, damaged files, Editable Poly records, Unwrap UVW, Edit Mesh, mapping channels, UVW Map |
| [`test_max_materials.py`](../tests/test_max_materials.py) | Texture search |
| [`test_max_modifiers.py`](../tests/test_max_modifiers.py) | Object-space modifiers, stack evaluation, splines, Lathe, Extrude, Bevel, subdivision |
| [`test_max_scene.py`](../tests/test_max_scene.py) | Report, primitives, shapes, cameras, lights, saved normals, Skin, Physique, Morpher, asset paths, XRefs, scripted materials, material values and maps, emission, hierarchy, missing streams |
| [`test_max_sweep.py`](../tests/test_max_sweep.py) | Sweep |
| [`test_max_texmaps.py`](../tests/test_max_texmaps.py) | RGB Tint, Normal Bump, Checker, bitmap placement, bump, the channel of a Bitmap |
| [`test_registration.py`](../tests/test_registration.py) | File handler, reloading, version number |

### Scope and responsible use

The notes contain structural observations and independently derived field
interpretations. Do not add proprietary sample files, confidential asset
names, or copied third-party source to this repository. Record hashes,
minimal synthetic reproductions, and bounded hexadecimal evidence instead.
