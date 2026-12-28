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
