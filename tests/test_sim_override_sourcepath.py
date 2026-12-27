"""The original, overridden and gated decks resolve each directive in context."""

from pathlib import Path

import pytest

from helpers import sim_override_layouts as layout
from helpers.sim_include_search_fixtures import _op_current, _write
from helpers.tool_probes import requires_ngspice
from klayout_tools import sim_netlist_includes as ni
from klayout_tools import sim_staging as staging
from klayout_tools import sim_subckt_override as ovr


def _split_dir(root, directory, *, alias=False, later=True, prefix=False):
    _write(root, f"{directory}/y.cir", layout.NEAR)
    cards = []
    if alias:
        real = _write(root, "a/h.cir", "* header\n")
        (root / directory / "h.cir").symlink_to(real)
        cards.append(".include a/h.cir")
    else:
        _write(root, f"{directory}/h.cir", "* header\n")
    cards.append(f'.include "{directory}/h.cir"')
    if later:
        _write(root, "c/z.cir", "* another directory\n")
        _write(root, "c/y.cir", layout.FAR)
        cards.append(".include c/z.cir")
    if prefix:
        _write(root, "b/y.cir", ".param RVAL=4k\n")
    return layout.body(root, *cards, ".include y.cir", layout.DUT.rstrip())


def _nested_return(root):
    _write(root, "outer dir/h.cir", '.include "../inner dir/z.cir"\n')
    _write(root, "inner dir/z.cir", "* nested include\n")
    _write(root, "inner dir/y.cir", layout.FAR)
    _write(root, "outer dir/y.cir", layout.NEAR)
    return layout.body(
        root, '.include "outer dir/h.cir"', ".include y.cir", layout.DUT.rstrip()
    )


def _lib_symlink(root, *, shadow):
    real = _write(root, "shared/models.lib", layout.SECTION.format("* header\n"))
    link = root / "lib/models.lib"
    link.parent.mkdir()
    link.symlink_to(real)
    _write(root, "shared/extra.lib", layout.SECTION.format(layout.NEAR))
    if shadow:
        _write(root, "lib/extra.lib", layout.SECTION.format(layout.FAR))
    return layout.body(
        root, ".lib lib/models.lib tt", ".lib extra.lib tt", layout.DUT.rstrip()
    )


def _parent_of_split_dir(root):
    """``b b/../a`` is split as written, so ``a`` is never searched."""
    _write(root, "b b/n.cir", ".include ../a/x.cir\n.include params.cir\n")
    _write(root, "a/x.cir", "* beside the other parameters\n")
    _write(root, "a/params.cir", ".param RVAL=3k\n")
    _write(root, "b b/params.cir", layout.NEAR)
    return layout.body(root, '.include "b b/n.cir"', layout.DUT.rstrip())


#: Directory names ngspice splits or transforms beyond space, ``,`` and ``;``,
#: each reached by one path and by two.
_ODD_DIRS = {"ampersand": "b&b", "quote": "b'b", "brace": "b{b", "backslash": "b\\b"}

CASES = [
    *(
        (
            f"{name}-{'alias' if alias else 'one-path'}",
            lambda r, d=directory, a=alias: _split_dir(r, d, alias=a),
            "c/y.cir",
            2000,
        )
        for name, directory in _ODD_DIRS.items()
        for alias in (False, True)
    ),
    ("parent-of-split", _parent_of_split_dir, "b b/n.cir", 1000),
    ("space", lambda r: _split_dir(r, "b b"), "c/y.cir", 2000),
    ("semicolon", lambda r: _split_dir(r, "b;b"), "c/y.cir", 2000),
    ("comma", lambda r: _split_dir(r, "b,b"), "c/y.cir", 2000),
    ("alias", lambda r: _split_dir(r, "b b", alias=True), "c/y.cir", 2000),
    ("nested-return", _nested_return, "outer dir/y.cir", 1000),
    ("plain", lambda r: _split_dir(r, "bb"), "bb/y.cir", 1000),
    ("parentheses", lambda r: _split_dir(r, "b(,b)"), "b(,b)/y.cir", 1000),
    (
        "recent-semicolon",
        lambda r: _split_dir(r, "b;b", later=False),
        "b;b/y.cir",
        1000,
    ),
    ("recent", lambda r: _split_dir(r, "b b", later=False), "b b/y.cir", 1000),
    ("prefix", lambda r: _split_dir(r, "b b", prefix=True), "b/y.cir", 4000),
    (
        "library-shadow",
        lambda r: _lib_symlink(r, shadow=True),
        "shared/extra.lib",
        1000,
    ),
    ("library-only", lambda r: _lib_symlink(r, shadow=False), "shared/extra.lib", 1000),
]


