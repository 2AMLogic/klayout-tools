"""The phases ``parasitics_compute`` reports on stderr (issue #12168).

One ``timing`` stage is several passes. Its heartbeat names the pass that is
running and, where the pass walks a list known up front, how much of it is
done. The extraction tests hold a real pass on its Nth item until the
heartbeat has reported N-1 items done, so every count asserted was on stderr
while extraction had not returned -- without depending on how fast the host is.

One item of the vertical pass is held the same way at each of its candidates
(issue #12521): the heartbeat names the item and how many are checked.
"""

from __future__ import annotations

import functools
import io
import json
import re
import sys
import threading
from collections.abc import Callable
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools import extract_parasitics, extract_progress, place_and_route
from klayout_tools import extract_parasitics_coupling as coupling
from klayout_tools import extract_parasitics_unmodelled_overlap as unmodelled
from klayout_tools.cli import main
from klayout_tools.extract import run_extract
from klayout_tools.extract_progress import StageTimer, active_timer, stage, stage_count
from klayout_tools.extract_progress_phases import counted, phase
from test_extract import _write_gds
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success_with_post_route_spef,
)

_STILL = "parasitics_compute still running "
#: Horizontal Metal1, vertical Metal2 and horizontal Metal3 wires, one net each.
_WIRES = {"m1": 6, "m2": 4, "m3": 3}
_NETS = sum(_WIRES.values())
#: The vertical pass walks the lower level of each adjacent pair: M1, then M2.
_NET_LEVELS = _WIRES["m1"] + _WIRES["m2"]


class _WaitableStream(io.StringIO):
    """A stderr stand-in a test can block on until some line matches."""

    def __init__(self) -> None:
        super().__init__()
        self._written = threading.Condition()

    def write(self, text: str) -> int:
        with self._written:
            size = super().write(text)
            self._written.notify_all()
        return size

    def wait_for(self, pattern: str) -> None:
        with self._written:
            found = self._written.wait_for(
                lambda: re.search(pattern, self.getvalue(), flags=re.M), timeout=30
            )
        assert found, (pattern, self.getvalue())


def _draw_wires(layout: kdb.Layout, top: kdb.Cell) -> None:
    def wire(layer: int, name: str, box: kdb.Box) -> None:
        top.shapes(layout.layer(layer, 0)).insert(box)
        label = kdb.Text(name, kdb.Trans(box.center().x, box.center().y))
        top.shapes(layout.layer(layer, 25)).insert(label)

    for i in range(_WIRES["m1"]):
        wire(8, f"h{i}", kdb.Box(0, i * 1000, 8000, i * 1000 + 300))
    for i in range(_WIRES["m2"]):
        wire(10, f"v{i}", kdb.Box(500 + i * 1500, 0, 800 + i * 1500, 6000))
    for i in range(_WIRES["m3"]):
        wire(30, f"t{i}", kdb.Box(0, 100 + i * 1500, 8000, 400 + i * 1500))


@pytest.fixture
def wires_gds(tmp_path) -> str:
    layout = kdb.Layout()
    _draw_wires(layout, layout.create_cell("TOP"))
    return _write_gds(layout, tmp_path / "wires.gds")


@pytest.fixture
def fast_heartbeat(monkeypatch):
    monkeypatch.setattr(
        extract_progress,
        "StageTimer",
        functools.partial(StageTimer, heartbeat_s=0.01),
    )


def _waitable_stderr(monkeypatch) -> _WaitableStream:
    """stderr as a stream the held passes below can wait on. Call it from the
    test body: pytest reinstalls its own stderr after fixture setup."""
    stream = _WaitableStream()
    monkeypatch.setattr(sys, "stderr", stream)
    return stream


