"""Kelvin-tap verification recipe (issue #8335): the two `klt components`
stacks ``docs/cli/components.md`` documents, pinned against a synthetic
gf180mcu ``ppolyf_u``-shaped macro.

A Kelvin (four-terminal) resistor draws its force and sense taps as
**separate Metal1 islands, each with its own contacts, on the same Poly2
head**. ``klt lvs`` cannot verify that as four terminals, by design: the
gf180mcu deck's resistor extractor takes the whole ``Poly2.not(RES_MK)``
head as its contact layer and defines one terminal per contact polygon, so
both taps on one head join into one end net. What an agent *can* verify is
the layout property Kelvin sensing needs -- the sense island is not
strapped to the force island by metal -- with two ``klt components`` stacks:

* **metal-only** (Metal1 / Metal2 / Via1): every tap its own component
  unless metal strapped them -- the force/sense isolation check;
* **head-joined** (that stack plus ``head`` = Poly2 minus ``RES_MK``, joined
  to Metal1 by Contact): each sense merges with exactly its own force --
  which is what catches a misplaced sense pad.

The macro is built with ``klayout.db`` (no PDK install) and both stacks run
through ``run_components_report`` -- the entry point
``tests/test_components_probe.py`` uses. The stacks are also read *out of
the doc*, so a layer-number edit in either fails the other, and the
documented commands are run verbatim through the CLI. No device recognition
is exercised (``klt components`` has none); the deck's two-terminal
extraction of this macro is the premise, not the subject -- it was verified
on the installed PCell in the issue thread.
"""

from __future__ import annotations

import json
import shlex
from pathlib import Path

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.components import run_components_report
from test_components import _DBU, _write

_DOC = Path(__file__).resolve().parent.parent / "docs" / "cli" / "components.md"

# gf180mcu layer numbers, as `src/klayout_tools/decks/gf180mcu.py` declares them.
_POLY2 = (30, 0)
_CONTACT = (33, 0)
_METAL1 = (34, 0)
_VIA1 = (35, 0)
_METAL2 = (36, 0)
_RES_MK = (110, 5)

#: Stack 1 -- metal only: force/sense isolation. Every tap is its own
#: component unless metal (Metal1, or Metal2 + Via1) strapped them.
METAL_ONLY_CONDUCTORS = [
    {"name": "metal1", "layer": list(_METAL1)},
    {"name": "metal2", "layer": list(_METAL2)},
]
METAL_ONLY_VIAS = [
    {"name": "via1", "layer": list(_VIA1), "between": ["metal1", "metal2"]}
]

#: Stack 2 -- head-joined: the metal-only stack plus the resistor heads
#: (Poly2 minus the RES_MK body, so the two ends stay separate) joined to
#: Metal1 by Contact. Each sense merges with exactly its own force.
HEAD_JOINED_CONDUCTORS = [
    *METAL_ONLY_CONDUCTORS,
    {"name": "head", "layer": list(_POLY2), "not": [list(_RES_MK)]},
]
HEAD_JOINED_VIAS = [
    *METAL_ONLY_VIAS,
    {"name": "contact", "layer": list(_CONTACT), "between": ["metal1", "head"]},
]

# The macro, in um: a 20 x 2 Poly2 bar whose middle 8 um (x = 6..14) is the
# RES_MK body, leaving a 6 um head at each end. Each head carries a force and
# a sense Metal1 pad (2 x 1 um, 1 um apart), each with its own 0.5 um Contact
# down to the head. `fl`/`sl` = left-end force/sense; `sr`/`fr` = right end.
_BAR = kdb.Box(0, 0, 4000, 400)
_BODY = kdb.Box(1200, -200, 2800, 600)  # RES_MK, taller than the bar: a clean cut
_PAD_CENTRES = {"fl": 1.5, "sl": 4.5, "sr": 15.5, "fr": 18.5}
#: Probe point per tap: the centre of its pad, in the top cell's frame.
TAPS = {name: (centre, 1.0) for name, centre in _PAD_CENTRES.items()}


def _pad(centre_um: float) -> kdb.Box:
    centre = round(centre_um / _DBU)
    return kdb.Box(centre - 200, 100, centre + 200, 300)


def _contact(centre_um: float) -> kdb.Box:
    centre = round(centre_um / _DBU)
    return kdb.Box(centre - 50, 150, centre + 50, 250)


def _macro_shapes() -> dict[tuple[int, int], list[kdb.Box]]:
    """The clean macro in `_write`'s form. The `_METAL1`/`_CONTACT` lists are
    in `TAPS` order, so index 1 is the left sense tap."""
    return {
        _POLY2: [_BAR],
        _RES_MK: [_BODY],
        _METAL1: [_pad(centre) for centre in _PAD_CENTRES.values()],
        _CONTACT: [_contact(centre) for centre in _PAD_CENTRES.values()],
    }


