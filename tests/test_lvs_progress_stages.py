"""Stage narration for the reference and compare phases of `klt lvs`
(issue #10074).

The fixture is the gate-level one of `tests/lvs_batch_support.py`: three
abstracted pads extracted inline and compared against a
``gate-level-verilog`` reference. A phase is made "long" by holding one of
its calls until a heartbeat has named it, never by sleeping for a guessed
time, so the tests do not depend on how fast the host is.
"""

from __future__ import annotations

import io
import json
import multiprocessing
import threading

import pytest

from klayout_tools import extract_progress, lvs, lvs_layout_stage, lvs_timeout
from klayout_tools.cli import main
from klayout_tools.extract_progress import StageTimer, active_timer, stage
from klayout_tools.lvs import LvsError, run_lvs
from lvs_batch_support import build_repo

#: Seconds a held call waits for its heartbeat before the test fails.
_WATCHDOG_S = 10

#: Each new stage with the call the heartbeat tests hold it in: the module
#: the call is looked up on at run time, and its name there.
_PHASES = {
    "reference_conversion": (lvs, "_convert_gate_level_reference"),
    "reference_preparation": (lvs, "read_reference_netlist"),
    "netlist_preparation": (lvs_layout_stage, "_stack_normalise"),
    "compare": (lvs, "_compare_context"),
}


@pytest.fixture
def pads(tmp_path, monkeypatch):
    """The committed three-pad checkout, as the working directory."""
    repo = build_repo(tmp_path / "repo")
    monkeypatch.chdir(repo)
    return repo


def _index(lines: list[str], line_start: str) -> int:
    """The position of the one line starting with ``line_start``."""
    found = [i for i, line in enumerate(lines) if line.startswith(line_start)]
    assert len(found) == 1, (line_start, lines)
    return found[0]


def _run_cli(capsys, *flags: str) -> tuple[int, dict, list[str]]:
    code = main(["lvs", "lvs-pads.json", *flags, "--format", "json"])
    captured = capsys.readouterr()
    return code, json.loads(captured.out), captured.err.splitlines()


def _hold_until_named(monkeypatch, phase: str) -> None:
    """Make ``phase`` long: its call returns only once a heartbeat that names
    the phase has been written, and every timer beats every 10 ms."""
    from klayout_tools import lvs_progress

    held = threading.Event()
    named = threading.Event()

    class Recording(StageTimer):
        def __init__(self, **kwargs):
            super().__init__(heartbeat_s=0.01, **kwargs)

        def _emit(self, message):
            super()._emit(message)
            if held.is_set() and message.startswith(f"{phase} still running"):
                named.set()

    owner, name = _PHASES[phase]
    real = getattr(owner, name)

    def hold(*args, **kwargs):
        held.set()
        assert named.wait(_WATCHDOG_S), f"no heartbeat named {phase}"
        return real(*args, **kwargs)

    monkeypatch.setattr(lvs_progress, "StageTimer", Recording)
    monkeypatch.setattr(owner, name, hold)


def test_progress_names_each_phase_in_execution_order(pads, capsys):
    code, report, lines = _run_cli(capsys, "--progress")
    quiet_code, quiet_report, quiet_lines = _run_cli(capsys, "--no-progress")

    assert (code, quiet_code) == (0, 0)
    assert quiet_lines == []
    assert report["status"] == quiet_report["status"] == "match"
    assert report["layout"] == {"path": "layout/pads.gds", "scope": "repo"}
    assert report["provenance"]["input"]["role"] == "layout"
    assert report["provenance"]["input"] == quiet_report["provenance"]["input"]

    order = [
        "klt lvs: reference_conversion started (",
        "klt lvs: reference_conversion finished in ",
        "klt extract: extract_layout started (",
        "klt extract: extract_layout finished in ",
        "klt lvs: reference_preparation started (",
        "klt lvs: reference_preparation finished in ",
        "klt lvs: netlist_preparation started (",
        "klt lvs: netlist_preparation finished in ",
        "klt lvs: compare started (",
        "klt lvs: compare finished in ",
    ]
    positions = [_index(lines, line_start) for line_start in order]
    assert positions == sorted(positions)
    assert positions[0] == 0
    assert positions[-1] == len(lines) - 1
    # The extraction still reports itself as before.
    assert lines[_index(lines, "klt extract: abstract_cell_wiring finished")].endswith(
        " -- 3/3 instances"
    )


