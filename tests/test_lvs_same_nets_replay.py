"""Echo and replay of ``hints.same_nets`` under ``--check --rerun``.

Issue #8670: ``run_lvs`` passes every ``hints.same_nets`` pair to
``NetlistComparer.same_nets(..., must_match=True)`` -- on the first compare
and on every ``options.parameter_tolerance`` retry pass -- but the report
never echoed them, so ``_reconstruct_lvs_request`` dropped the hints and
``klt lvs --check <report> --rerun`` rebuilt a differently-shaped compare
whose difference it then reported as drift. The response now carries the
declared pairs as a top-level ``same_nets_applied`` field (omitted when no
pair was declared, so every other report stays byte-identical) and ``--rerun``
re-asserts them beside ``hints.constant_nets``. Lives apart from
``test_lvs.py`` to respect the file-size ratchet.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import lvs_tmp_repo
import test_lvs as base
from helpers import lvs_runset_fixtures as fx
from klayout_tools import lvs
from klayout_tools.cli import main
from klayout_tools.lvs_replay import _same_nets_echo

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

_LADDER = """
.subckt ladder A B
R1 A T0 1000
R2 T0 T1 2000
R3 T1 B 3000
.ends
"""

#: The same ladder with every resistance rounded by 0.04 % -- inside
#: ``options.parameter_tolerance: 0.001`` but far outside an exact compare,
#: and enough for the comparer's own pairing to miss the series resistors
#: without the two internal anchors.
_LADDER_ROUNDED = (
    _LADDER.replace("1000\n", "1000.4\n")
    .replace("2000\n", "2000.8\n")
    .replace("3000\n", "3001.2\n")
)

#: The issue's two internal anchors, in declaration order.
_INTERNAL = [["T0", "T0"], ["T1", "T1"]]

_TOLERANCE = {"anchor_top_level_pins": True, "parameter_tolerance": 0.001}

_OMIT = object()


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return fx.install_fake_klayout(monkeypatch, tmp_path)


def _ladder_request(
    tmp_path, hints=_OMIT, options=None, reference=_LADDER_ROUNDED
) -> str:
    """The issue's three-resistor ladder: ``layout.spice`` against a rounded
    reference, with the given ``hints`` block (``_OMIT`` for none)."""
    layout = base._write(tmp_path / "layout.spice", _LADDER)
    reference = base._write(tmp_path / "ref.spice", reference)
    request = {
        "layout": {"netlist": layout, "top": "ladder"},
        "reference": {"netlist": reference, "top": "ladder"},
    }
    if hints is not _OMIT:
        request["hints"] = hints
    if options:
        request["options"] = options
    return base._write_request(tmp_path / "request.json", request)


def _inverter_request(tmp_path, **extra) -> str:
    layout = base._write(tmp_path / "layout.spice", base._INVERTER_SPICE)
    reference = base._write(tmp_path / "ref.spice", base._INVERTER_SPICE)
    return base._write_request(
        tmp_path / "request.json",
        {
            "layout": {"netlist": layout, "top": "inv"},
            "reference": {"netlist": reference, "top": "inv"},
            **extra,
        },
    )


def _rerun(tmp_path, report: dict, name: str) -> dict:
    path = tmp_path / f"{name}.json"
    base._write_report(path, report)
    return lvs.rerun_lvs_report(str(path))


@pytest.mark.parametrize("pairs", [_INTERNAL, list(reversed(_INTERNAL))])
def test_same_nets_are_echoed_in_declaration_order_and_rerun_clean(tmp_path, pairs):
    """The issue's reproduction: the first compare matches under the two
    internal anchors and ``parameter_tolerance``, the report carries the
    pairs in the order they were declared, and ``--rerun`` reproduces that
    compare instead of reporting the hint-less ``mismatch`` as drift."""
    report = lvs.run_lvs(_ladder_request(tmp_path, {"same_nets": pairs}, _TOLERANCE))

    assert report["status"] == "match"
    assert report["same_nets_applied"] == pairs
    assert report["hints_applied"] is None
    assert lvs._reconstruct_lvs_request(report)["hints"] == {"same_nets": pairs}

    result = _rerun(tmp_path, report, "ladder")

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    assert result["fresh"]["status"] == "match"
    assert result["fresh"]["same_nets_applied"] == pairs


def test_cli_rerun_of_the_ladder_report_exits_zero(tmp_path, capsys):
    """The exact command line the issue filed: ``klt lvs --check report.json
    --rerun`` exits ``0`` with ``status: "match"`` and ``drift: []``."""
    request_path = _ladder_request(tmp_path, {"same_nets": _INTERNAL}, _TOLERANCE)
    report_path = tmp_path / "report.json"
    assert main(["lvs", request_path, "--format", "json", "-o", str(report_path)]) == 0
    capsys.readouterr()

    assert (
        main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"]) == 0
    )

    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "rerun"
    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["same_nets_applied"] == _INTERNAL


def test_constant_nets_and_same_nets_round_trip_under_one_hints_dict(tmp_path):
    """Both echoed hints rebuild a single ``request["hints"]`` -- neither
    replay overwrites the other -- and the two-hint report reruns clean on
    the #3014 tie fixture. The echo carries the *resolved* net names
    (``expanded_name()``: the Verilog reader upper-cases ``dout``), which is
    exactly what ``net_by_name`` resolves again on replay."""
    request = json.loads(
        base._macro_bus_request(
            tmp_path, base._MACRO_TIE_LAYOUT_SPICE, base._MACRO_TIE_REFERENCE_VERILOG
        )
    )
    request["hints"] = {
        "constant_nets": base._CONSTANT_NETS,
        "same_nets": [["dout", "dout"]],
    }
    report = lvs.run_lvs(json.dumps(request))

    assert report["status"] == "match"
    assert report["constant_nets_applied"] == base._CONSTANT_NETS
    assert report["same_nets_applied"] == [["DOUT", "DOUT"]]
    assert lvs._reconstruct_lvs_request(report)["hints"] == {
        "constant_nets": base._CONSTANT_NETS,
        "same_nets": [["DOUT", "DOUT"]],
    }

    result = _rerun(tmp_path, report, "tie")

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []


def test_each_echoed_hint_replays_alone(tmp_path):
    """A report carrying only one of the two echoes reconstructs a ``hints``
    dict with only that key -- no spurious empty sibling."""
    same_nets_only = lvs.run_lvs(_ladder_request(tmp_path, {"same_nets": _INTERNAL}))
    assert lvs._reconstruct_lvs_request(same_nets_only)["hints"] == {
        "same_nets": _INTERNAL
    }

    request = json.loads(
        base._macro_bus_request(
            tmp_path, base._MACRO_TIE_LAYOUT_SPICE, base._MACRO_TIE_REFERENCE_VERILOG
        )
    )
    request["hints"] = {"constant_nets": base._CONSTANT_NETS}
    constant_only = lvs.run_lvs(json.dumps(request))
    assert "same_nets_applied" not in constant_only
    assert lvs._reconstruct_lvs_request(constant_only)["hints"] == {
        "constant_nets": base._CONSTANT_NETS
    }


def test_a_rejected_pair_is_echoed_and_replays_its_own_mismatch(tmp_path):
    """``same_nets_applied`` records what was *declared*, not what the
    comparer confirmed: a refused pairing (``hints.rejected``, ``status:
    "mismatch"``) is echoed too, so the replay reproduces that mismatch
    instead of a different, hint-less one."""
    report = lvs.run_lvs(_inverter_request(tmp_path, hints={"same_nets": [["A", "Y"]]}))

    assert report["status"] == "mismatch"
    assert report["same_nets_applied"] == [["A", "Y"]]
    (rejected,) = [m for m in report["mismatches"] if m["category"] == "hints.rejected"]
    assert rejected["net"] == {
        "layout": "A",
        "layout_id": 0,
        "layout_structural_id": None,
        "layout_circuit": None,
        "layout_anchor": None,
        "reference": "Y",
        "reference_id": 1,
        "reference_structural_id": None,
        "reference_circuit": None,
        "reference_anchor": None,
    }

    result = _rerun(tmp_path, report, "rejected")

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    assert result["fresh"]["status"] == "mismatch"
    assert result["fresh"]["same_nets_applied"] == [["A", "Y"]]


def test_an_inconclusive_report_carries_the_echo_too(tmp_path, monkeypatch):
    """``status: "inconclusive"`` (a ``combine_devices`` retry budget
    exhausted, issue #1370) is a non-error report as well: the declared
    pairs are echoed beside it, never dropped."""

    def _raise(self):
        raise RuntimeError(base._COMBINE_DEVICES_PARTIAL_MATCH_ERROR)

    monkeypatch.setattr(kdb.Netlist, "combine_devices", _raise)
    layout = base._write(tmp_path / "layout.spice", base._MULTIFINGER_LAYOUT_SPICE)
    reference = base._write(tmp_path / "ref.spice", base._INVERTER_SPICE)
    report = lvs.run_lvs(
        base._write_request(
            tmp_path / "request.json",
            {
                "layout": {"netlist": layout, "top": "inv"},
                "reference": {"netlist": reference, "top": "inv"},
                "hints": {"same_nets": [["A", "A"]]},
                "options": {"combine_devices": True},
            },
        )
    )

    assert report["status"] == "inconclusive"
    assert report["same_nets_applied"] == [["A", "A"]]


@pytest.mark.parametrize(
    "hints", [_OMIT, {}, {"same_nets": []}], ids=["omitted", "empty", "empty-pairs"]
)
def test_no_declared_pair_omits_the_key(tmp_path, hints):
    """``same_nets_applied`` is absent -- never ``[]``/``null`` -- when no
    pair was declared, so those reports stay byte-identical; ``hints_applied``
    keeps its ``equivalent_pins``-only contract; and such a report reruns
    clean without acquiring the key."""
    report = lvs.run_lvs(
        _ladder_request(tmp_path, hints, _TOLERANCE, reference=_LADDER)
    )

    assert report["status"] == "match"
    assert "same_nets_applied" not in report
    assert report["hints_applied"] is None
    assert "hints" not in lvs._reconstruct_lvs_request(report)

    result = _rerun(tmp_path, report, "none")

    assert result["status"] == "match", result["drift"]
    assert "same_nets_applied" not in result["fresh"]


def test_report_committed_before_the_echo_does_not_drift_on_the_key_alone(tmp_path):
    """A report that used the hints but predates the echo carries no
    ``same_nets_applied``; its replay reconstructs no hints, so the fresh
    report lacks the key too and the new field alone is never drift (the
    lost hints themselves stay the documented best-effort limitation)."""
    report = lvs.run_lvs(
        _ladder_request(tmp_path, {"same_nets": _INTERNAL}, _TOLERANCE)
    )
    del report["same_nets_applied"]

    result = _rerun(tmp_path, report, "legacy")

    assert "same_nets_applied" not in result["fresh"]
    assert "same_nets_applied" not in {entry["field"] for entry in result["drift"]}


@base._SKIP_NO_NETGEN
def test_netgen_report_omits_the_key(tmp_path):
    """The netgen engine has no ``same_nets`` hook (``request.hints`` is
    rejected there outright), so its report never carries the field."""
    report = lvs.run_lvs(_inverter_request(tmp_path, engine="netgen"))

    assert report["engine"] == "netgen"
    assert "same_nets_applied" not in report


def test_runset_report_omits_the_key(tmp_path, fake_klayout):
    """The ``klayout-runset`` engine builds its own report and takes no
    ``request.hints`` at all, so it never carries the field either."""
    report = lvs.run_lvs(fx.request(tmp_path, 1))

    assert report["engine"] == "klayout-runset"
    assert "same_nets_applied" not in report


def test_report_with_same_nets_validates_against_the_schema(tmp_path):
    """The optional property accepts the echo; it is not ``required`` and the
    ``schema_version`` stays ``3``."""
    schema = base._LVS_SCHEMA
    assert "same_nets_applied" in schema["properties"]
    assert "same_nets_applied" not in schema["required"]
    assert schema["properties"]["schema_version"]["const"] == lvs.SCHEMA_VERSION == 3

    report = lvs.run_lvs(
        _ladder_request(tmp_path, {"same_nets": _INTERNAL}, _TOLERANCE)
    )
    base._assert_lvs_report_conforms(report)


def test_schema_rejects_a_malformed_echo(tmp_path):
    """The property is an array of ``[layout_net, reference_net]`` string
    pairs -- not a bare list of names and not a dict."""
    report = lvs.run_lvs(
        _ladder_request(tmp_path, {"same_nets": _INTERNAL}, _TOLERANCE)
    )

    def _rejects(value) -> bool:
        try:
            base._assert_lvs_report_conforms({**report, "same_nets_applied": value})
        except Exception:
            return True
        return False

    assert _rejects(["T0", "T1"])
    assert _rejects({"T0": "T0"})
    assert _rejects([["T0"]])
    assert _rejects([[1, 2]])
    assert not _rejects([["T0", "T0"]])


def test_echo_helper_is_json_shaped_and_absent_when_empty():
    """The helper returns JSON lists (not tuples) under the key, and ``{}``
    for no pairs -- the shape both the netgen and runset branches rely on
    to stay byte-identical."""
    assert _same_nets_echo([]) == {}
    assert _same_nets_echo(()) == {}
    assert _same_nets_echo([("T0", "T0"), ("T1", "T1")]) == {
        "same_nets_applied": [["T0", "T0"], ["T1", "T1"]]
    }
