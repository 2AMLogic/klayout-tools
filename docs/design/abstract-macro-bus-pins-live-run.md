# Live run: `klt extract` of the SG13CMOS5L protocol emulator at v0.10.0 and its as-routed LVS

Issue #7086 is the out-of-band acceptance criterion of #6843 (fix #7087,
shipped in v0.10.0): *out-of-band verification of the emulator's as-routed LVS
at the fixed version matches the `f979a965` result (0 errors)*. This
repository's CI cannot perform it. It needs the frozen full-chip GDS of
`2AMLogic/sg13cmos5l-protocol-emulator` and a fetch of IHP-Open-PDK, so it ran
as one `repo-script` job on the Spot batch fleet.

Nothing below is asserted from a synthetic fixture. The in-repo regression
test for the fix is `tests/test_abstract_substrate_pin_lef_merge.py`; this
record is the full-chip half.

## 1. Inputs (cited by content hash)

Chip repo `2AMLogic/sg13cmos5l-protocol-emulator` @
`d93a743cf179b9ba91dc1678f3956dbd4b73185b`. Paths are relative to it; `A` is
`verification/records/librelane-gds-signoff-check/artifacts/20261119-234500-2b283a4`.

| Input | Path | sha256 |
|---|---|---|
| Layout | `A/tt_um_2amlogic_protocol_emulator.gds` | `bf567373bf425daafbb167d7327caa5be73520088cd73b3a2b41c3afb58fb79b` |
| Extract request | `flow/extract-librelane-gds.json` | `980f9c689109e7503775710aa392745cb607352d6ce236dfb14d657cbe75c930` |
| LVS request | `flow/lvs-librelane-gds-asrouted.json` | `feaf9934c5371e3280a3d8c1018984be810614c41aed71ce6fe7eb8fb1540093` |
| Reference, as routed | `A/reference-asrouted.v` | `f6d9cfc173213050c0ef89a5d15fdf7fc74016e5d444947d247691baf15e1b8f` |
| Reference with the macro stub prepended | `A/reference-asrouted-with-macro-stub.v` | `1781d3e55753ce7d2dc15c785be92dc8a474f99a6cd0223708d9d645b78d9412` |
| Macro stub | `verification/records/librelane-gds-signoff-check/artifacts/20261001-111857-8a94265/macro-stub-RM_IHPSG13_1P_256x16_c2_bm_bist.v` | `c425c61210bb6aa0782538ea2ecc0ffb7d8beaacfb3277967f5b0b4a2cd563be` |
| Archived control netlist (the `f979a965` extraction) | `A/layout-gate-level.spice` | `d77d92265285ba9020c211b774d04c177132e94efba88f3d4bc95f9991bc0a86` |
| Archived control LVS envelope | `A/klt-lvs-asrouted.json` | `a84fe940bbbfe2cb026303a9f18e1ebb82a3e34dd6a665d73a4d593215ae23d0` |

The job re-hashed every input against these values before it installed
anything, and checked that the macro stub followed by `reference-asrouted.v`
is byte for byte `reference-asrouted-with-macro-stub.v`.

## 2. Tool identity

`klt` `0.10.0`, `git_commit` `9152898a2cde84ba0ec2d95b1053ba3274053108`
(`v0.10.0`). The wheel was built with `uv build --wheel` from a clean checkout
of that commit on the submitting host and installed into a throwaway venv
inside the job with `klayout==0.30.13`. Two independent clean builds gave the
same wheel bytes, `sha256:911f8b0422d8786669502eb2471a04046493567b56f31080dabf36d6d3a494c9`.
The wheel's `_build_info` and the running `klt version --format json` agree:
`git_tag` `v0.10.0`, `dirty` false, `is_release` true, KLayout `0.30.13`, the
build's expected version. Both the extraction and LVS envelopes set
`provenance.klayout_version_mismatch` to `false`. The image's own baked `klt`
(0.9.0) was not run.

- Deck `sg13cmos5l`, `sha256:8b005441745c8f9500d04e0fece081fe5162bb1d562cc8d6e09b60f1f24d1446`
  (`klt deck info` inside the job). The frozen record cites `5a43b8eb…`, which
  is v0.8.0's deck.
