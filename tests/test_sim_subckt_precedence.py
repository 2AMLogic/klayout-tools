"""``netlist_overrides.subckt`` when another ``.subckt`` of the same name comes
first (issue #10626): a netlist ``.lib`` section can hold the definition ngspice
uses, and so can the library a corner selects (issue #10631), which the deck
reads ahead of the netlist. Tests marked ``requires_ngspice`` compare klt's
verdict with the engine."""

import json
import os

import pytest

from helpers.tool_probes import requires_ngspice
from klayout_tools import sim
from klayout_tools import sim_subckt_override as ovr
from klayout_tools import sim_subckt_precedence as prec

NETLIST_DUT = ".subckt dut a b\nR1 a b 2k\n.ends\n"
LIBRARY_DUT = ".subckt dut a b\nR1 a b 1k\n.ends\n"
REPLACEMENT = ".subckt dut a b\nR9 a b 4k\n.ends\n"
BENCH = "V1 d 0 1\nXR d 0 dut\n"

FILES = {
    "m.lib": f"* lib\n.lib tt\n{LIBRARY_DUT}.endl tt\n.lib ss\n.param q=1\n.endl ss\n",
    "nested.lib": "* lib\n.lib tt\n.lib m.lib tt\n.endl tt\n.lib ss\n.endl ss\n",
    "including.lib": "* lib\n.lib tt\n.include dut.inc\n.endl tt\n",
    "outside.lib": f"* lib\n{LIBRARY_DUT}.lib tt\n.param q=1\n.endl tt\n",
    "split_name.lib": "* lib\n.lib tt\n.subckt\n+ DUT a b\nR1 a b 1k\n.ends\n.endl\n",
    "local.lib": f"* lib\n.lib tt\n.subckt o a b\n{LIBRARY_DUT}.ends\n.endl tt\n",
    "outer.lib": "* lib\n.lib tt\n.subckt outer a b\nR1 a b 1k\n.ends\n.endl tt\n",
    "dut.inc": f"* inc\n{LIBRARY_DUT}",
    "single_quoted.lib": f"* lib\n.lib 'tt'\n{LIBRARY_DUT}.endl tt\n",
    "double_quoted.lib": f'* lib\n.lib "TT"\n{LIBRARY_DUT}.endl tt\n',
    "nested_quoted.lib": "* lib\n.lib tt\n.lib 'm.lib' \"tt\"\n.endl tt\n",
    "quoted_nested.lib": "* lib\n.lib 'tt'\n.lib m.lib tt\n.endl tt\n",
    "nested_open_quote.lib": "* lib\n.lib tt\n.lib m.lib'tt\n.endl tt\n",
    "nested_empty_quotes.lib": '* lib\n.lib tt\n.lib m.lib""tt\n.endl tt\n',
    "nested_semicolon.lib": "* lib\n.lib tt\n.lib 'a;b.lib'tt\n.endl tt\n",
    "a;b.lib": f"* lib\n.lib tt\n{LIBRARY_DUT}.endl tt\n",
    "long_words.lib": f"* lib\n.library tt\n{LIBRARY_DUT}.endlib\n",
    "after_endl.lib": f"* lib\n.lib tt\n.param q=1\n.endl\n{LIBRARY_DUT}",
    "nested_unselected.lib": "* lib\n.lib tt\n.lib m.lib 'ss'\n.endl tt\n",
    "repl.cir": REPLACEMENT,
    "bom_header.lib": f"\ufeff.lib tt\n{LIBRARY_DUT}.endl\n",
    "bom_card.inc": "\ufeff.lib m.lib tt\n",
    "bom_dut.inc": f"\ufeff{LIBRARY_DUT}",
}
_NESTED = f".subckt outer a b\n{NETLIST_DUT}X1 a b dut\n.ends\nV1 d 0 1\nXR d 0 outer\n"

