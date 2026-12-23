"""Staging and closure reporting follow ngspice's include search order (#10229),
and a symlinked ``.lib`` file searches its real file's directory (#10636)."""

from __future__ import annotations

import os

import pytest

from helpers.sim_include_search_fixtures import (
    _op_current,
    _siblings,
    _stage,
    _stage_deck,
    _tree,
    _write,
)
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim_staging as st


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
    assert (
        "the working directory, then the directory of every file read so far in "
        "textual depth-first order, first existing file wins" in doc
    )
    assert "IncludeSearchPath" in doc


# --------------------------------------------------------------------------- #
# A symlinked library searches its real file's directory (#10636)
# --------------------------------------------------------------------------- #

DUT = ".subckt dut a b\nR1 a b {RVAL}\n.ends\nV1 d 0 1\nXR d 0 dut\n"
DECK = ".op\n.print op i(v1)\n.end\n"
LIBRARY = ".lib tt\n.include corner.inc\n.endl tt\n"
MODEL_REQUEST = {
    "corners": {"process": ["tt"]},
    "options": {"stage_model_inputs": True},
}


def _params(ohms):
    return f".param RVAL={ohms}\n"


def _section(ohms):
    return f".lib tt\n{_params(ohms)}.endl tt\n"


def _symlinked_library(tmp_path, *, library=LIBRARY, netlist=""):
    """Issue #10636's layout: the netlist's ``.lib lib/models.lib tt`` reaches
    ``shared/models.lib`` through a symlink in ``lib/``, so a relative target
    of the library can sit in two directories -- ``lib/``, where the path is
    written, and ``shared/``, beside the real file."""
    _write(tmp_path, "shared/models.lib", library)
    (tmp_path / "lib").mkdir()
    os.symlink("../shared/models.lib", tmp_path / "lib" / "models.lib")
    return _write(
        tmp_path, "body.cir", f"* body\n.lib lib/models.lib tt\n{netlist}{DUT}{DECK}"
    )


def _symlinked_directory(tmp_path):
    """The design under ``tmp_path/design``, where ``lib`` is a symlink to
    the directory ``x/shared`` and the library in it includes
    ``../corner.inc``: the written path ``lib/../corner.inc`` names the
    deck-side copy, the real file's directory names ``x/corner.inc``. The
    corner directories ``_op_current`` runs in sit outside the design, as a
    per-corner artifact directory does, so the engine's working directory
    names neither copy."""
    design = tmp_path / "design"
    netlist = _write(design, "body.cir", f"* body\n.lib lib/models.lib tt\n{DUT}{DECK}")
    _write(design, "x/shared/models.lib", ".lib tt\n.include ../corner.inc\n.endl tt\n")
    _write(design, "x/corner.inc", _params(1000))
    _write(design, "corner.inc", _params(2000))
    os.symlink("x/shared", design / "lib")
    return netlist


def _stage_job(netlist, backend, request=None):
    return st.stage_sim_job(
        request or {},
        str(netlist),
        request_dir=str(netlist.parent),
        netlist_staged_name="netlist.cir",
        backend=backend,
    )


def _sources(tmp_path, files):
    """``{staged name: path as this host read it}``, relative to the design."""
    return {
        item.staged_name: os.path.relpath(item.source_path, tmp_path) for item in files
    }


_SYMLINKED_LIBRARY = {
    # row: keyword arguments for _symlinked_library, the files beside it, and
    # what the job ships ({staged name: the file ngspice loads}); None: refused.
    "the_filer_s": (
        {},
        {"shared/corner.inc": _params(1000), "lib/corner.inc": _params(2000)},
        {"corner.inc": "shared/corner.inc"},
    ),
    "nested_library": (
        {"library": ".lib tt\n.lib corner.lib tt\n.endl tt\n"},
        {"shared/corner.lib": _section(1000), "lib/corner.lib": _section(2000)},
        {"corner.lib": "shared/corner.lib"},
    ),
    "second_library": (
        {"netlist": ".lib extra.lib tt\n"},
        {
            "shared/corner.inc": _params(1000),
            "lib/corner.inc": _params(2000),
            "shared/extra.lib": _section(1000),
            "lib/extra.lib": _section(2000),
        },
        {"extra.lib": "shared/extra.lib", "corner.inc": "shared/corner.inc"},
    ),
    "only_beside_the_real_file": (
        {},
        {"shared/corner.inc": _params(1000)},
        {"corner.inc": "shared/corner.inc"},
    ),
    "only_beside_the_symlink": ({}, {"lib/corner.inc": _params(2000)}, None),
}