@pytest.mark.parametrize("phase", list(_PHASES))
def test_a_long_phase_names_itself_in_the_default_heartbeat(
    pads, capsys, monkeypatch, phase
):
    _hold_until_named(monkeypatch, phase)
    # No flag: stderr is not a TTY under capture, so this is heartbeat-only.
    code, report, lines = _run_cli(capsys)

    assert code == 0
    assert report["status"] == "match"
    assert report["provenance"]["input"]["role"] == "layout"
    assert any(line.startswith(f"klt lvs: {phase} still running (") for line in lines)
    assert not any(" started (" in line or " finished in " in line for line in lines)


def test_no_progress_keeps_a_long_phase_silent(pads, capsys, monkeypatch):
    from klayout_tools import lvs_progress

    emitted = []

    class Recording(StageTimer):
        def __init__(self, **kwargs):
            super().__init__(heartbeat_s=0.01, **kwargs)

        def _emit(self, message):
            emitted.append(message)
            super()._emit(message)

    real = lvs._convert_gate_level_reference
    stalled = threading.Event()

    def slow(*args, **kwargs):
        # Several heartbeat intervals with the conversion stage open.
        stalled.wait(0.1)
        return real(*args, **kwargs)

    monkeypatch.setattr(lvs_progress, "StageTimer", Recording)
    monkeypatch.setattr(lvs, "_convert_gate_level_reference", slow)
    code, report, lines = _run_cli(capsys, "--no-progress")

    assert code == 0
    assert report["status"] == "match"
    assert lines == []
    assert emitted == []


def test_native_compare_gets_one_heartbeat_per_interval(pads, capsys, monkeypatch):
    """While the compare's own heartbeat reports, the open `compare` stage
    does not add a second line for the same interval."""
    from klayout_tools import lvs_progress

    class Fast(StageTimer):
        def __init__(self, **kwargs):
            super().__init__(heartbeat_s=0.01, **kwargs)

    beats = []
    three_beats = threading.Event()
    real_beat = lvs_timeout._beat

    def beat(started, context):
        real_beat(started, context)
        beats.append(started)
        if len(beats) >= 3:
            three_beats.set()

    real_enter = lvs_timeout.heartbeat.__enter__

    def enter(self):
        entered = real_enter(self)
        # Stand in for a long native compare: stay inside the heartbeat's
        # block until it has reported three times.
        assert three_beats.wait(_WATCHDOG_S), "the compare heartbeat never ran"
        return entered

    monkeypatch.setattr(lvs_progress, "StageTimer", Fast)
    monkeypatch.setattr(lvs_timeout, "HEARTBEAT_INTERVAL_S", 0.01)
    monkeypatch.setattr(lvs_timeout, "_beat", beat)
    monkeypatch.setattr(lvs_timeout.heartbeat, "__enter__", enter)
    report = run_lvs("lvs-pads.json", progress=True)
    lines = capsys.readouterr().err.splitlines()

    assert report["status"] == "match"
    compare_beats = [
        i for i, line in enumerate(lines) if "klt lvs: comparing netlists" in line
    ]
    assert len(compare_beats) >= 3
    during = lines[compare_beats[0] : compare_beats[-1] + 1]
    assert [line for line in during if "still running" in line] == []
    assert _index(lines, "klt lvs: compare started (") < compare_beats[0]
    assert compare_beats[-1] < _index(lines, "klt lvs: compare finished in ")


def test_deadline_wait_gets_one_heartbeat_per_interval(monkeypatch, capsys):
    """`options.compare_timeout_s` reports from the waiting parent; the open
    stage's heartbeat stays quiet for that wait too."""
    released = multiprocessing.get_context("fork").Event()
    beats = []
    real_beat = lvs_timeout._beat

    def beat(started, context):
        real_beat(started, context)
        beats.append(started)
        if len(beats) >= 3:
            released.set()

    monkeypatch.setattr(lvs_timeout, "HEARTBEAT_INTERVAL_S", 0.01)
    monkeypatch.setattr(lvs_timeout, "_beat", beat)
    timer = StageTimer(progress=True, heartbeat_s=0.01, label="klt lvs")
    with active_timer(timer), stage("compare"):
        lvs_timeout.run_with_deadline(
            lambda: released.wait(_WATCHDOG_S), 2 * _WATCHDOG_S, {}
        )
    lines = capsys.readouterr().err.splitlines()

    compare_beats = [
        i for i, line in enumerate(lines) if "klt lvs: comparing netlists" in line
    ]
    assert len(compare_beats) >= 3
    during = lines[compare_beats[0] : compare_beats[-1] + 1]
    assert [line for line in during if "still running" in line] == []


