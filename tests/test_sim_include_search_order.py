"""Staging and closure reporting follow ngspice's include search order (#10229)."""

from __future__ import annotations

import os

import pytest

from helpers.sim_include_search_fixtures import _siblings, _stage, _tree, _write
from klayout_tools import sim_staging as st
from klayout_tools.sim import SimError


def _chain(tmp_path):
    """tb.cir -> a/mid.cir -> b/leaf.cir -> inner.cir, with a copy of
    ``inner.cir`` beside the netlist, beside ``mid`` and beside ``leaf``."""
    netlist = _write(tmp_path, "tb.cir", '.include "a/mid.cir"\n')
    _write(tmp_path, "a/mid.cir", '.include "../b/leaf.cir"\n')
    _write(tmp_path, "b/leaf.cir", '.include "inner.cir"\n')
    for name in ("inner.cir", "a/inner.cir", "b/inner.cir"):
        _write(tmp_path, name, f"* {name}\n")
    return netlist


def _by_name(staged):
    return {item.staged_name: item for item in staged.files}


def test_stager_takes_the_copy_beside_the_netlist_over_the_carriers(tmp_path):
    """The netlist's directory is read before the fragment's, so the
    deck-side ``deep/inner.cir`` is the one simulated -- and staged."""
    body = _tree(tmp_path)

    staged = _stage(body)

    inner = _by_name(staged)["inner.cir"]
    assert inner.local_path == str(tmp_path / "deep" / "inner.cir")
    assert len(staged.includes) == 3  # frag, the deck-side inner, common


def test_stager_stages_a_nested_target_that_exists_only_beside_the_netlist(tmp_path):
    """Before the rule, the stager looked beside the fragment only and
    refused the closure; ngspice finds ``common.cir`` beside the netlist."""
    body = _tree(tmp_path)

    staged = _stage(body)

    common = _by_name(staged)["common.cir"]
    assert common.local_path == str(tmp_path / "common.cir")


def test_stager_searches_the_directories_read_so_far_in_read_order(tmp_path):
    """Each copy is reached only once the directories read before it hold
    none: beside the netlist, beside ``mid`` (read before ``leaf``), then
    beside ``leaf`` itself."""
    netlist = _chain(tmp_path)

    def staged_inner():
        return _by_name(_stage(netlist))["inner.cir"].local_path

    assert staged_inner() == str(tmp_path / "inner.cir")
    os.remove(tmp_path / "inner.cir")
    assert staged_inner() == str(tmp_path / "a" / "inner.cir")
    os.remove(tmp_path / "a" / "inner.cir")
    assert staged_inner() == str(tmp_path / "b" / "inner.cir")
    os.remove(tmp_path / "b" / "inner.cir")
    with pytest.raises(st.IncludeStagingError, match="b/leaf.cir"):
        _stage(netlist)


def test_stager_searches_a_directory_an_earlier_sibling_include_brought(tmp_path):
    """Not a stack: ``x/sibling.cir`` is read before ``a/b.cir``, so ``x/``
    is searched for ``b.cir``'s include before ``b.cir``'s own directory."""
    netlist = _siblings(tmp_path, carrier_last=True)

    staged = _stage(netlist)

    assert _by_name(staged)["inner.cir"].local_path == str(tmp_path / "x" / "inner.cir")