def _row(tmp_path, row):
    layout, files, ships = _SYMLINKED_LIBRARY[row]
    netlist = _symlinked_library(tmp_path, **layout)
    for name, text in files.items():
        _write(tmp_path, name, text)
    return netlist, ships


@pytest.mark.parametrize("backend", ["batch", "remote"])
@pytest.mark.parametrize("row", _SYMLINKED_LIBRARY)
def test_symlinked_library_ships_the_file_beside_the_real_file(tmp_path, backend, row):
    """Each row of issue #10636's table, for both off-host backends. ngspice
    reads a library by its real path, so the file beside ``shared/models.lib``
    is the one loaded; a name that exists only beside the symlink is none."""
    netlist, ships = _row(tmp_path, row)

    if ships is None:
        with pytest.raises(st.SimError, match=r"lib[/\\]models.lib.*'corner.inc'"):
            _stage_job(netlist, backend)
        return
    job = _stage_job(netlist, backend)

    assert _sources(tmp_path, job.files) == {
        "netlist.cir": "body.cir",
        "models.lib": os.path.join("lib", "models.lib"),  # the path as written
        **ships,
    }


def test_library_in_a_symlinked_directory_searches_the_real_directory(tmp_path):
    netlist = _symlinked_directory(tmp_path)

    staged = _stage(netlist)

    by_name = _by_name(staged)
    assert by_name["corner.inc"].source_path == str(
        tmp_path / "design" / "x" / "corner.inc"
    )
    assert by_name["models.lib"].source_path == str(
        tmp_path / "design" / "lib" / "models.lib"
    )


def test_included_symlinked_file_keeps_the_directory_as_written(tmp_path):
    """The control: a file reached through ``.include`` searches beside the
    symlink, where its path is written, and not beside the real file."""
    netlist = _write(
        tmp_path, "body.cir", f"* body\n.include lib/corner.inc\n{DUT}{DECK}"
    )
    _write(tmp_path, "shared/corner.inc", ".include deeper.inc\n")
    _write(tmp_path, "shared/deeper.inc", _params(1000))
    _write(tmp_path, "lib/deeper.inc", _params(2000))
    os.symlink("../shared/corner.inc", tmp_path / "lib" / "corner.inc")

    assert _by_name(_stage(netlist))["deeper.inc"].local_path == str(
        tmp_path / "lib" / "deeper.inc"
    )
    os.remove(tmp_path / "lib" / "deeper.inc")
    with pytest.raises(st.IncludeStagingError, match=r"lib[/\\]corner.inc"):
        _stage(netlist)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize(
    "row", [row for row in _SYMLINKED_LIBRARY if _SYMLINKED_LIBRARY[row][2]]
)
def test_staged_symlinked_library_measures_what_the_original_deck_measures(
    tmp_path, row
):
    """The engine's own answer on each shipped row: the original deck and
    its staged job run the same 1 kOhm file, never the 2 kOhm one beside the
    symlink."""
    netlist, _ = _row(tmp_path, row)

    original = _op_current(str(netlist), tmp_path / "corner-original", 1, source="v1")
    staged = _op_current(
        _stage_deck(netlist, tmp_path / "job"),
        tmp_path / "corner-staged",
        1,
        source="v1",
    )

    assert staged == original
    assert abs(original) == pytest.approx(1e-3, rel=1e-6)


