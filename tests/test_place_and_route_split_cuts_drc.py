"""``power.split_cuts_drc`` for ``klt place-and-route`` (issue #9239): the
measured half of the split-cut check. Synthetic-GDS tests run the real
curated deck and compare every count with a standalone ``run_drc`` over the
same selectors; stubbed-OpenROAD tests cover the response (status, exit code
and TritonRoute metric unchanged; the static #7311 entry kept whenever deck
evidence is unavailable). The pitch precheck has its own module
(``test_place_and_route_split_cuts.py``).
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

from klayout_tools import drc
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.place_and_route_deck_warnings import (
    SPLIT_CUTS_DRC_RULES,
    deck_warnings,
    split_cuts_deck_warning,
    split_cuts_warning,
)
from klayout_tools.place_and_route_split_cuts import deck_result
from test_place_and_route import (
    _BASE_STRAPS,
    _setup_gf180mcu_7t_success_env,
    _setup_gf180mcu_success_env,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
)
from test_place_and_route_split_cuts import _M1_M4, _connect, _power

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_RULES = list(SPLIT_CUTS_DRC_RULES)
#: GDS layer/datatype of the layers the seven rules read.
_METAL = {"Metal2": (36, 0), "Metal3": (42, 0), "Metal4": (46, 0)}
_CUT = {"Via2": (38, 0), "Via3": (40, 0)}
#: The gf180mcu Via2/Via3 cut, 0.26 um square (``via2/via3.width.1``).
_CUT_UM = 0.26
_TOP = "gcd"


def _split_gds(
    path: str, *, pitch_um: float, layers=(*_METAL, *_CUT), shapes: int = 3
) -> str:
    """A PDN via-stack crossing at 1 nm dbu: three 0.26 um cuts on each cut
    layer at ``pitch_um``, on the on-grid metal pads named by ``layers``."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    cell = layout.create_cell(_TOP)
    for name in layers:
        layer = layout.layer(*(_METAL.get(name) or _CUT[name]))
        if name in _METAL:
            # A 2.0 x 0.78 um on-grid landing pad under the whole row.
            cell.shapes(layer).insert(kdb.Box(0, 0, 2000, 780))
            continue
        for index in range(shapes):
            left = round((_CUT_UM + index * pitch_um) / 0.001)
            cell.shapes(layer).insert(kdb.Box(left, 130, left + 260, 390))
    layout.write(path)
    return path


def _standalone(path: str) -> dict:
    """What ``klt drc --deck gf180mcu --rules <the seven>`` reports."""
    return drc.run_drc(path, "gf180mcu", top=_TOP, rules=_RULES, max_violations=0)


def _unmeasured() -> dict:
    return {
        "deck": "gf180mcu",
        "status": "not_checked",
        "reason": None,
        "violation_count": None,
        "rules_selected": _RULES,
        "rules_checked": [],
        "rule_counts": {},
    }


# --------------------------------------------------------------------------- #
# The selected-rule result on real deck runs
# --------------------------------------------------------------------------- #


def test_hits_on_the_reported_pitch_are_measured_per_rule(tmp_path):
    """Three 260 nm cuts at 128 nm pitch: each cut layer has one width hit
    and two grid hits, and the block discloses exactly what a standalone
    ``klt drc`` over the same seven selectors counts."""
    gds = _split_gds(str(tmp_path / "tuned.gds"), pitch_um=0.128)

    result = deck_result("gf180mcu_fd_sc_mcu9t5v0", _power(_connect()), gds, _TOP)

    standalone = _standalone(gds)
    assert result["status"] == "violations"
    assert result["violation_count"] == standalone["violation_count"] == 6
    assert result["rules_checked"] == _RULES
    assert result["rule_counts"] == {
        **dict.fromkeys(_RULES, 0),
        **standalone["rule_counts"],
    }
    assert result["rule_counts"] == {
        "via2.width.1": 1,
        "via3.width.1": 1,
        "via2.ongrid.1": 2,
        "via3.ongrid.1": 2,
        "metal2.ongrid.1": 0,
        "metal3.ongrid.1": 0,
        "metal4.ongrid.1": 0,
    }
    assert result["reason"] is None


def test_clean_pitch_with_all_seven_rules_checked_is_clean_partial(tmp_path):
    """The untouched sibling stack's shape -- 520 nm pitch, on grid -- with
    every selected layer drawn, so all seven rules ran."""
    gds = _split_gds(str(tmp_path / "untuned.gds"), pitch_um=0.52)

    result = deck_result("gf180mcu_fd_sc_mcu7t5v0", _power(_connect()), gds, _TOP)

    standalone = _standalone(gds)
    assert sorted(standalone["coverage"]["rules_checked"]) == sorted(_RULES)
    assert result["status"] == "clean_partial"
    assert result["violation_count"] == 0
    assert result["rules_checked"] == _RULES
    assert result["rule_counts"] == dict.fromkeys(_RULES, 0)


