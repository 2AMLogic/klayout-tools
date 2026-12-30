"""The input files ``klt`` hands the container launcher for each
OpenROAD invocation (issue #10205): read back off the generated script, the
``KLT_OPENROAD_INPUT_FILES`` value, and its retained record."""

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


def test_input_files_are_distinct_absolute_paths_in_first_seen_order():
    files = ["/w/lib/a.lef", "relative.lef", "/w/lib/b.lef", "", "/w/lib/a.lef"]
    assert mounts.input_files(files) == ("/w/lib/a.lef", "/w/lib/b.lef")


def test_input_files_follow_a_symlinked_input_to_its_target(tmp_path):
    views, real = tmp_path / "views", tmp_path / "real"
    views.mkdir()
    real.mkdir()
    (real / "blk.lef").write_text("VERSION 5.7 ;\n", encoding="utf-8")
    (views / "blk.lef").symlink_to("../real/blk.lef")
    assert mounts.input_files([str(views / "blk.lef")]) == (
        str(views / "blk.lef"),
        str(real / "blk.lef"),
    )


def test_input_files_follow_every_hop_of_a_link_chain(tmp_path):
    """An existing mount may contain any link in the chain, so announce the
    file at every hop. An absolute target is taken as written."""
    first, second, last = (tmp_path / name for name in ("first", "second", "last"))
    for directory in (first, second, last):
        directory.mkdir()
    (last / "blk.lef").write_text("VERSION 5.7 ;\n", encoding="utf-8")
    (second / "blk.lef").symlink_to(last / "blk.lef")
    (first / "blk.lef").symlink_to("../second/blk.lef")
    assert mounts.input_files([str(first / "blk.lef")]) == (
        str(first / "blk.lef"),
        str(second / "blk.lef"),
        str(last / "blk.lef"),
    )


def test_input_files_stop_at_a_link_loop_and_a_dangling_link(tmp_path, monkeypatch):
    loop = tmp_path / "loop"
    loop.mkdir()
    (loop / "a.lef").symlink_to("b.lef")
    (loop / "b.lef").symlink_to("a.lef")
    follow = mounts._follow_first_link
    calls = 0

    def bounded_follow(path):
        nonlocal calls
        calls += 1
        assert calls <= mounts._MAX_LINK_HOPS + 1
        return follow(path)

    monkeypatch.setattr(mounts, "_follow_first_link", bounded_follow)
    assert mounts.input_files([str(loop / "a.lef")]) == (
        str(loop / "a.lef"),
        str(loop / "b.lef"),
    )
    monkeypatch.setattr(mounts, "_follow_first_link", follow)

    gone = tmp_path / "gone"
    gone.mkdir()
    (gone / "blk.lef").symlink_to("../absent/blk.lef")
    assert mounts.input_files([str(gone / "blk.lef")]) == (
        str(gone / "blk.lef"),
        str(tmp_path / "absent" / "blk.lef"),
    )


def test_script_input_files_keep_a_newline_target_on_one_environment_line(tmp_path):
    views = tmp_path / "views"
    views.mkdir()
    target = tmp_path / "macro%0A\nviews" / "blk.lef"
    target.parent.mkdir()
    target.touch()
    link = views / "m.lef"
    link.symlink_to(target)
    script = tmp_path / "stage.tcl"
    script.write_text(f"read_lef {tcl_literal(str(link))}\n", encoding="utf-8")
    files = mounts.script_input_files(str(script))
    assert files == (str(link), str(target))
    assert mounts.input_files_env_value(files).split("\n") == [
        str(link),
        str(tmp_path / "macro%250A%0Aviews" / "blk.lef"),
    ]


def test_input_files_follow_a_symlinked_parent_directory(tmp_path):
    """``route/views -> ../views``: the file is no link, but the container
    reaches it only through one, so the file at the target path is needed too."""
    route, views = tmp_path / "route", tmp_path / "views"
    route.mkdir()
    views.mkdir()
    (views / "macro.lef").write_text("VERSION 5.7 ;\n", encoding="utf-8")
    (route / "views").symlink_to("../views")
    assert mounts.input_files([str(route / "views" / "macro.lef")]) == (
        str(route / "views/macro.lef"),
        str(views / "macro.lef"),
    )


def test_input_files_follow_links_in_parents_and_files_together(tmp_path):
    """A link to a path that itself runs through a linked directory, ending
    at a linked file: every hop is listed, since any one may be the only one
    a mount covers."""
    for name in ("route", "store/v1/views", "real"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "route" / "views").symlink_to("../current/views")
    (tmp_path / "current").symlink_to("store/v1")
    (tmp_path / "store/v1/views/blk.lef").symlink_to("../../../real/blk.lef")
    assert mounts.input_files([str(tmp_path / "route/views/blk.lef")]) == tuple(
        str(tmp_path / name / "blk.lef")
        for name in ("route/views", "current/views", "store/v1/views", "real")
    )


