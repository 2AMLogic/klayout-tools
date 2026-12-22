# Dense-routed GF180 fixture for the Metal1 enclosure rules

Issue #9785 speeds up `metal1.enclosing.contact.1` (CO.6, 5 nm) and
`metal1.enclosing.via1.1` (V1.3a, 0 nm). #9797 landed the reduction and its
geometry tests; the operator ruling of 2026-12-21 accepts a generated
dense-routed fixture for the live half, since the reported ~51 MB layout is
not available. `generate_gf180_dense_routed.py` is that fixture's generator.

| Acceptance criterion of #9785 | Status |
|---|---|
| Deterministic, configurable fixture generator; invocation, parameters, output hash, top cell and DBU recorded; the GDS stays out of the repo | Met: see below |
| Paired live run: baseline reaches the 3600 s whole-job cap on the two Metal1 rules, optimized full deck returns a complete report within it | **Not met.** This fixture family costs the plain primitive about 5 us per cut, 25x less than `die_top`; a layout large enough to exhaust the cap cannot be checked by the optimized deck in an hour either. The paired-run harness is in place and validated on the batch runner (below; a 10 x 10 pair finished in 96 s and 87 s); the fixture does not yet reproduce the slow case |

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
- On `die_top` (`blocks/gf180-efuse-otp`, `layout/die_top.gds`) the same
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
layout, which this generator does not draw.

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
the tarball, image and cap. The submit below is the shape both recorded pairs
took; the acceptance run changes the fixture parameters and `--timeout 3600`,
and omits `--rules`:

```
infra/aws/repo-script-submit.py --source-dir <checkout> --commit <sha> \
  --script benchmarks/drc/generate_gf180_dense_routed.py \
  --shard "run --variant baseline <parameters>" \
  --shard "run --variant optimized <parameters>" \
  --output out/drc_report.json --output out/drc_trace.log \
  --output out/fixture_record.json \
  --repo 2AMLogic/klayout-tools --issue 9785 --requirements '' \
  --image-profile heavy --timeout 3600 --wait-for-capacity 600 --no-wait --out ./run
```

### Pair at scale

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

### Smoke pair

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

## Next step

A fixture that reproduces the cap has to carry `die_top`'s cluster shape --
few cuts per cluster of non-box conductor polygons -- while staying inside
the reduction's gate, or the gate has to be widened for it. Either way the
run above is the acceptance harness; it needs only a fixture whose baseline
leg is killed at the cap.
