"""The DEF→GDS merge names each pass as it runs, on stderr and in a record
file beside its GDS (issue #10927).

On a large block the post-route merge could run for well over an hour with
nothing on stderr but KLayout's reader warnings, and an external ``timeout``
ended it without a word on the pass it was in. These tests run the real merge
through both entry points -- ``klt place-and-route --from-def`` on a committed
routed DEF, and the full flow behind ``test_place_and_route``'s stubbed
OpenROAD -- and read what every merge now leaves: one ``started`` and one
``finished`` line per pass on stderr (stdout stays the one JSON document), and
``<gds stem>_post_route_progress.json``, rewritten at every pass boundary.
The subprocess kills are in ``test_place_and_route_post_route_progress_kill``.
"""

from __future__ import annotations

import io
import json
import os
import re
import signal
import time
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import place_and_route, place_and_route_gds_merge
from klayout_tools import place_and_route_post_route as post_route
from klayout_tools.cli import main
from test_place_and_route import (
    _base_request,
    _make_pdk_install,
    _stub_openroad_success,
    _write,
    _write_request,
)
from test_place_and_route_def_drcfill import (
    _write_cell_gds,
    _write_cell_lef,
    _write_def,
    _write_layer_map,
    _write_tech_lef,
)
from test_place_and_route_from_def import _CELL, _build_env, _fail_if_openroad_invoked
from test_place_and_route_min_area import _build_fixture

kdb = pytest.importorskip("klayout.db")

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: Every pass, in the order a merge runs them.
_PASSES = [
    "def_read",
    "library_merge",
    "single_pin_nets",
    "merge_checks",
    "min_area_repair",
    "power_stack_repair",
    "m4_grid_repair",
    "via_pad_trim",
    "dbu_refine",
    "gds_write",
]

#: A pass line: ``<pass> started (<n>s total)`` or ``<pass> finished in
#: <n>s``. A ``started`` line may end in a note.
_LINE = re.compile(
    rf"^{re.escape(post_route.PROGRESS_LABEL)}: (\S+) (started|finished) (?:\(|in )"
    r"([\d.]+)s",
    re.M,
)
_HEARTBEAT = re.compile(
    rf"^{re.escape(post_route.PROGRESS_LABEL)}: (\S+) still running \((\d+)s in stage",
    re.M,
)

#: The function each pass starts with, in :mod:`place_and_route_gds_merge`'s
#: namespace -- where the merge's tests stub a pass.
_ENTRY = {
    "def_read": "read_routed_def",
    "library_merge": "_merge_library_views",
    "single_pin_nets": "stamp_single_pin_def_net_names",
    "merge_checks": "check_empty_and_orphan_cells",
    "min_area_repair": "repair_min_area",
    "power_stack_repair": "repair_power_stack",
    "m4_grid_repair": "repair_m4_grid",
    "via_pad_trim": "trim_via_pads",
    "dbu_refine": "_refine_dbu",
    "gds_write": "write_layout",
}


def _events(err: str) -> list[tuple[str, str]]:
    """``(pass, started|finished)`` for every pass line in ``err``, in order.
    Heartbeat lines are not pass lines: a slow host may print one."""
    return [(match[1], match[2]) for match in _LINE.finditer(err)]


def _finished_seconds(err: str) -> dict[str, float]:
    """The elapsed seconds of each pass's ``finished`` line."""
    return {
        match[1]: float(match[3])
        for match in _LINE.finditer(err)
        if match[2] == "finished"
    }


def _started_and_finished() -> list[tuple[str, str]]:
    return [
        event for name in _PASSES for event in ((name, "started"), (name, "finished"))
    ]


