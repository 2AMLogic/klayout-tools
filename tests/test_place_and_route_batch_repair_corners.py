"""Verify repair corner names and Liberty digests before installing fleet artifacts."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route_batch import fake  # noqa: F401
from test_place_and_route_batch_async import _attach, _stage_root, _submit
from test_place_and_route_batch_single import _single
from test_place_and_route_corners import CORNERS

# ruff: noqa: F811 (the fake fixture is shared with the other batch tests)
pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.mark.parametrize("mode", ["blocking", "attach", "legacy_attach"])
@pytest.mark.parametrize("evidence", ["match", "different", "missing"])
def test_secondary_deck_checked_before_install(fake, tmp_path, mode, evidence):
    nominal, slow = CORNERS
    request_path = _single(
        fake,
        pdk={"corner": nominal, "repair_corners": [slow]},
        target_stage="place",
        constraints={"clock_port": "clk", "clock_period_ns": 2},
    )
    outputs = fake.default_outputs(nominal)
    report = json.loads(outputs["report.json"])
    report.update(stage_reached="place", timing_repair={"corners": CORNERS})
    if evidence != "missing":
        report["provenance"]["repair_decks"] = {
            slow: fake.deck_hash[slow] if evidence == "match" else "sha256:" + "0" * 64
        }
    outputs["report.json"] = json.dumps(report)
    fake.outputs[nominal] = outputs

    def collect():
        if mode != "blocking":
            manifest = _submit(request_path)["manifest_path"]
            receipt = json.loads(Path(manifest).read_text())
            assert receipt["repair_deck_hashes"] == {slow: fake.deck_hash[slow]}
            if mode == "legacy_attach":
                del receipt["repair_deck_hashes"]
                Path(manifest).write_text(json.dumps(receipt))
            else:
                (tmp_path / "install").rename(tmp_path / "moved-pdk")
            return _attach(request_path, manifest)
        return run_place_and_route(request_path, backend="batch")

    artifact = _stage_root(request_path) / "gcd_floorplan.odb"
    if evidence == "match":
        assert collect()["status"] == "ok"
        assert artifact.is_file()
    else:
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_text("previous run")
        with pytest.raises(PlaceAndRouteError, match=slow) as error:
            collect()
        assert error.value.code == "batch_deck_mismatch"
        assert artifact.read_text() == "previous run"


@pytest.mark.parametrize("missing_deck", ["nominal", "one_secondary", "all"])
def test_submit_records_each_available_repair_deck(fake, tmp_path, missing_deck):
    nominal, slow = CORNERS
    fast = "ff_n40C_1v95"
    request_path = _single(
        fake,
        pdk={"corner": nominal, "repair_corners": [slow, fast]},
        target_stage="cts",
        constraints={"clock_port": "clk", "clock_period_ns": 2},
    )
    install = tmp_path / "install"
    if missing_deck == "nominal":
        next(install.rglob(f"sky130_fd_sc_hd__{nominal}.lib")).unlink()
    elif missing_deck == "all":
        install.rename(tmp_path / "absent-pdk")
    manifest = Path(_submit(request_path)["manifest_path"])
    hashes = json.loads(manifest.read_text())["repair_deck_hashes"]
    assert hashes == ({} if missing_deck == "all" else {slow: fake.deck_hash[slow]})


@pytest.mark.parametrize("saved", [None, [], {"": "sha256:" + "0" * 64}, {"ss": "bad"}])
def test_attach_rejects_malformed_repair_digests_before_poll(fake, saved):
    request_path = _single(fake)
    manifest_path = Path(_submit(request_path)["manifest_path"])
    manifest = json.loads(manifest_path.read_text())
    manifest["repair_deck_hashes"] = saved
    manifest_path.write_text(json.dumps(manifest))
    fake.calls.clear()
    with pytest.raises(PlaceAndRouteError, match="repair_deck_hashes") as error:
        _attach(request_path, str(manifest_path))
    assert error.value.code == "par_manifest_invalid"
    assert fake.calls == []
