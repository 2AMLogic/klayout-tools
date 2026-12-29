"""The script argument ``run_openroad`` hands OpenROAD (issue #11679).

OpenROAD splices its script argument into Tcl source instead of opening it
as a file, so a path holding a space, ``;``, ``$``, ``[`` or ``\\`` fails
inside the engine with a Tcl diagnostic before any script command runs.
``run_openroad`` refuses such a path before launching anything. Nothing here
needs OpenROAD: ``Popen`` is replaced by a recorder, so a regression that
launches anyway fails here instead of relying on the engine.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from helpers.subprocess_fakes import FakePopen, fake_completed, patch_openroad_run
from klayout_tools import _openroad_engine as engine
from klayout_tools import _openroad_io as io
from klayout_tools import _openroad_launch as launch
from klayout_tools import _tcl, post_route_sta_multicycle
from klayout_tools.cli import main
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _base_request,
    _setup_success_env,
    _setup_verilog_success_env,
    _sha256_of,
    _stub_openroad_success,
    _verilog_base_request,
    _write_request,
)
from test_sta_multicycle_run import _mcp_stdout, _stub_openroad_multicycle

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

#: Every character the Tcl parser acts on wherever it appears in a command
#: word, in a directory name of its own: the four the issue reproduced, the
#: backslash, and each word separator -- so no later OpenROAD build can
#: surface one unrefused.
_METACHARACTERS = [" ", "\t", "\n", "\r", "\v", "\f", ";", "$", "[", "\\"]

#: Characters Tcl leaves alone where OpenROAD splices the path (the middle
#: of a command word). Refusing any of them would block a run that works:
#: ``"``/``{`` quote or brace only a word's start, ``}``/``]`` close only
#: what they pair with, ``#`` opens a comment only at a command's start, and
#: words do not separate on a no-break or an ideographic space.
_PLAIN_CHARACTERS = [
    "#",
    "~",
    "+",
    "@",
    "(",
    ")",
    ",",
    "'",
    "&",
    "!",
    "%",
    "^",
    "é",
    "\u00a0",
    "\u3000",
    '"',
    "{",
    "}",
    "]",
]


@pytest.fixture
def launches(monkeypatch):
    """Every argv ``run_openroad`` hands to ``Popen``, each answered with a
    finished, empty run -- so a refusal test asserts the list is empty."""
    seen: list[list[str]] = []

    def popen(argv, **kwargs):
        seen.append(list(argv))
        return FakePopen(fake_completed())

    monkeypatch.setattr(engine, "Popen", popen)
    return seen


def _script(directory: Path, name: str = "sta_top.tcl") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    script = directory / name
    script.write_text('puts "ran"\n', encoding="utf-8")
    return script


def _retained_records(tmp_path):
    return [
        json.loads(path.read_text())
        for path in sorted(tmp_path.glob("**/openroad-logs/*/invocation.json"))
    ]


def _spaced_request_env(tmp_path, monkeypatch):
    """A netlist-mode request whose own directory is named ``a b``, the
    issue's reproduction: the default work directory inherits the space."""
    spaced = tmp_path / "a b"
    spaced.mkdir()
    return _setup_verilog_success_env(spaced, monkeypatch)


def test_tcl_metacharacters_lists_each_distinct_character_in_order():
    assert _tcl.tcl_metacharacters('/clean/path/sta_top.tcl#1~+"{}]') == ""
    assert _tcl.tcl_metacharacters("") == ""
    assert _tcl.tcl_metacharacters("a b$a[b]\\c;d\te") == " $[\\;\t"


def test_check_script_argument_is_an_os_error_naming_the_path_and_characters():
    """``OSError`` is what lets ``run_openroad`` report it through the
    launch-failure path; the hint adds no cause to it."""
    with pytest.raises(launch.ScriptArgumentError) as refused:
        launch.check_script_argument("/x/a b$c/sta_top.tcl")

    assert isinstance(refused.value, OSError)
    assert str(refused.value) == (
        "the script path '/x/a b$c/sta_top.tcl' contains ' ', '$', which "
        "OpenROAD re-evaluates as Tcl in its script argument; keep the run's "
        "files in a directory whose path has no whitespace or Tcl "
        "metacharacters (klt sta: --work-dir DIR; synthesize and "
        "place-and-route: request outputs.dir, as an absolute path when the "
        "request's own directory holds them)"
    )
    assert launch._launch_failure_hint(refused.value) == ""
    launch.check_script_argument('/x/a"b{c}d]e#f/sta_top.tcl')


