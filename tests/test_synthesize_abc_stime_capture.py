"""ABC statistics-dump timing recovery for `klt synthesize` (issue #7010).

The YoWASP/WASI Yosys wheels run ABC in-process and lose its redirected
stdout entirely, so the `stime -p` summary never reaches the captured ABC
log and `timing` was unconditionally `null`. ABC's own `stime -d` flag
still dumps one record per mapped network to a `stats.txt` beside the ABC
process's working directory, so the recovery stages the engine's *own*
constrained script (parsed from `help abc`) with the `stime` tail widened
to `-pd` and executes Yosys from the run directory.

Only an engine that identifies itself as a WASI build gets that recovery
(issue #9249): its own `yosys -V` line names the toolchain it was built
with. Every other engine keeps Yosys's built-in script, runs from the
request's repo root (cwd-relative `$readmemh` depends on it), and never
reads a statistics dump.

The fixtures below are real captured bytes: the help section verbatim from
the `yowasp-yosys` 0.68.0.0.post1208 wheel (`Yosys 0.68, git sha1
38e001a6f`), the `yosys -V` lines of that wheel, of 0.71.0.0.post1285 and of
a native Yosys 0.67+post, and the statistics dumps the wheel's ABC wrote for
the issue's own 8-bit counter against sky130_fd_sc_hd `tt_025C_1v80` (single
region) and a two-module variant (one absolute record plus the percentage
follow-up record ABC appends for a repeated network name).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import synthesize
from klayout_tools import synthesize_abc_timing as recovery

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: `yosys -p 'help abc'` output, Yosys 0.68 wheel, trimmed to the section
#: block this recovery parses (banner and unrelated options removed; the
#: constrained script and its neighbours are byte-verbatim, including the
#: 10-space body indent the parser unfolds).
_HELP_ABC = """
yosys> help abc

    -script <file>
        use the specified ABC script file instead of the default script.

        if no -script parameter is given, the following scripts are used:

        for -liberty/-genlib without -constr:
          strash; &get -n; &fraig -x; &put; scorr; dc2; dretime; strash;
               &get -n; &dch -f; &nf {D}; &put

        for -liberty/-genlib with -constr:
          strash; &get -n; &fraig -x; &put; scorr; dc2; dretime; strash;
               &get -n; &dch -f; &nf {D}; &put; buffer; upsize {D};
               dnsize {D}; stime -p

        for -lut/-luts (only one LUT size):
          strash; &get -n; &fraig -x; &put; scorr; dc2; dretime; strash;
               dch -f; if; mfs2; lutpack -S 1