def test_input_files_resolve_dot_dot_after_a_linked_directory(tmp_path):
    """``blk.lef -> hop/../blk.lef``, ``hop`` a link: ``..`` is the parent of
    what ``hop`` names, so the textual collapse (back to ``views``) is not
    what gets listed."""
    for name in ("views", "deep/inner"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "views" / "hop").symlink_to("../deep/inner")
    (tmp_path / "views" / "blk.lef").symlink_to("hop/../blk.lef")
    assert mounts.input_files([str(tmp_path / "views" / "blk.lef")]) == (
        str(tmp_path / "views/blk.lef"),
        str(tmp_path / "deep/blk.lef"),
    )


@pytest.mark.parametrize(
    "char",
    ["\u00a0", "\u2028", "\u3000", "\x1c", "\x85", "\v", "\f"],
    ids=["nbsp", "line-sep", "ideographic", "fs", "nel", "vtab", "formfeed"],
)
def test_script_input_files_keep_odd_whitespace_in_the_word(tmp_path, char):
    """Tcl splits words on the last two characters, which ``tcl_literal``
    escapes. The other characters are already part of the filename."""
    views = tmp_path / f"macro{char}views"
    script = tmp_path / "pnr_top_floorplan.tcl"
    script.write_text(
        f"read_lef {tcl_literal(str(views / 'block.lef'))}\n", encoding="utf-8"
    )
    assert mounts.script_input_files(str(script)) == (str(views / "block.lef"),)
    assert not {"\v", "\f"} & set(tcl_literal(str(views)))


def test_script_input_files_reads_every_input_command(tmp_path):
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
    assert mounts.script_input_files(str(script)) == (
        "/pdk/lib/top__tt.lib",
        str(tmp_path / "my views" / "sram_tt.lib"),
        "/pdk/techlef/top.tlef",
        "/pdk/lef/top.lef",
        "/w/def/top.def",
        "/w/synth/top.v",
        "/w/ext/top.spef",
    )


def test_script_input_files_skip_commands_the_invocation_writes_beside(
    tmp_path,
):
    """``read_db`` of a checkpoint beside the script names the output
    directory the same invocation writes to; a relative path is no
    container-path problem; comments, other commands and mid-line words are
    not inputs."""
    script = tmp_path / "pnr_top_route.tcl"
    script.write_text(
        f"read_db {tcl_literal(str(tmp_path / 'top.odb'))}\n"
        f"read_guides {tcl_literal(str(tmp_path / 'top.guide'))}\n"
        "read_verilog synth/top.v\n"
        "# read_lef /commented/top.lef\n"
        "puts {read_lef /printed/top.lef}\n"
        "if {[catch {read_lef /caught/top.lef} msg]} { puts $msg }\n"
        "write_def /w/out/top.def\n",
        encoding="utf-8",
    )
    assert mounts.script_input_files(str(script)) == ()


def test_script_input_files_name_what_each_read_liberty_deck_includes(
    tmp_path, monkeypatch
):
    views, route = tmp_path / "views", tmp_path / "route"
    views.mkdir()
    route.mkdir()
    fragment, other = views / "arcs.inc", views / "other.inc"
    deck = views / "slow.lib"
    deck.write_text(
        "library (a) { /* include_file(commented.inc); */\n"
        f"include_file(../views/arcs.inc);\n include_file({other});\n}}\n"
    )
    monkeypatch.chdir(route)  # where the engine resolves a relative name
    script = route / "stage.tcl"
    script.write_text(f"read_liberty -corner slow {tcl_literal(str(deck))}\n")

    assert mounts.script_input_files(str(script)) == (
        str(deck),
        str(fragment),
        str(other),
    )
    script.write_text(f"read_lef {tcl_literal(str(deck))}\n")
    assert mounts.script_input_files(str(script)) == (str(deck),)


def test_script_input_files_of_an_unreadable_script(tmp_path):
    assert mounts.script_input_files(str(tmp_path / "absent.tcl")) == ()
    binary = tmp_path / "binary.tcl"
    binary.write_bytes(b"\xff\xfe\x00r\x00e\x00a\x00d")
    assert mounts.script_input_files(str(binary)) == ()


def _live_logs(tmp_path: Path, input_files, repo_root=NO_REPO_ROOT):
    return _openroad_logs._LiveLogs(
        str(tmp_path / "stage.tcl"),
        str(tmp_path / "metrics.json"),
        invocation_id="inputs-test",
        script_hash=None,
        repo_root=repo_root,
        input_files=input_files,
    )


@pytest.fixture
def close_logs():
    made = []

    def make(tmp_path, input_files, repo_root=NO_REPO_ROOT):
        logs = _live_logs(tmp_path, input_files, repo_root)
        made.append(logs)
        return logs

    yield make
    for logs in made:
        for handle in logs.handles.values():
            if handle is not None:
                handle.close()


