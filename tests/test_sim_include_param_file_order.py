"""`models.param_file` comes before the netlist in ngspice's include search (#10637)."""

from pathlib import Path

import pytest

from helpers.sim_include_search_fixtures import _materialize, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_staging as st
from klayout_tools.sim_batch_contract import BATCH_NETLIST_FILENAME
from klayout_tools.sim_batch_netlist import BatchNetlist

# Issue #10637: the corner deck includes `models.param_file` before the netlist,
# so the parameter file's directories are searched before the netlist's.
PARAM_DIVIDER = "Vd d 0 1\nR0 d 0 1meg\n"
PARAM_TOP = ".lib tt\n.include i.cir\n.endl tt\n"
PARAM_NO_DEPS = ".lib tt\n* no dependencies\n.endl tt\n"
PARAM_LAYOUTS = {
    # The issue's tree: i.cir beside a netlist include and beside the file.
    "netlist_include_dir": (
        {
            "body.cir": ".include nb/n.cir\n" + PARAM_DIVIDER,
            "nb/n.cir": "* empty\n",
            "nb/i.cir": "R1 d 0 1k\n",
            "pf/i.cir": "R1 d 0 500\n",
            "models/top.lib": PARAM_TOP,
        },
        -2.001e-3,
    ),
    # A directory the parameter file's own include put on the list.
    "nested_param_dir": (
        {
            "pf/p.cir": ".include sub/q.cir\n",
            "pf/sub/q.cir": "* empty\n",
            "pf/sub/i.cir": "R1 d 0 500\n",
            "i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_TOP,
        },
        -2.001e-3,
    ),
    # The parameter file's own include is read before the netlist's directory.
    "param_file_include": (
        {
            "pf/p.cir": ".include i.cir\n",
            "pf/i.cir": "R1 d 0 500\n",
            "i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_NO_DEPS,
        },
        -2.001e-3,
    ),
    # Its own library is expanded after the netlist, so the netlist's copy wins.
    "param_file_library": (
        {
            "pf/p.cir": ".lib sub/l.lib tt\n",
            "pf/sub/l.lib": PARAM_TOP,
            "pf/sub/i.cir": "R1 d 0 500\n",
            "i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_NO_DEPS,
        },
        -1.001e-3,
    ),
    # ngspice stops searching a directory it splits into words (#10634) once the
    # next file is read, so the other copy wins in each of these.
    "split_param_dir": (
        {
            "p,f/p.cir": ".param zz=1\n",
            "p,f/i.cir": "R1 d 0 500\n",
            "i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_TOP,
        },
        -1.001e-3,
    ),
    "split_param_dir_netlist_include": (
        {
            "body.cir": PARAM_DIVIDER + ".include i.cir\n",
            "p'f/p.cir": ".param zz=1\n",
            "p'f/i.cir": "R1 d 0 500\n",
            "i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_NO_DEPS,
        },
        -1.001e-3,
    ),
    "split_nested_dir": (
        {
            "pf/p.cir": '.include "s s/q.cir"\n',
            "pf/s s/q.cir": "* empty\n",
            "pf/s s/i.cir": "R1 d 0 500\n",
            "i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_TOP,
        },
        -1.001e-3,
    ),
    # ngspice keeps `..` as written, so `p,f/../common` is split as well.
    "split_dir_left_through_parent": (
        {
            "p,f/p.cir": ".include ../common/q.cir\n",
            "common/q.cir": ".include ../deep/r.cir\n",
            "deep/r.cir": "* empty\n",
            "deep/i.cir": "R1 d 0 500\n",
            "i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_TOP,
        },
        -1.001e-3,
    ),
    # The netlist also reaches common/ by a plain path, so it stays searchable.
    "split_dir_revisited_by_netlist": (
        {
            "p,f/p.cir": ".include ../common/q.cir\n",
            "common/q.cir": "* empty\n",
            "body.cir": ".include common/n.cir\n" + PARAM_DIVIDER,
            "common/n.cir": "* empty\n",
            "common/i.cir": "R1 d 0 500\n",
            "models/i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_TOP,
        },
        -2.001e-3,
    ),
    # The parameter file's own library is read just before `models.lib`.
    "split_library_dir": (
        {
            "pf/p.cir": '.lib "s s/l.lib" tt\n',
            "pf/s s/l.lib": PARAM_NO_DEPS,
            "pf/s s/i.cir": "R1 d 0 500\n",
            "models/i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_TOP,
        },
        -1.001e-3,
    ),
    # A directory already on the list stays there when `..` returns to it.
    "plain_dir_reentered_from_split_dir": (
        {
            "pf/p.cir": '.include "s s/q.cir"\n',
            "pf/s s/q.cir": ".include ../r.cir\n",
            "pf/r.cir": "* empty\n",
            "pf/i.cir": "R1 d 0 500\n",
            "i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_TOP,
        },
        -2.001e-3,
    ),
}


def _param_file(files):
    return next((name for name in files if name.endswith("/p.cir")), "pf/p.cir")


