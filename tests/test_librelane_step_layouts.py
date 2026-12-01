"""LibreLane's step unit tests as layout inputs: what ``klt drc``, ``klt diff``
and ``klt lvs`` say about layouts we did not write, against the verdict each
upstream ``handler.py`` expects (issue #8208, slice 2 of #8206).

``librelane-step-unit-tests`` pins small sky130A layouts beside the outcome
LibreLane's own harness asserts for them. The handlers are Python assertions
against LibreLane step state, so every expectation is *transcribed* from the
pinned tree (``helpers/librelane_step_cases.py``; the pin SHA and the per-case
tables are in ``docs/design/librelane-step-layouts.md``) -- never imported or
executed. This module runs only ``klt``; Magic's and Netgen's measurements
live as text in that document, which also holds the explained
non-disagreements and the links to the filed ones.

Read the case names with care: at the pin ``klayout.drc/001-drc_clean``
expects violations and ``002-drc_vios`` expects none. A row asserts what its
handler says, not what its directory is called.

The test prerequisites depend on the row:

- the corpus cache (``requires_corpus("step-unit-tests")``, issue #8207);
- a real sky130A install, for the rows that need the PDK's own deck, its
  LEF/GDS views or its SPICE pin orders (CI ships Liberty data only);
- standalone KLayout for native DRC (>= 0.30.12 for the two clean-GDS
  assertions), and the ``netgen`` binary for netgen-engine LVS.

Every row reads its case's ``config.json`` the way LibreLane's step does --
the deck, its ``-rd`` switches, the top cell, the cell library, the pin-order
files -- so the fixture's own settings drive the run rather than a copy of
them. Nothing in the cache is modified: a derived input (a joined Verilog
reference, a shadow install carrying a bad LEF) is written under ``tmp_path``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers import librelane_step_cases as cases
from helpers.librelane_corpus import corpus_provenance, requires_corpus
from klayout_tools.drc_klayout_app import _klayout_app_version
from klayout_tools.drc_klayout_list import list_klayout_deck_rule_categories

pytestmark = requires_corpus(cases.CORPUS)


@pytest.fixture(autouse=True)
def attest_corpus(record_property):
    """Every row attests the corpus it read: name, URL, the pin its cache was
    verified at (marker and real ``HEAD``), and the path."""
    record_property(
        "librelane_corpus",
        json.dumps(corpus_provenance(cases.CORPUS), sort_keys=True),
    )


@pytest.fixture(scope="module")
def native_klayout_version() -> str | None:
    binary = cases.klayout_binary()
    if binary is None:
        pytest.skip(cases.NO_KLAYOUT)
    return _klayout_app_version(binary)


@pytest.fixture
def attest_native_klayout(row, native_klayout_version, record_property):
    version = native_klayout_version
    record_property("klt_native_klayout_version", version or "unknown")
    if row.case in {"002-drc_vios", "003-no-drc"} and (
        version is None or tuple(map(int, version.split("."))) < (0, 30, 12)
    ):
        pytest.skip(
            f"Standalone KLayout {version or 'unknown'}: this clean GDS requires "
            ">= 0.30.12 (0.30.10 reports four m3.4 enclosure findings; "
            "https://github.com/2AMLogic/klayout-tools/issues/8394)"
        )


@pytest.fixture(scope="module")
def native_manifest(tmp_path_factory, native_klayout_version) -> Path:
    """The deck's declared rule categories under LibreLane's switches, derived
    once by klt's empty-layout listing and written as an
    ``--expect-rule-categories-file`` manifest. The names come from the deck
    alone, never from an accepted run, so a coverage assertion made with them
    is not circular."""
    variant = cases.install(cases.NATIVE_DECK)
    native, deck_vars = cases.native_args(variant, top="inverter")
    deck_file = native[native.index("--deck-file") + 1]
    listing = list_klayout_deck_rule_categories(
        deck_file,
        deck_vars=deck_vars,
        pdk_variant=cases.VARIANT,
        pdk_root=str(variant.root),
    )
    assert listing["basis"] == "empty_layout_run"
    assert listing["rule_categories"], "the deck declares no rule category"
    manifest = tmp_path_factory.mktemp("manifest") / "rule-categories.txt"
    manifest.write_text("\n".join(listing["rule_categories"]) + "\n", encoding="utf-8")
    return manifest


def _record_drc(record_property, label: str, run: cases.KltRun) -> None:
    report = run.payload
    assert report["provenance"]["deck"]["content_hash"].startswith("sha256:")
    record_property(f"klt_{label}_exit", run.code)
    record_property(f"klt_{label}_status", report["status"])
    record_property(f"klt_{label}_violation_count", report["violation_count"])
    record_property(
        f"klt_{label}_rule_counts", json.dumps(report["rule_counts"], sort_keys=True)
    )
    record_property(
        f"klt_{label}_deck_hash", report["provenance"]["deck"]["content_hash"]
    )


def _assert_verdict(
    record_property, label: str, run: cases.KltRun, verdict: str
) -> None:
    assert (run.code, run.payload["status"]) == (
        cases.VERDICT_EXIT[verdict],
        verdict,
    ), run
    assert (run.payload["violation_count"] > 0) == (verdict == "violations")
    _record_drc(record_property, label, run)


@pytest.mark.parametrize("row", cases.KLAYOUT_DRC, ids=lambda row: row.case)
@pytest.mark.usefixtures("attest_native_klayout")
def test_klayout_drc_verdict_is_the_class_the_handler_asserts(
    row, record_property, capsys, native_manifest
):
    """``klt drc --engine klayout`` on the case's GDS with the deck and the
    switches its ``config.json`` gives LibreLane's own ``KLayout.DRC`` step.

    A zero-finding run is never trusted bare: with no manifest it is
    ``coverage_unknown`` (exit 4), and it becomes ``clean`` only once the
    deck's declared categories are proven present. The ``002`` row adds the
    negative control -- ``001``'s GDS under the same deck must be flagged --
    so the clean verdict is the deck's finding, not a deck that ran nothing.
    """
    config = cases.config_of("klayout.drc", row.case)
    assert config["PDK"] == cases.VARIANT
    gds = cases.case_dir("klayout.drc", row.case) / "inverter.gds"
    native, _ = cases.native_args(
        cases.install(cases.NATIVE_DECK), config["DESIGN_NAME"]
    )

    if row.verdict == "bad_input":
        error = cases.error_envelope(cases.klt(capsys, "drc", str(gds), *native), "drc")
        assert cases.STREAM_UNKNOWN in error["message"]
        record_property("klt_verdict", "bad_input")
        return

    bare = cases.klt(capsys, "drc", str(gds), *native)
    if row.coverage_proof:
        assert (bare.code, bare.payload["status"]) == (4, "coverage_unknown")
        record_property("klt_bare_exit", bare.code)
        record_property("klt_bare_status", bare.payload["status"])
    proven = cases.klt(
        capsys,
        "drc",
        str(gds),
        *native,
        "--expect-rule-categories-file",
        str(native_manifest),
    )
    _assert_verdict(record_property, "native", proven, row.verdict)

    if row.negative_control is None:
        return
    control = cases.case_dir("klayout.drc", row.negative_control)
    control_rules = cases.klt(capsys, "drc", str(control), *native).payload[
        "rule_counts"
    ]
    assert control_rules, "the negative control is not a violating layout"
    guarded = cases.klt(
        capsys,
        "drc",
        str(gds),
        *native,
        "--expect-rule-categories-file",
        str(native_manifest),
        "--negative-control",
        str(control),
    )
    assert (guarded.code, guarded.payload["status"]) == (0, "clean")
    assert guarded.payload["negative_control"]["status"] == "passed"
    assert guarded.payload["negative_control"]["rules_found"] == sorted(control_rules)
    record_property(
        "klt_negative_control_violation_count",
        guarded.payload["negative_control"]["violation_count"],
    )


@pytest.mark.parametrize("row", cases.KLAYOUT_XOR, ids=lambda row: row.case)
def test_klayout_xor_polygon_count_is_the_metric_the_handler_asserts(
    row, record_property, capsys
):
    """``klt diff --flattened --top <DESIGN_NAME>`` on the Magic and KLayout
    streams the case names.

    LibreLane's XOR is polygons only and skips ``KLAYOUT_XOR_IGNORE_LAYERS``;
    ``klt diff`` compares labels too and ignores no layer. So the row asserts
    the exact nonzero polygon count per layer (the case table's ``layers``, so
    an ignored layer's polygon that vanishes or moves is caught), the sum over
    the layers outside the case's ignore list -- the count LibreLane's metric
    reports -- against the handler, and the label result on its own: three
    layers differ in every valid case, which is why a zero-polygon case still
    exits ``3``.
    """
    config = cases.config_of("klayout.xor", row.case)
    case = cases.case_dir("klayout.xor", row.case)
    top = config["DESIGN_NAME"]
    assert config["PDK"] == cases.VARIANT
    run = cases.klt(
        capsys,
        "diff",
        str(case / "inverter.magic.gds"),
        str(case / "inverter.klayout.gds"),
        "--top",
        top,
        "--flattened",
    )

    if row.expected is None:
        assert cases.STREAM_UNKNOWN in cases.error_envelope(run, "diff")["message"]
        record_property("klt_verdict", "bad_input")
        return

    report = run.payload
    assert (report["mode"], report["top"]) == ("flattened", top)
    assert not report["truncated"]
    by_layer = {
        (entry["layer"], entry["datatype"]): entry["xor_polygon_count"]
        for entry in report["layers"]
    }
    ignore = {
        tuple(int(part) for part in name.split("/"))
        for name in config["KLAYOUT_XOR_IGNORE_LAYERS"]
    }
    counted = sum(count for layer, count in by_layer.items() if layer not in ignore)
    nonzero = {layer: count for layer, count in by_layer.items() if count}
    record_property(
        "klt_xor_polygons_by_layer",
        json.dumps(sorted(f"{layer}/{datatype}" for layer, datatype in nonzero)),
    )
    record_property(
        "klt_xor_ignore_layers", json.dumps(config["KLAYOUT_XOR_IGNORE_LAYERS"])
    )
    record_property("klt_xor_counted_polygons", counted)
    record_property("klt_labels_equal", report["labels"]["equal"])
    record_property(
        "klt_label_layers_differing", report["labels"]["different_layer_count"]
    )
    record_property("klt_exit", run.code)
    # The exact polygons per layer, so a difference that moves to another layer
    # or vanishes from an ignored one is caught, not only a changed sum.
    assert nonzero == row.layers
    assert counted == row.expected
    # Every valid case differs in labels on the same layers, so each exits 3
    # whatever its polygon count.
    assert report["labels"]["equal"] is False
    assert report["labels"]["different_layer_count"] == cases.XOR_LABEL_LAYERS_DIFFERING
    assert len(report["labels"]["layers"]) == cases.XOR_LABEL_LAYERS_DIFFERING
    assert run.code == 3


@pytest.mark.parametrize("row", cases.MAGIC_VALID, ids=lambda row: row.case)
def test_magic_drc_curated_verdict_is_the_class_the_handler_asserts(
    row, record_property, capsys, tmp_path
):
    """``klt drc --deck sky130`` (klt's curated deck, the default engine) on
    the case's stream. An ``MAGIC_UNASSERTED`` row is run and recorded only:
    upstream ignores it because Magic disagrees with its own handler."""
    layout, _ = cases.magic_layout(capsys, tmp_path, row, record_property)
    run = cases.klt(capsys, "drc", str(layout), "--deck", "sky130")
    _record_drc(record_property, "curated", run)
    if row.case not in cases.MAGIC_UNASSERTED:
        _assert_verdict(record_property, "curated", run, row.verdict)


@pytest.mark.parametrize("row", cases.MAGIC_VALID, ids=lambda row: row.case)
@pytest.mark.usefixtures("attest_native_klayout")
def test_magic_drc_native_verdict_agrees_with_the_curated_one(
    row, record_property, capsys, tmp_path, native_manifest
):
    """The same stream under the PDK-native ``sky130A_mr.drc`` with LibreLane's
    switches and its rule coverage proven. Magic's handler is the oracle for
    the class; the curated deck is klt's own, so for a row with no trustworthy
    handler the two klt engines must at least agree with each other."""
    layout, _ = cases.magic_layout(capsys, tmp_path, row, record_property)
    top = cases.config_of("magic.drc", row.case)["DESIGN_NAME"]
    native, _ = cases.native_args(cases.install(cases.NATIVE_DECK), top)
    run = cases.klt(
        capsys,
        "drc",
        str(layout),
        *native,
        "--expect-rule-categories-file",
        str(native_manifest),
    )
    if row.case not in cases.MAGIC_UNASSERTED:
        _assert_verdict(record_property, "native", run, row.verdict)
        return
    _record_drc(record_property, "native", run)
    curated = cases.klt(capsys, "drc", str(layout), "--deck", "sky130")
    assert (curated.code, curated.payload["status"]) == (
        run.code,
        run.payload["status"],
    )


def _bad_gds_named_gds(capsys, tmp_path: Path, gds: Path) -> None:
    """``006``: the file is JSON despite its name. Positionally klt reads such
    a file as the request document itself; naming it as the request's ``file``
    reaches the stream reader, which is what Magic's handler reacts to."""
    assert gds.read_text(encoding="utf-8").lstrip().startswith("{")
    cases.error_envelope(cases.klt(capsys, "drc", str(gds), "--deck", "sky130"), "drc")
    request = tmp_path / "drc-request.json"
    request.write_text(
        json.dumps({"schema": "klt.drc.request/1", "file": str(gds), "deck": "sky130"}),
        encoding="utf-8",
    )
    error = cases.error_envelope(cases.klt(capsys, "drc", str(request)), "drc")
    assert cases.STREAM_UNKNOWN in error["message"]


def _bad_lef(capsys, tmp_path: Path, row: cases.MagicDrcRow) -> None:
    """``007``: the LEF with a stray token, given to ``klt drc`` directly, then
    substituted into the DEF merge through a shadow install."""
    variant = cases.install(cases.CELL_LEF, cases.CELL_GDS)
    config = cases.config_of("magic.drc", row.case)
    lef = cases.resolve(config["CELL_LEFS"][0], "magic.drc", row.case, variant)
    assert not lef.is_relative_to(variant.variant_dir)
    direct = cases.error_envelope(
        cases.klt(capsys, "drc", str(lef), "--deck", "sky130"), "drc"
    )
    assert "line=18" in direct["message"]
    merged = cases.merge_def(
        capsys, tmp_path, row.case, cases.shadow_install(tmp_path, variant, lef)
    )
    error = cases.error_envelope(merged, "place-and-route")
    assert "inverter.def" in error["message"] and "line=18" in error["message"]


@pytest.mark.parametrize("row", cases.MAGIC_BAD, ids=lambda row: row.case)
def test_magic_drc_bad_input_is_the_contract_error_envelope(
    row, record_property, capsys, tmp_path
):
    """Malformed inputs must yield the error envelope, never a traceback.

    ``005``: a DEF with a doubled statement terminator at line 33, refused
    before the GDS merge (#8289, fixed by #8296). ``006``: a JSON file named
    ``.gds``. ``007``: a LEF with a stray token.
    """
    if row.case == "005-bad-def":
        run = cases.merge_def(
            capsys, tmp_path, row.case, cases.install(cases.CELL_LEF, cases.CELL_GDS)
        )
        record_property("klt_from_def_exit", run.code)
        record_property(
            "klt_from_def_status", run.payload and run.payload.get("status")
        )
        error = cases.error_envelope(run, "place-and-route")
        assert "empty statement" in error["message"] and "line 33" in error["message"]
        assert not list((tmp_path / "merged").glob("*.gds"))
    elif row.case == "006-bad-gds":
        _bad_gds_named_gds(
            capsys, tmp_path, cases.case_dir("magic.drc", row.case) / "inverter.gds"
        )
    else:
        _bad_lef(capsys, tmp_path, row)
    record_property("klt_verdict", "bad_input")


def _lvs_request(
    tmp_path: Path,
    row: cases.LvsRow,
    engine: str,
    verilog: tuple[str, ...],
    pin_orders: list[str],
) -> Path:
    """The request for one probe: the case's extracted SPICE against the
    reference Verilog -- the case's own ``.pnl.v`` for the first probe, else a
    copy under ``tmp_path`` with the further modules joined after it, the way
    ``LVS_INCLUDE_MARCO_NETLISTS`` feeds Netgen."""
    config = cases.config_of("netgen.lvs", row.case)
    state = cases.state_of("netgen.lvs", row.case)
    case = cases.case_dir("netgen.lvs", row.case)
    assert Path(state["pnl"]).name == verilog[0]
    if len(verilog) == 1:
        reference = case / verilog[0]
    else:
        reference = tmp_path / "joined-reference.v"
        reference.write_text(
            "".join(
                (case / name).read_text(encoding="utf-8") + "\n" for name in verilog
            ),
            encoding="utf-8",
        )
    request = tmp_path / "lvs-request.json"
    request.write_text(
        json.dumps(
            {
                "engine": engine,
                "layout": {
                    "netlist": str(case / state["spice"]),
                    "top": config["DESIGN_NAME"],
                },
                "reference": {
                    "netlist": str(reference),
                    "top": config["DESIGN_NAME"],
                    "form": "gate-level-verilog",
                    "pin_order_files": pin_orders,
                },
            }
        ),
        encoding="utf-8",
    )
    return request


def _lvs_inputs(row: cases.LvsRow) -> list[str]:
    """The pin-order files the case's ``CELL_SPICE_MODELS`` names, resolved
    against the installed sky130A variant."""
    models = cases.config_of("netgen.lvs", row.case)["CELL_SPICE_MODELS"]
    pdk_files = [
        entry[len(cases.PDK_DIR) :]
        for entry in models
        if entry.startswith(cases.PDK_DIR)
    ]
    variant = cases.install(*pdk_files) if pdk_files else None
    return [
        str(cases.resolve(entry, "netgen.lvs", row.case, variant)) for entry in models
    ]


@pytest.mark.parametrize("engine", ["klayout", "netgen"])
@pytest.mark.parametrize(
    "row", [r for r in cases.NETGEN_LVS if r.probes], ids=lambda row: row.case
)
def test_netgen_lvs_stops_at_a_documented_input_error(
    row, engine, record_property, capsys, tmp_path
):
    """``klt lvs`` on the AES case's extracted SPICE against its powered
    Verilog, with the pin-order files its ``CELL_SPICE_MODELS`` names.

    Upstream compares these netlists and asserts an error count; klt refuses
    the input before any compare, on both engines, so this row is not a
    verdict comparison. It asserts the exit code and the diagnostic family
    of each of the two distinct refusals, so a klt that starts reading these
    inputs flips the row and it is re-measured: the module held only in a
    second file (no resolvable pin order) and the layout in subcircuit-call
    form (#8306).
    """
    if engine == "netgen" and cases.netgen_binary() is None:
        pytest.skip(cases.NO_NETGEN)
    pin_orders = _lvs_inputs(row)
    for probe, (verilog, diagnostics) in enumerate(row.probes):
        request = _lvs_request(tmp_path, row, engine, verilog, pin_orders)
        error = cases.error_envelope(cases.klt(capsys, "lvs", str(request)), "lvs")
        for text in diagnostics:
            assert text in error["message"], error["message"]
        record_property(f"klt_{engine}_diagnostic_{probe}", "; ".join(diagnostics))
    record_property("klt_verdict", "documented_input_error")


@pytest.mark.parametrize("engine", ["klayout", "netgen"])
@pytest.mark.parametrize(
    "row", [r for r in cases.NETGEN_LVS if r.compared], ids=lambda row: row.case
)
def test_netgen_lvs_spm_reaches_the_comparison(
    row, engine, record_property, capsys, tmp_path
):
    """``klt lvs`` on the SPM case reaches the comparison on both engines
    (the zero-port ``test_cell`` is accepted since #8291/#8298) and reports a
    mismatch -- not an input refusal.

    The expected exit code, status, error count and category are klt's own,
    per engine; they are not the native Netgen replay's count, which the
    guide records separately. A klt that starts matching, or refuses again,
    flips the row and it is re-measured.
    """
    if engine == "netgen" and cases.netgen_binary() is None:
        pytest.skip(cases.NO_NETGEN)
    expected = row.compared[engine]
    request = _lvs_request(tmp_path, row, engine, ("spm.pnl.v",), _lvs_inputs(row))
    run = cases.klt(capsys, "lvs", str(request))
    assert run.code == expected.exit_code, run.stderr
    report = run.payload
    assert report is not None and report["engine"] == engine
    assert report["status"] == expected.status
    assert report["error_count"] == expected.errors
    assert report["category_error_counts"] == expected.categories
    record_property(f"klt_{engine}_exit", run.code)
    record_property(f"klt_{engine}_errors", report["error_count"])
    record_property("klt_verdict", "mismatch")
