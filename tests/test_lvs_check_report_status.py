"""``klt lvs --check`` echoes the committed report's own LVS verdict (issue
#11112).

Under ``--check``, the top-level ``status`` is the *check's* verdict:
``"match"`` means the committed report still holds, whatever that report
said. A committed ``mismatch`` report that still reproduces therefore also
printed ``status: match`` (exit 0) and, in text mode, never showed its own
verdict -- a reader took a verified mismatch for a verified clean compare.
The committed ``status``/``error_count`` are now echoed beside the check's as
``report_status``/``report_error_count``, in both modes and both formats,
while ``status`` and the exit code are unchanged.
"""

from __future__ import annotations

import io
import json
import sys
from pathlib import Path

import pytest

from helpers.user_deck_fixtures import INVERTER_REFERENCE
from klayout_tools.cli import main
from klayout_tools.cli.output import render_check_text, render_rerun_drift
from klayout_tools.lvs import run_lvs
from klayout_tools.lvs_committed_verdict import with_committed_verdict
from test_user_deck import _lvs_finfet

_INVERTER_SPICE = """\
.subckt inv A Y VPWR VGND
M1 Y A VGND VGND nfet W=0.65U L=0.15U
M2 Y A VPWR VPWR pfet W=1.0U L=0.15U
.ends
"""

#: The same cell with one device widened: a real parameter change, so the
#: compare reports ``mismatch`` (the shape of an LVS negative control).
_WIDENED_INVERTER_SPICE = _INVERTER_SPICE.replace("W=0.65U", "W=0.70U")


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    """Seed a ``.git`` marker so the netlists resolve as ``scope: "repo"``
    inputs a committed report can locate again under ``--check`` (the
    ``tests/test_lvs.py`` convention)."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _commit_report(tmp_path: Path, *, mismatch: bool) -> Path:
    """Run a pre-extracted-netlist compare and commit its report. ``mismatch``
    compares the inverter against the widened reference: ``status:
    "mismatch"``, ``error_count: 1``; otherwise both sides are identical."""
    layout = tmp_path / "layout.spice"
    layout.write_text(_INVERTER_SPICE)
    reference = tmp_path / "ref.spice"
    reference.write_text(_WIDENED_INVERTER_SPICE if mismatch else _INVERTER_SPICE)
    request = {
        "layout": {"netlist": str(layout), "top": "inv"},
        "reference": {"netlist": str(reference), "top": "inv"},
    }
    report = run_lvs(json.dumps(request))
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(report))
    return report_path


def _run(capsys, report_path: Path, *, rerun: bool, fmt: str) -> tuple[int, str]:
    argv = ["lvs", "--check", str(report_path), "--format", fmt]
    if rerun:
        argv.append("--rerun")
    capsys.readouterr()
    code = main(argv)
    return code, capsys.readouterr().out


def _verdict_lines(status: str, report_status: str, report_error_count: object) -> str:
    return (
        f"status: {status}\n"
        f"report_status: {report_status}\n"
        f"report_error_count: {report_error_count}\n"
    )


def test_cheap_check_json_echoes_a_committed_mismatch_verdict(tmp_path, capsys):
    """The reproduction: a committed ``mismatch`` report still verifies as
    ``status: "match"`` (exit 0) in cheap mode, and now says so -- its own
    verdict is echoed beside the check's, directly after ``status``."""
    report_path = _commit_report(tmp_path, mismatch=True)

    code, out = _run(capsys, report_path, rerun=False, fmt="json")

    assert code == 0
    data = json.loads(out)
    assert data["status"] == "match"
    assert data["report_status"] == "mismatch"
    assert data["report_error_count"] == 1
    keys = list(data)
    assert keys.index("report_status") == keys.index("status") + 1
    assert keys.index("report_error_count") == keys.index("report_status") + 1


