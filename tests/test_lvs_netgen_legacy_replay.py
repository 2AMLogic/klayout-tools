"""A Netgen report written before the source route replays on its own route
(issue #8306).

``tests/fixtures/lvs_legacy_netgen_report`` holds a report written by the
build just ahead of #8306 (see its README), not one trimmed from a current
report: its serialized-SPICE compare calls the clean buffer a ``mismatch``,
while the source route calls it a ``match``. ``klt lvs --check --rerun`` must
therefore replay it on the serialized route, or the build's own improvement is
reported as drift.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from klayout_tools import lvs_netgen
from klayout_tools.cli import main
from klayout_tools.decks import deck_content_hash, get_extraction_deck
from klayout_tools.lvs import check_lvs_report, rerun_lvs_report, run_lvs
from test_lvs_layout_form_netgen import (
    MINI_NETGEN_SETUP,
    _buf_gate_request,
    _write,
    netgen_info,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

FIXTURE = Path(__file__).parent / "fixtures" / "lvs_legacy_netgen_report"
#: The Netgen the fixture's verdict (one ``net.unmatched``) was recorded with.
FIXTURE_NETGEN = (1, 5, 133)
#: The pre-#8306 Sky130 deck recorded in the historical report.
FIXTURE_DECK_HASH = (
    "sha256:a12234d5571813c9f89b3dc0ff8d2a42600ea72276c29cef92b4985e4ab0f20b"
)


@pytest.fixture
def tmp_path(tmp_path: Path) -> Path:
    (tmp_path / ".git").mkdir()
    return tmp_path


@pytest.fixture
def legacy_report(tmp_path: Path) -> Path:
    for name in ("layout.spice", "ref.v", "buf_lib.spice", "setup.tcl"):
        shutil.copy(FIXTURE / name, tmp_path / name)
    text = (FIXTURE / "report.json").read_text(encoding="utf-8")
    return Path(_write(tmp_path / "report.json", text.replace("@DIR@", str(tmp_path))))


@pytest.fixture
def netgen_routes(monkeypatch) -> list[str]:
    """A stand-in Netgen that records which inputs each run script loads."""
    routes: list[str] = []
    real_run = subprocess.run
    monkeypatch.setattr(lvs_netgen.shutil, "which", lambda c: "/opt/netgen")

    def fake_run(cmd, *args, **kwargs):
        if cmd[0] != "/opt/netgen":
            return real_run(cmd, *args, **kwargs)
        script = Path(cmd[-1])
        routes.append(
            "direct" if "readnet verilog" in script.read_text() else "serialized"
        )
        script.with_name("comp.out").write_text(
            "Final result: Circuits match uniquely.\n"
        )
        return subprocess.CompletedProcess(cmd, 0, "Netgen 1.5.316 compiled\n", "")

    monkeypatch.setattr(lvs_netgen.subprocess, "run", fake_run)
    return routes


def test_legacy_report_is_a_pre_route_report(legacy_report):
    report = json.loads(legacy_report.read_text(encoding="utf-8"))
    (source,) = report["provenance"]["pin_order_sources"]
    assert "sha256" not in source and "includes" not in source
    assert report["status"] == "mismatch" and report["error_count"] == 1
    # The saved inputs still match. The packaged Sky130 deck has changed.
    checked = check_lvs_report(str(legacy_report))
    assert checked["status"] == "drifted"
    checks = {check["field"]: check for check in checked["checks"]}
    assert {field: check["match"] for field, check in checks.items()} == {
        "environment.layout_sha256": True,
        "environment.reference_sha256": True,
        "provenance.deck.content_hash": False,
    }
    deck = checks["provenance.deck.content_hash"]
    assert deck["expected"] == FIXTURE_DECK_HASH
    assert deck["actual"] == deck_content_hash("sky130")


def test_legacy_report_is_replayed_on_the_route_that_wrote_it(
    legacy_report, netgen_routes
):
    rerun_lvs_report(str(legacy_report))
    assert netgen_routes == ["serialized"]


def test_a_report_from_the_source_route_is_replayed_on_it(tmp_path, netgen_routes):
    req, _ = _buf_gate_request(tmp_path, engine="netgen", setup=MINI_NETGEN_SETUP)
    report = run_lvs(json.dumps(req))
    (source,) = report["provenance"]["pin_order_sources"]
    assert len(source["sha256"]) == 64
    saved = _write(tmp_path / "saved.json", json.dumps(report))
    assert rerun_lvs_report(saved)["drift"] == []
    assert netgen_routes == ["direct", "direct"]


def test_legacy_report_replays_with_only_deck_drift_on_real_netgen(
    legacy_report, capsys
):
    _, version = netgen_info()
    if version != FIXTURE_NETGEN:
        pytest.skip("the fixture's verdict was recorded with netgen 1.5.133")
    args = ["lvs", "--check", str(legacy_report), "--rerun", "--format", "json"]
    assert main(args) == 3
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "drifted"
    committed = json.loads(legacy_report.read_text(encoding="utf-8"))
    # Issue #12083: the fixture's MOS devices all sit in the buffer `top`
    # instantiates, which the old top-circuit-only body check never read. The
    # replay inspects them, and says so as drift.
    body = committed["body_verification"]
    assert replay["drift"] == [
        {
            "field": "body_verification.inspected_count",
            "committed": 0,
            "fresh": 4,
        },
        {
            "field": "body_verification.reason",
            "committed": body["reason"],
            "fresh": None,
        },
        {
            "field": "body_verification.status",
            "committed": "unchecked",
            "fresh": "verified",
        },
        {
            "field": "device_classes",
            "committed": committed["device_classes"],
            "fresh": list(get_extraction_deck("sky130").device_classes),
        },
        {
            "field": "provenance.deck.content_hash",
            "committed": FIXTURE_DECK_HASH,
            "fresh": deck_content_hash("sky130"),
        },
    ]
    # The replay reproduced the old verdict; it did not take the new route's.
    assert replay["fresh"]["status"] == "mismatch"
    assert replay["fresh"]["error_count"] == 1
