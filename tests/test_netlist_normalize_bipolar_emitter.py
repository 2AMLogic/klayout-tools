"""A ``device_map`` bipolar entry states its emitter geometry (issue #8242).

``AE`` is a compared parameter of ``DeviceClassBJT3Transistor``, so a
``reference.device_map`` bipolar -- which could not state an emitter area --
compared as ``0`` against the layout side's extracted area. The object entry
now accepts ``emitter_area_um2`` (and ``emitter_perimeter_um``, which requires
it). Kept out of ``tests/test_lvs.py`` so that file's size ratchet is not
grown.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.lvs import LvsError, run_lvs
from klayout_tools.netlist_normalize import (
    NormalizeError,
    normalize_reference_netlist,
)

#: The issue's own reproduction: a 5 x 5 um emitter cell no curated table
#: knows, so only the ``device_map`` entry can state its geometry.
_CELL = "pnp_05p00x05p00"
_SQUARE_LAYOUT_DEVICE = "bjt AE=25P PE=20U"


def _write(path, text: str) -> str:
    path.write_text(text)
    return str(path)


def _entry(**extra: object) -> dict:
    """The issue's ``device_map`` bipolar entry, with ``extra`` keys merged."""
    return {"kind": "bipolar", "class": "bjt", **extra}


def _emitter_request(tmp_path, entry: dict, layout_device: str = _SQUARE_LAYOUT_DEVICE):
    """An `lvs` request pairing one layout BJT card against the issue's
    ``xq1`` call bound through ``entry`` -- no ``deck``, no ``options``."""
    return {
        "layout": {
            "netlist": _write(
                tmp_path / "layout.spice",
                f".SUBCKT cell C B E\nQq1 C B E {layout_device}\n.ENDS cell\n",
            ),
            "top": "cell",
        },
        "reference": {
            "netlist": _write(
                tmp_path / "ref.spice",
                f".subckt cell C B E\nxq1 C B E {_CELL}\n.ends\n",
            ),
            "top": "cell",
            "form": "subckt-call",
            "device_map": {_CELL: entry},
        },
    }


def _property_findings(report: dict, name: str) -> list[dict]:
    return [
        finding
        for finding in report["mismatches"]
        if finding["category"] == "device.property"
        and finding["property"]["name"] == name
    ]


def test_device_map_bipolar_stated_area_states_ae_and_derived_pe():
    out = normalize_reference_netlist(
        f"XQ1 c b e {_CELL}\n", device_map={_CELL: _entry(emitter_area_um2=25.0)}
    )
    assert out.strip() == "Q1 c b e bjt AE=25P PE=20U"


def test_device_map_bipolar_perimeter_overrides_derived_pe():
    # A 2 x 8 um emitter: the square-emitter derivation would state PE=16U.
    out = normalize_reference_netlist(
        "XQ1 c b e pnp_02p00x08p00\n",
        device_map={
            "pnp_02p00x08p00": _entry(emitter_area_um2=16.0, emitter_perimeter_um=20.0)
        },
    )
    assert out.strip() == "Q1 c b e bjt AE=16P PE=20U"


def test_device_map_bipolar_stated_area_keeps_mult_on_ne():
    out = normalize_reference_netlist(
        f"XQ1 c b e {_CELL} mult=4\n", device_map={_CELL: _entry(emitter_area_um2=25.0)}
    )
    assert out.strip() == "Q1 c b e bjt AE=25P PE=20U NE=4"


def test_device_map_bipolar_four_terminal_stated_area():
    # A substrate-terminal call states its area like the three-terminal one
    # (issue #2862's shape): a 0.64 um^2 square emitter -> PE = 3.2 um.
    out = normalize_reference_netlist(
        "XQ1 c b e s npn4_custom\n",
        device_map={"npn4_custom": _entry(emitter_area_um2=0.64) | {"class": "npn4"}},
    )
    assert out.strip() == "Q1 c b e s npn4 AE=0.64P PE=3.2U"


