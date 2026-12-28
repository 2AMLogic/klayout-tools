"""Echo and replay the inline-extraction pin restrictions under ``--rerun``.

Issue #8203: ``layout.top_cell_pins``/``declared_pins``/``pin_source_cells``/
``rename_declared_pins`` decide which nets become top-level pins, so a
report produced under one of them carries ``counts.pins.*`` the unrestricted
extraction never reproduces. The response echoes the resolved option
(:mod:`klayout_tools.lvs_pin_options`) and ``klt lvs --check --rerun``
replays it; these tests pin the echo, the replay and the byte-identical
no-option report. Split from ``test_lvs.py`` (at its per-file size ceiling).
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from helpers.label_scope_fixtures import BUF2_FLAT_REFERENCE, write_buf_gds
from klayout_tools import lvs
from klayout_tools.extract import run_extract
from test_lvs import (
    _DEF_WITH_PINS,
    _INVERTER_SPICE,
    _make_single_nmos_layout,
    _write_flat_inverter_gds,
    _write_hier_inverter_gds,
)

_ECHO_KEYS = (
    "top_cell_pins",
    "declared_pins",
    "pin_source_cells",
    "rename_declared_pins",
)

#: The flat inverter's promoted names minus the gate (`A`), the set
#: ``test_declared_pins_request_field_keeps_undeclared_label_internal`` uses.
_FLAT_DECLARED = ["VGND", "VPWR", "VPB", "Y", "vsubs"]

_NMOS_DECLARED = ["A", "VGND", "dout"]


@pytest.fixture
def tmp_path(tmp_path):
    """Seed a ``.git`` marker so the report's ``layout`` is ``scope: "repo"``
    and ``--rerun`` can locate it (``test_lvs.py``'s own override)."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _pin_option_request(layout_extra: dict, extract_extra: dict, tmp_path) -> dict:
    """An inline-extraction request whose reference was extracted from the
    same GDS under the same pin restriction, so the compare itself matches
    and the rerun's drift is about the replay alone."""
    reference = str(tmp_path / "ref.spice")
    run_extract(layout_extra["file"], "sky130", output=reference, **extract_extra)
    return {
        "layout": {"deck": "sky130", **layout_extra},
        "reference": {"netlist": reference},
    }


def _hier_inverter(tmp_path) -> str:
    return _write_hier_inverter_gds(tmp_path / "hier.gds")


def _flat_inverter(tmp_path) -> str:
    return _write_flat_inverter_gds(tmp_path / "flat.gds")


def _renamed_nmos(tmp_path) -> str:
    gds = tmp_path / "nmos.gds"
    _make_single_nmos_layout(extra_drain_label="dout").write(str(gds))
    return str(gds)


def _rerun(tmp_path, report: dict, name: str) -> dict:
    path = tmp_path / f"{name}.json"
    path.write_text(json.dumps(report))
    return lvs.rerun_lvs_report(str(path))


def _reconstructed_layout(report: dict) -> dict:
    return lvs._reconstruct_lvs_request(report)["layout"]


#: ``(name, layout fields, the same restriction as ``run_extract`` kwargs)``.
_PIN_OPTION_CASES = {
    "top_cell_pins": (
        _hier_inverter,
        {"top_cell_pins": True},
        {"top_cell_pins_only": True},
    ),
    "declared_pins": (
        _flat_inverter,
        {"declared_pins": _FLAT_DECLARED},
        {"declared_pins": frozenset(_FLAT_DECLARED)},
    ),
    "pin_source_cells": (
        _hier_inverter,
        {"pin_source_cells": ["A_LABEL"]},
        {"pin_source_cells": frozenset({"A_LABEL"})},
    ),
    "rename_declared_pins": (
        _renamed_nmos,
        {"declared_pins": _NMOS_DECLARED, "rename_declared_pins": True},
        {
            "declared_pins": frozenset(_NMOS_DECLARED),
            "rename_declared_pins": True,
        },
    ),
}


@pytest.mark.parametrize("case", sorted(_PIN_OPTION_CASES))
def test_pin_option_is_echoed_and_reruns_clean(tmp_path, case):
    """The report carries the option's echo, the reconstructed request
    carries it verbatim, and ``--rerun`` reports no drift where the
    unrestricted replay used to drift on ``counts.pins.layout``/``matched``."""
    make_gds, fields, extract_extra = _PIN_OPTION_CASES[case]
    layout_extra = {"file": make_gds(tmp_path), **fields}
    request = _pin_option_request(layout_extra, extract_extra, tmp_path)
    report = lvs.run_lvs(json.dumps(request))

    assert report["status"] == "match"
    echoed = {key: report[key] for key in _ECHO_KEYS if key in report}
    assert sorted(echoed) == sorted(fields)
    reconstructed = _reconstructed_layout(report)
    for key, value in echoed.items():
        assert reconstructed[key] == value

    result = _rerun(tmp_path, report, case)

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    for key, value in echoed.items():
        assert result["fresh"][key] == value


def test_all_four_pin_options_combine_and_rerun_clean(tmp_path):
    layout_extra = {
        "file": _renamed_nmos(tmp_path),
        "top_cell_pins": True,
        "declared_pins": _NMOS_DECLARED,
        "pin_source_cells": ["TOP"],
        "rename_declared_pins": True,
    }
    extract_extra = {
        "top_cell_pins_only": True,
        "declared_pins": frozenset(_NMOS_DECLARED),
        "pin_source_cells": frozenset({"TOP"}),
        "rename_declared_pins": True,
    }
    request = _pin_option_request(layout_extra, extract_extra, tmp_path)
    report = lvs.run_lvs(json.dumps(request))

    assert report["status"] == "match"
    expected = {
        "top_cell_pins": True,
        "declared_pins": sorted(_NMOS_DECLARED),
        "pin_source_cells": ["TOP"],
        "rename_declared_pins": True,
    }
    assert {key: report[key] for key in _ECHO_KEYS} == expected
    reconstructed = _reconstructed_layout(report)
    assert {key: reconstructed[key] for key in _ECHO_KEYS} == expected

    result = _rerun(tmp_path, report, "all4")

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []


def test_no_pin_option_report_carries_no_echo_key(tmp_path):
    """A request using none of the four yields a report with no new keys
    (byte-identical to before), and such a report still reruns clean."""
    layout_extra = {"file": _hier_inverter(tmp_path)}
    report = lvs.run_lvs(json.dumps(_pin_option_request(layout_extra, {}, tmp_path)))

    assert report["status"] == "match"
    for key in _ECHO_KEYS:
        assert key not in report
    assert not set(_reconstructed_layout(report)) & set(_ECHO_KEYS)

    result = _rerun(tmp_path, report, "none")

    assert result["status"] == "match", result["drift"]
    for key in _ECHO_KEYS:
        assert key not in result["fresh"]


def test_declared_pins_echo_is_sorted_regardless_of_request_order(tmp_path):
    """``declared_pins``/``pin_source_cells`` arrive as frozensets; the echo
    is the sorted list, so the report does not depend on request order."""
    reports = []
    for order in (_NMOS_DECLARED, list(reversed(_NMOS_DECLARED))):
        layout_extra = {
            "file": _renamed_nmos(tmp_path),
            "declared_pins": order,
            "pin_source_cells": ["TOP"],
        }
        extract_extra = {
            "declared_pins": frozenset(order),
            "pin_source_cells": frozenset({"TOP"}),
        }
        request = _pin_option_request(layout_extra, extract_extra, tmp_path)
        reports.append(lvs.run_lvs(json.dumps(request)))

    for report in reports:
        assert report["declared_pins"] == sorted(_NMOS_DECLARED)
    # `timing` is each run's wall seconds (issue #11432).
    volatile = ("layout", "reference", "environment", "provenance", "timing")
    assert {k: v for k, v in reports[0].items() if k not in volatile} == {
        k: v for k, v in reports[1].items() if k not in volatile
    }


def test_rename_declared_pins_with_def_pins_reruns_clean(tmp_path):
    """``rename_declared_pins`` also pairs with ``def_pins``; both echoes
    replay (``def_pins`` already did) and the rerun is clean."""
    def_path = tmp_path / "top.def"
    def_path.write_text(_DEF_WITH_PINS)
    gds = _renamed_nmos(tmp_path)
    reference = str(tmp_path / "ref.spice")
    run_extract(
        gds,
        "sky130",
        output=reference,
        def_pins=frozenset({"A", "VGND", "dout"}),
        rename_declared_pins=True,
    )
    report = lvs.run_lvs(
        json.dumps(
            {
                "layout": {
                    "file": gds,
                    "deck": "sky130",
                    "def_pins": str(def_path),
                    "rename_declared_pins": True,
                },
                "reference": {"netlist": reference},
            }
        )
    )

    assert report["status"] == "match"
    assert report["rename_declared_pins"] is True
    assert "declared_pins" not in report
    reconstructed = _reconstructed_layout(report)
    assert reconstructed["rename_declared_pins"] is True
    assert reconstructed["def_pins"] == str(def_path)

    result = _rerun(tmp_path, report, "def")

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []


def test_report_without_echo_reruns_as_before(tmp_path):
    """A historical report (no echo keys) replays unrestricted exactly as
    today: the echo itself introduces no new drift and no error. The report
    is one produced without the options, byte-identical to one committed
    before the echo existed."""
    layout_extra = {"file": _hier_inverter(tmp_path)}
    report = lvs.run_lvs(json.dumps(_pin_option_request(layout_extra, {}, tmp_path)))
    for key in _ECHO_KEYS:
        report.pop(key, None)

    result = _rerun(tmp_path, report, "historical")

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []


def test_stripping_the_echo_reproduces_the_old_pin_count_drift(tmp_path):
    """Negative control: a report whose pins depended on ``top_cell_pins``
    but whose echo was removed replays unrestricted, so the fresh run
    regains the demoted pin -- real drift, reported rather than suppressed
    (the shape issue #8203 observed on every report before the echo)."""
    layout_extra = {"file": _hier_inverter(tmp_path), "top_cell_pins": True}
    extract_extra = {"top_cell_pins_only": True}
    report = lvs.run_lvs(
        json.dumps(_pin_option_request(layout_extra, extract_extra, tmp_path))
    )
    assert report["top_cell_pins"] is True
    del report["top_cell_pins"]

    result = _rerun(tmp_path, report, "stripped")

    assert result["status"] == "drifted"
    drifted = {entry["field"] for entry in result["drift"]}
    assert "counts.pins.layout" in drifted
    assert "counts.pins.matched" in drifted
    assert "top_cell_pins" not in result["fresh"]


def test_preextracted_netlist_ignores_pin_options_without_echo(tmp_path):
    """The four options are no-ops on a pre-extracted ``layout.netlist``:
    nothing is echoed, the report is unchanged, and ``--rerun`` of it is
    clean (the replay never re-asserts an option that was not echoed)."""
    spice = tmp_path / "inv.spice"
    spice.write_text(_INVERTER_SPICE)
    request = {
        "layout": {"netlist": str(spice), "top": "inv"},
        "reference": {"netlist": str(spice), "top": "inv"},
    }
    baseline = lvs.run_lvs(json.dumps(request))
    request["layout"].update(
        top_cell_pins=True,
        declared_pins=["A", "Y"],
        pin_source_cells=["inv"],
        rename_declared_pins=True,
    )
    report = lvs.run_lvs(json.dumps(request))

    for key in _ECHO_KEYS:
        assert key not in report
    # Wall seconds are each run's own (issue #11432); nothing else differs.
    report.pop("timing"), baseline.pop("timing")
    assert report == baseline

    result = _rerun(tmp_path, report, "preextracted")

    assert result["status"] == "match", result["drift"]
    assert not set(_reconstructed_layout(report)) & set(_ECHO_KEYS)


def test_pin_option_echo_report_conforms_to_response_schema(tmp_path):
    schema = json.loads(
        (
            Path(__file__).resolve().parents[1]
            / "docs/schemas/lvs-response.schema.json"
        ).read_text()
    )
    layout_extra = {
        "file": _renamed_nmos(tmp_path),
        "top_cell_pins": True,
        "declared_pins": _NMOS_DECLARED,
        "pin_source_cells": ["TOP"],
        "rename_declared_pins": True,
    }
    extract_extra = {
        "top_cell_pins_only": True,
        "declared_pins": frozenset(_NMOS_DECLARED),
        "pin_source_cells": frozenset({"TOP"}),
        "rename_declared_pins": True,
    }
    request = _pin_option_request(layout_extra, extract_extra, tmp_path)
    report = lvs.run_lvs(json.dumps(request))

    jsonschema.validate(report, schema, cls=jsonschema.Draft202012Validator)


def test_label_scope_is_echoed_and_reruns_clean(tmp_path):
    """Issue #9298: ``layout.label_scope`` decides which labels name layout
    nets at all, so a report produced under ``"top"`` carries ``counts.pins.*``
    the recursive extraction never reproduces. The echo is the response's
    ``label_scope``, the reconstructed request carries it, and ``--rerun``
    reports no drift; a request without the field reports none."""
    layout_extra = {
        "file": write_buf_gds(tmp_path / "buf.gds"),
        "label_scope": "top",
    }
    reference = str(tmp_path / "ref.spice")
    Path(reference).write_text(BUF2_FLAT_REFERENCE)
    request = {
        "layout": {"deck": "sky130", **layout_extra},
        "reference": {"netlist": reference, "top": "buf2"},
    }
    report = lvs.run_lvs(json.dumps(request))

    assert report["status"] == "match"
    assert report["label_scope"] == "top"
    assert _reconstructed_layout(report)["label_scope"] == "top"

    result = _rerun(tmp_path, report, "label_scope")

    assert result["status"] == "match", result["drift"]
    assert result["drift"] == []
    assert result["fresh"]["label_scope"] == "top"
    assert result["fresh"]["counts"]["pins"] == report["counts"]["pins"]

    unflagged = dict(request)
    unflagged["layout"] = {
        key: value for key, value in request["layout"].items() if key != "label_scope"
    }
    plain = lvs.run_lvs(json.dumps(unflagged))
    assert "label_scope" not in plain
    assert "label_scope" not in _reconstructed_layout(plain)
