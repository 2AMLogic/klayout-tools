# Investigation: `klt synthesize`'s mapped netlist depends on which sources are named and on their order

**Status:** investigation and recommendation, no behaviour change. Written for
issue #10979, the design investigation that #10945's curated scope put before
any change to the mapping. Nothing here changes the mapping, a request field
or a report field; every behaviour change is listed as a proposal in §9, not
implemented here. The rollout decision belongs to the operator.

**Question.** `klt synthesize` writes one `read_verilog` per entry of the
request's `sources`, in request order, then `hierarchy -check -top`
(`synthesize_script._write_script_lines`). The mapped netlist depends on that
list and on its order, down to entries the top never uses. This document
answers the four questions the issue asks, with measurements.

**Answers, up front.**

1. All 30 orderings of the two source sets were run (§3). A canonical order
   is one of them, so it gives the same netlist as one of today's request
   orders, and which one depends on the sort key, including the collation of a
   path key (§4). Path-sorted in byte order gives the netlist of row 2 of the
   issue's table without `unused.v` and, with it, 692 instances in 36524.6784
   um2, none of the issue's netlists. SHA-256 digest order also gives row 2
   without `unused.v` and, with it, 697 instances in 36535.968 um2 -- row 4's
   figures in a different netlist. The SHA-1 digest order gives row 1 without
   `unused.v` and row 4 with it.
2. `hierarchy` and every `synth` pass before its `abc` produce the **same
   structure** for all 30 requests, where "same structure" is an exact
   canonical form, not a fingerprint. The structure first differs at the
   **first ABC call** (the `abc` inside `synth`, 4 structures) and splits again
   at klt's own `abc -liberty` (4 before it, 8 after) (§5.2). ABC is not
   seeded differently, and declaration order alone does not move it: on one
   fixed design, 8 shuffles of the wire and cell declarations left ABC's
   output unchanged at both call sites, while 4 renamings of the
   auto-generated names, order unchanged, gave 5 different outputs among
   themselves and the unchanged design. An
   unchanged `write_rtlil`/`read_rtlil` round trip of the same design moves it
   too, although every module's `dump` text is identical (§5.4). So ABC's
   result depends on the names and on state that `dump` does not show; the
   carrier inside Yosys's `abc` pass was not isolated (§5.5).
3. A canonical read order removes the dependence on source **order** and does
   **not** remove the dependence on **unused** sources: path-sorted (byte
   order) gives 695 instances without `unused.v` and 692 with it (§6). Reading
   a file consumes serials of Yosys's global name counter whether or not its
   modules survive `hierarchy`, and every auto-generated name made afterwards
   carries the shift. A canonical order can also change elaboration, because a
   `` `define `` in one file is visible to every file read after it in the same
   Yosys process (§6.2). Recommendation: §8.
4. `klt equiv` (`yosys-sequential`) proves three variant pairs equivalent,
   224 register pairs each (§7.1); RTL versus gate is inconclusive on this
   design and is recorded as such. `--order-sensitivity` should be extended to
   the source list (§7.2): on this design its declaration-order band is zero
   while the source list moves the same two figures by 6 instances and
   392 um2.

## 1. Setup

| Item | Value |
| --- | --- |
| `klt` | `0.10.11.dev1094+g4208809fe51a` (this repository at `4208809fe51a86883159d48d28845c227c1b22b1`, run from its own `.venv`) |
| Yosys | `0.67+post` (git sha1 `b8e7da6f40ae8f552c116bf6c359b07c6533e159`), the value of `engine_version` |
| ABC | `UC Berkeley, ABC 1.01 (compiled Nov 22 2026 07:08:28)`, the `yosys-abc` beside that Yosys |
| PDK | `gf180mcuD`, `PDK_ROOT=~/.volare PDK=gf180mcuD`; `provenance.pdk.version` = `open_pdks c6d73a35f524070e85faff4a6a9eef49553ebc2b` |
| Liberty | `gf180mcu_fd_sc_mcu9t5v0__tt_025C_3v30.lib` of `gf180mcu_fd_sc_mcu9t5v0`; the generated `synth_top2.run.ys` records the resolved absolute path |
| Host note | `provenance.pdk.compatibility.status` is `mismatch` on this host (the installed open_pdks commit differs from the one `klt` pins). Every run below used the same install, so it does not affect the comparisons; a re-run on the pinned commit may give other figures |

The script `klt synthesize` generated for every request below, stripped of
paths, is:

```
read_liberty -lib <liberty>
read_verilog <source>            # once per entry, in request order
...
hierarchy -check -top top2
synth -top top2
dfflibmap -liberty <liberty>
tee -q -o <run>/top2_abc.log abc -liberty <liberty> -constr <run>/top2_abc.constr
clean
setundef -zero
hilomap -hicell gf180mcu_fd_sc_mcu9t5v0__tieh Z -locell gf180mcu_fd_sc_mcu9t5v0__tiel ZN
clean
tee -q -o <run>/top2_stats.json stat -liberty <liberty> -json -top top2
write_verilog -noattr <run>/top2_synth.v
```

`top2_abc.constr` is `set_driving_cell gf180mcu_fd_sc_mcu9t5v0__buf_4` and
`set_load 13.43`. There are two ABC runs in it: `synth`'s own `abc` (default
genlib) and klt's `abc -liberty ... -constr ...`. The ABC script each one runs,
as echoed in `top2_abc.log` and in the run log, is
`strash; &get -n; &fraig -x; &put; scorr; dc2; dretime; strash; &get -n; &dch -f; &nf; &put`
for the first and the same followed by `buffer; upsize; dnsize; stime -p` for
the second. Neither contains a randomised command, `help abc` in this build
lists no `seed` option, and the issue's first row was run five times in
separate directories and gave the same `netlist_sha256_banner_normalised`
every time, so seeding is not a source of the variation.

### 1.1 The design

Four files in one directory, the design the issue's curation describes: the
leaf of `tests/test_synthesize_modules_live.py` (an inferred 16x8 memory
lowered to flops and multiplexers), a second copy with one operator changed, a
top that instantiates both, and a copy of the leaf that the top never uses.

`leaf.v`:

```verilog
module leaf (input clk, input [3:0] a, output [7:0] q);
    reg [7:0] mem [0:15];
    reg [7:0] r1;
    reg [3:0] r2;
    reg [5:0] r3;
    always @(posedge clk) begin r1 <= r1 + a; r2 <= r2 ^ a; r3 <= {r2, a[1:0]} + r1[5:0]; mem[a] <= r1 ^ r3; end
    assign q = mem[r2];
