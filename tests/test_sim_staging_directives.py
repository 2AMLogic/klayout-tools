"""Trailing comments and ``+`` continuations on file-bearing directives of the
off-host staging closure (issue #10268,
``src/klayout_tools/sim_staging_directives.py``).

Like ``test_sim_staging.py``, whose fixtures these reuse, everything here is
path resolution and line rewriting over files in ``tmp_path``: no network, no
ngspice.
"""

from __future__ import annotations

import pytest

from klayout_tools import sim
from klayout_tools import sim_staging as st
from test_sim_staging import (
    _by_name,
    _job,
    _model_request,
    _model_tree,
    _stage,
    _write,
)


@pytest.mark.parametrize(
    "line, rewritten",
    [
        (".include x.inc $ c", '.include "x.inc" $ c'),
        (".inc x.inc $ c", '.inc "x.inc" $ c'),
        (".Include x.inc ; c", '.Include "x.inc" ; c'),
        (".include x.inc;c", '.include "x.inc";c'),
        ('.include "x.inc" $ c', '.include "x.inc" $ c'),
        ("  .INC x.inc $ ; c", '  .INC "x.inc" $ ; c'),
        (".include x.inc $", '.include "x.inc" $'),
    ],
)
def test_commented_include_is_staged_like_its_plain_form(tmp_path, line, rewritten):
    """`.include x.inc $ c` is the `.include x.inc` card plus a comment. It
    used to be read as one `$`-bearing target the executing host resolves, so
    `x.inc` was never shipped and the job died on the runner."""
    _write(tmp_path, "x.inc", ".param res=1k\n")
    netlist = _write(tmp_path, "tb.spice", f"* tb\n{line}\nR1 a 0 {{res}}\n")

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.includes] == ["x.inc"]
    assert staged.host_resolved_detail == ()
    assert staged.netlist.content == f"* tb\n{rewritten}\nR1 a 0 {{res}}\n"


@pytest.mark.parametrize(
    "line, name",
    [
        ('.include "weird dir/a b;c.spice"', "a b;c.spice"),
        ('.include "weird dir/a b;c.spice" $ c', "a b;c.spice"),
        ('.include "weird dir/a b.spice" ; c', "a b.spice"),
        ('.include "weird dir/O\'Brien; b.spice" $ c', "O'Brien; b.spice"),
        (".include 'weird dir/a'b;c.spice' $ c", "a'b;c.spice"),
    ],
)
def test_quoted_filename_keeps_its_own_comment_markers(tmp_path, line, name):
    """A `;` or a space inside the quotes belongs to the path, comment or
    no comment: the shared comment rule is applied outside the quotes only."""
    _write(tmp_path / "weird dir", name, "* dut\n")
    netlist = _write(tmp_path, "tb.spice", f"{line}\n")

    staged = _stage(netlist)

    assert [item.local_path for item in staged.includes] == [
        str(tmp_path / "weird dir" / name)
    ]
    assert staged.host_resolved_detail == ()


@pytest.mark.parametrize("comment", ["", " $ note", " ; note", " $ it's"])
def test_apostrophe_in_a_bare_filename_does_not_hide_the_comment(tmp_path, comment):
    """A quote opens a quoted argument only where an argument starts. The
    one in `O'Brien.inc` belongs to the name, as ngspice reads it."""
    _write(tmp_path, "O'Brien.inc", ".param res=1k\n")
    netlist = _write(tmp_path, "tb.spice", f".include O'Brien.inc{comment}\n")

    staged = _stage(netlist)

    assert [item.local_path for item in staged.includes] == [
        str(tmp_path / "O'Brien.inc")
    ]
    name = staged.includes[0].staged_name
    assert staged.netlist.content == f'.include "{name}"{comment}\n'
    assert staged.host_resolved_detail == ()


