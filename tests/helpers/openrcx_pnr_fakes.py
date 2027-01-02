"""A stubbed ``klt place-and-route`` whose ``post_route_spef`` pass runs
OpenRCX (issue #12654).

Layered on ``test_place_and_route``'s stubbed stages. The fake OpenRCX run
writes a name-mapped SPEF, as ``write_spef`` does, whose capacitances are the
number on the rules file's first line. The fake timing session reads back the
SPEF its script names: the slack it reports is a function of those
capacitances, and its correlation counts are the script's own net list against
the linked design's nets.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import extract as extract_module
from klayout_tools import place_and_route
from klayout_tools._openroad_input_mounts import tcl_words
from test_place_and_route import (
    _setup_success_env,
    _stub_merge_with_pdk_layer_map,
    _stub_openroad_success,
)

#: Design-side net names, and the same names as OpenRCX escapes them.
NETS = ("clk", "data[0]", "u_sub/w")

#: The default output directory, which a second run may reuse.
ARTIFACTS = Path(".klt") / "place-and-route"


def write_rules(path: Path, capacitance: float, note: str = "") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"{capacitance}\n{note}", encoding="utf-8")
    return path


def pdk_rules(tmp_path: Path, name: str, variant: str = "sky130A") -> Path:
    """Where the stubbed install keeps the rules file ``name``."""
    librelane = tmp_path / "install" / variant / "libs.tech" / "librelane"
    return librelane / f"rules.openrcx.{variant}.{name}"


@dataclass
class Engine:
    """What the stubbed engine is told to do, and the scripts it ran."""

    design_nets: tuple[str, ...] = NETS
    #: Nets OpenRCX writes; ``None`` writes no SPEF at all.
    spef_nets: tuple[str, ...] | None = NETS
    fail: bool = False
    scripts: list[str] = field(default_factory=list)
    extract_calls: list = field(default_factory=list)

    def ran(self, suffix: str) -> int:
        return sum(name.endswith(suffix) for name in self.scripts)

    def _openrcx(self, lines: list[str]):
        if self.fail:
            return fake_completed(
                returncode=1, stdout="[ERROR RCX-0487] No RC model read!\n"
            )
        words = [list(tcl_words(line)) for line in lines]
        (extract,) = [w for w in words if w[:1] == ["extract_parasitics"]]
        rules = Path(extract[extract.index("-ext_model_file") + 1])
        cap = float(rules.read_text(encoding="utf-8").splitlines()[0])
        if self.spef_nets is not None:
            escaped = [re.sub(r"(\W)", r"\\\1", net) for net in self.spef_nets]
            spef = ['*SPEF "ieee 1481-1999"', "*DIVIDER /", "*NAME_MAP"]
            spef += [f"*{i} {net}" for i, net in enumerate(escaped, 1)]
            spef.append("*PORTS")
            for i in range(1, len(escaped) + 1):
                spef += [f"*D_NET *{i} {cap}", "*END"]
            Path(words[-1][1]).write_text("\n".join(spef) + "\n", encoding="utf-8")
        declared = len(self.design_nets)
        return fake_completed(stdout=f"klt-openrcx-design {declared} gcd\n")

    def _timing(self, lines: list[str], metrics_path: str):
        words = [list(tcl_words(line)) for line in lines if "klt_" not in line]
        (spef_path,) = [w[1] for w in words if w[:1] == ["read_spef"]]
        spef = Path(spef_path).read_text(encoding="utf-8")
        caps = [float(c) for c in re.findall(r"^\*D_NET \S+ (\S+)", spef, re.M)]
        for word in (w for w in words if w[:1] == ["write_sdf"]):
            Path(word[-1]).write_text("(DELAYFILE)\n", encoding="utf-8")
        (named,) = [x for x in lines if x.startswith("set klt_spef_nets")]
        names = re.findall(r"\{([^}]*)\}", named)
        both = len(set(names) & set(self.design_nets))
        Path(metrics_path).write_text(
            json.dumps({"timing__setup__ws": -sum(caps), "timing__setup__tns": 0.0}),
            encoding="utf-8",
        )
        return fake_completed(
            stdout="\n".join(
                [
                    place_and_route._SPEF_NET_CHECK_BEGIN,
                    f"{both} {len(names)}",
                    f"{both} {len(self.design_nets)}",
                    place_and_route._SPEF_NET_CHECK_END,
                    place_and_route._SETUP_VIOLATIONS_BEGIN,
                    place_and_route._SETUP_VIOLATIONS_END,
                    place_and_route._HOLD_VIOLATIONS_BEGIN,
                    place_and_route._HOLD_VIOLATIONS_END,
                ]
            )
        )

    def install(self, monkeypatch) -> None:
        base = place_and_route.subprocess.run

        def fake_run(cmd, **kwargs):
            if cmd[:2] == ["openroad", "-version"]:
                return base(cmd, **kwargs)
            name = os.path.basename(cmd[-1])
            self.scripts.append(name)
            lines = Path(cmd[-1]).read_text(encoding="utf-8").splitlines()
            if name.startswith("openrcx_"):
                return self._openrcx(lines)
            if name.endswith("_route_spef.tcl"):
                return self._timing(lines, cmd[-2])
            return base(cmd, **kwargs)

        patch_openroad_run(monkeypatch, fake_run)

        def klt_extract(*args, **kwargs):
            self.extract_calls.append(args)
            Path(kwargs["spef_output"]).write_text("*D_NET clk 9.0\n")
            return {"parasitics": {"nets": [{"net": net} for net in NETS]}}

        monkeypatch.setattr(extract_module, "run_extract", klt_extract)


def openrcx_env(tmp_path, monkeypatch, **overrides) -> tuple[str, Engine]:
    """A stubbed request with OpenRCX selected; an override of ``None`` leaves
    that field out."""
    (tmp_path / ".git").mkdir(exist_ok=True)
    fields = {
        "post_route_spef": True,
        "post_route_spef_engine": "openrcx",
        **overrides,
    }
    request_path = _setup_success_env(
        tmp_path,
        monkeypatch,
        **{key: value for key, value in fields.items() if value is not None},
    )
    _stub_openroad_success(monkeypatch)
    _stub_merge_with_pdk_layer_map(monkeypatch)
    engine = Engine()
    engine.install(monkeypatch)
    return request_path, engine
