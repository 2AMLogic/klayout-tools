"""The opaque-cut planning deadline includes Python validation between runs."""

from pathlib import Path

import pytest

from klayout_tools import equiv, equiv_opaque
from test_equiv_opaque_cut import needs_yosys
from test_equiv_opaque_cut_multi import _BOTH, _TWO, _stage1_script, _two

#: A planning budget that only the fake clock exhausts: each planning yosys run
#: also gets what is left of it as a real wall-clock timeout (issue #11976).
_UNREACHED_TIMEOUT_S = 600


@needs_yosys
@pytest.mark.parametrize(
    ("hook", "after", "phase"),
    [
        ("_read_interface", 1, "validating 'u_mem_b' on gold"),
        ("verify_cut_ports", 4, "publishing the exported gate snapshot"),
        ("publish_cut_design", 4, "stage 1"),
    ],
    ids=["between-instances", "after-port-validation", "before-stage1"],
)
def test_python_validation_spends_the_planning_budget(
    tmp_path, monkeypatch, hook, after, phase
):
    now = 0.0
    calls = 0
    validate = getattr(equiv_opaque, hook)

    def slow_validation(*args):
        nonlocal now, calls
        result = validate(*args)
        calls += 1
        if calls == after:
            now += _UNREACHED_TIMEOUT_S + 1.0
        return result

    monkeypatch.setattr(equiv_opaque, "_clock", lambda: now)
    monkeypatch.setattr(equiv_opaque, hook, slow_validation)
    request = _two(tmp_path, _TWO, opaque_cut=_BOTH, timeout_s=_UNREACHED_TIMEOUT_S)
    with pytest.raises(
        equiv.EquivError, match=f"planning exhausted its timeout before {phase}"
    ):
        equiv.run_equiv(request)
    assert calls == after
    assert not _stage1_script(tmp_path).exists()


@needs_yosys
def test_the_export_run_gets_only_the_remaining_planning_time(tmp_path, monkeypatch):
    now = 0.0
    timeouts = {}
    validate = equiv_opaque._read_interface
    run = equiv_opaque._run_yosys_subprocess

    def slow_validation(*args):
        nonlocal now
        result = validate(*args)
        now += 0.5
        return result

    def record_timeout(script, timeout, *args):
        timeouts[Path(script).stem] = timeout
        return run(script, timeout, *args)

    monkeypatch.setattr(equiv_opaque, "_clock", lambda: now)
    monkeypatch.setattr(equiv_opaque, "_read_interface", slow_validation)
    monkeypatch.setattr(equiv_opaque, "_run_yosys_subprocess", record_timeout)
    report = equiv.run_equiv(_two(tmp_path, _TWO, opaque_cut=_BOTH, timeout_s=20))
    assert report["status"] == "equivalent"
    assert report["elapsed_s"] >= 2.0
    assert timeouts[equiv_opaque.OPAQUE_CUT_READY] == 18.0
