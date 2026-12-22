"""Trailing comments on include and library directives in deck-list requests."""

from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_decks as sd
from test_sim_decks import deck_request


def _deck(tmp_path: Path, body: str) -> dict:
    request = deck_request(tmp_path, decks=[{"id": "u0", "deck": "deck.spice"}])
    (tmp_path / "deck.spice").write_text(body, encoding="utf-8")
    return request


@pytest.mark.parametrize("directive", [".include", ".inc"])
@pytest.mark.parametrize("comment", [" $ c", " ; c", " $", " ;"])
def test_commented_include_stages_the_named_file(tmp_path, directive, comment):
    (tmp_path / "x.inc").write_text(".param res=1k\n", encoding="utf-8")
    request = _deck(tmp_path, f"* deck\n{directive} x.inc{comment}\n")
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert unit["includes"] == [{"staged": str(tmp_path / "x.inc"), "name": "x.inc"}]
    assert unit["host_resolved"] == []


@pytest.mark.parametrize("comment", [" $ c", " ; c"])
def test_commented_lib_reference_stages_the_file(tmp_path, comment):
    (tmp_path / "corners.lib").write_text("* lib\n", encoding="utf-8")
    request = _deck(tmp_path, f"* deck\n.lib corners.lib tt{comment}\n")
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert unit["includes"] == [
        {"staged": str(tmp_path / "corners.lib"), "name": "corners.lib"}
    ]
    assert unit["host_resolved"] == []


def test_commented_include_inside_a_staged_include_is_followed(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "leaf.spice").write_text("* leaf\n", encoding="utf-8")
    (tmp_path / "sub" / "mid.spice").write_text(
        ".include leaf.spice ; the leaf\n", encoding="utf-8"
    )
    request = _deck(tmp_path, "* deck\n.inc sub/mid.spice $ mids\n")
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert [entry["name"] for entry in unit["includes"]] == [
        "sub/mid.spice",
        "sub/leaf.spice",
    ]
    assert unit["host_resolved"] == []


@pytest.mark.parametrize("comment", [" $ c", " ; c"])
@pytest.mark.parametrize(
    "reference, target",
    [
        (
            ".include $PDK_ROOT/sky130A/libs.tech/x.spice",
            "$PDK_ROOT/sky130A/libs.tech/x.spice",
        ),
        (
            ".inc ${PDK_ROOT}/sky130A/libs.tech/x.spice",
            "${PDK_ROOT}/sky130A/libs.tech/x.spice",
        ),
        (
            ".lib $PDK_ROOT/sky130A/libs.tech/x.lib.spice tt",
            "$PDK_ROOT/sky130A/libs.tech/x.lib.spice",
        ),
    ],
)
def test_commented_env_var_reference_left_to_the_executing_host(
    tmp_path, monkeypatch, reference, target, comment
):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    request = _deck(tmp_path, f"* deck\n{reference}{comment}\n")
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert unit["includes"] == []
    assert unit["host_resolved"] == [target]


@pytest.mark.parametrize(
    "reference, name",
    [
        ('"a ; b.inc"', "a ; b.inc"),
        ('"a ; b.inc" ; c', "a ; b.inc"),
        ("O'Brien.inc $ c", "O'Brien.inc"),
    ],
)
def test_filename_keeps_its_own_comment_markers(tmp_path, reference, name):
    (tmp_path / name).write_text("* inc\n", encoding="utf-8")
    request = _deck(tmp_path, f"* deck\n.include {reference}\n")
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert unit["includes"] == [{"staged": str(tmp_path / name), "name": name}]
    assert unit["host_resolved"] == []


@pytest.mark.parametrize("deck", [".include $ note\n", ".inc ; note\n"])
def test_directive_with_no_argument_besides_a_comment_names_no_file(tmp_path, deck):
    request = _deck(tmp_path, f"* deck\n{deck}")
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert unit["includes"] == [] and unit["host_resolved"] == []


@pytest.mark.parametrize("comment", [" $ c", " ; c", " $", " ;"])
def test_commented_lib_section_definition_is_still_refused(tmp_path, comment):
    request = _deck(tmp_path, f"* deck\n.lib tt{comment}\n.endl tt\n")
    with pytest.raises(sim.SimError, match=r"`\.lib tt` section definition"):
        sd.plan_deck_units(request, request_dir=str(tmp_path))


@pytest.mark.parametrize("comment", [" $ c", " ; c", " $", " ;"])
def test_commented_lib_section_definition_inside_a_library_stages_the_library(
    tmp_path, comment
):
    (tmp_path / "x.lib").write_text(
        f"* lib\n.lib tt{comment}\n.param pv=7\n.endl tt\n", encoding="utf-8"
    )
    request = _deck(tmp_path, "* deck\n.lib x.lib tt\n")
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert unit["includes"] == [{"staged": str(tmp_path / "x.lib"), "name": "x.lib"}]
    assert unit["host_resolved"] == []


