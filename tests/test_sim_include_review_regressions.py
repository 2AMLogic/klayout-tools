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


SHADOW_DIVIDER = "Vd d 0 1\nR0 d 0 1meg\n"
SHADOW_MODELS = ".lib tt\n* none\n.endl tt\n"
RESISTOR = "R1 d 0 {}\n"
LIBRARY = ".lib tt\n" + RESISTOR + ".endl tt\n"


def _shadow_tree(tmp_path, files):
    """The issue's tree (issue #10642): a netlist library whose `.include`
    names a file that also sits beside the model library."""
    tree = {
        "body.cir": SHADOW_DIVIDER + ".lib x/l.lib tt\n",
        "x/l.lib": ".lib tt\n.include i.cir\n.endl tt\n",
        "models/top.lib": SHADOW_MODELS,
        **files,
    }
    for name, text in tree.items():
        _write(tmp_path / "src", name, text)
    return tmp_path / "src" / "body.cir"


def _shadow_stage(body, *, captured):
    """Stage the issue's request from a fresh or a captured netlist."""
    request = {
        "models": {"lib": "models/top.lib"},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }
    snapshot = (
        BatchNetlist.capture(request, str(body)).require_staged() if captured else None
    )
    return lambda: st.stage_sim_job(
        request,
        str(body),
        request_dir=str(body.parent),
        netlist_staged_name=BATCH_NETLIST_FILENAME,
        backend="batch",
        captured_netlist=snapshot,
    )


def _models_first_deck(tmp_path, name, lib, body):
    """The corner's model cards, then the netlist: `_write_corner_deck`'s order."""
    cards = sim.corner_lib_lines(sim.CornerPoint("tt", {}, 27), str(lib))
    return str(_write(tmp_path, f"{name}/deck.cir", f"{cards[0]}\n.include {body}\n"))


@requires_ngspice(min_major=46)
@pytest.mark.parametrize(
    "files, expected",
    [
        (
            {"x/i.cir": RESISTOR.format("1k"), "models/i.cir": RESISTOR.format("500")},
            -2.001e-3,
        ),
        ({"x/i.cir": RESISTOR.format("1k")}, -1.001e-3),
    ],
    ids=["both copies", "netlist copy only"],
)
def test_deck_searches_the_model_directories_before_a_netlist_library(
    tmp_path, files, expected
):
    """The corner deck carries the model's `.lib` cards before the netlist's
    `.include`, and ngspice expands `.lib` cards in deck order. With both
    copies present it loads the model's copy for the netlist library's own
    `.include`."""
    body = _shadow_tree(tmp_path, files)
    deck = _models_first_deck(tmp_path, "raw", body.parent / "models/top.lib", body)
    assert _op_current(deck, tmp_path / "raw-op", 1) == pytest.approx(expected)


SHADOWED = {
    "library_include": (
        {"x/i.cir": RESISTOR.format("1k"), "models/i.cir": RESISTOR.format("500")},
        "i.cir",
        "x/i.cir",
        "models/i.cir",
    ),
    "nested_library": (
        {
            "x/l.lib": ".lib tt\n.lib m.lib tt\n.endl tt\n",
            "x/m.lib": LIBRARY.format("1k"),
            "models/m.lib": LIBRARY.format("500"),
        },
        "m.lib",
        "x/m.lib",
        "models/m.lib",
    ),
    "include_in_a_library_included_file": (
        {
            "x/i.cir": ".include j.cir\n",
            "x/j.cir": RESISTOR.format("1k"),
            "models/j.cir": RESISTOR.format("500"),
        },
        "j.cir",
        "x/j.cir",
        "models/j.cir",
    ),
    "directory_of_a_model_include": (
        {
            "x/i.cir": RESISTOR.format("1k"),
            "models/sub/i.cir": RESISTOR.format("500"),
            "models/sub/keep.cir": "* keep\n",
            "models/top.lib": ".lib tt\n.include sub/keep.cir\n.endl tt\n",
        },
        "i.cir",
        "x/i.cir",
        "models/sub/i.cir",
    ),
}


