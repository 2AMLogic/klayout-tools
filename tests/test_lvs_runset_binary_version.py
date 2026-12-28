"""Issue #9670: a ``klt lvs --engine klayout-runset`` report names one KLayout.

The runset runs under the standalone application, not the pip wheel. Before
this issue ``provenance.klayout_version`` recorded the *wheel* while
``provenance.runset.klayout_application_version`` and
``environment.engine_version`` recorded the *binary*, so a single report could
say 0.30.14 and 0.30.12 at once. The runset path now follows the rule
``klt drc --engine klayout`` has followed since issue #5660: ``klayout_version``
is the binary's own ``-v`` and the wheel moves to the additive
``klayout_module_version`` (``tests/test_drc_klayout_binary.py`` is the model).

Also pins the three consumers a redefined ``klayout_version`` could break:
``--check``'s version advisory, ``--rerun``'s drift diff, and ``klt
env-provenance check-engine``'s engine classification.
"""

from __future__ import annotations

import json
import subprocess

import pytest

import lvs_tmp_repo
from klayout_tools import _provenance, build_identity
from klayout_tools.env_provenance_check_engine import check_engine_files
from klayout_tools.lvs import check_lvs_report, rerun_lvs_report, run_lvs
from test_lvs_klayout_runset import (  # noqa: F401  (fixture used via pytestmark)
    _request,
    fake_klayout,
)

tmp_path = lvs_tmp_repo.tmp_path  # #5666: the runset layout echo is repo-relative

pytestmark = pytest.mark.usefixtures("fake_klayout")

APP = "0.30.12"  # what the fake binary's ``-v`` reports
WHEEL = "0.30.99"  # a pip wheel that disagrees with it


def _wheel(monkeypatch, version=WHEEL):
    monkeypatch.setattr(_provenance, "klayout_version", lambda: version)


