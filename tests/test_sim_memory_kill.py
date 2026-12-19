"""Memory-kill classification for the ``engine_killed`` diagnostic (issue
#8357).

Every cgroup counter and ``/proc/meminfo`` here is synthetic, written under
``tmp_path``; no test depends on this host's cgroup layout or memory, and no
engine runs (``subprocess.run`` is a fake shaped like ``test_sim.py``'s).
"""

from __future__ import annotations

import subprocess

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import sim
from klayout_tools import sim_memory_cap as mc
from klayout_tools import sim_memory_kill as mk
from test_sim import (
    _STUB_VERSION_BANNER,
    _stub_subprocess_run,
    _write_body,
    _write_request,
)

GIB = 1024**3
#: The issue's fixture host.
HOST = 32 * GIB
#: One declared worker larger than that host, in the option's MiB unit.
OVERSIZED_MB = 40 * 1024
#: The reporter's measured per-unit peak, 4.84 GB, in MiB.
PER_WORKER_MB = 4.84e9 / mc.MB

KERNEL = "kernel_oom_counter"
DECLARED = "declared_footprint_exceeds_host"

#: Today's ``engine_killed`` message, which the generic case keeps verbatim.
TODAY = (
    "ngspice was killed by SIGKILL (not by the harness timeout) -- e.g. the "
    "OOM killer, a host reaper, or a reclaimed worker"
)
POOL_1 = "; pool width 1, host memory 32.0 GiB available of 32.0 GiB"


# -- fakes ------------------------------------------------------------------- #


def _events(oom_kill: int) -> str:
    """A cgroup v2 ``memory.events`` (kernel field order and spelling)."""
    return (
        "low 0\nhigh 0\nmax 0\noom 0\n"
        f"oom_kill {oom_kill}\noom_group_kill 0\nsock_throttled 0\n"
    )


def _cgroup(tmp_path, *, own="/app/job", events=None):
    """A fake cgroup v2 tree: ``/proc/self/cgroup`` names ``own`` and
    ``events`` maps a cgroup path to its ``memory.events`` text. Returns the
    keyword arguments ``read_oom_counter`` takes."""
    mount = tmp_path / "cgroup"
    proc = tmp_path / "self-cgroup"
    proc.write_text(f"0::{own}\n")
    for path, text in (events or {}).items():
        target = mount / path.lstrip("/") / mk.V2_EVENTS_NAME
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text)
    return {
        "cgroup_proc": str(proc),
        "mount": str(mount),
        "v1_path": str(tmp_path / "v1"),
    }


def _context(
    *, workers=1, mem_per_worker_mb=None, available=HOST, total=HOST
) -> mk.Context:
    return mk.Context(
        workers=workers,
        mem_per_worker_mb=mem_per_worker_mb,
        mem_available_bytes=available,
        mem_total_bytes=total,
    )


def _meminfo(tmp_path, *, total=HOST, available=HOST) -> str:
    lines = [f"MemTotal:       {total // 1024} kB", "MemFree:         1024 kB"]
    if available is not None:
        lines.append(f"MemAvailable:   {available // 1024} kB")
    path = tmp_path / "meminfo"
    path.write_text("\n".join(lines) + "\n")
    return str(path)


def _install_cgroup(tmp_path, monkeypatch, *, oom_kill):
    """Point the module's cgroup paths at a fake tree whose own-cgroup
    ``memory.events`` reads ``oom_kill``; returns that file's path."""
    paths = _cgroup(tmp_path, events={"/app/job": _events(oom_kill)})
    monkeypatch.setattr(mk, "CGROUP_PROC_PATH", paths["cgroup_proc"])
    monkeypatch.setattr(mk, "CGROUP_MOUNT", paths["mount"])
    monkeypatch.setattr(mk, "V1_OOM_CONTROL_PATH", paths["v1_path"])
    return tmp_path / "cgroup" / "app" / "job" / mk.V2_EVENTS_NAME


def _request(tmp_path, *, backend="local", options=None) -> str:
    _write_body(tmp_path)
    request = {
        "netlist": "body.spice",
        "backend": backend,
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [
            {"name": "vout", "spice": ".meas tran vout FIND v(out) AT=1u"}
        ],
        "options": dict(options or {}),
    }
    return str(_write_request(tmp_path, request))