@pytest.mark.parametrize(
    "references",
    [".lib x.lib tt\n.include x.lib\n", ".include x.lib\n.lib x.lib tt\n"],
)
def test_mixed_references_reject_commented_header_in_either_order(tmp_path, references):
    (tmp_path / "x.lib").write_text(".lib tt ; typical\n.endl tt\n", encoding="utf-8")
    request = _deck(tmp_path, "* deck\n" + references)
    with pytest.raises(sim.SimError, match=r"`\.lib tt` section definition"):
        sd.plan_deck_units(request, request_dir=str(tmp_path))


def test_mixed_references_stage_and_count_a_shared_file_once(tmp_path, monkeypatch):
    deck = "* deck\n.lib x.lib tt\n.include x.lib\n"
    # ngspice selects tt via .lib and skips the section body via .include.
    library = ".if (0)\n.lib tt\n.include $PDK_ROOT/models.inc\n.endl tt\n.endif\n"
    (tmp_path / "x.lib").write_text(library, encoding="utf-8")
    request = _deck(tmp_path, deck)
    monkeypatch.setattr(sd.sim_staging, "MAX_STAGED_INCLUDES", 1)
    monkeypatch.setattr(
        sd.sim_staging, "MAX_STAGED_BYTES", len((deck + library).encode())
    )
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert unit["includes"] == [{"staged": str(tmp_path / "x.lib"), "name": "x.lib"}]
    assert unit["host_resolved"] == ["$PDK_ROOT/models.inc"]


def test_binary_reference_does_not_suppress_a_later_text_scan(tmp_path):
    (tmp_path / "x.lib").write_text(".lib tt ; typical\n.endl tt\n", encoding="utf-8")
    request = _deck(tmp_path, "* deck\n.control\npre_osdi x.lib\n.endc\n.inc x.lib\n")
    with pytest.raises(sim.SimError, match=r"`\.lib tt` section definition"):
        sd.plan_deck_units(request, request_dir=str(tmp_path))


def test_references_inside_a_library_with_a_commented_header_are_followed(
    tmp_path, monkeypatch
):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    host = "$PDK_ROOT/sky130A/libs.tech/models.spice"
    (tmp_path / "x.lib").write_text(
        "* lib\n"
        ".lib tt ; c\n"
        ".include tt.spice $ models\n"
        f".include {host}\n"
        ".lib nested.lib ss ; nested\n"
        ".endl tt\n",
        encoding="utf-8",
    )
    (tmp_path / "tt.spice").write_text("* tt\n", encoding="utf-8")
    (tmp_path / "nested.lib").write_text(
        "* nested\n.lib ss $ c\n.param pv=7\n.endl ss\n", encoding="utf-8"
    )
    request = _deck(tmp_path, "* deck\n.lib x.lib tt\n")
    unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
    assert [entry["name"] for entry in unit["includes"]] == [
        "x.lib",
        "tt.spice",
        "nested.lib",
    ]
    assert unit["host_resolved"] == [host]


@pytest.mark.parametrize("comment", [" $ c", " ; c"])
def test_commented_lib_section_definition_in_an_included_file_is_still_refused(
    tmp_path, comment
):
    (tmp_path / "x.lib").write_text(
        "* lib\n.lib tt\n.include z.inc\n.endl tt\n", encoding="utf-8"
    )
    (tmp_path / "z.inc").write_text(
        f"* z\n.lib qq{comment}\n.param pv=7\n.endl qq\n", encoding="utf-8"
    )
    request = _deck(tmp_path, "* deck\n.lib x.lib tt\n")
    with pytest.raises(sim.SimError, match=r"`\.lib qq` section definition"):
        sd.plan_deck_units(request, request_dir=str(tmp_path))


def test_commented_section_header_leaves_the_shipped_library_bytes_alone(tmp_path):
    request = deck_request(tmp_path, decks=[{"id": "u0", "deck": "deck.spice"}])
    library = b"* lib\n.lib tt ; c\n.param pv=7\n.endl tt\n"
    (tmp_path / "x.lib").write_bytes(library)
    (tmp_path / "deck.spice").write_bytes(b"* deck\n.lib x.lib tt\n")
    files, worker = sd.stage_deck_job(request, request_dir=str(tmp_path))
    (shipped,) = worker["decks"][0]["includes"]
    assert shipped["name"] == "x.lib"
    assert worker["decks"][0]["host_resolved"] == []
    staged = next(item for item in files if item.staged_name == shipped["staged"])
    with open(staged.local_path, "rb") as handle:
        assert handle.read() == library
    assert (tmp_path / "x.lib").read_bytes() == library


@pytest.mark.parametrize("comment", [" $ c", " ; c"])
def test_commented_include_leaves_the_shipped_deck_bytes_alone(tmp_path, comment):
    request = deck_request(tmp_path, decks=[{"id": "u0", "deck": "deck.spice"}])
    (tmp_path / "x.inc").write_text(".param res=1k\n", encoding="utf-8")
    deck = f"* deck\n.include x.inc{comment}\n".encode()
    (tmp_path / "deck.spice").write_bytes(deck)
    files, worker = sd.stage_deck_job(request, request_dir=str(tmp_path))
    deck_name = worker["decks"][0]["deck"]["staged"]
    shipped = next(item for item in files if item.staged_name == deck_name)
    with open(shipped.local_path, "rb") as handle:
        assert handle.read() == deck
    assert (tmp_path / "deck.spice").read_bytes() == deck
