# File structure and chunks

## Status

The OLE container and chunk framing are **confirmed** for the variants handled
by BlenderMax. The semantic meaning of many class-specific payloads remains
version-dependent or unknown. What the importer does with these structures is
described in [how BlenderMax imports a `.max` file](how-import-works.md).

## OLE Compound File container

A native `.max` file begins with the standard Compound File Binary signature:

```text
D0 CF 11 E0 A1 B1 1A E1
```

BlenderMax reads the normal CFB header, FAT, DIFAT, MiniFAT, directory, and
UTF-16LE directory-entry names. Relevant implementation details are in
`ImportMaxFile` in [`source/import_max.py`](../source/import_max.py).

Observed container properties:

- The CFB header is 512 bytes.
- Sector size is `2 ** sector_shift`; common CFB variants use 512-byte or
  4096-byte sectors.
- Mini sectors use `2 ** mini_sector_shift`.
- Streams smaller than the CFB cutoff, normally 4096 bytes, use the MiniFAT.
- Directory entries are 128 bytes and store UTF-16LE names.
- Stream lookup is case-insensitive.
- A missing named stream must be treated as missing. Falling through to a
  neighboring directory entry can make unrelated bytes appear to parse
  successfully.

The field named `dll_version` in the current parser comes from the CFB header's
major-version position. It describes the compound-file implementation, not
the 3ds Max product release. Researchers should not use it as a MAX-version
identifier; see [which release saved a file](#which-release-saved-a-file).

## Common named streams

The following streams have been observed and are read by the importer:

| Stream | Purpose | Status | Required by the importer |
|---|---|---|---|
| `ClassDirectory3` | Per-file class table, 3ds Max 3 and later | Confirmed | One of the three |
| `ClassDirectory2` | The same table in older files | Confirmed | One of the three |
| `ClassDirectory` | The same table in the oldest files | Confirmed | One of the three |
| `Scene` | Serialized object graph | Confirmed in part | Yes |
| `Config` | Scene timing and other global configuration; see [scene timing](animation.md#scene-timing) | Confirmed in part | Yes |
| `ClassData` | Additional serialized class data | Tentative | Yes, but its content is not used |
| `VideoPostQueue` | Video-post configuration | Parsed, semantics mostly unknown | Yes, but its content is not used |
| `DllDirectory` | Plug-in/DLL names referenced by class entries | Confirmed in part | No |
| `FileAssetMetaData2`, `FileAssetMetaData3` | Asset GUID to path table (3ds Max 2010 and later); see [texture paths](scene-data.md#texture-paths) | Confirmed | No |

These streams have been seen too, but are not read:

| Stream | Content |
|---|---|
| `\x05SummaryInformation`, `\x05DocumentSummaryInformation` | Standard OLE document properties; the second one names the [release that saved the file](#which-release-saved-a-file) |
| `ScriptedCustAttribDefs` | Custom attribute definitions, going by its name; **unverified** |
| `SaveConfigData` | **Unknown** |
| `ThumbnailImage` | Preview image, going by its name; **unverified** |

The presence and directory order of streams are not stable. Look a stream up by
its name, never by its position. The importer makes one exception: in a file
without a `FileAssetMetaData` stream it reads the entry at directory index 10 or
11 as an older asset table. That is a heuristic, not a documented rule.

Exactly one class-directory variant may be present. BlenderMax probes
`ClassDirectory3`, then `ClassDirectory2`, then `ClassDirectory`. A parser
must distinguish "stream absent" from "stream exists but is malformed"; a
malformed preferred stream should not silently fall back to another name.

### Which release saved a file

`\x05DocumentSummaryInformation` holds the version as text, among the document
properties. BlenderMax does not read it, because it chooses decoders by the
data it finds, but it is the most direct way to date a sample:

- Older files store it as single-byte text, such as `3D Studio MAX Version: 3.1`
  or `3ds max Version: 5.1`. Later files store UTF-16, such as
  `3ds Max Version: 12.00`.
- All 35 files from versions 12.90 and 13.00 also hold a line such as
  `Saved As Version: 12.00`, which looks like the release whose format was
  chosen when saving. It was not found in the four newer files.

Up to 9 the number is the product name. After that it is the internal version:
10 is 3ds Max 2008, 11 is 2009, 12 is 2010, 13 is 2011, 16 is 2014, and 21 is
2019.

**Observed** on about 3,500 local scenes:

| Version text | Class table | Asset table |
|---|---|---|
| None (122 files) | `ClassDirectory2` (112) or `ClassDirectory` (10) | None |
| 3.0 to 11 | `ClassDirectory3` | None |
| 12.0 to 13.00 | `ClassDirectory3` | `FileAssetMetaData2` |
| 16 and 21.00 | `ClassDirectory3` | `FileAssetMetaData3` |

That the files without a version text come from before 3ds Max 3 is
**inferred** from this table. Versions 6, 14, 15 and 17 to 20 are missing from
the sample, so the release that introduced `FileAssetMetaData3` is **unknown**.

## Chunk framing

MAX streams contain nested chunks. The observed base header is:

```text
offset  size  type     meaning
0       2     uint16   chunk type
2       4     int32    signed total size and container flag
```

The size includes the chunk header. Its sign bit acts as a container marker:

- Positive size: primitive payload.
- Negative size: container whose payload is another chunk sequence.
- Zero 32-bit size: an additional signed 64-bit size follows the six-byte
  header; its sign bit has the same container meaning.

Equivalent decoding logic:

```text
type, signed_size = read("<Hi")
header_size = 6

if signed_size == 0:
    signed_size = read("<q")
    header_size += 8
    total_size = signed_size & 0x7FFF_FFFF_FFFF_FFFF
else:
    total_size = signed_size & 0x7FFF_FFFF

payload = bytes[header_size:total_size]
is_container = signed_size < 0
```

The next sibling begins at `current_offset + total_size`.

### Stream envelope and compression

3ds Max can save a scene compressed. The `Scene` stream is then a gzip member
whose magic number `1F 8B` reads as the root chunk type `0x8B1F`. BlenderMax
unpacks a stream that starts this way when the `uint32` at offset 6 is one of
these values:

| Value | Bytes 6 to 9 |
|---:|---|
| `0x0B000000` | `00 00 00 0B` |
| `0x0A040000` | `00 00 04 0A` |
| `0x8000001E` | `1E 00 00 80` |

In a gzip header those bytes are the upper half of the modification time, the
compression flags and the operating system, so the test recognizes known writers
rather than gzip in general.

The first value is **confirmed**: 5 of 788 sampled 3ds Max 8 scenes have the
header `1F 8B 08 00 00 00 00 00 00 0B`, and all of them import. The other two are
**tentative**. A gzip stream with another header is read as if it were not
compressed and cannot be decoded. When adding a variant, record the original
prefix, the compressed and decompressed lengths, and the release that saved the
file.

## Primitive chunk decoding

Some chunk types have stable primitive interpretations across the contexts
currently supported:

| Chunk types | Current interpretation |
|---|---|
| `0x0340`, `0x0456`, `0x0962`, `0x10A0`, `0x1010`, `0x1230`, `0x4001` | UTF-16LE string |
| `0x1020`, `0x1030`, `0x1050`, `0x1080`, `0x3002`, `0x4003` | One little-endian `uint32` link/value |
| `0x0009`, `0x1040`, `0x2034`, `0x2035` | Sequence of little-endian `uint32` values |
| `0x0103`, `0x0105`, `0x099C`, `0x2500`, `0x3005` | Sequence of little-endian `uint16` values |
| `0x0102`, `0x096A`, `0x096B`, `0x096C`, `0x09ED`, `0x2501`, `0x2503`, `0x2504`, `0x2505`, `0x2511` | Sequence of little-endian `float32` values |
| `0x2510` | Little-endian `float32` values, then one `uint32` |

These interpretations are contextual, not universal. If a payload length is
incompatible with the expected primitive width, preserve it as bytes rather
than truncating it. The reader keeps the raw bytes of every such chunk beside
the decoded value for this reason.

## Class-directory indirection

Scene chunks generally store a small class-table index in their 16-bit chunk
type. `get_class()` resolves that index into the active class directory.

Two class-directory child chunks are currently understood:

| Chunk | Layout | Meaning |
|---|---|---|
| `0x2042` | UTF-16LE string | Human-readable class name |
| `0x2060` | `<I Q I>` | DLL index, combined 64-bit class ID, 32-bit superclass ID |

The combined class ID follows the representation used by BlenderMax:

```text
combined = (Class_ID.PartB << 32) | Class_ID.PartA
```

This allows constants from the 3ds Max SDK to be compared with the 64-bit
values listed in the scene-data documentation.

The DLL index counts the `0x2038` entries of `DllDirectory`, skipping its
leading `0x21C0` version chunk; `-1` (`0xFFFFFFFF`) marks a class built into
3ds Max. Some damaged files lack the stream entirely. DLL names are useful provenance, but
they are not sufficient to decode an object: plug-in versions can serialize
the same class differently.

## Scene references

The `Scene` stream is parsed into one indexed child array. References point
back into this array:

### Positional references: `0x2034`

The payload is a sequence of `uint32` Scene child indices. Order is
class-specific. Missing or invalid entries should remain distinguishable from
index zero.

### Keyed references: `0x2035`

The current decoder treats the first `uint32` as a header value and the
remaining payload as `(key, scene_index)` pairs:

```text
header, key0, index0, key1, index1, ...
```

The exact meaning of the header is **tentative**. The keyed mapping itself is
confirmed for node transform/object/material/layer slots.

## Parser invariants

Researchers extending the decoder should preserve these invariants:

1. Bounds-check every count against the bytes remaining.
2. Reject a chunk whose declared size cannot advance the input offset. The size
   counts the header, so a smaller one is damage; zero-filled data would
   otherwise read as an endless run of empty chunks. BlenderMax ends the sequence
   there, keeps the chunks before it and reports the loss. None of 1,221 intact
   scenes contains such a chunk.
3. Keep unknown payloads as bytes.
4. Resolve class IDs before assigning class-specific meaning to a Scene chunk.
5. Detect reference cycles while traversing object graphs.
6. Treat absent streams, malformed streams, and unsupported classes as three
   different outcomes.
7. Never use a successful OLE parse alone as proof that scene data was
   reconstructed.

## Open questions

- The complete semantics of `ClassData`.
- Which releases and save options write the other two compression headers.
- Whether the version text is present and correct in files written by other
  tools than 3ds Max.
- The layout of the asset table in files without `FileAssetMetaData2` or
  `FileAssetMetaData3`, and how to find it by name.
- The meaning of the first `0x2035` value in all class families.
- Whether primitive type assignments differ in unsupported plug-in payloads.
