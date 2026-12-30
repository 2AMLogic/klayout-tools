# Packaged ASAP7 DRC deck: runtime profile on a flat routed block

Issue [#12297](https://github.com/2AMLogic/klayout-tools/issues/12297): a
large routed stream that an older `decks/asap7.drc` finished in 1,379 s did
not finish in 6,000 s with the deck profiled on 2026-12-30. Optimizing four
via enclosure rules subsequently reduced median wall time on the tracked
routed slice by 61.8%. See the [paired measurements](#via-enclosure-optimization).

## Verdict

**Four via enclosure rules that the older deck does not have account for the
whole slowdown.** The 0.25 nm check grid
([#12232](https://github.com/2AMLogic/klayout-tools/issues/12232)) does not
measurably change the runtime on this fixture.

| Rule | Added by | Seconds (`6368c0a0`) |
| --- | --- | ---: |
| `V1.M1.EN.1` | [`74f6cfc85`](https://github.com/2AMLogic/klayout-tools/commit/74f6cfc85) | 75.0 |
| `V1.M2.EN.2` | [`3003399e3`](https://github.com/2AMLogic/klayout-tools/commit/3003399e3) | 35.7 |
| `V0.M1.EN.1` | [`3003399e3`](https://github.com/2AMLogic/klayout-tools/commit/3003399e3) | 19.7 |
| `V2.M3.EN.2` | [`3003399e3`](https://github.com/2AMLogic/klayout-tools/commit/3003399e3) | 2.0 |

The 263 rules present in all three decks take 40.7 s, 40.4 s and 42.0 s. The
nine rules added since the old deck take 133.2 s in `978720e3` and 132.5 s in
`6368c0a0`, all but a second or so of it in the four above. The time is in `Region#enclosing(via, d, projection)`
called on a whole merged metal layer in flat mode: `V1.M1.EN.1` makes two such
calls (36.0 s and 34.4 s), and the helper the three end-cap rules share makes
one each (13.4 s for V0 by M1, 28.3 s for V1 by M2).

All four ids are in `asap7_execution.FLAT_RULES`, so a hierarchical run reads
their layers flat as well. That fits the report that the hierarchical run also
timed out; hierarchical mode was not timed here.

## Fixture

The reporter's stream is not available. The substitute is the tracked routed
slice `blocks/asap7-ucie-phy/output/slice_routed.gds`, flattened.

| Property | Value |
| --- | --- |
| Source SHA-256 | `1183fa3e203186d06a7caf27fefd87eadac5bdd9ccf26259ba736003e29dfd1f` |
| Flattened SHA-256 | `d06c0724fa248af89c0b1a6a041fcf079cf9972c3955844d187de0213257a405` |
| Top cell / cells | `slice` / 1 |
| Database unit | 0.001 um |
| Shapes, all layers | 1,053,357 |
| V0 / M1 / V1 (18/0, 19/0, 21/0) | 111,772 / 72,261 / 108,803 |
| M2 / V2 / M3 (20/0, 25/0, 30/0) | 45,098 / 17,372 / 34,523 |

```python
import klayout.db as kdb

layout = kdb.Layout()
layout.read("blocks/asap7-ucie-phy/output/slice_routed.gds")
layout.top_cell().flatten(True)
options = kdb.SaveLayoutOptions()
options.format = "GDS2"
options.gds2_write_timestamps = False
layout.write("slice_flat.gds", options)
```

It is about 1/23 of the reporter's 24 million polygons. It shows the same
slowdown in kind (4x here, more than 4.3x reported); it does not predict the
reporter's absolute times, and how the cost grows with size was not measured.

## Method

KLayout 0.30.12, one shared 16-vCPU / 30 GiB host, the three runs one after
another, single-threaded, `execution_mode=flat`, 1,800 s cap (none reached).

| Label | Deck SHA-256 prefix | Source |
| --- | --- | --- |
| Old baseline | `08dba3ee` | `git show 6ec6c94569:src/klayout_tools/decks/asap7.drc` |
| Before the grid change | `978720e3` | `git show 28c8b9cd98^:src/klayout_tools/decks/asap7.drc` |
| Measured current | `6368c0a0` | `git show 28c8b9cd98:src/klayout_tools/decks/asap7.drc` |

Each deck ran unmodified through this wrapper, which logs the time every
engine operation starts and every rule completes:

```bash
timeout --kill-after=5s 1800s klayout -b -r wrap.drc -rd deck=<deck>.drc \
  -rd input="$PWD/slice_flat.gds" -rd report="$PWD/<deck>.lyrdb" \
  -rd bench_events="$PWD/<deck>.events" -rd execution_mode=flat
```

```ruby
# wrap.drc
$bench_t0 = Process.clock_gettime(Process::CLOCK_MONOTONIC)
$bench_log = File.open($bench_events, "w")
$bench_log.sync = true
$bench_now = lambda do
  '%.3f' % (Process.clock_gettime(Process::CLOCK_MONOTONIC) - $bench_t0)
end
module BenchOps
  def run_timed(desc, obj)
    $bench_log.puts "OP\t#{$bench_now.call}\t#{desc}"
    super
  end
end
module BenchRules
  def output(*args)
    super
    $bench_log.puts "RULE\t#{$bench_now.call}\t#{args[0]}"
  end
end
DRC::DRCEngine.prepend(BenchOps)
DRC::DRCLayer.prepend(BenchRules)
instance_eval(File.read($deck), $deck, 1)
$bench_log.puts "END\t#{$bench_now.call}"
```

A rule's time is the gap since the previous rule completed, so it includes
any shared preparation written just ahead of it.

## Results

| | `08dba3ee` | `978720e3` | `6368c0a0` |
| --- | ---: | ---: | ---: |
| Total wall time (s) | 43.8 | 176.6 | 177.5 |
| Rules completed | 263 | 272 | 272 |
| Peak RSS (MB, sampled) | 878 | 986 | 936 |
| Report items | 103,436 | 111,267 | 8,341 |
| Load average at start / end | 6.1 / 8.9 | 8.9 / 14.6 | 14.6 / 6.7 |

The drop in report items between the last two is the grid change doing its
job: a 1 nm input is no longer checked on a grid that rounds thresholds away.

Seconds per rule, for every rule that took at least 2 s in any run:

| Rule | `08dba3ee` | `978720e3` | `6368c0a0` |
| --- | ---: | ---: | ---: |
| `V1.M1.EN.1` | not in deck | 72.3 | 75.0 |
| `V1.M2.EN.2` | not in deck | 39.7 | 35.7 |
| `V0.M1.EN.1` | not in deck | 18.9 | 19.7 |
| `ACTIVE.S.2A` | 9.6 | 8.8 | 9.3 |
| `GEOMETRY.NONORTHOGONAL` | 3.8 | 3.6 | 4.1 |
| `V2.M3.EN.2` | not in deck | 2.2 | 2.0 |
| every other rule together | 27.2 | 28.0 | 28.7 |
| **total in the deck** | **40.7** | **173.5** | **174.5** |

The host was shared and its load moved between runs. The control for that is
the 263 rules all three decks have: 40.7 s, 40.4 s and 42.0 s.

## Via enclosure optimization

Three alternating runs of each deck gave the following elapsed times on
the flat routed slice. All six reports contained the same 272 categories
and the same multiset of 8,341 markers, including cell locations and
multiplicities.

| Rule | Control runs (s) | Optimized runs (s) | Median control → optimized (s) | Reduction | Markers per report |
| --- | --- | --- | ---: | ---: | ---: |
| `V1.M1.EN.1` | 78.207, 77.814, 73.495 | 8.766, 8.415, 9.345 | 77.814 → 8.766 | 88.7% | 7,831 |
| `V1.M2.EN.2` | 38.310, 36.827, 36.470 | 5.276, 5.194, 5.444 | 36.827 → 5.276 | 85.7% | 0 |
| `V0.M1.EN.1` | 20.829, 20.514, 18.908 | 6.339, 6.035, 6.331 | 20.514 → 6.331 | 69.1% | 0 |
| `V2.M3.EN.2` | 2.627, 2.062, 2.019 | 0.994, 0.981, 1.095 | 2.062 → 0.994 | 51.8% | 0 |
| Full deck | 184.955, 181.596, 173.103 | 69.451, 67.026, 69.305 | 181.596 → 69.305 | 61.8% | 8,341 |

On Manhattan inputs, a rectangular via passes each of these four rules when
metal covers the rectangle extended by 5 nm at both ends of either axis.
The deck skips that via only if its 5 nm window touches exactly one merged
cut. A second cut in the window can shield a projected enclosure measurement,
even when that second cut has sufficient metal. All remaining cuts go through
the existing checks with their original input geometry. A layer pair with
diagonal input edges goes directly to the existing checks.

The filter runs immediately after each rule's native progress message. Its
full cost is in that rule's time. Both distances in `V1.M1.EN.1` use the
same candidates. On the flat slice, 8,860 of 108,803 V1 cuts reach the M1
check and 162 reach the M2 check. For V0 by M1, 2,955 of 82,414 merged cuts
remain. The filter confirms sufficient M3 enclosure for all 17,372 V2 cuts.

### Reproducing the comparison

The control is the deck landed by PR #12302 at `ea1d71b0ea06`. Both decks ran
on the [flattened fixture](#fixture) with KLayout 0.30.12 on one shared
16-vCPU Xeon Platinum 8488C host with 30 GiB RAM. Each run used flat mode,
one thread and the [timing wrapper](#method). The outer Bash timer includes
KLayout startup and report writing.

| Input | SHA-256 |
| --- | --- |
| Control deck | `2163f867119ff03c94a0f8e9bb5826f922ba399d576b641ee90422a0341b10ea` |
| Optimized deck | `1234cc082f9dc9cf7fb5a75924b4b91bd4608d7a66a8a9e0108a1e4b4aaea82b` |
| Flattened GDS | `d06c0724fa248af89c0b1a6a041fcf079cf9972c3955844d187de0213257a405` |

Run this Bash loop from the repository root with `wrap.drc` and
`slice_flat.gds` from the sections above.

```bash
git show ea1d71b0ea06:src/klayout_tools/decks/asap7.drc > base.drc
cp src/klayout_tools/decks/asap7.drc candidate.drc
TIMEFORMAT='%3R'
for n in 1 2 3; do
  for deck in base candidate; do
    run="$deck-$n"
    { time timeout --kill-after=5s 1800s klayout -b -r wrap.drc \
        -rd deck="$PWD/$deck.drc" -rd execution_mode=flat \
        -rd input="$PWD/slice_flat.gds" -rd report="$PWD/$run.lyrdb" \
        -rd bench_events="$PWD/$run.events" > "$run.log" 2>&1; } 2> "$run.wall"
    awk -F '\t' '$1 == "RULE" { printf "%s %.3f\n", $3, $2 - prev; prev = $2 }' \
      "$run.events" > "$run.rules"
  done
done
```

Compare the full marker values in physical units (µm) in the flat reports.
The fixture has one cell, so the reported cell and coordinates also give
the top-cell location. Weighting each entry by its stored multiplicity
preserves repeated markers.

```python
from collections import Counter
from xml.etree import ElementTree as ET


def read_report(path):
    root = ET.parse(path)
    assert root.findtext("top-cell") == "slice"
    assert [c.text for c in root.findall("./cells/cell/name")] == ["slice"]
    assert not root.findall("./cells/cell/references/*")
    categories = {c.text for c in root.findall("./categories/category/name")}
    markers = Counter()
    for item in root.findall("./items/item"):
        key = (
            item.findtext("category"),
            item.findtext("cell"),
            tuple(v.text for v in item.findall("values/value")),
        )
        markers[key] += int(item.findtext("multiplicity"))
    return categories, markers


control = read_report("base-1.lyrdb")
for n in (1, 2, 3):
    for deck in ("base", "candidate"):
        assert read_report(f"{deck}-{n}.lyrdb") == control
```

## Following a live run

The packaged deck now prints a `klt-drc-progress:` line as it reaches each
table and each costly rule, and a timed-out `klt drc` names the last one (see
[`klt drc`](../cli/drc.md#engine)). Those lines are not timed. For per-rule
times, use the wrapper above.
