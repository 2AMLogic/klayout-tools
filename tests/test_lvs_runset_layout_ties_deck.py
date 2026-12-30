"""``hints.layout_short_nets`` on ``klt lvs --engine klayout-runset`` run on
the real ``klayout`` binary against a synthetic deck (issue #11557): the
foundry compare behind klt's comparison wrapper, end to end.

One NMOS over a labelled well ``sub``, a two-terminal resistor-class tap
from ``vss`` to ``sub``, and a second tap on an isolated well ``sub2``.
Skipped when the binary is absent; the hermetic half is
``tests/test_lvs_runset_layout_ties.py`` and the pinned IHP ``sg13g2.lvs``
reproducer is ``tests/test_lvs_runset_layout_ties_sg13g2.py``.
"""

from __future__ import annotations

import json

import pytest

import lvs_tmp_repo
from helpers import lvs_layout_tie_fixtures as fx
from klayout_tools import lvs
from klayout_tools._provenance import sha256_file
from klayout_tools.lvs import LvsError, run_lvs

tmp_path = lvs_tmp_repo.tmp_path  # pytest collects the fixture by name

needs_klayout = fx.needs_klayout
_request, _warnings = fx.request, fx.warnings
TIE, BODY_REFERENCE = fx.TIE, fx.BODY_REFERENCE


# --- End to end on the synthetic deck: the real binary -----------------------


@needs_klayout
def test_the_asserted_tie_matches_and_binds_the_schematic_file(tmp_path):
    request = _request(tmp_path, second_tap=False)
    plain = run_lvs(json.dumps(request))
    assert plain["status"] == "mismatch"
    assert "ptap1" in plain["device_census"]["layout"]
    assert "hints" not in plain
    tied = run_lvs(json.dumps({**request, "hints": TIE}))
    assert tied["status"] == "match", tied["mismatches"]
    assert tied["mismatches"] == _warnings(tied)
    (warning,) = tied["mismatches"]
    assert warning["severity"] == "warning"
    assert warning["details"] == {
        "circuit": "TOP",
        "members": ["vss", "sub"],
        "taps": {"ptap1": 1},
        "merged_net": "vss",
    }
    assert tied["device_census"]["layout"] == {"NMOS": 1}
    assert tied["hints"] == TIE
    assert tied["mismatch_count"] == 1 and tied["error_count"] == 0
    assert tied["provenance"]["runset"]["comparison_mode"] == (
        "foundry_runset_plus_overlay"
    )
    assert (
        tied["provenance"]["runset"]["content_hash"]
        == (plain["provenance"]["runset"]["content_hash"])
    )
    assert tied["reference"] == request["reference"]["netlist"]
    assert tied["environment"]["reference_sha256"] == sha256_file(
        request["reference"]["netlist"]
    )
    assert "abstract_cell_name_binding" not in tied["provenance"]["runset"]


@needs_klayout
def test_only_asserted_ties_are_removed(tmp_path):
    request = _request(tmp_path)
    one = run_lvs(json.dumps({**request, "hints": TIE}))
    assert one["status"] == "mismatch"
    assert "ptap1" in one["device_census"]["layout"]
    assert len(_warnings(one)) == 1
    both = run_lvs(
        json.dumps(
            {
                **request,
                "hints": {"layout_short_nets": {"nets": [["vss", "sub", "sub2"]]}},
            }
        )
    )
    assert both["status"] == "match", both["mismatches"]
    assert [
        (w["details"]["members"], w["details"]["taps"]) for w in _warnings(both)
    ] == [
        (["vss", "sub"], {"ptap1": 1}),
        (["vss", "sub2"], {"ptap1": 1}),
    ]


@needs_klayout
@pytest.mark.parametrize(
    ("nets", "message"),
    [
        ([["vss", "d"]], "no tap device .* bridges layout nets 'vss' and 'd'"),
        ([["vss", "nope"]], "'nope' in group \\['vss', 'nope'\\] names no net"),
    ],
)
def test_a_wrong_assertion_fails_and_joins_nothing(tmp_path, nets, message):
    request = _request(
        tmp_path, hints={"layout_short_nets": {"nets": nets}}, second_tap=False
    )
    with pytest.raises(LvsError, match=message):
        run_lvs(json.dumps(request))


