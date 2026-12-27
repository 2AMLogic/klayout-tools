"""``hints.same_nets`` position selectors (issue #11197).

A block instantiated N times repeats its pin labels, so inline extraction
yields N nets that are all named ``D[0]``. A string hint can only bind the
first of them; ``{"net": "D[0]", "at_um": [x, y]}`` binds the one whose drawn
label sits at that point. Lives apart from ``test_lvs.py`` to respect the
file-size ratchet.

The fixture is four instances of one transistor cell, labelled *inside* the
cell. Every instance is identical, so which layout net a selector bound is
read off the report's ``net_correspondence[].layout_anchor``.
"""

from __future__ import annotations

import json
import re

import jsonschema
import klayout.db as kdb
import pytest

import lvs_tmp_repo
import test_lvs as base
from klayout_tools import lvs, lvs_same_nets
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by module-level name

_INSTANCES = 4
_PITCH_UM = 5.0
#: ``{layout label: (label x, label y, reference name prefix)}`` in the cell.
_PINS = {"D[0]": (1.8, 0.5, "D"), "Q": (0.2, 0.5, "Q"), "G": (1.0, 1.1, "G")}
#: Layout instance ``i`` is reference device ``_PERM[i]``: not the identity, so
#: binding by extractor order (or to the first net of a name) cannot pass.
_PERM = (2, 0, 3, 1)


def _four_instance_gds(path) -> str:
    """Four placements of one sky130 NMOS cell, ``_PITCH_UM`` apart, whose
    ``Q``/``D[0]``/``G`` labels are drawn inside the cell."""
    layout = kdb.Layout()
    cell = layout.create_cell("BIT")
    boxes = {
        (65, 20): [(0, 0, 2000, 1000)],  # diff
        (93, 44): [(-100, -100, 2100, 1100)],  # nsdm
        (66, 20): [(800, -200, 1200, 1200)],  # poly
        (66, 44): [(100, 300, 300, 700), (1700, 300, 1900, 700)],
        (67, 20): [(0, 200, 400, 800), (1600, 200, 2000, 800)],  # li1
    }
    boxes[(66, 44)].append((900, 1050, 1100, 1150))  # gate contact
    boxes[(67, 20)].append((850, 1000, 1150, 1200))
    for layer, shapes in boxes.items():
        for box in shapes:
            cell.shapes(layout.layer(*layer)).insert(kdb.Box(*box))
    for text, (x, y, _) in _PINS.items():
        cell.shapes(layout.layer(67, 5)).insert(
            kdb.Text(text, kdb.Trans(round(x * 1000), round(y * 1000)))
        )
    top = layout.create_cell("TOP")
    for index in range(_INSTANCES):
        top.insert(
            kdb.CellInstArray(
                cell.cell_index(),
                kdb.Trans(kdb.Vector(round(index * _PITCH_UM * 1000), 0)),
            )
        )
    layout.write(str(path))
    return str(path)


def _selector(label: str, instance: int) -> dict:
    """The selector a caller derives from instance placement alone."""
    x, y, _ = _PINS[label]
    return {"net": label, "at_um": [x + instance * _PITCH_UM, y]}


def _entries() -> list:
    """One entry per labelled net: instance ``i`` to reference ``_PERM[i]``."""
    return [
        [_selector(label, instance), f"{prefix}{_PERM[instance]}"]
        for instance in range(_INSTANCES)
        for label, (_, _, prefix) in _PINS.items()
    ]


#: The source/drain areas and perimeters inline extraction measures on the cell.
_AREAS = "AS=0.8P AD=0.8P PS=3.6U PD=3.6U"


def _reference_spice(
    *, width: str = "1U", pins: dict | None = None, extra: str = "", areas: str = ""
) -> str:
    names = {
        (prefix, i): f"{prefix}{i}"
        for prefix in ("D", "G", "Q")
        for i in range(_INSTANCES)
    }
    names.update(pins or {})
    lines = [".subckt TOP " + " ".join(names.values()) + " vsubs"]
    lines += [
        f"M{i} {names['D', i]} {names['G', i]} {names['Q', i]} vsubs "
        f"nfet W={width} L=0.4U {areas}"
        for i in range(_INSTANCES)
    ]
    return "\n".join([*lines, extra, ".ends"]) + "\n"


