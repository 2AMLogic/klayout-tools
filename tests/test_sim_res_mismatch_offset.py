"""The ``res_mismatch_offset`` report-level warning (issue #11914).

IHP-Open-PDK v0.3.0 draws the poly resistors' ``r3_cmc`` sigma counts as
``gauss(1, 1, ...)``, so they are centred one sigma off the nominal
``res_<corner>`` value; v.0.4.0 draws ``agauss(0, 1, ...)`` under the same
section names. The fixtures below copy those two element-line shapes (CI has no
PDK).
"""

import json
import re
import subprocess

import pytest

from klayout_tools import sim, sim_model_warnings

CODE = "res_mismatch_offset"

#: ``(sw_mman, nsmm)`` as each release writes them on the ``r3_cmc`` element.
V030 = ("1", "'gauss(1, 1, (mm_ok != 1 ? 0 : 1))'")
V040 = ("'(mm_ok != 1 ? 0 : 1)'", "'agauss(0, 1, (mm_ok != 1 ? 0 : 1))'")
#: ``resistors_mod.lib`` of v0.3.0, what a plain ``res_<corner>`` includes.
NOMINAL = ("0", "1")

NETLIST = (
    "V1 a 0 1\nXR1 a 0 0 rhigh w=0.5u l=0.96u\nXR2 a 0 0 rhigh w=0.5u l=0.96u\n.end\n"
)


def _resistors(shape, subckts=("rsil", "rhigh")):
    switch, draw = shape
    return "".join(
        f".subckt {name} 1 2 bn\n"
        ".param w=0.5e-6 l=0.5e-6 mm_ok=1\n"
        f"NR1 1 bn 2 dt rmod_{name} L=l W=w\n"
        "+trise=0\n"
        f"+sw_mman={switch}\n"
        f"+nsmm_rsh={draw} ; number of standard deviations for rsh\n"
        f"+nsmm_w={draw}\n"
        f"+nsmm_l={draw}\n"
        f".ends {name}\n"
        for name in subckts
    )


def _pdk(tmp_path, mismatch_shape):
    """A minimal ihp-sg13g2 install whose ``res_*_mismatch`` sections include
    resistor models of ``mismatch_shape``."""
    models = tmp_path / "pdk" / "ihp-sg13g2" / "libs.tech" / "ngspice" / "models"
    models.mkdir(parents=True)
    (tmp_path / "pdk" / "ihp-sg13g2" / "libs.tech" / "klayout").mkdir()
    (models / "resistors_mod.lib").write_text(_resistors(NOMINAL))
    (models / "resistors_mod_mismatch.lib").write_text(_resistors(mismatch_shape))
    sections = ""
    for corner in ("typ", "bcs"):
        sections += (
            f".LIB res_{corner}\n.include resistors_mod.lib\n.ENDL res_{corner}\n"
            f".LIB res_{corner}_mismatch\n.include resistors_mod_mismatch.lib\n"
            f".ENDL res_{corner}_mismatch\n"
        )
    (models / "cornerRES.lib").write_text(sections)
    return tmp_path / "pdk"


def _request(
    tmp_path, sections, *, shape=V030, netlist=NETLIST, lib=True, **request_extra
):
    root = _pdk(tmp_path, shape)
    (tmp_path / "body.spice").write_text(netlist)
    models = {"pdk": "ihp-sg13g2", "pdk_root": str(root)}
    if lib:
        models["lib"] = "libs.tech/ngspice/models/cornerRES.lib"
    request = {
        "netlist": "body.spice",
        "models": models,
        "analysis": {"kind": "op"},
        **request_extra,
    }
    if sections:
        request["corners"] = {"process": sections}
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def _offsets(report):
    return [d for d in report.get("diagnostics", []) if d["code"] == CODE]


def _dry_run(path):
    return sim.run_sim(str(path), dry_run=True, backend="local")


def _monte_carlo(**extra):
    return {"monte_carlo": {"n": 2, "seed": 1, "vary": "mismatch", **extra}}


@pytest.mark.parametrize(
    "request_extra",
    [{}, _monte_carlo(), _monte_carlo(instances={"exclude": ["xr1"]})],
    ids=["no-monte-carlo", "monte-carlo", "monte-carlo-instances"],
)
def test_v030_mismatch_section_warns(tmp_path, request_extra):
    report = _dry_run(_request(tmp_path, ["res_typ_mismatch"], **request_extra))

    (warning,) = _offsets(report)
    assert warning["severity"] == "warning"
    assert "around 1, not 0" in warning["message"]
    assert "rsil/rhigh" in warning["message"]
    assert [
        (row["subckt"], row["terms"], row["mean"]) for row in warning["elements"]
    ] == [
        ("rsil", ["nsmm_rsh", "nsmm_w", "nsmm_l"], 1.0),
        ("rhigh", ["nsmm_rsh", "nsmm_w", "nsmm_l"], 1.0),
    ]
    for row in warning["elements"]:
        assert row["file"] == (
            "$PDK_ROOT/ihp-sg13g2/libs.tech/ngspice/models/resistors_mod_mismatch.lib"
        )
        assert row["line"] > 1
    assert str(tmp_path) not in json.dumps(warning)