@needs_klayout
def test_the_rail_is_named_first(tmp_path):
    """Reversed, the body net's name survives the join, so the rail's pin no
    longer pairs with the reference's -- the compare says so rather than klt
    guessing which member is the rail."""
    request = _request(
        tmp_path,
        hints={"layout_short_nets": {"nets": [["sub", "vss"]]}},
        second_tap=False,
    )
    report = run_lvs(json.dumps(request))
    assert report["status"] == "mismatch"
    assert _warnings(report)[0]["details"]["merged_net"] == "sub"


@needs_klayout
def test_an_ambiguous_body_net_is_not_guessed(tmp_path):
    request = _request(tmp_path, hints=TIE, second_name="sub")
    with pytest.raises(LvsError, match="carried by more than one net"):
        run_lvs(json.dumps(request))


@needs_klayout
def test_both_hints_echo_together(tmp_path):
    hints = {
        "short_nets": {"nets": [["vss", "body"]]},
        "layout_short_nets": {"nets": [["vss", "sub"], ["vss", "sub2"]]},
    }
    request = _request(tmp_path, hints=hints, reference=BODY_REFERENCE)
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]
    assert report["hints"] == hints
    assert report["reference_conversion"]["net_ties"] == [
        {"scope": "TOP", "from": "body", "to": "vss"}
    ]
    assert len(_warnings(report)) == 2


@needs_klayout
def test_rerun_replays_the_ties_to_the_same_verdict(tmp_path):
    request = _request(tmp_path, hints=TIE, second_tap=False)
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))
    checked = lvs.check_lvs_report(str(path))
    assert checked["status"] == "match", [
        check for check in checked["checks"] if not check["match"]
    ]
    assert lvs._reconstruct_runset_request(report)["hints"] == TIE
    result = lvs.rerun_lvs_report(str(path))
    assert result["drift"] == []
    assert result["fresh"]["mismatches"] == report["mismatches"]
    assert result["fresh"]["provenance"]["runset"] == report["provenance"]["runset"]


# --- Tap selectors: bodies the layout leaves unlabelled (issue #12166) -------


def _taps(*pairs: tuple[str, str]) -> dict:
    taps = [{"rail": rail, "device_class": cls} for rail, cls in pairs]
    return {"layout_short_nets": {"taps": taps}}


def _members(report: dict) -> list[list[str]]:
    return [w["details"]["members"] for w in _warnings(report)]


@needs_klayout
def test_an_unlabelled_body_is_selected_by_tap_class_and_rail(tmp_path):
    request = _request(tmp_path, second_tap=False, sub_label=False)
    plain = run_lvs(json.dumps(request))
    assert plain["status"] == "mismatch"
    assert plain["device_census"]["layout"]["ptap1"] == 1
    tied = run_lvs(json.dumps({**request, "hints": _taps(("vss", "ptap1"))}))
    assert tied["status"] == "match", tied["mismatches"]
    assert tied["mismatches"] == _warnings(tied)
    (warning,) = tied["mismatches"]
    details = warning["details"]
    rail, body = details["members"]
    assert rail == details["merged_net"] == "vss" and body.startswith("$")
    assert (details["circuit"], details["taps"]) == ("TOP", {"ptap1": 1})
    assert tied["hints"] == _taps(("vss", "ptap1"))
    assert tied["provenance"]["runset"]["comparison_mode"] == (
        "foundry_runset_plus_overlay"
    )
    for key, path in (
        ("layout_sha256", request["layout"]["file"]),
        ("reference_sha256", request["reference"]["netlist"]),
    ):
        assert tied["environment"][key] == sha256_file(path)
    # The expanded name is not a stored name, so `nets` cannot carry it.
    with pytest.raises(LvsError, match="names no net"):
        run_lvs(
            json.dumps(
                {**request, "hints": {"layout_short_nets": {"nets": [["vss", body]]}}}
            )
        )


