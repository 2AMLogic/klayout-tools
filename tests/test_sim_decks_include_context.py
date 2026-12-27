"""Deck-list reads in distinct search contexts and across library sections."""

from functools import partial

import pytest

from helpers.tool_probes import requires_ngspice
from klayout_tools import sim_decks as sd
from klayout_tools import sim_staging
from klayout_tools.sim import SimError
from test_sim_decks_include_search import (
    _DECK,
    LOAD_1K,
    LOAD_2K,
    _expected,
    _fixture_k,
    _ngspice_in,
    _planned,
    _request,
    _run,
    _staged,
    _tree,
    _vout,
    _write,
)


def _repeated_include(root, *, alias=True):
    _write(root, "b b/tech.inc", ".include values.inc\n")
    _write(root, "b b/values.inc", ".param rload=2000\n")
    _write(root, "a/values.inc", ".param rload=1000\n")
    files = ["b b/tech.inc", "b b/values.inc", "a/values.inc"]
    cards = '.include "b b/tech.inc"\n'
    if alias:
        (root / "a/tech.inc").symlink_to("../b b/tech.inc")
        files.append("a/tech.inc")
        cards += ".include a/tech.inc\n"
    else:
        # Even the same spelling can resolve differently after a new directory.
        _write(root, "a/start.inc", "* start\n")
        files.append("a/start.inc")
        cards += '.include a/start.inc\n.include "b b/tech.inc"\n'
    return cards + "R2 out 0 {rload}\n", files


def _shared_library_card(root):
    _write(root, "common.inc", ".lib leaf.lib ff\n")
    cards = ""
    files = ["common.inc"]
    for directory, value in [("p p", 2000), ("q q", 1000)]:
        lib = f"{directory}/models.lib"
        leaf = f"{directory}/leaf.lib"
        _write(root, lib, ".lib tt\n.include ../common.inc\n.endl tt\n")
        _write(root, leaf, f".lib ff\n.param rload={value}\n.endl ff\n")
        cards += f'.lib "{lib}" tt\n'
        files.extend([lib, leaf])
    return cards + "R2 out 0 {rload}\n", files


def _nested_library(
    root, *, header=".lib tt", reference=".lib leaf.lib ff", included=False
):
    section = f"{header}\n{reference}\n.endl tt\n"
    files = ["models.lib", "leaf.lib", "load.lib"]
    if included:
        _write(root, "sections.inc", section)
        section = ".include sections.inc\n"
        files.append("sections.inc")
    _write(root, "models.lib", "* models\n" + section)
    _write(root, "leaf.lib", "* leaf\n.lib ff\n.lib load.lib ss\n.endl ff\n")
    _write(root, "load.lib", f"* load\n.lib ss\n{LOAD_1K}.endl ss\n")
    return ".lib models.lib tt\n", files


def _repeated_library_reference(root):
    """The same ``.lib`` card, included before and after ``q/`` joins."""
    section = (
        ".include warm.inc\n.include refs.inc\n.lib q/add.lib ss\n.include refs.inc\n"
    )
    _write(root, "p p/models.lib", f".lib tt\n{section}.endl tt\n")
    _write(root, "warm.inc", "* warm\n")
    _write(root, "refs.inc", ".lib child.lib ff\n")
    _write(root, "p p/child.lib", ".lib ff\n.param rload=2000\n.endl ff\n")
    _write(root, "q/child.lib", ".lib ff\n.param rload=1000\n.endl ff\n")
    _write(root, "q/add.lib", ".lib ss\n.endl ss\n")
    files = ["p p/models.lib", "warm.inc", "refs.inc", "q/add.lib"]
    files += ["p p/child.lib", "q/child.lib"]
    cards = '.lib "p p/models.lib" tt\nR2 out 0 {rload}\n'
    return cards, files


