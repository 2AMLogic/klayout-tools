# Validating candidates through real routing

Phase 4 of Epic #8890, second increment (#10005). The search reports a
bounded set of legal placements, best first, each legal by the geometry
oracle alone ([first increment](../space/README.md)). This increment feeds
them through the existing routing and project-check flow and keeps the
first that clears every stage: `klt gen-compose` routes the case's nets at
the candidate's explicit coordinates, every net must be drawn and land on
its pins, the stream must place each block where the candidate said, and the
declared checks must pass on that stream. When none clears them, every
candidate is reported with the stage that rejected it.

## The fixtures

Three 10 × 10 µm blocks share [one layout](cells.gds), written by
[make_cells.py](make_cells.py): `src` has `out` on its right edge, `sink`
has `in` on its left edge half a micrometre higher, and `cap` has no port.
Each body is `activ` and each port a met1 pad. [Case](case.json) ·
[Dense pair](pair-case.json)

| Declaration | Value | Meaning |
|---|---|---|
| `core_nm` | `[0, 0, 30600, 10000]` | One row, exactly: three blocks and two 300 nm channels. |
| `clearance_nm` | 300 | The deck's diffusion spacing: every arrangement is DRC-legal geometry. |
| `connectivity[]` | `sig`: `src.out` – `sink.in` | The one connection a floorplan has to make. |
| `router` | `metal2`, 0.42 µm | `klt gen-compose` routes on met1 with a 420 nm wire. |
| `checks.drc` | deck `sky130` | The routed stream must be DRC-clean. |

The six arrangements of the three blocks in that row are all the same
30.6 × 10 µm box, 1.96% open: the geometry oracle ranks them equal and
every one hits the 3% target. The router can tell them apart. Where `src`
and `sink` are adjacent, the 300 nm channel is narrower than the wire and
the jog between the two ports has no room; where `cap` sits between them,
the router detours around it.

## Recorded runs

Seed 9278 and 64 attempts, the CLI defaults. The flow tries candidates in
the search's order and stops at the first that passes; the record keeps
every candidate, tried with `--all-candidates`. [Comparison](../comparison.json)

| Case | Candidates | Rejected at routing | Routed, landed, DRC-clean | Outcome | Retained |
|---|---:|---:|---:|---|---|
| [Routed candidates](case.json) | 6 | 4 | 2 | `verified_routed`, 1.96% open, target hit | candidate 4, `sink` · `cap` · `src` |
| [Dense pair](pair-case.json) | 2 | 2 | 0 | `route_rejected`: every candidate names `routing` and `sig` | none |
| [Five-transistor OTA](ota-case.json) | 8 | 6 | 2 | `verified_routed`, 42.39% open, target missed | candidate 6 |

| Case | Attempt | Left to right | Open area | Stage reached | Verdict |
|---|---:|---|---:|---|---|
| Candidates | 0 | `cap` `sink` `src` | 1.96% | routing | `unrouted`: `sig` |
| Candidates | 5 | `src` `sink` `cap` | 1.96% | routing | `unrouted`: `sig` |
| Candidates | 6 | `sink` `src` `cap` | 1.96% | routing | `unrouted`: `sig` |
| Candidates | 10 | `cap` `src` `sink` | 1.96% | routing | `unrouted`: `sig` |
| Candidates | 12 | `sink` `cap` `src` | 1.96% | checks | passed, DRC clean |
| Candidates | 50 | `src` `cap` `sink` | 1.96% | checks | passed, DRC clean |
| OTA | 5 | three blocks in one column, six orders | 14.12% | routing | `unrouted`: `N1`, `VOUT` |
| OTA | 45 | `diffpair` over `tail`, `mirror` beside | 42.39% | checks | passed, DRC clean, LVS match |
| OTA | 0 | the compact row of #8894 | 42.51% | checks | passed, DRC clean, LVS match |

The OTA is the held-out design of the frozen corpus (#8894), here placed by
the search instead of the compact column. Its six densest arrangements stack
the three blocks in one column; in every order the two `diffpair`–`mirror`
nets would have to cross the diffpair, and the router reports them unrouted.
The two that put `mirror` beside `diffpair` route all four nets, and the
retained one is 0.11 points denser than the column placer's row. No
arrangement comes near 3%: three elongated blocks a micrometre apart leave
at least 14% of their box open before any route is drawn.

A rejected candidate never reaches the checks: the four dense arrangements
are reported at `routing` and DRC ran twice, not six times.

## Outcomes

| Outcome | Meaning |
|---|---|
| `verified_routed` | A candidate routed, landed on its pins, placed as claimed, and passed every declared check. `target_met` says whether that placement meets the open-area target. |
| `routed_unchecked` | The same, in a case that declares no check to run. |
| `route_rejected` | At least one candidate was tried and none cleared every stage; each is reported with its stage. |
| `verified_geometry` | The search's own verdict: a legal placement meets the target, and nothing was routed. |
| `budget_exhausted` | The search's own verdict: no legal placement met the target within the budget. |
| `proven_infeasible` | The search's own area proof. |

A case that declares no flow keeps its geometry outcome unchanged.

## Run and replay

From the repository root, with the sky130A PDK resolvable:

```sh
d=benchmarks/macro-packing/routed-candidates
uv run --frozen python scripts/route_macro_packing.py "$d/case.json" --out "$PWD/out" \
    --all-candidates > flow.json
uv run --frozen python scripts/compare_macro_packing.py --measure \
    > benchmarks/macro-packing/comparison.json
```

Without `--all-candidates` the flow stops at the first passing candidate.
`--search FILE` routes the candidates of a saved `search_macro_packing.py`
report. It rechecks geometry and ranks the saved candidates against the
current case before routing. `--pdk-root DIR` routes and checks against
one install. `--out` accepts a path relative to the caller's working
directory. The report names, for the retained placement, its
selected rectangles, orientations, explicit coordinates and transformed
ports, the cells and digests compose placed, the routed stream, and each
check's native status. Each candidate's directory keeps its request, the
compose response, the stream, the placement read back from it and every
native check report.

The OTA's three cells are the corpus recipe's generator outputs, written
without timestamps by [make_ota_cells.py](make_ota_cells.py); the tests
regenerate them and compare the bytes. The case declares each generated
port in nm from its cell's lower-left corner.

## Manifest additions

| Field | Meaning |
|---|---|
| `connectivity[]` | `{net, pins: [{block, port}]}`: the connections to route, named as `klt gen-compose` `connectivity[]` names them. Every port must be declared by every variant of its block. |
| `router` | The `klt gen-compose` `routing` object: `layer_role` and `width_um`, optionally `cross_block_layer_role` and `cross_block_width_um`. |
| `checks` | The project checks on the routed stream: `drc` is `{deck, top?}`, `lvs` is `{deck, reference, top?}` with the reference netlist relative to the case. A check passes at `clean` or `match`. |

A net needs a router and a router needs a net; checks need both. An invalid
declaration gives no verdict: the verifier exits `2` with
`invalid_connectivity`, `invalid_router` or `invalid_checks`. The geometry
oracle ignores all three, so a flow changes no geometry verdict.
