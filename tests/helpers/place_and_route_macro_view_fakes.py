"""Shared fakes for the ``request.macro_views`` tests (issues #11141, #11290).

``test_place_and_route``'s fake PDK install and stubbed OpenROAD, plus a
layer that acts out ``write_abstract_lef``/``write_timing_model`` with the
file shapes OpenROAD 26Q3-1510 writes live (the Liberty ``area`` attribute
with no ``;``, no power pins), and the per-corner timing-model session
stood in for whole. Consumed by ``test_place_and_route_macro_views.py``,
``test_place_and_route_timing_models.py`` and the utilization-search
regressions.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from pathlib import Path

from helpers.subprocess_fakes import fake_completed, patch_openroad_run
from klayout_tools import place_and_route
from test_place_and_route import (
    _TCL_PATH_WORD,
    _base_request,
    _decode_tcl_path,
    _make_pdk_install,
    _setup_success_env,
    _stub_merge_def_to_gds,
    _stub_openroad_success,
    _stub_openroad_success_with_post_route_spef,
    _stub_run_extract_for_post_route_spef,
)

#: The run corner, and a second one ``_setup`` ships when a sweep names it.
CORNERS = ["tt_025C_1v80", "ss_100C_1v60"]
#: The sweep's own order: the shipped decks, sorted, as `list_lib_corners`
#: lists them -- so `timing_models[]` and `corners[]` share it.
SWEPT = sorted(CORNERS)
#: A request sweeping both.
SWEEP = {
    "cell_library": "sky130_fd_sc_hd",
    "corner": CORNERS[0],
    "sweep_corners": CORNERS,
}

_VIEW_COMMANDS = ("write_abstract_lef", "write_timing_model")
#: A per-corner timing-model session's script (issue #11290).
_TIMING_SCRIPT_RE = re.compile(r"pnr_.+_timing_.+\.tcl$")

#: A further signal pin for the LEF, which no model will declare.
_LEF_EXTRA_PIN = "  PIN spare\n    DIRECTION INPUT ;\n    USE SIGNAL ;\n  END spare\n"

#: The abstract LEF as ``write_abstract_lef`` writes it: the signal pins, and
#: the power pins ``write_timing_model`` leaves out of the Liberty model.
_LEF = """\
VERSION 5.8 ;
MACRO gcd
  SIZE 96.31 BY 96.31 ;
  PIN clk
    DIRECTION INPUT ;
    USE SIGNAL ;
    PORT
      LAYER met1 ;
        RECT 0 0 100 100 ;
    END
  END clk
  PIN z
    DIRECTION OUTPUT ;
    USE SIGNAL ;
    PORT
      LAYER met1 ;
        RECT 0 0 100 100 ;
    END
  END z
  PIN VPWR
    DIRECTION INOUT ;
    USE POWER ;
  END VPWR
  PIN VGND
    DIRECTION INOUT ;
    USE GROUND ;
  END VGND
END gcd
END LIBRARY
"""


def _lib(library: str, cell: str = "gcd") -> str:
    """The timing model as ``write_timing_model`` writes it: every table a
    scalar (predefined, so no template to resolve), the ``area`` attribute
    unterminated, and no ``pg_pin`` groups."""
    return f"""\
