"""The layouts ``librelane-ci-designs`` ships, through the ``klt`` checks (issue
#8210, slice 4 of #8206).

Seven GDS paths ship in the corpus and are five distinct files, every one a
non-trivial sky130A layout of standard cells (``helpers/librelane_ci_design_
layouts.py`` carries the inspection table). No flow verdict ships beside any
of them -- LibreLane's metrics describe the enclosing designs' *final* layouts,
not these input macros -- so the verdicts asserted here are klt's own, recorded
in ``docs/design/librelane-corpora.md``:

==============================  ===========  =============
Layout                          Curated DRC  ERC
==============================  ===========  =============
spm (2 paths)                   clean        clean_partial
user_proj_example (2 paths)     clean        clean_partial
caravel_upw/user_proj_example2  clean        clean_partial
io_placer/user_proj_example2    clean        clean_partial
aes_example                     see below    violations
==============================  ===========  =============

The three ``user_proj_example`` rows are byte-distinct files of one layout
(``LayoutDiff``-identical up to the top cell name; they differ in header
metadata), so they are one design measured three ways, not three results.

``spm`` alone also has a matching netlist (``spm.nl.v``), so it is the one
layout ``klt lvs`` runs on (signal ``match``, power ``match``), and it is the
only layout under ~1 MB: its tests are the default tier. Every check on an
8-16 MB layout carries the ``slow`` marker. The PDK-native DRC deck
(``sky130A_mr.drc``, the runset LibreLane's ``klayout.drc`` step runs) and the
LVS compare need a sky130A install and, for DRC, a ``klayout`` binary; those
tests skip, with the reason, without them. Everything skips when the corpus
cache is absent (``helpers/librelane_corpus.py``).

``aes`` is not run through the curated deck: on 1.1 million top-level shapes
that engine had not finished after 50 minutes on one core (the PDK-native deck
takes about five), so its DRC verdict is the native deck's. ``klt extract``
runs on ``spm`` and one ``user_proj_example`` file; ``klt lvs`` timed out on
``aes`` during device extraction upstream.

Negative controls on ``spm`` prove each check ran on this layout: a met5
rectangle bridging the two rails is an ``erc.supply_short`` and a power
``mismatch`` while signal LVS still matches; a rewired Verilog input is a
signal ``mismatch`` while power still matches.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
from pathlib import Path

import klayout.db as kdb
import pytest

from helpers import librelane_ci_design_layouts as lcd
from helpers.librelane_corpus import corpus_provenance, corpus_root, requires_corpus
from klayout_tools.cli import main

pytestmark = requires_corpus(lcd.CORPUS)

SLOW = pytest.mark.slow
TIERED_LAYOUTS = [
    pytest.param(layout, id=layout.name, marks=() if layout is lcd.SPM else [SLOW])
    for layout in lcd.LAYOUTS
]
EVERY_PATH = [
    pytest.param(layout, path, id=f"{layout.name}-{i}")
    for layout in lcd.LAYOUTS
    for i, path in enumerate(layout.paths)
]
#: The layouts the curated deck finishes on in minutes: everything but ``aes``.
CURATED_DRC_LAYOUTS = [
    pytest.param(layout, id=layout.name, marks=() if layout is lcd.SPM else [SLOW])
    for layout in lcd.LAYOUTS
    if layout is not lcd.AES
]
NO_KLAYOUT_BINARY = pytest.mark.skipif(
    shutil.which("klayout") is None, reason="klayout binary is not on PATH"
)

#: ``klt erc``: (exit code, status, erc_status, gate_count, finding_count,
#: violating gates).
ERC_EXPECTED = {
    "spm": (0, "clean_partial", "clean", 938, 0, 0),
    "user_proj_example": (0, "clean_partial", "clean", 2364, 0, 0),
    "user_proj_example2-upw": (0, "clean_partial", "clean", 2364, 0, 0),
    "user_proj_example2-io": (0, "clean_partial", "clean", 2364, 0, 0),
    "aes": (3, "violations", "clean", 69120, 0, 4),
}
ERC_CASES = [
    pytest.param(
        layout,
        ERC_EXPECTED[layout.name],
        id=layout.name,
        marks=() if layout is lcd.SPM else [SLOW],
    )
    for layout in lcd.LAYOUTS
]

#: The met5 (72/20) rectangle that bridges ``spm``'s VGND and VPWR rails (um).
RAIL_BRIDGE_UM = (50.0, 17.5, 50.5, 20.90)


@pytest.fixture(scope="module")
def root() -> Path:
    return corpus_root(lcd.CORPUS)


@pytest.fixture(scope="module")
def libs_ref():
    path = lcd.sky130a_libs_ref()
    if path is None:
        pytest.skip("no sky130A install: klt pdk find resolves none")
    return path


def _attest(record_property) -> None:
    record_property(
        "librelane_corpus",
        json.dumps(corpus_provenance(lcd.CORPUS), sort_keys=True),
    )


def _json(capsys) -> dict:
    return json.loads(capsys.readouterr().out)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


# --- what ships -------------------------------------------------------------


@pytest.mark.parametrize(("layout", "relative"), EVERY_PATH)
def test_every_shipped_gds_path_is_the_inspected_file(root, layout, relative):
    """Each of the seven paths is the bytes the inspection recorded; the two
    same-named copies (io_placer's ``user_proj_example.gds``, the second
    ``spm.magic.gds``) are byte-identical to the file they duplicate."""
    path = root / relative
    assert path.stat().st_size == layout.size
    assert _sha256(path) == layout.sha256


def test_the_table_covers_every_gds_in_the_corpus(root):
    """No shipped GDS is missing from the table: the corpus holds exactly
    these seven paths (five files) and no other ``.gds`` or ``.gds.gz``."""
    shipped = sorted(
        str(p.relative_to(root))
        for pattern in ("*.gds", "*.gds.gz")
        for p in root.rglob(pattern)
        if ".git" not in p.parts
    )
    assert shipped == sorted(p for layout in lcd.LAYOUTS for p in layout.paths)


@pytest.mark.parametrize("layout", TIERED_LAYOUTS)
def test_shipped_layout_is_a_non_trivial_sky130_layout(root, layout):
    """Cell count, occupied layer/datatype pairs, top-level placements and
    masters match the inspection; every master is a sky130 standard cell, and
    the top cell is the one the corpus's configs name (``spm.magic.gds`` holds
    ``spm``: the top name is not the file stem)."""
    stream = kdb.Layout()
    stream.read(str(root / layout.paths[0]))
    assert [cell.name for cell in stream.top_cells()] == [layout.top]
    assert stream.cells() == layout.cells
    assert len(stream.layer_indexes()) == layout.layer_pairs
    top = stream.cell(layout.top)
    instances = list(top.each_inst())
    masters = {inst.cell.name for inst in instances}
    assert len(instances) == layout.top_instances
    assert len(masters) == layout.masters
    assert all(re.fullmatch(r"sky130_(fd|ef)_sc_hd__\w+", m) for m in masters)


# --- klt drc ----------------------------------------------------------------


def _assert_clean_drc(code: int, report: dict, deck: str) -> None:
    assert code == 0, report.get("error")
    assert report["status"] == "clean"
    assert report["violation_count"] == 0
    assert report["violations"] == []
    assert report["metrics"] == {"drc__error__count": 0}
    assert report["coverage"]["nothing_checked"] is False
    assert len(report["coverage"]["checked"]) > 0
    assert report["provenance"]["deck"]["name"] == deck


def _native_drc_args(gds: Path, libs_ref: Path, timeout_s: int) -> list[str]:
    deck = libs_ref.parent / "libs.tech/klayout/drc" / lcd.MR_DECK
    args = [
        "drc",
        str(gds),
        "--engine",
        "klayout",
        "--pdk",
        "sky130A",
        "--deck-file",
        str(deck),
    ]
    for var in lcd.MR_DECK_VARS:
        args += ["--deck-var", var]
    args += [
        "--expect-rule-categories",
        str(lcd.MR_DECK_CATEGORIES),
        "--expect-deck-hash",
        f"sha256:{lcd.MR_DECK_SHA256}",
        "--timeout-s",
        str(timeout_s),
        "--format",
        "json",
    ]
    return args


def _require_mr_deck(libs_ref: Path) -> None:
    deck = libs_ref.parent / "libs.tech/klayout/drc" / lcd.MR_DECK
    if not deck.is_file():
        pytest.skip(f"the sky130A install does not ship {lcd.MR_DECK}")
    if _sha256(deck) != lcd.MR_DECK_SHA256:
        pytest.skip(
            f"{lcd.MR_DECK} is not the open_pdks f6eeac7dad08 runset this test pins"
        )


def _require_mr_engine() -> None:
    """Skip unless the ``klayout`` binary is the one the verdict was recorded
    with: the native runset's findings depend on the engine as well as the deck
    (0.30.10 reports ``li.5`` on the PDK's own ``clkbuf_4``)."""
    out = subprocess.run(
        ["klayout", "-v"], capture_output=True, text=True, timeout=60, check=False
    )
    found = re.search(r"\d+\.\d+\.\d+", out.stdout + out.stderr)
    if found is None or found.group(0) != lcd.MR_DECK_KLAYOUT_BINARY:
        pytest.skip(
            f"the native verdict is pinned to the klayout binary "
            f"{lcd.MR_DECK_KLAYOUT_BINARY}; this one reports "
            f"{found.group(0) if found else 'no version'}"
        )


def _assert_native_clean(code: int, report: dict) -> None:
    assert code == 0, report.get("error")
    assert report["status"] == "clean"
    assert report["violation_count"] == 0
    assert len(report["coverage"]["rules_checked"]) == lcd.MR_DECK_CATEGORIES
    assert report["coverage_assertion"] == {
        "kind": "expected_rule_categories",
        "expected": lcd.MR_DECK_CATEGORIES,
        "observed": lcd.MR_DECK_CATEGORIES,
        "satisfied": True,
    }
    assert (
        report["provenance"]["deck"]["content_hash"] == f"sha256:{lcd.MR_DECK_SHA256}"
    )


@pytest.mark.parametrize("layout", CURATED_DRC_LAYOUTS)
def test_drc_curated_sky130_deck_is_clean(root, layout, capsys, record_property):
    """klt's own sky130 deck finds nothing on the shipped layout (``aes``
    excepted: the curated engine does not finish on it -- see the module)."""
    code = main(
        ["drc", str(root / layout.paths[0]), "--deck", "sky130", "--format", "json"]
    )
    report = _json(capsys)
    _attest(record_property)
    record_property("drc_deck_hash", report["provenance"]["deck"]["content_hash"])
    record_property("drc_rules_checked", str(len(report["coverage"]["checked"])))
    _assert_clean_drc(code, report, "sky130")


@NO_KLAYOUT_BINARY
@pytest.mark.parametrize("layout", TIERED_LAYOUTS)
def test_drc_pdk_native_deck_is_clean(root, libs_ref, layout, capsys, record_property):
    """The PDK's own ``sky130A_mr.drc`` (256 categories, deck bytes pinned) --
    the runset LibreLane's ``klayout.drc`` step uses -- finds nothing on the
    klayout binary the verdict was recorded with; any other skips."""
    _require_mr_deck(libs_ref)
    _require_mr_engine()
    timeout_s = 1800 if layout is lcd.AES else 600
    code = main(_native_drc_args(root / layout.paths[0], libs_ref, timeout_s))
    report = _json(capsys)
    _assert_native_clean(code, report)
    assert report["provenance"]["klayout_version"] == lcd.MR_DECK_KLAYOUT_BINARY
    _attest(record_property)


# --- klt extract ------------------------------------------------------------


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        pytest.param(lcd.SPM, {"nfet": 2256, "pfet": 2256}, id="spm"),
        pytest.param(
            lcd.USER_PROJ_EXAMPLE,
            {"diode_pw2nd_05v5": 636, "nfet": 41109, "pfet": 41109},
            id="user_proj_example",
            marks=[SLOW],
        ),
    ],
)
def test_extract_counts_the_library_devices(root, layout, expected, tmp_path, capsys):
    """A flat extraction recognises the transistors inside every standard cell."""
    code = main(
        [
            "extract",
            str(root / layout.paths[0]),
            "--deck",
            "sky130",
            "--format",
            "json",
            "-o",
            str(tmp_path / "extracted.spice"),
        ]
    )
    report = _json(capsys)
    assert code == 0
    assert report["status"] == "extracted"
    assert report["top"] == layout.top
    assert report["device_counts"] == expected
    assert report["device_count"] == sum(expected.values())