"""

#: The constrained script the wheel's help documents, unfolded to one line.
_CTR_SCRIPT = (
    "strash; &get -n; &fraig -x; &put; scorr; dc2; dretime; strash; "
    "&get -n; &dch -f; &nf {D}; &put; buffer; upsize {D}; dnsize {D}; stime -p"
)

#: The single-region statistics dump the wheel's ABC wrote for the issue's
#: 8-bit counter (leading newline, trailing space: ABC's own formatting).
_SINGLE_REGION_DUMP = "\nnetlist 9 8 16 126 771 "

#: The two-module variant: the second region appends a *percentage* record
#: (nodes% area% delay% seconds) directly after the absolute record's
#: trailing space -- the ambiguity that must never be read as a delay.
_MULTI_REGION_DUMP = "\nnetlist 10 9 26 203 756  3.8 1.5 5.7 0.04"

_SINGLE_REGION_BANNER = (
    "4.22.1. Extracting gate netlist of module `\\top' "
    "to `<abc-temp-dir>/input.blif'..\n"
)

#: `yosys -V` as the `yowasp-yosys` wheels print it (captured live from
#: 0.68.0.0.post1208 and 0.71.0.0.post1285, issue #9249): the WASI toolchain
#: the engine was built with is what identifies it to `klt synthesize`.
_YOWASP_YOSYS_V = (
    "Yosys 0.68 (git sha1 38e001a6f, Release, Clang "
    "/workspace/YoWASP/yosys/wasi-sdk-33.0-x86_64-linux/share/cmake/../..//"
    "bin/clang++ 22.1.0)\n"
)
_YOWASP_YOSYS_V_0_71 = (
    "Yosys 0.71 (git sha1 b4c586fd3, Release, Clang "
    "/workspace/YoWASP/yosys/wasi-sdk-33.0-x86_64-linux/share/cmake/../..//"
    "bin/clang++ 22.1.0)\n"
)

#: `yosys -V` of a native build: the Yosys 0.67+post this repo's gf180
#: golden was measured with, naming its host compiler.
_NATIVE_YOSYS_V = (
    "Yosys 0.67+post (git sha1 b8e7da6f40ae8f552c116bf6c359b07c6533e159, "
    "Release, GNU /usr/bin/c++ 13.3.0)\n"
)


def test_parse_constrained_abc_script_reads_the_engines_own_help():
    """The staged script is the engine's documented default, not a copy
    baked into klt -- parsed from real 0.68-wheel help bytes."""
    assert recovery.parse_constrained_abc_script(_HELP_ABC) == _CTR_SCRIPT


def test_parse_constrained_abc_script_ends_at_eof():
    help_text = "for -liberty/-genlib with -constr:\n  map; stime -p"
    assert recovery.parse_constrained_abc_script(help_text) == "map; stime -p"


def test_failed_help_probe_disables_capture_even_with_valid_stdout(monkeypatch):
    monkeypatch.setattr(
        recovery,
        "run_in_group",
        lambda *args, **kwargs: fake_completed(stdout=_HELP_ABC, returncode=1),
    )
    assert recovery._probe_help_abc() == ""


def test_parse_constrained_abc_script_returns_none_without_the_section():
    """An engine whose help does not document the constrained script (the
    pre-stime era, or a reworded future help) disables the capture rather
    than guessing commands."""
    assert recovery.parse_constrained_abc_script("    -dont_use <cell>\n") is None
    assert recovery.parse_constrained_abc_script("") is None


def test_substitute_abc_delay_target_matches_the_documented_rules():
    """`help abc` documents both substitutions: `{D}` -> `-D <ps>` (or the
    empty string), and `dretime` -> `dretime; retime -o {D}` only when a
    target is set."""
    assert (
        recovery.substitute_abc_delay_target(_CTR_SCRIPT, None)
        == "strash; &get -n; &fraig -x; &put; scorr; dc2; dretime; strash; "
        "&get -n; &dch -f; &nf ; &put; buffer; upsize ; dnsize ; stime -p"
    )
    assert recovery.substitute_abc_delay_target(_CTR_SCRIPT, 1000) == (
        "strash; &get -n; &fraig -x; &put; scorr; dc2; dretime; "
        "retime -o -D 1000; strash; &get -n; &dch -f; &nf -D 1000; &put; "
        "buffer; upsize -D 1000; dnsize -D 1000; stime -p"
    )


def test_widen_stime_to_dump_requires_the_documented_tail():
    widened = recovery.widen_stime_to_dump(_CTR_SCRIPT)
    assert widened is not None and widened.endswith("stime -pd")
    assert widened.count("stime -") == 1
    assert recovery.widen_stime_to_dump("strash; map") is None
    assert recovery.widen_stime_to_dump("stime -p; stime -p") is None


def test_parse_abc_stats_dump_accepts_only_absolute_records():
    """Real wheel bytes: one absolute record parses with its integer
    delay; the two-region dump's percentage follow-up makes the whole dump
    ambiguous (`None`, never a ratio misread as picoseconds)."""
    assert recovery.parse_abc_stats_dump(_SINGLE_REGION_DUMP) == [
        recovery.AbcStatsRecord("netlist", 771)
    ]
    assert recovery.parse_abc_stats_dump(_MULTI_REGION_DUMP) is None
    assert recovery.parse_abc_stats_dump("") == []
    assert recovery.parse_abc_stats_dump("netlist 9 8 16 126") is None
    assert recovery.parse_abc_stats_dump("garbage") is None


@pytest.mark.parametrize("target_ps", [None, 771])
def test_read_abc_stats_timing_shapes_the_single_region_case(tmp_path, target_ps):
    abc_log = tmp_path / "top_abc.log"
    abc_log.write_text(_SINGLE_REGION_BANNER + "no stime line at all\n")
    dump = tmp_path / "stats.txt"
    dump.write_text(_SINGLE_REGION_DUMP)

    timing = recovery.read_abc_stats_timing(str(abc_log), str(dump), target_ps)

    assert timing == {
        "source": "abc_stime_stats_file",
        "wire_load": None,
        "critical_path_ps": 771,
        "precision_ps": 1,
        "delay_target_ps": target_ps,
        "regions": [{"module": "top", "critical_path_ps": 771}],
    }


def test_read_abc_stats_timing_rejects_every_ambiguous_case(tmp_path):
    abc_log = tmp_path / "top_abc.log"
    abc_log.write_text(_SINGLE_REGION_BANNER)
    dump = tmp_path / "stats.txt"

    dump.write_text(_MULTI_REGION_DUMP)
    assert recovery.read_abc_stats_timing(str(abc_log), str(dump), None) is None

    abc_log.write_text(_SINGLE_REGION_BANNER + _SINGLE_REGION_BANNER)
    dump.write_text(_SINGLE_REGION_DUMP)
    assert recovery.read_abc_stats_timing(str(abc_log), str(dump), None) is None

    assert (
        recovery.read_abc_stats_timing(str(abc_log), str(tmp_path / "gone"), None)
        is None
    )

    abc_log.unlink()
    assert recovery.read_abc_stats_timing(str(abc_log), str(dump), None) is None
    assert recovery.read_abc_stats_timing(None, str(dump), None) is None


def _patch_version(monkeypatch, version_line):
    monkeypatch.setattr(recovery, "_probe_yosys_version", lambda: version_line)


def _patch_wasi_engine(monkeypatch):
    _patch_version(monkeypatch, _YOWASP_YOSYS_V)


def _patch_help(monkeypatch, text):
    """The help a WASI engine documents -- the only kind the capture applies
    to (issue #9249)."""
    _patch_wasi_engine(monkeypatch)
    monkeypatch.setattr(recovery, "_probe_help_abc", lambda: text)


@pytest.mark.parametrize("version_line", [_YOWASP_YOSYS_V, _YOWASP_YOSYS_V_0_71])
def test_wasi_engine_is_identified_by_its_own_version_line(monkeypatch, version_line):
    _patch_version(monkeypatch, version_line)
    assert recovery.yosys_loses_abc_stdout() is True


@pytest.mark.parametrize(
    "version_line",
    [_NATIVE_YOSYS_V, "Yosys 0.68 (git sha1 38e001a6f)\n", ""],
)
def test_every_other_engine_reads_as_native(monkeypatch, version_line):
    """A native build names its host compiler; a version line naming no
    toolchain at all identifies nothing. Both read as native."""
    _patch_version(monkeypatch, version_line)
    assert recovery.yosys_loses_abc_stdout() is False


@pytest.mark.parametrize("failure", ["nonzero", "timeout", "oserror"])
def test_an_unprobed_yosys_reads_as_native(monkeypatch, failure):
    """Fail closed: a `yosys` that exits non-zero (even printing the WASI
    line), times out, or cannot be launched is never taken for WASI."""

    def fail(cmd, **kwargs):
        assert cmd == ["yosys", "-V"]
        if failure == "timeout":
            raise subprocess.TimeoutExpired(cmd, 1)
        if failure == "oserror":
            raise OSError("no yosys")
        return fake_completed(stdout=_YOWASP_YOSYS_V, returncode=1)

    monkeypatch.setattr(recovery, "run_in_group", fail)
    assert recovery.yosys_loses_abc_stdout() is False


def test_version_probe_requests_dash_v_from_the_bare_yosys(monkeypatch):
    """The probe asks the same `yosys` the mapping run spawns."""
    seen = []

    def probe(cmd, **kwargs):
        seen.append(cmd)
        return fake_completed(stdout=_YOWASP_YOSYS_V)

    monkeypatch.setattr(recovery, "run_in_group", probe)
    assert recovery.yosys_loses_abc_stdout() is True
    assert seen == [["yosys", "-V"]]


def test_plan_stages_the_engine_script_and_clears_a_stale_dump(tmp_path, monkeypatch):
    _patch_help(monkeypatch, _HELP_ABC)
    stale = tmp_path / recovery.ABC_STATS_DUMP_FILENAME
    stale.write_text("netlist 1 1 1 1 1 ")

    capture = recovery.plan_abc_stats_capture(
        str(tmp_path),
        constrained=True,
        user_script=None,
        abc_fast=None,
        delay_target_ps=None,
    )

    assert capture is not None
    assert not stale.exists()
    assert capture.stats_path == str(tmp_path / recovery.ABC_STATS_DUMP_FILENAME)
    staged = Path(capture.staged_script_path)
    assert staged == tmp_path / recovery.ABC_STIME_CAPTURE_SCRIPT
    assert staged.read_text(encoding="utf-8") == (
        "strash; &get -n; &fraig -x; &put; scorr; dc2; dretime; strash; "
        "&get -n; &dch -f; &nf ; &put; buffer; upsize ; dnsize ; stime -pd\n"
    )


def test_plan_declines_every_case_it_cannot_preserve(tmp_path, monkeypatch):
    _patch_help(monkeypatch, _HELP_ABC)
    kwargs = {
        "constrained": True,
        "user_script": None,
        "abc_fast": None,
        "delay_target_ps": None,
    }
    assert recovery.plan_abc_stats_capture(str(tmp_path), **kwargs) is not None
    assert (
        recovery.plan_abc_stats_capture(
            str(tmp_path), **{**kwargs, "user_script": "map.abc"}
        )
        is None
    )
    assert (
        recovery.plan_abc_stats_capture(
            str(tmp_path), **{**kwargs, "abc_fast": "native", "constrained": False}
        )
        is None
    )
    assert (
        recovery.plan_abc_stats_capture(
            str(tmp_path), **{**kwargs, "constrained": False}
        )
        is None
    )
    spaced = tmp_path / "has space"
    spaced.mkdir()
    assert recovery.plan_abc_stats_capture(str(spaced), **kwargs) is None
    _patch_help(monkeypatch, "no constrained section here")
    assert recovery.plan_abc_stats_capture(str(tmp_path), **kwargs) is None


def test_plan_declines_a_native_engine_and_stages_nothing(tmp_path, monkeypatch):
    """Issue #9249: the dump is a fallback for WASI engines alone, so a
    native engine that documents the constrained script still stages
    nothing -- either form -- and leaves the run directory as it found it."""
    _patch_help(monkeypatch, _HELP_ABC)
    _patch_version(monkeypatch, _NATIVE_YOSYS_V)
    kwargs = {
        "constrained": True,
        "user_script": None,
        "abc_fast": None,
        "delay_target_ps": None,
    }
    stale = tmp_path / recovery.ABC_STATS_DUMP_FILENAME
    stale.write_text(_SINGLE_REGION_DUMP)

    assert recovery.plan_abc_stats_capture(str(tmp_path), **kwargs) is None
    assert (
        recovery.plan_abc_stats_capture(
            str(tmp_path), **{**kwargs, "abc_fast": "inline"}
        )
        is None
    )
    assert not (tmp_path / recovery.ABC_STIME_CAPTURE_SCRIPT).exists()
    assert stale.read_text() == _SINGLE_REGION_DUMP


def test_plan_asks_the_engine_only_once_the_run_is_eligible(tmp_path, monkeypatch):
    """The version probe is the one spawn this adds, so it comes last: a run
    that declines on its own terms -- a user script, an unconstrained run,
    an engine whose help documents no constrained script -- never asks."""
    asked = []
    monkeypatch.setattr(
        recovery,
        "_probe_yosys_version",
        lambda: asked.append("-V") or _YOWASP_YOSYS_V,
    )
    monkeypatch.setattr(
        recovery, "_probe_help_abc", lambda: "no constrained section here"
    )
    kwargs = {
        "constrained": True,
        "user_script": None,
        "abc_fast": None,
        "delay_target_ps": None,
    }

    assert (
        recovery.plan_abc_stats_capture(
            str(tmp_path), **{**kwargs, "user_script": "map.abc"}
        )
        is None
    )
    assert (
        recovery.plan_abc_stats_capture(
            str(tmp_path), **{**kwargs, "constrained": False}
        )
        is None
    )
    assert recovery.plan_abc_stats_capture(str(tmp_path), **kwargs) is None
    assert asked == []

    monkeypatch.setattr(recovery, "_probe_help_abc", lambda: _HELP_ABC)
    assert recovery.plan_abc_stats_capture(str(tmp_path), **kwargs) is not None
    assert (
        recovery.plan_abc_stats_capture(
            str(tmp_path), **{**kwargs, "abc_fast": "inline"}
        )
        is not None
    )
    assert asked == ["-V", "-V"]


@pytest.mark.parametrize("fast", ["native", "inline"])
def test_fast_plan_clears_the_dump_without_staging_a_script(
    tmp_path, monkeypatch, fast
):
    _patch_wasi_engine(monkeypatch)
    stale = tmp_path / recovery.ABC_STATS_DUMP_FILENAME
    stale.write_text(_SINGLE_REGION_DUMP)

    capture = recovery.plan_abc_stats_capture(
        str(tmp_path),
        constrained=True,
        user_script=None,
        abc_fast=fast,
        delay_target_ps=771,
    )

    assert capture == recovery.AbcStatsCapture(None, str(stale))
    assert not stale.exists()
    assert not (tmp_path / recovery.ABC_STIME_CAPTURE_SCRIPT).exists()


@pytest.mark.parametrize(
    "blocked_name",
    [recovery.ABC_STIME_CAPTURE_SCRIPT, recovery.ABC_STATS_DUMP_FILENAME],
)
def test_plan_declines_capture_if_run_files_cannot_be_prepared(
    tmp_path, monkeypatch, blocked_name
):
    _patch_help(monkeypatch, _HELP_ABC)
    blocked = tmp_path / blocked_name
    blocked.mkdir()

    capture = recovery.plan_abc_stats_capture(
        str(tmp_path),
        constrained=True,
        user_script=None,
        abc_fast=None,
        delay_target_ps=None,
    )

    assert capture is None
    assert blocked.is_dir()


def test_write_script_emits_absolute_run_lines_for_the_capture(tmp_path, monkeypatch):
    """In-repo form: the commit script keeps issue #1844's repo-relative
    paths (and names the staged `-script`), while the runnable sibling the
    caller executes from the run directory carries absolute paths."""
    _patch_help(monkeypatch, _HELP_ABC)
    capture = recovery.plan_abc_stats_capture(
        str(tmp_path),
        constrained=True,
        user_script=None,
        abc_fast=None,
        delay_target_ps=None,
    )
    liberty = tmp_path / "cells.lib"
    liberty.write_text("liberty stub\n")
    source = tmp_path / "gcd.v"
    source.write_text("module gcd(); endmodule\n")

    returned = synthesize._write_script(
        script_path=str(tmp_path / "synth_gcd.ys"),
        sources=[str(source)],
        hdl_toplevel="gcd",
        liberty_path=str(liberty),
        stats_path=str(tmp_path / "gcd_stats.json"),
        netlist_path=str(tmp_path / "gcd_synth.v"),
        constr_path=str(tmp_path / "gcd_abc.constr"),
        abc_log_path=str(tmp_path / "gcd_abc.log"),
        repo_root=str(tmp_path),
        stats_capture=capture,
    )

    run_path = synthesize.run_script_path(str(tmp_path / "synth_gcd.ys"))
    assert returned == run_path
    commit = Path(tmp_path / "synth_gcd.ys").read_text(encoding="utf-8")
    run = Path(run_path).read_text(encoding="utf-8")
    assert f"-script {capture.staged_script_path}" in run
    assert "read_verilog -nowb gcd.v" in commit
    assert f"read_verilog -nowb {source}" in run
    assert "stats.txt" not in commit and "stats.txt" not in run
