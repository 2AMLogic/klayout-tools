"""Issue #12499 against the real engine: ``klt sta`` delivers one SDF for two
OpenSTA sessions that stamp different wall-clock seconds.

``tests/test_sdf_date.py`` covers both producers with a stubbed engine. This
module is the ``live_openroad`` half: it keeps the bytes OpenSTA itself wrote,
so the comparison is with the real header and cannot pass on a same-second run.
"""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from klayout_tools import sdf_date
from klayout_tools.post_route_sta import run_sta
from klayout_tools.sdf_time_unit import convert_sdf_text
from test_post_route_sta import (
    _LIVE_ONLY,
    _propagated_constraints,
    _write_clock_fixtures,
    _write_request,
)
from test_sdf_date import _FIXED, _changed_lines
from test_sdf_time_unit import _sha256

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@_LIVE_ONLY
@pytest.mark.parametrize("unit", [None, "1ps"])
def test_live_engine_exports_agree_across_wall_clock_seconds(
    tmp_path, monkeypatch, unit
):
    paths = _write_clock_fixtures(tmp_path)
    engine_files: list[str] = []
    deliver = sdf_date.deliver

    def keeping_the_engine_file(path, export, error_cls):
        engine_files.append(Path(path).read_text(encoding="utf-8"))
        deliver(path, export, error_cls)

    monkeypatch.setattr(sdf_date, "deliver", keeping_the_engine_file)
    request = {
        "def": paths["buffered.def"],
        "spef": paths["buffered.spef"],
        "sdf": True,
        "pdk": {"cell_library": "sky130_fd_sc_hd", "corner": "tt_025C_1v80"},
        "constraints": _propagated_constraints(propagated_clock=True),
        **({} if unit is None else {"sdf_time_unit": unit}),
    }
    request_path = _write_request(tmp_path / "request.json", request)

    def run(name: str) -> tuple[str, str]:
        report = run_sta(
            request_path, pdk_variant="sky130A", work_dir=str(tmp_path / name)
        )
        (sdf,) = (tmp_path / name).glob("*.sdf")
        assert report["sdf"]["content_hash"] == _sha256(sdf)
        return sdf.read_text(encoding="utf-8"), report["sdf"]["content_hash"]

    first = run("first")
    time.sleep(1.1)  # the engine's DATE has one-second resolution
    second = run("second")

    # The engine wrote two files that differ, and only in their DATE line.
    assert len(engine_files) == 2
    (stamps,) = _changed_lines(*engine_files)
    assert all(line.startswith(' (DATE "') for line in stamps)
    assert first == second
    for written in engine_files:
        same_export = written if unit is None else convert_sdf_text(written, unit)[0]
        (changed,) = _changed_lines(same_export, first[0])
        assert changed == (changed[0], f' (DATE "{_FIXED}")')
        assert changed[0].startswith(' (DATE "')