@pytest.mark.parametrize(
    ("sections", "shape"),
    [
        (["res_typ"], V030),
        (["res_bcs"], V030),
        (["res_typ_mismatch"], V040),
        (["res_typ_mismatch", "res_bcs_mismatch"], V040),
    ],
    ids=["plain-typ", "plain-bcs", "v040-typ", "v040-both"],
)
def test_nominal_section_and_v040_model_do_not_warn(tmp_path, sections, shape):
    report = _dry_run(
        _request(
            tmp_path,
            sections,
            shape=shape,
            **_monte_carlo(instances={"exclude": ["xr1"]}),
        )
    )

    assert _offsets(report) == []


def test_corners_sharing_a_model_file_report_each_element_once(tmp_path):
    report = _dry_run(
        _request(tmp_path, ["res_typ", "res_typ_mismatch", "res_bcs_mismatch"])
    )

    (warning,) = _offsets(report)
    assert [row["subckt"] for row in warning["elements"]] == ["rsil", "rhigh"]


@pytest.mark.parametrize(
    ("section", "expected"), [("res_typ_mismatch", 1), ("res_typ", 0)]
)
def test_a_lib_card_in_the_netlist_is_read(tmp_path, section, expected):
    lib = (
        tmp_path / "pdk" / "ihp-sg13g2" / "libs.tech" / "ngspice" / "models"
    ) / "cornerRES.lib"
    netlist = f".lib {lib} {section}\n{NETLIST}"

    report = _dry_run(_request(tmp_path, None, netlist=netlist, lib=False))

    assert len(_offsets(report)) == expected


def test_other_sections_are_not_walked(tmp_path):
    """A run selecting no ``res_*_mismatch`` section opens no library for this
    check: an offset element behind another section name is not read."""
    other = tmp_path / "other.lib"
    other.write_text(f".LIB tt\n{_resistors(V030)}.ENDL tt\n")

    elements = sim_model_warnings.scan_resistor_offsets(
        [sim.CornerPoint(process="tt", supply_v={}, temperature_c=27.0)],
        str(other),
        lambda ref: ref,
    )

    assert elements == ()


def test_the_report_of_a_real_run_carries_the_warning(tmp_path, monkeypatch):
    real_run = subprocess.run
    decks = []

    def fake_run(cmd, *args, **kwargs):
        if "-o" not in cmd:
            return real_run(cmd, *args, **kwargs)
        with open(cmd[cmd.index("-o") + 1], "w", encoding="utf-8") as handle:
            handle.write("")
        deck = next(c for c in cmd if str(c).endswith(".cir"))
        with open(deck, encoding="utf-8") as handle:
            text = handle.read()
        include = re.search(r"^\.include (\S+)", text, re.MULTILINE).group(1)
        with open(include, encoding="utf-8") as handle:
            decks.append(handle.read())
        return subprocess.CompletedProcess(cmd, 0, "** ngspice-99\n", "")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)

    report = sim.run_sim(str(_request(tmp_path, ["res_typ_mismatch"])), backend="local")

    assert len(_offsets(report)) == 1
    # Read, never patched: the netlist dispatched is the request's own.
    assert decks == [NETLIST]


@pytest.mark.parametrize(
    ("code", "drawn"),
    [
        ("N1 a b m sw_mman=1 nsmm_rsh='gauss(1, 1, 1)'", [("nsmm_rsh", 1.0)]),
        ("N1 a b m sw_mman = 1 NSMM_W = {AGAUSS(-2, 1, 1)}", [("nsmm_w", -2.0)]),
        ("N1 a b m sw_mman=1 nsmm_l='agauss(0.0, 1, 1)'", []),
        ("N1 a b m sw_mman=0 nsmm_rsh='gauss(1, 1, 1)'", []),
        ("N1 a b m sw_mman='0' nsmm_rsh='gauss(1, 1, 1)'", []),
        ("N1 a b m nsmm_rsh='gauss(1, 1, 1)'", []),
        ("N1 a b m sw_mman=1 nsmm_rsh=1", []),
        ("N1 a b m sw_mman=1 nsmm_rsh='gauss(centre, 1, 1)'", []),
        ("N1 a b m sw_mman=1 nsmm_rsh='gauss(1, 1)'", [("nsmm_rsh", 1.0)]),
    ],
)
def test_offset_draws(code, drawn):
    assert sim_model_warnings.offset_draws(code) == drawn


def test_codes_are_selectable_diagnostic_codes():
    assert CODE in sim_model_warnings.CODES
    assert set(sim_model_warnings.CODES) <= sim.DIAGNOSTIC_CODES
