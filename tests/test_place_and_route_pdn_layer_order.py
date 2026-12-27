"""Macro PDN connects (issues #2635, #4703, #11123): which strap layer a
macro's P/G pins are joined to, ordered by the tech LEF's routing layers."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from klayout_tools import place_and_route
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from klayout_tools.place_and_route_layers import _pdn_routing_stack
from test_place_and_route import (
    _script_lines,
    _setup_sg13g2_success_env,
    _setup_success_env,
    _stub_openroad_success,
    _write_macro_lef_with_power_pins,
)

_SKY130_STACK = ("li1", "met1", "met2", "met3", "met4", "met5")
_SG13G2_STACK = (
    "Metal1",
    "Metal2",
    "Metal3",
    "Metal4",
    "Metal5",
    "TopMetal1",
    "TopMetal2",
)
_SKY130_POWER = {"preset": "sky130hd", "power_net": "VPWR", "ground_net": "VGND"}
_ONE_PER_LINE = "LAYER {name}\n  TYPE ROUTING ;\nEND {name}\n"


def _floorplan_lines(
    tmp_path: Path,
    monkeypatch,
    *,
    pg_layer: str,
    stack: tuple[str, ...] = _SKY130_STACK,
    setup=_setup_success_env,
    power=_SKY130_POWER,
    layouts: dict[str, str] | None = None,
    preamble: str = "",
    postamble: str = "",
    macro_edit: tuple[str, str] | None = None,
) -> list[str]:
    """Run a stubbed floorplan for one macro. Wrap the tech LEF layers in
    ``preamble`` and ``postamble``, and apply ``macro_edit`` to the macro LEF."""
    _write_macro_lef_with_power_pins(tmp_path / "sram.lef", pg_layer=pg_layer)
    if macro_edit:
        macro_lef = tmp_path / "sram.lef"
        assert macro_edit[0] in macro_lef.read_text()
        macro_lef.write_text(macro_lef.read_text().replace(*macro_edit))
    request_path = setup(
        tmp_path,
        monkeypatch,
        target_stage="floorplan",
        power=power,
        macros=[
            {
                "instance": "u_sram",
                "lef": "sram.lef",
                "x_um": 10.0,
                "y_um": 20.0,
                "halo": 2.0,
            }
        ],
    )
    # The fabricated install's tech LEF is a placeholder with no layers.
    (tech_lef,) = (tmp_path / "install").glob("**/*.tlef")
    tech_lef.write_text(
        preamble
        + "".join(
            (layouts or {}).get(name, _ONE_PER_LINE).format(name=name) for name in stack
        )
        + postamble
    )
    _stub_openroad_success(monkeypatch, stages=("floorplan",))

    run_place_and_route(request_path)

    return _script_lines(
        os.path.join(
            os.path.dirname(request_path),
            ".klt",
            "place-and-route",
            "pnr_gcd_floorplan.tcl",
        )
    )


def test_macro_halo_with_power_on_an_unstrapped_layer_connects_to_next_strap(
    tmp_path, monkeypatch
):
    """Issue #4703: only the *upper* layer of the macro connect needs a core
    strap, so a met3 pin (sky130hd straps met1/met4/met5) joins met4."""
    lines = _floorplan_lines(tmp_path, monkeypatch, pg_layer="met3")

    assert "add_pdn_connect -grid {macro_u_sram} -layers {met3 met4}" in lines
    assert not any("met3" in line and "add_pdn_stripe" in line for line in lines)


def test_stubbed_sg13g2_preset_with_metal2_macro_halo_connects_to_topmetal1(
    tmp_path, monkeypatch
):
    """Issue #11123: the stack is read from the installed tech LEF, so the
    `sg13g2` preset plus a halo on a `Metal2`-pinned macro reaches OpenROAD."""
    lines = _floorplan_lines(
        tmp_path,
        monkeypatch,
        pg_layer="Metal2",
        stack=_SG13G2_STACK,
        setup=_setup_sg13g2_success_env,
        power={"preset": "sg13g2"},
    )

    assert "add_pdn_connect -grid {macro_u_sram} -layers {Metal2 TopMetal1}" in lines


_NEAREST_STRAP_CASES = pytest.mark.parametrize(
    "pg_layer,nearest,stack,setup,power",
    [
        (
            "Metal2",
            "TopMetal1",
            _SG13G2_STACK,
            _setup_sg13g2_success_env,
            {"preset": "sg13g2"},
        ),
        ("met3", "met4", _SKY130_STACK, _setup_success_env, _SKY130_POWER),
    ],
)


@pytest.mark.parametrize(
    "layout",
    [
        "LAYER {name} TYPE ROUTING ;\nEND {name}\n",
        "LAYER {name}\n  TYPE ROUTING ; END {name}\n",
        "LAYER {name} TYPE ROUTING ; DIRECTION HORIZONTAL ; END {name}\n",
        # No newline before the next layer's declaration.
        "LAYER {name} TYPE ROUTING ; END {name} ",
        "LAYER\n{name}\nTYPE\nROUTING\n;\nEND\n{name}\n",
        # Keywords are case-insensitive.
        "layer {name}\n  TYPE ROUTING ;\nEND {name}\n",
        "Layer {name}\n  type routing ;\nend {name}\n",
    ],
)
@_NEAREST_STRAP_CASES
def test_macro_connects_to_the_nearest_strap_however_the_tech_lef_is_spelled(
    tmp_path, monkeypatch, layout, pg_layer, nearest, stack, setup, power
):
    """Line breaks and keyword case carry no meaning in LEF: dropping the
    nearest strap's layer from the stack would silently connect the macro to a
    higher strap."""
    lines = _floorplan_lines(
        tmp_path,
        monkeypatch,
        pg_layer=pg_layer,
        stack=stack,
        setup=setup,
        power=power,
        layouts={nearest: layout},
    )

    connect = f"add_pdn_connect -grid {{macro_u_sram}} -layers {{{pg_layer} {nearest}}}"
    assert connect in lines


@pytest.mark.parametrize("keyword", ["PROPERTYDEFINITIONS", "PropertyDefinitions"])
@_NEAREST_STRAP_CASES
def test_property_definition_named_like_a_layer_keeps_the_nearest_strap(
    tmp_path, monkeypatch, keyword, pg_layer, nearest, stack, setup, power
):
    """`LAYER <property> STRING ;` defines a property: read as a block it would
    swallow every layer up to the `END` of the layer sharing that name."""
    lines = _floorplan_lines(
        tmp_path,
        monkeypatch,
        pg_layer=pg_layer,
        stack=stack,
        setup=setup,
        power=power,
        preamble=f"{keyword}\n  LAYER {nearest} STRING ;\nEND {keyword}\n",
    )

    connect = f"add_pdn_connect -grid {{macro_u_sram}} -layers {{{pg_layer} {nearest}}}"
    assert connect in lines


@pytest.mark.parametrize("pg_layer", ["met6", "mettop"])
def test_macro_halo_with_power_on_a_layer_with_no_strap_above_is_rejected(
    tmp_path, monkeypatch, pg_layer
):
    with pytest.raises(
        PlaceAndRouteError, match="strap \\*above\\* the macro's own P/G"
    ):
        _floorplan_lines(tmp_path, monkeypatch, pg_layer=pg_layer)


# -- `_macro_pdn_grid_lines` with supplies on several layers ----------------- #


def _pdn_macro(layers):
    return {
        "instance": "u_sram",
        "halo": {"left": 2, "bottom": 2, "right": 2, "top": 2},
        "power_ground_layers": layers,
    }


_PDN_POWER = {
    "straps": [
        {"layer": "met1"},
        {"layer": "met3"},
        {"layer": "met4"},
        {"layer": "met5"},
    ]
}


def test_macro_pdn_connects_every_supply_pin_layer():
    """POWER on met1, GROUND on met3: each layer gets its own
    `add_pdn_connect`, not just the first-declared one."""
    lines = place_and_route._macro_pdn_grid_lines(
        [_pdn_macro(["met1", "met3"])], _PDN_POWER
    )

    connects = [line for line in lines if line.startswith("add_pdn_connect")]
    assert connects == [
        "add_pdn_connect -grid {macro_u_sram} -layers {met1 met3}",
        "add_pdn_connect -grid {macro_u_sram} -layers {met3 met4}",
    ]


def test_macro_pdn_connects_unstrapped_supply_layer_to_next_strap_above():
    """A second supply layer with no matching strap connects to the lowest
    strap above it (issue #4703) rather than being rejected."""
    power = {"straps": [{"layer": "met1"}, {"layer": "met4"}, {"layer": "met5"}]}
    lines = place_and_route._macro_pdn_grid_lines(
        [_pdn_macro(["met1", "met3"])], power, _SKY130_STACK
    )
    assert "add_pdn_connect -grid {macro_u_sram} -layers {met1 met4}" in lines
    assert "add_pdn_connect -grid {macro_u_sram} -layers {met3 met4}" in lines


# -- "above" is the tech LEF's routing-layer order (issue #11123) ----------- #


_SG13G2_POWER = {
    "straps": [{"layer": "Metal1"}, {"layer": "TopMetal1"}, {"layer": "TopMetal2"}]
}


def test_macro_pdn_orders_layers_by_the_routing_stack_not_their_numbers():
    """`TopMetal1` is above `Metal2` although its trailing number is lower."""
    lines = place_and_route._macro_pdn_grid_lines(
        [_pdn_macro(["Metal2"])], _SG13G2_POWER, _SG13G2_STACK
    )

    connects = [line for line in lines if line.startswith("add_pdn_connect")]
    assert connects == [
        "add_pdn_connect -grid {macro_u_sram} -layers {Metal2 TopMetal1}"
    ]


@pytest.mark.parametrize(
    "pg_layer,stack,expected_order",
    [
        # Above every strap: `Metal5` outranks `TopMetal1` by number only.
        ("TopMetal1", _SG13G2_STACK, ", ".join(_SG13G2_STACK)),
        ("Via2", _SG13G2_STACK, ", ".join(_SG13G2_STACK)),
        ("Metal2", (), "none could be read"),
    ],
)
def test_macro_pdn_rejects_a_supply_layer_with_no_strap_above(
    pg_layer, stack, expected_order
):
    power = {"straps": [{"layer": "Metal1"}, {"layer": "Metal5"}]}

    with pytest.raises(PlaceAndRouteError) as excinfo:
        place_and_route._macro_pdn_grid_lines([_pdn_macro([pg_layer])], power, stack)

    message = str(excinfo.value)
    assert f"'{pg_layer}' to connect up to" in message
    assert f"tech LEF routing layers, bottom to top: {expected_order}" in message
    assert "trailing number" not in message


def test_routing_stack_is_the_routing_layers_in_tech_lef_order(tmp_path):
    tech_lef = tmp_path / "tech.tlef"
    tech_lef.write_text(
        "".join(
            f"LAYER {name}\n  TYPE {kind} ;\nEND {name}\n"
            for name, kind in (
                ("Metal5", "ROUTING"),
                ("TopVia1", "CUT"),
                ("TopMetal1", "ROUTING"),
            )
        )
    )

    assert _pdn_routing_stack(str(tech_lef)) == ("Metal5", "TopMetal1")
    assert _pdn_routing_stack(str(tmp_path / "missing.tlef")) == ()


def test_routing_stack_of_a_tech_lef_with_one_line_layer_blocks():
    fixture = Path(__file__).parent / "fixtures" / "place_and_route"

    assert _pdn_routing_stack(
        str(fixture / "openroad_26Q3-1510_renamed_bus_bit.lef")
    ) == ("M1", "M2")


@pytest.mark.parametrize(
    "preamble",
    [
        'VIA v1\n  PROPERTY note "Upper distribution mesh" ;\nEND v1\n',
        'VIA v1\n  PROPERTY note "Use layer {nearest} for the mesh" ;\nEND v1\n',
        # A string may span lines, and hold a `#`, a quote or a semicolon.
        'VIA v1\n  PROPERTY note "#1 \\" ;\n  layer {nearest} mesh" ;\nEND v1\n',
        "NONDEFAULTRULE Wide\n  LAYER {nearest} WIDTH 1 ; END {nearest}\nEND Wide\n",
        'BEGINEXT "tag"\n  LAYER {nearest} TYPE CUT ;\nENDEXT\n',
        '# An unbalanced " quote in a comment opens no string.\n',
    ],
)
@_NEAREST_STRAP_CASES
def test_text_that_declares_no_layer_keeps_the_nearest_strap(
    tmp_path, monkeypatch, preamble, pg_layer, nearest, stack, setup, power
):
    """Only a top-level `LAYER` block declares a layer. A quoted value or a
    scoped `LAYER` statement read as one would swallow or replace layers."""
    lines = _floorplan_lines(
        tmp_path,
        monkeypatch,
        pg_layer=pg_layer,
        stack=stack,
        setup=setup,
        power=power,
        preamble=preamble.format(nearest=nearest),
    )

    connect = f"add_pdn_connect -grid {{macro_u_sram}} -layers {{{pg_layer} {nearest}}}"
    assert connect in lines


@pytest.mark.parametrize("prop", ["wire-type", "type"])
@_NEAREST_STRAP_CASES
def test_a_property_name_is_not_read_as_the_layer_type(
    tmp_path, monkeypatch, prop, pg_layer, nearest, stack, setup, power
):
    layout = (
        "LAYER {name}\n"
        f'  PROPERTY {prop} "upper routing" ;\n'
        "  TYPE ROUTING ;\nEND {name}\n"
    )

    lines = _floorplan_lines(
        tmp_path,
        monkeypatch,
        pg_layer=pg_layer,
        stack=stack,
        setup=setup,
        power=power,
        layouts={nearest: layout},
    )

    connect = f"add_pdn_connect -grid {{macro_u_sram}} -layers {{{pg_layer} {nearest}}}"
    assert connect in lines


@pytest.mark.parametrize("quote", ['"', ""])
@_NEAREST_STRAP_CASES
def test_a_property_value_does_not_close_the_layer(
    tmp_path, monkeypatch, quote, pg_layer, nearest, stack, setup, power
):
    """`end <name>` among a property's words closes no block, quoted or not."""
    layout = (
        "LAYER {name}\n"
        f"  PROPERTY start {pg_layer} end {quote}{nearest}{quote} ;\n"
        "  TYPE ROUTING ;\nEND {name}\n"
    )

    lines = _floorplan_lines(
        tmp_path,
        monkeypatch,
        pg_layer=pg_layer,
        stack=stack,
        setup=setup,
        power=power,
        layouts={nearest: layout},
        preamble=(
            "PROPERTYDEFINITIONS\n  LAYER start STRING ;\n  LAYER end STRING ;\n"
            "END PROPERTYDEFINITIONS\n"
        ),
    )

    connect = f"add_pdn_connect -grid {{macro_u_sram}} -layers {{{pg_layer} {nearest}}}"
    assert connect in lines


@pytest.mark.parametrize("value", ['"rev#2"', "rev#2", '"BEGINEXT"', "BEGINEXT"])
@_NEAREST_STRAP_CASES
def test_layer_property_keeps_the_nearest_strap(
    tmp_path, monkeypatch, value, pg_layer, nearest, stack, setup, power
):
    lines = _floorplan_lines(
        tmp_path,
        monkeypatch,
        pg_layer=pg_layer,
        stack=stack,
        setup=setup,
        power=power,
        preamble=(
            "PROPERTYDEFINITIONS\n  LAYER revision STRING ;\nEND PROPERTYDEFINITIONS\n"
        ),
        layouts={
            nearest: "LAYER {name}\n"
            f"  PROPERTY revision {value} ;\n"
            "  TYPE ROUTING ;\nEND {name}\n"
        },
        postamble='BEGINEXT "vendor"\nENDEXT\n',
    )

    assert (
        f"add_pdn_connect -grid {{macro_u_sram}} -layers {{{pg_layer} {nearest}}}"
        in lines
    )


@pytest.mark.parametrize(
    "statement",
    [
        'PROPERTY intended-use "local mesh" ;',
        'PROPERTY use "local mesh" ;',
        'PROPERTY target "PORT" use signal ;',
        "PROPERTY target PORT use signal ;",
        'PROPERTY revision "rev#2" ;',
        "PROPERTY revision rev#2 ;",
    ],
)
def test_a_property_is_not_read_as_the_pin_use(tmp_path, monkeypatch, statement):
    """A misread ground `USE` drops that pin's supply layer from the grid."""
    ground = "USE GROUND ;\n    PORT\n      LAYER "

    lines = _floorplan_lines(
        tmp_path,
        monkeypatch,
        pg_layer="Metal2",
        stack=_SG13G2_STACK,
        setup=_setup_sg13g2_success_env,
        power={"preset": "sg13g2"},
        preamble=(
            "PROPERTYDEFINITIONS\n  PIN revision STRING ;\nEND PROPERTYDEFINITIONS\n"
        ),
        macro_edit=(
            f"{ground}Metal2 ;",
            f"{statement}\n    {ground}Metal3 ;",
        ),
    )

    for layer in ("Metal2", "Metal3"):
        connect = (
            f"add_pdn_connect -grid {{macro_u_sram}} -layers {{{layer} TopMetal1}}"
        )
        assert connect in lines