def _second_section(root):
    """ngspice reads a library once: a second section of it brings no
    ``q/deep/``."""
    _write(
        root,
        "p p/two.lib",
        ".include deep/init.inc\n.lib aa\n.endl aa\n.lib bb\n.endl bb\n",
    )
    _write(root, "p p/deep/init.inc", "* init\n")
    _write(root, "q/add.lib", ".lib ss\n.endl ss\n")
    _write(root, "q/deep/init.inc", "* other init\n")
    _write(root, "q/deep/leaf.inc", LOAD_2K)
    _write(root, "z/end.lib", ".lib ee\n.include leaf.inc\n.endl ee\n")
    _write(root, "z/leaf.inc", LOAD_1K)
    cards = (
        '.lib "p p/two.lib" aa\n.lib q/add.lib ss\n'
        '.lib "p p/two.lib" bb\n.lib z/end.lib ee\n'
    )
    files = ["p p/two.lib", "p p/deep/init.inc", "q/add.lib"]
    return cards, [*files, "z/end.lib", "z/leaf.inc"]


@pytest.fixture(
    params=[
        pytest.param(_repeated_include, id="alias"),
        pytest.param(partial(_repeated_include, alias=False), id="new-directory"),
        pytest.param(_shared_library_card, id="shared"),
        pytest.param(
            partial(_nested_library, header=".lib tt // corner"), id="header-slashes"
        ),
        pytest.param(
            partial(_nested_library, header=".lib tt $corner"), id="header-dollar"
        ),
        pytest.param(
            partial(_nested_library, reference=".lib leaf.lib // c\n+ ff"),
            id="reference-slashes",
        ),
        pytest.param(
            partial(_nested_library, reference=".lib leaf.lib $c\n+ ff"),
            id="reference-dollar",
        ),
        pytest.param(partial(_nested_library, included=True), id="included"),
        pytest.param(
            partial(_nested_library, included=True, header=".lib tt $corner"),
            id="included-header-dollar",
        ),
        pytest.param(_repeated_library_reference, id="repeated-reference"),
        pytest.param(_second_section, id="second-section"),
    ]
)
def deck(tmp_path, request):
    cards, files = request.param(tmp_path)
    _write(tmp_path, "deck.spice", _DECK.format(includes=cards))
    return files


def test_stages_every_dependency(tmp_path, deck):
    assert _staged(_planned(tmp_path), tmp_path) == _expected(*deck)


@requires_ngspice(min_major=47)
def test_unit_matches_ngspice(tmp_path, deck):
    assert _ngspice_in(tmp_path) == pytest.approx(0.5)
    report = _run(tmp_path, tmp_path / "out")
    assert report["status"] == "pass", report
    assert _vout(tmp_path / "out/u0/out.txt") == pytest.approx(0.5)


def _input_request(root, name):
    _write(root, "extras/load.inc", LOAD_2K)
    request = _request(root)
    request["decks"][0]["inputs"] = [{"path": "extras/load.inc", "name": name}]
    return request


def test_declared_input_that_wins_the_search_is_refused(tmp_path):
    root = _tree(tmp_path, "E")
    request = _input_request(root, "deep/load.inc")
    with pytest.raises(SimError) as caught:
        sd.plan_deck_units(request, request_dir=str(root))
    assert "'deep/load.inc'" in str(caught.value)
    assert "'one/deep/load.inc'" in str(caught.value)


def test_declared_input_after_the_winner_is_allowed(tmp_path):
    root = _tree(tmp_path, "E")
    request = _input_request(root, "two/deep/load.inc")
    unit = sd.plan_deck_units(request, request_dir=str(root))[0]
    assert ("one/deep/load.inc", "one/deep/load.inc") in _staged(unit, root)


def test_declared_input_can_also_shadow_a_library(tmp_path):
    _write(tmp_path, "deck.spice", "* deck\n.lib one/models.lib tt\n")
    _write(tmp_path, "one/models.lib", ".lib tt\n.lib leaf.lib ff\n.endl tt\n")
    _write(tmp_path, "one/leaf.lib", ".lib ff\n.endl ff\n")
    request = _input_request(tmp_path, "leaf.lib")
    with pytest.raises(SimError, match=r"'one/leaf.lib'.*'leaf.lib'"):
        sd.plan_deck_units(request, request_dir=str(tmp_path))