def test_stager_ignores_a_directory_a_later_sibling_include_brings(tmp_path):
    netlist = _siblings(tmp_path, carrier_last=False)
    os.remove(tmp_path / "a" / "inner.cir")

    with pytest.raises(st.IncludeStagingError, match="a/b.cir"):
        _stage(netlist)


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("later_copy", [False, True])
def test_stager_searches_the_directory_of_a_repeated_include(
    tmp_path, backend, later_copy
):
    body = _write(
        tmp_path,
        "body.cir",
        ".include a/common.cir\n.include b/common.cir\n.include c/bias.cir\n"
        ".include params.cir\n"
        "V1 d 0 1\nXR d 0 dut\n.subckt dut a b\nR1 a b {RVAL}\n.ends\n",
    )
    common = _write(tmp_path, "a/common.cir", "* common\n")
    params = _write(tmp_path, "b/params.cir", ".param RVAL=1k\n")
    (params.parent / "common.cir").symlink_to(common)
    bias = _write(tmp_path, "c/bias.cir", "* bias\n")
    if later_copy:
        _write(tmp_path, "c/params.cir", ".param RVAL=2k\n")

    job = st.stage_sim_job(
        {},
        str(body),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend=backend,
    )

    assert [item.source_path for item in job.netlist.includes] == [
        str(common),
        str(bias),
        str(params),
    ]
    assert job.netlist.netlist.content.count('.include "common.cir"') == 2


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("params_dir", ["c", "shared", "shared/sub"])
def test_repeated_include_in_symlinked_library(tmp_path, backend, params_dir):
    body = _write(
        tmp_path, "body.cir", ".include a/common.cir\n.lib lib/alias.lib tt\n"
    )
    common = _write(tmp_path, "a/common.cir", "* common\n")
    bias = ".include c/bias.cir\n" if params_dir == "c" else ""
    library = _write(
        tmp_path,
        "shared/models.lib",
        f".lib tt\n.include sub/common.cir\n{bias}.include params.cir\n.endl tt\n",
    )
    _write(tmp_path, "c/bias.cir", "* bias\n")
    _write(tmp_path, "lib/sub/params.cir", ".param RVAL=2k\n")
    params = _write(tmp_path, f"{params_dir}/params.cir", ".param RVAL=1k\n")
    for sub in ("lib/sub", "shared/sub"):
        directory = tmp_path / sub
        directory.mkdir(exist_ok=True)
        (directory / "common.cir").symlink_to(common)
    alias = tmp_path / "lib/alias.lib"
    alias.symlink_to(library)

    job = st.stage_sim_job(
        {},
        str(body),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend=backend,
    )

    files = _by_name(job)
    assert files["params.cir"].source_path == str(params)
    assert files["alias.lib"].source_path == str(alias)
    assert '.include "common.cir"' in files["alias.lib"].content


def test_link_directory_is_not_a_fallback_for_a_library_include(tmp_path):
    body = _write(tmp_path, "body.cir", ".lib lib/alias.lib tt\n")
    library = _write(
        tmp_path, "shared/models.lib", ".lib tt\n.include only.inc\n.endl tt\n"
    )
    _write(tmp_path, "lib/only.inc", "* beside the symlink only\n")
    (tmp_path / "lib/alias.lib").symlink_to(library)

    with pytest.raises(st.IncludeStagingError, match=r"lib/alias\.lib' line 2"):
        _stage(body)


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize(
    ("root", "target"),
    [
        *((".", f"b{char}b") for char in "\t &',;<>\\{"),
        ("p,q", "bb"),  # an ancestor of the netlist
        (".", "sub"),  # found through "b b/", which first.cir brought
        (".", "b b/../bb"),
    ],
)
def test_stager_skips_a_repeated_include_directory_ngspice_drops(
    tmp_path, backend, root, target
):
    """Local ngspice 47 loads ``c/params.cir`` for each of these decks, or finds
    no ``params.cir`` once that copy is gone."""
    top = tmp_path / root
    first = '.include "b b/first.cir"\n' if target == "sub" else ""
    body = _write(
        top,
        "body.cir",
        f'.include a/common.cir\n{first}.include "{target}/common.cir"\n'
        ".include c/bias.cir\n.include params.cir\n",
    )
    common = _write(top, "a/common.cir", "* common\n")
    _write(top, "b b/first.cir", "* first\n")
    _write(top, "c/bias.cir", "* bias\n")
    later = _write(top, "c/params.cir", ".param RVAL=2k\n")
    directory = "b b/sub" if target == "sub" else target
    params = _write(top, f"{directory}/params.cir", ".param RVAL=1k\n")
    (params.parent / "common.cir").symlink_to(common)

    def staged_params():
        job = st.stage_sim_job(
            {},
            str(body),
            request_dir=str(top),
            netlist_staged_name="netlist.cir",
            backend=backend,
        )
        return _by_name(job)["params.cir"].source_path

    assert staged_params() == str(later)
    os.remove(later)
    with pytest.raises(SimError, match="'params.cir' does not resolve"):
        staged_params()


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("char", ["\x16", "\x1b"])
def test_stager_refuses_a_repeated_include_directory_it_cannot_reproduce(
    tmp_path, backend, char
):
    body = _write(
        tmp_path,
        "body.cir",
        f'.include a/common.cir\n.include "b{char}b/common.cir"\n.include params.cir\n',
    )
    common = _write(tmp_path, "a/common.cir", "* common\n")
    params = _write(tmp_path, f"b{char}b/params.cir", ".param RVAL=1k\n")
    (params.parent / "common.cir").symlink_to(common)

    with pytest.raises(SimError, match="cannot reproduce ngspice's sourcepath search"):
        st.stage_sim_job(
            {},
            str(body),
            request_dir=str(tmp_path),
            netlist_staged_name="netlist.cir",
            backend=backend,
        )