endmodule
```

`leaf_b.v` is `leaf.v` with the module named `leaf_b` and `r2 <= r2 ^ a`
replaced by `r2 <= r2 + a`:

```verilog
module leaf_b (input clk, input [3:0] a, output [7:0] q);
    reg [7:0] mem [0:15];
    reg [7:0] r1;
    reg [3:0] r2;
    reg [5:0] r3;
    always @(posedge clk) begin r1 <= r1 + a; r2 <= r2 + a; r3 <= {r2, a[1:0]} + r1[5:0]; mem[a] <= r1 ^ r3; end
    assign q = mem[r2];
endmodule
```

`top2.v`:

```verilog
module top2 (input clk, input [3:0] a, output [7:0] q);
    wire [7:0] q_a;
    wire [7:0] q_b;
    leaf u_a (.clk(clk), .a(a), .q(q_a));
    leaf_b u_b (.clk(clk), .a(a), .q(q_b));
    assign q = q_a + q_b;
endmodule
```

`unused.v` is `leaf.v` with the module named `unused`.

The request, for the three-source orders:

```json
{
  "schema": "klt.synthesize.request/1",
  "engine": "yosys",
  "sources": ["top2.v", "leaf.v", "leaf_b.v"],
  "hdl_toplevel": "top2",
  "pdk": {"cell_library": "gf180mcu_fd_sc_mcu9t5v0", "corner": "tt_025C_3v30"}
}
```

Four-source requests add `unused.v` to `sources`. §10 has the commands.

## 2. The issue's table reproduces

Run on the setup of §1, one request per row, `sources` exactly as written:

| `sources` | `instance_count` | `area_um2` | `netlist_sha256_banner_normalised` |
| --- | ---: | ---: | --- |
| `top2.v, leaf.v, leaf_b.v` | 696 | 36900.0576 | `31a2af36313e07b856bc960bcae1ce1026629250f98795fbe08b293a0dbb20a5` |
| `leaf_b.v, leaf.v, top2.v` | 695 | 36756.1152 | `f57492b1fd7ce227c78c74ec0b5b4094ce37e66f636c366098d7e8440075220c` |
| `top2.v, leaf.v, leaf_b.v, unused.v` | 693 | 36725.0688 | `01bfa1c28600bdc03b62e30dad8ee8f808c5f249a91be1a596371a25716a2cfe` |
| `unused.v, top2.v, leaf.v, leaf_b.v` | 697 | 36535.968 | `2533ad1e8bae93fc0a39ed2e852e419dfc44adc9b14ee68d5d647f699c393812` |

All four figures match the issue. (`sources_unused` and
`provenance.input.ordered_content_hash` do not exist on `main` at this
commit: #10945 is open as PR #10985. They were not needed;
`netlist_sha256_banner_normalised`, `instance_count` and `area_um2` tell the
requests apart.)

## 3. Question 1, part one: every order of the two source sets

All 6 permutations of the three-source list and all 24 of the four-source
list were run through `klt synthesize`. `netlist_sha256_banner_normalised` is
abbreviated to its first 12 hex characters. "Visit order" is the order in
which `synth`'s passes processed the modules, read from the run log (the
`Finding unused cells or wires in module ...` lines of the first
`opt_clean`).

| `sources` | Visit order | Instances | Area (um2) | Netlist hash |
| --- | --- | ---: | ---: | --- |
| `top2.v, leaf.v, leaf_b.v` | `leaf_b, leaf, top2` | 696 | 36900.0576 | `31a2af36313e` |
| `top2.v, leaf_b.v, leaf.v` | `leaf, leaf_b, top2` | 695 | 36756.1152 | `f57492b1fd7c` |
| `leaf.v, top2.v, leaf_b.v` | `leaf_b, top2, leaf` | 696 | 36900.0576 | `31a2af36313e` |
| `leaf.v, leaf_b.v, top2.v` | `top2, leaf_b, leaf` | 695 | 36756.1152 | `f57492b1fd7c` |
| `leaf_b.v, top2.v, leaf.v` | `leaf, top2, leaf_b` | 695 | 36756.1152 | `f57492b1fd7c` |
| `leaf_b.v, leaf.v, top2.v` | `top2, leaf, leaf_b` | 695 | 36756.1152 | `f57492b1fd7c` |
| `top2.v, leaf.v, leaf_b.v, unused.v` | `leaf_b, leaf, top2` | 693 | 36725.0688 | `01bfa1c28600` |
| `top2.v, leaf.v, unused.v, leaf_b.v` | `leaf_b, leaf, top2` | 693 | 36725.0688 | `01bfa1c28600` |
| `top2.v, leaf_b.v, leaf.v, unused.v` | `leaf, leaf_b, top2` | 697 | 36535.968 | `2533ad1e8bae` |
| `top2.v, leaf_b.v, unused.v, leaf.v` | `leaf, leaf_b, top2` | 697 | 36535.968 | `2533ad1e8bae` |
| `top2.v, unused.v, leaf.v, leaf_b.v` | `leaf, leaf_b, top2` | 697 | 36535.968 | `2533ad1e8bae` |
| `top2.v, unused.v, leaf_b.v, leaf.v` | `leaf_b, leaf, top2` | 692 | 36708.1344 | `7514feb9ca15` |
| `leaf.v, top2.v, leaf_b.v, unused.v` | `leaf_b, top2, leaf` | 693 | 36725.0688 | `01bfa1c28600` |
| `leaf.v, top2.v, unused.v, leaf_b.v` | `leaf_b, top2, leaf` | 693 | 36725.0688 | `01bfa1c28600` |
| `leaf.v, leaf_b.v, top2.v, unused.v` | `top2, leaf_b, leaf` | 692 | 36524.6784 | `6545d0ef37f1` |
| `leaf.v, leaf_b.v, unused.v, top2.v` | `top2, leaf_b, leaf` | 692 | 36524.6784 | `6545d0ef37f1` |
| `leaf.v, unused.v, top2.v, leaf_b.v` | `top2, leaf_b, leaf` | 692 | 36524.6784 | `6545d0ef37f1` |
| `leaf.v, unused.v, leaf_b.v, top2.v` | `leaf_b, top2, leaf` | 693 | 36725.0688 | `01bfa1c28600` |
| `leaf_b.v, top2.v, leaf.v, unused.v` | `leaf, top2, leaf_b` | 697 | 36535.968 | `2533ad1e8bae` |
| `leaf_b.v, top2.v, unused.v, leaf.v` | `leaf, top2, leaf_b` | 697 | 36535.968 | `2533ad1e8bae` |
| `leaf_b.v, leaf.v, top2.v, unused.v` | `top2, leaf, leaf_b` | 697 | 36535.968 | `fc69b4c6e2dc` |
| `leaf_b.v, leaf.v, unused.v, top2.v` | `top2, leaf, leaf_b` | 697 | 36535.968 | `fc69b4c6e2dc` |
| `leaf_b.v, unused.v, top2.v, leaf.v` | `top2, leaf, leaf_b` | 697 | 36535.968 | `fc69b4c6e2dc` |
| `leaf_b.v, unused.v, leaf.v, top2.v` | `leaf, top2, leaf_b` | 697 | 36535.968 | `2533ad1e8bae` |
| `unused.v, top2.v, leaf.v, leaf_b.v` | `leaf, top2, leaf_b` | 697 | 36535.968 | `2533ad1e8bae` |
| `unused.v, top2.v, leaf_b.v, leaf.v` | `leaf_b, top2, leaf` | 692 | 36708.1344 | `7514feb9ca15` |
| `unused.v, leaf.v, top2.v, leaf_b.v` | `top2, leaf, leaf_b` | 697 | 36535.968 | `fc69b4c6e2dc` |
| `unused.v, leaf.v, leaf_b.v, top2.v` | `leaf_b, leaf, top2` | 692 | 36708.1344 | `7514feb9ca15` |
| `unused.v, leaf_b.v, top2.v, leaf.v` | `top2, leaf_b, leaf` | 691 | 36507.744 | `33c9ef7f8e87` |
| `unused.v, leaf_b.v, leaf.v, top2.v` | `leaf, leaf_b, top2` | 697 | 36535.968 | `2533ad1e8bae` |

What the 30 requests show:

- The three-source list gives **2** netlists, the four-source list **6**; no
  netlist is shared between the two. Naming `unused.v` gives a netlist that no
  order of the three-source list gives. The 8 netlists are 8 distinct
  structures (§5.1): two of them, `2533ad1e8bae` and `fc69b4c6e2dc`, have
  identical cell counts by type -- the same 697 instances and 36535.968 um2 --
  and are connected differently (§7.1 proves them functionally equivalent).
- The band over all 30 is **691--697 instances** and **36507.744--36900.0576
  um2**, about +-0.5% each. The issue's first row has the band's largest area;
  it does not have its largest instance count. Its fourth row does (697, a
  figure 12 of the 30 requests give) and is not an extreme in area.
- Neither the visit order nor "which file was read last" predicts the netlist
  on its own. `top2, leaf, leaf_b, unused` and `top2, unused, leaf_b, leaf`
  share the visit order `leaf_b, leaf, top2` and give different netlists (693
  vs 692); the six three-source requests give two netlists across six visit
  orders. §5 says what was and was not found to predict it.

## 4. Question 1, part two: canonical read orders

A canonical order is one of the 30 above, so the question is which netlist
each key selects. A path key is only defined once its comparison is. "Byte
order" below compares the path strings byte by byte (Python's `sorted()`,
`LC_ALL=C sort`), which puts `leaf.v` before `leaf_b.v`; glibc's `en_US.UTF-8`
collation (`LC_ALL=en_US.UTF-8 sort`) puts `leaf_b.v` first, so it is listed
as a separate key. SHA-256 and SHA-1 content digests are two more. "Same
netlist as" names the row of the issue's table (§2) with the same netlist hash.

| Sort key | Order without `unused.v` | Same netlist as | Instances / area / hash | Order with `unused.v` | Same netlist as | Instances / area / hash |
| --- | --- | --- | --- | --- | --- | --- |
| path (byte order), ascending | `leaf.v, leaf_b.v, top2.v` | issue row 2 | 695 / 36756.1152 / `f57492b1fd7c` | `leaf.v, leaf_b.v, top2.v, unused.v` | none | 692 / 36524.6784 / `6545d0ef37f1` |
| path (byte order), descending | `top2.v, leaf_b.v, leaf.v` | issue row 2 | 695 / 36756.1152 / `f57492b1fd7c` | `unused.v, top2.v, leaf_b.v, leaf.v` | none | 692 / 36708.1344 / `7514feb9ca15` |
| path (`en_US.UTF-8`), ascending | `leaf_b.v, leaf.v, top2.v` | issue row 2 | 695 / 36756.1152 / `f57492b1fd7c` | `leaf_b.v, leaf.v, top2.v, unused.v` | none | 697 / 36535.968 / `fc69b4c6e2dc` |
| path (`en_US.UTF-8`), descending | `top2.v, leaf.v, leaf_b.v` | issue row 1 | 696 / 36900.0576 / `31a2af36313e` | `unused.v, top2.v, leaf.v, leaf_b.v` | issue row 4 | 697 / 36535.968 / `2533ad1e8bae` |
| SHA-256 digest, ascending | `leaf_b.v, leaf.v, top2.v` | issue row 2 | 695 / 36756.1152 / `f57492b1fd7c` | `leaf_b.v, leaf.v, top2.v, unused.v` | none | 697 / 36535.968 / `fc69b4c6e2dc` |
| SHA-1 digest, ascending | `top2.v, leaf.v, leaf_b.v` | issue row 1 | 696 / 36900.0576 / `31a2af36313e` | `top2.v, unused.v, leaf.v, leaf_b.v` | issue row 4 | 697 / 36535.968 / `2533ad1e8bae` |

Digests of the four files: SHA-256 `leaf_b.v` `0b788067...` < `leaf.v`
`536ef337...` < `top2.v` `b66d857c...` < `unused.v` `e73a2788...`; SHA-1
`top2.v` `3ddd6c93...` < `unused.v` `4f4aa5e7...` < `leaf.v` `84c8dd0a...` <
`leaf_b.v` `ce87546f...`.

So, for this design and this toolchain: a canonical read order gives the same
netlist as one of today's request orders. Without `unused.v` the ascending keys
give row 2's netlist (path under either collation, or SHA-256) or row 1's
(SHA-1). With `unused.v` named, every key gives a netlist that is not any of
the three-source netlists, and the ascending keys disagree: byte-order path,
`en_US.UTF-8` path with SHA-256, and SHA-1 select three different netlists.
Whether a key's order coincides with a request order a project happens to use
today is accidental; what matters for §8 is that the key, collation included,
fixes one netlist per set of sources.

## 5. Question 2: where the variation is introduced

### 5.1 Method: stage observers that cannot perturb the flow

The script of §1 was split at the points below. For every request and every
stage Yosys ran in a **separate invocation** containing the commands up to
that stage only, with the observers as its last commands (240 invocations for
the 30 requests), so no observer can change what a later pass sees.

| Stage | Commands since the previous stage |
| --- | --- |
| `s0` | `hierarchy -check -top top2` |
| `s1` | `synth -top top2 -run begin:fine` (the `begin` and `coarse` groups) |
| `s2` | `opt -fast -full; memory_map; opt -full; techmap; opt -fast` (the `fine` group up to its `abc`) |
| `s3` | `abc` (`synth`'s own, default genlib) |
| `s4` | `opt -fast; hierarchy -check; check` (end of `synth`) |
| `s5` | `dfflibmap -liberty <liberty>` |
| `s6` | `abc -liberty <liberty> -constr <constr>` |
| `s7` | `clean; setundef -zero; hilomap ...; clean` |

The boundaries are those of `synth` as the run log lists its passes (the
`fine` group is pass 6.17 to 6.21, `abc` is 6.22). The decomposition is
faithful: the `write_verilog -noattr` output of the `s7` invocation equals
klt's own netlist, banner omitted, for all 30 requests.

The observers were `stat -json` (per-module cell counts by type), `dump`
(RTLIL text with names and order kept) and, from `s1` on, `write_json`. At
`s0` the design still holds processes, so the JSON there was written after
`proc`. Putting `dump` and `stat` after every stage of a single invocation
left the final netlist unchanged (checked on the issue's rows 1, 2 and 4).
**`write_json` is not neutral**: inserted after `synth`, it changed the final
netlist of all three rows and made rows 1 and 2, which map differently, map
to the same netlist. Anyone adding instrumentation to this flow should use
`dump` or `stat`.

Each stage was compared on three levels:

- **raw**: the SHA-256 of the `dump` text (names and order included);
- **`stat`**: each module's cell counts by type;
- **structure**: an order- and name-insensitive hash of the design. Cells and
  the net bits they use form a graph whose root labels are cell types,
  cell parameters and the module ports (a module instantiated by another
  contributes its own hash to the instantiating cell's label). It is
  relabelled by Weisfeiler--Lehman refinement until stable. In all 240
  designs the refinement ended with every cell and every used bit in a class
  of its own, so the hash is an **exact canonical form** -- two designs with
  the same hash are the same graph up to renaming -- and not a fingerprint
  that merely makes collisions unlikely.

### 5.2 Result: the structure is identical until the first ABC call

| Stage | Distinct raw dumps | Distinct `stat` | Distinct structures | Cells in `leaf`, `leaf_b`, `top2` |
| --- | ---: | ---: | ---: | --- |
| `s0` after `hierarchy` | 30 | 1 | 1 (after `proc`) | 5, 5, 3 |
| `s1` end of `coarse` | 28 | 1 | **1** | 8, 8, 3 |
| `s2` before `synth`'s `abc` | 28 | 1 | **1** | 350, 360, 42 |
| `s3` after `synth`'s `abc` | 28 | 4 | **4** | (390, 410, 36), (390, 412, 36), (394, 410, 36), (398, 412, 36) |
| `s4` end of `synth` | 28 | 4 | **4** | (326, 352, 36), (326, 353, 36), (330, 353, 36), (342, 352, 36) |
| `s5` after `dfflibmap` | 28 | 4 | **4** | (422, 448, 36), (422, 449, 36), (426, 449, 36), (438, 448, 36) |
| `s6` after klt's `abc -liberty` | 28 | 7 | **8** | 7 count tuples, 8 structures |
| `s7` final | 15 | 7 | **8** | 7 count tuples, 8 structures |

Cell counts are the sum of `stat -json`'s `num_cells_by_type`, so `top2`'s
include its two instances of `leaf` and `leaf_b`.

- **Front end and `hierarchy` (`s0`)**: the 30 dumps differ only in the order
  the modules are listed in and in the serial numbers inside auto-generated
  names. `hierarchy` removes `unused` and leaves the other modules untouched;
  after `proc` all 30 are one structure.
- **`synth` without ABC (`s1`, `s2`)**: one structure for all 30 requests.
  Every coarse and fine pass, `techmap` included, maps the same design.
- **`s3`, the first ABC call**: four structures. All six three-source requests
  share one; the four-source requests split three ways. The extraction step
  hands ABC the same network every time -- the run logs say `Extracted 216
  gates and 364 wires to a netlist network with 148 inputs and 46 outputs`
  for `leaf_b`, `206 gates and 354 wires ... 148 inputs and 46 outputs` for
  `leaf` and `40 gates and 56 wires ... 16 inputs and 8 outputs` for `top2`
  in all 30 requests -- and ABC returns different gate mixes: for `leaf`,
  `AND 41, MUX 95, NAND 52` (the six three-source requests and eight of the
  four-source ones), `AND 48, MUX 91, NAND 53` (twelve) or `AND 44, MUX 93,
  NAND 53` (four).
- **`s6`, klt's `abc -liberty`**: eight structures, each of the four `s3`
  structures splitting further. The `stat` column has seven classes because
  `2533ad1e8bae` and `fc69b4c6e2dc` use the same numbers of the same cell
  types while being connected differently; counting cells is enough to see
  *that* ABC introduces the variation but not to tell all the variants
  apart.

So the answer to question 2 is: **not the front end, not `hierarchy`, not the
later `synth` passes -- ABC**, at both of its call sites.

### 5.3 What the read order changes before ABC, and what ABC follows

Yosys keeps a design's modules and a module's wires and cells in its own
`dict` (`kernel/hashlib.h` of the installed Yosys): the entries sit in a
vector in insertion order, iteration starts at the newest entry and walks
backwards (`begin()` is `entries.size()-1` and `operator++` decrements), and
erasing an entry moves the newest one into the freed slot. Four things were
measured on this design at `s2`, the design `synth`'s `abc` is handed:

1. **The module order and visit order.** Passes visit the modules
   newest-first: in all 30 requests the visit order of §3 is the design's
   entry list after `hierarchy`, read from its last member to its first; for
   the three-source requests that is the reverse of the request order.
   Removing `unused` reorders the others: after `hierarchy`, `dump` lists the
   modules of `top2.v, unused.v, leaf_b.v, leaf.v` as `top2, leaf, leaf_b`.
2. **The global name serial.** Every auto-generated name carries a number
   from the global counter `autoidx`, the first line of every `dump`: 22
   after `hierarchy` for all six three-source requests and 32 for all 24
   four-source requests; 1684 and 1694 at `s2`. Reading `unused.v` consumes
   ten serials although its module is then deleted, and every name generated
   afterwards -- in any module -- is shifted by ten.
3. **The declaration order, from `techmap` on.** With the serials masked,
   the sequence of `wire` and `cell` lines of each module is one class over
   all 30 requests after `coarse`, `opt -fast -full`, `memory_map` and
   `opt -full`. After `techmap` it is 3 classes for `leaf`, 2 for `leaf_b`
   and 1 for `top2`; after the last `opt -fast` (`s2`) 3, 3 and 1. The six
   three-source requests share one class; the four-source requests form two
   classes of twelve.
4. **The structure: unchanged.** All of the above leaves one structure
   (§5.2).

The declaration order does not determine what ABC returns. One of the two
four-source classes of `s2` -- twelve requests, among them `top2.v, leaf.v,
leaf_b.v, unused.v` and `top2.v, unused.v, leaf_b.v, leaf.v` -- splits into
two different `s3` structures. Two requests whose every module has the same
cells in the same order, with names that differ only in their serial numbers,
are mapped differently. §5.4 separates the two.

### 5.4 Controls on one fixed design: names move ABC, declaration order does not

Both controls start from the design right before an ABC call of the issue's
first row, written with `write_rtlil` and read back with `read_rtlil`. The
liberty modules the file also contains were removed from it, so
`read_liberty -lib` supplies them as in the flow. The round trip restores
the same module order, declaration order and names (every module's `dump`
text is identical to the in-memory design's). From that one design, at each
of the two call sites:

- **rename only**: every auto-generated (`$...`) wire and cell name replaced
  by a salted hash of itself, 4 salts, order untouched;
- **reorder only**: the wire declarations and the cell declarations of each
  module shuffled, 8 shuffles, names untouched.

Then the rest of klt's flow runs to its end. Structure before the ABC call
was one class in every variant, as it must be.

| | Variants | Distinct structures after the ABC call | Mapped instances | Area (um2) |
| --- | ---: | ---: | --- | --- |
| `synth`'s `abc`: unchanged | 1 | 1 | 692 | 36459.7632 |
| `synth`'s `abc`: renamed | 4 | **4**, none equal to the unchanged one | 680--692 | 36487.9872--37032.7104 |
| `synth`'s `abc`: shuffled | 8 | **0** new: all 8 equal to the unchanged one | 692 | 36459.7632 |
| klt's `abc -liberty`: unchanged | 1 | 1 | 691 | 36629.1072 |
| klt's `abc -liberty`: renamed | 4 | **4**, none equal to the unchanged one | 687--691 | 36617.8176--36716.6016 |
| klt's `abc -liberty`: shuffled | 8 | **0** new: all 8 equal to the unchanged one | 691 | 36629.1072 |

The shuffled designs' final netlists are byte-identical to the unchanged
one's, so this does not rest on the structure hash alone. Reordering the
declarations of one design through an RTLIL round trip does not move ABC at
all, which is the opposite of what the declaration-order classes of §5.3
would suggest; renaming does, at both call sites. The names ABC is given
carry Yosys's serials, and the serials depend on which files were read before
(§5.3 item 2) -- that is the path by which `unused.v` moves the netlist.

The round trip is itself a third observation. Its "unchanged" row is **not**
the in-memory flow's result: the same request mapped in one Yosys process
gives 696 instances in 36900.0576 um2 (§2), and mapped from its own RTLIL
gives 692 in 36459.7632 um2, although names, order, structure and `autoidx`
are identical. ABC's result therefore also depends on state that `dump` does
not show, and that state was not isolated.

### 5.5 What remains unknown

- Which order Yosys's `abc` pass actually derives from the names, and what
  the hidden state of the round trip is. The pass's source was not available
  on the host (the installed tree ships headers, not `passes/techmap/abc.cc`),
  and the BLIF it extracts numbers its signals by a traversal that was not
  matched to a cell or wire ordering. Established is only: names move the
  result, declaration order does not, and names plus order do not explain
  all of it.
- Whether the declaration-order classes of §5.3 matter at all, or only
  coincide with the name changes. They do not determine the outcome.
- Whether a canonical *naming* step before each `abc` call would make the
  mapping independent of the request. The round-trip result says such a step
  would itself move the netlist of every request, and whether its output is
  stable under the hidden state is untested.
- The figures are specific to the toolchain of §1. That ABC is where the
  variants appear was established on it and is expected to hold for other
  builds; the class membership of §3 is not.

## 6. Question 1, part three: what a canonical read order does and does not remove

**Order: yes.** With a fixed key, a given *set* of sources is always read in
one order, so the request-order dependence of §3 disappears: each row of §4
is one netlist for a set, where §3 has 2 or 6.

**Unused sources: no.** Path-sorted (byte order) gives 695 instances /
36756.1152 um2 without `unused.v` and 692 / 36524.6784 with it; SHA-256-sorted
goes from 695 to 697 instances (§4). The reason is
§5.3 item 2: a file that is read consumes serials whether or not its modules
survive `hierarchy`, the serials are part of the names ABC is given, and
those names move ABC (§5.4). Removing this dependence needs either dropping
unused sources before the read (which needs an elaboration first) or making
ABC's input independent of the request (§9).

### 6.1 The key matters beyond the order it picks

- **Path-sorted keys the netlist to file locations.** Renaming or moving a
  file changes the order and the netlist. A content-digest key keys it to
  content only; two files with identical content (as `leaf.v` and a copy)
  need a tie-break, and a path is the natural one.
- **A path comparison is part of the key.** Byte order and `en_US.UTF-8`
  select different netlists with `unused.v` named (§4). An implementation must
  fix the comparison (byte order), for a path key or a path tie-break, and not
  take it from the host's locale.
- **Neither key leaves older reports valid.** A committed report records the
  netlist its own, non-canonical order produced; after a change of default
  the same request maps to a different netlist than its report says, which is
  the `--check` question of §8.

### 6.2 Reordering can change elaboration itself: `` `define `` carries across files

