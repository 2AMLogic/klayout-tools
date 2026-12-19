"""Issue #9670: a ``klt extract --engine klayout-runset`` report names one
KLayout -- the standalone application that ran the runset.

The extract twin of ``tests/test_lvs_runset_binary_version.py``; the rule is
the one ``klt drc --engine klayout`` follows (issue #5660):
``provenance.klayout_version`` is the binary's own ``-v`` and the pip wheel
moves to the additive ``provenance.klayout_module_version``. Split from
``tests/test_extract_runset.py`` for the per-file size ratchet; shares its
fixtures. (Runset extract reports have no ``deck`` to replay, so ``--rerun``
does not apply to them -- only the engine classification does.)
"""

from __future__ import annotations

import json
import subprocess

import test_extract_runset as base
from klayout_tools import _provenance, build_identity
from klayout_tools.env_provenance_check_engine import check_engine_files
from test_extract_runset import _run

fake_klayout = base.fake_klayout  # pytest collects the fixture by module-level name

APP = "0.30.12"  # what the fake binary's ``-v`` reports
WHEEL = "0.30.99"  # a pip wheel that disagrees with it


def test_one_klayout_version_across_the_report(tmp_path, fake_klayout, monkeypatch):
    monkeypatch.setattr(_provenance, "klayout_version", lambda: WHEEL)
    report = _run(tmp_path)

    provenance = report["provenance"]
    assert (
        provenance["klayout_version"]
        == provenance["runset"]["klayout_application_version"]
    )
    assert provenance["klayout_version"] == APP
    assert provenance["klayout_module_version"] == WHEEL


def test_probe_failure_records_null_and_keeps_the_wheel(
    tmp_path, fake_klayout, monkeypatch
):
    """Matches ``klt drc --engine klayout``: an unresolvable binary version is
    ``null`` -- never the wheel passed off as the engine -- and the run still
    completes."""
    monkeypatch.setattr(_provenance, "klayout_version", lambda: WHEEL)
    inner = subprocess.run

    def failing_probe(cmd, *a, **kw):
        if isinstance(cmd, list) and cmd[1:] == ["-v"]:
            return subprocess.CompletedProcess(cmd, 1, "", "no version")
        return inner(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", failing_probe)
    report = _run(tmp_path)

    provenance = report["provenance"]
    assert report["status"] == "extracted"
    assert provenance["klayout_version"] is None
    assert provenance["runset"]["klayout_application_version"] is None
    assert provenance["klayout_module_version"] == WHEEL


def test_binary_is_probed_once_per_run(tmp_path, fake_klayout, monkeypatch):
    probes = []
    inner = subprocess.run

    def counting(cmd, *a, **kw):
        if isinstance(cmd, list) and cmd[1:] == ["-v"]:
            probes.append(cmd)
        return inner(cmd, *a, **kw)

    monkeypatch.setattr(subprocess, "run", counting)
    _run(tmp_path)
    assert len(probes) == 1


def test_check_engine_reads_the_runset_report_as_binary_backed(tmp_path, fake_klayout):
    report_path = tmp_path / "out.extract.json"
    report_path.write_text(json.dumps(_run(tmp_path)))

    entry = check_engine_files([str(report_path)])["files"][0]

    assert entry["engine"] == "binary"
    assert entry["recorded"] == APP
    assert entry["actual"] == APP
    assert entry["status"] == "match"
    assert entry["wheel"]["recorded"] == build_identity.klayout_version()
    assert entry["wheel"]["status"] == "match"
