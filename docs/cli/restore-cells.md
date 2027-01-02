# `klt restore-cells`

Use the original record order of unchanged macro cells in a copy of a merged
GDSII layout. Run this **after the last rewrite**, including any fill or
patch step. A later read/write through KLayout can reorder elements again.

```bash
klt restore-cells merged.gds --source macro.gds \
  --cell MACRO --cell CHILD -o restored.gds --format json
```

The command replaces each named structure in its existing position, from
`BGNSTR` through `ENDSTR` inclusive. This copies the source timestamps as
well as the elements. Everything else, including the library records,
unselected cells and trailing zero padding, keeps the merged file's bytes.
For example, if both `MACRO` and `CHILD` reference `VIA`, the command above
keeps both references and leaves the merged `VIA` definition alone.
Repeat `--cell` for every structure whose order matters.

## Checks before publication

- Both inputs must be uncompressed GDSII with the same physical database
  unit (metres per database unit in `UNITS`) and ASCII structure names.
  Each selected name must occur exactly once in each file. Case matters.
- Each selected cell must have the same complete element records, including
  properties and duplicate counts, in any order. A changed shape, renamed
  reference or even a different encoding of equivalent geometry fails this
  check. It catches differences the reader can lose, such as a half-unit
  path extension.
- KLayout compares the entire merged layout with the staged copy using
  `LayoutDiff().compare(before, after, 0, 0)`. This covers every top cell and
  the hierarchy at zero tolerance. Flattening could hide a lost reference
  where two paths place a via at the same location.

Use a separate `-o` / `--output` path ending in `.gds`, `.gds2`, `.gdsii`
or `.str`. The parent directory must exist, including for a symbolic link's
target. The command checks the output against both input paths and the
files it read, even if an input was renamed during verification. An existing
output must be a writable regular file. The command replaces it atomically,
preserving ownership, permission bits and Linux access ACLs. If it cannot
preserve access, it leaves the existing file in place. Identical inputs
produce identical bytes.

## Report and exit codes

Exit `0` writes the copy and prints a text summary by default. With
`--format json` the version 1 report echoes the paths as supplied and
lists the distinct selected cells in request order.

```json
{
  "schema_version": 1,
  "file": "merged.gds",
  "source": "macro.gds",
  "output": "restored.gds",
  "cells": ["MACRO", "CHILD"]
}
```

Exit `1` reports a failed check or file error on stderr and leaves any
previous output intact. Exit `2` indicates a command-line usage error.

For a native deck that supports both modes, [compare deep and flat
findings](drc.md#macro-record-order) on each file. A successful restore
establishes layout equivalence only. It gives no DRC clearance.