def _hold(monkeypatch, module, name: str, before: Callable[..., None]) -> None:
    real = getattr(module, name)

    def held(*args, **kwargs):
        before(*args, **kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(module, name, held)


def _hold_ground_rc(monkeypatch, stream: _WaitableStream) -> list[int]:
    """Hold each net's measurement until the nets before it are reported."""
    held: list[int] = []

    def before(*_args, **_kwargs):
        stream.wait_for(rf"-- phase ground_rc -- {len(held)}/\d+ nets$")
        held.append(len(held))

    _hold(monkeypatch, extract_parasitics, "_measure_non_metal_roles", before)
    return held


def _counts(
    err: str, name: str, unit: str, *, detail: str = ""
) -> list[tuple[int, int]]:
    """``(done, total)`` of every heartbeat of phase ``name``, in order. The
    line ends there, or with `` -- `` and a match of ``detail`` if given."""
    pattern = rf"{_STILL}.* -- phase {name} -- (\d+)/(\d+) {unit}{detail}$"
    return [(int(a), int(b)) for a, b in re.findall(pattern, err, flags=re.M)]


#: What a ``vertical_coupling`` heartbeat says about the item it is on; nothing
#: between two items, or as the pass starts and ends.
_ITEM = r" -- level pair \[\d, \d\](?:: indexing \d+ upper nets|, net '\w+': .+)"
_VERTICAL = r"-- phase vertical_coupling -- (\d+)/(\d+) net-levels"


def _assert_advances(counts: list[tuple[int, int]], total: int) -> None:
    done = [d for d, _total in counts]
    assert {t for _d, t in counts} == {total}
    assert done == sorted(done) and done[-1] <= total
    # Every intermediate value was seen before the item after it could run.
    assert set(range(total)) <= set(done)


def test_counts_advance_per_phase_before_extraction_returns(
    monkeypatch, wires_gds, fast_heartbeat
):
    stream = _waitable_stderr(monkeypatch)
    held = _hold_ground_rc(monkeypatch, stream)
    lower_nets: list[str] = []

    def before_pair(box_a, _box_b):
        if str(box_a) not in lower_nets:
            # An item that is running is always named.
            stream.wait_for(
                rf"-- phase vertical_coupling -- {len(lower_nets)}/\d+ net-levels"
                rf"{_ITEM}$"
            )
            lower_nets.append(str(box_a))

    def before_level_pair(*_args, **_kwargs):
        # The phase is named before its first item is, and between level pairs.
        stream.wait_for(
            rf"-- phase vertical_coupling -- {len(lower_nets)}/\d+ net-levels$"
        )

    def before_phase(name):
        # It stays named after its last one, until the next phase opens.
        if name == "shielded_landings":
            stream.wait_for(
                rf"-- phase vertical_coupling -- {_NET_LEVELS}/\d+ net-levels$"
            )

    _hold(monkeypatch, coupling, "_bbox_overlap", before_pair)
    _hold(monkeypatch, coupling, "_accumulate_level_pair", before_level_pair)
    _hold(monkeypatch, coupling, "phase", before_phase)

    report = run_extract(wires_gds, "sg13g2", parasitics=True, progress=True)
    err = stream.getvalue()

    assert len(held) == _NETS == len(report["parasitics"]["nets"])
    assert len(lower_nets) == _NET_LEVELS
    _assert_advances(_counts(err, "ground_rc", "nets"), _NETS)
    # One count over both level pairs: it does not restart at the second.
    vertical = _counts(err, "vertical_coupling", "net-levels", detail=f"(?:{_ITEM})?")
    _assert_advances(vertical, _NET_LEVELS)
    # No heartbeat of the pass says anything else, and none after it names an
    # item of it.
    assert len(vertical) == err.count("phase vertical_coupling")
    assert (
        "level pair"
        not in err[err.rindex("phase vertical_coupling") :].split("\n", 1)[1]
    )
    assert err.rindex("phase ground_rc") < err.index("phase vertical_coupling")


def test_a_net_level_reports_its_candidates_before_it_finishes(
    monkeypatch, wires_gds, fast_heartbeat
):
    """Issue #12521: each Metal1 wire crosses all four Metal2 wires and each
    Metal2 wire all three Metal3 ones, so one item is four or three exact
    checks. Every check is held until the heartbeat has named its item, how
    many candidates the item has and how many of them are done -- while the
    phase's own count stands still."""
    stream = _waitable_stderr(monkeypatch)
    # Lower net by its bounding box: name, lower level index, candidates.
    lower = {
        str(kdb.Box(0, i * 1000, 8000, i * 1000 + 300)): (f"h{i}", 0, _WIRES["m2"])
        for i in range(_WIRES["m1"])
    }
    for i in range(_WIRES["m2"]):
        box = kdb.Box(500 + i * 1500, 0, 800 + i * 1500, 6000)
        lower[str(box)] = (f"v{i}", 1, _WIRES["m3"])
    candidates_of = {name: candidates for name, _level, candidates in lower.values()}
    started: list[str] = []
    checked = 0

    def claims(err: str) -> list[tuple[int, int, int]]:
        """Per heartbeat of an item: net-levels done, the item's position in
        ``started``, and its candidates checked."""
        pattern = rf"{_VERTICAL} -- level pair .+, net '(\w+)': (\d+)/\d+ candidates"
        return [
            (int(done), started.index(name), int(k))
            for done, _total, name, k in re.findall(pattern, err)
        ]

    def before_check(box_a, _box_b):
        nonlocal checked
        name, level, candidates = lower[str(box_a)]
        if name not in started:
            started.append(name)
            checked = 0
        item = len(started) - 1
        stream.wait_for(
            rf"-- phase vertical_coupling -- {item}/{_NET_LEVELS} net-levels"
            rf" -- level pair \[{level}, {level + 1}\], net '{name}': "
            rf"{checked}/{candidates} candidates checked$"
        )
        # Nothing written so far counts the check that is about to run, a
        # later one, or this item as one of the net-levels done.
        so_far = claims(stream.getvalue())
        assert max(done for done, _item, _k in so_far) == item
        assert max((at, k) for _done, at, k in so_far) == (item, checked)
        checked += 1

    _hold(monkeypatch, coupling, "_bbox_overlap", before_check)

    report = run_extract(wires_gds, "sg13g2", parasitics=True, progress=True)

    assert len(started) == _NET_LEVELS
    assert report["parasitics"]["cc_count"] == sum(candidates_of.values())
    seen = claims(stream.getvalue())
    # Both counts only ever go up, and an item is among the net-levels done
    # only once every one of its candidates is checked.
    assert [done for done, _item, _k in seen] == sorted(done for done, _, _ in seen)
    assert [claim[1:] for claim in seen] == sorted(claim[1:] for claim in seen)
    assert all(
        done <= item + (k == candidates_of[started[item]]) for done, item, k in seen
    )
    # Every point inside every item was on stderr before the item finished.
    assert {
        (item, item, k)
        for item, name in enumerate(started)
        for k in range(candidates_of[name])
    } <= set(seen)


def test_a_counted_phase_is_never_seen_without_its_count():
    """Its name and its first count are one update, so no heartbeat can land
    between the two."""
    seen: list[str] = []

    class Recording(StageTimer):
        def _publish(self, *args, **kwargs):
            seen.append((self._heartbeat_line() or "").partition("s total)")[2])
            return super()._publish(*args, **kwargs)

    with active_timer(Recording(progress=True, stream=io.StringIO())), stage("work"):
        stage_count(7, 9, unit="cells")
        seen.clear()
        for _item in counted("pass", ["a", "b"], unit="nets"):
            pass
        assert list(dict.fromkeys(seen)) == [
            f" -- phase pass -- {done}/2 nets" for done in range(3)
        ]


def test_a_phase_without_a_count_never_shows_an_earlier_fraction(
    monkeypatch, wires_gds, fast_heartbeat
):
    stream = _waitable_stderr(monkeypatch)

    def before(*_args):
        stream.wait_for(r"-- phase unmodelled_overlaps$")

    _hold(monkeypatch, unmodelled, "_level_drawn", before)

    run_extract(wires_gds, "sg13g2", parasitics=True, progress=True)
    lines = stream.getvalue().splitlines()

    later = [line for line in lines if "phase unmodelled_overlaps" in line]
    assert later and all(
        line.startswith(f"klt extract: {_STILL}")
        and line.endswith(" -- phase unmodelled_overlaps")
        for line in later
    )
    # The stage's own `finished` line claims no fraction and no phase.
    (finished,) = [line for line in lines if "parasitics_compute finished" in line]
    assert re.fullmatch(
        r"klt extract: parasitics_compute finished in [\d.]+s \(\d+s total\)", finished
    )


def test_cli_progress_leaves_stdout_spef_and_rc_unchanged(
    monkeypatch, tmp_path, wires_gds, capsys, fast_heartbeat
):
    def run(flag: str, stderr: io.StringIO) -> tuple[dict, str, str]:
        monkeypatch.setattr(sys, "stderr", stderr)
        spef = tmp_path / f"{flag.strip('-')}.spef"
        argv = ["extract", wires_gds, "--deck", "sg13g2", "--parasitics", flag]
        argv += ["--spef", str(spef), "-o", str(tmp_path / "out.spice")]
        assert main([*argv, "--format", "json"]) == 0
        report = json.loads(capsys.readouterr().out)
        return report, spef.read_text(encoding="utf-8"), stderr.getvalue()

    quiet_report, quiet_spef, quiet_err = run("--no-progress", io.StringIO())
    narrated = _WaitableStream()
    held = _hold_ground_rc(monkeypatch, narrated)
    report, spef, err = run("--progress", narrated)

    assert quiet_err == ""
    assert len(held) == _NETS
    assert _counts(err, "ground_rc", "nets")
    assert all(line.startswith("klt extract: ") for line in err.splitlines())
    assert spef == quiet_spef
    assert report["parasitics"] == quiet_report["parasitics"]
    assert set(report["timing"]["stages"]) == set(quiet_report["timing"]["stages"])


@pytest.mark.usefixtures("real_build_identity_git")
def test_place_and_route_spef_pass_reports_the_phase_counts(
    tmp_path, monkeypatch, capsys, fast_heartbeat
):
    """The normal `klt place-and-route` path: the pass's own `run_extract` on
    the wires; only OpenROAD and the DEF->GDS merge are stubbed. Three met1
    wires under one met2 wire, so the vertical pass has an item to name."""
    request = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    merge = place_and_route._merge_def_to_gds

    def merge_wires(**kwargs):
        info = merge(**kwargs)
        layout = kdb.Layout()
        top = layout.create_cell("gcd")
        for i in range(3):
            top.shapes(layout.layer(68, 20)).insert(
                kdb.Box(0, i * 1000, 8000, i * 1000 + 300)
            )
            top.shapes(layout.layer(68, 5)).insert(kdb.Text(f"n{i}", 4000, i * 1000))
        top.shapes(layout.layer(69, 20)).insert(kdb.Box(6000, 0, 6300, 2300))
        top.shapes(layout.layer(69, 5)).insert(kdb.Text("up", 6150, 1150))
        layout.write(kwargs["out_path"])
        return info

    monkeypatch.setattr(place_and_route, "_merge_def_to_gds", merge_wires)
    stream = _waitable_stderr(monkeypatch)
    held = _hold_ground_rc(monkeypatch, stream)
    checks: list[int] = []

    def before_check(*_boxes):
        # Each met1 net's one check waits for the line that announces it.
        stream.wait_for(
            rf"^klt extract: {_STILL}.* -- phase vertical_coupling -- {len(checks)}/3"
            r" net-levels -- level pair \[1, 2\], net 'n\d': 0/1 candidates checked$"
        )
        checks.append(len(checks))

    _hold(monkeypatch, coupling, "_bbox_overlap", before_check)

    assert main(["place-and-route", request, "--format", "json"]) == 0

    report = json.loads(capsys.readouterr().out)
    spef = Path(report["spef_sta"]["spef_path"]).read_text(encoding="utf-8")
    assert "*D_NET n0 " in spef
    assert held == [0, 1, 2, 3]
    assert checks == [0, 1, 2]
    _assert_advances(_counts(stream.getvalue(), "ground_rc", "nets"), 4)


def test_a_phase_drops_the_count_and_keeps_it_off_the_finished_line():
    stream = io.StringIO()
    timer = StageTimer(progress=True, stream=stream)
    with active_timer(timer), stage("work"):
        for item in counted("first", ["a", "b"], unit="nets"):
            done = 0 if item == "a" else 1
            assert timer._heartbeat_line().endswith(f"-- phase first -- {done}/2 nets")
        assert timer._heartbeat_line().endswith("-- phase first -- 2/2 nets")
        phase("second")
        assert timer._heartbeat_line().endswith("s total) -- phase second")
        stage_count(1, 4, unit="pairs")
    assert stream.getvalue().splitlines()[-1] == (
        "klt extract: work finished in 0.0s (0s total)"
    )


def test_an_empty_phase_claims_no_count():
    timer = StageTimer(progress=True, stream=io.StringIO())
    with active_timer(timer), stage("work"):
        assert list(counted("nothing", [], unit="nets")) == []
        assert timer._heartbeat_line().endswith("s total) -- phase nothing")


def test_phases_are_noops_without_an_active_timer():
    phase("first")
    assert list(counted("second", [1, 2], unit="nets")) == [1, 2]


def test_a_phase_outside_any_stage_is_a_noop():
    timer = StageTimer(progress=True, stream=io.StringIO())
    with active_timer(timer):
        assert list(counted("first", [1], unit="nets")) == [1]
        assert timer._heartbeat_line() is None
