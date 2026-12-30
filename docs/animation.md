# Transforms and animation

This page describes how transforms and keys are stored and evaluated. For a list
of what is imported, see
[animation and controllers](coverage.md#animation-and-controllers).

## Matrix convention

3ds Max SDK `Matrix3` values use row-vector composition. SDK behavior
corroborates these relationships:

```text
local = child_world * inverse(parent_world)
object_offset = object_world * inverse(node_world)
```

The three upper rows carry basis vectors and the fourth row carries
translation. Blender uses column-vector `4x4` matrices, so BlenderMax builds
equivalent transforms in Blender order:

```text
Translation @ Rotation @ Scale
```

This is a semantic conversion, not a direct byte-for-byte matrix copy.

## Quaternion conversion

Serialized transform quaternions used by the supported controllers are stored
as:

```text
x, y, z, w
```

For Blender's convention, BlenderMax uses:

```text
w, -x, -y, -z
```

The quaternion is normalized. A near-zero quaternion becomes the identity.
The sign change is covered by an executable regression test and is required to
match the observed coordinate conversion.

## Scale-axis values

Scale keys and static scale controllers can provide seven floats:

```text
sx, sy, sz, axis_x, axis_y, axis_z, axis_w
```

The first three values form a diagonal scale matrix `S`. The last four form a
normalized scale-axis quaternion whose matrix is `A`. BlenderMax reconstructs:

```text
A^T @ S @ A
```

This preserves static arbitrary scale axes and shear-like affine effects. When
animated samples are written to Blender location/quaternion/scale channels,
the resulting matrix must be decomposed, so animated shear cannot be retained
exactly.

## Node pivot/object-offset chunks

The node-local chunks below are applied to mesh data before the node transform:

| Chunk | Value |
|---:|---|
| `0x096A` | Pivot/object-offset translation |
| `0x096B` | Pivot/object-offset quaternion (`x y z w`) |
| `0x096C` | Pivot/object-offset scale and optional scale axis |

The resulting mesh-data transform is:

```text
Translation(pivot) @ Rotation(pivot_quaternion) @ Scale(pivot_scale_axis)
```

Keeping this separate from the node transform is necessary to preserve object
offsets and parent hierarchy behavior.

## Transform controller classes

Known combined class IDs:

| Class ID | Controller | Status |
|---:|---|---|
| `0x0000000000002005` | Position/Rotation/Scale | Confirmed |
| `0x0000000000002006` | Look At | Confirmed in part; rotation on cameras and lights only |
| `0x000000004B4B1002` | Position List | First sub-controller only |
| `0x000000004B4B1003` | Rotation List | First sub-controller only |
| `0x000000004B4B1004` | Scale List | First sub-controller only, static value only |
| `0xFFEE238A118F7E02` | Position XYZ | Confirmed, three float tracks |
| `0x0000000000002012` | Euler XYZ | Confirmed, three float tracks |
| `0x3A90416731381913` | Rotation Wire | Confirmed wrapper |
| `0xFEEE238B118F7C01` | Scale XYZ | Confirmed, three float tracks |
| `0x0000000000009154` | Biped slave controller | Static transform only |
| `0x0000000000009156` | Biped vertical/horizontal/turn | Detected, animation unknown |
| `0x0000000000003011` | Biped footsteps | Detected, animation unknown |

Classes that are known but not evaluated are listed under
[controllers that are not decoded](#controllers-that-are-not-decoded).

For a PRS controller, positional references are:

| Reference | Meaning |
|---:|---|
| `0` | Position controller |
| `1` | Rotation controller |
| `2` | Scale controller |

For the observed Look At controller:

| Reference | Meaning |
|---:|---|
| `0` | Look-at target |
| `1` | Position controller |
| `2` | Roll controller, going by the SDK; not read |
| `3` | Scale controller |

Rotation is derived from the target rather than a normal rotation track:
BlenderMax gives cameras and lights a Track To constraint. Any other object with
a Look At controller keeps its position and scale but not its rotation.

## Static component controllers

The current static decoder recognizes:

| Component | Class ID | Interpretation |
|---|---:|---|
| Position | `0x2008` | Bezier Position; value in `0x2503` |
| Position | `0x442312` | TCB Position; value in `0x2503` |
| Position | `0x2002` | Linear Position; value in `0x2503` |
| Rotation | `0x2012` | Euler XYZ |
| Rotation | `0x442313` | TCB Rotation; quaternion in `0x2504` |
| Rotation | `0x2003` | Linear Rotation; quaternion in `0x2504` |
| Scale | `0x2010` | Bezier Scale |
| Scale | `0x442315` | TCB Scale/Zoom |
| Scale | `0x2004` | Linear Scale |

List and wire controllers are unwrapped through their references before the
component value is read. For a list this is always its first sub-controller:
which one is active and the list's weights are not read, so a constraint further
down the list has no effect. A Rotation List needs more than three references to
be read this way; the one observed list with exactly three gives no rotation.

A Position XYZ or Scale XYZ class whose first reference is a whole-vector
controller (Bezier/TCB Position, Position List, or a Bezier/TCB/Linear Scale) is
treated as a wrapper around it.

Static controller values (`0x2501`, `0x2503`, `0x2504`, `0x2505`) are the
controller's value cached at the scene's **current tick** (`Config` `0x0070`),
not at tick 0. On 154 animated nodes in four corpus scenes, the decoded curves
evaluated at the current tick reproduce these cached values exactly, including
two scenes saved with the time slider at the end of the animation. Animation
samples are therefore rebased from the curve value at the current tick.

### IK and Link Constraint

These whole-transform controllers wrap an ordinary PRS controller. BlenderMax
does not solve IK or evaluate the link, but it reads that controller:

| Class ID | Controller | PRS controller | Its space |
|---:|---|---|---|
| `0x717F99A40E6F5815` | IKControl (a joint) | Reference 1 | Parent node |
| `0x008A4FD978724378` | IKChainControl (a goal) | Reference 1 | Parent node |
| `0x692D0DD721C71167` | SplineIKChain (a goal) | Reference 1 | Parent node |
| `0xAABE8601873FE764` | Link Constraint | Reference 0 | Link target |

They can be nested: one goal holds a Link Constraint in place of the PRS
controller.

**IK joints: confirmed.** An IKChainControl references its last joint at 2 and
its first joint at 4, which gives an independent check, because a solved chain
puts its last joint on the goal. In 45 scenes, 245 of the 326 chains with both
joints do so with the saved poses: 183 within 0.1% of the length of the chain
and 62 within 5%. In 75 of the other 81, the goal, the joints or their parents
are animated, constrained or in a controller list, so the saved pose and the goal
can differ; 6 are unexplained. Where joints have keys, the last joint follows the
goal over time in 21 of 31 chains, and the curves equal the cached value at the
current tick for all 135 tracks compared. Where only the goal has keys, the joints
stand still.

**Link Constraint: observed** on 32 constraints in 3 scenes, all with one target.
Reference 2 is a ParamBlock2 that references the target nodes; its parameter 2
looks like the list of start times. The PRS controller is relative to the target,
not to the parent. In one scene the constraint drives an IK goal: read relative to
the target, the goal sits exactly on the last joint of the solved chain, and
relative to the parent it is half a chain length away. BlenderMax makes the node a
child of its target. What the transform is relative to with several targets, or
with a link to the world, is **unknown**; the first target is used, and without
one the node stays under its parent.

### Controllers that are not decoded

These classes were found on nodes in local scenes. BlenderMax does not evaluate
them, and the import report does not mention them. The class names come from the
files' own class tables; the reference layouts are **observed** and have not been
checked with controlled files. The position counts as zero and the rotation as
none:

| Class ID | Controller | Observed layout |
|---:|---|---|
| `0x2011` | Path Constraint | |
| `0x2019` | Position Constraint | Reference 0: ParamBlock2; `0x1001` to `0x1003` hold 12 bytes each |
| `0x2020` | Orientation Constraint | Reference 0: ParamBlock2; `0x1001` to `0x1003` hold 16 bytes each |
| `0x2021` | LookAt Constraint | |
| `0x2018` | Local Euler XYZ | References 0 to 2: Bezier Float |
| `0xF2B8A1C879697D2A` | Spring | Reference 0: Bezier Position |
| `0x683A42A55065767B` | Position Script | |
| `0x2016` | Scale Expression | The scale counts as 1 |

The sizes of `0x1001` to `0x1003` fit a position and a quaternion. Their meaning
is **unknown**.

## XYZ component controllers

Position XYZ, Euler XYZ, and Scale XYZ hold three float sub-controllers,
referenced in X, Y, Z order. Each is normally a Bezier Float (`0x2007`) and
can sit behind a Float Wire (`0x71F11549498702E7`). A missing component uses
its default (0 for position and rotation, 1 for scale). A float controller of
another class contributes its cached `0x2501` value and is listed in the import
report.

Euler XYZ stores its axis order as an `int32` in chunk `0x1003`:

| Value | Order | Value | Order | Value | Order |
|---:|---|---:|---|---:|---|
| 0 | XYZ | 3 | YXZ | 6 | XYX |
| 1 | XZY | 4 | ZXY | 7 | YZY |
| 2 | YZX | 5 | ZYX | 8 | ZXZ |

The first axis is applied first. Angles are radians and, for order XYZ, are
equivalent to Blender's `Euler(..., 'XYZ')`. Every Euler controller seen in
the sampled corpora uses order 0 (15,416 controllers in 463 scenes); the
other orders pair the i-th angle with the i-th axis of the order and have not
been checked against a sample. Newer controllers that also carry chunks
`0x204B` and `0x2535` occasionally store 101-104, which looks like 100 plus an
order but is unconfirmed; values outside 0-8 fall back to XYZ and are listed
in the import report.

### Bezier Float keys

| Chunk | Record bytes | Layout |
|---:|---:|---|
| `0x2516` | 20 | time, flags, value, in tangent, out tangent |
| `0x2525` | 28 | as `0x2516`, then in length, out length |

Tangents are value units per tick. As with the vector Bezier keys, the in
tangent points backward in time, so a smooth key stores `in = -out`. Handle
lengths are fractions of the segment duration; `0x2516` implies one third.

Flag bits `7..9` hold the incoming and bits `10..12` the outgoing tangent
type: 0 smooth, 1 linear, 2 step, 3 fast, 4 slow, 5 custom, 6 flat. Stored
tangents are trusted except for linear (recomputed from the neighbouring key
values, since the stored slope can be stale), flat (zero), and step (holds the
segment's start value).

A segment is a two-dimensional cubic Bezier in (time, value). Its time control
points are `t0`, `t0 + out_length * span`, `t1 - in_length * span`, and `t1`;
for one-third handles time is linear in the curve parameter, and otherwise the
evaluator solves for the parameter by bisection.

## Animation key record header

All currently supported key arrays use a fixed record size. Every record starts
with:

```text
offset  size  type       meaning
0       4     int32      time in MAX ticks
4       4     uint32     key flags
8       ...              value
```

The key flags and corroborated interpolation fields are decoded with the key
value. For Bezier keys, outgoing tangent-type bits `10..12` select a step
segment when their value is `2`.

### Supported key layouts

| Chunk | Track | Record bytes | Value at offset 8 | Curve fields |
|---:|---|---:|---|---|
| `0x2513` | Linear Position | 20 | `float32[3]` | None |
| `0x2521` | TCB Position | 64 | `float32[3]` | TCB at 20 |
| `0x2524` | Legacy Bezier Position | 56 | `float32[3]` | In/out tangents at 20/32 |
| `0x2526` | Bezier Position | 80 | `float32[3]` | In/out tangents at 20/32 |
| `0x2514` | Linear Rotation | 24 | `float32[4]` quaternion | None |
| `0x2522` | TCB Rotation | 92 | `float32[4]` quaternion | TCB at 24 |
| `0x2515` | Linear Scale | 36 | `float32[7]` scale/axis | None |
| `0x2523` | TCB Scale | 112 | `float32[7]` scale/axis | TCB at 36 |
| `0x2519` | Legacy Bezier Scale | 92 | `float32[7]` scale/axis | In/out tangents at 36/64 |
| `0x2528` | Bezier Scale | 148 | `float32[7]` scale/axis | In/out tangents at 36/64 |

Every TCB block is five `float32` values in this order:

```text
tension, continuity, bias, ease-in, ease-out
```

Bezier position tangents are value units per MAX tick. Bezier scale tangents
use value units per second. The evaluator converts both to cubic control
points for the segment duration. Remaining record fields include caches and,
for some Bezier variants, weighted-handle data whose semantics are not yet
fully reconstructed.

A payload must be an exact multiple of its record size. Rejecting malformed
lengths prevents one incorrect layout guess from shifting every later key.

Records are stable-sorted by tick. When duplicate ticks occur, the last record
at that tick is retained.

## Scene timing

MAX time uses 4800 ticks per second. BlenderMax has confirmed a `Config`
container `0x20B0` with little-endian signed 32-bit children:

| Chunk | Meaning |
|---:|---|
| `0x0010` | Frames per second |
| `0x0050` | Active-range start tick |
| `0x0060` | Active-range end tick |
| `0x0070` | Current tick |

Frame conversion is:

```text
ticks_per_frame = 4800 / fps
frame = tick / ticks_per_frame + frame_offset
```

Implausible FPS values and reversed ranges are rejected.

## Current evaluation model

BlenderMax currently evaluates:

- Linear position and scale by component-wise linear interpolation.
- Position XYZ, Euler XYZ, and Scale XYZ float tracks, including weighted
  Bezier Float handle lengths. Euler samples are converted to quaternions.
- Bezier position and scale with cubic control points reconstructed from the
  stored incoming and outgoing tangent slopes. Step outgoing tangents hold the
  preceding value.
- TCB position and scale with non-uniform Hermite tangents derived from
  tension, continuity, and bias, plus the stored ease-in/ease-out time warp.
- Linear rotation with quaternion spherical interpolation and TCB rotation
  with spherical quadrangle interpolation using TCB-derived controls.
- Missing components from the static source transform.
- Source-key sampling at the union of animated component key times, or baked
  sampling at every source frame.

The transform at each sample is rebased from the sampled source anchor into
the imported object's target anchor:

```text
target = target_anchor * inverse(sampled_source_anchor) * source_sample
```

Successive output quaternions are sign-adjusted when their dot product is
negative, avoiding discontinuities caused by equivalent `q` and `-q`
representations.

### Fidelity limitations

**Bake Every Frame** evaluates the supported Bezier and TCB fields before
writing Blender keys. **Source Keys** intentionally writes only the native key
times and uses linear Blender interpolation, so it preserves values and timing
but not nonlinear segment shapes.

Weighted handle lengths are applied to Bezier Float keys only; the vector Bezier
Position and Scale layouts still use one-third handles. TCB rotation uses the
absolute key quaternions; the stored relative angle-axis metadata needed to
retain explicit multi-revolution segments is not evaluated. For animated scale,
tangent/TCB interpolation applies to the three scale values; the scale-axis
quaternion follows the eased segment parameter before Blender matrix
decomposition.

## Character Studio Biped

Biped object and controller classes are detectable, and a static transform can
sometimes be recovered through referenced subcontrollers. Full animation is
not decoded. Biped parts that are Character Studio Physique links are placed
at the transform Physique saved for them at initialization (see
[Character Studio Physique](scene-data.md#character-studio-physique)).

The main obstacle is a proprietary monolithic subanimation stream rather than
the ordinary PRS key arrays documented above. It must not be scanned for
ordinary key chunk IDs without structural evidence; coincidental byte patterns
would produce plausible but invalid motion.

Structure observed so far (format versions 2, 5, 6, 9 and 10):

- Every key lives in private chunks of the Biped master controller
  (`0x9155`). BipSlave (`0x9154`), Vertical/Horizontal/Turn (`0x9156`) and
  Footsteps (`0x3011`) controllers only reference it, also in Max 9+ files.
- `0x0101` holds the Biped format version as an int32. `0x0110` lists the
  scene-chunk indices of the Biped's nodes; `0x0100` holds link counts.
- Key tracks are chunk pairs `0x0134`/`0x0135` through `0x013E`/`0x013F`.
  The key chunk starts with the key count and an int32 `2`, followed by
  fixed-size key records: 276 bytes in version 2, 280 in version 6, 880 in
  version 10. The paired timing chunk has a 16-byte header (count first) and
  one 40-byte record per key: int32 tick time, int32 key index, and the TCB
  tension/continuity/bias values (25 by default).
- Key records contain several unit quaternions, IK target points stored with
  `w = 1`, and a plane normal. Compared with exported per-frame skeletons, the
  quaternions match neither the node's local rotation nor its world, center
  of mass or pelvis-relative rotation at the key time, so they are expressed
  in Biped's internal limb frames.

## Research priorities

1. Establish active-controller selection rules for list controllers.
2. Decode the position, orientation, path and look-at constraints and their
   target references.
3. Solve IK chains whose movement comes only from the goal, and establish how a
   Link Constraint with several targets is stored.
4. Decode and validate weighted handle lengths on vector Bezier keys.
5. Preserve TCB rotation relative angle-axis and multi-revolution segments.
6. Characterize Biped subanimation framing with controlled synthetic files.
7. Preserve animated affine shear through a matrix-capable representation or
   a documented approximation.