# --- klt erc ----------------------------------------------------------------


@pytest.mark.parametrize(("layout", "expected"), ERC_CASES)
def test_erc_verdict(root, layout, expected, tmp_path, capsys, record_property):
    """The antenna + connectivity verdict with the layout's own supply rails
    declared. ``aes`` alone violates: four gates exceed the stock sky130 li1
    antenna limit; its connectivity is still clean."""
    exit_code, status, erc_status, gates, findings, violating = expected
    code = main(
        [
            "erc",
            str(root / layout.paths[0]),
            str(lcd.erc_spec(layout, tmp_path / "erc.json")),
            "--pdk",
            "sky130",
            "--format",
            "json",
        ]
    )
    report = _json(capsys)
    _attest(record_property)
    assert code == exit_code
    assert report["status"] == status
    assert report["erc_status"] == erc_status
    assert report["gate_count"] == gates
    assert report["erc_finding_count"] == findings
    assert [(n["name"], n["matched_islands"]) for n in report["nets"]] == [
        (net, 1) for net in layout.supplies
    ]
    bad = [g for g in report["gates"] if g["antenna_verdict"] == "violate"]
    assert len(bad) == violating
    if violating:
        li1 = [level for g in bad for level in g["levels"] if level["layer"] == "li1"]
        assert all(level["verdict"] == "violate" for level in li1)
        assert sorted(round(level["antenna_ratio"], 3) for level in li1) == [
            91.974,
            91.974,
            102.125,
            143.75,
        ]