def _stub_killed_run(monkeypatch, *, returncode, events_path=None, counter=None):
    """Fake engine run that dies by a signal. With ``counter`` the fake
    cgroup file is rewritten to that ``oom_kill`` value while the engine
    "runs" -- the host's own record of the kill."""
    real_run = sim.subprocess.run

    def fake_run(cmd, capture_output, text, timeout, cwd=None, env=None, **kw):
        if "--version" in cmd:
            return fake_completed(_STUB_VERSION_BANNER)
        if "-o" not in cmd:
            kw.update(capture_output=capture_output, text=text, timeout=timeout)
            return real_run(cmd, cwd=cwd, env=env, **kw)
        if counter is not None:
            events_path.write_text(_events(counter))
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("")
        return fake_completed("** ngspice-99\n", returncode=returncode)

    monkeypatch.setattr(sim.subprocess, "run", fake_run)


def _killed(
    tmp_path,
    monkeypatch,
    *,
    returncode=-9,
    options=None,
    backend="local",
    oom_kill=0,
    counter=None,
):
    """``run_sim`` over one corner whose engine dies by ``returncode``
    (negative = signal) on a fake 32 GiB host."""
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    events = _install_cgroup(tmp_path, monkeypatch, oom_kill=oom_kill)
    request = _request(tmp_path, backend=backend, options=options)
    _stub_killed_run(
        monkeypatch, returncode=returncode, events_path=events, counter=counter
    )
    return sim.run_sim(request)


def _engine_killed(corner):
    (diagnostic,) = [d for d in corner["diagnostics"] if d["code"] == "engine_killed"]
    return diagnostic


# -- reading the counter ----------------------------------------------------- #


def test_reads_the_own_cgroup_counter(tmp_path):
    paths = _cgroup(tmp_path, events={"/app/job": _events(3)})
    counter = mk.read_oom_counter(**paths)
    assert counter is not None and counter.kills == 3
    assert counter.path.endswith("/app/job/" + mk.V2_EVENTS_NAME)


def test_leaf_without_a_file_falls_back_to_the_nearest_ancestor(tmp_path):
    """The mount root carries no ``memory.events`` on cgroup v2 hosts (the
    loom workers among them) and so may a leaf; an ancestor's count includes
    its descendants', so the nearest one that has the file is the counter --
    never the farther one's."""
    paths = _cgroup(tmp_path, events={"/app": _events(7), "/": _events(9)})
    assert mk.read_oom_counter(**paths) == (f"{tmp_path}/cgroup/app/memory.events", 7)