@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("layout", sorted(SHADOWED))
def test_netlist_library_target_shadowed_by_models_is_refused(
    tmp_path, layout, captured
):
    """The stager reads the netlist's libraries before any model file, so it
    resolved the copy beside the netlist library; the deck loads the other
    one. Staging refuses instead of shipping a job that measures another
    circuit, from a fresh and from a captured netlist alike."""
    files, target, staged, loaded = SHADOWED[layout]
    body = _shadow_tree(tmp_path, files)
    with pytest.raises(
        sim.SimError, match=rf"relative target '{target}' is ambiguous"
    ) as excinfo:
        _shadow_stage(body, captured=captured)()
    assert "backend 'batch'" in str(excinfo.value)
    assert str(body.parent / staged) in str(excinfo.value)
    assert str(body.parent / loaded) in str(excinfo.value)


UNSHADOWED = {
    "netlist_copy_only": ({"x/i.cir": RESISTOR.format("1k")}, -1.001e-3),
    "deck_read_directory_first": (
        {
            "body.cir": SHADOW_DIVIDER + ".include nb/n.cir\n.lib x/l.lib tt\n",
            "nb/n.cir": "* read with the deck\n",
            "nb/i.cir": RESISTOR.format("3k"),
            "x/i.cir": RESISTOR.format("1k"),
            "models/i.cir": RESISTOR.format("500"),
        },
        -0.334333e-3,
    ),
    "one_file_in_two_directories": (
        {"x/i.cir": RESISTOR.format("1k")},
        -1.001e-3,
    ),
}


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("layout", sorted(UNSHADOWED))
def test_unshadowed_netlist_library_target_runs_like_the_deck(
    tmp_path, layout, captured
):
    files, expected = UNSHADOWED[layout]
    body = _shadow_tree(tmp_path, files)
    if layout == "one_file_in_two_directories":
        (body.parent / "models/i.cir").symlink_to(body.parent / "x/i.cir")
    job = _shadow_stage(body, captured=captured)()
    root = tmp_path / "job"
    root.mkdir()
    _materialize(job.files, root)
    raw = _models_first_deck(tmp_path, "raw", body.parent / "models/top.lib", body)
    staged = _models_first_deck(
        tmp_path,
        "staged",
        root / job.request["models"]["lib"],
        root / job.netlist.netlist.staged_name,
    )
    assert _op_current(raw, tmp_path / "raw-op", 1) == pytest.approx(expected)
    assert _op_current(staged, tmp_path / "staged-op", 1) == pytest.approx(expected)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("layout", sorted(SHADOWED))
def test_deck_loads_the_models_copy_of_every_shadowed_target(tmp_path, layout):
    """Each refused layout: the deck reads the 500 ohm copy beside the
    models, not the 1 kOhm copy beside the netlist's library."""
    files, _, _, _ = SHADOWED[layout]
    body = _shadow_tree(tmp_path, files)
    deck = _models_first_deck(tmp_path, "raw", body.parent / "models/top.lib", body)
    assert _op_current(deck, tmp_path / "raw-op", 1) == pytest.approx(-2.001e-3)


def test_only_targets_no_deck_read_directory_holds_are_recorded(tmp_path):
    """A file the deck read (an inline include) keeps priority over the model
    directories, so only a target no deck-read directory holds can be
    shadowed. An absolute target is never searched."""
    body = _shadow_tree(
        tmp_path,
        {
            "body.cir": (
                SHADOW_DIVIDER + ".include nb/n.cir\n.include i.cir\n"
                ".lib x/l.lib tt\n.lib y/m.lib tt\n"
            ),
            "nb/n.cir": "* read with the deck\n",
            "i.cir": RESISTOR.format("3k"),
            "y/m.lib": (
                ".lib tt\n.include sub/keep.cir\n"
                f'.include "{tmp_path / "src/x/keep.cir"}"\n.endl tt\n'
            ),
            "y/sub/keep.cir": "* below the library\n",
            "x/keep.cir": "* absolute target\n",
        },
    )
    staged = st.stage_netlist(str(body), netlist_staged_name="netlist.cir")
    assert staged.library_targets == (
        ("sub/keep.cir", str(body.parent / "y/sub/keep.cir")),
    )


def test_vanished_captured_source_is_not_a_shadow(tmp_path):
    """A capture ships the bytes it staged with; a source file gone since
    cannot be compared, and is not a refusal."""
    body = _shadow_tree(
        tmp_path,
        {"x/i.cir": RESISTOR.format("1k"), "models/i.cir": RESISTOR.format("500")},
    )
    stage = _shadow_stage(body, captured=True)
    (body.parent / "x/i.cir").unlink()
    assert [Path(f.source_path).name for f in stage().netlist.includes] == [
        "l.lib",
        "i.cir",
    ]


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