- PDK `ihp-sg13cmos5l` at IHP-Open-PDK `2bbec755dc67ca3db0261c3d6163e15735d66710`
  as `PDK_ROOT`, a depth-1 fetch inside the job. The LVS envelope records
  `git:2bbec755…` and its pin-order source, the 84-cell
  `sg13cmos5l_stdcell.spice`.

## 3. Run configuration

| | |
|---|---|
| Job | `repo-script` group `rs-klt7086-v0100`, one shard `rs-klt7086-v0100-s00` |
| Instance | `i-0048170482f726099`, `m6i.4xlarge` (16 vCPU, 8 physical cores), `us-east-1f`, Spot, never reclaimed (`retry_count` 0) |
| Image | `ami-08688417b66e0c74d`, the heavy batch image built 2026-11-11T19:14:18Z, pin digest `82dfbbbf638f…` |
| Window | 2026-12-06T17:46:48Z to 17:48:01Z (73 s). Driver 60 s, `exit_code` 0, 18 of 18 of its checks passing |
| Source tarball | `sha256:04403470891827eb1b3b0dc9deaa4e287b18dd70258aeadd7f1905912a0519f8`, 8,893,931 bytes |
| Python | 3.12.3 |

The tarball carries the inputs of §1 at their repository paths, the wheel,
and `scripts/sg13cmos5l_emulator_lvs_reverify.py`. The driver ran `klt` on
temporary copies of the two committed requests that differ only in the
artifact directory of their paths: `file` and `output` for extraction,
`layout.netlist` and `reference.netlist` for LVS. It compared each copy with
its committed original key by key and would have refused to run on any other
difference. That is the frozen record's own run configuration.

## 4. Extraction

| Observable | Archived control, `f979a965` | Archived regression, v0.8.0 | This run, v0.10.0 |
|---|---|---|---|
| SRAM subcircuit pins | 109 | 205 | 109 |
| `NAME[i]` copies of bus pins | 0 | 96, all bound to `VPWR` | 0 |
| SRAM instance pins on `VPWR` | `VDD!`, `VDDARRAY!` | those two plus the 96 copies | `VDD!`, `VDDARRAY!` |
| Layout nets / top pins | 3,504 / 45 | 3,504 / 45 | 3,504 / 45 |
| `klt extract` wall | 49m49s | 48m28s | 31.5 s |

- Envelope: `status` `extracted`, `device_count` 0, `net_count` 3,504,
  `pin_count` 45. `provenance.klt_git_commit` is `9152898a…`, the deck digest
  is `8b005441…`, and `provenance.input.content_hash` is the frozen GDS.
- `abstracted_cells` has one entry for `RM_IHPSG13_1P_256x16_c2_bm_bist`:
  109 pins, `resolution_source` `in_cell_labels`.
- The SRAM `.SUBCKT` in the emitted SPICE has 109 pins, no duplicate and no
  square-bracket name, and its pin list equals the control's in order. At the
  top-level instance only `VDD!` and `VDDARRAY!` sit on `VPWR` and only `VSS!`
  on `VGND`, as in the control.
- The new SPICE is not byte-identical to the control. Of the SRAM instance's
  109 connections, the three supply connections match by name and the other
  106 differ only in the number of an unnamed net (`\$6723` for `\$6744`).
  Read whole, both netlists have 8,762 statements and 3,459 unnamed nets and
  are identical once unnamed nets are relabelled consistently. The raw text
  differs in that numbering and in three lines that one writer wraps and the
  other does not.
- Three warnings. The first reports SRAM pins that share a net and names only
  `VDD!` and `VDDARRAY!` on `VPWR`, which is legal. In the v0.8.0 regression's
  committed `extract-warnings.json` that same warning names 98 pins: the two
  supplies and the 96 `NAME[i]` copies. The other two are unchanged from the
  regression, 54,077 dead-metal clusters and eight layers outside the deck's
  connectivity graph.
- Largest child RSS seen by the driver, which includes the extraction:
  496,508 KiB (about 485 MiB). The archived job summaries did not record
  memory.