def test_root_cgroup_and_the_v1_fallback(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    paths = _cgroup(root, own="/", events={"/": _events(4)})
    assert mk.read_oom_counter(**paths) == (f"{root}/cgroup/memory.events", 4)
    v1 = tmp_path / "v1"
    v1.mkdir()
    paths = _cgroup(v1)  # no v2 file anywhere in this tree
    (tmp_path / "memory.oom_control").write_text(
        "oom_kill_disable 0\nunder_oom 0\noom_kill 5\n"
    )
    paths["v1_path"] = str(tmp_path / "memory.oom_control")
    assert mk.read_oom_counter(**paths) == (paths["v1_path"], 5)


def test_unreadable_or_malformed_counter_is_none(tmp_path):
    assert mk.read_oom_counter(**_cgroup(tmp_path)) is None
    paths = _cgroup(tmp_path, events={"/app/job": "oom_kill many\n"})
    assert mk.read_oom_counter(**paths) is None
    absent = str(tmp_path / "absent")
    assert mk.read_oom_counter(cgroup_proc=absent, mount=absent, v1_path=absent) is None


def test_unified_path_is_read_from_proc_self_cgroup(tmp_path):
    """Nearest first: the process's own cgroup, then each ancestor, then the
    mount root -- so the most specific readable file wins."""
    paths = _cgroup(tmp_path, own="/user.slice/user-1000.slice/session.scope")
    assert mk.v2_events_paths(paths["cgroup_proc"], paths["mount"]) == [
        f"{tmp_path}/cgroup/user.slice/user-1000.slice/session.scope/memory.events",
        f"{tmp_path}/cgroup/user.slice/user-1000.slice/memory.events",
        f"{tmp_path}/cgroup/user.slice/memory.events",
        f"{tmp_path}/cgroup/memory.events",
    ]


# -- classifying ------------------------------------------------------------- #


def test_rising_counter_is_reported():
    report = mk.classify("SIGKILL", before=0, after=1, context=_context())
    assert report is not None and report.basis == KERNEL
    assert report.field() == {
        "basis": KERNEL,
        "workers": 1,
        "host_memory_bytes": HOST,
        "oom_kill_delta": 1,
    }


def test_kernel_counter_outranks_the_inferred_footprint():
    context = _context(mem_per_worker_mb=OVERSIZED_MB)
    report = mk.classify("SIGKILL", before=2, after=5, context=context)
    assert report is not None and report.basis == KERNEL
    assert report.oom_kill_delta == 3
    assert report.field()["mem_per_worker_mb"] == OVERSIZED_MB


def test_flat_counter_and_an_oversized_declared_worker_is_inferred():
    context = _context(mem_per_worker_mb=OVERSIZED_MB)
    report = mk.classify("SIGKILL", before=0, after=0, context=context)
    assert report is not None and report.basis == DECLARED
    assert report.field() == {
        "basis": DECLARED,
        "workers": 1,
        "host_memory_bytes": HOST,
        "mem_per_worker_mb": OVERSIZED_MB,
    }
    assert "probable" in report.cause()


def test_flat_counter_without_the_option_is_generic():
    assert mk.classify("SIGKILL", before=0, after=0, context=_context()) is None


def test_capped_pool_does_not_reach_the_classifier():
    """8 x 4.84 GB on 32 GiB is what #8348 caps (to six workers), and six
    times 4.84 GB fits: no basis, as the issue's revision notes."""
    workers = mc.memory_worker_cap(PER_WORKER_MB, HOST)
    assert workers == 6
    context = _context(workers=workers, mem_per_worker_mb=PER_WORKER_MB)
    assert context.footprint_exceeds_host() is False
    assert mk.classify("SIGKILL", before=0, after=0, context=context) is None


def test_unreadable_counter_falls_through_to_the_footprint():
    context = _context(mem_per_worker_mb=OVERSIZED_MB)
    report = mk.classify("SIGKILL", before=None, after=1, context=context)
    assert report is not None and report.basis == DECLARED
    other = _context()
    assert mk.classify("SIGKILL", before=None, after=1, context=other) is None
    assert mk.classify("SIGKILL", before=1, after=None, context=other) is None


def test_counter_going_down_is_not_evidence():
    assert mk.classify("SIGKILL", before=3, after=0, context=_context()) is None


@pytest.mark.parametrize("signal", ["SIGSEGV", "SIGTERM", "SIGABRT", None])
def test_no_other_signal_is_a_memory_kill(signal):
    """A crash is a crash even when a sibling was OOM-killed meanwhile and
    the declared footprint does not fit."""
    context = _context(mem_per_worker_mb=OVERSIZED_MB)
    assert mk.classify(signal, before=0, after=1, context=context) is None


def test_no_context_is_generic():
    assert mk.classify("SIGKILL", before=0, after=1, context=None) is None


def test_unreadable_host_memory_cannot_infer_but_can_still_report():
    context = _context(mem_per_worker_mb=OVERSIZED_MB, available=None, total=None)
    assert context.host_memory_bytes is None
    assert context.footprint_exceeds_host() is False
    assert mk.classify("SIGKILL", before=0, after=0, context=context) is None
    report = mk.classify("SIGKILL", before=0, after=1, context=context)
    assert report is not None and report.field()["host_memory_bytes"] is None


def test_host_memory_prefers_available_and_falls_back_to_total():
    context = _context(available=30 * GIB, total=HOST)
    assert context.host_memory_bytes == 30 * GIB
    assert context.host_memory_label == "MemAvailable"
    context = _context(available=None)
    assert context.host_memory_bytes == HOST
    assert context.host_memory_label == "MemTotal"


# -- the message and the record ---------------------------------------------- #


def test_generic_message_is_todays_text_plus_pool_and_memory():
    context = _context(workers=6, available=30 * GIB)
    message = mk.diagnostic_message("ngspice", "SIGKILL", None, context)
    assert (
        message == TODAY + "; pool width 6, host memory 30.0 GiB available of 32.0 GiB"
    )


def test_message_without_a_context_is_byte_identical():
    assert mk.diagnostic_message("ngspice", "SIGKILL", None, None) == TODAY
    assert mk.pool_text(None) == ""
    assert mk.corner_field(None) == {}


def test_kernel_message_says_what_was_observed_and_its_limit():
    context = _context()
    report = mk.classify("SIGKILL", before=0, after=2, context=context)
    message = mk.diagnostic_message("ngspice", "SIGKILL", report, context)
    assert "reported memory kill" in message
    assert "oom_kill counter rose by 2 during the run" in message
    assert "an OOM kill occurred on this host/cgroup" in message
    assert "does not name this unit" in message
    assert "probable" not in message
    assert mk.GENERIC_CAUSE not in message
    assert message.endswith(POOL_1)


def test_inferred_message_is_labelled_probable_with_its_arithmetic():
    context = _context(available=30 * GIB, mem_per_worker_mb=OVERSIZED_MB)
    report = mk.classify("SIGKILL", before=0, after=0, context=context)
    message = mk.diagnostic_message("ngspice", "SIGKILL", report, context)
    assert "probable memory kill (inferred, no kernel evidence)" in message
    assert (
        "1 x 40960 MiB = 40.0 GiB, exceeds the host's 30.0 GiB (MemAvailable)"
        in message
    )
    assert "otherwise e.g. a host reaper or a reclaimed worker" in message
    assert "reported" not in message


def test_memory_text_degrades_with_partial_or_unreadable_meminfo():
    assert _context(available=None).memory_text() == "32.0 GiB total"
    assert _context(total=None).memory_text() == "32.0 GiB available"
    assert _context(available=None, total=None).memory_text() == "unknown"
    context = _context(workers=4, available=None, total=None)
    assert mk.pool_text(context) == "; pool width 4, host memory unknown"


def test_bind_context_reads_memory_once_and_echoes_the_option(tmp_path):
    path = _meminfo(tmp_path, available=30 * GIB)
    context = mk.bind_context(
        3, {"options": {"mem_per_worker_mb": 100}}, meminfo_path=path
    )
    assert context == _context(workers=3, mem_per_worker_mb=100, available=30 * GIB)
    bare = mk.bind_context(3, {}, meminfo_path=path)
    assert bare == _context(workers=3, available=30 * GIB)
    gone = mk.bind_context(3, {"options": {}}, meminfo_path=str(tmp_path / "no"))
    assert gone == _context(workers=3, available=None, total=None)


# -- wired into run_sim ------------------------------------------------------ #


def test_run_sim_reports_a_kernel_oom_kill(tmp_path, monkeypatch):
    report = _killed(tmp_path, monkeypatch, oom_kill=0, counter=1)
    (corner,) = report["corners"]
    assert corner["engine_killed_by_signal"] == "SIGKILL"
    assert corner["status"] == "error"
    assert corner["memory_kill"] == {
        "basis": KERNEL,
        "workers": 1,
        "host_memory_bytes": HOST,
        "oom_kill_delta": 1,
    }
    diagnostic = _engine_killed(corner)
    assert diagnostic["severity"] == "error"
    assert "reported memory kill" in diagnostic["message"]
    assert "rose by 1 during the run" in diagnostic["message"]
    assert POOL_1 in diagnostic["message"]
    assert mk.GENERIC_CAUSE not in diagnostic["message"]


def test_run_sim_infers_from_a_declared_footprint(tmp_path, monkeypatch):
    report = _killed(
        tmp_path,
        monkeypatch,
        options={"mem_per_worker_mb": OVERSIZED_MB},
        oom_kill=0,
        counter=0,
    )
    (corner,) = report["corners"]
    assert corner["memory_kill"] == {
        "basis": DECLARED,
        "workers": 1,
        "host_memory_bytes": HOST,
        "mem_per_worker_mb": OVERSIZED_MB,
    }
    message = _engine_killed(corner)["message"]
    assert "probable memory kill" in message
    assert "1 x 40960 MiB = 40.0 GiB" in message


def test_run_sim_generic_kill_keeps_todays_diagnostic(tmp_path, monkeypatch):
    """No basis: no ``memory_kill`` on the record, and the message is
    today's text plus the pool/memory clause, output tail still last."""
    report = _killed(tmp_path, monkeypatch, oom_kill=0, counter=0)
    (corner,) = report["corners"]
    assert "memory_kill" not in corner
    assert [d["code"] for d in corner["diagnostics"]] == ["engine_killed"]
    message = _engine_killed(corner)["message"]
    assert message.startswith(TODAY + POOL_1)
    assert message.endswith("; last output:\n** ngspice-99")


def test_run_sim_unreadable_counter_and_no_option_is_generic(tmp_path, monkeypatch):
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    absent = str(tmp_path / "absent")
    for name in ("CGROUP_PROC_PATH", "CGROUP_MOUNT", "V1_OOM_CONTROL_PATH"):
        monkeypatch.setattr(mk, name, absent)
    request = _request(tmp_path, options={"timeout_s": 5})
    _stub_killed_run(monkeypatch, returncode=-9)
    (corner,) = sim.run_sim(request)["corners"]
    assert "memory_kill" not in corner
    assert _engine_killed(corner)["message"].startswith(TODAY + POOL_1)


def test_run_sim_sigsegv_is_not_a_memory_kill(tmp_path, monkeypatch):
    """``engine_killed`` still names any signal the harness did not send
    (ngspice-47's heap corruption is a ``SIGSEGV``; that is #2848's
    contract); what it never does is call it a memory kill."""
    report = _killed(
        tmp_path,
        monkeypatch,
        returncode=-11,
        options={"mem_per_worker_mb": OVERSIZED_MB},
        oom_kill=0,
        counter=1,
    )
    (corner,) = report["corners"]
    assert corner["engine_killed_by_signal"] == "SIGSEGV"
    assert "memory_kill" not in corner
    diagnostic = _engine_killed(corner)
    assert "was killed by SIGSEGV" in diagnostic["message"]
    assert mk.GENERIC_CAUSE in diagnostic["message"]
    assert "memory kill" not in diagnostic["message"]


def test_run_sim_names_the_pool_width_of_a_parallel_run(tmp_path, monkeypatch):
    report = _killed(
        tmp_path,
        monkeypatch,
        backend="local-parallel",
        options={"max_workers": 2},
        oom_kill=0,
        counter=1,
    )
    assert report["environment"]["max_workers"] == 2
    (corner,) = report["corners"]
    assert corner["memory_kill"]["workers"] == 2
    assert "; pool width 2, " in _engine_killed(corner)["message"]


def test_timeout_and_launch_failure_carry_no_memory_kill(tmp_path, monkeypatch):
    monkeypatch.delenv(sim.MAX_WORKERS_ENV, raising=False)
    monkeypatch.setattr(mc, "MEMINFO_PATH", _meminfo(tmp_path))
    _install_cgroup(tmp_path, monkeypatch, oom_kill=0)
    request = _request(tmp_path, options={"timeout_s": 5})
    _stub_subprocess_run(
        monkeypatch,
        side_effect=subprocess.TimeoutExpired(cmd=["ngspice"], timeout=5),
    )
    (corner,) = sim.run_sim(request)["corners"]
    codes = [d["code"] for d in corner["diagnostics"]]
    assert "timeout" in codes and "engine_killed" not in codes
    assert "memory_kill" not in corner
    _stub_subprocess_run(monkeypatch, side_effect=FileNotFoundError("no ngspice"))
    (corner,) = sim.run_sim(request)["corners"]
    assert corner["engine_killed_by_signal"] is None
    assert "memory_kill" not in corner
