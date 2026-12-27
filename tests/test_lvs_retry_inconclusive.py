"""A neutral-name retry in ``run_lvs`` that reaches no verdict (issue #10604).

The report is then the first compare's ``mismatch``, which the numbering of
the nets alone may have caused, so ``mismatches[]`` has to say so.
"""

from __future__ import annotations

import json
import multiprocessing
import os
import signal
import time
from pathlib import Path

import pytest

import test_lvs_anonymous_net_retry as retry
import test_lvs_repeated_label as repeated
from klayout_tools import lvs, lvs_anonymous_nets, lvs_timeout
from klayout_tools.lvs_base import LvsError

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.mark.skipif(not Path("/proc/self/fd").is_dir(), reason="counts open Linux fds")
@pytest.mark.parametrize("failure", ["pipe", "supervisor fork", "worker fork"])
def test_retry_start_failure_preserves_findings_and_closes_fds(
    failure, tmp_path, monkeypatch
):
    netlists = retry._flat(retry._LAYOUT_NUMBERS), retry._flat(retry._REFERENCE_NUMBERS)
    first = retry._without_retry(monkeypatch, tmp_path, *netlists)

    def unavailable(*args):
        raise OSError("compare startup unavailable")

    if failure == "pipe":
        monkeypatch.setattr(multiprocessing.get_context("fork"), "Pipe", unavailable)
    else:
        caller_pid = os.getpid()
        fork = os.fork

        def fail_selected_fork():
            if failure == "worker fork" and os.getpid() == caller_pid:
                return fork()
            unavailable()

        monkeypatch.setattr(os, "fork", fail_selected_fork)
    before = len(os.listdir("/proc/self/fd"))
    report = retry._report(tmp_path, *netlists)
    assert len(os.listdir("/proc/self/fd")) == before
    assert report["status"] == "mismatch"
    (entry,) = retry._entries(report, retry._INCONCLUSIVE)
    assert entry["severity"] == "warning"
    assert entry["details"] == {"reason": "compare_failed"}
    assert "compare startup unavailable" in entry["description"]
    assert [m for m in report["mismatches"] if m != entry] == first["mismatches"]
    assert report["error_count"] == first["error_count"]


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
)
def test_callers_deadline_during_retry_startup_propagates(tmp_path, monkeypatch):
    def cancel(*args):
        raise TimeoutError("outer job deadline")

    monkeypatch.setattr(os, "fork", cancel)
    with pytest.raises(TimeoutError, match="outer job deadline"):
        retry._report(
            tmp_path,
            retry._flat(retry._LAYOUT_NUMBERS),
            retry._flat(retry._REFERENCE_NUMBERS),
        )


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
)
def test_callers_deadline_during_optional_retry_propagates_and_reaps_children(
    tmp_path, monkeypatch
):
    ctx = multiprocessing.get_context("fork")
    pids = ctx.Array("i", 2, lock=False)
    waiting = ctx.Event()
    caller_pid = os.getpid()
    wait_for_result = lvs_timeout._wait_for_result
    run_with_deadline = lvs_timeout.run_with_deadline

    def wait(*args):
        waiting.set()
        return wait_for_result(*args)

    def timed_retry(run, timeout_s, context):
        def compare():
            pids[:] = [os.getppid(), os.getpid()]
            assert waiting.wait(5)
            os.kill(caller_pid, signal.SIGALRM)
            time.sleep(30)
            return run()

        run_with_deadline(compare, timeout_s, context)

    def cancel(signum, frame):
        raise TimeoutError("outer job deadline")

    monkeypatch.setattr(lvs_timeout, "_wait_for_result", wait)
    monkeypatch.setattr(lvs_timeout, "run_with_deadline", timed_retry)
    previous = signal.signal(signal.SIGALRM, cancel)
    try:
        with pytest.raises(TimeoutError, match="outer job deadline"):
            retry._report(
                tmp_path,
                retry._flat(retry._LAYOUT_NUMBERS),
                retry._flat(retry._REFERENCE_NUMBERS),
            )
    finally:
        signal.signal(signal.SIGALRM, previous)
    for pid in pids:
        assert pid > 0
        with pytest.raises(ProcessLookupError):
            os.kill(pid, 0)