def test_incomplete_coverage_without_hits_is_not_checked_and_discloses_the_rest(
    tmp_path,
):
    """Only ``Metal2`` is drawn, so one rule ran; its zero is reported, but
    it is not a verdict over the seven."""
    gds = _split_gds(str(tmp_path / "m2.gds"), pitch_um=0.52, layers=("Metal2",))

    result = deck_result("gf180mcu_fd_sc_mcu9t5v0", _power(_connect()), gds, _TOP)

    assert result["status"] == "not_checked"
    assert result["violation_count"] == 0
    assert result["rules_checked"] == ["metal2.ongrid.1"]
    assert result["rule_counts"] == {"metal2.ongrid.1": 0}
    assert "6 of the 7 selected rules did not run" in result["reason"]
    assert "via2.width.1" in result["reason"]
    assert "not a clean verdict" in result["reason"]


def test_no_rule_run_leaves_the_count_null(tmp_path):
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell(_TOP)
    gds = str(tmp_path / "empty.gds")
    layout.write(gds)

    result = deck_result("gf180mcu_fd_sc_mcu9t5v0", _power(_connect()), gds, _TOP)

    assert result["status"] == "not_checked"
    assert result["violation_count"] is None
    assert result["rules_checked"] == []
    assert result["rule_counts"] == {}
    assert result["reason"].startswith("7 of the 7 selected rules did not run")


def test_hits_win_over_incomplete_coverage(tmp_path):
    gds = _split_gds(str(tmp_path / "vias.gds"), pitch_um=0.128, layers=_CUT)

    result = deck_result("gf180mcu_fd_sc_mcu9t5v0", _power(_connect()), gds, _TOP)

    assert result["status"] == "violations"
    assert result["violation_count"] == 6
    assert "via" in "".join(result["rules_checked"])
    assert "metal" not in "".join(result["rules_checked"])


def test_deck_error_is_not_checked_with_a_null_count(tmp_path):
    fake = tmp_path / "fake.gds"
    fake.write_text("fake gds\n", encoding="utf-8")

    result = deck_result("gf180mcu_fd_sc_mcu9t5v0", _power(_connect()), str(fake), _TOP)

    assert result["status"] == "not_checked"
    assert result["violation_count"] is None
    assert result["rules_checked"] == []
    assert result["reason"].startswith("deck error: ")


def test_split_outside_the_measured_scope_is_not_checked_without_running_the_deck(
    tmp_path, monkeypatch
):
    """The seven rules cover a ``Metal3`` split only; another split layer
    is refused as out of scope before ``run_drc`` is ever called."""
    monkeypatch.setattr(
        drc, "run_drc", lambda *a, **k: pytest.fail("deck must not run")
    )

    result = deck_result(
        "gf180mcu_fd_sc_mcu9t5v0", _power(_connect(split_layer="Metal2")), "x.gds", _TOP
    )

    assert result == {
        **_unmeasured(),
        "reason": (
            "split layer Metal2 is outside the measured scope of these rules: "
            "they cover a Metal3 split (the Metal2-Metal3 and Metal3-Metal4 "
            "stacks) only; run klt drc --deck gf180mcu on gds_path"
        ),
    }


@pytest.mark.parametrize(
    "cell_library, power, gds_path",
    [
        ("sky130_fd_sc_hd", _power(_connect()), "x.gds"),
        ("asap7sc7p5t_28", _power(_connect()), "x.gds"),
        ("gf180mcu_fd_sc_mcu9t5v0", _power(), "x.gds"),
        ("gf180mcu_fd_sc_mcu9t5v0", None, "x.gds"),
        ("gf180mcu_fd_sc_mcu9t5v0", _power(_connect()), None),
    ],
)
def test_no_split_earlier_stage_or_other_pdk_is_null(cell_library, power, gds_path):
    assert deck_result(cell_library, power, gds_path, _TOP) is None


# --------------------------------------------------------------------------- #
# The warnings
# --------------------------------------------------------------------------- #


def test_measured_hits_warn_naming_the_counts_and_the_workaround():
    warning = split_cuts_deck_warning(
        {
            "status": "violations",
            "violation_count": 6,
            "rule_counts": {
                "via2.width.1": 1,
                "via2.ongrid.1": 2,
                "metal2.ongrid.1": 0,
            },
        }
    )

    assert warning == (
        "split_cuts deck warning (issue #9239): power.split_cuts_drc measured "
        "6 hits on the routed gds_path with klt drc --deck gf180mcu --rules "
        f"{' '.join(_RULES)} (via2.width.1 1, via2.ongrid.1 2); "
        "route_drc_violation_count covers signal routing only, so it does not "
        "include the PDN -- omit power.connects[].split_cuts to restore "
        "ordinary via arrays"
    )