def test_commented_include_inside_a_staged_include_is_staged_too(tmp_path):
    _write(tmp_path / "sub", "leaf.spice", ".subckt leaf a b\n.ends\n")
    _write(
        tmp_path / "sub",
        "mid.spice",
        ".include leaf.spice $ the leaf\n.subckt mid a b\nXl a b leaf\n.ends\n",
    )
    netlist = _write(tmp_path, "tb.spice", ".include sub/mid.spice ; mids\n")

    staged = _stage(netlist)

    assert sorted(item.staged_name for item in staged.includes) == [
        "leaf.spice",
        "mid.spice",
    ]
    mid = next(i for i in staged.includes if i.staged_name == "mid.spice")
    assert mid.content == (
        '.include "leaf.spice" $ the leaf\n.subckt mid a b\nXl a b leaf\n.ends\n'
    )
    assert staged.host_resolved_detail == ()


def test_commented_env_var_include_uses_its_real_target(tmp_path, monkeypatch):
    model = _write(tmp_path / "model", "b.sp", "* local model\n")
    monkeypatch.setenv("INCDIR", str(model.parent))
    netlist = _write(
        tmp_path,
        "tb.spice",
        '.include "$PDK_ROOT/libs.tech/ngspice/foo.spice" $ models\n'
        ".inc ${INCDIR}/b.sp ; models\n",
    )

    staged = _stage(netlist)

    assert [file.local_path for file in staged.includes] == [str(model)]
    assert staged.netlist.content == (
        '.include "$PDK_ROOT/libs.tech/ngspice/foo.spice" $ models\n'
        '.inc "b.sp" ; models\n'
    )
    assert staged.host_resolved_detail == (
        ("$PDK_ROOT/libs.tech/ngspice/foo.spice", "env_var"),
    )


def test_commented_pdk_rooted_include_is_left_verbatim_with_its_comment(tmp_path):
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "models.spice", "* models\n")
    netlist = _write(
        tmp_path, "tb.spice", f'.include "{models}" $ baked into the image\n'
    )

    staged = _stage(netlist, roots=(str(pdk_root),))

    assert staged.includes == ()
    assert staged.netlist.content is None
    assert staged.host_resolved_detail == ((str(models), "pdk_root"),)


def test_commented_include_under_client_pdk_root_is_rewritten_to_env_form(
    tmp_path, monkeypatch
):
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "design.ngspice", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    netlist = _write(tmp_path, "tb.spice", f".include {models} ; baked\n")

    staged = _stage(netlist)

    assert staged.includes == ()
    assert staged.host_resolved_detail == (
        ("$PDK_ROOT/sky130A/design.ngspice", "env_var"),
    )
    assert staged.netlist.content == (
        '.include "$PDK_ROOT/sky130A/design.ngspice" ; baked\n'
    )
    assert str(pdk_root) not in staged.netlist.content


def test_unresolvable_commented_include_names_the_target_without_the_comment(
    tmp_path,
):
    netlist = _write(tmp_path, "tb.spice", ".include missing.inc $ nowhere\n")

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert str(excinfo.value).startswith(
        f"netlist '{netlist}' line 1: `.include` target 'missing.inc' does not "
    )


@pytest.mark.parametrize(
    "deck", [".include $ note\n", ".inc ; note\n", ".lib\n", ".lib\n+ tt\n"]
)
def test_directive_with_no_argument_besides_a_comment_is_left_alone(tmp_path, deck):
    """`.include $ note` is the bare `.include` card plus a comment, not a
    `$` variable for the executing host: it stays verbatim and is reported
    nowhere. A `.lib` line with no argument is left alone, continued or not."""
    netlist = _write(tmp_path, "tb.spice", deck)

    staged = _stage(netlist)

    assert staged.netlist.content is None
    assert staged.includes == ()
    assert staged.host_resolved_detail == ()


