# Dense-routed GF180 fixture for the Metal1 enclosure rules

Issue #9785 speeds up `metal1.enclosing.contact.1` (CO.6, 5 nm) and
`metal1.enclosing.via1.1` (V1.3a, 0 nm). #9797 landed the reduction and its
geometry tests; the operator ruling of 2026-12-21 accepts a generated
dense-routed fixture for the live half, since the reported ~51 MB layout is
not available. `generate_gf180_dense_routed.py` is that fixture's generator.

| Acceptance criterion of #9785 | Status |
|---|---|
| Deterministic, configurable fixture generator; invocation, parameters, output hash, top cell and DBU recorded; the GDS stays out of the repo | Met: see below |
| Paired live run: baseline reaches the 3600 s whole-job cap on the two Metal1 rules, optimized full deck returns a complete report within it | Met on the `die_top` fixture (below): two copies, baseline killed at the cap after 730 s and 692 s on the two plain checks, optimized deck complete in 3173 s. Not met on the drawn tile: it costs the plain primitive about 5 us per cut, 25x less than `die_top` (the two earlier pairs on it are recorded below) |

## Generator

```
benchmarks/drc/generate_gf180_dense_routed.py generate \
    --array-rows 20 --array-cols 20 -o dense_routed.gds
```

Writes a GDSII stream with DBU 0.001 um (1 nm) whose top cell
`dense_routed_top` is an array of one tile, `dense_routed_tile`. A tile holds
`--rows` horizontal Metal1 (`34/0`) wires at `--wire-pitch`. Each wire
alternates a contact segment -- `--contacts-per-segment` Contact (`33/0`)
squares at `--contact-pitch`, `--contact-enclosure` on every side -- with a
via segment -- `--vias-per-segment` Via1 (`35/0`) squares at `--via-pitch`
under `--via-enclosure` of Metal1 and a Metal2 (`36/0`) landing of
`--metal2-enclosure`. Segment counts draw from `--seed`. On each wire, `--jog`
sets the y offset (in DBU) of all contact segments after the first. The stream
carries no timestamps, so the same arguments give the same bytes. Every default
is legal for the deck's own rules at these layers: the default fixture is `clean`.

The record on stdout holds the parameters, the output sha256 and size, the
top cell, the DBU, the tile extent and the shape counts per layer, both per
tile and recursive.

Reference fixture (defaults plus `--array-rows 20 --array-cols 20`):

| | |
|---|---|
| Output | 2,429,166 bytes, sha256 `6902b1356f59aea951d7d10224912c4c014eece9c057802a127d0d218e3a148f` |
| Top cell, DBU | `dense_routed_top`, 0.001 um |
| Tile extent | 420,920 x 24,000 dbu, 400 tiles |
| Recursive shapes | Contact 7,940,800; Metal1 1,600,000; Metal2 800,000; Via1 4,840,000 |

The stream is not committed; regenerate it with the command above.