def test_not_checked_warns_with_its_reason():
    warning = split_cuts_deck_warning({**_unmeasured(), "reason": "deck error: boom"})

    assert warning == (
        "split_cuts deck warning (issue #9239): power.split_cuts_drc is "
        "not_checked: deck error: boom"
    )


def test_clean_partial_and_null_results_do_not_warn():
    assert split_cuts_deck_warning({**_unmeasured(), "status": "clean_partial"}) is None
    assert split_cuts_deck_warning(None) is None


# --------------------------------------------------------------------------- #
# The static #7311 entry steps aside for a measured verdict
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "status, static, measured",
    [("violations", 0, 1), ("clean_partial", 0, 0), ("not_checked", 1, 1)],
)
def test_static_entry_yields_to_a_measured_verdict(status, static, measured):
    """``violations`` replaces the static entry with the measured counts and
    ``clean_partial`` with silence; ``not_checked`` keeps the static entry as
    the fallback and adds its own reason. Each count is an entry count."""
    block = {
        **_unmeasured(),
        "status": status,
        "violation_count": 1,
        "rule_counts": {"via2.width.1": 1},
        "reason": "deck error: boom",
    }
    power_info = {
        "connects": [_connect()],
        "tapcell_distance_um": 15,
        "split_cuts_drc": block,
    }

    warnings = deck_warnings(
        "gf180mcu_fd_sc_mcu9t5v0", {"tapcell_distance_um": None}, power_info
    )

    assert warnings.count(split_cuts_warning("Metal3", 0.128, *_M1_M4)) == static
    assert warnings.count(split_cuts_deck_warning(block)) == measured
    assert len(warnings) == static + measured


def test_static_entry_stays_without_any_deck_result():
    """A pre-route stage or a deck that never ran leaves ``split_cuts_drc``
    ``None``: the static #7311 entry is the whole split-cuts story."""
    power_info = {"connects": [_connect()], "tapcell_distance_um": 15}

    assert deck_warnings(
        "gf180mcu_fd_sc_mcu9t5v0", {"tapcell_distance_um": None}, power_info
    ) == [split_cuts_warning("Metal3", 0.128, *_M1_M4)]


# --------------------------------------------------------------------------- #
# The response (stubbed OpenROAD)
# --------------------------------------------------------------------------- #


def _request(tmp_path, monkeypatch, power, library=None, **request_overrides) -> str:
    """A gf180mcu stubbed-environment request (``library="7t"``: the 7t twin)."""
    setup = (
        _setup_gf180mcu_7t_success_env
        if library == "7t"
        else _setup_gf180mcu_success_env
    )
    return setup(tmp_path, monkeypatch, power=power, **request_overrides)


def _run(request_path, monkeypatch) -> dict:
    _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return run_place_and_route(request_path)


def _tap_pitch_warnings(warnings: list[str]) -> list[str]:
    """The tap-pitch (#7311) entries in ``warnings``: the pitch warning is the
    only one that names an ``effective tapcell pitch``."""
    return [w for w in warnings if "effective tapcell pitch" in w]


_ORFS_CONNECT = {
    "layers": list(_M1_M4),
    "split_cuts": {"layer": "Metal3", "width_um": 0.128},
}


def test_deck_error_keeps_the_run_verdict_and_the_static_warning(tmp_path, monkeypatch):
    """The stubbed merge writes a placeholder GDS the deck cannot read: the
    block says so, the #7311 entry stays as the fallback, and ``status`` /
    ``route_drc_violation_count`` are untouched."""
    request_path = _request(
        tmp_path,
        monkeypatch,
        {"preset": "gf180mcu_9t_6M", "connects": [_ORFS_CONNECT]},
    )

    report = _run(request_path, monkeypatch)

    assert report["status"] == "ok"
    assert report["route_drc_violation_count"] == 0
    block = report["power"]["split_cuts_drc"]
    assert block == {**_unmeasured(), "reason": block["reason"]}
    assert block["reason"].startswith("deck error: could not read layout ")
    assert report["gds_path"] in block["reason"]
    warnings = report["warnings"]
    assert split_cuts_warning("Metal3", 0.128, *_M1_M4) in warnings
    # The preset's built-in pitch is the deck's 15 um reach (#9238): no
    # tap-pitch entry rides along with the split-cuts fallback.
    assert report["power"]["tapcell_distance_um"] == 15
    assert _tap_pitch_warnings(warnings) == []
    assert split_cuts_deck_warning(report["power"]["split_cuts_drc"]) in warnings