#: Netlist body -> whether ngspice uses the library's definition (1k) and not
#: the netlist's own (2k), the one an override replaces.
LAYOUTS = {
    "library first": (f".lib m.lib tt\n{NETLIST_DUT}{BENCH}", True),
    "library last": (f"{NETLIST_DUT}.lib m.lib tt\n{BENCH}", False),
    "upper-case section": (f".lib m.lib TT\n{NETLIST_DUT}{BENCH}", True),
    "card split by +": (f".lib\n+ m.lib tt\n{NETLIST_DUT}{BENCH}", True),
    "name split by +": (f".lib split_name.lib tt\n{NETLIST_DUT}{BENCH}", True),
    "unselected section": (f".lib m.lib ss\n{NETLIST_DUT}{BENCH}", False),
    "outside any section": (f".lib outside.lib tt\n{NETLIST_DUT}{BENCH}", False),
    "nested library": (f".lib nested.lib tt\n{NETLIST_DUT}{BENCH}", True),
    "include in a library": (f".lib including.lib tt\n{NETLIST_DUT}{BENCH}", True),
    "local to a library cell": (f".lib local.lib tt\n{NETLIST_DUT}{BENCH}", False),
    "outside every section": (f".lib after_endl.lib tt\n{NETLIST_DUT}{BENCH}", False),
    "library read in a cell and again outside it": (
        f".subckt o a b\n.lib m.lib tt\n.ends\n.lib m.lib tt\n{NETLIST_DUT}{BENCH}",
        True,
    ),
    "netlist's own is local": (f".lib m.lib tt\n{_NESTED}", False),
    "enclosing cell in a library": (f".lib outer.lib tt\n{_NESTED}", True),
    "BOM before a section header": (
        f".lib bom_header.lib tt\n{NETLIST_DUT}{BENCH}",
        True,
    ),
    "BOM before an included .lib": (
        f".include bom_card.inc\n{NETLIST_DUT}{BENCH}",
        True,
    ),
    "BOM before an included .subckt": (
        f".include bom_dut.inc\n{NETLIST_DUT}{BENCH}",
        True,
    ),
    **{
        f"spelled {card}": (f"{card}\n{NETLIST_DUT}{BENCH}", shadowed)
        for card, shadowed in {
            '.lib "m.lib" "tt"': True,
            ".lib m.lib 'tt'": True,
            ".lib m.lib 'ss'": False,
            '.lib m.lib"tt"': True,
            '.lib "m.lib""tt"': True,
            '.lib m.lib tt"': True,
            ".lib single_quoted.lib tt": True,
            ".lib double_quoted.lib tt": True,
            '.lib single_quoted.lib "tt"': True,
            ".lib nested_quoted.lib tt": True,
            '.lib quoted_nested.lib "tt"': True,
            ".lib nested_unselected.lib 'tt'": False,
            ".lib m.lib'tt": True,
            '.lib m.lib"tt': True,
            ".lib m.lib'ss": False,
            ".lib m.lib''tt": True,
            '.lib m.lib""tt': True,
            ".lib 'm.lib'tt": True,
            '.lib "m.lib\'tt"': True,
            ".lib 'a;b.lib'tt": True,
            ".lib nested_open_quote.lib tt": True,
            ".lib nested_empty_quotes.lib tt": True,
            ".lib nested_semicolon.lib tt": True,
            ".lib long_words.lib tt": True,
        }.items()
    },
}


def _write(tmp_path, body, **files):
    for name, text in {**FILES, **files}.items():
        (tmp_path / name).write_text(text)
    netlist = tmp_path / "body.cir"
    netlist.write_text("* body\n" + body)
    return str(netlist)


def _apply(tmp_path, body, names=("dut",), replacements=("repl.cir",), **kwargs):
    netlist = _write(tmp_path, body)
    entries = [
        {"name": name, "replacement": replacement}
        for name, replacement in zip(names, replacements, strict=True)
    ]
    specs = ovr.parse_spec({"subckt": entries}, str(tmp_path))
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    return ovr.apply_overrides(netlist, specs, work_dir=str(work), **kwargs)