All three verbs need `klayout.db`. Started by a Python without it (a batch
image's system `python3`), the script runs itself once more under the
interpreter behind the `klt` on `PATH`, with the checkout's `src` first on
`PYTHONPATH`. The launcher names that interpreter on its `#!` line, by
absolute path or as `#!/usr/bin/env python3` (also `env -S python3 ...`),
which is looked up on `PATH`. A `klt` that `uv` or `pip` installed under a
venv path too long for a `#!` line or holding a space starts with `#!/bin/sh`
instead; its second line, `'''exec' PYTHON "$0" "$@"`, is read the same way
and the shell is never started. Only an executable named `python`, `python3`
or `python3.N` (ABI letters such as `t` may follow the version) that imports
`klayout.db` in a probe is started (`klt_interpreter.py`). A `klt` that is
compiled, any other shell wrapper (a `uv venv --relocatable` launcher among
them, as the shell computes its path) or unreadable, an `env` line with
options or `NAME=value` words, or a Python that is missing or lacks
`klayout`, ends the run with a one-line message and exit 1: start the script
with a Python that has `klayout`.

### Fixture derived from `die_top`

```
benchmarks/drc/generate_gf180_dense_routed.py generate \
    --source blocks/gf180-efuse-otp/output/die_top.gds --array-cols 2 \
    -o die_top_x2.gds
```

`--source` replaces the drawn tile with the cell tree of an existing layout:
the tree is copied once into the stream and arrayed `--array-rows` x
`--array-cols` times under the same top cell, `--copy-gap` dbu apart (default
50,000), so no copy touches or overlaps another. The array dimensions and gap
must each be at least 1. The source's DBU is preserved. `--source-top` names
the cell when the layout has more than one top cell, and its tree must not
contain a cell named `dense_routed_top`. The other tile parameters are
ignored. Nothing new is committed: the source is the routed block #9797
measured, whose cluster shape the drawn tile cannot reproduce (below), and the
output is 108 bytes larger than it. The record names the source by sha256 and
git blob, records the generator's OS, architecture and KLayout version, and
gives `copy_shapes` (one copy, recursive) and `recursive_shapes` (the whole
array) on every layer that carries shapes.

Reference fixture (the command above, Linux x86_64, KLayout 0.30.14):

| | |
|---|---|
| Source | `blocks/gf180-efuse-otp/output/die_top.gds`: git blob `028ab1e5d093e24996beb9406326647c06cbdac1`, sha256 `4ac6db8ff0cf56a8bce3af26c85e6bd3d16b38e7a3de44b9d314dec6689580c0`, 18,466,594 bytes, top `die_top`, DBU 0.001 um, extent 1,936,000 x 2,531,000 dbu, 1,085 cells |
| Output | 18,466,702 bytes, sha256 `7e544eb06825cd5d84aeacc8911c4f5329e111e0c7f5884ecebbb72aa636df24` |
| Top cell, DBU | `dense_routed_top`, 0.001 um |
| Placement | two copies along x at 0 and 1,986,000 dbu; extent 3,922,000 x 2,531,000 dbu |
| Shapes, one copy | Contact `33/0` 2,522,124; Metal1 `34/0` 276,396; Via1 `35/0` 1,073,804; Metal2 `36/0` 94,066 |
| Shapes, array | Contact 5,044,248; Metal1 552,792; Via1 2,147,608; Metal2 188,132 |

Reading the written stream back gives the same array counts, and a second
`generate` on the same platform gives the same bytes. The GDS byte hash is
platform-dependent because KLayout can serialize the copied cell tree in
a different order. On macOS arm64 with KLayout 0.30.14, review reproduced
the same size, placements and recursive shape counts with a stable hash
beginning `534146bf`. For cross-platform verification, use the source hash,
top cell, DBU, placement and per-layer recursive counts as references. The
copied geometry also compares equal to the source on Linux x86_64. To repeat
that check, read both layouts with `klayout.db` and compare their `die_top`
cells with `LayoutDiff().compare(source.cell("die_top"), fixture.cell("die_top"))`.

The Contact and Via1 counts of one copy are the reference input's (issue
#9783); its Metal1 count there, 246,008, differs from the raw recursive count
of 276,396.

## Profiling the fixture

```
benchmarks/drc/generate_gf180_dense_routed.py profile --gds dense_routed.gds
```

loads the stream the way `klt drc` does and times each stage of the two rules
separately. On a `--array-rows 10 --array-cols 10` fixture (1,985,200
contacts, 1,210,000 vias, 3,910 Metal1 polygons with 807,820 hull points),
one process on a shared 16-vCPU host at load 18 (KLayout 0.30.14, Python
3.13):

| Stage | `metal1.enclosing.contact.1`, d = 5 | `metal1.enclosing.via1.1`, d = 0 |
|---|---|---|
| merge conductor / cuts | 1.0 s / 5.7 s | 1.0 s / 2.7 s |
| plain facing-edge check | 10.5 s (5.3 us per cut) | 6.2 s (5.2 us per via) |
| containment subtraction | 2.7 s | 2.4 s |
| reduction probe | 1.6 s | 1.5 s |
| reduction operands | 1.6 s | 1.9 s |
| reduced facing-edge check | 0.0 s | 0.0 s |

Both rules report no edge pair on either route and `reduction_pays` is true
for both. The plain primitive is the largest stage, as on `die_top`, but at
5 us per cut: reaching the 3600 s cap on these two rules alone would need
about 700 million cuts, and every other rule on the Contact and Via1 layers
pays a merge of the whole layer, so the optimized deck could not finish that
layout either.

## Why this family is cheap and `die_top` is not

`Region.enclosing_check` is a KLayout local operation (v0.30.14,
`dbRegionLocalOperations.cc`): the conductor polygons are the subjects, the
cuts within `d` of a subject's bounding box are its intruders, and subjects
that touch bounding boxes or share an intruder form one cluster. Per cluster
the edges of the subjects and of every intruder are entered into a scanner,
after an edge merge for any cluster that is not a single box. The cost is
therefore a fixed amount per cluster plus a small amount per edge, and it is
high only where clusters hold few cuts.

- In this fixture every wire is one cluster holding thousands of cuts, so
  the per-cluster cost is spread over all of them.
- On `die_top` (`blocks/gf180-efuse-otp/output/die_top.gds`) the same
  primitive measured 33 us per contact in a 483 x 631 um window (5,120
  contacts, 632 Metal1 polygons), and 8 to 16 us for one polygon with one
  contact on its own; the same contacts inside the polygons' bounding boxes
  cost 2 us each. #9797 measured 323 s for the whole layout, 136 us per
  contact.

The reduction's own gate makes the difference structural: it reduces only
while the conductor has at most 1.5 hull points per cut, which forces at
least three or four cuts into every small cluster. A fixture that passes the
gate can spend at most a few tens of microseconds per cut in the plain
primitive, short of the several hundred that the reported layout and
`die_top` reach. The slow case needs the cluster shape of a real routed
layout, which is what `--source` supplies.

## Scaling of the plain primitive on the `die_top` fixture

```
benchmarks/drc/generate_gf180_dense_routed.py run --variant baseline \
    --source blocks/gf180-efuse-otp/output/die_top.gds --array-cols 1|2 \
    --rules metal1.enclosing.contact.1 --output-dir out
```

One shard per copy count, so the contact rule's plain facing-edge check is
timed alone on each operand size. Group `rs-20261222T021604Z-6ff70ee3`, tree
`6ff70ee3c27c8bb43057905b8d9df1e2c17169b0`, tarball sha256
`feb32fb9fc787926a3da303477d4f14722d1d0b29e89c454f0ea732d99eee047`, heavy
image `ami-0acb2e711dd62cf72` (Linux x86_64), KLayout 0.30.14, image package
`klt` `0.10.10.dev1+gf837457e21ca`, cap 1500 s, deck content
hash
`sha256:51626a28a93bbd1af90cb9d1192bbff85cb3d090e713038301eed79ed408b334`:

| | one copy | two copies |
|---|---|---|
| Job | `rs-20261222T021604Z-6ff70ee3-s00` | `rs-20261222T021604Z-6ff70ee3-s01` |
| Instance | Spot `m7i.4xlarge`, `us-east-1c`, `i-0ac18f421f7b82251` | Spot `m7i.4xlarge`, `us-east-1c`, `i-06ab1495627036cfd` |
| Terminal state | `done`, exit 0, 0 retries | `done`, exit 0, 0 retries |
| Whole job / `klt drc` | 456 s / 431.3 s | 794 s / 779.4 s |
| `metal1.enclosing.contact.1` | 425.1 s (plain primitive) | 768.4 s (plain primitive) |
| Fixture | 18,466,678 bytes, sha256 `c9586671c3eec6f0cca027ce8a2c8c8b0c1baa46d6eab92e07871a09c5047ff3` | 18,466,702 bytes, sha256 `7e544eb06825cd5d84aeacc8911c4f5329e111e0c7f5884ecebbb72aa636df24` |
| Report | `clean_partial`, 0 violations, `metal1.enclosing.contact.1` checked | the same |

Twice the shapes cost 1.81x the time, so both copies are evaluated and the
scaling is a little below linear. The one-copy stream is the `die_top` tree
under `dense_routed_top` with a single instance; the two-copy stream is the
reference fixture above, byte-identical to a local Linux x86_64 `generate`
with KLayout 0.30.14. The one-copy hash is platform-dependent as well (macOS
arm64 review: `0f76320e...`). #9797
measured the same primitive at 349.8 s for one copy on 2026-12-10 (KLayout
0.30.13); today's one-copy run is 22 % slower, so the acceptance pair below
was sized from today's numbers: the other rules of the optimized deck took
1,491 s for one copy in #9797 (1,511 s less the two Metal1 rules), so with a
scaling factor `s` the two-copy baseline projects to `1,491 s x s + 768 s +
728 s` and the optimized deck to `1,491 s x s + 36 s`; `s` between 1.8 and
2.0 gives 4,180 to 4,480 s against 2,720 to 3,020 s.

## Paired run on the batch runner

```
benchmarks/drc/generate_gf180_dense_routed.py run --variant baseline|optimized \
    [--gds fixture.gds | <generator parameters>] --output-dir out
```

generates the fixture when `--gds` is absent, then runs `klt drc --deck
gf180mcu` in-process on the full deck and writes `out/drc_report.json` (the
`klt drc` report), `out/drc_trace.log` and `out/fixture_record.json`.
`baseline` hands the two Metal1 enclosure rules the plain facing-edge
primitive on the full operands and leaves every other rule, and the whole
`optimized` variant, on the code under test. Both variants trace the two
rules to the log as they start and finish, so a run killed at the job cap
still names the rule it was in. The log's first lines record which
`klayout_tools` package ran and the job's `RS_COMMIT` and `RS_SRC_SHA256`.

Both variants of a pair are shards of one `repo-script` group, so they share
the tarball, image and cap. The submit below is the acceptance run's: the two
legs on the full deck without `--rules`, and a third shard that times the via
rule's plain primitive alone for attribution (the contact rule's is in the
scaling run above).