@pytest.mark.parametrize(
    "line",
    [".lib {lib} tt ; c", '.lib "{lib}" tt $ c', ".LIB {lib} tt;c"],
)
def test_commented_lib_outside_every_pdk_root_is_refused_at_its_line(
    tmp_path, monkeypatch, line
):
    """The commented form gets its uncommented form's refusal (#4097) instead
    of shipping the submitting host's absolute path."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    netlist = _write(
        tmp_path, "tb.spice", f"* tb\n{line.format(lib=models)}\nR1 a b 1k\n"
    )

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    message = str(excinfo.value)
    assert message.startswith(f"netlist '{netlist}' line 2: `.lib` target")
    assert str(models) in message
    assert "not under $PDK_ROOT" in message


def test_commented_lib_under_client_pdk_root_is_rewritten_to_env_form(
    tmp_path, monkeypatch
):
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "sm141064.ngspice", "* models\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk_root))
    netlist = _write(
        tmp_path, "tb.spice", f".lib {models} efuse ; fuse models\nR1 a b 1k\n"
    )

    staged = _stage(netlist)

    assert staged.netlist.content == (
        '.lib "$PDK_ROOT/sky130A/sm141064.ngspice" efuse ; fuse models\nR1 a b 1k\n'
    )
    assert staged.host_resolved_detail == (
        ("$PDK_ROOT/sky130A/sm141064.ngspice", "env_var"),
    )


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize(
    "directory, comment",
    [('a"b', b""), ("O'Brien", b""), ("source", b"* \xff\n")],
    ids=["double-quote", "apostrophe", "non-utf8"],
)
def test_forwarded_relative_lib_rewrite_errors_name_the_card(
    tmp_path, monkeypatch, backend, directory, comment
):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    source = tmp_path / directory
    _write(source, "pdks/x.lib", ".lib tt\n.param res=1k\n.endl tt\n")
    carrier = source / "mid.inc"
    carrier.write_bytes(b"* mid\n.lib pdks/x.lib tt\n" + comment)
    netlist = _write(source, "body.cir", ".include mid.inc\n")
    with pytest.raises(sim.SimError) as error:
        _job(
            {"models": {"pdk_root": str(source / "pdks")}},
            netlist,
            source,
            backend=backend,
        )
    cause = error.value.__cause__
    assert isinstance(cause, st.IncludeStagingError)
    assert str(error.value) == f"backend '{backend}': {cause}"
    assert all(
        detail in str(cause) for detail in (str(carrier), "line 2", "pdks/x.lib")
    )


def test_commented_lib_forms_keep_their_one_line_meaning(tmp_path, monkeypatch):
    """A forwarded-root target, a `$VAR` target and a section definition read
    exactly as their comment-free lines do; a literal `$PDK_ROOT` is still
    refused."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "m.lib", "* models\n")
    body = (
        f'.lib "{models}" tt{{comment}}\n'
        ".lib $MODELS/x.lib tt{comment}\n"
        ".lib tt{comment}\n"
        ".endl tt{comment}\n"
    )
    plain = _write(tmp_path, "plain.spice", body.format(comment=""))
    commented = _write(tmp_path, "commented.spice", body.format(comment=" $ note"))

    expected = _stage(plain, roots=(str(pdk_root),))
    staged = _stage(commented, roots=(str(pdk_root),))

    assert expected.netlist.content is None
    assert staged.netlist.content is None
    assert staged.host_resolved_detail == expected.host_resolved_detail == ()

    literal = _write(tmp_path, "lit.spice", ".lib $PDK_ROOT/x.lib tt ; corner\n")
    with pytest.raises(st.IncludeStagingError, match="names `\\$PDK_ROOT` literally"):
        _stage(literal, roots=(str(pdk_root),))


@pytest.mark.parametrize("gap", ["", "\n", "* note\n", "$ note\n", "; note\n"])
@pytest.mark.parametrize("target", ["{lib}", '"{lib}"'])
def test_split_lib_is_refused_at_its_starting_line(tmp_path, monkeypatch, gap, target):
    """`.lib <file>` with its `<section>` on a `+` line is the file reference
    split across lines (ngspice folds across blank and comment lines), not a
    section definition. It must not ship with the submitting host's path."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(
        tmp_path / "elsewhere", "local.lib", ".lib tt\n.param res=1k\n.endl tt\n"
    )
    netlist = _write(
        tmp_path,
        "tb.spice",
        f"* tb\n.lib {target.format(lib=models)}\n{gap}+ tt\nR1 a 0 {{res}}\n",
    )

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    message = str(excinfo.value)
    assert message.startswith(f"netlist '{netlist}' line 2: `.lib` names the file")
    assert str(models) in message and "`+` continuation" in message


@pytest.mark.parametrize("card", [".lib\n+\n+ {lib} tt ; c", ".lib {lib}\n+ tt'"])
def test_split_lib_card_is_read_across_its_plus_lines(tmp_path, monkeypatch, card):
    """The file may itself sit on a ``+`` line, and an unbalanced quote on one
    does not excuse the path already read."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    netlist = _write(tmp_path, "tb.spice", f"* tb\n{card.format(lib=models)}\n")

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert str(excinfo.value).startswith(
        f"netlist '{netlist}' line 2: `.lib` names the file '{models}'"
    )