def test_measured_hits_reach_the_response_and_replace_the_static_warning(
    tmp_path, monkeypatch
):
    calls = []

    def fake_run_drc(path, deck_name, **kwargs):
        calls.append((path, deck_name, kwargs))
        return {
            "status": "violations",
            "violation_count": 3,
            "rule_counts": {"via2.width.1": 1, "via2.ongrid.1": 2},
            "coverage": {"rules_checked": _RULES},
        }

    monkeypatch.setattr(drc, "run_drc", fake_run_drc)
    request_path = _request(
        tmp_path,
        monkeypatch,
        {"preset": "gf180mcu_7t_6M", "connects": [_ORFS_CONNECT]},
        library="7t",
    )

    report = _run(request_path, monkeypatch)

    assert calls == [
        (
            report["gds_path"],
            "gf180mcu",
            {"top": "gcd", "rules": _RULES, "max_violations": 0},
        )
    ]
    block = report["power"]["split_cuts_drc"]
    assert block == {
        **_unmeasured(),
        "status": "violations",
        "violation_count": 3,
        "rules_checked": _RULES,
        "rule_counts": {
            **dict.fromkeys(_RULES, 0),
            "via2.width.1": 1,
            "via2.ongrid.1": 2,
        },
    }
    assert report["status"] == "ok"
    assert report["route_drc_violation_count"] == 0
    assert split_cuts_warning("Metal3", 0.128, *_M1_M4) not in report["warnings"]
    assert split_cuts_deck_warning(block) in report["warnings"]
    assert report["power"]["tapcell_distance_um"] == 15
    assert _tap_pitch_warnings(report["warnings"]) == []


def test_earlier_stage_carries_the_pitch_warnings_and_a_null_deck_result(
    tmp_path, monkeypatch
):
    request_path = _request(
        tmp_path,
        monkeypatch,
        {"preset": "gf180mcu_9t_6M", "connects": [_ORFS_CONNECT]},
        target_stage="floorplan",
    )

    report = _run(request_path, monkeypatch)

    assert report["stage_reached"] == "floorplan"
    assert report["power"]["split_cuts_drc"] is None
    assert split_cuts_warning("Metal3", 0.128, *_M1_M4) in report["warnings"]
    assert report["power"]["connects"][0]["split_cuts"] == _ORFS_CONNECT["split_cuts"]


def test_placeholder_tech_lef_yields_an_explicit_unverified_warning(
    tmp_path, monkeypatch
):
    """The fabricated install's tech LEF is a comment-only placeholder: the
    precheck says exactly which checks it could not make rather than staying
    silent, and the deck result above is the measured half's own answer."""
    request_path = _request(
        tmp_path,
        monkeypatch,
        {"preset": "gf180mcu_9t_6M", "connects": [_ORFS_CONNECT]},
    )

    report = _run(request_path, monkeypatch)

    unresolved = [
        w
        for w in report["warnings"]
        if w.startswith("split_cuts pitch warning (issue #9239): ")
    ]
    assert len(unresolved) == 1
    assert "could not verify the pitch against the tech LEF" in unresolved[0]
    assert "no MANUFACTURINGGRID" in unresolved[0]
    assert "Metal1 and Metal4 are not routing layers in the tech LEF" in unresolved[0]


def test_other_pdk_gets_the_pitch_warnings_and_no_deck_result(tmp_path, monkeypatch):
    """A sky130hd run with the same tuning keeps the pass-through and gets
    the PDK-independent precheck, but is outside the GF180 deck check."""
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        power={
            "straps": _BASE_STRAPS,
            "connects": [
                {
                    "layers": ["met1", "met4"],
                    "max_columns": 5,
                    "ongrid": ["met2", "met3", "met4"],
                    "split_cuts": {"layer": "met3", "width_um": 0.128},
                }
            ],
        },
    )

    report = _run(request_path, monkeypatch)

    assert report["provenance"]["pdk"]["name"] == "sky130A"
    assert report["power"]["split_cuts_drc"] is None
    assert report["power"]["connects"][0]["split_cuts"] == {
        "layer": "met3",
        "width_um": 0.128,
    }
    unresolved = [
        w
        for w in report["warnings"]
        if w.startswith("split_cuts pitch warning (issue #9239): ")
    ]
    assert len(unresolved) == 1
    assert "met1 and met4 are not routing layers in the tech LEF" in unresolved[0]
    assert not any("split_cuts" in w and "#7311" in w for w in report["warnings"])
