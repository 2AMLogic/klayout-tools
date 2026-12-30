"""Tests for ``checks.terminal_voltage`` -- per-device peak MOS terminal
voltages over a transient, graded against ratings by model (issue #12146).

Validation, deck emission, rawfile/listing reading and status rules; no
simulator needed. The real runs are in ``test_sim_terminal_voltage_ngspice.py``.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from klayout_tools import (
    sim,
    sim_batch,
    sim_checkpoint,
    sim_on_absent,
    sim_request_overrides,
)
from klayout_tools import sim_terminal_voltage as tv
from klayout_tools import sim_terminal_voltage_data as observed

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PAIR_NAMES = ("vgs", "vgd", "vds", "vgb", "vdb", "vsb")
_TRAN = {"kind": "tran", "args": "0.1n 10n"}


def _all(limit: float) -> dict[str, float]:
    return dict.fromkeys(_PAIR_NAMES, limit)


def _checks(limits: dict) -> dict:
    return {"terminal_voltage": {"limits": limits}}


# --------------------------------------------------------------------------- #
# Request validation
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("request_body", [{}, {"checks": None}, {"checks": {}}])
def test_disabled_forms_resolve_to_none(request_body):
    assert tv.resolve(request_body, _TRAN, "ngspice") is None


def test_limits_are_keyed_by_lower_case_model():
    config = tv.resolve(
        {"checks": _checks({"NFET": {"vds": 2, "vgs": 0}})}, _TRAN, "ngspice"
    )
    assert config == {"nfet": {"vgs": 0.0, "vds": 2.0}}


@pytest.mark.parametrize(
    ("checks", "match"),
    [
        ([], "must be an object"),
        ({"other": {}}, "unknown key"),
        ({"terminal_voltage": {"limit": {}}}, "unknown key"),
        ({"terminal_voltage": {}}, "limits is required"),
        (_checks({}), "limits is required"),
        (_checks({"n": {}}), "at least one"),
        (_checks({"n": {"vbs": 1}}), "unknown key"),
        (_checks({"n": {"vds": -1}}), "finite number"),
        (_checks({"n": {"vds": True}}), "finite number"),
        (_checks({"n": {"vds": "2"}}), "finite number"),
        (_checks({"n": {"vds": float("inf")}}), "finite number"),
        (_checks({"n": {"vds": 1}, "N": {"vds": 1}}), "twice"),
    ],
)
def test_malformed_checks_are_refused(checks, match):
    with pytest.raises(sim.SimError, match=match):
        tv.resolve({"checks": checks}, _TRAN, "ngspice")


@pytest.mark.parametrize(
    ("extra", "analysis", "engine", "match"),
    [
        ({}, {"kind": "ac", "args": "dec 1 1 10"}, "ngspice", 'kind "tran"'),
        ({}, _TRAN, "xyce", "engine 'ngspice'"),
        ({"analysis_steps": []}, _TRAN, "ngspice", "analysis_steps"),
        ({"options": {"save_vectors": ["v(a)"]}}, _TRAN, "ngspice", "save_vectors"),
    ],
)
def test_unsupported_combinations_are_named(extra, analysis, engine, match):
    request = {"checks": _checks({"n": {"vds": 1}}), **extra}
    with pytest.raises(sim.SimError, match=match):
        tv.resolve(request, analysis, engine)


_LISTS = [
    {"decks": [{"id": "a", "deck": "a.cir"}]},
    {"commands": [{"id": "a", "command": "true"}]},
]


def _refuse(request):
    sim_request_overrides.refuse_corner_only_flags(request, None, None, False)


@pytest.mark.parametrize("requested", _LISTS)
@pytest.mark.parametrize("checks", [None, {}, {"terminal_voltage": None}])
def test_list_requests_accept_disabled_checks(requested, checks):
    _refuse({**requested, "checks": checks})


@pytest.mark.parametrize("requested", _LISTS)
@pytest.mark.parametrize(
    "checks",
    [_checks({"n": {"vds": 1}}), [], False, {"other": None}],
)
def test_list_requests_refuse_enabled_or_malformed_checks(requested, checks):
    with pytest.raises(sim.SimError, match="request.checks only applies"):
        _refuse({**requested, "checks": checks})


# --------------------------------------------------------------------------- #
# Deck, rawfile and listing
# --------------------------------------------------------------------------- #


def _deck_lines(config, linearize=False):
    analysis = {**_TRAN, "linearize": True} if linearize else _TRAN
    point = sim.CornerPoint(None, {}, 27)
    return sim._corner_deck_control_lines(
        point=point,
        analysis=analysis,
        measurements_spec=[],
        raw_path=None,
        osdi_preload=(),
        terminal_voltage=config,
    )


def test_deck_is_unchanged_when_disabled():
    assert _deck_lines(None) == [".control", "tran 0.1n 10n", "quit", ".endc"]


def test_stale_files_are_removed_only_when_enabled(tmp_path):
    raw = tmp_path / "terminal_voltage.raw"
    raw.write_text("mine")
    tv.clear_stale(None, str(tmp_path))
    assert raw.read_text() == "mine"
    tv.clear_stale({"nm": {"vds": 1.0}}, str(tmp_path))
    assert not raw.exists()


def test_deck_dumps_before_linearize():
    lines = _deck_lines({"n": {"vds": 1.0}}, linearize=True)
    assert "save all" in lines
    write = lines.index("write terminal_voltage.raw all")
    assert lines.index("tran 0.1n 10n") < write < lines.index("linearize")
    assert "listing expand > terminal_voltage.listing" in lines


def _rawfile(names: list[str], rows: list[list[float]], plot="Transient Analysis"):
    header = [
        f"Plotname: {plot}",
        "Flags: real",
        f"No. Variables: {len(names) + 1}",
        f"No. Points: {len(rows)}",
        "Variables:",
        "\t0\ttime\ttime",
        *(f"\t{i + 1}\t{name}\tvoltage" for i, name in enumerate(names)),
        "Values:",
    ]
    for index, row in enumerate(rows):
        header.append(f" {index}\t{row[0]}")
        header.extend(f"\t{value}" for value in row[1:])
    return "\n".join(header) + "\n"


def test_waveform_peaks(tmp_path):
    raw = tmp_path / "w.raw"
    raw.write_text(_rawfile(["v(g)", "v(s)"], [[0, 1, 0], [1, -3, 0.5], [2, 3.5, 0]]))
    pairs = [("g", "s"), ("0", "g"), ("x", "x"), ("g", "missing")]
    out = observed.read_waveforms(str(raw), pairs)
    assert (out.start, out.stop) == (0, 2)
    # Magnitudes, first occurrence wins a tie, a node against itself is zero,
    # and a node the rawfile lacks has no peak at all.
    assert out.peaks == {("g", "s"): (3.5, 1), ("0", "g"): (3.5, 2), ("x", "x"): (0, 0)}


def test_a_nan_sample_leaves_the_pair_without_a_peak(tmp_path):
    raw = tmp_path / "w.raw"
    raw.write_text(_rawfile(["v(g)"], [[0, 1], [1, "nan"], [2, 1]]))
    assert observed.read_waveforms(str(raw), [("0", "g")]).peaks == {}


@pytest.mark.parametrize(
    "content",
    ["not a rawfile\n", _rawfile(["v(g)"], [[0, 1]], plot="constants")],
)
def test_unusable_rawfiles_give_no_data(tmp_path, content):
    raw = tmp_path / "w.raw"
    raw.write_text(content)
    assert observed.read_waveforms(str(raw), [("0", "g")]).stop is None


def test_listing_tells_transistors_from_other_osdi_elements(tmp_path):
    listing = tmp_path / "l.txt"
    listing.write_text(
        "\t* t\n\n"
        "     4 : .model x1:psp psp103va (\n"
        "     5 : n.x1.nq d g s b x1:psp w=  1.0e-06\n"
        "     6 : n.x2.nr a b c d res w=1u\n"
        "     7 : .model res r3_cmc\n"
        "     8 : m1 d g s b nm w=1u\n"
        "     9 : r1 a b 1k\n"
    )
    found = {p.path: (p.model, p.is_mos) for p in observed.read_listing(str(listing))}
    assert found == {
        "x1.nq": ("psp", True),
        "x2.nr": ("res", False),
        "m1": ("nm", True),
    }
    assert observed.read_listing(str(tmp_path / "absent")) is None


# --------------------------------------------------------------------------- #
# Status rules
# --------------------------------------------------------------------------- #


def _block(device_status="pass", reasons=()):
    device = {"instance": "M1", "status": device_status, "pairs": {}}
    if device_status == "fail":
        device["pairs"]["vds"] = {
            "status": "exceeds",
            "margin_v": -1.0,
            "peak_v": 2.0,
            "limit_v": 1.0,
            "peak_time_s": 0.0,
        }
    return {"devices": [device], "reasons": list(reasons)}


@pytest.mark.parametrize(
    ("before", "device", "reasons", "check", "after"),
    [
        ("pass", "pass", (), "pass", "pass"),
        ("pass", "fail", (), "fail", "fail"),
        ("pass", "incomplete", ("unrated_pairs",), "incomplete", "inconclusive"),
        ("fail", "incomplete", ("unrated_pairs",), "incomplete", "inconclusive"),
        ("pass", "fail", ("unrated_pairs",), "fail", "fail"),
        ("error", "pass", (), "incomplete", "error"),
        ("error", "fail", (), "fail", "error"),
        ("inconclusive", "pass", (), "incomplete", "inconclusive"),
    ],
)
def test_corner_status_escalation(before, device, reasons, check, after):
    corner = {"status": before, "diagnostics": []}
    tv.attach(corner, _block(device, reasons))
    assert (corner["terminal_voltage"]["status"], corner["status"]) == (check, after)
    assert corner["terminal_voltage"]["simulation_status"] == before


def test_reapply_follows_a_regraded_corner():
    corner = {"status": "error", "diagnostics": []}
    tv.attach(corner, _block())
    corner["status"] = "pass"  # e.g. `--reassess` regraded a window miss
    tv.reapply(corner)
    assert corner["status"] == "pass"
    assert corner["terminal_voltage"]["status"] == "pass"
    assert corner["diagnostics"] == []


def test_a_corner_without_a_result_reads_incomplete():
    corner = {"status": "pass", "diagnostics": []}
    tv.finalize([corner], {"n": {"vds": 1.0}})
    assert corner["status"] == "inconclusive"
    assert corner["terminal_voltage"]["reasons"] == ["no_data"]
    untouched = {"status": "pass", "diagnostics": []}
    tv.finalize([untouched], None)
    assert "terminal_voltage" not in untouched


def test_an_incomplete_check_does_not_distrust_measurements():
    corner = {"status": "pass", "diagnostics": []}
    tv.attach(corner, _block("incomplete", ["unrated_pairs"]))
    assert not sim_on_absent.distrusts_measurements(corner)
    other = {"status": "inconclusive", "diagnostics": []}
    tv.attach(other, _block("incomplete", ["unrated_pairs"]))
    assert sim_on_absent.distrusts_measurements(other)


def test_truncated_transient_is_incomplete(tmp_path):
    (tmp_path / "dut.cir").write_text("M1 d 0 0 0 nm\n")
    (tmp_path / "terminal_voltage.raw").write_text(
        _rawfile(["v(d)"], [[0, 0], [5e-9, 1]])
    )
    (tmp_path / "terminal_voltage.listing").write_text("  1 : m1 d 0 0 0 nm\n")
    block = tv.extract_corner(
        {"nm": _all(5.0)}, str(tmp_path / "dut.cir"), str(tmp_path), "0.1n 10n"
    )
    assert block["reasons"] == ["truncated_window"]
    assert block["window"] == {"from": 0, "to": 5e-9}
    # Both intermediates were read, so neither stays behind.
    assert sorted(p.name for p in tmp_path.iterdir()) == ["dut.cir"]


def test_ratings_key_the_resume_fingerprint(tmp_path):
    netlist = tmp_path / "dut.cir"
    netlist.write_text("R1 a 0 1k\n")
    common = {
        "netlist_path": str(netlist),
        "models_lib": None,
        "analysis": _TRAN,
        "measurements_spec": [],
        "corner_points": [],
        "timeout_s": 1.0,
        "engine": "ngspice",
    }
    key = sim_checkpoint._checkpoint_fingerprint
    plain = key(**common)
    assert key(**common, terminal_voltage=None) == plain
    one = key(**common, terminal_voltage={"n": {"vds": 1.0}})
    two = key(**common, terminal_voltage={"n": {"vds": 2.0}})
    assert len({plain, one, two}) == 3


def test_runner_feature_gate_registered():
    name = "checks.terminal_voltage"
    version, uses = sim_batch._RUNNER_REQUEST_FEATURES[name]
    assert version == (0, 10, 17)
    assert name in sim_batch._MANDATORY_RUNNER_FEATURES
    assert uses({"checks": _checks({"n": {"vds": 1}})})
    assert not uses({"checks": {}})
    assert not uses({})


def _mos(name, gate, model="nm"):
    nodes = {"drain": "d", "gate": gate, "source": "0", "bulk": "0"}
    return SimpleNamespace(name=name, model=model, nodes=nodes)


def test_each_instance_is_matched_to_at_most_one_card():
    def element(path, gate):
        return observed.Primitive(path, "nm", True, ("d", gate, "0", "0", "nm"))

    devices = [
        _mos("M1", "a"),
        _mos("M1", "b"),  # the card `a` is the simulated one
        _mos("M2", "b"),  # no card is the simulated one
        _mos("M3", "a"),  # nothing simulated
        _mos("X1", "a"),
        _mos("X1", "b"),  # a wrapper's inner nodes settle nothing
        _mos("X2", "a"),
        _mos("X2", "a"),  # identical cards are one
    ]
    primitives = [
        element("m1", "a"),
        element("m2", "a"),
        element("x1.msky", "a"),
        element("x2.msky", "a"),
    ]
    matched, problems = observed.match_instances(devices, primitives)
    assert [(d.name, d.nodes["gate"]) for d in matched] == [("M1", "a"), ("X2", "a")]
    assert [(p["instance"], p["reason"]) for p in problems] == [
        ("M2", "ambiguous_instance"),
        ("M3", "not_instantiated"),
        ("X1", "ambiguous_instance"),
    ]


def test_without_a_listing_no_device_is_graded(tmp_path):
    (tmp_path / "dut.cir").write_text("M1 d 0 0 0 nm\n")
    (tmp_path / "terminal_voltage.raw").write_text(
        _rawfile(["v(d)"], [[0, 9], [1e-8, 9]])
    )
    block = tv.extract_corner(
        {"nm": _all(5.0)}, str(tmp_path / "dut.cir"), str(tmp_path), "0.1n 10n"
    )
    assert block["devices"] == []
    assert block["reasons"] == ["listing_unavailable"]