@requires_ngspice(min_major=46)
def test_symlinked_directory_measures_what_ngspice_loads(tmp_path):
    netlist = _symlinked_directory(tmp_path)

    original = _op_current(str(netlist), tmp_path / "corner-original", 1, source="v1")
    staged = _op_current(
        _stage_deck(netlist, tmp_path / "job"),
        tmp_path / "corner-staged",
        1,
        source="v1",
    )

    assert staged == original
    assert abs(original) == pytest.approx(1e-3, rel=1e-6)


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_staged_model_library_ships_the_files_beside_the_real_file(tmp_path, backend):
    """With ``options.stage_model_inputs``, a symlinked ``models.lib`` ships
    the files beside the real library -- those the deck's ``.lib`` card makes
    ngspice load -- for a nested ``.include`` and a nested ``.lib`` alike."""
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(
        tmp_path,
        "shared/models.lib",
        ".lib tt\n.include corner.inc\n.lib corner.lib tt\n.endl tt\n",
    )
    _write(tmp_path, "shared/corner.inc", _params(1000))
    _write(tmp_path, "shared/corner.lib", _section(1000))
    _write(tmp_path, "lib/corner.inc", _params(2000))
    _write(tmp_path, "lib/corner.lib", _section(2000))
    os.symlink("../shared/models.lib", tmp_path / "lib" / "models.lib")
    request = {
        "netlist": "body.spice",
        "models": {"lib": "lib/models.lib"},
        **MODEL_REQUEST,
    }

    job = _stage_job(tmp_path / "body.spice", backend, request)

    assert _sources(tmp_path, job.model_files) == {
        "models.lib": os.path.join("lib", "models.lib"),
        "corner.inc": os.path.join("shared", "corner.inc"),
        "corner.lib": os.path.join("shared", "corner.lib"),
    }
    os.remove(tmp_path / "shared/corner.inc")
    with pytest.raises(
        st.SimError, match=r"models\.lib: `.include` target 'corner.inc'"
    ):
        _stage_job(tmp_path / "body.spice", backend, request)


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_staged_param_file_keeps_the_directory_as_written(tmp_path, backend):
    """A symlinked ``models.param_file`` is read by the deck's ``.include``
    card, so it still searches the directory of the path as written."""
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "shared/params.inc", ".include corner.inc\n")
    _write(tmp_path, "shared/corner.inc", _params(1000))
    _write(tmp_path, "lib/corner.inc", _params(2000))
    os.symlink("../shared/params.inc", tmp_path / "lib" / "params.inc")
    request = {
        "netlist": "body.spice",
        "models": {"param_file": "lib/params.inc"},
        **MODEL_REQUEST,
    }

    job = _stage_job(tmp_path / "body.spice", backend, request)

    assert _sources(tmp_path, job.model_files) == {
        "params.inc": os.path.join("lib", "params.inc"),
        "corner.inc": os.path.join("lib", "corner.inc"),
    }


def test_symlinked_model_library_keeps_its_staged_name(tmp_path):
    """The staged name is the written path's, as for any staged file: a
    symlink named for its selection keeps that name, not the real file's."""
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "shared/models.lib", _section(1000))
    (tmp_path / "lib").mkdir()
    os.symlink("../shared/models.lib", tmp_path / "lib" / "selected.lib")
    request = {
        "netlist": "body.spice",
        "models": {"lib": "lib/selected.lib"},
        **MODEL_REQUEST,
    }

    job = _stage_job(tmp_path / "body.spice", "batch", request)

    assert _sources(tmp_path, job.model_files) == {
        "selected.lib": os.path.join("lib", "selected.lib")
    }
    assert job.request["models"]["lib"] == "selected.lib"


@pytest.mark.parametrize("backend", ["batch", "remote"])
def test_nested_model_library_that_is_a_link_searches_its_real_directory(
    tmp_path, backend
):
    """A model library's own ``.lib`` target can be a link as well; the engine
    opens it by its real path, so its include sits beside the real file."""
    _write(tmp_path, "body.spice", "R1 a b 1k\n")
    _write(tmp_path, "lib/models.lib", ".lib tt\n.lib nested.lib tt\n.endl tt\n")
    _write(tmp_path, "deep/nested.lib", LIBRARY)
    _write(tmp_path, "deep/corner.inc", _params(1000))
    os.symlink("../deep/nested.lib", tmp_path / "lib" / "nested.lib")
    request = {
        "netlist": "body.spice",
        "models": {"lib": "lib/models.lib"},
        **MODEL_REQUEST,
    }

    job = _stage_job(tmp_path / "body.spice", backend, request)

    assert _sources(tmp_path, job.model_files) == {
        "models.lib": os.path.join("lib", "models.lib"),
        "nested.lib": os.path.join("lib", "nested.lib"),
        "corner.inc": os.path.join("deep", "corner.inc"),
    }