def _run(tmp_path, body, *, override=True, **fields):
    _write(tmp_path, body)
    request = {
        "netlist": "body.cir",
        "analysis": {"kind": "op", "args": ""},
        "measurements": [{"name": "i", "expr": "i(v1)"}],
        **fields,
    }
    if override:
        request["netlist_overrides"] = {
            "subckt": [{"name": "dut", "replacement": "repl.cir"}]
        }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    report = sim.run_sim(str(path), backend="local")
    assert report["status"] == "pass", report["corners"][0]["diagnostics"]
    (measured,) = report["corners"][0]["measurements"]
    return report, measured["value"]


@pytest.mark.parametrize("body, shadowed", LAYOUTS.values(), ids=LAYOUTS)
def test_override_is_refused_only_when_an_earlier_definition_wins(
    tmp_path, body, shadowed
):
    if shadowed:
        with pytest.raises(ovr.OverrideError, match="ambiguous.*would have no effect"):
            _apply(tmp_path, body)
        return
    path, (entry,) = _apply(tmp_path, body)
    assert "repl.cir" in open(path).read()
    assert "not_scanned" not in entry


@requires_ngspice(min_major=47)
@pytest.mark.parametrize("body, shadowed", LAYOUTS.values(), ids=LAYOUTS)
def test_the_verdict_matches_the_definition_ngspice_uses(tmp_path, body, shadowed):
    """Without an override the current names the definition in effect. With one,
    a run that is not refused measures the replacement's 4k resistor."""
    _, current = _run(tmp_path, body, override=False)
    assert current == pytest.approx(-1e-3 if shadowed else -0.5e-3)

    if shadowed:
        with pytest.raises(sim.SimError, match="ambiguous"):
            _run(tmp_path, body)
        return
    report, current = _run(tmp_path, body)
    assert current == pytest.approx(-0.25e-3)
    (entry,) = report["environment"]["netlist_overrides"]["subckt"]
    assert entry["name"] == "dut" and "not_scanned" not in entry


def test_the_refusal_names_the_library_line_and_section(tmp_path):
    with pytest.raises(ovr.OverrideError) as refused:
        _apply(tmp_path, LAYOUTS["library first"][0])
    assert f"'{tmp_path / 'm.lib'}' line 3 (.lib section tt)" in str(refused.value)


def test_absolute_library_under_the_exported_pdk_root_is_read(tmp_path, monkeypatch):
    monkeypatch.setenv("PDK_ROOT", str(tmp_path))
    body = f".lib {tmp_path / 'm.lib'} tt\n{NETLIST_DUT}{BENCH}"
    with pytest.raises(ovr.OverrideError, match="ambiguous"):
        _apply(tmp_path, body)


def test_include_left_to_the_pdk_root_is_read(tmp_path):
    body = f'.include "$PDK_ROOT/dut.inc"\n{NETLIST_DUT}{BENCH}'
    with pytest.raises(ovr.OverrideError, match=r"dut\.inc' line 2 comes before"):
        _apply(tmp_path, body, pdk_root=str(tmp_path))


def test_request_pdk_root_reaches_the_check(tmp_path, monkeypatch):
    """``models.pdk_root`` is what the corners expand ``$PDK_ROOT`` with."""
    monkeypatch.delenv("PDK_ROOT", raising=False)
    root = tmp_path / "pdk"
    (root / "sky130A" / "libs.tech" / "ngspice").mkdir(parents=True)
    (root / "dut.inc").write_text(FILES["dut.inc"])
    body = f'.include "$PDK_ROOT/dut.inc"\n{NETLIST_DUT}{BENCH}'
    models = {"pdk": "sky130A", "pdk_root": str(root)}
    with pytest.raises(sim.SimError, match=r"dut\.inc' line 2 comes before"):
        _run(tmp_path, body, models=models)