def _param_tree(tmp_path, files):
    files = {"body.cir": PARAM_DIVIDER, "pf/p.cir": ".param zz=1\n", **files}
    for name, text in files.items():
        _write(tmp_path / "src", name, text)
    return tmp_path / "src" / "body.cir"


def _param_deck(tmp_path, name, request, root, body):
    """A deck carrying the corner's own model cards, then the netlist."""
    point = sim.CornerPoint("tt", {}, 27)
    point.param_file = str(root / request["models"]["param_file"])
    cards = sim.corner_lib_lines(point, str(root / request["models"]["lib"]))
    text = "\n".join([*cards, f".include {body}"]) + "\n"
    return str(_write(tmp_path, f"{name}/deck.cir", text))


def _param_job(body, *, captured, param_file="pf/p.cir"):
    request = {
        "models": {"lib": "models/top.lib", "param_file": param_file},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }
    snapshot = (
        BatchNetlist.capture(request, str(body)).require_staged() if captured else None
    )
    return request, lambda: st.stage_sim_job(
        request,
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        backend="batch",
        captured_netlist=snapshot,
    )


def _assert_param_decks(tmp_path, body, request, job, expected):
    root = tmp_path / "job"
    root.mkdir()
    _materialize(job.files, root)
    raw = _param_deck(tmp_path, "raw", request, body.parent, body)
    staged = _param_deck(
        tmp_path, "staged", job.request, root, root / job.netlist.netlist.staged_name
    )
    assert _op_current(raw, tmp_path / "raw-op", 1) == pytest.approx(expected)
    assert _op_current(staged, tmp_path / "staged-op", 1) == pytest.approx(expected)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("layout", sorted(PARAM_LAYOUTS))
def test_param_file_is_read_before_the_netlist(tmp_path, layout, captured):
    files, expected = PARAM_LAYOUTS[layout]
    body = _param_tree(tmp_path, files)
    request, stage = _param_job(body, captured=captured, param_file=_param_file(files))
    _assert_param_decks(tmp_path, body, request, stage(), expected)


def _param_library_tree(tmp_path, library_text, *, linked):
    body = _param_tree(
        tmp_path,
        {
            "pf/p.cir": ".lib ln/l.lib tt\n",
            "pf/ln/i.cir": "R1 d 0 500\n",
            "models/top.lib": PARAM_TOP,
        },
    )
    library = body.parent / "pf/ln/l.lib"
    if linked:
        _write(body.parent, "real/l.lib", library_text)
        library.symlink_to("../../real/l.lib")
    else:
        library.write_text(library_text)
    return body, library


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize(
    "linked, dependency_dir, expected",
    [
        (False, "pf/ln", -2.001e-3),
        (True, "models", -1.001e-3),
        (True, "real", -4.001e-3),
    ],
)
def test_param_library_search_directory(
    tmp_path, captured, linked, dependency_dir, expected
):
    body, library = _param_library_tree(tmp_path, PARAM_NO_DEPS, linked=linked)
    _write(body.parent, "models/i.cir", "R1 d 0 1k\n")
    if dependency_dir == "real":
        _write(body.parent, "real/i.cir", "R1 d 0 250\n")

    request, stage = _param_job(body, captured=captured)
    job = stage()
    _assert_param_decks(tmp_path, body, request, job, expected)
    sources = {Path(asset.source_path) for asset in job.model_assets}
    assert library in sources
    assert {path for path in sources if path.name == "i.cir"} == {
        body.parent / dependency_dir / "i.cir"
    }


def test_missing_include_in_symlinked_model_library(tmp_path):
    body, library = _param_library_tree(tmp_path, PARAM_TOP, linked=True)
    with pytest.raises(sim.SimError) as exc:
        _param_job(body, captured=False)[1]()
    assert str(library) in str(exc.value)
    assert str(body.parent / "real/i.cir") in str(exc.value)


@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("layout", sorted(PARAM_LAYOUTS))
def test_param_file_order_selects_the_shipped_dependency(tmp_path, layout, captured):
    files, expected = PARAM_LAYOUTS[layout]
    body = _param_tree(tmp_path, files)
    job = _param_job(body, captured=captured, param_file=_param_file(files))[1]()
    staged = (*job.netlist.includes, *job.model_files)
    shipped = [Path(f.source_path) for f in staged]
    loaded = [path.read_text() for path in shipped if path.name == "i.cir"]
    assert loaded == ["R1 d 0 500\n" if expected < -2e-3 else "R1 d 0 1k\n"]


@pytest.mark.parametrize(
    "spelling, loaded", [("common/q.cir", "500"), ("s s/../common/q.cir", "1k")]
)
def test_absolute_include_is_split_only_by_its_own_spelling(tmp_path, spelling, loaded):
    root = tmp_path / "src"
    files = {
        "p,f/p.cir": f'.include "{root}/{spelling}"\n',
        "common/q.cir": "* empty\n",
        "common/i.cir": "R1 d 0 500\n",
        "i.cir": "R1 d 0 1k\n",
        "models/top.lib": PARAM_TOP,
        "s s/keep": "",  # `s s/..` opens only where `s s` exists
    }
    body = _param_tree(tmp_path, files)
    job = _param_job(body, captured=False, param_file="p,f/p.cir")[1]()
    (shipped,) = [f for f in job.model_files if f.source_path.endswith("/i.cir")]
    assert Path(shipped.source_path).read_text() == f"R1 d 0 {loaded}\n"