def _with_rail_bridge(source: Path, dest: Path) -> None:
    """Copy ``spm`` and extend the lower met5 rail until it touches the upper one."""
    stream = kdb.Layout()
    stream.read(str(source))
    left, bottom, right, top = (int(v / stream.dbu) for v in RAIL_BRIDGE_UM)
    stream.cell(lcd.SPM.top).shapes(stream.layer(72, 20)).insert(
        kdb.Box(left, bottom, right, top)
    )
    stream.write(str(dest))


def test_drc_curated_a_rail_bridge_adds_one_met5_width_finding(root, tmp_path, capsys):
    """Broken-layout control: the curated deck reads met5 on this layout -- the
    bridge adds exactly one ``met5.width.1`` finding to a clean run."""
    bridged = tmp_path / "spm-bridged.gds"
    _with_rail_bridge(root / lcd.SPM.paths[0], bridged)
    code = main(["drc", str(bridged), "--deck", "sky130", "--format", "json"])
    report = _json(capsys)
    assert code == 3
    assert report["rule_counts"] == {"met5.width.1": 1}


@NO_KLAYOUT_BINARY
def test_drc_pdk_native_a_rail_bridge_adds_one_m5_finding(
    root, libs_ref, tmp_path, capsys
):
    """Broken-layout control for the native runset: against the unbridged run
    on the same engine, the bridge adds exactly one ``m5.1`` finding."""
    _require_mr_deck(libs_ref)
    _require_mr_engine()
    gds = root / lcd.SPM.paths[0]
    main(_native_drc_args(gds, libs_ref, 600))
    baseline = _json(capsys)["rule_counts"]
    bridged = tmp_path / "spm-bridged.gds"
    _with_rail_bridge(gds, bridged)
    main(_native_drc_args(bridged, libs_ref, 600))
    after = _json(capsys)["rule_counts"]
    assert {k: after.get(k, 0) - baseline.get(k, 0) for k in after | baseline} == {
        k: int(k == "m5.1") for k in after | baseline
    }


