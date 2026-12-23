"""Regression cases for include search-order consistency across sim paths."""

from pathlib import Path

import pytest

from helpers.sim_include_search_fixtures import _materialize, _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim, sim_checkpoint
from klayout_tools import sim_netlist_includes as ni
from klayout_tools import sim_staging as st
from klayout_tools.sim_batch_contract import BATCH_NETLIST_FILENAME
from klayout_tools.sim_batch_netlist import BatchNetlist

LOAD = "Vd d 0 1\nXR1 d 0 load\n.subckt load a b\nR1 a b {RVAL}\n.ends\n"


def _key(body):
    return sim_checkpoint.netlist_closure_key({}, str(body), local=True)


def test_host_resolved_include_keeps_the_netlist_search_context(tmp_path, monkeypatch):
    body = _write(tmp_path, "body.cir", '.include "$MODEL/parts.inc"\n')
    _write(tmp_path, "model/parts.inc", ".include load.inc\n")
    load = _write(tmp_path, "load.inc", "R1 d 0 1k\n")
    _write(tmp_path, "model/load.inc", "R1 d 0 2k\n")
    monkeypatch.setenv("MODEL", str(tmp_path / "model"))
    key = _key(body)
    assert len(key) == 2 and all(set(item) == {"sha256"} for item in key)
    assert _key(body) == key
    load.write_text("R1 d 0 900\n")
    assert _key(body) != key


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("expanded", [False, True])
def test_library_section_dependencies_survive_deck_copy(
    tmp_path, monkeypatch, expanded
):
    body = _write(tmp_path, "body.cir", ".lib lib/switch.lib tt\n" + LOAD)
    _write(tmp_path, "lib/switch.lib", ".lib tt\n.include inner.cir\n.endl tt\n")
    _write(tmp_path, "inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "lib/inner.cir", ".param RVAL=2k\n")
    original = _op_current(str(body), tmp_path / "raw", 1)
    if expanded:
        env = _write(tmp_path, "env.cir", "* unrelated include\n")
        monkeypatch.setenv("MODEL", str(env))
        body.write_text(body.read_text() + '.include "$MODEL"\n')
        dest = tmp_path / "copy"
        dest.mkdir()
        deck, diagnostics = ni.expand_netlist_includes(str(body), str(dest))
        assert not diagnostics
    else:
        deck = sim._maybe_gate_instances(
            str(body),
            {"instances": {"exclude": ["xr1"]}},
            {"vary": "mismatch"},
            "sky130A",
            backend="local",
            explicit_points=False,
            gate_context=([], None, lambda ref: None),
        )[0]
    assert original == pytest.approx(-1e-3)
    assert _op_current(deck, tmp_path / "relocated", 1) == original


def _model_job(body, root, *, captured):
    request = {
        "models": {"lib": "models/top.lib"},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }
    snapshot = (
        BatchNetlist.capture(request, str(body)).require_staged() if captured else None
    )
    job = st.stage_sim_job(
        request,
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        backend="batch",
        captured_netlist=snapshot,
    )
    root.mkdir()
    _materialize(job.files, root)
    staged = root / job.netlist.netlist.staged_name
    # The generated corner references the request's model library. The library
    # is expanded after the complete body include has been read.
    staged.write_text(
        staged.read_text() + f'\n.lib "{root / job.request["models"]["lib"]}" tt\n'
    )
    return staged


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("nested", [False, True])
def test_model_dependencies_keep_netlist_search_path(tmp_path, captured, nested):
    text = LOAD
    if nested:
        # The deeper directory precedes a later shallow sibling in read order,
        # although the report lists the sibling first.
        text += ".include a/top.cir\n.include z/sibling.cir\n"
        _write(tmp_path, "a/top.cir", ".include x/sibling.cir\n")
        _write(tmp_path, "x/sibling.cir", "* earlier sibling\n")
        _write(tmp_path, "x/common.cir", ".param RVAL=1k\n")
        _write(tmp_path, "z/sibling.cir", "* later sibling\n")
        _write(tmp_path, "z/common.cir", ".param RVAL=3k\n")
    else:
        _write(tmp_path, "common.cir", ".param RVAL=1k\n")
    body = _write(tmp_path, "body.cir", text)
    _write(tmp_path, "models/top.lib", ".lib tt\n.include common.cir\n.endl tt\n")
    _write(tmp_path, "models/common.cir", ".param RVAL=2k\n")
    raw = _write(tmp_path, "raw.cir", text + ".lib models/top.lib tt\n")
    staged = _model_job(body, tmp_path / "job", captured=captured)
    assert _op_current(str(raw), tmp_path / "raw", 1) == pytest.approx(-1e-3)
    assert _op_current(str(staged), tmp_path / "staged", 1) == pytest.approx(-1e-3)


@requires_ngspice(min_major=46)
def test_model_library_expansion_follows_inline_includes(tmp_path):
    body = _write(tmp_path, "body.cir", LOAD)
    _write(
        tmp_path,
        "models/top.lib",
        ".lib tt\n.lib x/other.lib ss\n.include a/frag.cir\n.endl tt\n",
    )
    _write(tmp_path, "models/x/other.lib", ".lib ss\n* nested library\n.endl ss\n")
    _write(tmp_path, "models/a/frag.cir", ".include inner.cir\n")
    _write(tmp_path, "models/x/inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "models/a/inner.cir", ".param RVAL=2k\n")
    raw = _write(tmp_path, "raw.cir", LOAD + ".lib models/top.lib tt\n")
    staged = _model_job(body, tmp_path / "job", captured=False)
    assert _op_current(str(raw), tmp_path / "raw", 1) == pytest.approx(-0.5e-3)
    assert _op_current(str(staged), tmp_path / "staged", 1) == pytest.approx(-0.5e-3)
    relocated_dir = tmp_path / "relocated"
    relocated_dir.mkdir()
    relocated = ni.absolutize_closure(
        str(raw), raw.read_text(), str(relocated_dir), top_name="deck.cir"
    )
    assert _op_current(relocated, tmp_path / "relocated-op", 1) == pytest.approx(
        -0.5e-3
    )


def test_deep_include_chain_can_resume_and_relocate(tmp_path):
    body = _write(tmp_path, "body.cir", ".include chain/0.inc\n" + LOAD)
    for index in range(550):
        _write(tmp_path, f"chain/{index}.inc", f".include {index + 1}.inc\n")
    leaf = _write(tmp_path, "chain/550.inc", ".param RVAL=1k\n")
    key = _key(body)
    assert len(key) == 551 and all(set(item) == {"sha256"} for item in key)
    destination = tmp_path / "dest"
    destination.mkdir()
    deck = ni.absolutize_closure(
        str(body), body.read_text(), str(destination), top_name="deck.cir"
    )
    assert str(tmp_path / "chain/0.inc") in Path(deck).read_text()
    leaf.write_text(".param RVAL=900\n")
    assert _key(body) != key


@pytest.mark.parametrize("sections", [["tt"], ["ss", "tt"], ["tt", "ss"]])
def test_selected_library_sections_replay_shared_include_calls(tmp_path, sections):
    # Both sections include the same file. Only the section selected on the
    # calling card expands its nested library after the inline reads.
    calls = "".join(f".lib models.lib {section}\n" for section in sections)
    body = _write(tmp_path, "body.cir", calls)
    _write(
        tmp_path,
        "models.lib",
        ".lib ss\n.include shared.inc\n.endl\n.lib tt\n.include shared.inc\n.endl\n"
        ".lib unused\n.lib absent.lib bad\n.endl\n",
    )
    _write(tmp_path, "shared.inc", ".lib\n+ nested.lib selected\n")
    leaf = _write(tmp_path, "nested.lib", ".lib selected\n.param RVAL=1k\n.endl\n")
    key = _key(body)
    job = st.stage_netlist(str(body), netlist_staged_name="netlist.cir")
    assert [Path(f.source_path).name for f in job.includes] == [
        "models.lib",
        "shared.inc",
        "nested.lib",
    ]
    assert len(key) == 3 and all(set(entry) == {"sha256"} for entry in key)
    leaf.write_text(leaf.read_text().replace("1k", "2k"))
    assert _key(body) != key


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
    body = _param_tree(
        tmp_path,
        {
            "pf/p.cir": ".lib ln/l.lib tt\n",
            "pf/ln/i.cir": "R1 d 0 500\n",
            "models/i.cir": "R1 d 0 1k\n",
            "models/top.lib": PARAM_TOP,
        },
    )
    library = body.parent / "pf/ln/l.lib"
    if linked:
        _write(body.parent, "real/l.lib", PARAM_NO_DEPS)
        library.symlink_to("../../real/l.lib")
    else:
        library.write_text(PARAM_NO_DEPS)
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
    body = _param_tree(
        tmp_path,
        {
            "pf/p.cir": ".lib ln/l.lib tt\n",
            "real/l.lib": PARAM_TOP,
            "pf/ln/i.cir": "R1 d 0 500\n",
            "models/top.lib": PARAM_NO_DEPS,
        },
    )
    (body.parent / "pf/ln/l.lib").symlink_to("../../real/l.lib")
    # Only the link has a sibling named i.cir. The error reports the named
    # library and the location ngspice actually searched.
    with pytest.raises(sim.SimError) as exc:
        _param_job(body, captured=False)[1]()
    assert str(body.parent / "pf/ln/l.lib") in str(exc.value)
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