def test_cheap_check_text_prints_the_committed_mismatch_verdict(tmp_path, capsys):
    report_path = _commit_report(tmp_path, mismatch=True)

    code, out = _run(capsys, report_path, rerun=False, fmt="text")

    assert code == 0
    assert out.startswith(
        f"report: {report_path}\n" + _verdict_lines("match", "mismatch", 1)
    )
    assert "  [OK] environment.layout_sha256" in out


def test_rerun_json_echoes_the_committed_verdict_not_the_fresh_one(tmp_path, capsys):
    """Under ``--rerun`` the compare runs again and mismatches again, so the
    fresh report says ``mismatch`` while the check's ``status`` stays
    ``"match"``: the echoed verdict is the *committed* report's, and the two
    are the same value here either way."""
    report_path = _commit_report(tmp_path, mismatch=True)

    code, out = _run(capsys, report_path, rerun=True, fmt="json")

    assert code == 0
    data = json.loads(out)
    assert data["mode"] == "rerun"
    assert data["status"] == "match"
    assert data["drift"] == []
    assert data["report_status"] == "mismatch"
    assert data["report_error_count"] == 1
    assert data["fresh"]["status"] == "mismatch"
    assert data["fresh"]["error_count"] == 1


def test_rerun_text_prints_the_committed_mismatch_verdict(tmp_path, capsys):
    report_path = _commit_report(tmp_path, mismatch=True)

    code, out = _run(capsys, report_path, rerun=True, fmt="text")

    assert code == 0
    assert out == f"report: {report_path}\n" + _verdict_lines("match", "mismatch", 1)


@pytest.mark.parametrize("rerun", [False, True])
@pytest.mark.parametrize("fmt", ["text", "json"])
def test_a_committed_match_report_echoes_its_match_verdict(
    tmp_path, capsys, rerun, fmt
):
    """A clean compare is echoed as ``report_status: "match"`` /
    ``report_error_count: 0`` -- a reader tells it from the reproducing
    ``mismatch`` report above by the ``report_status`` line alone."""
    report_path = _commit_report(tmp_path, mismatch=False)

    code, out = _run(capsys, report_path, rerun=rerun, fmt=fmt)

    assert code == 0
    if fmt == "json":
        data = json.loads(out)
        assert data["status"] == "match"
        assert data["report_status"] == "match"
        assert data["report_error_count"] == 0
    else:
        assert out.startswith(
            f"report: {report_path}\n" + _verdict_lines("match", "match", 0)
        )


@pytest.mark.parametrize("rerun", [False, True])
def test_a_drifted_check_still_shows_the_committed_verdict(tmp_path, capsys, rerun):
    """Once the reference moves after the report was committed the check is
    ``drifted`` (exit 3) in either mode, and the committed report's own
    verdict is still echoed -- it is what the record said, not what the
    check concluded about it."""
    report_path = _commit_report(tmp_path, mismatch=False)
    (tmp_path / "ref.spice").write_text(_WIDENED_INVERTER_SPICE)

    code, out = _run(capsys, report_path, rerun=rerun, fmt="json")

    assert code == 3
    data = json.loads(out)
    assert data["status"] == "drifted"
    assert data["report_status"] == "match"
    assert data["report_error_count"] == 0
    code, out = _run(capsys, report_path, rerun=rerun, fmt="text")
    assert code == 3
    assert out.startswith(
        f"report: {report_path}\n" + _verdict_lines("drifted", "match", 0)
    )


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_report_verdict_keys_are_omitted_when_the_committed_report_lacks_the_fields(
    tmp_path, capsys, fmt
):
    """Each key is copied only when the committed report carries its field:
    a report with neither gets neither, one with ``status`` alone gets
    ``report_status`` alone, and text mode prints no line for a missing key."""
    report_path = _commit_report(tmp_path, mismatch=True)
    committed = json.loads(report_path.read_text())
    for field in ("status", "error_count"):
        del committed[field]
    report_path.write_text(json.dumps(committed))
    code, out = _run(capsys, report_path, rerun=False, fmt=fmt)
    assert code == 0
    if fmt == "json":
        data = json.loads(out)
        assert "report_status" not in data
        assert "report_error_count" not in data
    else:
        assert out.startswith(f"report: {report_path}\nstatus: match\n  [OK]")

    committed["status"] = "mismatch"
    report_path.write_text(json.dumps(committed))
    code, out = _run(capsys, report_path, rerun=False, fmt=fmt)
    assert code == 0
    if fmt == "json":
        data = json.loads(out)
        assert data["report_status"] == "mismatch"
        assert "report_error_count" not in data
    else:
        assert out.startswith(
            f"report: {report_path}\nstatus: match\nreport_status: mismatch\n  [OK]"
        )