def _strap(shapes: dict) -> None:
    """A Metal1 bar overlapping the left force and sense pads."""
    shapes[_METAL1].append(kdb.Box(200, 250, 1000, 350))


def _abutting_sense_pad(shapes: dict) -> None:
    """The left sense pad grows left until it touches the force pad."""
    shapes[_METAL1][1] = kdb.Box(500, 100, 1100, 300)


def _contact_bridge(shapes: dict) -> None:
    """One Contact spanning the left force and sense pads, with no Metal1."""
    shapes[_CONTACT].append(kdb.Box(200, 150, 1000, 250))


def _metal2_cross(shapes: dict, *, vias: bool) -> None:
    """Metal2 over the left pair, with or without a Via1 on each pad."""
    shapes[_METAL2] = [kdb.Box(200, 50, 1000, 350)]
    if vias:
        shapes[_VIA1] = [kdb.Box(250, 150, 350, 250), kdb.Box(850, 150, 950, 250)]


def _sense_on_body(shapes: dict) -> None:
    """The left sense pad and its contact move onto the RES_MK body."""
    shapes[_METAL1][1] = _pad(8.5)
    shapes[_CONTACT][1] = _contact(8.5)


def _run(tmp_path, shapes, conductors, vias, taps=TAPS) -> dict:
    path = tmp_path / "kelvin.gds"
    _write(path, shapes)
    probes = [
        {"name": name, "layer": "metal1", "x": x, "y": y}
        for name, (x, y) in taps.items()
    ]
    return run_components_report(str(path), conductors, vias=vias, probes=probes)


def _ids(report: dict) -> dict[str, str]:
    """Probe name -> `component_id`; every probe must have been found."""
    ids = {probe["name"]: probe["component_id"] for probe in report["probes"]}
    assert all(ids.values()), report["probes"]
    return ids


def _assert_four_distinct_taps(report: dict) -> None:
    assert len(set(_ids(report).values())) == 4


def _assert_two_kelvin_ends(report: dict) -> None:
    """Each sense shares a component with its own force; the ends stay apart."""
    ids = _ids(report)
    assert ids["fl"] == ids["sl"]
    assert ids["sr"] == ids["fr"]
    assert ids["fl"] != ids["sr"]
    assert report["component_count"] == 2


def _assert_left_pair_strapped(report: dict) -> None:
    ids = _ids(report)
    assert ids["fl"] == ids["sl"]
    assert ids["sr"] != ids["fr"]


# --- The recipe on the clean macro --------------------------------------------


def test_metal_only_stack_clean_macro_has_four_distinct_taps(tmp_path):
    report = _run(tmp_path, _macro_shapes(), METAL_ONLY_CONDUCTORS, METAL_ONLY_VIAS)

    _assert_four_distinct_taps(report)
    assert report["component_count"] == 4


def test_head_joined_stack_each_sense_shares_with_its_own_force(tmp_path):
    report = _run(tmp_path, _macro_shapes(), HEAD_JOINED_CONDUCTORS, HEAD_JOINED_VIAS)

    _assert_two_kelvin_ends(report)
    # The join is through the head: each component carries head geometry and
    # a contact, never the body (RES_MK) the `not` mask removed.
    for component in report["components"]:
        assert "head" in [entry["name"] for entry in component["conductors"]]
        assert [via["name"] for via in component["vias"]] == ["contact"]


# --- Negative controls: the probe can fail ------------------------------------


@pytest.mark.parametrize("fault", [_strap, _abutting_sense_pad])
def test_strap_fault_collapses_force_and_sense_in_the_metal_only_stack(tmp_path, fault):
    """Same-layer touching is a strap too: a bar over both pads, or a sense
    island abutting its force island, merges them."""
    shapes = _macro_shapes()
    fault(shapes)

    strapped = _run(tmp_path, shapes, METAL_ONLY_CONDUCTORS, METAL_ONLY_VIAS)
    _assert_left_pair_strapped(strapped)
    assert strapped["component_count"] == 3
    # The head-joined stack cannot see the strap: those two were already one.
    _assert_two_kelvin_ends(
        _run(tmp_path, shapes, HEAD_JOINED_CONDUCTORS, HEAD_JOINED_VIAS)
    )


