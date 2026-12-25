"""Per-pin antenna violations in the ``klt place-and-route`` response
(issue #11119).

``openroad_26Q3-1510_antenna_violations.rpt`` is the unedited
``check_antennas -report_file`` output of a real route (OpenROAD
``26Q3-1510-g6cb3f2b704``, sky130A, ``max_antenna_repair_iterations: 0``):
two ``antenna_repair_macro_square.lef`` instances, ``n1`` driving two gates
and ``n2`` one. Every other report here is derived from it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from klayout_tools import place_and_route
from klayout_tools import place_and_route_antenna as antenna
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_portable import portable_response
from klayout_tools.place_and_route_rerun import (
    canonicalize_place_and_route_report_for_rerun_diff,
)
from test_place_and_route import (
    _decode_tcl_path,
    _setup_success_env,
    _stage_script,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_batch import RUNNER_ROOT, _FakeRunner, fake  # noqa: F401
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_PATH = "antenna_report_path"
_REPORT = (
    Path(__file__).parent
    / "fixtures"
    / "place_and_route"
    / "openroad_26Q3-1510_antenna_violations.rpt"
).read_text(encoding="utf-8")


def _entry(net, instance, layer, ratio) -> dict:
    return {
        "net": net,
        "instance": instance,
        "pin": "A",
        "layer": layer,
        "check": "partial_side_area",
        "ratio": ratio,
        "limit": 400.0,
    }


#: The fixture's violations, worst first.
_ENTRIES = [
    _entry("n2", "u_t2", "met2", 983.22),
    _entry("n1", "u_t", "met2", 503.94),
    _entry("n1", "u_t3", "met2", 503.94),
    _entry("n1", "u_t", "met1", 491.07),
    _entry("n1", "u_t3", "met1", 491.07),
]


def test_parses_the_real_report_worst_first():
    assert antenna.parse_antenna_report(_REPORT) == _ENTRIES


def test_a_clean_report_is_empty_not_unknown():
    # A real clean route leaves a 0-byte report.
    assert antenna.parse_antenna_report("") == []


@pytest.mark.parametrize(
    ("label", "check"),
    [
        ("(Gate area)", "partial_area"),
        ("(Cumulative area)", "cumulative_area"),
        ("(Cumulative side area)", "cumulative_side_area"),
    ],
)
def test_each_ratio_check_is_named(label, check):
    # Move the real report's first violation marker onto another of its lines.
    text = _REPORT.replace(" (VIOLATED)", "")
    text = text.replace(f"{label} \n", f"{label} (VIOLATED)\n", 1)

    [found] = antenna.parse_antenna_report(text)

    assert (found["check"], found["net"], found["layer"][:1]) == (check, "n1", "m")


def test_hierarchical_instance_splits_at_the_last_divider():
    text = _REPORT.replace("u_t2/A", "g[0]/u.x/A")

    assert antenna.parse_antenna_report(text)[0]["instance"] == "g[0]/u.x"


@pytest.mark.parametrize(
    "text",
    [
        _REPORT.replace("Partial area ratio", "Diffusion area ratio", 1),
        _REPORT.replace("(Side area)", "(Mystery area)", 1),
        _REPORT.replace("    Layer: met2", "    Level: met2", 1),
        _REPORT.replace("  Pin:   u_t/A (sky130_fd_sc_hd__inv_1)", "  Pin:   u_t", 1),
        # Cut off mid-line, as a full disk would leave it.
        _REPORT[: _REPORT.index("(Side area) (VIOLATED)") + 6],
        "      Required ratio:  400.00 (Side area) (VIOLATED)\n",
        "not an antenna report\n",
    ],
)
def test_a_report_outside_the_grammar_is_unknown_not_partial(text):
    assert antenna.parse_antenna_report(text) is None


def _fields(tmp_path: Path, text: str | None, count: int | None) -> dict:
    if text is not None:
        Path(antenna.antenna_report_path(str(tmp_path), "top")).write_text(
            text, encoding="utf-8"
        )
    return antenna.antenna_fields(str(tmp_path), "top", count)


def test_fields_list_every_entry_and_name_the_report(tmp_path):
    assert _fields(tmp_path, _REPORT, 2) == {
        "antenna_violations": _ENTRIES,
        "antenna_violation_entry_count": 5,
        "antenna_report_path": str(tmp_path / "top_route_antenna.rpt"),
    }


def test_the_list_is_bounded_and_the_total_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(antenna, "ANTENNA_VIOLATION_LIMIT", 2)

    fields = _fields(tmp_path, _REPORT, 2)

    assert fields["antenna_violations"] == _ENTRIES[:2]
    assert fields["antenna_violation_entry_count"] == 5


def test_a_clean_route_lists_nothing(tmp_path):
    fields = _fields(tmp_path, "", 0)

    assert fields["antenna_violations"] == []
    assert fields["antenna_violation_entry_count"] == 0


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("", 2),  # a non-zero count with no entries is never `[]`
        (_REPORT, 3),  # fewer nets than the engine counted
        (_REPORT, 0),
        (_REPORT, None),
        ("garbage\n", 0),
        (None, 0),  # no report at all
    ],
)
def test_fields_are_null_when_the_list_cannot_be_trusted(tmp_path, text, count):
    fields = _fields(tmp_path, text, count)

    assert fields["antenna_violations"] is None
    assert fields["antenna_violation_entry_count"] is None
    assert (fields["antenna_report_path"] is None) == (text is None)


def _stub_route_with_report(monkeypatch, *, count: int = 2) -> None:
    """The success stub, plus the report the route script's
    ``check_antennas -report_file`` would write."""
    _stub_openroad_success(monkeypatch, antenna_violations={"route": count})
    _stub_merge_def_to_gds(monkeypatch)
    succeeding = place_and_route.subprocess.run

    def fake_run(cmd, **kwargs):
        completed = succeeding(cmd, **kwargs)
        if Path(cmd[-1]).name == "pnr_gcd_route.tcl":
            script = Path(cmd[-1]).read_text(encoding="utf-8")
            match = re.search(
                r"^check_antennas -report_file (\S+)$", script, re.MULTILINE
            )
            assert match is not None, "route script writes no antenna report"
            Path(_decode_tcl_path(match[1])).write_text(_REPORT, encoding="utf-8")
        return completed

    monkeypatch.setattr(place_and_route.subprocess, "run", fake_run)


def test_route_response_states_violations_at_top_level_and_in_its_stage(
    tmp_path, monkeypatch
):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_route_with_report(monkeypatch)

    report = run_place_and_route(request_path)

    *earlier, route = report["stages"]
    assert report["antenna_violation_count"] == 2
    assert report["antenna_violations"] == route["antenna_violations"] == _ENTRIES
    assert report["antenna_violation_entry_count"] == 5
    assert route["antenna_violation_entry_count"] == 5
    path = Path(report["antenna_report_path"])
    assert path.name == "gcd_route_antenna.rpt" == Path(route[_PATH]).name
    assert path.read_text(encoding="utf-8") == _REPORT
    for stage in earlier:
        assert not set(antenna.RESPONSE_KEYS) & set(stage)
    script = Path(_stage_script(request_path, "route")).read_text(encoding="utf-8")
    # Cleared, then written by the check that follows the last repair pass.
    assert (
        script.index("repair_antennas ")
        < script.index(f"file delete -force {path}")
        < script.index(f"check_antennas -report_file {path}")
    )


def test_before_route_the_top_level_fields_are_null(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch, target_stage="cts")
    _stub_openroad_success(monkeypatch)

    report = run_place_and_route(request_path)

    assert {key: report[key] for key in antenna.RESPONSE_KEYS} == dict.fromkeys(
        antenna.RESPONSE_KEYS
    )


def test_an_unwritten_report_is_null_in_the_route_stage_too(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)

    route = run_place_and_route(request_path)["stages"][-1]

    assert {key: route[key] for key in antenna.RESPONSE_KEYS} == dict.fromkeys(
        antenna.RESPONSE_KEYS
    )


def test_resume_replays_route_when_the_report_is_gone(tmp_path, monkeypatch):
    request_path = _setup_success_env(tmp_path, monkeypatch)
    _stub_route_with_report(monkeypatch)
    path = Path(run_place_and_route(request_path)["antenna_report_path"])

    kept = run_place_and_route(request_path, resume=True)
    path.unlink()
    replayed = run_place_and_route(request_path, resume=True)

    assert kept["resume"]["resumed_stages"][-1] == "route"
    assert kept["antenna_violations"] == _ENTRIES
    assert "route" not in replayed["resume"]["resumed_stages"]
    assert path.is_file()


def test_portable_paths_rewrites_the_report_path_but_no_design_name(tmp_path):
    (tmp_path / ".git").mkdir()
    entries = [_entry("g[0]/u/n1", "g[0]/u/x", "met1", 491.07)]
    block = {
        "antenna_violations": entries,
        _PATH: str(tmp_path / "out" / "top_route_antenna.rpt"),
    }

    portable = portable_response(
        {**block, "stages": [dict(block)]}, request_dir=str(tmp_path)
    )

    for unit in (portable, portable["stages"][0]):
        assert unit["antenna_violations"] == entries
        assert unit[_PATH] == {"path": "out/top_route_antenna.rpt", "scope": "repo"}


def test_rerun_compares_the_report_by_file_name():
    committed = {_PATH: {"path": "a/top_route_antenna.rpt", "scope": "repo"}}
    fresh = {_PATH: "/elsewhere/top_route_antenna.rpt"}

    canonical = canonicalize_place_and_route_report_for_rerun_diff

    assert canonical(committed)[_PATH]["path"] == canonical(fresh)[_PATH]


def test_batch_returns_the_list_and_a_local_report(fake, tmp_path):  # noqa: F811
    outputs = fake.default_outputs(CORNERS[0])
    report = json.loads(outputs["report.json"])
    block = {
        "antenna_violations": _ENTRIES,
        "antenna_violation_entry_count": 5,
        _PATH: f"{RUNNER_ROOT}/gcd_route_antenna.rpt",
    }
    report.update(block, stage_reached="route", stages=[{"name": "route", **block}])
    outputs["report.json"] = json.dumps(report)
    outputs["artifacts/gcd_route_antenna.rpt"] = _REPORT
    fake.outputs[CORNERS[0]] = outputs

    collected = run_place_and_route(_single(fake), backend="batch")

    local = tmp_path / ".klt" / "place-and-route" / "gcd_route_antenna.rpt"
    assert local.read_text(encoding="utf-8") == _REPORT
    for unit in (collected, collected["stages"][0]):
        assert unit[_PATH] == str(local)
        assert unit["antenna_violations"] == _ENTRIES