@pytest.mark.parametrize("character", _METACHARACTERS)
def test_metacharacter_in_script_directory_refuses_before_launch(
    tmp_path, launches, character
):
    script = _script(tmp_path / f"a{character}b" / ".klt" / "sta")
    metrics = str(tmp_path / "metrics.json")

    with pytest.raises(RuntimeError) as refused:
        engine.run_openroad(str(script), metrics, error_cls=RuntimeError)

    assert launches == []
    message = str(refused.value)
    assert message.startswith(f"could not launch openroad: the script path '{script}'")
    assert f"contains {character!r}, which OpenROAD re-evaluates as Tcl" in message
    assert "--work-dir DIR" in message


@pytest.mark.parametrize("name", ["sta_$top.tcl", "sta_top[1].tcl", "sta a.tcl"])
def test_metacharacter_in_script_name_refuses_before_launch(tmp_path, launches, name):
    script = _script(tmp_path, name)

    with pytest.raises(ValueError, match="could not launch openroad"):
        engine.run_openroad(str(script), "metrics.json", error_cls=ValueError)

    assert launches == []


def test_refusal_names_every_offending_character_and_retains_the_record(
    tmp_path, launches
):
    script = _script(tmp_path / "a b$c;d")
    metrics = str(tmp_path / "metrics.json")
    logs: list[dict] = []

    with pytest.raises(LookupError, match=r"contains ' ', '\$', ';',") as refused:
        engine.run_openroad(
            str(script), metrics, error_cls=LookupError, engine_logs=logs
        )

    assert launches == []
    assert str(script) in str(refused.value)
    (record,) = logs
    assert record["outcome"] == "launch_failed"
    assert record["returncode"] is None
    assert record["container_id"] is None
    assert record["argv"] == [
        "openroad",
        "-no_init",
        "-exit",
        "-metrics",
        "<external>",
        "<external>",
    ]
    assert record["script_name"] == "sta_top.tcl"
    assert _retained_records(tmp_path) == [record]
    assert not list(tmp_path.glob("**/container.cid"))


@pytest.mark.parametrize("character", _PLAIN_CHARACTERS)
def test_plain_character_in_script_path_launches_with_the_path_verbatim(
    tmp_path, launches, character
):
    script = _script(tmp_path / f"a{character}b")
    metrics = str(tmp_path / "metrics.json")

    engine.run_openroad(str(script), metrics, error_cls=RuntimeError)

    assert launches == [
        ["openroad", "-no_init", "-exit", "-metrics", metrics, str(script)]
    ]


def test_klt_sta_from_a_spaced_request_directory_refuses_naming_the_path(
    tmp_path, monkeypatch, launches, capsys
):
    request = _spaced_request_env(tmp_path, monkeypatch)

    exit_code = main(["sta", request, "--format", "json"])

    assert exit_code == 1
    assert launches == []
    script = tmp_path / "a b" / ".klt" / "sta" / "sta_top.tcl"
    report = json.loads(capsys.readouterr().err)
    assert report["error"]["command"] == "sta"
    message = report["error"]["message"]
    assert message.startswith(f"could not launch openroad: the script path '{script}'")
    assert "contains ' ', which OpenROAD re-evaluates as Tcl" in message