def test_contact_only_bridge_is_a_blind_spot_of_the_metal_only_stack(tmp_path):
    """Pinned limit: Contact is not in the metal-only stack, so a Contact-only
    bridge between force and sense is NOT detected. A pass proves metal
    isolation only; contact-level isolation is `klt drc`'s question."""
    shapes = _macro_shapes()
    _contact_bridge(shapes)

    report = _run(tmp_path, shapes, METAL_ONLY_CONDUCTORS, METAL_ONLY_VIAS)
    _assert_four_distinct_taps(report)
    assert report["component_count"] == 4  # the blind spot, by count
    _assert_two_kelvin_ends(
        _run(tmp_path, shapes, HEAD_JOINED_CONDUCTORS, HEAD_JOINED_VIAS)
    )


def test_metal2_crossing_is_a_strap_only_with_vias(tmp_path):
    """Metal2 crossing over a force/sense pair is not a strap until a Via1
    lands on each pad (overlap is not connection)."""
    shapes = _macro_shapes()
    _metal2_cross(shapes, vias=False)
    report = _run(tmp_path, shapes, METAL_ONLY_CONDUCTORS, METAL_ONLY_VIAS)
    _assert_four_distinct_taps(report)
    assert report["component_count"] == 5  # the crossing Metal2 is its own

    _metal2_cross(shapes, vias=True)
    report = _run(tmp_path, shapes, METAL_ONLY_CONDUCTORS, METAL_ONLY_VIAS)
    _assert_left_pair_strapped(report)
    assert report["component_count"] == 3


def test_sense_tap_on_the_body_is_reported_unattached_not_passed(tmp_path):
    """A sense pad whose contact lands on the RES_MK body is outside the
    head-joined stack's `not` mask. Its probe is still `found: true` with a
    component id -- a caller asserting only `found` would accept it -- but it
    shares no component with its force, so the recipe's assertion fails."""
    shapes = _macro_shapes()
    _sense_on_body(shapes)
    taps = {**TAPS, "sl": (8.5, 1.0)}

    report = _run(tmp_path, shapes, HEAD_JOINED_CONDUCTORS, HEAD_JOINED_VIAS, taps)
    probes = {probe["name"]: probe for probe in report["probes"]}
    assert probes["sl"]["found"] is True
    ids = _ids(report)
    assert ids["sl"] != ids["fl"]
    assert ids["sr"] == ids["fr"]
    assert report["component_count"] == 3
    # The metal-only stack alone would have called this layout clean.
    _assert_four_distinct_taps(
        _run(tmp_path, shapes, METAL_ONLY_CONDUCTORS, METAL_ONLY_VIAS, taps)
    )


# --- The doc's stacks are these stacks -----------------------------------------


def _doc_command(anchor: str) -> list[str]:
    """Tokenise the first ```bash fence after `anchor` in components.md."""
    text = _DOC.read_text(encoding="utf-8")
    fence = text.index("```bash", text.index(anchor))
    body = text.index("\n", fence) + 1
    return shlex.split(text[body : text.index("```", body)].replace("\\\n", " "))


def _doc_flag(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


@pytest.mark.parametrize(
    ("anchor", "conductors", "vias"),
    [
        ("### Metal-only stack", METAL_ONLY_CONDUCTORS, METAL_ONLY_VIAS),
        ("### Head-joined stack", HEAD_JOINED_CONDUCTORS, HEAD_JOINED_VIAS),
    ],
)
def test_doc_stacks_are_the_test_stacks(anchor, conductors, vias):
    """A layer-number edit in the doc or in this module fails the other."""
    argv = _doc_command(anchor)

    assert argv[:2] == ["klt", "components"]
    assert json.loads(_doc_flag(argv, "--conductors")) == conductors
    assert json.loads(_doc_flag(argv, "--vias")) == vias


@pytest.mark.parametrize(
    ("anchor", "fault", "assert_relationships"),
    [
        ("### Metal-only stack", None, _assert_four_distinct_taps),
        ("### Head-joined stack", None, _assert_two_kelvin_ends),
        ("### Metal-only stack", _strap, _assert_left_pair_strapped),
    ],
    ids=["clean-metal-only", "clean-head-joined", "strapped-metal-only"],
)
def test_doc_commands_run_verbatim_on_the_macro(
    tmp_path, capsys, anchor, fault, assert_relationships
):
    """The documented `klt components ... --probe ...` invocations run as
    written, through the CLI, on the macro whose coordinates they quote."""
    shapes = _macro_shapes()
    if fault is not None:
        fault(shapes)
    path = tmp_path / "kelvin.gds"
    _write(path, shapes)
    argv = _doc_command(anchor)

    assert main([argv[1], str(path), *argv[3:]]) == 0
    report = json.loads(capsys.readouterr().out)
    assert_relationships(report)
    assert [probe["name"] for probe in report["probes"]] == list(TAPS)