def test_erc_a_rail_bridge_is_a_supply_short(root, tmp_path, capsys):
    """Negative control: the bridge alone turns the clean verdict into one
    ``erc.supply_short`` naming VGND and VPWR (exit 3)."""
    gds = root / lcd.SPM.paths[0]
    spec = lcd.erc_spec(lcd.SPM, tmp_path / "erc.json")
    bridged = tmp_path / "spm-bridged.gds"
    _with_rail_bridge(gds, bridged)
    code = main(["erc", str(bridged), str(spec), "--pdk", "sky130", "--format", "json"])
    report = _json(capsys)
    assert code == 3
    assert report["status"] == "violations"
    assert report["erc_status"] == "violations"
    assert [(f["rule"], f["net"], f["other_net"]) for f in report["erc_findings"]] == [
        ("erc.supply_short", "VGND", "VPWR")
    ]


# --- klt lvs (spm: the one layout with a matching netlist) -------------------


def _run_lvs(request: dict, tmp_path: Path, capsys) -> tuple[int, dict]:
    path = tmp_path / "lvs-request.json"
    tmp_path.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(request), encoding="utf-8")
    code = main(["lvs", str(path), "--omit-mismatches", "--format", "json"])
    return code, _json(capsys)


@pytest.fixture
def spm_request(root, libs_ref):
    pins = lcd.lef_signal_pins((root / lcd.SPM_LEF).read_text(encoding="utf-8"))
    return lcd.spm_lvs_request(
        layout_file=str(root / lcd.SPM.paths[0]),
        reference=str(root / lcd.SPM_NL),
        declared_pins=pins,
        libs_ref=libs_ref,
    )


