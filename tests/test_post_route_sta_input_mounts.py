"""``klt sta`` hands a container launcher a request-supplied
SPEF, with the DEF and macro LEF it already announced (issue #10205).

Layout under test, a request kept apart from its inputs::

    work/
      design/top.def, views/sram_8x8.lef, ext/top.spef   # the inputs
      sta/request.json                                   # the request

``request.spef`` (a path, or a per-interconnect-corner map) resolves against
the request directory like a macro LEF does, and unlike the SPEF of
``klt place-and-route``'s timing session it is not beside any output. Run
from ``work/sta`` its directory is under no mount a container wrapper has, so
every OpenROAD launch must name it in ``KLT_OPENROAD_INPUT_FILES`` -- the
engine otherwise stops at ``read_spef`` with ``cannot read file``, even when
the DEF and LEF are visible.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import _openroad_engine as engine
from klayout_tools import _openroad_input_mounts as mounts
from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import (
    _MACRO_LEF,
    _base_request,
    _make_pdk_install,
    _spef_text,
    _stub_openroad_matrix,
    _write,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CORNERS = ("tt_025C_1v80", "ss_100C_1v60")


def _read_spef_path(script_path: str) -> str:
    """The ``read_spef`` path in a generated script."""
    text = Path(script_path).read_text(encoding="utf-8")
    line = next(line for line in text.splitlines() if line.startswith("read_spef "))
    return list(mounts.tcl_words(line))[1]


def _sibling_layout(tmp_path, monkeypatch, spef) -> Path:
    """Build the layout above, with ``spef`` as the request's ``spef`` field
    (relative to ``work/sta``); returns ``work``."""
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    for corner in _CORNERS:
        _make_pdk_install(install_root, "sky130A", corner=corner)
    monkeypatch.setenv("PDK_ROOT", str(install_root))

    work = tmp_path / "work"
    sta = work / "sta"
    for directory in (sta, work / "design", work / "views"):
        directory.mkdir(parents=True)
    _write(work / "design" / "top.def", "# fake routed def\n")
    _write(work / "views" / "sram_8x8.lef", _MACRO_LEF)
    for relative in [spef] if isinstance(spef, str) else spef.values():
        target = (sta / relative).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        _write(target, _spef_text())
    request = _base_request(
        pdk={"cell_library": "sky130_fd_sc_hd", "corners": list(_CORNERS)},
        spef=spef,
        macros=[{"cell": "sram_8x8", "lef": "../views/sram_8x8.lef"}],
        **{"def": "../design/top.def"},
    )
    _write_request(sta / "request.json", request)
    return work


def _record_launch_inputs(monkeypatch) -> dict[str, list[str]]:
    """Wrap the stubbed engine launch: each script path -> the files
    ``KLT_OPENROAD_INPUT_FILES`` carried for it."""
    launches: dict[str, list[str]] = {}
    stubbed = engine.Popen

    def popen(argv, **kwargs):
        value = kwargs["env"].get(mounts.INPUT_FILES_ENV)
        launches[argv[-1]] = (value or "").split("\n")
        return stubbed(argv, **kwargs)

    monkeypatch.setattr(engine, "Popen", popen)
    return launches


@pytest.mark.parametrize(
    "spef",
    ["../ext/top.spef", {"min": "../ext_min/min.spef", "max": "../ext_max/max.spef"}],
    ids=["scalar", "per-corner-map"],
)
def test_sibling_spef_file_is_handed_to_the_launcher(tmp_path, monkeypatch, spef):
    work = _sibling_layout(tmp_path, monkeypatch, spef)
    _stub_openroad_matrix(monkeypatch)
    launches = _record_launch_inputs(monkeypatch)
    monkeypatch.chdir(work / "sta")

    result = run_sta("request.json")

    assert result["status"] == "ok"
    # One launch per Liberty corner (and per interconnect corner of a map).
    assert len(launches) == len(_CORNERS) * (1 if isinstance(spef, str) else len(spef))
    for script, files in launches.items():
        assert str(work / "design" / "top.def") in files, script
        assert str(work / "views" / "sram_8x8.lef") in files, script
        assert _read_spef_path(script) in files, script
    expected = {
        str((work / "sta" / relative).resolve())
        for relative in ([spef] if isinstance(spef, str) else spef.values())
    }
    assert {_read_spef_path(script) for script in launches} == expected
