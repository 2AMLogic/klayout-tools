"""ABC timing capture and mapping working directories on WASI and native Yosys."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import synthesize
from klayout_tools import synthesize_abc_timing as recovery
from klayout_tools.cli.synthesize_cmd import _print_text
from test_synthesize import (
    _GCD_MODULE_STATS,
    _setup_success_env,
    _stub_yosys_success,
)
from test_synthesize_abc_stime_capture import (
    _HELP_ABC,
    _MULTI_REGION_DUMP,
    _NATIVE_YOSYS_V,
    _SINGLE_REGION_BANNER,
    _SINGLE_REGION_DUMP,
    _YOWASP_YOSYS_V,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _capture_stub_yosys(
    monkeypatch, *, abc_log_text, stats_dump, top="gcd", version_line=_YOWASP_YOSYS_V
):
    """A `_stub_yosys_success` variant for engines that lose ABC's stdout (a
    WASI build, by its `yosys -V` line): the captured ABC log carries no
    `stime` line, and the statistics dump lands in the directory the Yosys
    child was spawned with (`cwd=`)."""

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["yosys", "-p", "help abc"]:
            return fake_completed(stdout=_HELP_ABC)
        if cmd[:2] == ["yosys", "-V"]:
            return fake_completed(stdout=version_line)
        if cmd[:2] == ["yosys", "-s"] and ".frontend." in Path(cmd[2]).name:
            return fake_completed(stdout="elaboration\n")

        def write(path, text):
            Path(path).write_text(text, encoding="utf-8")

        cwd = kwargs.get("cwd")
        stats = json.dumps({"modules": {f"\\{top}": _GCD_MODULE_STATS}})
        write(f"{cwd}/gcd_stats.json", stats)
        write(f"{cwd}/gcd_pre_map_stats.json", stats)
        write(f"{cwd}/gcd_synth.v", "// fake mapped netlist\n")
        write(f"{cwd}/gcd_abc.log", abc_log_text)
        if stats_dump is not None:
            write(f"{cwd}/{recovery.ABC_STATS_DUMP_FILENAME}", stats_dump)
        return fake_completed(returncode=0, stdout="run\n")

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)


def _prepared_repo(tmp_path, monkeypatch):
    (tmp_path / ".git").mkdir(exist_ok=True)
    return _setup_success_env(tmp_path, monkeypatch)


def _run_dir_of(report, repo_root):
    path = Path(report["script_path"]["path"] or "")
    if not path.is_absolute():
        path = repo_root / path
    return path.parent


def _record_spawns(monkeypatch) -> list[tuple[list[str], str | None]]:
    """Every `yosys` spawn's `(argv, cwd)` as `synthesize.run_in_group` sees
    it, chained through whatever stub is already installed (the wrap
    `test_synthesize._record_yosys_scripts` uses, issue #1870)."""
    spawns: list[tuple[list[str], str | None]] = []
    inner = synthesize.run_in_group

    def recording(cmd, **kwargs):
        spawns.append((cmd, kwargs.get("cwd")))
        return inner(cmd, **kwargs)

    monkeypatch.setattr(synthesize, "run_in_group", recording)
    return spawns


def _mapping_cwd(spawns, script_stem) -> list[str | None]:
    """The `cwd` of every `yosys -s <script_stem>*.ys` mapping spawn."""
    return [
        cwd
        for cmd, cwd in spawns
        if cmd[:2] == ["yosys", "-s"]
        and os.path.basename(cmd[2]).startswith(script_stem)
    ]


def _native_stub_yosys(monkeypatch, **kwargs):
    """`_stub_yosys_success` behind a native `yosys -V` line and a `help abc`
    that documents the constrained script, so the engine gate alone keeps
    the capture from being staged (issue #9249)."""
    _stub_yosys_success(monkeypatch, **kwargs)
    inner = synthesize.subprocess.run

    def fake_run(cmd, **kwargs):
        if cmd[:3] == ["yosys", "-p", "help abc"]:
            return fake_completed(stdout=_HELP_ABC)
        if cmd[:2] == ["yosys", "-V"]:
            return fake_completed(stdout=_NATIVE_YOSYS_V)
        return inner(cmd, **kwargs)

    monkeypatch.setattr(synthesize.subprocess, "run", fake_run)


def test_run_synthesize_recovers_timing_from_the_statistics_dump(
    tmp_path, monkeypatch, capsys
):
    """The issue's own shape, end to end: WASI-wheel engine, an ABC log
    with the region banner but no `stime` summary, one absolute dump
    record -- `timing` recovers with its reduced precision named, and no
    `timing_unavailable` warning fires."""
    request = _prepared_repo(tmp_path, monkeypatch)
    _capture_stub_yosys(
        monkeypatch,
        abc_log_text=_SINGLE_REGION_BANNER.replace("\\top", "\\gcd"),
        stats_dump=_SINGLE_REGION_DUMP,
    )
    spawns = _record_spawns(monkeypatch)

    report = synthesize.run_synthesize(request)

    timing = report["timing"]
    assert timing["source"] == "abc_stime_stats_file"
    assert timing["wire_load"] is None
    assert timing["wire_load_reported"] is False
    assert timing["critical_path_ps"] == 771
    assert timing["precision_ps"] == 1
    assert timing["delay_target_ps"] is None
    assert timing["regions"] == [{"module": "gcd", "critical_path_ps": 771}]
    assert timing["scope"] == "region_local"

    _print_text(report)
    text = capsys.readouterr().out
    assert "wire_load: unknown" in text and "target: none" in text
    assert "region-local" in text and timing["scope_note"] in text
    assert report["warnings"] == {"total": 0, "by_category": {}, "representatives": []}
    run_dir = _run_dir_of(report, tmp_path)
    assert _mapping_cwd(spawns, "synth_gcd") == [str(run_dir)]
    assert (run_dir / recovery.ABC_STATS_DUMP_FILENAME).is_file()
    assert (run_dir / recovery.ABC_STIME_CAPTURE_SCRIPT).is_file()


@pytest.mark.parametrize("native_fast", [True, False])
def test_fast_mapping_recovers_timing_from_the_dump(tmp_path, monkeypatch, native_fast):
    path = Path(_prepared_repo(tmp_path, monkeypatch))
    request = json.loads(path.read_text())
    request["synthesis"] = {"abc_fast": True}
    request["constraints"] = {"clock_period_ns": 40}
    path.write_text(json.dumps(request))
    monkeypatch.setattr(
        synthesize, "_abc_supports_option", lambda opt: opt != "-fast" or native_fast
    )
    _capture_stub_yosys(
        monkeypatch,
        abc_log_text=_SINGLE_REGION_BANNER.replace("\\top", "\\gcd"),
        stats_dump=_SINGLE_REGION_DUMP,
    )
    spawns = _record_spawns(monkeypatch)

    report = synthesize.run_synthesize(str(path))

    run_dir = _run_dir_of(report, tmp_path)
    assert _mapping_cwd(spawns, "synth_gcd") == [str(tmp_path), str(run_dir)]
    script = (tmp_path / report["script_path"]["path"]).read_text()
    assert (
        "map,-D,40000;cleanup;buffer;upsize,-D,40000;dnsize,-D,40000;stime,-pd -constr "
        in script
    )
    assert report["timing"]["source"] == "abc_stime_stats_file"
    assert report["timing"]["critical_path_ps"] == 771
    assert report["timing"]["delay_target_ps"] == 40000


@pytest.mark.parametrize(
    ("fast", "timeout_s", "stages"),
    [
        ("native", None, [".frontend.ys"]),
        ("inline", 60, [".pre_abc.ys", ".generic_abc.ys"]),
        (None, 60, [".pre_abc.ys", ".generic_abc.ys"]),
    ],
)
def test_split_capture_scripts_omit_the_checkout_path(
    tmp_path, fast, timeout_s, stages
):
    """Yosys splits unquoted paths at whitespace, so each stage has to name
    files relative to its own working directory (#12647)."""
    repo = tmp_path / "chip project"
    run_dir = repo / ".klt/synthesize/run"
    run_dir.mkdir(parents=True)
    script = run_dir / "synth_gcd.ys"
    scripts = synthesize._write_script(
        script_path=str(script),
        sources=[str(repo / "rtl/gcd.v")],
        hdl_toplevel="gcd",
        liberty_path="/pdk/cells.lib",
        stats_path=str(run_dir / "gcd_stats.json"),
        netlist_path=str(run_dir / "gcd_synth.v"),
        constr_path=str(run_dir / "gcd_abc.constr"),
        abc_log_path=str(run_dir / "gcd_abc.log"),
        latch_techmap_path=str(run_dir / "gcd_latch_map.v"),
        pre_map_stats_path=str(run_dir / "gcd_pre_map_stats.json"),
        repo_root=str(repo),
        pdk_root="/pdk",
        abc_fast=fast,
        abc_timeout_s=timeout_s,
        stats_capture=recovery.AbcStatsCapture(None, str(run_dir / "stats.txt")),
    )

    assert Path(scripts.tail) == script.with_suffix(".run.ys")
    for path in run_dir.glob("*.ys"):
        assert str(tmp_path) not in path.read_text()

    first = script.with_suffix(stages[0])
    front = synthesize.run_script_path(str(first))
    assert scripts.frontend == front
    assert "read_verilog -nowb rtl/gcd.v\n" in Path(front).read_text()
    written = [
        line.split()[1]
        for stage in stages
        for line in script.with_suffix(stage).read_text().splitlines()
        if line.startswith("write_rtlil ")
    ]
    tail = Path(scripts.tail).read_text()
    checkpoint = Path(written[-1])
    assert checkpoint.parent == Path(".klt/synthesize/run")
    assert f"read_rtlil {checkpoint.name}\n" in tail
    for line in (
        "techmap -map gcd_latch_map.v",
        "tee -q -o gcd_pre_map_stats.json stat -json -top gcd",
        "tee -q -o gcd_stats.json stat -liberty /pdk/cells.lib -json -top gcd",
        "write_verilog -noattr gcd_synth.v",
    ):
        assert f"{line}\n" in tail
    assert "tee -q -o gcd_abc.log abc -liberty /pdk/cells.lib" in tail
    assert " -constr gcd_abc.constr" in tail
    if timeout_s is None:
        assert " -encfile gcd_fsm.enc\n" in tail


def test_native_engine_keeps_the_repo_root_cwd_and_stages_nothing(
    tmp_path, monkeypatch
):
    """Issue #9249: a native engine's ABC log already carries `stime`, so
    the WASI-only dump is not staged and Yosys runs from the request's repo
    root -- the documented cwd rule a cwd-relative `$readmemh` relies on."""
    request = _prepared_repo(tmp_path, monkeypatch)
    _native_stub_yosys(monkeypatch)
    spawns = _record_spawns(monkeypatch)

    report = synthesize.run_synthesize(request)

    assert report["status"] == "ok"
    assert _mapping_cwd(spawns, "synth_gcd") == [str(tmp_path)]
    run_dir = _run_dir_of(report, tmp_path)
    assert not (run_dir / recovery.ABC_STIME_CAPTURE_SCRIPT).exists()
    assert not (run_dir / recovery.ABC_STATS_DUMP_FILENAME).exists()
    assert report["timing"]["source"] == "abc_stime"
    assert report["warnings"] == {"total": 0, "by_category": {}, "representatives": []}


def test_native_engine_never_reads_a_statistics_dump(tmp_path, monkeypatch):
    """A `stats.txt` beside the run's artifacts belongs to the WASI engine:
    on a native engine whose ABC log lacks `stime` it is not consulted, and
    the plain `timing_unavailable` wording fires."""
    request = _prepared_repo(tmp_path, monkeypatch)
    _native_stub_yosys(monkeypatch, abc_log_lines="")
    inner = synthesize.run_in_group
    dumps: list[Path] = []

    def leaving_a_dump(cmd, **kwargs):
        result = inner(cmd, **kwargs)
        if _mapping_cwd([(cmd, kwargs.get("cwd"))], "synth_gcd"):
            dumps.append(Path(cmd[2]).parent / recovery.ABC_STATS_DUMP_FILENAME)
            dumps[-1].write_text(_SINGLE_REGION_DUMP, encoding="utf-8")
        return result

    monkeypatch.setattr(synthesize, "run_in_group", leaving_a_dump)

    report = synthesize.run_synthesize(request)

    assert len(dumps) == 1 and dumps[0].is_file()
    assert report["timing"] is None
    representative = report["warnings"]["representatives"][0]
    assert representative["category"] == "timing_unavailable"
    assert "statistics dump" not in representative["text"]


def test_run_synthesize_keeps_the_log_authoritative_over_the_dump(
    tmp_path, monkeypatch
):
    """A native-like engine whose captured log *does* carry the full
    precision `stime` line wins over the dump even though both exist --
    including per-region attribution and no `precision_ps` field."""
    from test_synthesize import _ABC_STIME_LINE

    request = _setup_success_env(tmp_path, monkeypatch)
    _capture_stub_yosys(
        monkeypatch,
        abc_log_text=(
            "4.22.1. Extracting gate netlist of module `\\gcd' "
            "to `<abc-temp-dir>/input.blif'..\n" + _ABC_STIME_LINE + "\n"
        ),
        stats_dump=_SINGLE_REGION_DUMP,
    )

    report = synthesize.run_synthesize(request)

    assert report["timing"]["source"] == "abc_stime"
    assert report["timing"]["critical_path_ps"] == 2485.93
    assert "precision_ps" not in report["timing"]


def test_run_synthesize_warns_when_the_dump_cannot_attribute_a_delay(
    tmp_path, monkeypatch
):
    """Multi-region percentage records stay honestly `null`, with the
    capture-aware `timing_unavailable` wording naming both sources."""
    request = _setup_success_env(tmp_path, monkeypatch)
    _capture_stub_yosys(
        monkeypatch,
        abc_log_text=_SINGLE_REGION_BANNER.replace("\\top", "\\gcd") * 2,
        stats_dump=_MULTI_REGION_DUMP,
    )

    report = synthesize.run_synthesize(request)

    assert report["timing"] is None
    representative = report["warnings"]["representatives"][0]
    assert representative["category"] == "timing_unavailable"
    assert "statistics dump cannot attribute a delay" in representative["text"]


def test_stubbed_engines_without_the_help_section_are_unchanged(tmp_path, monkeypatch):
    """The shared hermetic fixture's help fragment carries no constrained
    section, so every pre-#7010 hermetic run keeps the built-in script and
    the log-only timing parse -- no capture is staged at all."""
    request = _prepared_repo(tmp_path, monkeypatch)
    _stub_yosys_success(monkeypatch)

    report = synthesize.run_synthesize(request)

    assert report["timing"]["source"] == "abc_stime"
    run_dir = _run_dir_of(report, tmp_path)
    assert not (run_dir / recovery.ABC_STATS_DUMP_FILENAME).exists()
    assert not (run_dir / recovery.ABC_STIME_CAPTURE_SCRIPT).exists()