The extraction took 31.5 s where the archived runs took about 48 minutes on a
32-vCPU `c7i.8xlarge`. The cause was not isolated. v0.10.0's changelog records
#8453, which stopped `--abstract-cells` label filtering from walking every
instance in Python; this layout has 38,170 top-level instances.

## 5. As-routed LVS

`klt lvs` on the SPICE that §4 emitted, against `reference-asrouted-with-macro-stub.v`.

| Field | Archived control | This run |
|---|---|---|
| `status` | `match` | `match` |
| `error_count` | 0 | 0 |
| `mismatch_count` | 114 | 114 |
| `category_counts` | `topology` 112, `topology.power_only_pruned` 1, `topology.top_level_pins_anchored` 1 | the same |
| `counts.nets` layout / reference / matched | 3,504 / 3,495 / 3,833 | 3,504 / 3,495 / 3,833 |
| `counts.pins` layout / reference / matched | 45 / 43 / 381 | 45 / 43 / 381 |
| `power_connectivity.status` | `match` | `match` |

The 114 mismatches are warnings, none an error. The envelope shows that the
comparison consumed the new netlist: `environment.layout_sha256` and
`provenance.input.content_hash` are both the new SPICE's digest,
`environment.reference_sha256` is the frozen reference's, and
`provenance.klt_git_commit` is `9152898a…`.

## 6. Artifacts

Both full envelopes and the netlist are in the fleet artifact store, bound by
[`abstract-macro-bus-pins-live-run.artifacts.json`](abstract-macro-bus-pins-live-run.artifacts.json)
beside this record. The manifest also names the source tarball, the driver's
`summary.json` and log, both request copies, and the job's `run.json`,
`status.json` and `harness.log`. Evidence bytes are private: the broker
admits fleet callers by network identity.

| Artifact | sha256 | Bytes |
|---|---|---|
| `klt-extract.json` | `f42baaff930c31a7da9f07f3834625678b9ac93f560a6ddfb238dece4489f0f5` | 13,970,656 |
| `klt-lvs-asrouted.json` | `6997387e75db03d21f0675c844e50071489e216756dc8bb82138da7cd0277909` | 707,707 |
| `layout-gate-level.spice` | `fabd2881a5bcd885ba30b2dfa4b83948ed78f92bac5afcb74237764e705579d9` | 966,974 |

Retrieve and re-hash them from a host the broker admits:

```sh
M=docs/design/abstract-macro-bus-pins-live-run.artifacts.json
klt artifact verify "$M"
klt artifact get "$M#sg13cmos5l-emulator-asrouted-lvs/klt-0.10.0-7086/klt-extract.json" \
  -o klt-extract.json
```

The collected job outputs also sit in the Spot job folder,
`s3://<bucket>/jobs/rs-klt7086-v0100-s00/`. To repeat the
run, fetch the tarball from the manifest and submit it with the same arguments
(`infra/aws/repo-script-submit.py` is in `2AMLogic/2am`):

```sh
klt artifact get "$M#sg13cmos5l-emulator-asrouted-lvs/source.tar.gz" -o source.tar.gz
infra/aws/repo-script-submit.py --tarball "$PWD/source.tar.gz" \
  --script scripts/sg13cmos5l_emulator_lvs_reverify.py \
  --output verification/records/librelane-gds-signoff-check/artifacts/klt-0.10.0-7086 \
  --repo 2AMLogic/klayout-tools --commit d93a743cf179b9ba91dc1678f3956dbd4b73185b \
  --issue 7086 --requirements '' --image-profile heavy \
  --wait-for-capacity 600 --out ./run
```

## 7. What this record does not establish

- The emulator's klt/Yosys LVS leg. Its mismatch predates #6843 and #7086
  puts it out of scope.
- Other decks or macros. One macro in one deck was exercised; the alias-key
  merge itself rests on the in-repo test.
- Why the extraction is faster. §4 reports the timing as measured.
- That the locally built wheel equals the PyPI wheel byte for byte. It was
  built from a clean checkout of the release commit, as #7086 specifies, and
  reports the same identity.