@pytest.mark.parametrize("backend", ["remote", "batch"])
@pytest.mark.parametrize(
    "card",
    [
        '.lib "{lib}"\n+ fast',
        ".lib {lib} ; c\n* note\n+ fast",
        ".lib corners.lib\n+ fast",
        ".lib corners.lib\n+ ; note\n* gap\n+ $ note\n+ fast",
        ".lib\n+ {lib} fast",
    ],
)
def test_split_lib_in_a_staged_model_is_refused_at_its_line(tmp_path, backend, card):
    """A continuation that supplies arguments makes this a split reference."""
    netlist = _model_tree(tmp_path)
    card = card.format(lib=tmp_path / "models/corners.lib")
    top = _write(tmp_path, "models/top.lib", f".lib tt\n{card}\n.endl tt\n")

    with pytest.raises(sim.SimError) as excinfo:
        _job(_model_request(), netlist, tmp_path, backend=backend)

    message = str(excinfo.value)
    assert message.startswith(f"backend '{backend}': models.lib: ")
    assert f"'{top}' line 2" in message and "`.lib`" in message
    assert "ngspice does not load" not in message


def test_split_lib_inside_a_staged_include_names_that_file_and_line(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    mid = _write(tmp_path, "mid.spice", f"* mid\n.lib {models}\n+ tt\n")
    netlist = _write(tmp_path, "tb.spice", ".include mid.spice\n")

    with pytest.raises(st.IncludeStagingError) as excinfo:
        _stage(netlist)

    assert str(excinfo.value).startswith(
        f"netlist '{mid}' line 2: `.lib` names the file"
    )


def test_one_token_lib_that_is_not_a_submit_host_path_stays_verbatim(
    tmp_path, monkeypatch
):
    """A section definition and a relative target keep #4097's verbatim rule
    continued or not, and an absolute path under the forwarded PDK root is
    the executing host's to resolve, exactly as its one-line form is."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    pdk_root = tmp_path / "pdks"
    models = _write(pdk_root / "sky130A", "m.lib", "* models\n")
    _write(tmp_path, "rel.lib", "* relative\n")
    sections = _write(tmp_path, "tb.spice", ".lib tt\n+ 1\n.lib rel.lib\n+ tt\n")
    rooted = _write(tmp_path, "root.spice", f".lib {models}\n+ tt\n")

    assert _stage(sections, roots=(str(pdk_root),)).netlist.content is None
    assert _stage(rooted, roots=(str(pdk_root),)).netlist.content is None


def test_lib_without_continued_arguments_stays_verbatim(tmp_path, monkeypatch):
    """An empty continuation supplies no section argument to a file reference."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    followed = _write(tmp_path, "tb.spice", f".lib {models}\n+ ; note\n.lib tt\n")
    last = _write(tmp_path, "last.spice", f"* tb\n.lib {models}")

    for netlist in (followed, last):
        staged = _stage(netlist)

        assert staged.netlist.content is None


@pytest.mark.parametrize("backend", ["remote", "batch"])
def test_stage_sim_job_stages_a_commented_include_for_either_backend(tmp_path, backend):
    _write(tmp_path, "x.inc", ".param res=1k\n")
    netlist = _write(tmp_path, "tb.spice", ".include x.inc $ params\n")

    job = _job({"models": {"pdk": "sky130A"}}, netlist, tmp_path, backend=backend)

    assert [item.staged_name for item in job.netlist.includes] == ["x.inc"]
    assert job.netlist.host_resolved_detail == ()


@pytest.mark.parametrize("backend", ["remote", "batch"])
@pytest.mark.parametrize("form", ["commented", "split"])
def test_stage_sim_job_surfaces_backend_file_and_line_before_upload(
    tmp_path, monkeypatch, backend, form
):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pdks"))
    models = _write(tmp_path / "elsewhere", "local.lib", "* lib\n")
    directive = {
        "commented": f".lib {models} tt ; c",
        "split": f".lib {models}\n+ tt",
    }[form]
    netlist = _write(tmp_path, "tb.spice", f"* tb\n{directive}\n")

    with pytest.raises(sim.SimError) as excinfo:
        _job({"models": {"pdk": "sky130A"}}, netlist, tmp_path, backend=backend)

    assert str(excinfo.value).startswith(
        f"backend '{backend}': netlist '{netlist}' line 2: `.lib`"
    )


@pytest.mark.parametrize("backend", ["remote", "batch"])
@pytest.mark.parametrize(
    "continuation", ["", "+\n", "+ ; note\n", "+ $ note\n", "+ fast\n"]
)
def test_model_closure_reads_commented_directives_like_their_plain_forms(
    tmp_path, backend, continuation
):
    netlist = _model_tree(tmp_path)
    _write(
        tmp_path,
        "models/top.lib",
        "* top\n"
        f".lib tt ; typical\n{continuation}"
        ".include sub/nested.spice $ shared params\n"
        '.lib "corners.lib" fast ; fast corner\n'
        ".endl tt\n",
    )

    job = _job(_model_request(), netlist, tmp_path, backend=backend)

    names = _by_name(job)
    assert names["top.lib"].content == (
        "* top\n"
        f".lib tt ; typical\n{continuation}"
        '.include "nested.spice" $ shared params\n'
        '.lib "corners.lib" fast ; fast corner\n'
        ".endl tt\n"
    )
    assert {"nested.spice", "common.spice", "corners.lib"} <= set(names)
    assert names["corners.lib"].local_path == str(tmp_path / "models/corners.lib")


def test_model_include_whose_only_argument_is_a_comment_is_refused_by_name(
    tmp_path,
):
    """A staged model closure refuses what it cannot resolve before upload:
    the comment is not a target, so the directive names no file -- no longer
    an "unset environment variable"."""
    netlist = _model_tree(tmp_path)
    _write(tmp_path, "models/top.lib", ".lib tt\n.include $ note\n.endl tt\n")

    with pytest.raises(sim.SimError) as excinfo:
        _job(_model_request(), netlist, tmp_path)

    message = str(excinfo.value)
    assert message.startswith("backend 'batch': models.lib: `.include` in")
    assert "line 2" in message and "names no file" in message


def test_commented_include_leaves_other_lines_and_source_bytes_intact(tmp_path):
    _write(tmp_path, "dut.spice", "* dut\n")
    netlist = tmp_path / "tb.spice"
    deck = (
        b"* tb ; keeps its comment\r\n"
        b'.param x="a ; b" $ not a directive\r\n'
        b".include dut.spice ; the DUT\r\n"
        b"R1 a b 1k\r\n"
    )
    netlist.write_bytes(deck)

    staged = _stage(netlist, capture_bytes=True)

    assert staged.netlist.content == (
        "* tb ; keeps its comment\r\n"
        '.param x="a ; b" $ not a directive\r\n'
        '.include "dut.spice" ; the DUT\r\n'
        "R1 a b 1k\r\n"
    )
    assert staged.netlist.source_bytes == deck
    assert staged.includes[0].content is None
    assert staged.includes[0].local_path == str(tmp_path / "dut.spice")


def test_local_closure_reads_a_commented_include_the_same_way(tmp_path):
    """The local resume-key walker shares the directive rewrite, so a comment
    must not become an unexpandable `$VAR` target there either."""
    from klayout_tools.sim_local_closure import local_closure

    _write(tmp_path, "x.inc", ".param res=1k\n")
    netlist = _write(tmp_path, "tb.spice", ".include x.inc $ c\n")

    staged = local_closure(str(netlist))

    assert [item.staged_name for item in staged.includes] == ["x.inc"]
    assert staged.host_resolved_detail == ()
