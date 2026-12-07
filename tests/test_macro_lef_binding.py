"""A vendor LEF can supply a master instantiated under a different netlist name."""

import hashlib
import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route as pnr
from klayout_tools import post_route_sta as sta
from test_place_and_route import _setup_success_env as setup_pnr
from test_place_and_route import _stage_script, _write_macro_lef_with_power_pins
from test_place_and_route import _stub_openroad_success as stub_pnr
from test_post_route_sta import _setup_verilog_success_env as setup_sta
from test_post_route_sta import _stub_openroad_success as stub_sta

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

# The pin shares the master's name. Its END, FOREIGN, comments, and line
# endings must survive the rewrite, even when followed by another named block.
LEF = b"""VERSION 5.8 ;
MACRO X  # vendor abstract
  CLASS BLOCK ;
  FOREIGN X 0 0 ;
  SIZE 5 BY 5 ;
  PIN X
    USE POWER ;
    PORT
      LAYER met1 ;
      RECT 0 0 1 1 ;
    END
  END X
END X  # macro
END LIBRARY
""".replace(b"\n", b"\r\n")


def setup_request(tmp_path, monkeypatch, verb, cell):
    source = tmp_path / "vendor.lef"
    source.write_bytes(LEF)
    macro = {"lef": source.name}
    if cell is not None:
        macro["cell"] = cell
    if verb == "pnr":
        macro.update(instance="u_bank", x_um=10, y_um=20)
        request = setup_pnr(
            tmp_path, monkeypatch, target_stage="floorplan", macros=[macro]
        )
        netlist = tmp_path / "gcd_synth.v"
        script = Path(_stage_script(request, "floorplan"))
        stub_pnr(monkeypatch, stages=("floorplan",))
        top = "gcd"
    else:
        request = setup_sta(tmp_path, monkeypatch, macros=[macro])
        netlist = tmp_path / "top.v"
        script = tmp_path / ".klt" / "sta" / "sta_top.tcl"
        stub_sta(monkeypatch)
        top = "top"
    netlist.write_text(
        f"module {top}(input clk);\n  {cell or 'X'} u_bank ();\nendmodule\n"
    )
    return request, source, script


@pytest.mark.parametrize(
    "verb,run", [("pnr", pnr.run_place_and_route), ("sta", sta.run_sta)]
)
@pytest.mark.parametrize("cell", ["Y", "X", None])
def test_macro_lef_read_at_link(tmp_path, monkeypatch, verb, run, cell):
    (tmp_path / ".git").mkdir()
    request, source, script = setup_request(tmp_path, monkeypatch, verb, cell)
    report = run(request)
    assert report["status"] == "ok"
    assert report["macros"][0]["lef"] == str(source)
    assert source.read_bytes() == LEF
    assert report["macros"][0]["cell"] == (cell or "X")
    if cell == "Y":
        (binding,) = report["provenance"]["derived_macro_lefs"]
        assert binding["scope"] == "repo"
        effective = tmp_path / binding["path"]
        assert effective.name == binding["filename"]
        assert effective.parent == script.parent and effective != source
        data = effective.read_bytes()
        assert data == LEF.replace(b"MACRO X", b"MACRO Y").replace(
            b"END X  # macro", b"END Y  # macro"
        )
        assert binding["content_hash"] == "sha256:" + hashlib.sha256(data).hexdigest()
        assert (binding["lef_master"], binding["cell"]) == ("X", "Y")
    else:
        assert not list(script.parent.rglob("*.lef"))
        assert "derived_macro_lefs" not in report["provenance"]
        effective = source
    lines = script.read_text().splitlines()
    link = next(i for i, line in enumerate(lines) if line.startswith("link_design "))
    assert [line for line in lines[:link] if line.startswith("read_lef ")][-1].endswith(
        str(effective)
    )


@pytest.mark.parametrize(
    "verb,run,error",
    [
        ("pnr", pnr.run_place_and_route, pnr.PlaceAndRouteError),
        ("sta", sta.run_sta, sta.PostRouteStaError),
    ],
)
def test_missing_master_names_declared_lef_and_binding(
    tmp_path, monkeypatch, verb, run, error
):
    request, _, _ = setup_request(tmp_path, monkeypatch, verb, None)
    patch_openroad_run(
        monkeypatch,
        lambda *args, **kwargs: fake_completed(
            returncode=1,
            stdout="[ERROR ORD-2013] instance u_bank LEF master Y not found.",
        ),
    )
    with pytest.raises(error) as raised:
        run(request)
    message = str(raised.value)
    assert "MACRO 'X'" in message
    assert "netlist module 'Y'" in message and "bind" in message and "cell" in message


def test_instances_share_one_bound_master(tmp_path, monkeypatch):
    request, source, script = setup_request(tmp_path, monkeypatch, "pnr", "Y")
    request_path = Path(request)
    fields = json.loads(request_path.read_text())
    (first,) = fields["macros"]
    fields["macros"] += [
        dict(first, instance="u_bank2"),
        dict(first, cell="Z", instance="u_bank3"),
    ]
    request_path.write_text(json.dumps(fields))
    (tmp_path / "gcd_synth.v").write_text(
        "module gcd(input clk);\n Y u_bank ();\n Y u_bank2 ();\n"
        " Z u_bank3 ();\nendmodule\n"
    )
    report = pnr.run_place_and_route(request)
    bindings = report["provenance"]["derived_macro_lefs"]
    assert [binding["cell"] for binding in bindings] == ["Y", "Z"]
    lines = script.read_text().splitlines()
    for binding in bindings:
        assert lines.count(f"read_lef {script.parent / binding['filename']}") == 1
    assert source.read_bytes() == LEF


def test_alias_cannot_shadow_another_declared_lef_master(tmp_path):
    first = {"instance": "u1", "cell": "Y", "lef": "X.lef", "x_um": 0, "y_um": 0}
    (tmp_path / "X.lef").write_bytes(LEF)
    (tmp_path / "Y.lef").write_text("MACRO Y\n  SIZE 3 BY 2 ;\nEND Y\nEND LIBRARY\n")
    with pytest.raises(pnr.PlaceAndRouteError, match="different LEFs.*'Y'"):
        pnr._validate_macros(
            [first, dict(first, instance="u2", lef="Y.lef")], str(tmp_path)
        )


@pytest.mark.parametrize("cell", [None, "", 17, "Y\nZ"])
def test_invalid_explicit_cell(tmp_path, cell):
    (tmp_path / "vendor.lef").write_bytes(LEF)
    with pytest.raises(sta.PostRouteStaError, match=r"request\.macros\[0\]\.cell"):
        sta._validate_macros([{"lef": "vendor.lef", "cell": cell}], str(tmp_path))


def test_power_pin_layer_lookup_uses_the_vendor_master(tmp_path):
    _write_macro_lef_with_power_pins(
        tmp_path / "X.lef", macro_name="X", pg_layer="met3"
    )
    entry = {"instance": "u1", "cell": "Y", "lef": "X.lef", "x_um": 0, "y_um": 0}
    (macro,) = pnr._validate_macros([entry], str(tmp_path))
    assert macro["power_ground_layers"] == ["met3"]