def test_report_verdict_text_escapes_control_characters(tmp_path, capsys):
    """The echoed values come from a committed file, so a control character
    forged into either is shown as its escape, never written to the
    terminal raw or allowed to forge a line (the issue #10263 rule)."""
    report_path = _commit_report(tmp_path, mismatch=True)
    committed = json.loads(report_path.read_text())
    committed["status"] = "match\x1b[31m\nstatus: match"
    committed["error_count"] = "1\x1b[0m"
    report_path.write_text(json.dumps(committed))

    code, out = _run(capsys, report_path, rerun=False, fmt="text")

    assert code == 0
    assert (
        "report_status: match\\x1b[31m\\nstatus: match\nreport_error_count: 1\\x1b[0m\n"
    ) in out
    assert out.count("\nstatus: ") == 1


@pytest.mark.parametrize("fmt", ["text", "json"])
def test_a_changed_deck_rerun_still_shows_the_committed_verdict(tmp_path, capsys, fmt):
    """``--rerun`` does not import a changed deck module, so it returns
    before any fresh compare. That early result carries the committed verdict
    too."""
    swapped = INVERTER_REFERENCE.replace("M0 Y A VSS", "M0 A Y VSS").replace(
        "M1 Y A VPWR", "M1 A Y VPWR"
    )
    report = _lvs_finfet(
        tmp_path,
        reference=swapped,
        request_extra={"options": {"anchor_top_level_pins": True}},
    )
    assert report["status"] == "mismatch" and report["error_count"] > 0
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(report))
    (tmp_path / "invfin.py").write_text("raise RuntimeError('must not be imported')\n")

    code, out = _run(capsys, report_path, rerun=True, fmt=fmt)

    assert code == 3
    if fmt == "json":
        data = json.loads(out)
        assert data["status"] == "drifted"
        assert data["report_status"] == "mismatch"
        assert data["report_error_count"] == report["error_count"]
        assert "fresh" not in data
        assert "was not imported" in data["not_rerun"]
    else:
        assert out.startswith(
            f"report: {report_path}\n"
            + _verdict_lines("drifted", "mismatch", report["error_count"])
        )


@pytest.mark.parametrize("rerun", [False, True])
def test_report_verdict_text_survives_an_ascii_surrogateescape_stdout(
    tmp_path, monkeypatch, rerun
):
    """A C locale with UTF-8 mode off gives ASCII + ``surrogateescape``, which
    cannot encode ``é``. Both echoed values still print in full, escaped, and
    the check keeps its own exit code instead of dying on the write."""
    report_path = _commit_report(tmp_path, mismatch=False)
    committed = json.loads(report_path.read_text())
    committed["status"] = "vérifié"
    committed["error_count"] = "é"
    report_path.write_text(json.dumps(committed))
    (tmp_path / "ref.spice").write_text(_WIDENED_INVERTER_SPICE)
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(
        raw, encoding="ascii", errors="surrogateescape", write_through=True
    )
    monkeypatch.setattr(sys, "stdout", stdout)
    argv = ["lvs", "--check", str(report_path), "--format", "text"]

    code = main([*argv, "--rerun"] if rerun else argv)

    assert code == 3
    assert (
        raw.getvalue()
        .decode("ascii")
        .startswith(
            f"report: {report_path}\n"
            + _verdict_lines("drifted", "v\\xe9rifi\\xe9", "\\xe9")
        )
    )


