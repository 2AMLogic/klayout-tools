"""A PDK-free bench shaped like gf180mcu's ngspice deck, for the
``mismatch_sensitivity`` tests (issue #10179).

The library mirrors how ``sm141064.ngspice`` is built: a process section that
pulls in ``fets_mm``, whose device wrappers pass ``delvto``/``mulu0`` random
terms to one BSIM4 primitive each. Every number is invented -- the
coefficients and the model cards are not PDK data -- but the *shape* is the
real one, including a 6 V NMOS whose mobility coefficient is an explicit zero
and a native device whose wrapper passes no mismatch term at all. Real
ngspice runs it as written; the linear stand-in engine below lets the same
requests run without a simulator.
"""

from __future__ import annotations

import json
import math
import re
import subprocess
from pathlib import Path

from klayout_tools import sim

#: ``(par_vth, par_k, par_l, par_w)`` per wrapper, as written in :data:`LIB`.
COEFFICIENTS = {
    "nfet_06v0": (0.011, 0.0, 3e-7, -2e-7),
    "pfet_06v0": (0.012, 0.006, 2e-7, -3e-7),
}


def _wrapper(name: str) -> str:
    par_vth, par_k, par_l, par_w = COEFFICIENTS[name]
    return f"""\
.subckt {name} d g s b w=1e-5 l=7e-7 nf=1 m=1 par=1
.param par_vth={par_vth}
.param par_k={par_k}
.param par_l={par_l}
.param par_w={par_w}
.param par_leff='l-par_l'
.param par_weff='par*(w-par_w)'
.param p_sqrtarea='sqrt((par_leff)*(par_weff))'
.param var_k='0.7071*par_k*1e-06/p_sqrtarea'
.param mis_k='agauss(0,var_k,1)'
.param var_vth='0.7071*par_vth*1e-06/p_sqrtarea'
.param mis_vth='agauss(0,var_vth,1)'
m0 d g s b {name} delvto='mis_vth*sw_stat_mismatch' l=l m=m
+ mulu0='1-mis_k*sw_stat_mismatch' nf=nf w=w
.ends {name}
"""


LIB = f"""\
* PDK-free stand-in shaped like gf180mcu's sm141064.ngspice
.lib typical
.param mc_g='agauss(0,1,1)'
.model nfet_06v0 nmos level=54 version=4.5 toxe=1.52e-8
+ vth0='0.7+0.05*mc_g*sw_stat_global' u0=0.04
.model pfet_06v0 pmos level=54 version=4.5 toxe=1.52e-8 vth0=-0.9 u0=0.012
.model nfet_06v0_nvt nmos level=54 version=4.5 toxe=1.52e-8 vth0=0.1 u0=0.04
.lib 'sm141064.ngspice' fets_mm
.endl typical

.lib fets_mm
{_wrapper("nfet_06v0")}{_wrapper("pfet_06v0")}\
.subckt nfet_06v0_nvt d g s b w=1e-5 l=1.8e-6 nf=1 m=1 par=1
m0 d g s b nfet_06v0_nvt l=l m=m nf=nf w=w
.ends nfet_06v0_nvt
.endl fets_mm
"""

DESIGN = ".param sw_stat_global=0\n.param sw_stat_mismatch=0\n"

#: The flat design-owned fragment: three separately observable devices, one
#: of them written over a continuation line with an end-of-line comment.
DUT = """\
* flat design-owned fragment
XA da ga vdd vdd pfet_06v0 w=10u l=1u
XB db gb 0 0 nfet_06v0
+ w=10u l=1u $ the second device
XC dc gc 0 0 nfet_06v0_nvt w=10u l=2u
"""

TB = """\
* testbench body
.include dut.spice
{extra}
Vdd vdd 0 5
Vga ga 0 PULSE(5 3 1n 10p 10p 1 2)
Vda da 0 1
Vgb gb 0 PULSE(0 2 1n 10p 10p 1 2)
Vdb db 0 4
Vgc gc 0 PULSE(0 1 1n 10p 10p 1 2)
Vdc dc 0 2
"""

#: A body that switches the PDK's random variation *on*, to prove the request
#: still runs with none.
HOSTILE = ".param sw_stat_mismatch=1 sw_stat_global=1"

MEASUREMENTS = [
    {
        "name": f"i{tag}",
        "spice": f".meas tran i{tag} find i(vd{tag}) at=5n",
        "unit": "A",
    }
    for tag in "abc"
]


def expected_sigma(
    device: str, parameter: str, w: float, length: float, par: float = 1.0
) -> float:
    """The wrapper's one-device sigma, computed without the code under test."""
    par_vth, par_k, par_l, par_w = COEFFICIENTS[device]
    coefficient = par_vth if parameter == "delvto" else par_k
    return 0.7071 * coefficient * 1e-6 / math.sqrt((length - par_l) * par * (w - par_w))