@needs_klayout
def test_one_selector_takes_every_tapped_body_of_its_class(tmp_path):
    request = _request(tmp_path, sub_label=False, second_name=None)
    report = run_lvs(json.dumps({**request, "hints": _taps(("vss", "PTAP1"))}))
    assert report["status"] == "match", report["mismatches"]
    members = _members(report)
    assert [rail for rail, _ in members] == ["vss", "vss"]
    assert len({body for _, body in members}) == 2


@needs_klayout
def test_an_unselected_tap_class_stays_in_the_compare(tmp_path):
    request = _request(
        tmp_path, sub_label=False, second_name=None, second_class="ntap1"
    )
    one = run_lvs(json.dumps({**request, "hints": _taps(("vss", "ptap1"))}))
    assert one["status"] == "mismatch"
    assert "ptap1" not in one["device_census"]["layout"]
    assert one["device_census"]["layout"]["ntap1"] == 1
    assert len(_warnings(one)) == 1
    both = run_lvs(
        json.dumps({**request, "hints": _taps(("vss", "ptap1"), ("vss", "ntap1"))})
    )
    assert both["status"] == "match", both["mismatches"]
    assert [w["details"]["taps"] for w in _warnings(both)] == [
        {"ptap1": 1},
        {"ntap1": 1},
    ]


@needs_klayout
def test_named_groups_and_selectors_apply_each_tie_once(tmp_path):
    request = _request(tmp_path, second_name=None)
    hints = {
        "layout_short_nets": {
            "nets": [["vss", "sub"]],
            **_taps(("vss", "ptap1"))["layout_short_nets"],
        }
    }
    report = run_lvs(json.dumps({**request, "hints": hints}))
    assert report["status"] == "match", report["mismatches"]
    assert report["hints"] == hints
    named, selected = _members(report)
    assert named == ["vss", "sub"]
    assert selected[0] == "vss" and selected[1].startswith("$")


@needs_klayout
@pytest.mark.parametrize(
    ("hints", "message"),
    [
        (_taps(("d", "ptap1")), "no 'ptap1' tap device .* connects rail 'd'"),
        (_taps(("vss", "ntap1")), "no 'ntap1' tap device .* connects rail 'vss'"),
        (_taps(("vss", "NMOS")), "no 'NMOS' tap device"),
        (_taps(("nope", "ptap1")), "rail 'nope' of selector .* names no net"),
        (
            _taps(("vss", "ptap1"), ("d", "ptap1")),
            "no 'ptap1' tap device .* connects rail 'd'",
        ),
    ],
)
def test_an_unresolved_selector_is_an_error(tmp_path, hints, message):
    request = _request(tmp_path, hints=hints, second_tap=False, sub_label=False)
    with pytest.raises(LvsError, match=message):
        run_lvs(json.dumps(request))


@needs_klayout
def test_ties_that_depend_on_their_order_are_refused(tmp_path):
    hints = {
        "layout_short_nets": {
            "nets": [["sub", "vss"]],
            **_taps(("vss", "ptap1"))["layout_short_nets"],
        }
    }
    request = _request(tmp_path, hints=hints, second_tap=False)
    with pytest.raises(LvsError, match="conflicts with another"):
        run_lvs(json.dumps(request))


@needs_klayout
def test_rerun_replays_the_selectors(tmp_path):
    hints = _taps(("vss", "ptap1"))
    request = _request(tmp_path, hints=hints, sub_label=False, second_name=None)
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match", report["mismatches"]
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))
    checked = lvs.check_lvs_report(str(path))
    assert checked["status"] == "match", [
        check for check in checked["checks"] if not check["match"]
    ]
    assert lvs._reconstruct_runset_request(report)["hints"] == hints
    result = lvs.rerun_lvs_report(str(path))
    assert result["drift"] == []
    assert result["fresh"]["mismatches"] == report["mismatches"]
