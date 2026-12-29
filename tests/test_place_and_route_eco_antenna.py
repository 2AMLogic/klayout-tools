"""``klt place-and-route --eco``'s antenna reporting (issue #11829): the
``check_antennas`` each session runs, and the before/after response against a
stubbed engine.

The stub honours the script's own ``file delete -force`` lines, so a stale
report from an earlier run survives here only if the script fails to clear it.
The real-engine tier is ``tests/test_place_and_route_eco_live.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools.cli.place_and_route_eco_cmd import print_eco_text
from klayout_tools.place_and_route_antenna import antenna_check_lines
from klayout_tools.place_and_route_eco import run_eco
from klayout_tools.place_and_route_eco_script import (
    after_script_lines,
    repair_script_lines,
)
from test_place_and_route_eco import _session, _write
from test_place_and_route_eco_run import (
    _AFTER_STDOUT,
    _CLEAN_ANTENNA,
    _VERSION,
    _eco_env,
    _repair_stdout,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BEGIN = "===KLT_ANTENNA_VIOLATIONS_BEGIN==="
_END = "===KLT_ANTENNA_VIOLATIONS_END==="


def _report(*nets: str) -> str:
    return "".join(
        f"Net: {net}\n"
        "  Pin:   u_t/A (lib__inv_1)\n"
        "    Layer: met1\n"
        "      Partial area ratio:  491.07\n"
        "      Required ratio:  400.00 (Side area) (VIOLATED)\n\n"
        for net in nets
    )


def _measured(*nets: str) -> tuple[str, str]:
    """``(stdout block, report file)`` of a check finding ``nets``."""
    block = f"{_BEGIN}\nFound {len(nets)} net violations.\n{_END}\n"
    return block, _report(*nets)


_RAISED = (f"{_BEGIN}\nklt: check_antennas failed: ANT-0008\n{_END}\n", None)


def _stub(monkeypatch, before: tuple, after: tuple) -> None:
    """A fake engine whose two sessions report ``before`` and ``after``."""

    def fake_run(cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout=f"{_VERSION} \n")
        metrics_path, script_path = cmd[-2], Path(cmd[-1])
        Path(metrics_path).write_text("{}", encoding="utf-8")
        out = script_path.parent
        for line in script_path.read_text(encoding="utf-8").splitlines():
            if line.startswith("file delete -force "):
                Path(line.split()[-1]).unlink(missing_ok=True)
        repair = script_path.name.endswith("_eco.tcl")
        block, text = before if repair else after
        stem = "top_eco_before" if repair else "top_eco"
        if text is not None:
            _write(out / f"{stem}_route_antenna.rpt", text)
        if not repair:
            return fake_completed(stdout=_AFTER_STDOUT.replace(_CLEAN_ANTENNA, block))
        for name in ("top_eco.guide", "top_eco_before.guide", "top_eco_route_drc.rpt"):
            _write(out / name, "")
        stdout = _repair_stdout()
        assert _CLEAN_ANTENNA in stdout
        return fake_completed(stdout=stdout.replace(_CLEAN_ANTENNA, block))

    patch_openroad_run(monkeypatch, fake_run)


def _stage_dir(tmp_path: Path) -> Path:
    path = tmp_path / ".klt" / "place-and-route"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _run(tmp_path: Path, monkeypatch, before: tuple, after: tuple) -> dict:
    request, eco = _eco_env(tmp_path, monkeypatch)
    _stub(monkeypatch, before, after)
    return run_eco(request, eco)


def test_each_session_checks_antennas_into_its_own_report(tmp_path, monkeypatch):
    session = _session(tmp_path, monkeypatch)
    repair, after = repair_script_lines(session), after_script_lines(session)
    for lines, stem in ((repair, "top_eco_before"), (after, "top_eco")):
        report = str(tmp_path / "artifacts" / f"{stem}_route_antenna.rpt")
        start = lines.index(f"file delete -force {report}")
        assert lines[start + 1 : start + 8] == [
            f'puts "{_BEGIN}"',
            "if {[catch {",
            f"  check_antennas -report_file {report}",
            "} klt_antenna_msg]} {",
            '  puts "klt: check_antennas failed: $klt_antenna_msg"',
            "}",
            f'puts "{_END}"',
        ]
        assert lines.index("estimate_parasitics -global_routing") < start
        # Nothing names the original run's own report.
        assert not any("top_route_antenna.rpt" in line for line in lines)
    # The input's check runs on the unedited design.
    check = next(i for i, line in enumerate(repair) if "check_antennas" in line)
    assert check < repair.index("global_route -start_incremental")
    assert not any("repair_antennas" in line for line in [*repair, *after])


def test_the_route_stage_check_stays_unguarded():
    lines = antenna_check_lines("/out", "top")
    assert lines[2] == "check_antennas -report_file /out/top_route_antenna.rpt"
    assert len(lines) == 4


def test_response_splits_new_fixed_and_persisting_nets(tmp_path, monkeypatch):
    original = _stage_dir(tmp_path) / "top_route_antenna.rpt"
    original.write_text("original run\n", encoding="utf-8")
    # `_126_` is edited; `outside` and `old` are not in the edit set.
    report = _run(
        tmp_path, monkeypatch, _measured("old", "_126_"), _measured("old", "outside")
    )
    checks = report["eco"]["antenna_checks"]
    stage = _stage_dir(tmp_path)
    for side, stem, nets in (
        ("before", "top_eco_before", ["_126_", "old"]),
        ("after", "top_eco", ["old", "outside"]),
    ):
        assert checks[side]["antenna_violation_count"] == 2
        assert checks[side]["antenna_violation_entry_count"] == 2
        assert [v["net"] for v in checks[side]["antenna_violations"]] == nets
        assert checks[side]["antenna_report_path"] == str(
            stage / f"{stem}_route_antenna.rpt"
        )
    assert checks["new_violating_nets"] == ["outside"]
    assert checks["fixed_violating_nets"] == ["_126_"]
    assert checks["persisting_violating_nets"] == ["old"]
    assert "outside" not in report["eco"]["edits"]["targeted_nets"]
    # Violations are a warning, never a failed repair.
    assert report["status"] == "ok"
    [warning] = [w for w in report["warnings"] if "antenna" in w]
    assert "2 violating net(s)" in warning
    assert "(1 new, 1 already violating on the input)" in warning
    assert original.read_text(encoding="utf-8") == "original run\n"


def test_the_violating_net_lists_are_not_capped(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "klayout_tools.place_and_route_antenna.ANTENNA_VIOLATION_LIMIT", 1
    )
    report = _run(tmp_path, monkeypatch, _measured(), _measured("a", "b", "c"))
    checks = report["eco"]["antenna_checks"]
    assert len(checks["after"]["antenna_violations"]) == 1
    assert checks["after"]["antenna_violation_entry_count"] == 3
    assert checks["new_violating_nets"] == ["a", "b", "c"]


def test_a_clean_repair_lists_nothing_and_warns_nothing(tmp_path, monkeypatch):
    report = _run(tmp_path, monkeypatch, _measured("_126_"), _measured())
    checks = report["eco"]["antenna_checks"]
    assert checks["after"]["antenna_violation_count"] == 0
    assert checks["after"]["antenna_violations"] == []
    assert checks["fixed_violating_nets"] == ["_126_"]
    assert checks["new_violating_nets"] == []
    assert report["warnings"] == []


def test_an_unrun_check_is_null_and_never_reads_a_stale_report(tmp_path, monkeypatch):
    stage = _stage_dir(tmp_path)
    for stem in ("top_eco_before", "top_eco"):
        _write(stage / f"{stem}_route_antenna.rpt", _report("stale"))
    report = _run(tmp_path, monkeypatch, _RAISED, _RAISED)
    checks = report["eco"]["antenna_checks"]
    unmeasured = dict.fromkeys(
        (
            "antenna_violation_count",
            "antenna_violations",
            "antenna_violation_entry_count",
            "antenna_report_path",
        )
    )
    assert checks == {
        "before": unmeasured,
        "after": unmeasured,
        "new_violating_nets": None,
        "fixed_violating_nets": None,
        "persisting_violating_nets": None,
    }
    assert report["status"] == "ok"
    assert any("antenna state was not measured" in w for w in report["warnings"])


@pytest.mark.parametrize("text", ["garbage\n", _report("one_of_two")])
def test_an_untrustworthy_report_is_null_not_partial(tmp_path, monkeypatch, text):
    block, _ = _measured("a", "b")
    report = _run(tmp_path, monkeypatch, _measured("a"), (block, text))
    checks = report["eco"]["antenna_checks"]
    assert checks["after"]["antenna_violation_count"] == 2
    assert checks["after"]["antenna_violations"] is None
    assert checks["after"]["antenna_violation_entry_count"] is None
    assert checks["after"]["antenna_report_path"].endswith("top_eco_route_antenna.rpt")
    assert checks["before"]["antenna_violation_count"] == 1
    assert checks["new_violating_nets"] is None
    assert checks["fixed_violating_nets"] is None
    [warning] = [w for w in report["warnings"] if "antenna" in w]
    assert "2 violating net(s)" in warning and "already violating" not in warning


def test_portable_paths_keeps_hierarchical_net_names(tmp_path, monkeypatch):
    request, eco = _eco_env(tmp_path, monkeypatch)
    document = json.loads(Path(request).read_text(encoding="utf-8"))
    document["portable_paths"] = True
    _write(Path(request), json.dumps(document))
    _stub(monkeypatch, _measured("g[0]/u/y"), _measured("g[0]/u/x"))
    checks = run_eco(request, eco)["eco"]["antenna_checks"]
    assert checks["new_violating_nets"] == ["g[0]/u/x"]
    assert checks["fixed_violating_nets"] == ["g[0]/u/y"]
    assert checks["persisting_violating_nets"] == []
    assert str(tmp_path) not in json.dumps(checks)


@pytest.mark.parametrize(
    "before, after, line",
    [
        (
            _measured("old", "_126_"),
            _measured("old"),
            "before=2 after=1 (new=0 fixed=1 persisting=1)",
        ),
        (_RAISED, _measured(), "before=unmeasured after=0"),
    ],
)
def test_text_output_states_both_counts(
    tmp_path, monkeypatch, capsys, before, after, line
):
    print_eco_text(_run(tmp_path, monkeypatch, before, after))
    assert f"antenna violating nets: {line}\n" in capsys.readouterr().out