def test_staged_closure_is_reported_breadth_first(tmp_path):
    """The walk is depth-first now; the reported order is what it was."""
    netlist = _write(
        tmp_path, "tb.cir", '.include "a.cir"\n.include "b.cir"\n.include "c.cir"\n'
    )
    _write(tmp_path, "a.cir", '.include "d.cir"\n')
    for name in ("b.cir", "c.cir", "d.cir"):
        _write(tmp_path, name, f"* {name}\n")

    staged = _stage(netlist)

    assert [item.staged_name for item in staged.includes] == [
        "a.cir",
        "b.cir",
        "c.cir",
        "d.cir",
    ]


def test_staged_closure_reports_the_file_ngspice_loads(tmp_path):
    body = _tree(tmp_path)

    closure = st.netlist_closure({}, str(body), repo_root=str(tmp_path))

    assert [entry["path"] for entry in closure] == [
        "body.cir",
        "sub/frag.cir",
        "deep/inner.cir",
        "common.cir",
    ]


def test_model_dependency_follows_the_same_order(tmp_path):
    """A model library's own ``.include`` is searched the same way: the copy
    beside the outer library, not the one beside the carrying model file."""
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "models/top.lib", '.include "sub/nested.spice"\n')
    _write(tmp_path, "models/sub/nested.spice", '.include "common.spice"\n')
    _write(tmp_path, "models/common.spice", "* outer\n")
    _write(tmp_path, "models/sub/common.spice", "* carrier\n")
    request = {
        "netlist": "body.spice",
        "models": {"lib": "models/top.lib"},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }

    job = st.stage_sim_job(
        request,
        str(tmp_path / "body.spice"),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend="batch",
    )

    common = _by_name(job)["common.spice"]
    assert common.local_path == str(tmp_path / "models" / "common.spice")
    assert [asset.name for asset in job.model_assets] == [
        "top.lib",
        "nested.spice",
        "common.spice",
    ]


def test_sim_staging_docstring_states_the_measured_search_order():
    doc = " ".join(st.__doc__.split())
    assert "ngspice 46/47" in doc
    assert "searches sourcepath words in textual depth-first order" in doc
    assert "IncludeSearchPath" in doc


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_symlinked_model_library_keeps_its_staged_name(tmp_path, backend):
    """The staged name is the written path's, not the real file's (#10636)."""
    body = _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "shared/models.lib", ".lib tt\n.param RVAL=1000\n.endl tt\n")
    (tmp_path / "lib").mkdir()
    (tmp_path / "lib/selected.lib").symlink_to("../shared/models.lib")
    request = {
        "netlist": "body.spice",
        "models": {"lib": "lib/selected.lib"},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }

    job = st.stage_sim_job(
        request,
        str(body),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend=backend,
    )

    assert [(f.staged_name, f.source_path) for f in job.model_files] == [
        ("selected.lib", str(tmp_path / "lib/selected.lib"))
    ]
    assert job.request["models"]["lib"] == "selected.lib"