def build(
    root: Path,
    *,
    block: dict | None = None,
    extra: str = "",
    dut: str = DUT,
    lib: str = LIB,
    tb: str = TB,
    **overrides,
) -> str:
    """Write the bench under ``root`` and return its request path."""
    tech = root / "pdk" / "gf180mcuD" / "libs.tech"
    (tech / "ngspice").mkdir(parents=True, exist_ok=True)
    (tech / "klayout").mkdir(exist_ok=True)
    (tech / "ngspice" / "sm141064.ngspice").write_text(lib, encoding="utf-8")
    (tech / "ngspice" / "design.ngspice").write_text(DESIGN, encoding="utf-8")
    (root / "dut.spice").write_text(dut, encoding="utf-8")
    (root / "tb.spice").write_text(tb.format(extra=extra), encoding="utf-8")
    document = {
        "netlist": "tb.spice",
        "engine": "ngspice",
        "models": {
            "pdk": "gf180mcuD",
            "pdk_root": str(root / "pdk"),
            "lib": "libs.tech/ngspice/sm141064.ngspice",
            "param_file": "libs.tech/ngspice/design.ngspice",
        },
        "corners": {"process": ["typical"], "temperature_c": [27, 85]},
        "analysis": {"kind": "tran", "args": "10p 5n"},
        "measurements": MEASUREMENTS,
        "options": {"timeout_s": 120},
        **overrides,
    }
    if block is not None:
        document["mismatch_sensitivity"] = block
    path = root / "request.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return str(path)


def readings(report: dict) -> dict[str, dict[str, float | None]]:
    """``corner_id -> {measurement: value}`` of a report."""
    return {
        corner["corner_id"]: {m["name"]: m["value"] for m in corner["measurements"]}
        for corner in report["corners"]
    }


#: The stand-in engine's reading per temperature: ``name -> (nominal,
#: {offset parameter: slope})``. Linear, so a central difference is exact.
LINEAR = {
    27: {
        "ia": (1.37e-4, {"klt_msens_xa_delvto": 2.4e-4, "klt_msens_xa_mulu0": 1.3e-4}),
        "ib": (-3.1e-4, {"klt_msens_xb_delvto": 5e-4, "klt_msens_xb_mulu0": -2.8e-4}),
        "ic": (-9e-5, {"klt_msens_xc_delvto": 7e-5}),
    },
    85: {
        "ia": (1.27e-4, {"klt_msens_xa_delvto": 2.1e-4, "klt_msens_xa_mulu0": 1.2e-4}),
        "ib": (-2.4e-4, {"klt_msens_xb_delvto": 4e-4, "klt_msens_xb_mulu0": -2.3e-4}),
        "ic": (-8e-5, {"klt_msens_xc_delvto": 6e-5}),
    },
}

_ALTER_RE = re.compile(r"^alterparam (\w+)=(\S+)$", re.MULTILINE)
_TEMP_RE = re.compile(r"^\.temp (\S+)$", re.MULTILINE)
_INCLUDE_RE = re.compile(r"^\.include\s+\"?([^\"\n]+?)\"?\s*$", re.MULTILINE)


def linear_engine(monkeypatch, decks: list[dict], *, drop=None) -> None:
    """Stand in for ``ngspice -b``: each unit's ``.meas`` log follows
    :data:`LINEAR` in the offsets its deck's ``alterparam`` rows carry.
    ``decks`` collects ``{temperature, offsets, netlist, text}`` per unit;
    ``drop(temperature, offsets)`` may name a measurement to leave out."""

    real_run = subprocess.run

    def fake_run(cmd, *args, **kwargs):
        if "-o" not in cmd:  # git and friends: not the engine
            return real_run(cmd, *args, **kwargs)
        deck_path = next(str(c) for c in cmd if str(c).endswith(".cir"))
        deck = Path(deck_path).read_text(encoding="utf-8")
        temperature = int(float(_TEMP_RE.search(deck).group(1)))
        offsets = {name: float(value) for name, value in _ALTER_RE.findall(deck)}
        netlist = _INCLUDE_RE.findall(deck)[-1]
        decks.append(
            {
                "temperature": temperature,
                "offsets": offsets,
                "netlist": netlist,
                "text": deck,
            }
        )
        skipped = drop(temperature, offsets) if drop else None
        lines = ["No. of Data Rows : 501"]
        for name, (nominal, slopes) in LINEAR[temperature].items():
            if name == skipped:
                continue
            value = nominal + sum(k * offsets.get(p, 0.0) for p, k in slopes.items())
            lines.append(f"{name}                  =  {value:.12e}")
        Path(cmd[cmd.index("-o") + 1]).write_text("\n".join(lines) + "\n", "utf-8")
        return subprocess.CompletedProcess(cmd, 0, "** ngspice-99\n", "")

    monkeypatch.setattr(sim.subprocess, "run", fake_run)