def _request(tmp_path, same_nets, *, options=None, reference=None, gds=None) -> str:
    request = {
        "layout": {
            "file": gds or _four_instance_gds(tmp_path / "four.gds"),
            "deck": "sky130",
            "top": "TOP",
        },
        "reference": {
            "netlist": base._write(
                tmp_path / "ref.spice", reference or _reference_spice()
            ),
            "top": "TOP",
        },
        "hints": {"same_nets": same_nets},
    }
    if options:
        request["options"] = options
    return base._write_request(tmp_path / "request.json", request)


def _instance_of_reference(report: dict) -> dict[str, int]:
    """``{reference net: index of the instance its layout net is drawn in}``."""
    return {
        row["reference"]: int(row["layout_anchor"]["bbox_um"]["left"] // _PITCH_UM)
        for row in report["net_correspondence"]
        if row["layout"] in _PINS
    }


def _expected_instances() -> dict[str, int]:
    return {
        f"{prefix}{_PERM[instance]}": instance
        for instance in range(_INSTANCES)
        for _, _, prefix in _PINS.values()
    }


def _categories(report: dict) -> set[str]:
    return {m["category"] for m in report["mismatches"] if m["severity"] == "error"}


def test_selectors_bind_each_instances_net(tmp_path):
    """Every one of the twelve same-named nets is bound to the reference net
    its own selector names, and the symmetric block compares ``match``."""
    entries = _entries()
    report = lvs.run_lvs(_request(tmp_path, entries))

    assert report["status"] == "match", report["mismatches"]
    assert report["error_count"] == 0
    assert "hints.rejected" not in report["category_counts"]
    assert _instance_of_reference(report) == _expected_instances()
    assert report["same_nets_applied"] == entries
    base._assert_lvs_report_conforms(report)


def test_check_rerun_replays_the_selectors_without_drift(tmp_path, capsys):
    """The echo keeps the selector, so the replay rebinds the same nets
    instead of the first net of each name."""
    report_path = tmp_path / "report.json"
    request_path = _request(tmp_path, _entries())
    assert main(["lvs", request_path, "--format", "json", "-o", str(report_path)]) == 0
    capsys.readouterr()

    assert (
        main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"]) == 0
    )

    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    assert result["fresh"]["same_nets_applied"] == _entries()
    assert _instance_of_reference(result["fresh"]) == _expected_instances()


def test_a_swapped_selector_pair_does_not_match(tmp_path):
    """Exchanging two instances' ``Q`` targets contradicts their ``D[0]`` and
    ``G`` hints. The comparer keeps the net pairs it was told and reports the
    two devices that can no longer be paired."""
    entries = _entries()
    first, second = 1, 1 + len(_PINS)  # the `Q` entries of instances 0 and 1
    entries[first][1], entries[second][1] = entries[second][1], entries[first][1]

    report = lvs.run_lvs(_request(tmp_path, entries))

    assert report["status"] == "mismatch"
    assert _categories(report) == {"device.unmatched"}
    assert report["category_counts"]["device.unmatched"] == 2


def test_a_refused_selector_pairing_is_reported_as_hints_rejected(tmp_path):
    """A source/drain net pinned to a gate net is not topologically the same
    node: the comparer's refusal reaches the report like a string hint's."""
    entries = [[_selector("D[0]", 1), "G3"]]

    report = lvs.run_lvs(_request(tmp_path, entries))

    assert report["status"] == "mismatch"
    (rejected,) = [m for m in report["mismatches"] if m["category"] == "hints.rejected"]
    assert (rejected["net"]["layout"], rejected["net"]["reference"]) == ("D[0]", "G3")
    assert report["same_nets_applied"] == entries
    base._assert_lvs_report_conforms(report)


def test_string_and_selector_entries_mix(tmp_path):
    """A string entry is recorded by resolved name, a selector as written."""
    entries = [[_selector("D[0]", 2), "D3"], ["vsubs", "vsubs"]]

    report = lvs.run_lvs(_request(tmp_path, entries))

    assert report["status"] == "match", report["mismatches"]
    assert report["same_nets_applied"] == [entries[0], ["vsubs", "VSUBS"]]
    assert _instance_of_reference(report)["D3"] == 2


def test_selectors_survive_the_parameter_tolerance_pass(tmp_path):
    """The second compare pass builds a fresh comparer and resolves the hints
    again, so it needs the label positions too."""
    report = lvs.run_lvs(
        _request(
            tmp_path,
            _entries(),
            reference=_reference_spice(width="1.0004U", areas=_AREAS),
            options={"parameter_tolerance": 0.001},
        )
    )

    assert report["status"] == "match", report["mismatches"]
    assert "device.parameter_tolerated" in report["category_counts"]
    assert _instance_of_reference(report) == _expected_instances()


def test_selectors_survive_combine_devices(tmp_path):
    """Combining adopts a copy of each netlist (``Netlist.dup``/``assign``).
    The label positions are keyed by ``cluster_id``, which has to survive it."""
    report = lvs.run_lvs(
        _request(tmp_path, _entries(), options={"combine_devices": True})
    )

    assert report["status"] == "match", report["mismatches"]
    assert _instance_of_reference(report) == _expected_instances()


def test_selectors_survive_the_repeated_label_retry(tmp_path, monkeypatch):
    """A reference with a ``BASE``/``BASE$k`` pin family retries a mismatched
    compare on a third comparer, which resolves the hints once more."""
    resolved = []
    real = lvs_same_nets.resolve_same_nets_hints

    def _record(*args, **kwargs):
        pairs = real(*args, **kwargs)
        resolved.append(len(pairs))
        return pairs

    monkeypatch.setattr(lvs_same_nets, "resolve_same_nets_hints", _record)
    reference = _reference_spice(
        pins={("D", 1): "D0$1"}, extra="M9 G0 G1 G2 vsubs nfet W=1U L=0.4U"
    )

    report = lvs.run_lvs(
        _request(tmp_path, [[_selector("D[0]", 0), "D0"]], reference=reference)
    )

    assert report["status"] == "mismatch"
    assert resolved == [1, 1]


@pytest.mark.parametrize(
    "selector",
    [
        {"net": "D[0]", "at_um": [1.8, 0.9]},  # right name, no label there
        {"net": "D[0]", "at_um": [0.2, 0.5]},  # a label of another net
        {"net": "D[1]", "at_um": [1.8, 0.5]},  # no net of that name
    ],
)
def test_a_selector_matching_no_net_names_the_net_and_point(tmp_path, selector):
    x, y = selector["at_um"]
    with pytest.raises(
        LvsError, match=re.escape(f"'{selector['net']}' at ({x}, {y}) um not found")
    ):
        lvs.run_lvs(_request(tmp_path, [[selector, "D0"]]))


def test_a_selector_without_label_positions_is_a_request_error(tmp_path):
    """``layout.netlist`` runs no extraction, so it has no labels to search."""
    spice = base._write(tmp_path / "layout.spice", _reference_spice())
    request = base._write_request(
        tmp_path / "request.json",
        {
            "layout": {"netlist": spice, "top": "TOP"},
            "reference": {"netlist": spice, "top": "TOP"},
            "hints": {"same_nets": [[_selector("D[0]", 0), "D0"]]},
        },
    )

    with pytest.raises(LvsError, match="request.layout.netlist has none"):
        lvs.run_lvs(request)


def test_two_nets_pinned_to_one_reference_net_is_a_request_error(tmp_path):
    """The report tells pairs apart by their two names, so one of these two
    refusals would otherwise vanish."""
    entries = [[_selector("D[0]", 0), "D0"], [_selector("D[0]", 1), "D0"]]

    with pytest.raises(LvsError, match="different layout nets named 'D\\[0\\]'"):
        lvs.run_lvs(_request(tmp_path, entries))


def test_the_same_selector_twice_is_accepted(tmp_path):
    entries = [[_selector("D[0]", 0), "D0"]] * 2

    report = lvs.run_lvs(_request(tmp_path, entries))

    assert report["status"] == "match", report["mismatches"]


def test_a_selector_on_the_reference_side_is_a_request_error(tmp_path):
    with pytest.raises(LvsError, match="only the layout side"):
        lvs.run_lvs(_request(tmp_path, [["vsubs", _selector("D[0]", 0)]]))


# --------------------------------------------------------------------------- #
# The resolver on API-built circuits
# --------------------------------------------------------------------------- #


def _named_circuit(*names: str):
    """``(netlist, circuit)`` with one net per name, cluster ids from 1."""
    netlist = kdb.Netlist()
    circuit = kdb.Circuit()
    circuit.name = "CELL"
    netlist.add(circuit)
    for cluster_id, name in enumerate(names, start=1):
        circuit.create_net(name).cluster_id = cluster_id
    return netlist, circuit


def _label(x: float, y: float, text: str = "X") -> dict:
    return {"text": text, "x_um": x, "y_um": y}


def _resolve(circuit, positions, selector):
    return lvs_same_nets._SameNetsLayoutLookup(circuit, positions).resolve_at(selector)


def test_resolver_tolerates_float_round_off_but_not_the_next_grid_point():
    _netlist, circuit = _named_circuit("D", "D")
    positions = {1: [_label(0.3, 0.0)], 2: [_label(0.301, 0.0)]}

    at = {"net": "D", "at_um": [0.1 + 0.2, 0]}

    assert _resolve(circuit, positions, at).cluster_id == 1
    assert (
        _resolve(circuit, positions, {"net": "D", "at_um": [0.301, 0.0]}).cluster_id
        == 2
    )


def test_resolver_finds_a_net_by_any_of_its_labels():
    """Two labels of one net at one point are still one net."""
    _netlist, circuit = _named_circuit("D")
    positions = {1: [_label(0.0, 0.0), _label(9.0, 1.0), _label(9.0, 1.0, "D")]}

    found = _resolve(circuit, positions, {"net": "D", "at_um": [9, 1]})

    assert found.cluster_id == 1


def test_resolver_skips_unnamed_nets():
    """A net without a stored name cannot be what ``net`` names, whatever is
    recorded under its cluster id."""
    _netlist, circuit = _named_circuit("D")
    circuit.create_net().cluster_id = 2
    positions = {1: [_label(0.0, 0.0)], 2: [_label(0.0, 0.0)]}

    found = _resolve(circuit, positions, {"net": "D", "at_um": [0.0, 0.0]})

    assert found.cluster_id == 1


def test_resolver_refuses_two_nets_labelled_at_one_point():
    """Stacked labels on two unconnected layers are a real ambiguity."""
    _netlist, circuit = _named_circuit("D", "D")
    positions = {1: [_label(1.0, 2.0)], 2: [_label(1.0, 2.0)]}

    with pytest.raises(
        LvsError, match=re.escape("'D' at (1.0, 2.0) um is ambiguous: 2 nets")
    ):
        _resolve(circuit, positions, {"net": "D", "at_um": [1.0, 2.0]})


@pytest.mark.parametrize(
    "selector",
    [
        {"net": "D"},
        {"at_um": [0, 0]},
        {"net": "D", "at_um": [0, 0], "layer": 68},
        {"net": "", "at_um": [0, 0]},
        {"net": 3, "at_um": [0, 0]},
        {"net": "D", "at_um": [0]},
        {"net": "D", "at_um": (0, 0)},
        {"net": "D", "at_um": [0, "0"]},
        {"net": "D", "at_um": [True, 0]},
        {"net": "D", "at_um": [float("nan"), 0]},
        {"net": "D", "at_um": [0, float("inf")]},
    ],
)
def test_resolver_refuses_a_malformed_selector(selector):
    _netlist, circuit = _named_circuit("D")

    with pytest.raises(LvsError, match="a position selector must be"):
        _resolve(circuit, {1: [_label(0.0, 0.0)]}, selector)


@pytest.mark.parametrize(
    "echo",
    [
        {"net": "D"},
        {"net": "D", "at_um": [0]},
        {"net": "D", "at_um": [0, 0], "layer": 1},
    ],
)
def test_schema_rejects_a_malformed_selector_echo(tmp_path, echo):
    report = lvs.run_lvs(_request(tmp_path, [[_selector("D[0]", 0), "D0"]]))
    report["same_nets_applied"] = [[echo, "D0"]]

    with pytest.raises(jsonschema.ValidationError):
        base._assert_lvs_report_conforms(report)
