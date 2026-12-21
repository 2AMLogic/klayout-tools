"""The input directories ``klt`` hands the container launcher for each
OpenROAD invocation (issue #10205): read back off the generated script, the
``KLT_OPENROAD_INPUT_DIRS`` value, and its retained record."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from klayout_tools import _openroad_engine as engine
from klayout_tools import _openroad_input_mounts as mounts
from klayout_tools import _openroad_logs
from klayout_tools._tcl import tcl_literal
from klayout_tools.env_provenance_repo import NO_REPO_ROOT

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_tcl_words_invert_tcl_literal():
    """One word per backslash-escaped path, exactly as written: the
    separators and Tcl specials ``tcl_literal`` escapes come back, and
    unescaped whitespace still separates words."""
    path = "/w/my views/sram [1]#1.lef"
    words = list(mounts.tcl_words(f"-corner tt_025C_1v80 {tcl_literal(path)} # note"))
    assert words == ["-corner", "tt_025C_1v80", path, "#", "note"]
    assert list(mounts.tcl_words("")) == []
    assert list(mounts.tcl_words("  a\\tb  c ")) == ["a\tb", "c"]


def test_input_directories_are_distinct_parents_in_first_seen_order():
    files = ["/w/lib/a.lef", "/w/lib/b.lef", "/w/views/sram.lef", None, ""]
    assert mounts.input_directories(files) == ("/w/lib", "/w/views")


@pytest.mark.parametrize("root_file", ["/top.lef", "/", "//x.lef"])
def test_input_directories_never_hand_over_a_filesystem_root(root_file):
    assert mounts.input_directories([root_file, "/w/top.lef"]) == ("/w",)


def test_input_directories_follow_a_symlinked_input_to_its_target(tmp_path):
    """``views/blk.lef -> ../real/blk.lef``: the link's directory is mounted
    but the container cannot follow it into ``real`` unless that is mounted
    too (issue #10205). The link's own directory stays listed -- the Tcl
    names the link path, which must stay readable."""
    views, real = tmp_path / "views", tmp_path / "real"
    views.mkdir()
    real.mkdir()
    (real / "blk.lef").write_text("VERSION 5.7 ;\n", encoding="utf-8")
    (views / "blk.lef").symlink_to("../real/blk.lef")
    assert mounts.input_directories([str(views / "blk.lef")]) == (
        str(views),
        str(real),
    )


def test_input_directories_follow_every_hop_of_a_link_chain(tmp_path):
    """Each link on the way is resolved by the container, so each hop's
    directory is needed, not just the final target's. An absolute target
    is taken as written."""
    first, second, last = (tmp_path / name for name in ("first", "second", "last"))
    for directory in (first, second, last):
        directory.mkdir()
    (last / "blk.lef").write_text("VERSION 5.7 ;\n", encoding="utf-8")
    (second / "blk.lef").symlink_to(last / "blk.lef")
    (first / "blk.lef").symlink_to("../second/blk.lef")
    assert mounts.input_directories([str(first / "blk.lef")]) == (
        str(first),
        str(second),
        str(last),
    )


def test_input_directories_stop_at_a_link_loop_and_a_dangling_link(tmp_path):
    loop = tmp_path / "loop"
    loop.mkdir()
    (loop / "a.lef").symlink_to("b.lef")
    (loop / "b.lef").symlink_to("a.lef")
    assert mounts.input_directories([str(loop / "a.lef")]) == (str(loop),)

    gone = tmp_path / "gone"
    gone.mkdir()
    (gone / "blk.lef").symlink_to("../absent/blk.lef")
    assert mounts.input_directories([str(gone / "blk.lef")]) == (
        str(gone),
        str(tmp_path / "absent"),
    )


def test_input_directories_never_hand_over_a_link_target_in_the_root(tmp_path):
    (tmp_path / "blk.lef").symlink_to("/blk.lef")
    assert mounts.input_directories([str(tmp_path / "blk.lef")]) == (str(tmp_path),)


def _decoy_layout(tmp_path: Path) -> tuple[Path, Path]:
    """A real directory whose name ends in a newline and continues with the
    absolute path of an unrelated real directory, holding the input -- so
    split at the newline, its tail names ``decoy`` (a stand-in for a
    credentials directory), which holds no input."""
    decoy = tmp_path / "decoy_ssh"
    decoy.mkdir()
    evil = Path(f"{tmp_path}/evil\n{decoy}")
    evil.mkdir(parents=True)
    lef = evil / "m.lef"
    lef.write_text("VERSION 5.7 ;\n", encoding="utf-8")
    return decoy, lef


def test_input_directories_skip_a_directory_whose_name_holds_a_newline(tmp_path):
    decoy, lef = _decoy_layout(tmp_path)
    plain = tmp_path / "views"
    plain.mkdir()
    assert mounts.input_directories([str(lef), str(plain / "ok.lef")]) == (str(plain),)
    # The value a launch would carry never names the decoy.
    value = mounts.input_dirs_env_value(
        mounts.input_directories([str(lef), str(plain / "ok.lef")])
    )
    assert str(decoy) not in value.split("\n")


def test_script_input_directories_skip_a_newline_directory_round_trip(tmp_path):
    """Through the script the Tcl escapes the newline as ``\\n`` and
    :func:`tcl_words` reads it back as a newline -- the directory is then
    skipped, not split into a decoy."""
    decoy, lef = _decoy_layout(tmp_path)
    script = tmp_path / "pnr_top_floorplan.tcl"
    script.write_text(
        f"read_lef {tcl_literal(str(lef))}\n"
        f"read_lef {tcl_literal(str(tmp_path / 'views' / 'ok.lef'))}\n",
        encoding="utf-8",
    )
    assert "\\n" in script.read_text(encoding="utf-8")
    directories = mounts.script_input_directories(str(script))
    assert directories == (str(tmp_path / "views"),)
    assert str(decoy) not in directories


def test_input_directories_skip_a_link_target_directory_with_a_newline(tmp_path):
    decoy, lef = _decoy_layout(tmp_path)
    views = tmp_path / "views"
    views.mkdir()
    (views / "m.lef").symlink_to(lef)
    # The link's own directory is still listed; its unrepresentable target
    # directory is not.
    assert mounts.input_directories([str(views / "m.lef")]) == (str(views),)


def test_input_directories_follow_a_symlinked_parent_directory(tmp_path):
    """``route/views -> ../views``: the file is no link, but the container
    reaches it only through one, so the target directory is needed too."""
    route, views = tmp_path / "route", tmp_path / "views"
    route.mkdir()
    views.mkdir()
    (views / "macro.lef").write_text("VERSION 5.7 ;\n", encoding="utf-8")
    (route / "views").symlink_to("../views")
    assert mounts.input_directories([str(route / "views" / "macro.lef")]) == (
        str(route / "views"),
        str(views),
    )


def test_input_directories_follow_links_in_parents_and_files_together(tmp_path):
    """A link to a path that itself runs through a linked directory, ending
    at a linked file: every hop is listed, since any one may be the only one
    a mount covers."""
    for name in ("route", "store/v1/views", "real"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "route" / "views").symlink_to("../current/views")
    (tmp_path / "current").symlink_to("store/v1")
    (tmp_path / "store/v1/views/blk.lef").symlink_to("../../../real/blk.lef")
    assert mounts.input_directories([str(tmp_path / "route/views/blk.lef")]) == tuple(
        str(tmp_path / name)
        for name in ("route/views", "current/views", "store/v1/views", "real")
    )


def test_input_directories_resolve_dot_dot_after_a_linked_directory(tmp_path):
    """``blk.lef -> hop/../blk.lef``, ``hop`` a link: ``..`` is the parent of
    what ``hop`` names, so the textual collapse (back to ``views``) is not
    what gets listed."""
    for name in ("views", "deep/inner"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "views" / "hop").symlink_to("../deep/inner")
    (tmp_path / "views" / "blk.lef").symlink_to("hop/../blk.lef")
    assert mounts.input_directories([str(tmp_path / "views" / "blk.lef")]) == (
        str(tmp_path / "views"),
        str(tmp_path / "deep"),
    )


@pytest.mark.parametrize(
    "char",
    ["\u00a0", "\u2028", "\u3000", "\x1c", "\x85", "\v", "\f"],
    ids=["nbsp", "line-sep", "ideographic", "fs", "nel", "vtab", "formfeed"],
)
def test_script_input_directories_keep_odd_whitespace_in_the_word(tmp_path, char):
    """Python calls all of these whitespace; splitting on one would name the
    directory above the input's. Tcl splits only on the last two, which
    ``tcl_literal`` therefore escapes."""
    views = tmp_path / f"macro{char}views"
    script = tmp_path / "pnr_top_floorplan.tcl"
    script.write_text(
        f"read_lef {tcl_literal(str(views / 'block.lef'))}\n", encoding="utf-8"
    )
    assert mounts.script_input_directories(str(script)) == (str(views),)
    assert not {"\v", "\f"} & set(tcl_literal(str(views)))


def test_script_input_directories_reads_every_input_command(tmp_path):
    script = tmp_path / "pnr_top_floorplan.tcl"
    script.write_text(
        "read_liberty /pdk/lib/top__tt.lib\n"
        f"read_liberty {tcl_literal(str(tmp_path / 'my views' / 'sram_tt.lib'))}\n"
        "  read_lef /pdk/techlef/top.tlef\n"
        "read_lef /pdk/lef/top.lef\n"
        "read_def -floorplan_initialize /w/def/top.def\n"
        "read_verilog /w/synth/top.v\n"
        "read_spef /w/ext/top.spef\n",
        encoding="utf-8",
    )
    assert mounts.script_input_directories(str(script)) == (
        "/pdk/lib",
        str(tmp_path / "my views"),
        "/pdk/techlef",
        "/pdk/lef",
        "/w/def",
        "/w/synth",
        "/w/ext",
    )


def test_script_input_directories_skip_commands_the_invocation_writes_beside(
    tmp_path,
):
    """``read_db`` names a checkpoint in the output directory the same
    invocation writes to; a relative path is no container-path problem;
    comments, other commands and mid-line words are not inputs."""
    script = tmp_path / "pnr_top_route.tcl"
    script.write_text(
        "read_db /w/out/top.odb\n"
        "read_verilog synth/top.v\n"
        "# read_lef /commented/top.lef\n"
        "puts {read_lef /printed/top.lef}\n"
        "if {[catch {read_lef /caught/top.lef} msg]} { puts $msg }\n"
        "write_def /w/out/top.def\n",
        encoding="utf-8",
    )
    assert mounts.script_input_directories(str(script)) == ()


def test_script_input_directories_of_an_unreadable_script(tmp_path):
    assert mounts.script_input_directories(str(tmp_path / "absent.tcl")) == ()
    binary = tmp_path / "binary.tcl"
    binary.write_bytes(b"\xff\xfe\x00r\x00e\x00a\x00d")
    assert mounts.script_input_directories(str(binary)) == ()


def _live_logs(tmp_path: Path, input_dirs, repo_root=NO_REPO_ROOT):
    return _openroad_logs._LiveLogs(
        str(tmp_path / "stage.tcl"),
        str(tmp_path / "metrics.json"),
        invocation_id="inputs-test",
        script_hash=None,
        repo_root=repo_root,
        input_dirs=input_dirs,
    )


@pytest.fixture
def close_logs():
    made = []

    def make(tmp_path, input_dirs, repo_root=NO_REPO_ROOT):
        logs = _live_logs(tmp_path, input_dirs, repo_root)
        made.append(logs)
        return logs

    yield make
    for logs in made:
        for handle in logs.handles.values():
            if handle is not None:
                handle.close()


def test_wrapper_environment_lists_input_dirs_one_per_line(tmp_path, close_logs):
    env = close_logs(tmp_path, ("/w/views", "/w/my dir")).wrapper_environment()
    assert env[mounts.INPUT_DIRS_ENV] == "/w/views\n/w/my dir"


def test_live_logs_reads_input_dirs_off_its_script_by_default(tmp_path, close_logs):
    (tmp_path / "stage.tcl").write_text(
        f"read_lef {tcl_literal(str(tmp_path / 'views' / 'sram.lef'))}\n"
        "read_db /w/out/top.odb\n",
        encoding="utf-8",
    )
    logs = close_logs(tmp_path, None)
    assert logs.input_dirs == (str(tmp_path / "views"),)
    assert logs.wrapper_environment()[mounts.INPUT_DIRS_ENV] == str(tmp_path / "views")


def test_wrapper_environment_replaces_an_inherited_value(
    tmp_path, close_logs, monkeypatch
):
    monkeypatch.setenv(mounts.INPUT_DIRS_ENV, "/stale")
    env = close_logs(tmp_path, ("/w/views",)).wrapper_environment()
    assert env[mounts.INPUT_DIRS_ENV] == "/w/views"


def test_no_input_dirs_leaves_an_inherited_value_and_records_nothing(
    tmp_path, close_logs, monkeypatch
):
    monkeypatch.setenv(mounts.INPUT_DIRS_ENV, "/hand-set")
    logs = close_logs(tmp_path, ())
    env = logs.wrapper_environment()
    assert env[mounts.INPUT_DIRS_ENV] == "/hand-set"
    assert mounts.INPUT_DIRS_ENV not in logs.record["env_overrides"]


def test_record_normalizes_each_input_dir_like_the_argv_paths(tmp_path, close_logs):
    """The record is committable (issue #6764): a directory inside the
    request's checkout is recorded repo-relative, one outside as
    ``<external>``, one line per directory, while the launch itself gets the
    real host paths."""
    logs = close_logs(
        tmp_path,
        (str(tmp_path / "views"), "/elsewhere", f"{tmp_path}//my dir/"),
        repo_root=str(tmp_path),
    )
    env = logs.wrapper_environment()
    assert env[mounts.INPUT_DIRS_ENV] == (
        f"{tmp_path}/views\n/elsewhere\n{tmp_path}//my dir/"
    )
    assert logs.record["env_overrides"][mounts.INPUT_DIRS_ENV] == (
        "views\n<external>\nmy dir"
    )
    _, final = logs.finish("exited", 0, {})
    assert final["env_overrides"][mounts.INPUT_DIRS_ENV] == (
        "views\n<external>\nmy dir"
    )
    assert "/elsewhere" not in json.dumps(final)


def test_run_openroad_hands_the_script_inputs_to_the_engine_launch(
    tmp_path, monkeypatch
):
    seen = {}
    real_popen = engine.Popen

    def factory(argv, **kwargs):
        seen["env"] = kwargs["env"]
        return real_popen([sys.executable, "-c", "pass"], **kwargs)

    monkeypatch.setattr(engine, "Popen", factory)
    views = tmp_path / "views"
    script = tmp_path / "pnr_top_floorplan.tcl"
    script.write_text(
        f"read_lef {tcl_literal(str(views / 'sram.lef'))}\nexit\n", encoding="utf-8"
    )

    result = engine.run_openroad(
        str(script),
        str(tmp_path / "metrics.json"),
        error_cls=RuntimeError,
        container_id_wait_s=0.0,
    )
    assert seen["env"][mounts.INPUT_DIRS_ENV] == str(views)
    assert result.engine_log["env_overrides"][mounts.INPUT_DIRS_ENV] == "<external>"
    assert str(views) not in json.dumps(result.engine_log)


def test_run_openroad_sets_no_input_dirs_for_a_script_without_inputs(
    tmp_path, monkeypatch
):
    seen = {}
    real_popen = engine.Popen

    def factory(argv, **kwargs):
        seen["env"] = kwargs["env"]
        return real_popen([sys.executable, "-c", "pass"], **kwargs)

    monkeypatch.setattr(engine, "Popen", factory)
    monkeypatch.delenv(mounts.INPUT_DIRS_ENV, raising=False)
    script = tmp_path / "pnr_top_route.tcl"
    script.write_text("read_db /w/out/top.odb\nexit\n", encoding="utf-8")
    result = engine.run_openroad(
        str(script),
        str(tmp_path / "metrics.json"),
        error_cls=RuntimeError,
        container_id_wait_s=0.0,
    )
    assert mounts.INPUT_DIRS_ENV not in seen["env"]
    assert mounts.INPUT_DIRS_ENV not in result.engine_log["env_overrides"]