def test_script_input_files_bind_a_database_read_from_elsewhere(tmp_path):
    """Issue #11364: a ``read_db``/``read_guides`` of a file that is not the
    invocation's own checkpoint -- one outside the directory the script was
    written to -- names a caller's file the container must see."""
    out = tmp_path / "out"
    out.mkdir()
    script = out / "top_eco.tcl"
    database = tmp_path / "routed" / "top_route.odb"
    script.write_text(
        f"read_db {tcl_literal(str(database))}\n"
        f"read_guides {tcl_literal(str(tmp_path / 'routed' / 'top.guide'))}\n"
        f"read_db {tcl_literal(str(out / 'top_cts.odb'))}\n"
        "read_liberty /pdk/lib/top.lib\n",
        encoding="utf-8",
    )
    assert mounts.script_input_files(str(script)) == (
        str(database),
        str(tmp_path / "routed" / "top.guide"),
        "/pdk/lib/top.lib",
    )


def test_wrapper_environment_lists_input_files_one_per_line(tmp_path, close_logs):
    env = close_logs(tmp_path, ("/w/views/a.lef", "/w/my file")).wrapper_environment()
    assert env[mounts.INPUT_FILES_ENV] == "/w/views/a.lef\n/w/my file"


def test_live_logs_reads_input_files_off_its_script_by_default(tmp_path, close_logs):
    (tmp_path / "stage.tcl").write_text(
        f"read_lef {tcl_literal(str(tmp_path / 'views' / 'sram.lef'))}\n"
        f"read_db {tcl_literal(str(tmp_path / 'top.odb'))}\n",
        encoding="utf-8",
    )
    logs = close_logs(tmp_path, None)
    assert logs.input_files == (str(tmp_path / "views/sram.lef"),)
    assert logs.wrapper_environment()[mounts.INPUT_FILES_ENV] == str(
        tmp_path / "views/sram.lef"
    )


def test_wrapper_environment_replaces_an_inherited_value(
    tmp_path, close_logs, monkeypatch
):
    monkeypatch.setenv(mounts.INPUT_FILES_ENV, "/stale")
    env = close_logs(tmp_path, ("/w/views",)).wrapper_environment()
    assert env[mounts.INPUT_FILES_ENV] == "/w/views"


def test_no_input_files_leaves_an_inherited_value_and_records_nothing(
    tmp_path, close_logs, monkeypatch
):
    monkeypatch.setenv(mounts.INPUT_FILES_ENV, "/hand-set")
    logs = close_logs(tmp_path, ())
    env = logs.wrapper_environment()
    assert env[mounts.INPUT_FILES_ENV] == "/hand-set"
    assert mounts.INPUT_FILES_ENV not in logs.record["env_overrides"]


def test_input_file_paths_are_only_passed_to_the_launcher(tmp_path, close_logs):
    """The mount list can include scratch copies of artifact-backed inputs."""
    logs = close_logs(
        tmp_path,
        (str(tmp_path / "views/a.lef"), "/elsewhere", str(tmp_path / "my%0A\nfile")),
        repo_root=str(tmp_path),
    )
    env = logs.wrapper_environment()
    assert env[mounts.INPUT_FILES_ENV] == (
        f"{tmp_path}/views/a.lef\n/elsewhere\n{tmp_path}/my%250A%0Afile"
    )
    assert mounts.INPUT_FILES_ENV not in logs.record["env_overrides"]
    _, final = logs.finish("exited", 0, {})
    assert mounts.INPUT_FILES_ENV not in final["env_overrides"]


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
    assert seen["env"][mounts.INPUT_FILES_ENV] == str(views / "sram.lef")
    assert mounts.INPUT_FILES_ENV not in result.engine_log["env_overrides"]
    assert str(views) not in json.dumps(result.engine_log)


def test_run_openroad_sets_no_input_files_for_a_script_without_inputs(
    tmp_path, monkeypatch
):
    seen = {}
    real_popen = engine.Popen

    def factory(argv, **kwargs):
        seen["env"] = kwargs["env"]
        return real_popen([sys.executable, "-c", "pass"], **kwargs)

    monkeypatch.setattr(engine, "Popen", factory)
    monkeypatch.delenv(mounts.INPUT_FILES_ENV, raising=False)
    script = tmp_path / "pnr_top_route.tcl"
    script.write_text(
        f"read_db {tcl_literal(str(tmp_path / 'top.odb'))}\nexit\n", encoding="utf-8"
    )
    result = engine.run_openroad(
        str(script),
        str(tmp_path / "metrics.json"),
        error_cls=RuntimeError,
        container_id_wait_s=0.0,
    )
    assert mounts.INPUT_FILES_ENV not in seen["env"]
    assert mounts.INPUT_FILES_ENV not in result.engine_log["env_overrides"]