def _copies(root, deck):
    work = root.parent / "copies"
    work.mkdir()
    item = ovr.SubcktOverride("dut", str(layout.replacement(root)))
    override, _ = ovr.apply_overrides(str(deck), [item], work_dir=str(work))
    gated = ni.absolutize_closure(
        str(deck), deck.read_text(), str(work), top_name="gate.cir"
    )
    return Path(override), Path(gated)


@pytest.fixture(params=CASES, ids=[case[0] for case in CASES])
def design(tmp_path, request):
    _, build, wanted, resistance = request.param
    root = tmp_path / "design"
    return build(root), root / wanted, resistance


def test_rewritten_targets(design):
    deck, wanted, _ = design
    root = deck.parent
    for path in _copies(root, deck):
        assert str(wanted) in path.read_text()


@requires_ngspice(min_major=46)
def test_engine_current(tmp_path, design):
    deck, _, resistance = design
    root = deck.parent
    plain = _op_current(str(deck), tmp_path / "plain", 1, source="v1")
    assert plain == pytest.approx(-1 / resistance)
    override, gated = _copies(root, deck)
    for path, expected in ((override, plain / 4), (gated, plain)):
        assert _op_current(
            str(path), tmp_path / path.stem, 1, source="v1"
        ) == pytest.approx(expected)


def test_repeated_spelling_in_edited_file_keeps_each_original_target(tmp_path):
    root = tmp_path / "design"
    for directory in ("first dir", "second dir"):
        _write(root, f"{directory}/h.cir", "* header\n")
        _write(root, f"{directory}/param.cir", f"* {directory}\n")
    deck = layout.body(
        root,
        '.include "first dir/h.cir"',
        ".inc param.cir",
        layout.DUT.rstrip(),
        '.include "second dir/h.cir"',
        ".inc param.cir",
    )
    override, gated = _copies(root, deck)
    edited = deck.read_text().replace(layout.DUT, "* relocated instance\n" + layout.DUT)
    copies = ovr.write_closure_copies(
        str(deck),
        {str(deck): edited},
        work_dir=str(tmp_path),
        top_name="sensitivity.cir",
    )
    for path in (override, gated, Path(copies[str(deck)])):
        params = [
            line for line in path.read_text().splitlines() if line.startswith(".inc ")
        ]
        assert params == [
            f'.inc "{root / directory / "param.cir"}"'
            for directory in ("first dir", "second dir")
        ]


def test_missing_after_another_include_cannot_be_supplied_by_the_override(tmp_path):
    root = tmp_path / "design"
    deck = _split_dir(root, "b b")
    (root / "c/y.cir").unlink()
    _write(root, "models/reduced/y.cir", layout.FAR)
    with pytest.raises(ovr.OverrideError, match="y.cir"):
        _copies(root, deck)
    with pytest.raises(ni.IncludeRelocationError, match="y.cir"):
        ni.absolutize_closure(
            str(deck), deck.read_text(), str(tmp_path), top_name="gate.cir"
        )