def _record(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _from_def_env(tmp_path, monkeypatch) -> tuple[str, str]:
    request_path, def_path = _build_env(tmp_path, monkeypatch)
    _fail_if_openroad_invoked(monkeypatch)
    return request_path, def_path


def _full_flow_env(tmp_path, monkeypatch) -> str:
    """The full flow with a stubbed OpenROAD that writes a real routed DEF,
    over real LEF/GDS/layer-map views, so the merge itself is the real one."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    _make_pdk_install(install_root, "sky130A")
    lib = install_root / "sky130A" / "libs.ref" / "sky130_fd_sc_hd"
    _write_tech_lef(lib / "techlef" / "sky130_fd_sc_hd__nom.tlef")
    _write_cell_lef(lib / "lef" / "sky130_fd_sc_hd.lef", _CELL)
    _write_cell_gds(lib / "gds" / "sky130_fd_sc_hd.gds", _CELL)
    tech = install_root / "sky130A" / "libs.tech" / "klayout" / "tech"
    tech.mkdir(parents=True)
    _write_layer_map(tech / "sky130A.map")
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "gcd_synth.v", "// fake mapped netlist\n")
    request_path = _write_request(
        tmp_path / "request.json",
        _base_request(hdl_toplevel="top", outputs={"dir": "artifacts"}),
    )
    routed = tmp_path / "routed.def"
    _write_def(routed, _CELL)
    _stub_openroad_success(monkeypatch, def_text=routed.read_text(encoding="utf-8"))
    return request_path


# --------------------------------------------------------------------------- #
# The lines and the record of a merge that completes.
# --------------------------------------------------------------------------- #


def test_from_def_narrates_every_pass_and_keeps_stdout_pure_json(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path = _from_def_env(tmp_path, monkeypatch)

    assert (
        main(
            [
                "place-and-route",
                request_path,
                "--from-def",
                def_path,
                "--format",
                "json",
            ]
        )
        == 0
    )

    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "ok"
    assert _events(captured.err) == _started_and_finished()
    assert set(_finished_seconds(captured.err)) == set(_PASSES)


def test_full_flow_narrates_every_pass_and_keeps_stdout_pure_json(
    tmp_path, monkeypatch, capsys
):
    request_path = _full_flow_env(tmp_path, monkeypatch)

    assert main(["place-and-route", request_path, "--format", "json"]) == 0

    captured = capsys.readouterr()
    assert json.loads(captured.out)["stage_reached"] == "route"
    assert _events(captured.err) == _started_and_finished()


def test_text_format_narrates_too_and_leaves_the_report_on_stdout(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path = _from_def_env(tmp_path, monkeypatch)

    assert (
        main(
            [
                "place-and-route",
                request_path,
                "--from-def",
                def_path,
                "--format",
                "text",
            ]
        )
        == 0
    )

    captured = capsys.readouterr()
    assert "top_from_def.gds" in captured.out
    assert post_route.PROGRESS_LABEL not in captured.out
    assert _events(captured.err) == _started_and_finished()


def test_record_of_a_completed_merge_lists_every_pass_with_its_time(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path = _from_def_env(tmp_path, monkeypatch)
    main(["place-and-route", request_path, "--from-def", def_path, "--format", "json"])
    capsys.readouterr()

    record = _record(tmp_path / "artifacts" / "top_from_def_post_route_progress.json")

    assert sorted(record) == sorted(
        "schema_version step status hdl_toplevel gds pid started_at "
        "updated_at elapsed_s current_pass passes".split()
    )
    assert (record["schema_version"], record["step"], record["status"]) == (
        1,
        "def_to_gds_merge",
        "complete",
    )
    assert (record["hdl_toplevel"], record["gds"]) == ("top", "top_from_def.gds")
    assert (record["pid"], record["current_pass"]) == (os.getpid(), None)
    assert [entry["pass"] for entry in record["passes"]] == _PASSES
    assert all(
        set(entry) == {"pass", "elapsed_s"} and entry["elapsed_s"] >= 0.0
        for entry in record["passes"]
    )
    # The passes are disjoint parts of the merge's own elapsed time, which
    # the record rounds to a tenth of a second.
    total = sum(entry["elapsed_s"] for entry in record["passes"])
    assert record["elapsed_s"] >= total - 0.1
    assert record["started_at"] <= record["updated_at"]


def test_record_is_rewritten_at_every_pass_boundary(tmp_path, monkeypatch):
    """At the start of pass ``k`` the record on disk already names it, with
    the passes before it as finished -- so a process killed inside the pass
    is found by the file, not by a handler that never got to run."""
    kwargs = _build_fixture(tmp_path)
    record_path = Path(post_route.record_path_for(kwargs["out_path"]))
    seen: list[tuple[str, dict]] = []

    def spy(pass_name: str, attribute: str, real):
        def entry(*args, **call_kwargs):
            # `write_layout` also stages the library views' scratch files.
            if attribute != "write_layout" or kwargs["out_path"] in args:
                seen.append((pass_name, _record(record_path)))
            return real(*args, **call_kwargs)

        return entry

    for pass_name, attribute in _ENTRY.items():
        real = getattr(place_and_route_gds_merge, attribute)
        monkeypatch.setattr(
            place_and_route_gds_merge, attribute, spy(pass_name, attribute, real)
        )

    place_and_route._merge_def_to_gds(**kwargs)

    assert [pass_name for pass_name, _ in seen] == _PASSES
    for index, (pass_name, snapshot) in enumerate(seen):
        assert snapshot["status"] == "in_progress"
        assert snapshot["current_pass"] == pass_name
        assert [entry["pass"] for entry in snapshot["passes"]] == _PASSES[:index]
    assert _record(record_path)["status"] == "complete"


def test_heartbeat_names_the_open_pass(tmp_path, monkeypatch, capsys):
    """A pass that runs longer than the interval is announced as still
    running, with its name and the seconds it has taken."""
    kwargs = _build_fixture(tmp_path)
    monkeypatch.setattr(post_route, "HEARTBEAT_INTERVAL_S", 0.02)

    def slow(*_args, **_kwargs):
        time.sleep(0.3)
        return {"status": "skipped", "reason": "slow stub", "rules": []}

    monkeypatch.setattr(place_and_route_gds_merge, "repair_min_area", slow)
    place_and_route._merge_def_to_gds(**kwargs)

    err = capsys.readouterr().err
    lines = [
        (match[1], match[2])
        for match in re.finditer(
            rf"^{re.escape(post_route.PROGRESS_LABEL)}: (\S+) (\S+)", err, re.M
        )
        if match[1] == "min_area_repair"
    ]
    assert lines[0] == ("min_area_repair", "started")
    assert lines[-1] == ("min_area_repair", "finished")
    assert lines[1:-1] and all(event == "still" for _, event in lines[1:-1])
    assert _HEARTBEAT.search(err)


# --------------------------------------------------------------------------- #
# A merge that fails: nothing it leaves reads as success.
# --------------------------------------------------------------------------- #


def test_failing_pass_is_named_on_stderr_and_in_the_record(
    tmp_path, monkeypatch, capsys
):
    request_path, def_path = _from_def_env(tmp_path, monkeypatch)

    def explode(*_args, **_kwargs):
        raise RuntimeError("pass exploded")

    monkeypatch.setattr(place_and_route_gds_merge, "repair_min_area", explode)

    argv = ["place-and-route", request_path, "--from-def", def_path, "--format", "json"]
    assert main(argv) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    # The envelope is still the last object on stderr, after the pass lines.
    error = json.loads(captured.err[captured.err.rindex("\n{") + 1 :])["error"]
    assert error["step"] == "min_area_repair"
    assert "pass exploded" in error["message"]
    record = _record(tmp_path / "artifacts" / "top_from_def_post_route_progress.json")
    assert record["status"] == "failed"
    assert record["current_pass"] == "min_area_repair"
    assert "pass exploded" in record["error"]
    assert [entry["pass"] for entry in record["passes"]] == _PASSES[:4]


def test_record_names_a_merge_that_fails_before_its_first_pass(tmp_path, monkeypatch):
    """A view that does not resolve stops the merge before any pass; the
    record says so rather than keeping what an earlier run left."""
    kwargs = _build_fixture(tmp_path)
    record_path = Path(post_route.record_path_for(kwargs["out_path"]))
    record_path.write_text("earlier run", encoding="utf-8")
    cell_gds = (
        Path(kwargs["pdk_info"]["assets"]["libs_ref"]) / "sky130_fd_sc_hd" / "gds"
    )
    for name in os.listdir(cell_gds):
        os.unlink(cell_gds / name)

    with pytest.raises(place_and_route.PlaceAndRouteError, match="GDS view not found"):
        place_and_route._merge_def_to_gds(**kwargs)

    record = _record(record_path)
    assert record["status"] == "failed"
    assert record["current_pass"] is None
    assert record["passes"] == []
    assert "standard-cell GDS view" in record["error"]


def test_stale_record_of_an_earlier_run_is_replaced(tmp_path, monkeypatch, capsys):
    """What a killed run left -- ``in_progress``, inside a pass -- never
    outlives the next merge into the same GDS."""
    request_path, def_path = _from_def_env(tmp_path, monkeypatch)
    record_path = tmp_path / "artifacts" / "top_from_def_post_route_progress.json"
    record_path.write_text(
        json.dumps({"status": "in_progress", "current_pass": "via_pad_trim"}),
        encoding="utf-8",
    )

    main(["place-and-route", request_path, "--from-def", def_path, "--format", "json"])

    capsys.readouterr()
    assert _record(record_path)["status"] == "complete"
    assert sorted(os.listdir(tmp_path / "artifacts")) == [
        "top.gds",
        "top_from_def.gds",
        "top_from_def_post_route_progress.json",
    ]


def test_from_def_record_leaves_the_full_flow_record_alone(tmp_path, monkeypatch):
    """A re-merge into a directory of committed evidence describes its own
    GDS; the full flow's record beside it is not touched."""
    request_path, def_path = _from_def_env(tmp_path, monkeypatch)
    full_flow = tmp_path / "artifacts" / "top_post_route_progress.json"
    full_flow.write_text("earlier run", encoding="utf-8")

    main(["place-and-route", request_path, "--from-def", def_path, "--format", "json"])

    assert full_flow.read_text(encoding="utf-8") == "earlier run"
    assert (tmp_path / "artifacts" / "top_from_def_post_route_progress.json").is_file()


def test_full_flow_record_sits_beside_the_merged_gds(tmp_path, monkeypatch):
    request_path = _full_flow_env(tmp_path, monkeypatch)

    main(["place-and-route", request_path, "--format", "json"])

    record = _record(tmp_path / "artifacts" / "top_post_route_progress.json")
    assert record["status"] == "complete"
    assert (record["hdl_toplevel"], record["gds"]) == ("top", "top.gds")
    assert [entry["pass"] for entry in record["passes"]] == _PASSES


def test_unwritable_record_never_fails_the_merge(tmp_path, monkeypatch, capsys):
    """Progress is something a merge can do without: the stderr lines, the
    repair report and the GDS are those of a merge whose record was written."""
    kwargs = _build_fixture(tmp_path)
    real_replace = os.replace

    def refuse(source, destination):
        if str(destination).endswith(post_route.RECORD_SUFFIX):
            raise OSError("read-only file system")
        return real_replace(source, destination)

    monkeypatch.setattr(post_route.os, "replace", refuse)
    info = place_and_route._merge_def_to_gds(**kwargs)

    assert info["min_area_repair"]["status"] == "clean"
    assert info["min_area_repair"]["patches"] == 2
    assert Path(kwargs["out_path"]).is_file()
    assert _events(capsys.readouterr().err) == _started_and_finished()


def test_merge_leaves_the_termination_signals_alone(tmp_path, monkeypatch):
    """No handler of its own: a signal keeps its disposition it had, so its
    default effect is immediate and is not postponed to the end of a pass."""
    signals = (signal.SIGTERM, signal.SIGHUP)
    before = [signal.getsignal(sig) for sig in signals]
    seen = []
    kwargs = _build_fixture(tmp_path)
    real = place_and_route_gds_merge.repair_min_area

    def probe(*args, **kwargs_):
        seen.append([signal.getsignal(sig) for sig in signals])
        return real(*args, **kwargs_)

    monkeypatch.setattr(place_and_route_gds_merge, "repair_min_area", probe)
    place_and_route._merge_def_to_gds(**kwargs)

    assert seen == [before]
    assert [signal.getsignal(sig) for sig in signals] == before


# --------------------------------------------------------------------------- #
# The helpers themselves.
# --------------------------------------------------------------------------- #


def test_pass_outside_a_merge_is_not_narrated(capsys):
    with post_route.post_route_pass("anything"):
        pass
    with post_route.post_route_step("anything"):
        pass
    with pytest.raises(post_route.PostRouteStepError, match="'anything' failed"):
        with post_route.post_route_step("anything"):
            raise ValueError("outside a merge")

    assert capsys.readouterr().err == ""


def test_nested_passes_are_narrated_in_order(tmp_path, capsys):
    """A pass opened inside another, as the repair passes are inside the
    merge: each is announced on entry and on exit, and recorded on exit. The
    lines go to the stream given, and to stderr when none is."""
    log = io.StringIO()
    with post_route.post_route_progress(
        str(tmp_path / "out.gds"), hdl_toplevel="top", stream=log
    ):
        with post_route.post_route_pass("first"):
            with post_route.post_route_step("second"):
                pass

    assert capsys.readouterr().err == ""
    err = log.getvalue()
    assert _events(err) == [
        ("first", "started"),
        ("second", "started"),
        ("second", "finished"),
        ("first", "finished"),
    ]
    assert err.startswith(f"{post_route.PROGRESS_LABEL}: first started (0s total)\n")
    record = _record(tmp_path / "out_post_route_progress.json")
    assert [entry["pass"] for entry in record["passes"]] == ["second", "first"]
    assert all(entry["elapsed_s"] >= 0.0 for entry in record["passes"])


def _m4_stub_layout(
    boxes: list[tuple[int, int, int, int]],
) -> tuple[kdb.Layout, kdb.Cell]:
    """An ASAP7 M4-only layout holding ``boxes`` given in nanometres."""
    layout = kdb.Layout()
    layout.dbu = 0.00025
    top = layout.create_cell("top")
    m4 = layout.layer(40, 0)
    for box in boxes:
        top.shapes(m4).insert(kdb.Box(*(round(v / 0.25) for v in box)))
    return layout, top


def _m4_grid_repair(layout, top) -> dict:
    from klayout_tools import place_and_route_m4_grid as m4_grid

    return m4_grid.repair_m4_grid(
        kdb,
        layout=layout,
        top_cell=top,
        variant="asap7A",
        lef_to_gds={"M4": (40, 0)},
    )


def test_m4_grid_repair_says_its_target_count_before_the_first_repair(
    tmp_path, monkeypatch, capsys
):
    """Issue #11644: a pass that learns the size of its job says it on the
    log before it starts the work, so a run ended inside the repairs still
    records how many targets there were; its ``finished`` line then carries
    the ``-- done/total`` count."""
    from klayout_tools import place_and_route_m4_grid as m4_grid

    layout, top = _m4_stub_layout(
        [
            (0, 53988, 300, 54012),
            (600, 53988, 900, 54012),
            (1200, 53988, 1500, 54012),
            # 20 nm from the third stub's end: no patch may draw toward it.
            (1520, 54000, 1700, 54024),
        ]
    )
    seen: list[str] = []
    real = m4_grid._repair_polygon

    def spy(*args, **kwargs):
        seen.append(log.getvalue())
        return real(*args, **kwargs)

    monkeypatch.setattr(m4_grid, "_repair_polygon", spy)
    log = io.StringIO()
    with post_route.post_route_progress(
        str(tmp_path / "out.gds"), hdl_toplevel="top", stream=log
    ):
        with post_route.post_route_step("m4_grid_repair"):
            report = _m4_grid_repair(layout, top)
    assert (report["targets"], report["repaired"], report["left"]) == (3, 2, 1)
    label = post_route.PROGRESS_LABEL
    assert len(seen) == 3
    assert f"{label}: m4_grid_repair found 3 targets\n" in seen[0]
    lines = [line for line in log.getvalue().splitlines() if " m4_grid_repair " in line]
    assert lines[0].startswith(f"{label}: m4_grid_repair started (")
    assert lines[1] == f"{label}: m4_grid_repair found 3 targets"
    assert re.fullmatch(
        rf"{re.escape(label)}: m4_grid_repair finished in [\d.]+s \(\d+s total\)"
        " -- 3/3 targets",
        lines[-1],
    )
    assert _events(log.getvalue()) == [
        ("m4_grid_repair", "started"),
        ("m4_grid_repair", "finished"),
    ]

    # One target reads in the singular; a pass with nothing to repair (the
    # same layout again) says nothing more than its own two lines.
    layout, top = _m4_stub_layout([(0, 53988, 300, 54012)])
    log = io.StringIO()
    with post_route.post_route_progress(
        str(tmp_path / "out.gds"), hdl_toplevel="top", stream=log
    ):
        with post_route.post_route_step("m4_grid_repair"):
            assert _m4_grid_repair(layout, top)["repaired"] == 1
        with post_route.post_route_step("m4_grid_repair"):
            assert _m4_grid_repair(layout, top)["status"] == "clean"
    assert f"{label}: m4_grid_repair found 1 target\n" in log.getvalue()
    assert "targets" not in log.getvalue().replace("-- 1/1 targets", "")
    assert _events(log.getvalue()) == [
        ("m4_grid_repair", "started"),
        ("m4_grid_repair", "finished"),
        ("m4_grid_repair", "started"),
        ("m4_grid_repair", "finished"),
    ]
    # Without a log, neither the note nor the count writes anything.
    assert _m4_grid_repair(layout, top)["status"] == "clean"
    post_route.post_route_note("outside a merge")
    post_route.post_route_count(1, 1, "targets")
    assert capsys.readouterr().err == ""


def test_record_path_follows_the_gds_stem():
    assert post_route.record_path_for("/w/gcd.gds") == "/w/gcd_post_route_progress.json"
    assert post_route.record_path_for("/w/a_from_def.gds") == (
        "/w/a_from_def_post_route_progress.json"
    )