The submit script is part of external batch-runner infrastructure. Running
the pair incurs about two Spot `m7i.4xlarge` instance-hours of paid compute,
plus the attribution shard. The local `generate` and `run` commands can be
used from this repository alone.

```
infra/aws/repo-script-submit.py --source-dir <checkout> --commit 6ff70ee3c \
  --script benchmarks/drc/generate_gf180_dense_routed.py \
  --shard "run --variant baseline --source blocks/gf180-efuse-otp/output/die_top.gds --array-cols 2 --output-dir out" \
  --shard "run --variant optimized --source blocks/gf180-efuse-otp/output/die_top.gds --array-cols 2 --output-dir out" \
  --shard "run --variant baseline --source blocks/gf180-efuse-otp/output/die_top.gds --array-cols 2 --rules metal1.enclosing.via1.1 --output-dir out" \
  --output out/drc_report.json --output out/drc_trace.log \
  --output out/fixture_record.json \
  --repo 2AMLogic/klayout-tools --issue 9785 --requirements '' \
  --image-profile heavy --timeout 3600 --wait-for-capacity 600 --no-wait --out ./run
```

### Acceptance pair

Two copies of `die_top` (the reference fixture above), cap 3600 s, full
curated deck, no `--rules`. Group `rs-20261222T023242Z-6ff70ee3`, tree
`6ff70ee3c27c8bb43057905b8d9df1e2c17169b0` (the scaling run's), tarball
sha256 `feb32fb9fc787926a3da303477d4f14722d1d0b29e89c454f0ea732d99eee047`,
heavy image `ami-0acb2e711dd62cf72` (Linux x86_64), KLayout 0.30.14, image
package `klt` `0.10.10.dev1+gf837457e21ca`, deck content hash
`sha256:51626a28a93bbd1af90cb9d1192bbff85cb3d090e713038301eed79ed408b334`.
All three shards generated the same stream (sha256 `7e544eb0...`, 18,466,702
bytes; 5,044,248 Contact, 552,792 Metal1, 2,147,608 Via1 shapes), and each
trace log names `klayout_tools` from the job's `src/` with that
`RS_COMMIT`.

| | baseline (`-s00`) | optimized (`-s01`) |
|---|---|---|
| Job | `rs-20261222T023242Z-6ff70ee3-s00` | `rs-20261222T023242Z-6ff70ee3-s01` |
| Instance | Spot `m7i.4xlarge`, `us-east-1c`, `i-0836d61e14e4aa784` | Spot `m7i.4xlarge`, `us-east-1d`, `i-0ecc477042317ff09` |
| Terminal state | `timeout`, "job exceeded 3600s", exit 124, 0 retries | `done`, exit 0, 0 retries |
| Whole job / `klt drc` | 3587 s at the kill / not returned | 3183 s / 3172.6 s |
| `metal1.enclosing.contact.1` | 730.1 s (plain primitive) | 29.9 s |
| `metal1.enclosing.via1.1` | 692.4 s (plain primitive) | 13.7 s |
| The 20 other rules up to `metal5.enclosing.via4.1` | 1629.0 s | 1620.3 s |
| `metal1.space.1` and the rest | killed inside `metal1.space.1` | 1508.2 s |
| Report | none: `klt drc` was killed before writing it | `clean`, 0 violations, 92 rules checked, 36 skipped for absent layers, 0 unchecked |

The baseline emitted the timing of both Metal1 rules before the cap took
it: 1,423 s together against 44 s in the optimized deck, while the other
twenty rules it finished agree with the optimized leg within 1 % (1,629 s
against 1,620 s). The cap was reached inside `metal1.space.1`, the next
rule. Without the two plain checks the baseline would have entered that rule
at about 1,664 s of `klt drc` and finished at 3,173 s like the optimized
deck; with them it needs about 4,552 s. The rules after that point (1,508 s)
are the optimized leg's times, not the baseline's, which ran none of them.
The rest of the optimized deck scales at 2.10x (3,129 s for two copies
against #9797's 1,491 s for one), so its margin to the cap was 417 s.

The third shard timed the via rule's plain primitive on its own:
`rs-20261222T023242Z-6ff70ee3-s02`, Spot `m7i.4xlarge`, `us-east-1b`,
`i-054236ebf223fff2b`, `done`, exit 0, 0 retries, 746 s whole job, 728.3 s
for `metal1.enclosing.via1.1`, `clean_partial` with that rule checked. With
the scaling run's 768.4 s for the contact rule it records both plain
timings measured alone; the in-deck baseline timings are both 5 % lower.

### Pair at scale on the drawn tile

A 10 x 10 array (1,985,200 contacts, 1,210,000 vias), cap 1200 s, tree
`f1d578293abd47c417939eb0257f5b80d37a0acf`, tarball sha256
`5a2d432ea44a11d5a4f8d962357627d7a8af11d83d13e7f2095f7cbe06c59561`,
fixture sha256
`4a1318e76dd13fe4ca2cbba85f1c84f9d493509343efb614d9aa18616560b733`, deck
content hash
`sha256:7c0dac6079468624089ff27ed55de0b45b9718653d7798c26fff1833df1f848c`,
heavy image `ami-0acb2e711dd62cf72`, KLayout 0.30.14.

| | baseline | optimized |
|---|---|---|
| Job | `rs-20261221T195708Z-f1d57829-s00` | `rs-20261221T195936Z-f1d57829-s00` |
| Instance | Spot `m7i.4xlarge`, `us-east-1a`, `i-00fb0f433773dc29d` | Spot `m7i.4xlarge`, `us-east-1c`, `i-0263f8620538dfbb5` |
| Terminal state | `done`, exit 0, 0 retries | `done`, exit 0, 0 retries |
| Whole job / `klt drc` | 96 s / 76.7 s | 87 s / 67.6 s |
| `metal1.enclosing.contact.1` | 16.9 s (plain primitive) | 10.9 s |
| `metal1.enclosing.via1.1` | 9.2 s (plain primitive) | 7.9 s |
| `contact.space.1`, `metal2.enclosing.via1.1` | 11.1 s, 9.7 s | 10.5 s, 9.3 s |
| `contact.width.1`, `via1.space.1`, `contact.ongrid.1` | 6.9 s, 6.0 s, 5.1 s | 6.7 s, 5.6 s, 5.0 s |
| Report | `clean`, 0 violations, 15 rules checked, 113 skipped | the same; `rule_counts`, `violations` and `rules_checked` equal |

Both legs finish far under the cap. The optimized rules keep most of their
time because on this family a rule's cost is its own region build and merge:
the profile above shows the reduced check at 0.0 s beside a 5.7 s contact
merge. The optimized leg is its own one-shard group: the fleet's vCPU budget
refused the baseline group's second shard, so it was submitted separately
with the same tree, image, cap and parameters.

### Smoke pair on the drawn tile

| | baseline (`-s00`) | optimized (`-s01`) |
|---|---|---|
| Job | `rs-20261221T193834Z-7f5eaf41-s00` | `rs-20261221T193834Z-7f5eaf41-s01` |
| Terminal state | `done`, exit 0, 18 s, 0 retries | `done`, exit 0, 22 s, 0 retries |
| Instance | Spot `m7i.4xlarge`, `us-east-1a`, `i-09db2408002e71497` | Spot `m6i.4xlarge`, `us-east-1d`, `i-013e9bfdec80ccf84` |
| Two Metal1 rules | plain primitive on the full operands (trace log) | code under test, unchanged (2,382 contacts is below the probe's 2,000-cut sample, so this fixture takes the plain route)
| Report | `clean`, 0 violations, 15 rules checked, 113 skipped for absent layers | the same |

Group `rs-20261221T193834Z-7f5eaf41`, tarball sha256
`9269a11b3810f7c54b2e0d6599940d4600ce54ba7f345e69114d7252ecc73576` (the
tree at `7f5eaf418`, before its rebase), heavy image `ami-0acb2e711dd62cf72`, KLayout 0.30.14
on both instances. Each shard generated the same stream (sha256
`6b6b80c6a5a0d3cc`, 48,814 bytes; 2,382 Contact, 480 Metal1, 240 Metal2 and
1,452 Via1 shapes). The trace log names the code that ran:
`klayout_tools` loaded from the job's `src/`, not the image's install. The
report's `provenance.klt_version` and `klt_git_commit`
(`0.10.10.dev1+gf5849a0eafc2`) are the image's package metadata, so the
identity of the code under test is the trace log's `RS_COMMIT` and
`RS_SRC_SHA256`, not those two fields. A first group,
`rs-20261221T193327Z-7f5eaf41`, failed in 12 s because its shard arguments
lacked the `run` verb. The pair ran the harness as it stood at `7f5eaf418`;
the pair at scale above ran the harness in this tree.
