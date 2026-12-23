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


def _model_job(body, root, *, captured, process=("tt",)):
    """Stage ``body``'s model closure for ``corners.process`` and materialize
    the job under ``root``: ``(root, job)``."""
    request = {
        "models": {"lib": "models/top.lib"},
        "corners": {"process": list(process)},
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
    return root, job


def _staged_deck(root, job, sections, name="corner.cir"):
    """One corner's deck over the staged job, as `klt sim` writes it: the
    model ``.lib`` cards, then the staged netlist. The library is expanded
    after the complete body include has been read."""
    library = root / job.request["models"]["lib"]
    netlist = root / job.netlist.netlist.staged_name
    return _write(
        root,
        name,
        "".join(f'.lib "{library}" {section}\n' for section in sections)
        + f'.include "{netlist}"\n',
    )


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
    root, job = _model_job(body, tmp_path / "job", captured=captured)
    staged = _staged_deck(root, job, ["tt"])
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
    root, job = _model_job(body, tmp_path / "job", captured=False)
    staged = _staged_deck(root, job, ["tt"])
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


# --- issue #10324: each corner's sections resolve in their own context --------


def _section_tree(tmp_path, *, ss_includes=False):
    """The issue's tree: ``top.lib`` selects ``x/other.lib`` for ``ss`` and
    ``y/active.lib`` for ``tt``; an ``inner.cir`` sits beside each (1k in
    ``x/``, 2k in ``y/``). Only ``active.lib`` names it, unless
    ``ss_includes`` gives ``other.lib`` the same line."""
    body = _write(tmp_path, "body.cir", LOAD)
    _write(
        tmp_path,
        "models/top.lib",
        ".lib ss\n.lib x/other.lib ss\n.endl ss\n"
        ".lib tt\n.lib y/active.lib tt\n.endl tt\n",
    )
    _write(
        tmp_path,
        "models/x/other.lib",
        ".lib ss\n"
        + (".include inner.cir\n" if ss_includes else "* unused\n")
        + ".endl ss\n",
    )
    _write(tmp_path, "models/x/inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "models/y/active.lib", ".lib tt\n.include inner.cir\n.endl tt\n")
    _write(tmp_path, "models/y/inner.cir", ".param RVAL=2k\n")
    return body


def _shared_tree(tmp_path):
    """Both sections select ``common`` of ``shared.lib``, whose one
    ``.include inner.cir`` reads ``x/inner.cir`` after ``ss`` (``x/`` is on
    the search list) and ``y/inner.cir`` after ``tt``."""
    body = _write(tmp_path, "body.cir", LOAD)
    _write(
        tmp_path,
        "models/top.lib",
        ".lib ss\n.lib x/other.lib ss\n.lib shared.lib common\n.endl ss\n"
        ".lib tt\n.lib y/active.lib tt\n.lib shared.lib common\n.endl tt\n",
    )
    _write(tmp_path, "models/x/other.lib", ".lib ss\n* ss\n.endl ss\n")
    _write(tmp_path, "models/y/active.lib", ".lib tt\n* tt\n.endl tt\n")
    _write(
        tmp_path, "models/shared.lib", ".lib common\n.include inner.cir\n.endl common\n"
    )
    _write(tmp_path, "models/x/inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "models/y/inner.cir", ".param RVAL=2k\n")
    return body


def _cards(corner):
    """The sections one ``corners.process`` entry's deck selects."""
    return list(corner["sections"]) if isinstance(corner, dict) else [corner]


def _deck(root, name, sections, library, netlist="body.cir"):
    """A corner deck: the model ``.lib`` cards, then the netlist."""
    return _write(
        root,
        name,
        "".join(f".lib {library} {section}\n" for section in sections)
        + f".include {netlist}\n",
    )


def _currents(tmp_path, decks, prefix):
    return [
        _op_current(str(deck), tmp_path / f"{prefix}{n}", 1)
        for n, deck in enumerate(decks)
    ]


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
def test_unused_library_section_cannot_move_a_selected_dependency(tmp_path, captured):
    """Only ``tt`` is selected, but the ``ss`` section's library used to be
    read first, putting ``x/`` ahead of ``y/`` on the search list."""
    body = _section_tree(tmp_path)
    root, job = _model_job(body, tmp_path / "job", captured=captured)
    staged = _staged_deck(root, job, ["tt"])
    raw = _deck(tmp_path, "raw.cir", ["tt"], "models/top.lib")
    assert _currents(tmp_path, [raw], "raw") == pytest.approx([-0.5e-3])
    assert _currents(tmp_path, [staged], "staged") == pytest.approx([-0.5e-3])


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize(
    "layout", ["unused-section", "top-level", "nested", "only-in-x"]
)
def test_library_reads_all_includes_before_expanding_selected_cards(
    tmp_path, captured, layout
):
    body = _write(tmp_path, "body.cir", "Vd d 0 1\nR0 d 0 1meg\n")
    early = ".include x/u.cir\n"
    if layout != "top-level":
        early = ".lib ss\n" + early + ".endl ss\n"
    _write(tmp_path, "models/x/u.cir", "Ru d 0 3k\n")
    _write(tmp_path, "models/x/inner.cir", "Rx d 0 1k\n")
    active = ".include inner.cir\n"
    expected = -1.001e-3
    if layout != "only-in-x":
        _write(tmp_path, "models/y/f.cir", "Rf d 0 1k\n")
        _write(tmp_path, "models/y/inner.cir", "Ry d 0 2k\n")
        active = ".include y/f.cir\n" + active
        expected = -2.001e-3
    library = early + ".lib tt\n" + active + ".endl tt\n"
    if layout == "nested":
        _write(tmp_path, "models/nested.lib", library)
        library = ".lib tt\n.lib nested.lib tt\n.endl tt\n"
    _write(tmp_path, "models/top.lib", library)
    raw = _deck(tmp_path, "raw.cir", ["tt"], "models/top.lib")
    assert _op_current(str(raw), tmp_path / "raw", 1) == pytest.approx(expected)
    root, job = _model_job(body, tmp_path / "job", captured=captured)
    staged = _staged_deck(root, job, ["tt"])
    assert _op_current(str(staged), tmp_path / "staged", 1) == pytest.approx(expected)


@requires_ngspice(min_major=46)
def test_library_cards_in_included_fragments_inherit_the_calling_section(tmp_path):
    body = _section_tree(tmp_path)
    _write(
        tmp_path,
        "models/top.lib",
        ".lib ss\n.include unused.inc\n.endl ss\n"
        ".lib tt\n.include selected.inc\n.endl tt\n",
    )
    _write(tmp_path, "models/unused.inc", ".lib x/other.lib ss\n")
    _write(tmp_path, "models/selected.inc", ".lib y/active.lib tt\n")
    raw = _deck(tmp_path, "raw.cir", ["tt"], "models/top.lib")
    current = _op_current(str(raw), tmp_path / "raw", 1)
    assert current == pytest.approx(-0.5e-3)
    root, job = _model_job(body, tmp_path / "job", captured=False)
    assert _op_current(
        str(_staged_deck(root, job, ["tt"])), tmp_path / "staged", 1
    ) == pytest.approx(current)


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("process", [["tt", "ss"], ["ss", "tt"]])
@pytest.mark.parametrize("active_in_ss", [False, True])
def test_inactive_include_resolution_does_not_bind_another_corner(
    tmp_path, process, active_in_ss
):
    body = _write(tmp_path, "body.cir", "Vd d 0 1\nR0 d 0 1meg\n")
    section = "use" if active_in_ss else "empty"
    _write(
        tmp_path,
        "models/top.lib",
        ".lib tt\n.lib x/seed.lib tt\n.lib shared.lib empty\n.lib tt.lib tt\n.endl tt\n"
        f".lib ss\n.lib y/seed.lib ss\n.lib shared.lib {section}\n"
        ".lib ss.lib ss\n.endl ss\n",
    )
    _write(tmp_path, "models/x/seed.lib", ".lib tt\n* seed\n.endl tt\n")
    _write(tmp_path, "models/y/seed.lib", ".lib ss\n* seed\n.endl ss\n")
    _write(
        tmp_path,
        "models/shared.lib",
        ".lib use\n.include spare/inner.cir\n.endl use\n"
        ".lib empty\n* empty\n.endl empty\n",
    )
    _write(tmp_path, "models/x/spare/inner.cir", "Rx d 0 1k\n")
    _write(tmp_path, "models/y/spare/inner.cir", "Ry d 0 2k\n")
    # Even a discarded include must visit the actual directory for this corner.
    _write(tmp_path, "models/x/spare/load.cir", "Rload d 0 1k\n")
    _write(tmp_path, "models/y/spare/load.cir", "Rload d 0 2k\n")
    for corner in process:
        _write(
            tmp_path,
            f"models/{corner}.lib",
            f".lib {corner}\n.include load.cir\n.endl\n",
        )
    raw = [
        _deck(tmp_path, f"raw{n}.cir", [corner], "models/top.lib")
        for n, corner in enumerate(process)
    ]
    currents = {"tt": -1.001e-3, "ss": -1.001e-3 if active_in_ss else -0.501e-3}
    expected = [currents[corner] for corner in process]
    assert _currents(tmp_path, raw, "raw") == pytest.approx(expected)
    root, job = _model_job(body, tmp_path / "job", captured=False, process=process)
    staged = [
        _staged_deck(root, job, [corner], f"corner{n}.cir")
        for n, corner in enumerate(process)
    ]
    assert _currents(tmp_path, staged, "staged") == pytest.approx(expected)


_CORNERS = [
    # (corners.process, the current each corner's deck measures raw)
    (["ss"], (-1e-3,)),
    (["tt", "ss"], (-0.5e-3, -1e-3)),
    (["ss", "tt"], (-1e-3, -0.5e-3)),
    ([{"name": "ss_tt", "sections": ["ss", "tt"]}], (-1e-3,)),
    ([{"name": "tt_ss", "sections": ["tt", "ss"]}], (-0.5e-3,)),
    (["tt", {"name": "tt_ss", "sections": ["tt", "ss"]}], (-0.5e-3, -0.5e-3)),
]


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("process, expected", _CORNERS)
def test_each_corner_resolves_models_like_its_own_deck(
    tmp_path, captured, process, expected
):
    """The alternate corner, separate corners and one ordered bundle each
    measure what the engine measures for the same deck: a section's search
    state never leaks into another corner's selection."""
    body = _section_tree(tmp_path, ss_includes=True)
    raw = [
        _deck(tmp_path, f"raw{n}.cir", _cards(corner), "models/top.lib")
        for n, corner in enumerate(process)
    ]
    assert _currents(tmp_path, raw, "raw") == pytest.approx(list(expected))
    root, job = _model_job(body, tmp_path / "job", captured=captured, process=process)
    staged = [
        _staged_deck(root, job, _cards(corner), f"corner{n}.cir")
        for n, corner in enumerate(process)
    ]
    assert _currents(tmp_path, staged, "staged") == pytest.approx(
        _currents(tmp_path, raw, "again")
    )


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
def test_netlist_library_directory_follows_the_corner_models(tmp_path, captured):
    """The netlist's own ``.lib`` cards expand after the corner's model
    cards, so a file beside such a library cannot be found ahead of the
    model's own."""
    body = _write(tmp_path, "body.cir", ".lib nb/body.lib tt\n" + LOAD)
    _write(tmp_path, "nb/body.lib", ".lib tt\n* body library\n.endl tt\n")
    _write(tmp_path, "models/top.lib", ".lib tt\n.lib y/active.lib tt\n.endl tt\n")
    _write(tmp_path, "models/y/active.lib", ".lib tt\n.include inner.cir\n.endl tt\n")
    _write(tmp_path, "nb/inner.cir", ".param RVAL=1k\n")
    _write(tmp_path, "models/y/inner.cir", ".param RVAL=2k\n")
    root, job = _model_job(body, tmp_path / "job", captured=captured)
    raw = _deck(tmp_path, "raw.cir", ["tt"], "models/top.lib")
    staged = _staged_deck(root, job, ["tt"])
    assert _currents(tmp_path, [raw], "raw") == pytest.approx([-0.5e-3])
    assert _currents(tmp_path, [staged], "staged") == pytest.approx([-0.5e-3])


def _included_section_tree(tmp_path):
    body = _shared_tree(tmp_path)
    _write(
        tmp_path, "models/shared.lib", "* sections defined inline\n.include inner.cir\n"
    )
    for directory, resistance in [("x", "1k"), ("y", "2k")]:
        _write(
            tmp_path,
            f"models/{directory}/inner.cir",
            f".lib common\n.param RVAL={resistance}\n.endl common\n",
        )
    return body


def _load_tree(tmp_path, shared, inner):
    """``tt`` reads ``y/a.lib`` (2k) and ``ss`` reads ``x/a.lib`` (1k); both
    then select ``common`` of ``shared.lib``. ``inner`` holds the ``y/`` and
    ``x/`` texts of the ``inner.cir`` that ``shared.lib`` includes."""
    body = _write(tmp_path, "body.cir", "Vd d 0 1\nR0 d 0 1meg\n")
    _write(
        tmp_path,
        "models/top.lib",
        ".lib tt\n.lib y/a.lib tt\n.lib shared.lib common\n.endl tt\n"
        ".lib ss\n.lib x/a.lib ss\n.lib shared.lib common\n.endl ss\n",
    )
    _write(tmp_path, "models/y/a.lib", ".lib tt\nRa d 0 2k\n.endl tt\n")
    _write(tmp_path, "models/x/a.lib", ".lib ss\nRa d 0 1k\n.endl ss\n")
    _write(tmp_path, "models/shared.lib", shared)
    for directory, text in zip(("y", "x"), inner, strict=True):
        _write(tmp_path, f"models/{directory}/inner.cir", text)
    return body


_COMMON = ".lib common\nRs d 0 1k\n.endl common\n"
_OTHER_COMMON = ".lib common\nRs d 0 4k\n.endl common\n"
_ABOVE = "* include above the sections\n.include inner.cir\n" + _COMMON
_BELOW = "* include below the sections\n" + _COMMON + ".include inner.cir\n"
_INSIDE = ".lib common\n.include inner.cir\nRs d 0 1k\n.endl common\n"


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize("process", [["tt", "ss"], ["ss", "tt"]])
@pytest.mark.parametrize(
    "shared, inner",
    [
        (_ABOVE, ("Ri d 0 5k\n", "Ri d 0 7k\n")),
        (_ABOVE, ("* same\n", "* same\n")),
        (_INSIDE, ("* same\n", "* same\n")),
        (_BELOW, ("Ri d 0 5k\n", _OTHER_COMMON)),
    ],
    ids=["above-different", "above-identical", "inside-identical", "defined-above"],
)
def test_corners_share_a_copy_that_cannot_change_either_circuit(
    tmp_path, captured, process, shared, inner
):
    body = _load_tree(tmp_path, shared, inner)
    expected = [{"tt": -1.501e-3, "ss": -2.001e-3}[corner] for corner in process]
    raw = [
        _deck(tmp_path, f"raw{n}.cir", [corner], "models/top.lib")
        for n, corner in enumerate(process)
    ]
    assert _currents(tmp_path, raw, "raw") == pytest.approx(expected)
    root, job = _model_job(body, tmp_path / "job", captured=captured, process=process)
    staged = [
        _staged_deck(root, job, [corner], f"corner{n}.cir")
        for n, corner in enumerate(process)
    ]
    assert _currents(tmp_path, staged, "staged") == pytest.approx(expected)


def _one_sided_definition_tree(tmp_path):
    """Only ``x/inner.cir`` defines ``common`` ahead of the library's own, so
    a copy that suits ``ss`` would replace the section ``tt`` selects."""
    return _load_tree(tmp_path, _ABOVE, ("Ri d 0 5k\n", _OTHER_COMMON))


def _unused_section_definition_tree(tmp_path):
    """The same definition, reached from inside another section."""
    shared = ".lib unused\n.include inner.cir\n.endl unused\n" + _COMMON
    return _load_tree(tmp_path, shared, ("Ri d 0 5k\n", _OTHER_COMMON))


def _nested_definition_tree(tmp_path):
    """The same definition, one include further down."""
    _write(tmp_path, "models/x/deep.cir", _OTHER_COMMON)
    return _load_tree(tmp_path, _ABOVE, ("Ri d 0 5k\n", ".include deep.cir\n"))


def _section_opened_by_include_tree(tmp_path):
    """``open.inc`` starts ``common``, which runs on through ``inner.cir``."""
    _write(tmp_path, "models/open.inc", ".lib common\n")
    shared = ".include open.inc\n.include inner.cir\n.endl common\n"
    return _load_tree(tmp_path, shared, ("Rs d 0 1k\n", "Rs d 0 4k\n"))


_AMBIGUOUS = [
    # (tree, corners.process, raw current per deck, conflicting file, section)
    (_shared_tree, ["tt", "ss"], (-0.5e-3, -1e-3), "shared.lib", "ss"),
    (_included_section_tree, ["tt", "ss"], (-0.5e-3, -1e-3), "shared.lib", "ss"),
    (
        lambda tmp_path: _section_tree(tmp_path, ss_includes=True),
        ["tt", {"name": "ss_tt", "sections": ["ss", "tt"]}],
        (-0.5e-3, -1e-3),
        "y/active.lib",
        "tt",
    ),
    *(
        (tree, ["tt", "ss"], (-1.501e-3, -1.251e-3), "shared.lib", "ss")
        for tree in (
            _one_sided_definition_tree,
            _unused_section_definition_tree,
            _nested_definition_tree,
            _section_opened_by_include_tree,
        )
    ),
]


@requires_ngspice(min_major=46)
@pytest.mark.parametrize("captured", [False, True])
@pytest.mark.parametrize(
    "tree, process, expected, carrier, section",
    _AMBIGUOUS,
    ids=[
        "shared-library",
        "included-section",
        "corner-and-bundle",
        "one-sided-definition",
        "unused-section-definition",
        "nested-definition",
        "section-opened-by-include",
    ],
)
def test_dependency_resolving_differently_per_corner_is_refused(
    tmp_path, captured, tree, process, expected, carrier, section
):
    """One staged copy of a file cannot read two files: the engine reads
    another ``inner.cir`` for the second corner, so staging refuses by name
    rather than measure the wrong circuit for one of them."""
    body = tree(tmp_path)
    raw = [
        _deck(tmp_path, f"raw{n}.cir", _cards(corner), "models/top.lib")
        for n, corner in enumerate(process)
    ]
    assert _currents(tmp_path, raw, "raw") == pytest.approx(list(expected))
    with pytest.raises(sim.SimError) as excinfo:
        _model_job(body, tmp_path / "job", captured=captured, process=process)
    message = str(excinfo.value)
    assert message.startswith(
        "backend 'batch': models.lib: `.include` 'inner.cir' in "
        f"'{tmp_path / 'models' / carrier}' line 2 resolves to "
    )
    assert f"section {section!r} of library '{tmp_path / 'models/top.lib'}'" in message
    assert f"'{tmp_path / 'models/x/inner.cir'}'" in message
    assert f"'{tmp_path / 'models/y/inner.cir'}'" in message
    assert "one staged copy of the file cannot read both" in message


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