def test_unread_references_ahead_of_the_replacement_are_disclosed(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("KLT_TEST_UNSET", raising=False)
    body = (
        f".lib 'gone.lib' tt\n.include $KLT_TEST_UNSET/x.inc\n{NETLIST_DUT}"
        f".lib later.lib tt\n{BENCH}"
    )
    _, (entry,) = _apply(tmp_path, body)
    assert entry["not_scanned"] == [
        {"target": "gone.lib", "reason": "unresolved"},
        {"target": "$KLT_TEST_UNSET/x.inc", "reason": "env_var"},
    ]


@requires_ngspice(min_major=47)
@pytest.mark.parametrize(
    "card, target",
    [
        (".lib m.lib tt x", "m.lib"),  # ngspice ignores the extra word
        (".lib m.lib'tt'x", "m.lib"),
        (".library m.lib tt", "m.lib"),  # and takes any longer directive word
        (".incl {dir}/dut.inc", "{dir}/dut.inc"),
        (".lib in_section.lib tt", "m.lib"),
    ],
)
def test_card_klt_does_not_resolve_is_disclosed(tmp_path, card, target):
    """ngspice loads the library's definition from each of these."""
    nested = "* lib\n.lib tt\n.lib m.lib'tt'x\n.endl tt\n"
    (tmp_path / "in_section.lib").write_text(nested)
    card, target = (text.format(dir=tmp_path) for text in (card, target))
    report, current = _run(tmp_path, f"{card}\n{NETLIST_DUT}{BENCH}")
    assert current == pytest.approx(-1e-3)
    (entry,) = report["environment"]["netlist_overrides"]["subckt"]
    assert entry["not_scanned"] == [{"target": target, "reason": "unresolved"}]


def test_include_without_a_file_name_is_left_to_the_engine(tmp_path):
    _, (entry,) = _apply(tmp_path, f".include\n{NETLIST_DUT}{BENCH}")
    assert "not_scanned" not in entry


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads any file")
def test_library_without_read_permission_is_disclosed(tmp_path):
    _write(tmp_path, "")
    (tmp_path / "secret.lib").write_text(FILES["m.lib"])
    (tmp_path / "secret.lib").chmod(0)
    _, (entry,) = _apply(tmp_path, f".lib secret.lib tt\n{NETLIST_DUT}{BENCH}")
    # The copy that was checked names the library by its absolute path.
    target = str(tmp_path / "secret.lib")
    assert entry["not_scanned"] == [{"target": target, "reason": "unreadable"}]


@requires_ngspice(min_major=47)
def test_library_only_ngspice_can_find_is_disclosed_in_the_report(
    tmp_path, monkeypatch
):
    """``NGSPICE_INPUT_DIR`` adds a directory klt does not search, so this run
    passes with the library's definition; the report has to say so."""
    hidden = tmp_path / "hidden"
    hidden.mkdir()
    (hidden / "hidden.lib").write_text(FILES["m.lib"])
    monkeypatch.setenv("NGSPICE_INPUT_DIR", str(hidden))
    report, current = _run(tmp_path, f".lib hidden.lib tt\n{NETLIST_DUT}{BENCH}")
    assert current == pytest.approx(-1e-3)
    (entry,) = report["environment"]["netlist_overrides"]["subckt"]
    assert entry["not_scanned"] == [{"target": "hidden.lib", "reason": "unresolved"}]


def test_replacement_defining_another_overridden_name_first_is_refused(tmp_path):
    body = f".subckt amp a b\nR1 a b 1\n.ends\n{NETLIST_DUT}{BENCH}"
    _write(tmp_path, body)
    (tmp_path / "amp.cir").write_text(f".subckt amp a b\n.ends\n{LIBRARY_DUT}")
    with pytest.raises(ovr.OverrideError, match=r"amp\.cir' line 3 comes before"):
        _apply(tmp_path, body, ("amp", "dut"), ("amp.cir", "repl.cir"))


def test_the_outermost_definition_of_the_replacement_file_is_judged(tmp_path):
    body = LAYOUTS["library first"][0]
    _write(tmp_path, body)
    (tmp_path / "both.cir").write_text(
        f".subckt cell a b\n{NETLIST_DUT}.ends\n{REPLACEMENT}"
    )
    with pytest.raises(ovr.OverrideError, match="ambiguous"):
        _apply(tmp_path, body, replacements=("both.cir",))


def test_replacement_inside_another_replaced_subckt_is_refused(tmp_path):
    _write(tmp_path, _NESTED)
    (tmp_path / "outer.cir").write_text(".subckt outer a b\nR1 a b 3k\n.ends\n")
    with pytest.raises(ovr.OverrideError, match="not read by the rewritten netlist"):
        _apply(tmp_path, _NESTED, ("dut", "outer"), ("repl.cir", "outer.cir"))


def test_library_that_reads_itself_ends_the_walk(tmp_path):
    _write(tmp_path, "")
    (tmp_path / "loop.lib").write_text(
        ".lib tt\n.subckt x a b\n.lib loop.lib tt\n.ends\n.endl\n"
    )
    _, (entry,) = _apply(tmp_path, f".lib loop.lib tt\n{NETLIST_DUT}{BENCH}")
    assert "not_scanned" not in entry


# Issue #10631: the deck reads the corner's own cards ahead of the netlist, so
# a definition there wins over the replacement in every corner selecting it.

#: A netlist that selects no library itself.
BODY = f"{NETLIST_DUT}{BENCH}"


def _models_lib(section, lib="m.lib"):
    """``models.lib`` and a bare-string process corner."""
    return {"models": {"lib": lib}, "corners": {"process": [section]}}


def _section_lib(section, lib="m.lib"):
    """A ``corners.process`` bundle naming the library per section."""
    return {
        "corners": {
            "process": [{"name": "c", "sections": [{"lib": lib, "section": section}]}]
        }
    }


ROUTES = {"models.lib": _models_lib, "sections[].lib": _section_lib}

#: The request's library -> whether its ``tt`` section holds the definition
#: ngspice keeps (the ``LAYOUTS`` rows of the same names), and where.
CORNER_LIBRARIES = {
    "library": ("m.lib", True, r"m\.lib' line 3 \(\.lib section tt\)"),
    "nested library": ("nested.lib", True, r"m\.lib' line 3 \(\.lib section tt\)"),
    "include in a library": ("including.lib", True, r"dut\.inc' line 2"),
    "local to a library cell": ("local.lib", False, None),
    "outside any section": ("outside.lib", False, None),
    "outside every section": ("after_endl.lib", False, None),
}


@pytest.mark.parametrize("select", ROUTES.values(), ids=ROUTES)
def test_a_section_the_request_selects_is_judged_too(tmp_path, select):
    with pytest.raises(sim.SimError) as refused:
        _run(tmp_path, BODY, **select("tt"))
    assert (
        f".subckt dut in '{tmp_path / 'm.lib'}' line 3 (.lib section tt) comes "
        "before the replacement" in str(refused.value)
    )
    assert "which would have no effect" in str(refused.value)


@pytest.mark.parametrize("select", ROUTES.values(), ids=ROUTES)
@requires_ngspice(min_major=47)
def test_the_library_definition_is_the_one_ngspice_uses(tmp_path, select):
    """Without the override the library's 1k is in effect, not the netlist's."""
    _, current = _run(tmp_path, BODY, override=False, **select("tt"))
    assert current == pytest.approx(-1e-3)


@pytest.mark.parametrize("select", ROUTES.values(), ids=ROUTES)
@requires_ngspice(min_major=47)
def test_an_unselected_section_still_lets_the_replacement_run(tmp_path, select):
    """``ss`` defines no ``dut``: the netlist's own 2k is in effect without the
    override, and the replacement's 4k with it."""
    _, current = _run(tmp_path, BODY, override=False, **select("ss"))
    assert current == pytest.approx(-0.5e-3)
    report, current = _run(tmp_path, BODY, **select("ss"))
    assert current == pytest.approx(-0.25e-3)
    (entry,) = report["environment"]["netlist_overrides"]["subckt"]
    assert entry["name"] == "dut" and "not_scanned" not in entry


@pytest.mark.parametrize(
    "process", [["tt", "ss"], ["ss", "tt"]], ids=["tt first", "ss first"]
)
def test_one_corner_with_the_definition_refuses_the_request(tmp_path, process):
    """The rewritten netlist is every corner's, so one selected section with
    the definition would leave that corner on the original."""
    with pytest.raises(sim.SimError, match=r"m\.lib' line 3 \(\.lib section tt\)"):
        _run(tmp_path, BODY, models={"lib": "m.lib"}, corners={"process": process})


@pytest.mark.parametrize(
    "library, shadowed, where", CORNER_LIBRARIES.values(), ids=CORNER_LIBRARIES
)
def test_what_a_corner_library_holds_is_read_like_a_netlist_one(
    tmp_path, library, shadowed, where
):
    if shadowed:
        with pytest.raises(sim.SimError, match=where):
            _run(tmp_path, BODY, **_models_lib("tt", library))
        return
    report, _ = _run(tmp_path, BODY, **_models_lib("tt", library))
    (entry,) = report["environment"]["netlist_overrides"]["subckt"]
    assert "not_scanned" not in entry


@requires_ngspice(min_major=47)
def test_parameter_file_definition_is_judged_too(tmp_path):
    """``models.param_file`` is included ahead of every ``.lib`` card."""
    (tmp_path / "params.cir").write_text(f"* params\n.param q=1\n{LIBRARY_DUT}")
    fields = {"models": {"param_file": "params.cir"}}
    _, current = _run(tmp_path, BODY, override=False, **fields)
    assert current == pytest.approx(-1e-3)
    with pytest.raises(sim.SimError) as refused:
        _run(tmp_path, BODY, **fields)
    assert (
        f".subckt dut in '{tmp_path / 'params.cir'}' line 3 comes before the "
        "replacement" in str(refused.value)
    )


def test_a_library_klt_cannot_resolve_is_left_to_the_model_resolution(tmp_path):
    """The deck cannot be written without the library; that is the refusal."""
    with pytest.raises(sim.SimError, match="model library not found"):
        _run(tmp_path, BODY, **_models_lib("tt", "gone.lib"))


@requires_ngspice(min_major=47)
def test_a_card_only_ngspice_resolves_in_a_corner_library_is_disclosed(tmp_path):
    """klt lists what it cannot resolve; ngspice finds the 1k definition."""
    (tmp_path / "odd.lib").write_text(
        "* lib\n.lib ss\n.lib m.lib'tt'x\n.param q=1\n.endl ss\n"
    )
    report, current = _run(tmp_path, BODY, **_models_lib("ss", "odd.lib"))
    assert current == pytest.approx(-1e-3)
    (entry,) = report["environment"]["netlist_overrides"]["subckt"]
    assert entry["not_scanned"] == [{"target": "m.lib", "reason": "unresolved"}]


def test_leading_cards_are_read_ahead_of_the_netlist(tmp_path):
    _write(tmp_path, BODY)
    netlist = str(tmp_path / "body.cir")
    lib = str(tmp_path / "m.lib")

    cards, deck = prec.read_definitions(netlist, leading=[(lib, "tt")])
    assert [card.name for card in deck] == ["dut"]
    assert cards[0] is deck[0] and cards[0].path == lib

    cards, deck = prec.read_definitions(netlist, leading=[(lib, "ss")])
    assert deck == [] and cards[0].name == "dut" and cards[0].path != lib


def test_a_leading_file_klt_cannot_read_is_listed_not_raised(tmp_path):
    _write(tmp_path, BODY)
    gone = os.path.realpath(str(tmp_path / "gone.lib"))
    cards, deck = prec.read_definitions(
        str(tmp_path / "body.cir"), leading=[(gone, "tt")]
    )
    assert deck == [prec.Unread(gone, "unreadable", ())]
    assert len(cards) == 2 and cards[1].name == "dut"
