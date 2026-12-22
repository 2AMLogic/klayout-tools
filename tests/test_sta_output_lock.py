"""``klt sta`` owns its scratch directory for the whole run (issue #10330).

Two requests in one directory over one DEF generate the same script, metrics
and SDF names. Run at once, each OpenROAD session used to execute whatever
bytes were on disk when it started -- the other request's script, or a splice
of both -- and report its numbers under ``status: "ok"``. A run now takes the
shared output-directory lock before it creates anything, so the second is
refused and the first keeps its own files.

OpenROAD is stubbed as ``test_sta_work_dir.py`` stubs it, and the overlap is
forced with events rather than sleeps: the first run is held at a chosen point
of its first session, the second starts meanwhile, then the first resumes. The
stub reads the script from disk when it runs and keys its numbers on those
bytes, so each response shows whose script its session executed.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space
from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import output_lock, post_route_sta
from klayout_tools.cli import main
from klayout_tools.post_route_sta import run_sta
from klayout_tools.synthesize_abc_stages import SynthesizeError
from klayout_tools.synthesize_constrained_timing import constrained_timing_fields
from test_output_lock import Holder
from test_post_route_sta import (
    _STA_METRICS,
    _base_request,
    _make_pdk_install,
    _sha256_of,
    _write,
    _write_request,
)
from test_sta_work_dir import _CORNERS, _checkout, _commit, _run

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: ``worst_slack_ns`` the stubbed engine reports, keyed by the liberty corner
#: the script it read loads and by whether that script carries a
#: ``report_ports`` block. A response therefore shows whose script its
#: session executed.
_SLACK = {
    ("tt_025C_1v80", False): -0.15,
    ("tt_025C_1v80", True): -0.25,
    ("ss_100C_1v60", False): -0.42,
    ("ss_100C_1v60", True): -0.52,
}
_VARIANT = {"report_ports": ["in_a", "out_z"]}
_LAYOUTS = ("default", "--work-dir")


@pytest.fixture(autouse=True)
def _registry(tmp_path_factory, monkeypatch):
    """A private lock registry for this test and for the holder process it
    spawns (which inherits the environment)."""
    registry = tmp_path_factory.mktemp("klt-lock-registry")
    monkeypatch.setenv(output_lock.LOCK_DIR_ENV, str(registry))


def _evidence(
    tmp_path: Path,
    monkeypatch,
    *,
    multi_corner: bool = False,
    same_request: bool = False,
    sdf: bool = False,
) -> tuple[str, str]:
    """``repo/evidence/`` holding one DEF and two requests over it: a
    clock-only control and, unless ``same_request``, a variant that differs
    only in ``constraints.report_ports``. Both name the same DEF, so both
    write the same file names into the same scratch directory."""
    host = tmp_path / "host"
    host.mkdir()
    isolate_pdk_search_space(monkeypatch, host)
    corners = _CORNERS if multi_corner else _CORNERS[:1]
    for corner in corners:
        _make_pdk_install(host / "install", "sky130A", corner=corner)
    monkeypatch.setenv("PDK_ROOT", str(host / "install"))

    evidence = _checkout(tmp_path / "repo") / "evidence"
    evidence.mkdir()
    _write(evidence / "top.def", "# fake routed def\n")
    pdk: dict = {"cell_library": "sky130_fd_sc_hd"}
    pdk.update({"corners": list(corners)} if multi_corner else {"corner": corners[0]})
    outputs: dict = {}
    if sdf:
        _write(evidence / "top.spef", "*D_NET clk 0.01\n*END\n")
        outputs = {"spef": "top.spef", "sdf": True}
    control = _write_request(
        evidence / "control.json", _base_request(pdk=pdk, **outputs)
    )
    if same_request:
        return control, control
    variant = _base_request(pdk=pdk, **outputs)
    variant["constraints"] = {**variant["constraints"], **_VARIANT}
    return control, _write_request(evidence / "variant.json", variant)


def _scratch(request: str, layout: str) -> Path:
    """The directory a run writes into under ``layout``."""
    if layout == "--work-dir":
        return Path(request).parent.parent / "scratch"
    return Path(request).parent / ".klt" / "sta"


def _argv(request: str, layout: str, *extra: str) -> list[str]:
    work = (
        ["--work-dir", str(_scratch(request, layout))] if layout == "--work-dir" else []
    )
    return ["sta", request, *work, "--format", "json", *extra]


def _kwargs(layout: str, request: str) -> dict:
    return (
        {"work_dir": str(_scratch(request, layout))} if layout == "--work-dir" else {}
    )


def _first_script(scratch: Path, multi_corner: bool) -> Path:
    corner = f"__{_CORNERS[0]}" if multi_corner else ""
    return scratch / f"sta_top{corner}.tcl"


def _assert_refused(capsys, scratch: Path) -> None:
    """A refused run exits ``1`` with no report and an error that names the
    directory both runs were given."""
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "sta"
    assert error["code"] == "outdir_locked"
    assert output_lock.canonical_dir(scratch) in error["message"]


class _Engine:
    """Stand in for ``openroad``, recording the script each session reads.

    The first analysis invocation blocks until ``release`` is set, at ``hold``:
    ``"script"`` once the run has written its script but before the engine
    reads it, or ``"engine"`` after the engine wrote the metrics and any SDF
    but before the run reads them back. ``None`` never holds. Every session
    reads its script from disk when it runs, as a real one does, and derives
    its metrics and SDF from those bytes.
    """

    def __init__(self, hold: str | None) -> None:
        self.hold = hold
        self.entered = threading.Event()
        self.release = threading.Event()
        self.scripts: list[str] = []
        self._mutex = threading.Lock()
        self._first = True

    def __call__(self, cmd, **kwargs):
        if cmd[:2] == ["openroad", "-version"]:
            return fake_completed(stdout="26Q3-771-gdeadbeef \n")
        assert cmd[0] == "openroad"
        metrics_path, script_path = cmd[4], cmd[5]
        with self._mutex:
            first, self._first = self._first, False
        if first and self.hold == "script":
            self._wait()
        script = Path(script_path).read_text(encoding="utf-8")
        with self._mutex:
            self.scripts.append(script)
        corner = next(name for name in _CORNERS if f"__{name}.lib" in script)
        ports = post_route_sta._PORT_PATHS_BEGIN in script
        ws = _SLACK[(corner, ports)]
        Path(metrics_path).write_text(
            json.dumps({**_STA_METRICS, "timing__setup__ws": ws}), encoding="utf-8"
        )
        for line in script.splitlines():
            if line.startswith("write_sdf "):
                Path(line.split()[-1]).write_text(
                    f'(DELAYFILE (SDFVERSION "3.0") (COMMENT "{ws}"))\n',
                    encoding="utf-8",
                )
        if first and self.hold == "engine":
            self._wait()
        markers = (
            post_route_sta._SETUP_VIOLATIONS_BEGIN,
            post_route_sta._SETUP_VIOLATIONS_END,
            post_route_sta._HOLD_VIOLATIONS_BEGIN,
            post_route_sta._HOLD_VIOLATIONS_END,
        )
        return fake_completed(returncode=0, stdout="\n".join(markers))

    def _wait(self) -> None:
        self.entered.set()
        assert self.release.wait(timeout=30), "the held session was never released"


class _Held:
    """Run ``request`` in a thread up to the hold point of ``engine``; on
    exit, release it and require that it completed."""

    def __init__(self, engine: _Engine, request: str, **kwargs) -> None:
        self._engine = engine
        self._request = request
        self._kwargs = kwargs
        self.outcome: dict[str, object] = {}

    def __enter__(self) -> _Held:
        def target() -> None:
            try:
                self.outcome["report"] = run_sta(self._request, **self._kwargs)
            except Exception as exc:
                self.outcome["error"] = exc

        self._thread = threading.Thread(target=target, daemon=True)
        self._thread.start()
        if not self._engine.entered.wait(timeout=30):
            self._engine.release.set()
            self._thread.join(timeout=30)
            pytest.fail(f"the first run never reached openroad: {self.outcome}")
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._engine.release.set()
        self._thread.join(timeout=30)
        assert not self._thread.is_alive()

    @property
    def report(self) -> dict:
        assert "error" not in self.outcome, repr(self.outcome.get("error"))
        return self.outcome["report"]  # type: ignore[return-value]


@contextmanager
def _in_session(
    tmp_path: Path, monkeypatch, *, hold: str, sdf: bool = False
) -> Iterator[tuple[_Held, str, Path]]:
    """Hold the control request's first session at ``hold`` and yield it with
    the variant request and the scratch directory the two share."""
    control, variant = _evidence(tmp_path, monkeypatch, sdf=sdf)
    scratch = _scratch(control, "default")
    engine = _Engine(hold=hold)
    patch_openroad_run(monkeypatch, engine)
    with _Held(engine, control) as held:
        yield held, variant, scratch


@pytest.mark.parametrize("layout", _LAYOUTS)
@pytest.mark.parametrize("multi_corner", [False, True])
@pytest.mark.parametrize("same_request", [False, True])
def test_second_run_on_one_scratch_directory_is_refused(
    tmp_path, monkeypatch, capsys, layout, multi_corner, same_request
):
    """The control is held between writing its first script and reading it
    while the other request starts on the same directory -- the default one
    or a shared ``--work-dir`` -- in single-corner and ``corners[]`` shape,
    as a different request and as the very same one."""
    control, variant = _evidence(
        tmp_path, monkeypatch, multi_corner=multi_corner, same_request=same_request
    )
    scratch = _scratch(control, layout)
    engine = _Engine(hold="script")
    patch_openroad_run(monkeypatch, engine)
    with _Held(engine, control, **_kwargs(layout, control)) as held:
        own = _first_script(scratch, multi_corner).read_bytes()

        assert main(_argv(variant, layout)) == 1

        _assert_refused(capsys, scratch)
        # The refused run never reached the engine and overwrote nothing.
        assert engine.scripts == []
        assert _first_script(scratch, multi_corner).read_bytes() == own

    report = held.report
    corners = _CORNERS if multi_corner else _CORNERS[:1]
    entries = report.get("corners", [report])
    assert report["status"] == "ok"
    # It executed its own script -- alone, once per session -- and reports
    # its own numbers, never the variant's.
    assert engine.scripts[0].encode() == own
    assert all(post_route_sta._PORT_PATHS_BEGIN not in s for s in engine.scripts)
    assert [entry["worst_slack_ns"] for entry in entries] == [
        _SLACK[(corner, False)] for corner in corners
    ]
    assert all("port_paths" not in entry for entry in entries)


def test_held_run_keeps_its_own_metrics_and_sdf(tmp_path, monkeypatch, capsys):
    """Held after its session wrote the metrics and the SDF but before the
    run read them back: the other request's session would have removed the
    SDF and replaced both files with its own."""
    with _in_session(tmp_path, monkeypatch, hold="engine", sdf=True) as (
        held,
        variant,
        scratch,
    ):
        metrics = json.loads((scratch / "top_metrics.json").read_text(encoding="utf-8"))
        sdf = scratch / f"top.{_CORNERS[0]}.sdf"
        assert metrics["timing__setup__ws"] == _SLACK[(_CORNERS[0], False)]
        own = sdf.read_bytes()

        assert main(_argv(variant, "default")) == 1

        _assert_refused(capsys, scratch)
        assert sdf.read_bytes() == own
        assert json.loads(
            (scratch / "top_metrics.json").read_text(encoding="utf-8")
        ) == (metrics)

    report = held.report
    assert report["worst_slack_ns"] == _SLACK[(_CORNERS[0], False)]
    assert report["sdf"]["path"] == f"evidence/.klt/sta/top.{_CORNERS[0]}.sdf"
    assert report["sdf"]["content_hash"] == _sha256_of(scratch / sdf.name)


def test_check_rerun_takes_the_same_ownership_and_matches_once_free(
    tmp_path, monkeypatch, capsys
):
    """``--check --rerun`` runs the analysis, so it is refused the same way
    (exit ``1``, never the ``drifted`` verdict's ``3``) while another run
    owns the directory, and the committed report still matches afterwards."""
    control, _ = _evidence(tmp_path, monkeypatch)
    patch_openroad_run(monkeypatch, _Engine(hold=None))
    committed = _commit(tmp_path, capsys, control)
    scratch = _scratch(control, "default")
    engine = _Engine(hold="script")
    patch_openroad_run(monkeypatch, engine)
    with _Held(engine, control):
        assert main(_argv(control, "default", "--check", committed, "--rerun")) == 1

        _assert_refused(capsys, scratch)
        assert engine.scripts == []

    code, out = _run(capsys, control, "--check", committed, "--rerun")

    assert code == 0
    assert out["status"] == "match" and out["drift"] == []


def test_contention_is_the_plain_error_line_in_text_format(
    tmp_path, monkeypatch, capsys
):
    control, variant = _evidence(tmp_path, monkeypatch)
    engine = _Engine(hold="script")
    patch_openroad_run(monkeypatch, engine)
    with _Held(engine, control):
        assert main(["sta", variant, "--format", "text"]) == 1

        captured = capsys.readouterr()

    assert captured.out == ""
    assert captured.err.startswith("klt sta: output directory ")
    assert "owned by another run" in captured.err


@pytest.mark.parametrize("layout", _LAYOUTS)
def test_run_yields_to_another_process_and_creates_nothing(
    tmp_path, monkeypatch, layout
):
    """A real second process owns the directory: the library entry point
    raises the shared lock error before creating anything, and the same run
    proceeds once that owner is gone."""
    control, _ = _evidence(tmp_path, monkeypatch)
    patch_openroad_run(monkeypatch, _Engine(hold=None))
    scratch = _scratch(control, layout)
    holder = Holder(scratch)
    try:
        with pytest.raises(output_lock.OutputDirLockedError) as info:
            run_sta(control, **_kwargs(layout, control))
    finally:
        holder.release()

    err = info.value
    assert err.code == "outdir_locked"
    assert err.relation == "same"
    assert err.owner_pid == holder.proc.pid
    assert err.directory == output_lock.canonical_dir(scratch)
    assert not scratch.exists()
    assert run_sta(control, **_kwargs(layout, control))["status"] == "ok"


def test_synthesize_reports_a_refused_sta_directory_as_its_own_error(
    tmp_path, monkeypatch
):
    """``klt synthesize`` runs its mapped-netlist STA through ``run_sta``: a
    refused directory must surface as a ``SynthesizeError``, not a traceback."""
    netlist = _write(tmp_path / "top.v", "module top(input clk); endmodule\n")

    def refused(*args, **kwargs):
        raise output_lock.OutputDirLockedError(str(tmp_path / ".klt" / "sta"))

    monkeypatch.setattr(post_route_sta, "run_sta", refused)
    with pytest.raises(
        SynthesizeError, match=r"multicycle_paths\[0\]: output directory"
    ):
        constrained_timing_fields(
            {"multicycle_paths": [{}]},
            netlist_path=netlist,
            hdl_toplevel="top",
            cell_library="sky130_fd_sc_hd",
            corner=_CORNERS[0],
            sta_macros=[],
            pdk_variant=None,
            pdk_root=None,
        )