def test_spm_lvs_matches_its_verilog_on_signal_and_power(
    spm_request, tmp_path, capsys, record_property
):
    """The shipped layout and its shipped gate-level Verilog agree: 36 signal
    pins on both sides, every net paired, both rails on the net declared for them."""
    code, report = _run_lvs(spm_request, tmp_path, capsys)
    _attest(record_property)
    assert code == 0
    assert report["status"] == "match"
    assert report["error_count"] == 0
    assert report["counts"]["pins"] == {"layout": 36, "reference": 36, "matched": 167}
    assert report["pin_set_difference"]["layout_only_pins"] == []
    assert report["pin_set_difference"]["reference_only_pins"] == []
    power = report["power_connectivity"]
    assert power["status"] == "match"
    assert power["power_pins"] == ["VGND", "VPWR"]
    assert power["instance_count"] == lcd.SPM.top_instances
    assert power["finding_count"] == 0
    assert len(report["declared_pins"]) == 36


def test_spm_lvs_a_rewired_verilog_input_is_a_signal_mismatch(
    spm_request, tmp_path, capsys
):
    """Negative control: moving one instance input to another net in the
    Verilog only -- the layout is untouched -- fails the signal compare (exit 3)
    and leaves the power verdict matching."""
    original = Path(spm_request["reference"]["netlist"]).read_text(encoding="utf-8")
    rewired, count = re.subn(r"(_194_ \(\.A1\(\s*)net36(\s*\))", r"\1clk\2", original)
    assert count == 1
    rewired_path = tmp_path / "spm-rewired.v"
    rewired_path.write_text(rewired, encoding="utf-8")
    request = json.loads(json.dumps(spm_request))
    request["reference"]["netlist"] = str(rewired_path)
    code, report = _run_lvs(request, tmp_path / "rewired", capsys)
    assert code == 3
    assert report["status"] == "mismatch"
    assert report["error_count"] > 0
    assert report["power_connectivity"]["status"] == "match"
    assert (
        report["counts"]["pins"]["layout"]
        == report["counts"]["pins"]["reference"]
        == 36
    )


def test_spm_lvs_a_rail_bridge_fails_power_but_not_signal(
    spm_request, tmp_path, capsys
):
    """Negative control: bridging VGND and VPWR in the layout only leaves the
    signal compare matching (exit 0) and fails the power check with one
    ``power.unexpected_pin_net`` per rail -- which is why the two verdicts are
    asserted separately."""
    bridged = tmp_path / "spm-bridged.gds"
    _with_rail_bridge(Path(spm_request["layout"]["file"]), bridged)
    request = json.loads(json.dumps(spm_request))
    request["layout"]["file"] = str(bridged)
    code, report = _run_lvs(request, tmp_path / "bridged", capsys)
    assert code == 0
    assert report["status"] == "match"
    assert report["error_count"] == 0
    power = report["power_connectivity"]
    assert power["status"] == "mismatch"
    assert sorted(f["pin"] for f in power["findings"]) == ["VGND", "VPWR"]
    assert {f["rule"] for f in power["findings"]} == {"power.unexpected_pin_net"}
    assert {f["expected_net"] for f in power["findings"]} == {"VGND", "VPWR"}