@pytest.mark.parametrize(
    "entry,match",
    [
        (
            {"kind": "mos", "class": "nfet_custom", "emitter_area_um2": 25.0},
            "only supported for kind 'bipolar'",
        ),
        (
            {"kind": "resistor", "class": "res_x", "emitter_perimeter_um": 20.0},
            "only supported for kind 'bipolar'",
        ),
        (
            {"kind": "capacitor", "class": "cap_x", "emitter_area_um2": 25.0},
            "only supported for kind 'bipolar'",
        ),
        (
            {"kind": "inductor", "class": "ind_x", "emitter_area_um2": 25.0},
            "only supported for kind 'bipolar'",
        ),
        (
            {"kind": "varactor", "class": "var_x", "emitter_perimeter_um": 20.0},
            "only supported for kind 'bipolar'",
        ),
        (
            _entry(emitter_perimeter_um=20.0),
            "'emitter_perimeter_um' requires 'emitter_area_um2'",
        ),
        (_entry(emitter_area_um2="25"), "'emitter_area_um2' must be a number"),
        (_entry(emitter_area_um2=True), "'emitter_area_um2' must be a number"),
        (_entry(emitter_area_um2=None), "'emitter_area_um2' must be a number"),
        (_entry(emitter_area_um2=[25.0]), "'emitter_area_um2' must be a number"),
        (
            _entry(emitter_area_um2=25.0, emitter_perimeter_um="20"),
            "'emitter_perimeter_um' must be a number",
        ),
        (_entry(emitter_area_um2=0), "'emitter_area_um2' must be a positive number"),
        (_entry(emitter_area_um2=-1.0), "'emitter_area_um2' must be a positive number"),
        (
            _entry(emitter_area_um2=25.0, emitter_perimeter_um=0),
            "'emitter_perimeter_um' must be a positive number",
        ),
        (
            _entry(emitter_area_um2=25.0, emitter_perimeter_um=-2.0),
            "'emitter_perimeter_um' must be a positive number",
        ),
    ],
)
def test_device_map_emitter_keys_malformed_entry_rejected(entry, match):
    # Every refusal is a named error raised while the map is built, before
    # any card is converted -- never a silent fallback to a geometry-free
    # binding.
    with pytest.raises(NormalizeError, match=match):
        normalize_reference_netlist("XQ1 c b e dev\n", device_map={"dev": entry})


def test_run_lvs_device_map_bipolar_stated_area_matches_default_compare(tmp_path):
    # Issue #8242's reproduction: one 5 x 5 um emitter, the issue's literal
    # lowercase `xq1` call, no `deck` and no `options.compare_parameters`.
    report = run_lvs(
        json.dumps(_emitter_request(tmp_path, _entry(emitter_area_um2=25.0)))
    )
    assert report["status"] == "match"
    assert not [
        m for m in report["mismatches"] if m["category"] == "device.parameter_excluded"
    ], "a 'match' must not lean on a device.parameter_excluded disclosure"


def test_run_lvs_device_map_bipolar_unstated_area_still_differs(tmp_path):
    # Negative control: the same request without the area keeps today's
    # behaviour -- `AE` compares 0 against the extracted 25 -- so it is the
    # stated area that makes the match, not the fixture.
    report = run_lvs(json.dumps(_emitter_request(tmp_path, _entry())))
    assert report["status"] == "mismatch"
    differences = _property_findings(report, "ae")
    assert [
        (d["property"]["layout"], d["property"]["reference"]) for d in differences
    ] == [(25.0, 0.0)]


def test_run_lvs_device_map_bipolar_stated_perimeter_still_matches(tmp_path):
    # `PE` is a secondary parameter of `DeviceClassBJT3Transistor`, so the
    # perimeter refines the converted card's stated geometry, not the
    # verdict: the device still pairs on the primary `AE`/`NE`.
    report = run_lvs(
        json.dumps(
            _emitter_request(
                tmp_path, _entry(emitter_area_um2=25.0, emitter_perimeter_um=18.0)
            )
        )
    )
    assert report["status"] == "match"


def test_run_lvs_device_map_bipolar_perimeter_without_area_is_lvs_error(tmp_path):
    # The refusal reaches `klt lvs` as the application error the CLI maps to
    # exit 1, naming the entry.
    with pytest.raises(
        LvsError, match="'emitter_perimeter_um' requires 'emitter_area_um2'"
    ):
        run_lvs(
            json.dumps(_emitter_request(tmp_path, _entry(emitter_perimeter_um=20.0)))
        )


def test_run_lvs_device_map_four_terminal_bipolar_stated_area_matches(tmp_path):
    request = {
        "layout": {
            "netlist": _write(
                tmp_path / "layout.spice",
                ".SUBCKT top C B E S\n"
                "Q$1 C B E S npn4 AE=0.64P PE=3.2U AB=16P PB=16U "
                "AC=1.76P PC=17.6U NE=1\n"
                ".ENDS top\n",
            ),
            "top": "top",
        },
        "reference": {
            "netlist": _write(
                tmp_path / "ref.spice",
                ".subckt top C B E S\nXQ1 C B E S npn4_custom\n.ends\n",
            ),
            "top": "top",
            "form": "subckt-call",
            "device_map": {
                "npn4_custom": _entry(emitter_area_um2=0.64) | {"class": "npn4"}
            },
        },
    }
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"