@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("card", [".include i.cir\n", ".lib i.cir tt\n"])
def test_netlist_target_shadowed_by_param_file_is_refused(tmp_path, card, captured):
    text = ".lib tt\nR1 d 0 {}\n.endl tt\n" if ".lib" in card else "R1 d 0 {}\n"
    files = {
        "body.cir": PARAM_DIVIDER + card,
        "i.cir": text.format("1k"),
        "pf/i.cir": text.format("500"),
        "models/top.lib": PARAM_NO_DEPS,
    }
    body = _param_tree(tmp_path, files)
    stage = _param_job(body, captured=captured)[1]
    with pytest.raises(sim.SimError, match=r"relative target 'i\.cir' is ambiguous"):
        stage()
    # One file reached through both directories is not ambiguous.
    (body.parent / "pf/i.cir").unlink()
    (body.parent / "pf/i.cir").symlink_to(body.parent / "i.cir")
    assert stage().netlist.targets == (("i.cir", str(body.parent / "i.cir")),)


@pytest.mark.parametrize("captured", [False, True])
def test_shadowed_target_is_refused_without_a_process_axis(tmp_path, captured):
    """The deck includes the parameter file even when it has no `.lib` card."""
    files = {
        "body.cir": PARAM_DIVIDER + ".include i.cir\n",
        "i.cir": "R1 d 0 1k\n",
        "pf/i.cir": "R1 d 0 500\n",
        "models/top.lib": PARAM_NO_DEPS,
    }
    body = _param_tree(tmp_path, files)
    request, stage = _param_job(body, captured=captured)
    del request["corners"]
    with pytest.raises(sim.SimError, match=r"relative target 'i\.cir' is ambiguous"):
        stage()


@requires_ngspice(min_major=46)
def test_engine_loads_the_param_file_copy_of_a_netlist_include(tmp_path):
    """The refusal above: the deck does not load the file beside the netlist."""
    files = {
        "body.cir": PARAM_DIVIDER + ".include i.cir\n",
        "i.cir": "R1 d 0 1k\n",
        "pf/i.cir": "R1 d 0 500\n",
        "models/top.lib": PARAM_NO_DEPS,
    }
    body = _param_tree(tmp_path, files)
    request, _ = _param_job(body, captured=False)
    raw = _param_deck(tmp_path, "raw", request, body.parent, body)
    assert _op_current(raw, tmp_path / "raw-op", 1) == pytest.approx(-2.001e-3)


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("captured", [False, True])
def test_param_library_include_supplies_recent_directory_to_next_model(
    tmp_path, captured
):
    body = _param_tree(
        tmp_path,
        {
            "pf/p.cir": ".lib inner.lib tt\n",
            "pf/inner.lib": '.lib tt\n.include "late l/leaf.inc"\n.endl tt\n',
            "pf/late l/leaf.inc": "* empty\n",
            "pf/late l/i.cir": "R1 d 0 500\n",
            "models/top.lib": PARAM_TOP,
        },
    )
    request, stage = _param_job(body, captured=captured)
    _assert_param_decks(tmp_path, body, request, stage(), -2.001e-3)


@pytest.mark.parametrize("captured", [False, True])
def test_param_file_library_has_no_carrier_fallback(tmp_path, captured):
    body = _param_tree(
        tmp_path,
        {
            "p p/p.cir": ".lib inner.lib tt\n",
            "p p/inner.lib": PARAM_NO_DEPS,
            "models/top.lib": PARAM_NO_DEPS,
        },
    )
    _, stage = _param_job(body, captured=captured, param_file="p p/p.cir")
    with pytest.raises(sim.SimError) as error:
        stage()
    assert "p p/p.cir' line 1" in str(error.value)
    assert "inner.lib" in str(error.value)


@pytest.mark.parametrize("param_dir, word", [("p {b}", "p"), ("it's m", "its m")])
def test_param_search_cannot_drop_a_directory_with_a_competing_file(
    tmp_path, param_dir, word
):
    body = _param_tree(
        tmp_path,
        {
            f"{param_dir}/p.cir": "* empty\n",
            "body.cir": ".include i.cir\n" + PARAM_DIVIDER,
            "i.cir": "R1 d 0 1k\n",
            f"{word}/i.cir": "R1 d 0 500\n",
            "models/top.lib": PARAM_NO_DEPS,
        },
    )
    _, stage = _param_job(body, captured=False, param_file=f"{param_dir}/p.cir")
    with pytest.raises(sim.SimError) as error:
        stage()
    assert "models.param_file" in str(error.value)
    assert param_dir in str(error.value)
    assert "i.cir" in str(error.value)
