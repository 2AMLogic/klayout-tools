"""`klt env-provenance check-engine` on committed reports (issue #8511): the
recorded KLayout engine version against the engine this environment would
use, under the binary-engine provenance contract (issue #5660).

The four-case table from the issue is the core: on a binary-backed report
(``klayout_version`` = the standalone application, ``klayout_module_version``
= the pip wheel) comparing ``klayout_version`` with the running wheel
rejects the environment that wrote the report and accepts one in which both
components changed. Application selection and the probe mirror are covered
in ``test_env_provenance_check_engine_binary.py``.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from helpers.env_provenance_check_engine import (
    PIN,
    RECORDED_APP,
    RECORDED_WHEEL,
    TABLE,
    binary_report,
    run_json,
    set_app,
    set_reinstallable,
    set_wheel,
    wheel_report,
    write_json,
)
from klayout_tools import env_provenance as ep
from klayout_tools import env_provenance_check_engine as ce
from klayout_tools.cli import main


@pytest.fixture(autouse=True)
def no_binary_override(monkeypatch):
    monkeypatch.delenv("KLT_KLAYOUT_BINARY", raising=False)


@pytest.fixture
def wheel(monkeypatch):
    """Make the running pip wheel report ``version``."""

    def set_(version):
        set_wheel(monkeypatch, version)

    return set_


@pytest.fixture
def app(monkeypatch):
    """Make the selected application's ``-v`` probe report ``version``;
    ``app.calls`` lists every probed executable."""

    def set_(version, at="/usr/bin/klayout"):
        set_.calls = set_app(monkeypatch, version, at=at)

    set_.calls = []
    return set_


@pytest.fixture
def reinstallable(monkeypatch):
    set_reinstallable(monkeypatch)


# --------------------------------------------------------------------------- #
# wheel-backed reports: klayout_version is the pip wheel
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "drc_fields",
    [{"violation_count": 0}, {"mode": "list_rule_categories", "rule_categories": []}],
    ids=["violations", "rule-categories"],
)
@pytest.mark.parametrize("override", [False, True], ids=["path", "override"])
def test_released_standalone_drc_keeps_unrecorded_application_version(
    tmp_path, capsys, wheel, app, override, drc_fields
):
    wheel(RECORDED_WHEEL)
    app(RECORDED_APP)
    report = {
        "engine": "klayout",
        **drc_fields,
        "provenance": {"klayout_version": RECORDED_WHEEL},
    }
    if override:
        report["environment"] = {"klayout_binary": "/opt/klayout"}
    path = write_json(tmp_path / "drc.json", report)
    code, payload = run_json(capsys, path)
    (entry,) = payload["files"]
    assert code == 3
    assert entry["engine"] == "binary"
    assert entry["recorded"] is None
    assert "standalone application version" in entry["remedy"]
    assert "Python wheel" in entry["remedy"]
    assert "is missing" not in entry["remedy"]
    assert entry["status"] == "unrecorded"
    assert entry["wheel"] == {
        "recorded": RECORDED_WHEEL,
        "actual": RECORDED_WHEEL,
        "status": "match",
    }


def test_released_lvs_with_klayout_engine_still_compares_wheel(tmp_path, capsys, wheel):
    wheel(RECORDED_WHEEL)
    path = write_json(
        tmp_path / "lvs.json",
        {
            "engine": "klayout",
            "status": "match",
            "environment": {"engine": "klayout", "engine_version": RECORDED_WHEEL},
            "provenance": {"klayout_version": RECORDED_WHEEL},
        },
    )
    code, payload = run_json(capsys, path)
    (entry,) = payload["files"]
    assert code == 0
    assert entry["engine"] == "wheel"
    assert entry["status"] == "match"
    assert entry["wheel"] is None


def test_wheel_backed_match_exits_zero(tmp_path, capsys, wheel, reinstallable):
    wheel(RECORDED_WHEEL)
    path = wheel_report(tmp_path / "drc.json", RECORDED_WHEEL)
    code, payload = run_json(capsys, path)
    assert code == 0
    assert payload == {
        "schema_version": ep.SCHEMA_VERSION,
        "status": "match",
        "wheel_status": None,
        "environment": {
            "klayout_wheel_version": RECORDED_WHEEL,
            "klayout_binary": None,
            "klayout_binary_version": None,
        },
        "file_count": 1,
        "files": [
            {
                "file": path,
                "engine": "wheel",
                "recorded": RECORDED_WHEEL,
                "actual": RECORDED_WHEEL,
                "status": "match",
                "wheel": None,
                "remedy": None,
            }
        ],
    }
    assert main(["env-provenance", "check-engine", path]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"{path}: match (klayout wheel {RECORDED_WHEEL} recorded, "
        f"{RECORDED_WHEEL} running)",
        "match: 1 file(s), 0 not matching (running: klayout wheel 0.30.13)",
    ]


def test_wheel_backed_mismatch_exits_three_and_prints_the_pin(
    tmp_path, capsys, wheel, reinstallable
):
    wheel("0.30.13")
    path = wheel_report(tmp_path / "drc.json", "0.30.12")
    code, payload = run_json(capsys, path)
    assert code == 3
    assert payload["status"] == "mismatch"
    (entry,) = payload["files"]
    assert entry["status"] == "mismatch"
    assert entry["remedy"] == (
        "to re-run under the engine that wrote this report: "
        f"{PIN.format('0.30.12')} -- see docs/cli/version.md, "
        "'Pinning the KLayout engine version'"
    )
    assert main(["env-provenance", "check-engine", path]) == 3
    assert capsys.readouterr().out.splitlines() == [
        f"{path}: mismatch (klayout wheel 0.30.12 recorded, 0.30.13 running)",
        f"  {entry['remedy']}",
        "mismatch: 1 file(s), 1 not matching (running: klayout wheel 0.30.13)",
    ]


def test_not_reinstallable_states_the_constraint_without_a_command(
    tmp_path, capsys, wheel, monkeypatch
):
    wheel("0.30.13")
    monkeypatch.setattr(ce, "_reinstall_spec", lambda: None)
    path = wheel_report(tmp_path / "drc.json", "0.30.12")
    code, payload = run_json(capsys, path)
    assert code == 3
    remedy = payload["files"][0]["remedy"]
    assert "not reinstallable" in remedy
    assert "the engine constraint itself is `--with klayout==0.30.12`" in remedy
    assert "uvx" not in remedy


@pytest.mark.parametrize(
    "version",
    [None, ..., 30, "", ["0.30.12"]],
    ids=["null", "absent", "number", "empty", "list"],
)
def test_no_recorded_version_is_unrecorded_not_a_match(
    tmp_path, capsys, wheel, version
):
    wheel("0.30.13")
    path = wheel_report(tmp_path / "drc.json", version)
    code, payload = run_json(capsys, path)
    assert code == 3
    assert payload["status"] == "unrecorded"
    (entry,) = payload["files"]
    assert entry["status"] == "unrecorded"
    assert entry["recorded"] is None
    assert entry["actual"] == "0.30.13"
    assert "records no KLayout engine version" in entry["remedy"]


@pytest.mark.parametrize(
    "payload",
    [{"schema_version": 1}, {"provenance": None}, {"provenance": "x"}, [1, 2], "text"],
    ids=["no-provenance", "null-provenance", "str-provenance", "list", "scalar"],
)
def test_a_document_without_provenance_is_unrecorded(tmp_path, capsys, wheel, payload):
    wheel("0.30.13")
    path = write_json(tmp_path / "other.json", payload)
    code, report = run_json(capsys, path)
    assert code == 3
    (entry,) = report["files"]
    assert entry == {
        "file": path,
        "engine": None,
        "recorded": None,
        "actual": "0.30.13",
        "status": "unrecorded",
        "wheel": None,
        "remedy": "the document records no KLayout engine version",
    }
    assert main(["env-provenance", "check-engine", path]) == 3
    assert "(no engine version recorded)" in capsys.readouterr().out


def test_running_wheel_unknown_is_unresolved(tmp_path, capsys, wheel):
    wheel(None)
    path = wheel_report(tmp_path / "drc.json", "0.30.12")
    code, payload = run_json(capsys, path)
    assert code == 3
    assert payload["status"] == "unresolved"
    assert payload["environment"]["klayout_wheel_version"] is None
    (entry,) = payload["files"]
    assert entry["status"] == "unresolved"
    assert entry["actual"] is None
    assert "the running klayout Python module reported no version" in entry["remedy"]


def test_mixed_batch_reports_every_file_and_exits_three(
    tmp_path, capsys, wheel, reinstallable
):
    wheel("0.30.13")
    good = wheel_report(tmp_path / "a.json", "0.30.13")
    bad = wheel_report(tmp_path / "b.json", "0.0.0")
    code, payload = run_json(capsys, good, bad)
    assert code == 3
    assert payload["status"] == "mismatch"
    assert payload["file_count"] == 2
    assert [(entry["file"], entry["status"]) for entry in payload["files"]] == [
        (good, "match"),
        (bad, "mismatch"),
    ]
    assert "klayout==0.0.0" in payload["files"][1]["remedy"]


def test_aggregate_ranks_mismatch_over_unrecorded_over_unresolved(
    tmp_path, capsys, wheel, app
):
    wheel("0.30.13")
    app(None)
    mismatch = wheel_report(tmp_path / "mismatch.json", "0.0.0")
    unrecorded = wheel_report(tmp_path / "unrecorded.json", None)
    unresolved = binary_report(tmp_path / "unresolved.json")
    _, payload = run_json(capsys, unresolved)
    assert payload["status"] == "unresolved"
    _, payload = run_json(capsys, unrecorded, unresolved)
    assert payload["status"] == "unrecorded"
    _, payload = run_json(capsys, mismatch, unrecorded, unresolved)
    assert payload["status"] == "mismatch"
    assert [entry["status"] for entry in payload["files"]] == [
        "mismatch",
        "unrecorded",
        "unresolved",
    ]


# --------------------------------------------------------------------------- #
# binary-backed reports: the issue's four-case table
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "current_app, current_wheel, engine_status, wheel_status, exit_code", TABLE
)
def test_binary_backed_table(
    tmp_path,
    capsys,
    wheel,
    app,
    reinstallable,
    current_app,
    current_wheel,
    engine_status,
    wheel_status,
    exit_code,
):
    """Case 1 is the environment that wrote the report; case 3 changed both
    components. The engine comparison decides; the wheel comparison rides
    along and is labelled as such."""
    wheel(current_wheel)
    app(current_app)
    path = binary_report(tmp_path / "drc.json")
    code, payload = run_json(capsys, path)
    assert code == exit_code
    assert payload["status"] == engine_status
    assert payload["wheel_status"] == wheel_status
    (entry,) = payload["files"]
    assert entry == {
        "file": path,
        "engine": "binary",
        "recorded": RECORDED_APP,
        "actual": current_app,
        "status": engine_status,
        "wheel": {
            "recorded": RECORDED_WHEEL,
            "actual": current_wheel,
            "status": wheel_status,
        },
        "remedy": entry["remedy"],
    }
    assert (entry["remedy"] is None) == (engine_status == wheel_status == "match")
    assert app.calls == ["klayout"]
    assert payload["environment"] == {
        "klayout_wheel_version": current_wheel,
        "klayout_binary": "/usr/bin/klayout",
        "klayout_binary_version": current_app,
    }


def test_wheel_drift_alone_passes_but_is_reported_with_its_own_pin(
    tmp_path, capsys, wheel, app, reinstallable
):
    """Case 2: the application matches, so the gate passes; the wheel
    comparison is labelled as such and names the wheel pin."""
    wheel("0.30.14")
    app(RECORDED_APP)
    path = binary_report(tmp_path / "drc.json")
    code, payload = run_json(capsys, path)
    assert code == 0
    remedy = payload["files"][0]["remedy"]
    assert remedy == (
        "the application matches; the pip wheel differs: to run klt itself "
        f"under the recorded wheel: {PIN.format(RECORDED_WHEEL)}"
    )
    assert main(["env-provenance", "check-engine", path]) == 0
    assert capsys.readouterr().out.splitlines() == [
        f"{path}: match (standalone klayout {RECORDED_APP} recorded, "
        f"{RECORDED_APP} running; pip wheel {RECORDED_WHEEL} recorded, "
        "0.30.14 running (mismatch))",
        f"  {remedy}",
        "match: 1 file(s), 0 not matching (running: klayout wheel 0.30.14; "
        f"standalone klayout {RECORDED_APP} at /usr/bin/klayout)",
        "wheel comparison: mismatch",
    ]


def test_application_mismatch_remedy_names_the_application(
    tmp_path, capsys, wheel, app, reinstallable
):
    """Case 3: both components changed. The remedy leads with the
    application, because ``--with klayout==`` cannot select it."""
    wheel("0.30.14")
    app("0.30.12")
    path = binary_report(tmp_path / "drc.json")
    code, payload = run_json(capsys, path)
    assert code == 3
    assert payload["files"][0]["remedy"] == (
        "to reproduce the engine that ran this deck: point --klayout-binary/"
        f"$KLT_KLAYOUT_BINARY at (or install) a KLayout {RECORDED_APP} application "
        "(https://www.klayout.de/build.html); --with klayout== pins the pip "
        "wheel, which does not select this engine -- see docs/cli/drc.md, "
        "'Pinning the KLayout application'; the pip wheel differs too: to run "
        f"klt itself under the recorded wheel: {PIN.format(RECORDED_WHEEL)}"
    )


def test_binary_backed_null_application_version_is_unrecorded(
    tmp_path, capsys, wheel, app
):
    """A failed ``-v`` probe at write time records ``null``: the engine that
    ran is unknown, and the report says so rather than matching anything."""
    wheel(RECORDED_WHEEL)
    app(RECORDED_APP)
    path = binary_report(tmp_path / "drc.json", app_version=None)
    code, payload = run_json(capsys, path)
    assert code == 3
    assert payload["status"] == "unrecorded"
    (entry,) = payload["files"]
    assert entry["engine"] == "binary"
    assert entry["status"] == "unrecorded"
    assert (
        "the application's -v probe failed when the report was written"
        in entry["remedy"]
    )
    assert entry["wheel"]["status"] == "match"


def test_binary_backed_without_a_resolvable_application_is_unresolved(
    tmp_path, capsys, wheel, app
):
    wheel(RECORDED_WHEEL)
    app(None, at=None)
    path = binary_report(tmp_path / "drc.json")
    code, payload = run_json(capsys, path)
    assert code == 3
    assert payload["status"] == "unresolved"
    (entry,) = payload["files"]
    assert entry["status"] == "unresolved"
    assert entry["actual"] is None
    assert entry["wheel"]["status"] == "match"
    assert payload["environment"]["klayout_binary"] == "klayout"
    assert entry["remedy"] == (
        "the currently selected KLayout application ('klayout') did not report "
        "a version -- install it, or point --klayout-binary/$KLT_KLAYOUT_BINARY "
        f"at a KLayout {RECORDED_APP} application"
    )
    assert main(["env-provenance", "check-engine", path]) == 3
    assert capsys.readouterr().out.splitlines()[-1] == (
        f"unresolved: 1 file(s), 1 not matching (running: klayout wheel "
        f"{RECORDED_WHEEL}; standalone klayout version unknown at klayout)"
    )


# --------------------------------------------------------------------------- #
# input handling shared with the sibling subcommands
# --------------------------------------------------------------------------- #


def test_gzip_input_reads_like_plain(tmp_path, capsys, wheel, app, reinstallable):
    wheel(RECORDED_WHEEL)
    app(RECORDED_APP)
    plain = binary_report(tmp_path / "drc.json")
    expected = ce.check_engine_files([plain])
    packed = tmp_path / "drc.json.gz"
    packed.write_bytes(gzip.compress(Path(plain).read_bytes()))
    actual = ce.check_engine_files([str(packed)])
    assert actual["files"][0] == {**expected["files"][0], "file": str(packed)}
    assert (
        main(["env-provenance", "check-engine", str(packed), "--format", "json"]) == 0
    )


@pytest.mark.parametrize("damage", ["missing", "directory", "not-json"])
def test_unreadable_input_is_an_error_not_a_verdict(tmp_path, capsys, wheel, damage):
    wheel("0.30.13")
    if damage == "missing":
        path = str(tmp_path / "missing.json")
    elif damage == "directory":
        path = str(tmp_path)
    else:
        path = str(tmp_path / "bad.json")
        Path(path).write_text("{not json", encoding="utf-8")
    with pytest.raises(ep.EnvironmentProvenanceError):
        ce.check_engine_files([path])
    code = main(["env-provenance", "check-engine", path, "--format", "json"])
    captured = capsys.readouterr()
    assert code == 1
    assert not captured.out
    assert json.loads(captured.err)["error"]["command"] == "env-provenance check-engine"
