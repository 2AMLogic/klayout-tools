# LibreLane step unit tests as layout inputs: `klt` verdicts vs LibreLane's expectations

**Status:** implemented. Issue [#8208](https://github.com/2AMLogic/klayout-tools/issues/8208),
slice 2 of [#8206](https://github.com/2AMLogic/klayout-tools/issues/8206) ("use
LibreLane's public corpora as klayout-tools test inputs"). The implementation
is [`tests/test_librelane_step_layouts.py`](../../tests/test_librelane_step_layouts.py)
with its tables in
[`tests/helpers/librelane_step_cases.py`](../../tests/helpers/librelane_step_cases.py);
the corpus, its pin, its fetch and its licence are in
[`librelane-corpora.md`](librelane-corpora.md).

`librelane-step-unit-tests` pins small sky130A layouts beside the outcome
LibreLane's own harness asserts for them: a `handler.py` per case, written as
a Python assertion against LibreLane step state. These are layouts we did not
write with an independent expected verdict, which is exactly what #8206 asks
for. Every expectation in this document and in the test is **transcribed**
from the pinned tree and carries the pin -- never imported or executed.

Three rules shape everything below:

- **The test runs only `klt`.** Magic's and Netgen's numbers are the
  operator's measurements (recorded in #8208's comments) and are kept here as
  text. Re-running LibreLane, Magic or Netgen is out of scope.
- **A verdict is a class, never a count**: clean, violations, or bad input.
  Magic reads a DEF against abstract LEFs while `klt` merges standard-cell GDS
  geometry, and the curated deck is a different rule set from the PDK-native
  one, so counts legitimately differ wherever the class agrees.
- **A disagreement is a finding, never a patch.** No deck, flag or converter
  was changed to make a row agree; each one is its own issue (last section).

## How to run it

```bash
scripts/fetch-librelane-corpora.sh
uv run --extra dev pytest tests/test_librelane_step_layouts.py -rs
```

About 40 s on the host used for the tables. Each row checks the prerequisites
it needs.

| Gate | Rows it covers | Skip when |
| ---- | -------------- | --------- |
| `requires_corpus("step-unit-tests")` | every row | the corpus cache is absent (CI does not fetch it). A cache at the wrong commit is **not** skipped: the row runs and `corpus_root` refuses, naming the remedy |
| a real sky130A install (`klt pdk find`) | the PDK-native deck, the DEF→GDS merge, the PDK pin-order files | no `~/.ciel`, `~/.volare`, `$PDK_ROOT` or `~/pdks` variant ships the file a row needs (CI stages Liberty data only) |
| standalone `klayout` | native-deck DRC rows | no runnable binary under the DRC engine's resolution: `$KLT_KLAYOUT_BINARY` if set, else `klayout` on `$PATH` (a named but unrunnable override skips; it never falls back to `$PATH`). The version probe and recorded `klt_native_klayout_version` read that same executable. KLayout LVS uses the Python module and can run without the binary |
| standalone KLayout ≥ 0.30.12 | native-deck clean assertions for `klayout.drc/002-drc_vios` and `magic.drc/003-no-drc` | binary version below 0.30.12 or unreadable. On 0.30.10 the native deck reports four `m3.4` findings on these inputs. [#8394](https://github.com/2AMLogic/klayout-tools/issues/8394) |
| a Netgen binary | the netgen-engine LVS rows | none resolves under `klt lvs`'s order: `$KLT_NETGEN_BINARY`, then `netgen`, then `netgen-lvs` (Debian/Ubuntu) on `$PATH`; the `klayout`-engine rows still run |

Without the cache every row skips with the helper's reason; that is the
default `pytest` run in CI.

## Environment of the measurements

| | |
| --- | --- |
| Corpus pin | `b221000b404735ce46c2ad7665c5561e832f4a1e` (tip of `main` on 2026-11-30) |
| klt | `c31c6d29722b` (`005-bad-def` re-measured after [#8296](https://github.com/2AMLogic/klayout-tools/pull/8296) @ `e85b5416f0a4`) |
| Standalone KLayout | 0.30.12 |
| sky130A | open_pdks `f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7` (a `~/.ciel` install) |
| Native deck | `libs.tech/klayout/drc/sky130A_mr.drc`, SHA-256 `caf4a6b08cb12f78d6bb2d120737424c786b3bae8d6489234b9b269e91107bfc` |
| Magic / Netgen (operator) | Magic from LibreLane run 41607303564; Netgen 1.5.316 with LibreLane's own PDK revision and setup Tcl |

The two native clean assertions run on KLayout ≥ 0.30.12, the first version
on which the zero count was verified. Counts in the results tables are from
0.30.12. Re-measure them when the binary, deck or corpus pin changes.

## How a row reads its case

Each row takes its inputs from the case's own `config.json` and
`state_in.json`, the way LibreLane's step does, rather than from a copy of
them. The correspondences, read from LibreLane at `8494d4fea0dd`:

| LibreLane step | What it runs | The klt equivalent a row drives |
| -------------- | ------------- | ------------------------------- |
| `KLayout.DRC` (`run_sky130`) | `klayout -b -zz -r $KLAYOUT_DRC_RUNSET -rd input=… -rd topcell=$DESIGN_NAME -rd feol=… -rd beol=… -rd floating_metal=… -rd offgrid=… -rd seal=…`; the metric is the sum of every category's items in the `.lyrdb` (`xml_drc_report_to_json.py`) | `klt drc <gds> --engine klayout --pdk sky130A --deck-file <KLAYOUT_DRC_RUNSET> --top $DESIGN_NAME --deck-var <k>=<v>` for each `KLAYOUT_DRC_OPTIONS` entry, booleans rendered lowercase as `run_sky130` renders them |
| `KLayout.XOR` | `ruby xor.drc --top $DESIGN_NAME --ignore "L1;L2" a.magic.gds b.klayout.gds`: a per-layer polygon XOR over every layer outside `KLAYOUT_XOR_IGNORE_LAYERS`, summed into `design__xor_difference__count` | `klt diff <mag_gds> <klayout_gds> --top $DESIGN_NAME --flattened`; the row asserts the exact nonzero `xor_polygon_count` per layer, the sum outside the ignore list, and the label difference on three layers (exit 3) |
| `Magic.DRC` | Magic on the GDS (`MAGIC_DRC_USE_GDS=true`) or on the DEF against the cell LEFs (`false`) | the GDS through `klt drc`; the DEF through `klt place-and-route --from-def` first (its `hdl_toplevel` and `pdk.cell_library` from `DESIGN_NAME` and `STD_CELL_LIBRARY`), then `klt drc` on the merged stream |
| `Netgen.LVS` | Netgen on `state_in.spice` against `state_in.pnl.v`, with the pin orders of `CELL_SPICE_MODELS` | `klt lvs` with `layout.netlist`, `reference.form: gate-level-verilog` and `reference.pin_order_files` naming the same five SPICE files |

`pdk_dir::` config values resolve against the sky130A variant; everything
else against the case directory. Two `magic.drc` notes: those cases configure
Magic's step, not KLayout's, so klt's native column reuses the one deck
LibreLane's own `KLayout.DRC` step configures for sky130A (`klayout.drc/001`'s
`config.json`) with the same switches; and the fixture's `KLAYOUT_DRC_OPTIONS`
is the deprecated spelling of `KLAYOUT_DRC_DEFINES`, which LibreLane maps key
for key to `-rd`.

## Results

"Upstream expectation" is the handler's assertion, transcribed at the pin.
"Agree" compares verdict classes only. Every klt number below was measured on
the environment above; the Magic, Netgen and LibreLane numbers are the
operator's.

### `klayout.drc` (3 cases, `klt drc --engine klayout`)

**The case names are reversed.** `001-drc_clean` asserts a positive count and
`002-drc_vios` asserts zero; the rows follow the handlers.

| Case | Upstream expectation | LibreLane count | klt | Agree |
| ---- | -------------------- | --------------: | --- | ----- |
| `001-drc_clean` | `assert drc_count > 0` (`"Expected DRC: > 0"`) | 185 | 185 violations, exit 3 | yes: violations |
| `002-drc_vios` | `assert drc_count == 0` (`"Expected DRC: 0"`) | 0 | `coverage_unknown`, exit 4 **without** a manifest; `clean`, exit 0 with the deck's 256 declared categories asserted present; with `001`'s GDS as `--negative-control`, the control passes with all 185 | yes: clean, and only because the coverage is proven |
| `003-drc_bad_gds` | a `StepError`, with `"Stream has unknown format"` in the log | the reader never runs | exit 1, the error envelope on stderr with the same diagnostic; stdout empty, no traceback | yes: bad input |

**The rule set of `001-drc_clean`, 185 findings in 22 categories:**

| Family | Count | Categories |
| ------ | ----: | ---------- |
| `<layer>_OFFGRID` (manufacturing grid / angle) | 141 | `licon_OFFGRID` 33, `ct_OFFGRID` 24, `li_OFFGRID` 23, `poly_OFFGRID` 18, `diff_OFFGRID` 11, `m1_OFFGRID` 8, `npc_OFFGRID` 8, `hvtp_OFFGRID` 4, `nsdm_OFFGRID` 4, `nwell_OFFGRID` 4, `psdm_OFFGRID` 4 |
| `licon.*` (local-interconnect cuts) | 21 | `licon.17` 7, `licon.13_a` 6, `licon.1` 4, `licon.13` 3, `licon.1_c` 1 |
| `MR_licon.SP.1` | 8 | -- |
| `li.*` (local interconnect) | 7 | `li.3` 5, `li.1` 2 |
| `poly.2` | 4 | |
| `difftap.3` | 3 | |
| `nsdm_psdm_overlap` | 1 | |

Same deck, same switches, so the two readers see one report: running
LibreLane's own KLayout command on this GDS and counting its `.lyrdb` the way
`xml_drc_report_to_json.py` does gives the same 185, and every category with a
finding has the same count on both sides (the LibreLane reader also lists the
234 categories with none; `klt`'s `rule_counts` lists only the 22 with
findings). That comparison was made by hand for this document; the test runs
only `klt` and records `rule_counts` as a property.

**Why `002` is never trusted bare.** A PDK-native deck that silently ran
nothing looks exactly like a clean layout. `klt drc` reports a zero-finding
native run as `coverage_unknown` (exit 4) until a caller proves which rule
categories the deck declares. The row derives that set the sanctioned way --
the engine function behind `--list-rule-categories` runs the real deck on a
klt-generated **empty** layout, so the names come from the deck and not from
the run being graded -- and asserts the manifest is what turns the verdict
into `clean`. The negative control then proves the same deck flags `001`'s
GDS.

**The `m3.4` enclosure result depends on the binary.** The GDS inputs for
`klayout.drc/002-drc_vios` and `magic.drc/003-no-drc` are byte-identical.
With the same sky130A deck and switches on Ubuntu, 0.30.10 reported four
`m3.4` findings on each, and 189 total findings on the known-bad `001`.
On 0.30.12 the counts were zero on each clean input and 185 on `001`.
The operator reproduced the difference with the single 65 nm enclosure rule
in both flat and hierarchical modes. Expanding each of the 58 via2 polygons
by 65 nm left zero area outside merged metal3. On a single-via control,
both versions flagged a 50 nm enclosure on all four sides and accepted
100 nm. Version 0.30.11 is unmeasured.
[Operator measurements](https://github.com/2AMLogic/klayout-tools/pull/8294#issuecomment-7299546606) · [Diagnosis of the 0.30.10 `m3.4` findings](../cli/drc.md#sky130a-m3-enclosure)

### `klayout.xor` (6 cases, `klt diff --flattened`)

LibreLane's metric is polygons only, outside the ignore list. `klt diff`
compares polygons **and** labels and ignores no layer, so each row states two
facts: the polygon count outside the case's ignore list (the metric the
handler asserts) and the label result (why the exit code is 3 even at zero
polygons).

| Case | `KLAYOUT_XOR_IGNORE_LAYERS` | Upstream expectation | LibreLane polygons | klt polygons outside the ignore list | klt whole stream | klt labels | Agree |
| ---- | --------------------------- | -------------------- | -----------------: | ----------------------------------: | ---------------: | ---------- | ----- |
| `001-success` | `81/14` | no `handler.py`: the default one, the step must finish | 0 | 0 | 0 | differ on 3 layers, exit 3 | yes (0; the count is the operator's, the handler asserts none) |
| `002-failure` | `81/14` | `assert design__xor_difference__count == 1` | 1 | 1 (one polygon on 69/20) | 1 | differ on 3, exit 3 | yes: 1 |
| `003-ignored_layer` | `81/14`, `69/20` | `assert design__xor_difference__count == 0` | 0 | 0 | 1 (69/20, which the case ignores) | differ on 3, exit 3 | yes on the metric; **explained disagreement** on the whole-stream verdict (below) |
| `004-bad_gds` | `81/14`, `69/20` | a `StepError`, `"Stream has unknown format"` in the log | input error | -- | exit 1, the error envelope with the same diagnostic | -- | yes: bad input |
| `005-multithread` | `81/14` | the peak thread count is at least `KLAYOUT_XOR_THREADS` (4); no geometry assertion | 0 | 0 | 0 | differ on 3, exit 3 | threading is not a klt property; geometry agrees with the operator's 0 |
| `006-tilesize` | `81/14` | the log names the tile size (`40 µm`); no geometry assertion | 0 | 0 | 0 | differ on 3, exit 3 | tiling is not a klt property; geometry agrees with the operator's 0 |

**Two explained non-disagreements (nothing filed):**

- **Labels.** The Magic stream carries the design's port labels on 68/5, 70/5
  and 72/5 (`met1.label`, `met3.label` and `met5.label` in the PDK's layer
  properties): `VGND`, `VPWR`, `in`, `out`.
  The KLayout stream has none. LibreLane's `xor.drc` XORs `Region`s, which hold
  polygons only, so it never sees them; `klt diff --flattened` compares labels
  as its fourth fact and reports `labels.equal: false`. That is why every
  zero-polygon case still exits 3. Neither tool is wrong; they answer
  different questions.
- **`003-ignored_layer`.** The case's config adds 69/20 to the ignore list
  and its handler asserts zero. klt has no layer-ignore option
  (`docs/cli/diff.md`), by design and out of scope here, so `klt diff` reports
  the one 69/20 polygon -- exactly the one LibreLane excludes. The row asserts
  that the polygons outside the ignore list sum to the handler's 0, and that
  whatever klt found beyond that lies on an ignored layer.

### `magic.drc` (7 cases, GDS direct or DEF merged, both klt engines)

The Magic counts are the operator's; klt's two engines are two different
decks from Magic's and from each other. Only the class is compared.

| Case | Input | Upstream expectation | Magic | klt curated (`--deck sky130`) | klt native (`sky130A_mr.drc`, coverage proven) | Agree |
| ---- | ----- | -------------------- | ----: | ---------------------------: | --------------------------------------------: | ----- |
| `001-drc-gds` | GDS | `assert drc_count > 0` | 171 | 163 | 185 | yes: violations |
| `002-drc-def` | DEF | `assert drc_count > 0` | 9 | 116 | 144 | yes: violations |
| `003-no-drc` | GDS | `assert drc_count == 0` | 0 | 0 | 0 | yes: clean |
| `005-bad-def` | DEF | a `StepError`: `"Encountered one or more fatal errors while running Magic"` | 47 input diagnostics | exit 1, the error envelope before the GDS merge (`empty statement (stray ';') at line 33`; [#8289](https://github.com/2AMLogic/klayout-tools/issues/8289), fixed by [#8296](https://github.com/2AMLogic/klayout-tools/pull/8296)) | n/a | yes: bad input |
| `006-bad-gds` | GDS | the same `StepError` | stream read error | exit 1, the error envelope (`Stream has unknown format`) | n/a | yes: bad input |
| `007-bad-lef` | DEF + LEF | the same `StepError` | LEF read errors | exit 1, the error envelope, both when the LEF is given to `klt drc` directly and when it stands in for the cell LEF of the merge (`line=18` either way) | n/a | yes: bad input |
| `ignored-004-no-drc-def` | DEF | `assert drc_count == 0`; the case is `ignored-` upstream | 7 | 0 | 0 | **listed, not asserted.** klt is clean under both engines, which matches the handler, but upstream skips the case because Magic's own count is 7 -- so the handler is no oracle for it; the row records both results and asserts only that klt's two engines agree |

Why the counts are not compared: Magic reads the DEF against the abstract
LEFs, while `--from-def` merges the standard cells' real GDS geometry, so the
two check different pictures of one routing; and klt's curated deck is a
transcription of the sky130 rules at its own granularity, not Magic's.

**`005-bad-def`** differs from `ignored-004-no-drc-def` by one statement
terminator on line 33: `GCELLGRID Y 0 DO 8 STEP 6900 ; ;`, a doubled `;`.
KLayout's DEF reader tolerates it, which originally made `--from-def` merge the
DEF as clean under both engines where Magic refuses it outright
([#8289](https://github.com/2AMLogic/klayout-tools/issues/8289)). With
[#8296](https://github.com/2AMLogic/klayout-tools/pull/8296) in the base,
`--from-def` scans for empty statements before the GDS merge, exits 1 with the
contract error envelope naming line 33, and emits no GDS -- while
`ignored-004-no-drc-def` (single `;`) still exits 0 and merges to GDS.

**`006-bad-gds`** is a JSON file named `.gds` (a symlink to another case's
`state_in.json`). Handed to `klt drc` positionally, klt reads it as a request
document and refuses *that* (also an envelope, exit 1); naming it as the
request's `file` field reaches the stream reader and yields `Stream has
unknown format`, the handler's diagnostic. The row checks both are envelopes
and asserts the second message.

**`007-bad-lef`** has a stray token in a `RECT` statement (`fsdfa;`, line 18)
in the `sky130_fd_sc_hd.lef` its `CELL_LEFS` names in the case directory. The
row copies that LEF into a stand-in install under `tmp_path` whose other views
are symlinks to the real variant, and merges the case's DEF against it; the
cache and the install are left untouched.

### `netgen.lvs` (3 cases, `klt lvs`, both engines)

`001` is **not a verdict comparison**: upstream compares the netlists and
asserts an error count, but klt refuses that input before any compare, so its
row asserts the exit code and the diagnostic family of each of the two distinct
refusals, and flips when a klt that reads the input lands. `002` and `003` are
comparisons since #8291 and #8298 (a zero-port instantiated cell is accepted):
both reach the LVS comparison on both engines and report a mismatch, and each
row asserts klt's exit code, status, error count and category per engine.

The "Netgen replay" column is the operator's native Netgen run of the
upstream step. It is a separate measurement from klt's counts and is never
asserted against them: klt's two engines each report their own findings.

| Case | Inputs (`state_in.json`) | Upstream expectation at the pin | Netgen replay (operator, native) | klt `klayout` engine | klt `netgen` engine | Tracked |
| ---- | ------------------------ | ------------------------------- | -------------------------------- | -------------------- | ------------------- | ------- |
| `001-success-top-level-pins` | `aes_core.spice` vs `aes_core.pnl.v` (+ `aes_decipher_block.pnl.v`, the macro's Verilog that `LVS_INCLUDE_MARCO_NETLISTS` pulls in); pin orders from the five sky130 SPICE files the case ships | `assert design__lvs_error__count == 0` | 0 errors | exit 1 on both engines (two refusals, no comparison). As shipped: `library cell 'aes_decipher_block' has no resolvable pin order` -- the converter reads modules from the one named file. With the two modules joined: `layout netlist … is in the simulation (subcircuit-call) form: it instantiates curated PDK device subcircuit(s) sky130_fd_pr__nfet_01v8` | (same as `klayout`) | [#8306](https://github.com/2AMLogic/klayout-tools/issues/8306) |
| `002-success-flatten` | `spm.spice` vs `spm.pnl.v`; pin orders from the five sky130 SPICE files in the PDK | no `handler.py`: the step must finish (`LVS_FLATTEN_CELLS = ["test_cell"]`) | finished, 2 errors | exit 3, `mismatch`, 2 errors, both `topology` | exit 3, `mismatch`, 1 error, `net.unmatched` | [#8291](https://github.com/2AMLogic/klayout-tools/issues/8291), [#8298](https://github.com/2AMLogic/klayout-tools/pull/8298) |
| `003-fail-no-flatten` | byte-identical to `002` (symlinks) | `assert design__lvs_error__count == 4` (`LVS_FLATTEN_CELLS` unset) | 2 errors | the same as `002` | the same as `002` | [#8291](https://github.com/2AMLogic/klayout-tools/issues/8291), [#8298](https://github.com/2AMLogic/klayout-tools/pull/8298) |

Isolated control: removing only `test_cell test_instance();` from a private
copy of `002`'s reference makes the `klayout` engine match with zero errors,
so the zero-port instance is what its two `topology` findings report. The
`netgen` engine still reports one unmatched net on that copy, so its finding
is not about the instance. The upstream handler's expected count and the
native Netgen replay are separate from both.

The pin is 13 commits behind the submodule revision LibreLane's CI used
(`8626ef86424e`); the only change under `netgen.lvs/` between the two is
`003`'s expected count, 4 to 2, which upstream attributes to Netgen. The
table records the pinned expectation and the measured replay separately.

## Disagreements filed

The project tracks the following disagreements against the pinned corpus.

| Case | The disagreement | Issue |
| ---- | ---------------- | ----- |
| `klayout.drc/002-drc_vios`, `magic.drc/003-no-drc` | standalone KLayout 0.30.10 reports four `m3.4` violations on each clean layout, where 0.30.12 reports zero | [#8394](https://github.com/2AMLogic/klayout-tools/issues/8394) |
| `magic.drc/005-bad-def` | `klt place-and-route --from-def` accepted a malformed DEF (doubled `;` at line 33) that Magic rejects, and the merged stream read clean | [#8289](https://github.com/2AMLogic/klayout-tools/issues/8289), fixed by [#8296](https://github.com/2AMLogic/klayout-tools/pull/8296); the test row now asserts the error envelope directly |
| `netgen.lvs/001-success-top-level-pins` | omitting `layout.form` keeps the simulation-form refusal tested by `001`'s probe row; opting into `layout.form: "subckt-call"` with `--engine netgen` and the LibreLane setup now matches the clean layout and catches a grounded-buffer fault | [#8306](https://github.com/2AMLogic/klayout-tools/issues/8306) |
| `netgen.lvs/002-success-flatten`, `003-fail-no-flatten` | a zero-port instantiated cell was refused for want of a pin order; it is accepted now and both rows reach the comparison on both engines | [#8291](https://github.com/2AMLogic/klayout-tools/issues/8291), fixed by [#8298](https://github.com/2AMLogic/klayout-tools/pull/8298) |

Not filed: the reversed `klayout.drc` case names (cosmetic; upstream), and
the two XOR non-disagreements above.

## What each row records

Every test records a `librelane_corpus` property with the corpus, URL, the
pin its cache was verified at (marker and real `HEAD`) and the path, plus
`klt_*` properties with what the run observed -- exit code, `status`,
`violation_count`, `rule_counts`, the deck's `content_hash`, the XOR polygons
by layer, the label result, each LVS diagnostic. Every native-deck DRC row
also records `klt_native_klayout_version` from the standalone binary,
including the malformed GDS and the two version-gated skips. Pass
`--junitxml` to include these properties in the report.

## Re-deriving these facts

```bash
scripts/fetch-librelane-corpora.sh --check
uv run --extra dev pytest tests/test_librelane_step_layouts.py \
  --junitxml=/tmp/step-layouts.xml -rs
grep -o 'name="klt_[a-z_]*" value="[^"]*"' /tmp/step-layouts.xml | sort | uniq -c

C="$PWD/.cache/librelane-corpora/step-unit-tests/by_id"
for c in "$C"/klayout.drc/*/ "$C"/klayout.xor/*/ "$C"/magic.drc/*/ "$C"/netgen.lvs/*/; do
  echo "== $c"; cat "$c/handler.py" 2>/dev/null || echo "(no handler.py: the default one)"
done
grep -n 'KLAYOUT_DRC_RUNSET\|"KLAYOUT_DRC_OPTIONS"' -A6 $C/klayout.drc/001-drc_clean/config.json
diff $C/magic.drc/005-bad-def/inverter.def $C/magic.drc/ignored-004-no-drc-def/inverter.def
sed -n 18p $C/magic.drc/007-bad-lef/sky130_fd_sc_hd.lef
grep -n 'test_cell' $C/netgen.lvs/002-success-flatten/spm.pnl.v
```

The handlers print above are the source of every "Upstream expectation" cell.
The Magic and Netgen columns come from #8208's comments, not from this repo.