def test_klt_sta_with_a_plain_work_dir_runs_from_a_spaced_request_directory(
    tmp_path, monkeypatch
):
    """The remedy the refusal names: the scripts go to ``--work-dir`` while
    the request's relative ``verilog`` still resolves from the request's own
    (spaced) directory, and the launch sees the plain path verbatim."""
    request = _spaced_request_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)
    seen: list[list[str]] = []
    stubbed = engine.Popen

    def popen(argv, **kwargs):
        seen.append(list(argv))
        return stubbed(argv, **kwargs)

    monkeypatch.setattr(engine, "Popen", popen)
    work_dir = tmp_path / "scratch"

    report = run_sta(request, work_dir=str(work_dir))

    assert report["status"] == "ok"
    script = work_dir / "sta_top.tcl"
    (argv,) = seen
    assert argv == [
        "openroad",
        "-no_init",
        "-exit",
        "-metrics",
        str(work_dir / "top_metrics.json"),
        str(script),
    ]
    verilog = (tmp_path / "a b" / "top.v").as_posix()
    assert f"read_verilog {verilog.replace(' ', chr(92) + ' ')}" in script.read_text()
    assert (work_dir / "top_metrics.json").exists()
    assert not (tmp_path / "a b" / ".klt").exists()


def test_multicycle_rerun_script_follows_the_same_rule(tmp_path, launches):
    """A rerun script under the same work directory is refused the same way
    before any launch, rather than reaching the engine (issue #11679)."""
    script = tmp_path / "a b" / "sta_top__mcp0.tcl"
    script.parent.mkdir(parents=True)

    with pytest.raises(PostRouteStaError) as refused:
        post_route_sta_multicycle._run_without_session(
            ['puts "ran"'],
            str(script),
            str(tmp_path / "a b" / "top__mcp0_metrics.json"),
            [{"index": 0}],
            has_def=False,
        )

    assert launches == []
    assert str(refused.value).startswith(
        f"could not launch openroad: the script path '{script}'"
    )


def test_script_stem_percent_encodes_metacharacters_and_percent():
    """A script is named after a caller's identifier (``pnr_<top>_<stage>.tcl``,
    ``sta_<input stem>.tcl``); an ordinary name stays byte-for-byte, so every
    existing script name is unchanged, and a Yosys ``$paramod\\...`` top gets
    one OpenROAD can be handed."""
    assert io.script_stem("gcd") == "gcd"
    assert io.script_stem('top#1~+"{}]') == 'top#1~+"{}]'
    assert io.script_stem("a b$c[d\\e;f\tg") == "a%20b%24c%5Bd%5Ce%3Bf%09g"
    # `%` is encoded too, so a literal `%20` never lands on a space's script.
    assert io.script_stem("a%20b") == "a%2520b" != io.script_stem("a b")
    assert io.stage_script_path("/w", "gcd", "route") == "/w/pnr_gcd_route.tcl"
    assert io.stage_script_path("/w", "a b", "route") == "/w/pnr_a%20b_route.tcl"


def test_klt_sta_names_its_script_safely_after_a_netlist_with_a_metacharacter(
    tmp_path, monkeypatch
):
    """The input stem is the caller's: a netlist ``top$x.v`` (a paramod top
    written by ``klt synthesize``) is read by its own name, while the script
    generated from it is launched under an encoded name instead of refused."""
    request = _setup_verilog_success_env(tmp_path, monkeypatch)
    shutil.copyfile(tmp_path / "top.v", tmp_path / "top$x.v")
    request = _write_request(
        tmp_path / "dollar.json", _verilog_base_request(verilog="top$x.v")
    )
    _stub_openroad_success(monkeypatch)
    seen: list[list[str]] = []
    stubbed = engine.Popen

    def popen(argv, **kwargs):
        seen.append(list(argv))
        return stubbed(argv, **kwargs)

    monkeypatch.setattr(engine, "Popen", popen)

    report = run_sta(request)

    assert report["status"] == "ok"
    assert seen[0][-1] == str(tmp_path / ".klt" / "sta" / "sta_top%24x.tcl")
    verilog = (tmp_path / "top$x.v").as_posix().replace("$", "\\$")
    assert f"read_verilog {verilog}" in Path(seen[0][-1]).read_text()