library ({library}) {{
  comment : "";
  delay_model : table_lookup;
  time_unit : "1ns";
  capacitive_load_unit (1,pF);
  cell ("{cell}") {{
    area : 4267.827
    is_macro_cell : true;
    pin("clk") {{
      direction : input;
      clock : true;
      capacitance : 0.0066;
    }}
    pin("z") {{
      direction : output;
      capacitance : 0.0;
      timing() {{
        related_pin : "clk";
        timing_sense : non_unate;
        timing_type : rising_edge;
        cell_rise(scalar) {{ values("0.28301"); }}
        cell_fall(scalar) {{ values("0.30014"); }}
        rise_transition(scalar) {{ values("0.05000"); }}
        fall_transition(scalar) {{ values("0.05000"); }}
      }}
    }}
  }}
}}
"""


def _stub_view_writers(
    monkeypatch,
    *,
    stamp: bool = False,
    write: bool = True,
    lef: str = _LEF,
    lib=_lib,
    omit: str | None = None,
) -> list[tuple[str, str]]:
    """Act out the view commands of whichever script the installed fake just
    ran. ``stamp`` gives every file header text unique to that write; ``write``
    false reports success without writing anything, ``omit`` without writing
    the files of that one command. ``lef``/``lib`` are the file texts. Returns
    ``(script, command)``.

    A per-corner timing-model session is stood in for here entirely: the
    shared stage fake classifies scripts by stage, and this one is none."""
    base_fake_run = place_and_route.subprocess.run
    calls: list[tuple[str, str]] = []
    serial = itertools.count()

    def act_out(script: Path) -> None:
        lines = script.read_text().splitlines()
        # Marked on the `library` line, which finishing a model keeps.
        source = (
            "SPEF"
            if any(line.startswith("read_spef ") for line in lines)
            else "estimate"
        )
        for line in lines:
            command = line.split(" ", 1)[0]
            if command not in _VIEW_COMMANDS:
                continue
            calls.append((script.name, command))
            if not write or command == omit:
                continue
            path = Path(_decode_tcl_path(re.findall(_TCL_PATH_WORD, line)[-1]))
            run = next(serial)
            if command == "write_abstract_lef":
                header = f"# written by run {run}\n" if stamp else ""
                path.write_text(header + lef)
            else:
                library = re.search(r"-library_name (\S+)", line)[1]
                header = (
                    f'  date : "run {run}";\n  comment : "run {run}";\n'
                    if stamp
                    else ""
                )
                text = lib(library).replace(") {\n", f") {{ /* {source} */\n", 1)
                path.write_text(
                    text.replace('  comment : "";\n', f'  comment : "";\n{header}')
                )

    def fake_run(cmd, **kwargs):
        script = Path(cmd[-1])
        if cmd[:2] != ["openroad", "-version"] and _TIMING_SCRIPT_RE.match(script.name):
            act_out(script)
            Path(cmd[-2]).write_text("{}\n", encoding="utf-8")
            return fake_completed(returncode=0)
        completed = base_fake_run(cmd, **kwargs)
        if cmd[:2] != ["openroad", "-version"]:
            act_out(script)
        return completed

    patch_openroad_run(monkeypatch, fake_run)
    return calls


def _setup(
    tmp_path,
    monkeypatch,
    *,
    stamp: bool = False,
    write: bool = True,
    lef: str = _LEF,
    lib=_lib,
    omit: str | None = None,
    **overrides,
) -> tuple[str, list[tuple[str, str]]]:
    request_path = _setup_success_env(tmp_path, monkeypatch, **overrides)
    # The fake install ships the base corner; a sweep names more, so ship those.
    for corner in _base_request(**overrides)["pdk"].get("sweep_corners") or []:
        _make_pdk_install(tmp_path / "install", "sky130A", corner=corner)
    if overrides.get("post_route_spef"):
        _stub_openroad_success_with_post_route_spef(monkeypatch)
        _stub_run_extract_for_post_route_spef(monkeypatch)
    else:
        _stub_openroad_success(monkeypatch)
    _stub_merge_def_to_gds(monkeypatch)
    return request_path, _stub_view_writers(
        monkeypatch, stamp=stamp, write=write, lef=lef, lib=lib, omit=omit
    )


def _stage_dir(tmp_path) -> Path:
    return tmp_path / ".klt" / "place-and-route"


def _timing_script(tmp_path, corner: str) -> Path:
    return _stage_dir(tmp_path) / f"pnr_gcd_timing_{corner}.tcl"


def _commit(tmp_path, report: dict) -> str:
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    return str(path)


def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _drifted(result: dict) -> list[tuple[str, str | None]]:
    return [(c["field"], c.get("file")) for c in result["checks"] if not c["match"]]


def _timing_model(tmp_path, corner: str, source: str) -> dict:
    """The ``timing_models[]`` record of a model that passed its check."""
    lib = _stage_dir(tmp_path) / "gcd.timing_models" / f"gcd__{corner}.lib"
    return {
        "corner": corner,
        "lib": {"path": str(lib), "content_hash": _sha(lib)},
        "parasitics_source": source,
        "liberty_check": {"status": "pass", "finding_count": 0, "findings": []},
    }