def test_repeated_includes_do_not_expand_exponentially(tmp_path):
    _write(tmp_path, "deck.spice", "* deck\n.include 0.inc\n")
    for level in range(40):
        _write(tmp_path, f"{level}.inc", f".include {level + 1}.inc\n" * 2)
    _write(tmp_path, "40.inc", "* leaf\n")
    assert len(_planned(tmp_path)["includes"]) == 41


def test_included_section_boundaries_apply_to_the_rest_of_the_library(tmp_path):
    _write(tmp_path, "deck.spice", "* deck\n.lib models.lib tt\n")
    _write(tmp_path, "open.inc", ".lib tt\n")
    _write(tmp_path, "close.inc", ".endl tt\n")
    _write(
        tmp_path,
        "models.lib",
        ".include open.inc\n.lib leaf.lib ff\n.include close.inc\n.lib absent.lib ss\n",
    )
    _write(tmp_path, "leaf.lib", ".lib ff\n.endl ff\n")
    assert _staged(_planned(tmp_path), tmp_path) == _expected(
        "models.lib", "open.inc", "leaf.lib", "close.inc"
    )


def _library_order(root):
    """``p/x.lib`` then ``q/y.lib``, whose ``leaf.inc`` both directories hold."""
    root.mkdir(parents=True)
    _write(root, "deck.spice", _DECK.format(includes=_fixture_k(root)))


@requires_ngspice(min_major=47)
def test_library_directory_below_a_split_name_is_not_searched(tmp_path):
    # ngspice splits a library's absolute directory, so `p/` is never searched.
    root = tmp_path / "my proj" / "deck"
    _library_order(root)
    assert _staged(_planned(root), root) == _expected(
        "p/x.lib", "q/y.lib", "q/leaf.inc"
    )
    assert _ngspice_in(root) == pytest.approx(2 / 3)
    assert _run(root, tmp_path / "out")["status"] == "pass"
    assert _vout(tmp_path / "out/u0/out.txt") == pytest.approx(2 / 3)


def test_output_below_a_split_name_is_refused_when_it_changes_the_search(tmp_path):
    root = tmp_path / "deck"
    _library_order(root)
    with pytest.raises(SimError, match=r"'p/leaf.inc'.*does not search.*my out"):
        _run(root, tmp_path / "my out")
    assert not (tmp_path / "my out" / "u0").exists()


def test_every_copy_of_an_aliased_include_counts_against_the_byte_cap(
    tmp_path, monkeypatch
):
    _write(tmp_path, "a.inc", "*" * 600 + "\n")
    (tmp_path / "b.inc").symlink_to("a.inc")
    monkeypatch.setattr(sim_staging, "MAX_STAGED_BYTES", 1000)
    _write(tmp_path, "deck.spice", "* deck\n.include a.inc\n.include a.inc\n")
    assert len(_planned(tmp_path)["includes"]) == 1
    _write(tmp_path, "deck.spice", "* deck\n.include a.inc\n.include b.inc\n")
    with pytest.raises(SimError, match="include closure exceeds"):
        _planned(tmp_path)


def test_quoted_library_directory_below_the_deck_is_still_planned(tmp_path):
    # ngspice drops the quote. Only a split location could not be reproduced.
    _write(tmp_path, "deck.spice", '* deck\n.lib "b\'b/x.lib" tt\n')
    _write(tmp_path, "b'b/x.lib", ".lib tt\n.include leaf.inc\n.endl tt\n")
    _write(tmp_path, "b'b/leaf.inc", "* leaf\n")
    assert _staged(_planned(tmp_path), tmp_path) == _expected(
        "b'b/x.lib", "b'b/leaf.inc"
    )