@pytest.mark.parametrize("corner_key", ["corner", "corners"])
def test_refused_netlist_sta_starts_no_openroad_at_all(
    tmp_path, monkeypatch, corner_key
):
    """Neither the analysis nor the ``openroad -version`` probe: through a
    container wrapper the probe alone would start one for a request that can
    only be refused."""
    spaced = tmp_path / "a b"
    spaced.mkdir()
    pdk = {"cell_library": "sky130_fd_sc_hd", corner_key: "tt_025C_1v80"}
    if corner_key == "corners":
        pdk[corner_key] = ["tt_025C_1v80"]
    request = _setup_verilog_success_env(spaced, monkeypatch, pdk=pdk)
    seen: list[list[str]] = []
    real_run = subprocess.run

    def run(cmd, **kwargs):
        if cmd[0] != "openroad":
            return real_run(cmd, **kwargs)
        seen.append(list(cmd))
        return fake_completed(stdout="26Q3-771-gdeadbeef\n")

    def popen(argv, **kwargs):
        seen.append(list(argv))
        return FakePopen(fake_completed())

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(engine, "Popen", popen)

    with pytest.raises(PostRouteStaError, match="could not launch openroad"):
        run_sta(request)

    assert seen == []


def _write_sdf_as_named(monkeypatch):
    """Over the installed stub, write each script's ``write_sdf`` target --
    unquoting ``\\ ``, so a stem holding a space lands under its own name."""
    inner = subprocess.run

    def run(cmd, **kwargs):
        result = inner(cmd, **kwargs)
        if cmd[0] == "openroad" and cmd[1] != "-version":
            for line in Path(cmd[-1]).read_text().splitlines():
                if line.startswith("write_sdf "):
                    target = line.split("-include_typ ", 1)[1].replace("\\ ", " ")
                    Path(target).write_text(f"(DELAYFILE) ; {cmd[-1]}\n")
        return result

    patch_openroad_run(monkeypatch, run)


def test_inputs_that_encode_alike_keep_distinct_outputs_in_one_work_dir(
    tmp_path, monkeypatch
):
    """``chip a.def`` and a literal ``chip%20a.def`` share a work directory
    without sharing a script, a metrics file or an SDF; the SDF and metrics
    keep the DEF's own stem."""
    (tmp_path / "top.spef").write_text("*D_NET clk 0.01\n*END\n", encoding="utf-8")
    _setup_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    _write_sdf_as_named(monkeypatch)
    stems = {"chip%20a": "chip%2520a", "chip a": "chip%20a"}
    reports = {}

    for stem in stems:
        shutil.copyfile(tmp_path / "top.def", tmp_path / f"{stem}.def")
        request = _base_request(**{"def": f"{stem}.def"}, spef="top.spef", sdf=True)
        reports[stem] = run_sta(_write_request(tmp_path / f"{stem}.json", request))

    out_dir = tmp_path / ".klt" / "sta"
    for stem, script_stem in stems.items():
        assert (out_dir / f"sta_{script_stem}.tcl").is_file()
        assert (out_dir / f"{stem}_metrics.json").is_file()
        # The first run's SDF survives the second, byte for byte.
        sdf_file = out_dir / f"{stem}.tt_025C_1v80.sdf"
        assert reports[stem]["sdf"]["content_hash"] == _sha256_of(sdf_file)


def test_multicycle_rerun_of_a_metacharacter_netlist_is_named_safely(
    tmp_path, monkeypatch
):
    feedback = {"from": "ff_fb", "to": "ff_fb", "setup": 4, "hold": 3}
    _setup_verilog_success_env(tmp_path, monkeypatch)
    shutil.copyfile(tmp_path / "top.v", tmp_path / "top$x.v")
    request = _write_request(
        tmp_path / "dollar.json",
        _verilog_base_request(
            verilog="top$x.v",
            constraints={
                "clocks": [{"port": "clk", "period_ns": 2.0}],
                "multicycle_paths": [feedback],
            },
        ),
    )
    _stub_openroad_multicycle(monkeypatch, _mcp_stdout(3, -1, 0.5))

    run_sta(request)

    out_dir = tmp_path / ".klt" / "sta"
    assert sorted(path.name for path in out_dir.glob("*.tcl")) == [
        "sta_top%24x.tcl",
        "sta_top%24x__mcp0.tcl",
    ]