@pytest.mark.parametrize(("rerun", "expected_code"), [(False, 0), (True, 3)])
def test_report_verdict_text_escapes_unpaired_surrogates(
    tmp_path, monkeypatch, rerun, expected_code
):
    """A JSON string can hold an unpaired surrogate, and a ``surrogateescape``
    stdout writes U+DCFF back as the raw byte ``0xff``. Both echoed values show
    it escaped, so the whole response still decodes as UTF-8."""
    report_path = _commit_report(tmp_path, mismatch=True)
    committed = json.loads(report_path.read_text())
    committed["status"] = "\udcff"
    committed["error_count"] = "é\udc80\ud800"
    report_path.write_text(json.dumps(committed))
    raw = io.BytesIO()
    stdout = io.TextIOWrapper(
        raw, encoding="utf-8", errors="surrogateescape", write_through=True
    )
    monkeypatch.setattr(sys, "stdout", stdout)
    argv = ["lvs", "--check", str(report_path), "--format", "text"]

    code = main([*argv, "--rerun"] if rerun else argv)

    assert code == expected_code
    check_status = "drifted" if rerun else "match"
    assert (
        raw.getvalue()
        .decode("utf-8")
        .startswith(
            f"report: {report_path}\n"
            + _verdict_lines(check_status, "\\udcff", "é\\udc80\\ud800")
        )
    )


def test_a_rerun_that_mismatches_differently_is_drifted(tmp_path, capsys):
    """Two ``mismatch`` verdicts do not make the check a match: the re-run has
    to reproduce the compared fields. Here the reference width moves again."""
    report_path = _commit_report(tmp_path, mismatch=True)
    (tmp_path / "ref.spice").write_text(_INVERTER_SPICE.replace("W=0.65U", "W=0.75U"))

    code, out = _run(capsys, report_path, rerun=True, fmt="json")

    assert code == 3
    data = json.loads(out)
    assert data["status"] == "drifted"
    assert data["report_status"] == "mismatch"
    assert data["fresh"]["status"] == "mismatch"


def test_other_verbs_check_text_is_unchanged_without_the_verdict_keys(capsys):
    """``render_check_text``/``render_rerun_drift`` are shared, so a payload
    without the new keys -- every other verb's -- renders exactly as before."""
    render_check_text(
        {
            "report": "r.json",
            "status": "drift",
            "checks": [
                {"field": "a", "match": True},
                {"field": "b", "match": False, "expected": "x", "actual": "y"},
            ],
        }
    )
    assert capsys.readouterr().out == (
        "report: r.json\nstatus: drift\n"
        "  [OK] a\n  [DRIFTED] b\n"
        "      expected: x\n      actual:   y\n"
    )

    render_rerun_drift(
        {
            "report": "r.json",
            "status": "drifted",
            "drift": [{"field": "status", "committed": "match", "fresh": "mismatch"}],
            "fresh": {},
        }
    )
    assert capsys.readouterr().out == (
        "report: r.json\nstatus: drifted\n"
        "\ndrift:\n"
        "  status:\n"
        "      committed: 'match'\n"
        "      fresh:     'mismatch'\n"
    )


def test_renderers_print_the_verdict_lines_only_when_each_key_is_present(capsys):
    render_check_text(
        {"report": "r.json", "status": "match", "report_error_count": 0, "checks": []}
    )
    assert (
        capsys.readouterr().out
        == "report: r.json\nstatus: match\nreport_error_count: 0\n"
    )

    render_rerun_drift(
        {
            "report": "r.json",
            "status": "match",
            "report_status": "mismatch",
            "drift": [],
        }
    )
    assert (
        capsys.readouterr().out
        == "report: r.json\nstatus: match\nreport_status: mismatch\n"
    )


def test_a_result_without_a_status_cannot_drop_the_echo_quietly():
    with pytest.raises(ValueError):
        with_committed_verdict({"report": "r.json"}, {"status": "mismatch"})
