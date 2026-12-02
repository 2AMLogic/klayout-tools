"""Signoff validation and grading of the manifest's power port edge band."""

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff import SignoffError, build_tier_report
from test_signoff import _manifest, _port_item, _write


@pytest.mark.parametrize(
    "edge_band",
    [float("inf"), float("-inf"), float("nan"), 10**400],
    ids=["inf", "-inf", "nan", "oversized-int"],
)
def test_power_ports_edge_band_rejects_non_finite_and_oversized(edge_band):
    """Issue #8708: an edge band with no finite float representation is a
    field-level manifest error raised before grading -- never echoed into a
    report as `Infinity`/`NaN`, never a raw `OverflowError`."""
    with pytest.raises(SignoffError, match=r"power_ports\.edge_band_um"):
        build_tier_report(_manifest(power_ports={"edge_band_um": edge_band}))


@pytest.mark.parametrize(
    "edge_band", [True, False, -0.1, -1], ids=["True", "False", "-0.1", "-1"]
)
def test_power_ports_edge_band_rejects_boolean_and_negative(edge_band):
    with pytest.raises(SignoffError, match=r"power_ports\.edge_band_um"):
        build_tier_report(_manifest(power_ports={"edge_band_um": edge_band}))


@pytest.mark.parametrize("edge_band", [None, 0, 0.0], ids=["null", "int-zero", "0.0"])
def test_power_ports_edge_band_null_or_zero_keeps_the_default(tmp_path, edge_band):
    item = _port_item(tmp_path, {"edge_band_um": edge_band})

    assert item["status"] == "met"
    policy = item["citation"]["power_delivery"]["power_ports"]["policy"]
    assert policy["edge_band_um"] == 0.0
    assert policy["source"] == "manifest"


def test_cli_oversized_edge_band_int_exits_one_json_error(tmp_path, capsys):
    """Issue #8708: an integer too large for a float is a plain JSON token the
    strict file reader admits, so it reaches the policy validator through the
    CLI and must leave via the ordinary JSON error envelope, not a traceback."""
    path = _write(
        tmp_path, "manifest.json", _manifest(power_ports={"edge_band_um": 10**400})
    )

    exit_code = main(["signoff", "--manifest", path, "--format", "json"])

    assert exit_code == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    err = json.loads(captured.err)
    assert err["error"]["command"] == "signoff"
    assert "power_ports.edge_band_um" in err["error"]["message"]