Three probes were run on two tiny files, `a` then `b`, in both orders, with
one `read_verilog` per file (klt's form) and with a single
`read_verilog a.v b.v`:

| Probe | Result on Yosys 0.67 |
| --- | --- |
| `a.v` has `` `define W 8 `` and uses it; `b.v` uses `` `W `` and does not define it | **`b.v` elaborates when read after `a.v`, and fails when read before it -- in both forms**, with `Unimplemented compiler directive or undefined macro` naming `` `W ``. The define table lives in the Verilog front end and survives later `read_verilog` calls; `design -reset` does not clear it either. |
| `a.v` has `` `default_nettype none ``; `b.v` relies on an implicit net | `b.v` elaborates in all four cases, with `Warning: Identifier ... is implicitly declared`. The directive is honoured only inside the file that carries it (a file holding both the directive and the implicit net is refused with ``is implicitly declared and `default_nettype is set to none``); it does not reach another file. |
| `a.v` has `` `timescale 1ns/1ps ``; `b.v` has none | No effect; no `timescale` attribute is recorded in the `dump` of either module. |

So with today's script, a source list's order is part of a design's
elaboration whenever one file's `` `define `` is used by a file after it.
Such a request is already order-dependent in a way `netlist_sha256` shows; a
canonical read order would change its netlist *legitimately* (the design
changed), which is indistinguishable, in the report, from the mapping
artifact. A canonical order therefore needs a guard: refuse, or at least
name, requests in which a source defines a macro another source uses.

The same hazard applies to `--order-sensitivity` variants that reorder
files (§7.2); the declaration-order variants already handle their version of
it ("Non-constant range in declaration" variants are reported and excluded).

## 7. Question 4

### 7.1 `klt equiv` proves the variants equivalent

Gate versus gate, each side one run's `top2_synth.v` with the liberty of §1,
`"engine": "yosys-sequential"`, `timeout_s` 600:

| Gold | Gate | Verdict | Registers mapped | Elapsed |
| --- | --- | --- | ---: | ---: |
| issue row 1 (`31a2af36...`, 696) | issue row 4 (`2533ad1e...`, 697) | `equivalent` | 224 | 22 s |
| issue row 1 (`31a2af36...`, 696) | issue row 2 (`f57492b1...`, 695) | `equivalent` | 224 | 35 s |
| `2533ad1e...` (697) | `fc69b4c6...` (697) | `equivalent` | 224 | 37 s |

In each, the register-transition check reports `proven`, with all 8 primary
output bits and 448 flip-flop input bits proven equal for every state and
input. The variants are different mappings of the same function, not
different functions.

RTL versus gate (the `klt synthesize --verify-equivalence` shape: gold = the
three RTL files, gate = row 1's netlist with the `pdk` block) is
**inconclusive** on this design and is recorded as such: exit 4, the
register-transition check `unsupported` ("ambiguous register map: 2 gold and
1 gate registers share a stable name"), no counterexample found. That is a
limit of RTL-versus-gate on a memory-inference design, not of the variant
pairs.

### 7.2 Should `--order-sensitivity` extend to the source list?

Yes. On this design the existing flag does not see the effect at all:

```
klt synthesize request.json --order-sensitivity 8 --seed 0 --format json
```

on the issue's first row reports `sensitivity.status` `ok`, 8 movable
declarations, 8 variants measured and none failed, `instance_count` `{min:
696, median: 696, max: 696}` and `area_um2` `{min: 36900.0576, median:
36900.0576, max: 36900.0576}` -- every declaration-order permutation of this
design maps to the as-written figures -- while the source list moves the same
two figures over 691--697 and 36507.744--36900.0576 (§3). A request whose
figures are stable under `--order-sensitivity` is not thereby stable.

Recommendation, for the follow-up issue:

- Add the source list as a second thing `--order-sensitivity` permutes -- a
  variant stages the same copies and only changes the `sources` order handed
  to the script, which is less machinery than the declaration rewrite -- and
  report its band in its own block or under its own `scope`, since the two
  bands answer different questions (declaration noise inside a module;
  file-order noise across the design).
- A file-order permutation is **not** semantics-preserving in general (§6.2).
  Variants that fail to elaborate are reported and excluded, as the
  declaration variants are; and a request in which any source contains a
  `` `define `` should not have its files permuted silently -- the elaborated
  design may differ without an error. Detect and report that case (`status` +
  `reason`), or skip the source permutation for it.
- Report the band as a noise floor, not as a fix. The fix for the noise is
  §8's decision; the band tells a caller how far to trust a single run until
  then.

## 8. Question 3: recommendation on a canonical read order

The evidence: a canonical read order is sound and cheap, removes the
request-order dependence completely (§4, §6), does not touch the unused-
source dependence (§6), and can change elaboration for requests that rely on
file order for macros (§6.2). It moves the netlist of the requests whose
current netlist is not the canonical one: with the key recommended below
(SHA-256 content digest, ascending) that is, in §3, 2 of the 6 three-source
orders (the two that give `31a2af36313e`; the other 4 already give the
canonical `f57492b1fd7c`) and 20 of the 24 four-source orders (the 4 that
give `fc69b4c6e2dc` already do). The other 6 orders differ from the
canonical order yet already map to its netlist, so "order differs" is not
the same count as "netlist moves". A byte-order path key is not
interchangeable with the digest key: its canonical four-source netlist is
`6545d0ef37f1`, which only 3 of the 24 orders give, so 21 would move.

**Recommendation: opt-in first.** A request-level field that asks for the
canonical order, off by default, so that no existing request or committed
report changes and `--check` needs no tolerance:

1. **Now (separate issue, behaviour change):** an opt-in request field --
   name to be chosen in that issue; something like `"source_order":
   "canonical"` beside `sources` -- that sorts the `sources` for the
   `read_verilog` lines by SHA-256 content digest, path in byte order as the
   tie-break (§6.1).
   Refuse the combination when a source defines a macro another source uses
   (§6.2), with the same exit-1 shape as other request errors. Record the
   canonical order in the report so `--check` compares it. The field is
   additive and needs no `schema_version` bump.
2. **Then, if adopted:** default the field on, and have `--check`/`--rerun`
   treat a report recorded without the field as an older order: compare the
   figures and flag the difference as the expected one-time move rather than
   drift, or require `--rerun` to re-baseline. This is the step that needs an
   operator decision, because every committed `synthesize` report whose
   netlist is not the canonical one has a
   `netlist_sha256_banner_normalised` that becomes stale at once.
3. **Separately (proposal, not a decision):** the unused-source dependence
   needs its own change -- either drop sources that declare only modules
   `hierarchy` removes and re-read the rest (a two-pass flow; the first pass
   needs the same `define` guard), or make ABC's input independent of the
   request (§9). Neither is needed for step 1 to be worth doing.

Alternative considered: **no change**, document the dependence and extend
`--order-sensitivity`. It leaves 30 requests for one design mapping to 8
netlists, which is the reproducibility gap the issue names; it is the
fallback if the `define` guard proves too restrictive in practice.

Alternative considered: **default on, with tolerance for older reports**,
skipping the opt-in step. It reaches the reproducible state one issue sooner,
but it moves every non-canonical request on the day it lands and needs the
`--check` tolerance in the same change; the opt-in step costs one issue and
lets the operator see the size of the move (how many committed reports
change) before committing to it.

## 9. Follow-up proposals (not implemented here)

Listed for filing; each is a behaviour change with its own acceptance
criteria.

- **Canonical source order, opt-in** (§8 step 1), then default with `--check`
  handling for reports recorded before it (§8 step 2).
- **`--order-sensitivity` over the source list**, with the `` `define ``
  guard (§7.2).
- **Unused-source independence**: drop sources that contribute only modules
  `hierarchy` removes (two-pass read), or canonicalise what ABC is given at
  each `abc` call. The second would be expected to remove the
  declaration-order sensitivity of #10226 at its root as well, since the
  symptom there is the same one (an unchanged pre-ABC netlist, a changed
  mapping); §5.4 says it cannot be a re-sort of declarations alone, that a
  renaming step changes the netlist of every request by itself, and that
  some of the dependence is on state this investigation could not see, so it
  is most likely an upstream Yosys change.
- **Instrumentation note**: `write_json` must not be used as an observer
  inside this flow (§5.1); worth recording wherever klt's Yosys scripting is
  described.
- **#10945 (PR #10985)** is independent and complementary: it names the
  unused sources and records the order a report was made with. Whichever of
  the above lands, a report should still say which order produced it.

## 10. Re-running this

The four RTL files of §1.1 in one directory, then for each row a request
file whose `sources` is that row (paths are resolved relative to the request
file):

```sh
export PDK_ROOT=/path/to/pdk PDK=gf180mcuD
klt synthesize request.json --format json \
  | jq '{instance_count, area_um2, netlist_sha256_banner_normalised}'
```

Rows 1 and 4 of the issue's table are `"sources": ["top2.v", "leaf.v",
"leaf_b.v"]` and `"sources": ["unused.v", "top2.v", "leaf.v", "leaf_b.v"]`
and give the two figures in §2 on the toolchain of §1.

For §5, the Yosys script klt ran is `<run>/synth_top2.run.ys`; `yosys -s` on
it reproduces the netlist. A stage dump of §5.1 is a copy of that script in
which `synth -top top2` and what follows are replaced by the commands of the
stage's row and every row before it, followed by:

```
tee -q -o <stage>.stat.json stat -json
tee -q -o <stage>.dump dump
```

The `stat` column of §5.2 is reproducible from those files alone
(`jq '.modules | map_values(.num_cells_by_type)'`); the serials and the
declaration order of §5.3 are read off the `dump` text (the `autoidx` line,
then the `wire` and `cell` lines of each module). For §5.4, replace `synth
-top top2` by the rows of §5.1 up to `s2` (or `s5`), add `write_rtlil
design.il`, and in a second invocation `read_liberty -lib <liberty>`,
`read_rtlil design.il`, the `abc` command of that site and the rest of the
script, on `design.il` as written, renamed and shuffled.

The controls of §5.4 and the probes of §6.2 are scratch scripts written for
this investigation and are not committed; §5.4 and §6.2 state what each runs.
The `klt equiv` requests of §7.1 are, per pair:

```json
{"engine": "yosys-sequential", "timeout_s": 600,
  "gold": {"sources": ["<one run>/top2_synth.v"], "top": "top2", "liberty": "<liberty>"},
  "gate": {"sources": ["<other run>/top2_synth.v"], "top": "top2", "liberty": "<liberty>"}}
```

## Related

- [`docs/cli/synthesize.md`](../cli/synthesize.md), "Declaration-order
  sensitivity" -- `--order-sensitivity` (#10226, #10756), the flag §7.2
  proposes to extend.
- [`docs/design/sequential-equivalence-survey.md`](sequential-equivalence-survey.md)
  -- the engine §7.1 used.
- Issue #10945 / PR #10985 -- name the unused sources and record the source
  order in the report; not merged at the time of writing.