def test_a_search_that_cannot_be_reproduced_is_an_override_error(tmp_path, monkeypatch):
    """A nested ``$NAME`` leads into a directory whose search words are not
    known; a later include that reaches it cannot be pinned."""
    root = tmp_path / "design"
    monkeypatch.setenv("KLT_TEST_MODELS", str(root / "m {x"))
    _write(root, "m {x/m.cir", "* models\n")
    _write(root, "sub/f.cir", ".include $KLT_TEST_MODELS/m.cir\n")
    _write(root, "other/g.cir", ".include late.cir\n")
    _write(root, "other/late.cir", "* late\n")
    cards = (".include sub/f.cir", ".include other/g.cir", layout.DUT.rstrip())
    deck = layout.body(root, *cards)
    with pytest.raises(ovr.OverrideError, match="cannot reproduce"):
        _copies(root, deck)
    assert not list((tmp_path / "copies").iterdir())


def test_stager_uses_the_last_completed_include_only_for_includes(tmp_path):
    deck = _nested_return(tmp_path)
    staged = staging.stage_netlist(str(deck), netlist_staged_name="top.cir")
    assert str(tmp_path / "outer dir/y.cir") in [
        item.source_path for item in staged.files
    ]

    _write(tmp_path, "outer dir/extra.lib", layout.SECTION.format(layout.NEAR))
    deck.write_text('.include "outer dir/h.cir"\n.lib extra.lib tt\n')
    with pytest.raises(staging.IncludeStagingError, match="extra.lib"):
        staging.stage_netlist(str(deck), netlist_staged_name="top.cir")


@requires_ngspice(min_major=46)
def test_carrier_precedes_the_previous_include_directory(tmp_path):
    root = tmp_path / "design"
    _write(root, "first dir/h.cir", "* previous include\n")
    _write(root, "first dir/y.cir", layout.FAR)
    _write(root, "sub dir/frag.cir", ".include y.cir\n")
    _write(root, "sub dir/y.cir", layout.NEAR)
    deck = layout.body(
        root,
        '.include "first dir/h.cir"',
        '.include "sub dir/frag.cir"',
        layout.DUT.rstrip(),
    )
    override, gated = _copies(root, deck)
    for path, expected in ((deck, -1e-3), (override, -0.25e-3), (gated, -1e-3)):
        assert _op_current(
            str(path), tmp_path / path.stem, 1, source="v1"
        ) == pytest.approx(expected)


@requires_ngspice(min_major=46)
def test_library_include_falls_back_to_the_completed_request_netlist(tmp_path):
    root = tmp_path / "top,dir"
    header = _write(tmp_path, "models/h.cir", "* header\n")
    _write(tmp_path, "models/lib.spi", layout.SECTION.format(".include params.cir\n"))
    _write(root, "params.cir", layout.NEAR)
    deck = layout.body(
        root, f".include {header}", ".lib lib.spi tt", layout.DUT.rstrip()
    )
    override, gated = _copies(root, deck)
    for path, expected in ((deck, -1e-3), (override, -0.25e-3), (gated, -1e-3)):
        assert _op_current(
            str(path), tmp_path / path.stem, 1, source="v1"
        ) == pytest.approx(expected)


@pytest.mark.parametrize("captured", [False, True])
def test_staged_model_uses_the_completed_netlist_directory(tmp_path, captured):
    root = tmp_path / "top,dir"
    body = _write(root, "body.cir", "* design\n")
    params = _write(root, "params.cir", layout.NEAR)
    _write(tmp_path, "model/top.lib", ".include params.cir\n")
    request = {
        "models": {"lib": "model/top.lib"},
        "corners": {"process": ["tt"]},
        "options": {"stage_model_inputs": True},
    }
    snapshot = (
        staging.stage_netlist(str(body), netlist_staged_name="netlist.cir")
        if captured
        else None
    )
    job = staging.stage_sim_job(
        request,
        str(body),
        request_dir=str(tmp_path),
        netlist_staged_name="netlist.cir",
        backend="batch",
        captured_netlist=snapshot,
    )
    assert str(params) in [item.source_path for item in job.files]