def _probe(monkeypatch, *, version=None, fail=False):
    """Re-route the fake binary's ``-v`` probe: report ``version``, or exit
    non-zero when ``fail`` (the soft-failure path of ``klayout_app_version``).
    Every other call still reaches the fake runset."""
    inner = subprocess.run

    def run(cmd, *a, **kw):
        if isinstance(cmd, list) and cmd[1:] == ["-v"]:
            if fail:
                return subprocess.CompletedProcess(cmd, 1, "", "no version")
            return subprocess.CompletedProcess(cmd, 0, f"KLayout {version}\n", "")
        return inner(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", run)


def _commit(tmp_path, report, name="report.json"):
    path = tmp_path / name
    path.write_text(json.dumps(report))
    return str(path)


def test_one_klayout_version_across_the_report(tmp_path, monkeypatch):
    _wheel(monkeypatch)
    report = run_lvs(_request(tmp_path, 1))

    provenance = report["provenance"]
    assert report["status"] == "match"
    assert (
        provenance["klayout_version"]
        == provenance["runset"]["klayout_application_version"]
        == report["environment"]["engine_version"]
        == APP
    )
    # The wheel is kept, on its own axis, never in ``klayout_version``.
    assert provenance["klayout_module_version"] == WHEEL


def test_probe_failure_records_null_and_keeps_the_wheel(tmp_path, monkeypatch):
    """Matches ``klt drc --engine klayout``: an unresolvable binary version is
    ``null`` (never the wheel passed off as the engine), and the run still
    completes."""
    _wheel(monkeypatch)
    _probe(monkeypatch, fail=True)
    report = run_lvs(_request(tmp_path, 1))

    provenance = report["provenance"]
    assert report["status"] == "match"
    assert provenance["klayout_version"] is None
    assert provenance["runset"]["klayout_application_version"] is None
    assert report["environment"]["engine_version"] is None
    assert provenance["klayout_module_version"] == WHEEL


def test_binary_is_probed_once_per_run(tmp_path, monkeypatch):
    """The application version is computed once and reused by the provenance
    block, the runset block and the environment block."""
    probes = []
    inner = subprocess.run

    def counting(cmd, *a, **kw):
        if isinstance(cmd, list) and cmd[1:] == ["-v"]:
            probes.append(cmd)
        return inner(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", counting)
    run_lvs(_request(tmp_path, 1))
    assert len(probes) == 1


def test_check_advisory_does_not_compare_the_binary_to_the_wheel(tmp_path, monkeypatch):
    """``--check`` advises when the *wheel* moved. A binary-backed report's
    ``klayout_version`` is not the wheel, so it must not be compared with it
    (that would advise on every run where the two legitimately differ)."""
    _probe(monkeypatch, version="0.0.1")  # differs from any real wheel
    path = _commit(tmp_path, run_lvs(_request(tmp_path, 1)))

    result = check_lvs_report(path)

    assert result["status"] == "match"
    assert result["advisories"] == []


def test_check_advisory_still_flags_a_moved_wheel(tmp_path, monkeypatch):
    report = run_lvs(_request(tmp_path, 1))
    report["provenance"]["klayout_module_version"] = "0.0.1-forged"
    path = _commit(tmp_path, report)

    advisories = {a["field"]: a for a in check_lvs_report(path)["advisories"]}

    assert advisories.keys() == {"provenance.klayout_module_version"}
    assert advisories["provenance.klayout_module_version"]["report"] == "0.0.1-forged"
    assert (
        advisories["provenance.klayout_module_version"]["current"]
        == build_identity.klayout_version()
    )


def test_rerun_of_a_report_committed_before_the_module_version(tmp_path, monkeypatch):
    """A runset report written before #9670 carries the wheel in
    ``klayout_version`` and no ``klayout_module_version``; replaying it must
    not report drift on a field it never carried."""
    _wheel(monkeypatch)
    report = run_lvs(_request(tmp_path, 1))
    report["provenance"].pop("klayout_module_version", None)
    report["provenance"]["klayout_version"] = WHEEL  # the pre-#9670 meaning

    result = rerun_lvs_report(_commit(tmp_path, report))

    assert result["status"] == "match", result["drift"]


def test_rerun_ignores_a_different_wheel_on_the_verifying_host(tmp_path, monkeypatch):
    """The wheel axis is volatile like its sibling, as it is for DRC: another
    host's pip wheel is not a change in what was compared."""
    _wheel(monkeypatch)
    report = run_lvs(_request(tmp_path, 1))
    report["provenance"]["klayout_module_version"] = "0.30.1"

    result = rerun_lvs_report(_commit(tmp_path, report))

    assert result["status"] == "match", result["drift"]


def test_check_engine_reads_the_runset_report_as_binary_backed(tmp_path, monkeypatch):
    """``klt env-provenance check-engine`` keys the classification off
    ``klayout_module_version``: a runset report now carries it, so its
    ``klayout_version`` is compared with the application, its wheel with the
    wheel."""
    path = _commit(tmp_path, run_lvs(_request(tmp_path, 1)))

    entry = check_engine_files([path])["files"][0]

    assert entry["engine"] == "binary"
    assert entry["recorded"] == APP
    assert entry["actual"] == APP
    assert entry["status"] == "match"
    assert entry["wheel"]["recorded"] == build_identity.klayout_version()
    assert entry["wheel"]["status"] == "match"


def test_check_engine_still_reads_an_older_runset_report_as_wheel(
    tmp_path, monkeypatch
):
    """A report committed before #9670 recorded the wheel: it is compared with
    the wheel, exactly as before."""
    report = run_lvs(_request(tmp_path, 1))
    report["provenance"].pop("klayout_module_version", None)
    report["provenance"]["klayout_version"] = build_identity.klayout_version()

    entry = check_engine_files([_commit(tmp_path, report)])["files"][0]

    assert entry["engine"] == "wheel"
    assert entry["status"] == "match"