def test_paused_heartbeat_resumes_after_the_block():
    stream = io.StringIO()
    resumed = threading.Event()

    class Recording(StageTimer):
        def _emit(self, message):
            super()._emit(message)
            if "still running" in message:
                resumed.set()

    def beating() -> bool:
        return any(
            thread.name == "klt-extract-heartbeat" for thread in threading.enumerate()
        )

    timer = Recording(progress="heartbeat", stream=stream, heartbeat_s=0.01)
    with active_timer(timer), stage("compare"):
        assert beating()
        with extract_progress.heartbeat_paused():
            # The thread is gone, so a fork inside the block does not carry it.
            assert not beating()
            # Nested blocks keep it stopped until the outermost one exits.
            with extract_progress.heartbeat_paused():
                pass
            assert not beating()
            before = stream.getvalue()
            assert not resumed.wait(0.1)
            assert stream.getvalue() == before
        resumed.clear()
        assert resumed.wait(_WATCHDOG_S)
    assert not beating()
    assert stream.getvalue().startswith("klt extract: compare still running (")


def test_a_pause_that_outlives_its_timer_starts_no_heartbeat():
    timer = StageTimer(progress="heartbeat", stream=io.StringIO(), heartbeat_s=0.01)
    timer.start()
    pause = timer.heartbeat_paused()
    pause.__enter__()
    timer.close()
    pause.__exit__(None, None, None)
    assert not any(
        thread.name == "klt-extract-heartbeat" for thread in threading.enumerate()
    )


def test_heartbeat_paused_is_a_no_op_without_a_timer():
    with extract_progress.heartbeat_paused():
        pass


def test_netlist_only_run_narrates_no_reference_conversion(tmp_path, capsys):
    """A pre-extracted layout against a SPICE reference converts nothing and
    extracts nothing, so only the three later stages are narrated."""
    for name in ("layout.spice", "reference.spice"):
        (tmp_path / name).write_text(".subckt top a b\nR1 a b 1k\n.ends\n")
    request = {
        "layout": {"netlist": str(tmp_path / "layout.spice"), "top": "top"},
        "reference": {"netlist": str(tmp_path / "reference.spice"), "top": "top"},
    }
    report = run_lvs(json.dumps(request), progress=True)
    captured = capsys.readouterr()

    assert report["status"] == "match"
    assert captured.out == ""
    narrated = [
        line.split(" (")[0].split(" in ")[0] for line in captured.err.splitlines()
    ]
    assert narrated == [
        "klt lvs: reference_preparation started",
        "klt lvs: reference_preparation finished",
        "klt lvs: netlist_preparation started",
        "klt lvs: netlist_preparation finished",
        "klt lvs: compare started",
        "klt lvs: compare finished",
    ]


def test_flat_substrate_re_extraction_is_narrated_in_reference_preparation(
    tmp_path, monkeypatch
):
    """A substrate-layer `expected_nets` pin makes the reference stage extract
    the layout a second time, flat (issue #8325). That extraction has no
    timer of its own, so its stages nest in the run's."""
    from klayout_tools import lvs_progress
    from test_abstract_substrate_body_pins import _corpus_power

    stream = io.StringIO()

    class Narrating(StageTimer):
        def __init__(self, **kwargs):
            super().__init__(**{**kwargs, "progress": True, "stream": stream})

    monkeypatch.setattr(lvs_progress, "StageTimer", Narrating)
    power = _corpus_power(tmp_path, True)
    lines = stream.getvalue().splitlines()

    assert power["substrate_pin_method"] is not None
    opened = _index(lines, "klt lvs: reference_preparation started (")
    closed = _index(lines, "klt lvs: reference_preparation finished in ")
    assert opened < _index(lines, "klt lvs: device_extraction started (") < closed
    assert opened < _index(lines, "klt lvs: device_extraction finished in ") < closed
    # The first, abstracted extraction is still the `klt extract` timer's.
    assert _index(lines, "klt extract: device_extraction started (") < opened


def test_netgen_engine_branch_is_the_compare_stage():
    from klayout_tools.lvs_netgen_branch import _run_netgen_engine_branch

    stream = io.StringIO()
    with active_timer(StageTimer(progress=True, stream=stream, label="klt lvs")):
        # `hints` is refused on entry, before netgen is looked for.
        with pytest.raises(LvsError, match="only supported for engine 'klayout'"):
            _run_netgen_engine_branch(
                request={"hints": {"same_nets": [["a", "b"]]}},
                opts=None,
                request_dir=None,
                layout_netlist=None,
                layout_circuit=None,
                reference_netlist=None,
                reference_circuit=None,
                reference_device_bulk=None,
                reference_placeholder_classes=None,
            )
    lines = stream.getvalue().splitlines()
    assert lines[0].startswith("klt lvs: compare started (")
    assert lines[-1].startswith("klt lvs: compare finished in ")
    assert len(lines) == 2
