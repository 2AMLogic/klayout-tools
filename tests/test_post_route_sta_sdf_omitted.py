"""``klt sta`` with ``sdf`` false or omitted writes no SDF (stubbed engine)."""

import json
from pathlib import Path

import pytest

from klayout_tools.post_route_sta import run_sta
from test_post_route_sta import _setup_success_env, _stub_openroad_success

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.mark.parametrize("sdf_value", [False, None])
def test_run_sdf_false_or_omitted_keeps_script_byte_identical(
    tmp_path, monkeypatch, sdf_value
):
    (tmp_path / "top.spef").write_text("*D_NET clk 0.01\n*END\n", encoding="utf-8")
    request_path = _setup_success_env(tmp_path, monkeypatch, spef="top.spef")
    _stub_openroad_success(monkeypatch, spef_check=(1, 1, 1, 1))
    baseline = run_sta(request_path)
    script = tmp_path / ".klt" / "sta" / "sta_top.tcl"
    baseline_tcl = script.read_bytes()

    request = json.loads(Path(request_path).read_text(encoding="utf-8"))
    request["sdf"] = sdf_value
    Path(request_path).write_text(json.dumps(request), encoding="utf-8")
    report = run_sta(request_path)

    assert script.read_bytes() == baseline_tcl
    # `engine_log.invocation_id` is unique per run by design; every other
    # field must match the request without `sdf` exactly.
    assert (
        report["engine_log"]["script_sha256"]
        == (baseline["engine_log"]["script_sha256"])
    )
    report.pop("engine_log")
    baseline.pop("engine_log")
    # The request documents differ, so their digests do (#11143).
    assert report["provenance"].pop("request_sha256") != baseline["provenance"].pop(
        "request_sha256"
    )
    assert report == baseline
    assert report["sdf"] is None
    assert not list((tmp_path / ".klt" / "sta").glob("*.sdf"))