def test_retry_that_fails_inside_klayout_keeps_the_first_result(
    tmp_path, monkeypatch, capsys
):
    real = lvs._guarded_compare
    calls: list[None] = []

    def fails_second(*args, **kwargs):
        calls.append(None)
        if len(calls) == 2:
            raise LvsError("internal comparer error")
        return real(*args, **kwargs)

    monkeypatch.setattr(lvs, "_guarded_compare", fails_second)

    report = retry._report(
        tmp_path,
        retry._flat(retry._LAYOUT_NUMBERS),
        retry._flat(retry._REFERENCE_NUMBERS),
    )

    assert len(calls) == 2
    assert report["status"] == "mismatch"
    assert report["error_count"] >= 1
    assert "__RLF_" not in json.dumps(report)
    assert "internal comparer error" in capsys.readouterr().err
    (entry,) = retry._entries(report, retry._INCONCLUSIVE)
    assert entry["severity"] == "warning"
    assert entry["details"] == {"reason": "compare_failed"}
    assert "internal comparer error" in entry["description"]
    # More time would not have helped.
    assert "compare_timeout_s" not in entry["description"]


def test_report_says_when_the_retry_ran_out_of_time(tmp_path, monkeypatch, capsys):
    """These two netlists are the same circuit: without the entry the JSON
    could not be told from a real mismatch. Neither the limit nor the time
    spent is in it, so a rerun on another machine shows no drift."""
    netlists = retry._flat(retry._LAYOUT_NUMBERS), retry._flat(retry._REFERENCE_NUMBERS)
    monkeypatch.setattr(lvs_anonymous_nets, "RETRY_LIMIT_FACTOR", 0.0)
    reports = []
    for floor in (0.0, 1e-9):
        monkeypatch.setattr(lvs_anonymous_nets, "RETRY_LIMIT_FLOOR_S", floor)
        reports.append(retry._report(tmp_path, *netlists))
        assert "reached no verdict" in capsys.readouterr().err
    report, rerun = reports

    assert report["status"] == "mismatch"
    (entry,) = retry._entries(report, retry._INCONCLUSIVE)
    assert entry["severity"] == "warning"
    assert entry["side"] == "both"
    assert entry["details"] == {"reason": "time_limit"}
    assert "numbering" in entry["description"]
    assert "options.compare_timeout_s" in entry["description"]
    assert report["mismatches"] == rerun["mismatches"]

    first = retry._without_retry(monkeypatch, tmp_path, *netlists)
    assert [m for m in report["mismatches"] if m != entry] == first["mismatches"]
    assert report["error_count"] == first["error_count"]


def test_report_says_when_no_limit_can_be_enforced(tmp_path, monkeypatch):
    def no_fork(method=None):
        raise ValueError(f"cannot find context for {method!r}")

    monkeypatch.setattr(multiprocessing, "get_context", no_fork)

    report = retry._report(
        tmp_path,
        retry._flat(retry._LAYOUT_NUMBERS),
        retry._flat(retry._REFERENCE_NUMBERS),
    )

    assert report["status"] == "mismatch"
    (entry,) = retry._entries(report, retry._INCONCLUSIVE)
    assert entry["details"] == {"reason": "compare_failed"}
    assert "'fork' start method" in entry["description"]


@pytest.mark.skipif(
    "fork" not in multiprocessing.get_all_start_methods(), reason="needs fork"
)
@pytest.mark.parametrize("wrong_width", [False, True])
def test_mixed_retry_in_a_daemonic_pool_worker(tmp_path, wrong_width):
    layout = repeated._REPEATED_LABEL_LAYOUT_SPICE.replace("VSS VSS", r"VSS \$1")
    reference = repeated._REPEATED_LABEL_REFERENCE_SPICE.replace("VSS VSS", r"VSS \$1")
    if wrong_width:
        reference = reference.replace("W=1U", "W=2U", 1)
    with multiprocessing.get_context("fork").Pool(1) as pool:
        report = pool.apply(
            repeated._repeated_label_report,
            (tmp_path, layout, reference),
            {"anchor_top_level_pins": False},
        )

    assert not retry._entries(report, retry._DISCLOSURE)
    if wrong_width:
        assert report["status"] == "mismatch"
        (entry,) = retry._entries(report, retry._INCONCLUSIVE)
        assert "daemonic" in entry["description"]
    else:
        assert report["status"] == "match"
        assert report["error_count"] == 0
        assert not retry._entries(report, retry._INCONCLUSIVE)
        (entry,) = retry._entries(report, "topology.top_level_pins_anchored")
        assert entry["details"]["repeated_label_pin_families"] == ["DOUT", "PAD"]


def test_retry_that_also_mismatches_adds_no_entry(tmp_path):
    report = retry._report(
        tmp_path,
        retry._flat(retry._LAYOUT_NUMBERS),
        retry._flat(retry._REFERENCE_NUMBERS).replace("W=1U", "W=2U", 1),
    )

    assert report["status"] == "mismatch"
    assert not retry._entries(report, retry._INCONCLUSIVE)
