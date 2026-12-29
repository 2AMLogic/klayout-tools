"""`klt sim`'s `environment.ngspice_init` init-file provenance (issue #5648)."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from klayout_tools import sim
from test_sim import (
    _stub_subprocess_run,
    _write_body,
    _write_request,
)

# Issue #5648: `environment.ngspice_init` records the init file ngspice read.


def _init_report(tmp_path, monkeypatch, *, home_init=None, options=None, **kw):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    if home_init is not None:
        (home / ".spiceinit").write_text(home_init)
    monkeypatch.setenv("HOME", str(home))
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "options": options or {},
        },
    )
    _stub_subprocess_run(monkeypatch)
    return sim.run_sim(str(request), **kw)


def _sha(text):
    return "sha256:" + hashlib.sha256(text.encode()).hexdigest()


def test_ngspice_init_env_request_source(tmp_path, monkeypatch):
    report = _init_report(
        tmp_path, monkeypatch, options={"ngspice_init": ["set wnflag=1"]}
    )
    assert report["environment"]["ngspice_init"] == {
        "source": "request",
        "lines": ["set wnflag=1"],
        "sha256": _sha("set wnflag=1\n"),
    }


def test_ngspice_init_env_thread_pin_source(tmp_path, monkeypatch):
    report = _init_report(tmp_path, monkeypatch, options={"threads_per_worker": 2})
    assert report["environment"]["ngspice_init"] == {
        "source": "thread_pin",
        "lines": ["set num_threads=2"],
        "sha256": _sha("set num_threads=2\n"),
    }


def test_ngspice_init_env_home_source_and_inherited_warning(
    tmp_path, monkeypatch, capsys
):
    report = _init_report(tmp_path, monkeypatch, home_init="set wnflag=1\n")
    block = report["environment"]["ngspice_init"]
    assert block == {
        "source": "home",
        "lines": None,
        "sha256": _sha("set wnflag=1\n"),
    }
    err = capsys.readouterr().err
    assert err.count("klt: warning:") == 1
    assert "options.ngspice_init" in err and ".spiceinit" in err
    assert str(tmp_path) not in json.dumps(block)


def test_ngspice_init_env_none_source_and_no_warning(tmp_path, monkeypatch, capsys):
    report = _init_report(tmp_path, monkeypatch)
    assert report["environment"]["ngspice_init"] == {
        "source": "none",
        "lines": None,
        "sha256": None,
    }
    assert "klt: warning:" not in capsys.readouterr().err


def test_ngspice_init_env_empty_home_file_is_home(tmp_path, monkeypatch):
    report = _init_report(tmp_path, monkeypatch, home_init="")
    assert report["environment"]["ngspice_init"]["source"] == "home"
    assert report["environment"]["ngspice_init"]["sha256"] == _sha("")


def test_ngspice_init_env_differs_between_home_files(tmp_path, monkeypatch):
    one = _init_report(tmp_path, monkeypatch, home_init="set wnflag=1\n")
    two = _init_report(tmp_path, monkeypatch, home_init="set wnflag=0\n")
    assert (
        one["environment"]["ngspice_init"]["sha256"]
        != two["environment"]["ngspice_init"]["sha256"]
    )


def test_ngspice_init_suppressed_home_warning(tmp_path, monkeypatch, capsys):
    report = _init_report(
        tmp_path,
        monkeypatch,
        home_init="set wnflag=1\n",
        options={"threads_per_worker": 1},
    )
    assert report["environment"]["ngspice_init"]["source"] == "thread_pin"
    err = capsys.readouterr().err
    assert err.count("klt: warning:") == 1
    assert "replaces" in err


@pytest.mark.parametrize(
    "load", ["missing", "unavailable", "at_capacity", "unknown_cpus"]
)
def test_lone_corner_keeps_ambient_without_evidence_of_overload(
    tmp_path, monkeypatch, load
):
    def loadavg():
        if load == "unavailable":
            raise OSError("load unavailable")
        return (4.0, 8.0, 8.0)

    monkeypatch.setattr(os, "getloadavg", loadavg)
    if load == "missing":
        monkeypatch.delattr(os, "getloadavg")
    monkeypatch.setattr(os, "cpu_count", lambda: None if load == "unknown_cpus" else 4)
    report = _init_report(tmp_path, monkeypatch, home_init="set wnflag=1\n")
    assert "threads_per_worker" not in report["environment"]
    assert report["environment"]["ngspice_init"]["source"] == "home"


@pytest.mark.parametrize("backend", ["local", "local-parallel"])
def test_busy_host_pins_lone_corner_and_probe(tmp_path, monkeypatch, capsys, backend):
    monkeypatch.setattr(os, "cpu_count", lambda: 4)
    monkeypatch.setattr(os, "getloadavg", lambda: (4.1, 2.0, 1.0))
    monkeypatch.setenv("OMP_NUM_THREADS", "8")
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / ".spiceinit").write_text("set wnflag=1\n")
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "backend": backend,
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "options": {"fail_fast_probe": True},
        },
    )
    _stub_subprocess_run(monkeypatch)
    stub = sim.subprocess.run
    launches = []

    def capture(cmd, **kwargs):
        if "-b" in cmd:
            init = Path(kwargs["cwd"], ".spiceinit")
            env = kwargs.get("env") or os.environ
            launches.append(
                (init.read_text() if init.exists() else None, env["OMP_NUM_THREADS"])
            )
        return stub(cmd, **kwargs)

    monkeypatch.setattr(sim.subprocess, "run", capture)
    report = sim.run_sim(str(request))

    assert launches == [("set num_threads=1\n", "1")] * 2
    assert report["environment"]["threads_per_worker"] == 1
    assert report["environment"]["ngspice_init"]["source"] == "thread_pin"
    assert (
        "replaces (does not merge with) the ambient init file ~/.spiceinit"
        in capsys.readouterr().err
    )


def test_ngspice_init_env_null_for_xyce_and_runner_offhost():
    from klayout_tools import sim_spiceinit

    assert sim_spiceinit.effective_init((), (), engine="xyce", offhost=False) is None
    assert sim_spiceinit.effective_init(
        ("a",), ("a",), engine="ngspice", offhost=True
    ) == {"source": "runner", "lines": None, "sha256": None}


# Issue #8975: the two warnings name the ambient init file as `~/.spiceinit`,
# never as the expanded `$HOME` -- stderr is saved beside a run's report.


def _home_with_init(monkeypatch, tmp_path):
    home = tmp_path / "fakehome-xyz"
    home.mkdir()
    (home / ".spiceinit").write_text("set wnflag=1\n")
    monkeypatch.setenv("HOME", str(home))
    return home


def test_warning_for_inherited_init_shows_the_home_as_tilde(tmp_path, monkeypatch):
    from klayout_tools import sim_spiceinit

    home = _home_with_init(monkeypatch, tmp_path)
    message = sim_spiceinit.warning_for(
        {"source": "home", "lines": None, "sha256": "sha256:00"}
    )

    assert message is not None
    assert "this run reads the ambient init file ~/.spiceinit " in message
    assert str(home) not in message


@pytest.mark.parametrize("source", ["request", "thread_pin"])
@pytest.mark.parametrize("home_init", ["set wnflag=1\n", ""])
def test_warning_for_written_init_shows_the_home_as_tilde(
    tmp_path, monkeypatch, source, home_init
):
    """Both sources that make klt write its own file get the ``replaces``
    warning; an empty home file counts as present, as it does for ngspice."""
    from klayout_tools import sim_spiceinit

    home = _home_with_init(monkeypatch, tmp_path)
    (home / ".spiceinit").write_text(home_init)
    message = sim_spiceinit.warning_for(
        {"source": source, "lines": ["set num_threads=1"], "sha256": "sha256:00"}
    )

    assert message is not None
    assert (
        "replaces (does not merge with) the ambient init file ~/.spiceinit;" in message
    )
    assert str(home) not in message


def test_warning_for_written_init_without_a_home_file_is_silent(tmp_path, monkeypatch):
    from klayout_tools import sim_spiceinit

    monkeypatch.setenv("HOME", str(tmp_path / "fakehome-xyz"))

    assert (
        sim_spiceinit.warning_for(
            {"source": "request", "lines": ["set wnflag=1"], "sha256": "sha256:00"}
        )
        is None
    )


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({}, "this run reads the ambient init file ~/.spiceinit "),
        (
            {"threads_per_worker": 1},
            "replaces (does not merge with) the ambient init file ~/.spiceinit;",
        ),
        (
            {"ngspice_init": ["set ngbehavior=hsa"]},
            "replaces (does not merge with) the ambient init file ~/.spiceinit;",
        ),
    ],
    ids=["inherited", "thread_pin", "request"],
)
def test_ngspice_init_warnings_never_print_the_expanded_home(
    tmp_path, monkeypatch, capsys, options, expected
):
    report = _init_report(
        tmp_path, monkeypatch, home_init="set wnflag=1\n", options=options
    )

    assert report["environment"]["ngspice_init"]["source"] != "none"
    err = capsys.readouterr().err
    assert err.count("klt: warning:") == 1
    assert expected in err
    assert str(tmp_path / "home") not in err


# Issue #6047: the fail-fast probe reads the same init file as the corners.


@pytest.mark.parametrize(
    ("backend", "corners", "options", "expected"),
    [
        # Explicit pin, `ngspice_init` undeclared (issue #6047's repro).
        ("local", {}, {"threads_per_worker": 1}, "set num_threads=1\n"),
        # Implicit pin: local-parallel, >1 worker and >1 unit.
        (
            "local-parallel",
            {"temperature_c": [10, 20]},
            {"max_workers": 2},
            "set num_threads=1\n",
        ),
        # Pin resolves to None: no probe-dir file, behaviour unchanged.
        ("local", {}, {}, None),
        # User lines follow the pin, including repeated overrides and UTF-8.
        (
            "local",
            {},
            {
                "threads_per_worker": 1,
                "ngspice_init": ["* café", "set num_threads=2", "set num_threads=2"],
            },
            "set num_threads=1\n* café\nset num_threads=2\nset num_threads=2\n",
        ),
    ],
)
def test_fail_fast_probe_spiceinit_matches_corner_pin(
    tmp_path, monkeypatch, backend, corners, options, expected
):
    """The probe and the corners it screens read one effective `.spiceinit`
    (issue #6047): a run-dir file replaces `$HOME`'s, so an unpinned probe
    would otherwise read the ambient home file the pinned corners do not."""
    _write_body(tmp_path)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "backend": backend,
            "corners": corners,
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "options": {"keep_artifacts": True, "fail_fast_probe": True, **options},
        },
    )
    _stub_subprocess_run(monkeypatch)

    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "artifacts"))

    probe_dirs = sorted(Path(tmp_path, "artifacts").glob("*__probe"))
    assert len(probe_dirs) == 1
    probe_init = probe_dirs[0] / ".spiceinit"
    corner_dir = Path(os.path.dirname(report["corners"][0]["artifacts"]["log"]))
    corner_init = corner_dir / ".spiceinit"
    if expected is None:
        assert not probe_init.exists()
        assert not corner_init.exists()
    else:
        corner_bytes = corner_init.read_bytes()
        assert corner_bytes == expected.encode("utf-8")
        assert probe_init.read_bytes() == corner_bytes
        assert report["environment"]["ngspice_init"]["sha256"] == (
            "sha256:" + hashlib.sha256(corner_bytes).hexdigest()
        )


@pytest.mark.parametrize(
    ("log", "lines", "expect_hint"),
    [
        ("Error: could not find a valid modelname\n", [], True),
        (
            "Error on line 4 or its substitute:\n  could not find a valid modelname\n",
            [],
            True,
        ),
        ("Error on line 4: unknown parameter\n", [], False),
        ("Error: could not find a valid modelname\n", ["set ngbehavior=hsa"], False),
    ],
)
def test_local_model_selection_init_hint(
    tmp_path, monkeypatch, log, lines, expect_hint
):
    _write_body(tmp_path)
    _stub_subprocess_run(monkeypatch, log_text=log)
    request = _write_request(
        tmp_path,
        {
            "netlist": "body.spice",
            "analysis": {"kind": "tran", "args": "1n 1u"},
            "measurements": [
                {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=1u"}
            ],
            "options": {"ngspice_init": lines},
        },
    )
    report = sim.run_sim(str(request))
    assert report["status"] == "error"
    hints = [
        d
        for d in report.get("diagnostics", [])
        if d["code"] == "ngspice_model_selection_init_hint"
    ]
    assert len(hints) == int(expect_hint)
    if hints:
        assert hints[0]["severity"] == "warning"
        assert "options.ngspice_init" in hints[0]["message"]
        assert "set ngbehavior=hsa" in hints[0]["message"]


def test_xyce_and_successful_corners_have_no_model_selection_hint():
    from klayout_tools.sim_spiceinit import report_init_diagnostic

    corner = {"status": "error", "diagnostics": [{"code": "model_bin_range"}]}
    assert report_init_diagnostic("local", "xyce", (), None, [corner]) is None
    assert (
        report_init_diagnostic(
            "batch", "ngspice", (), None, [{**corner, "status": "pass"}]
        )
        is None
    )
