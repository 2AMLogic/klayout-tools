"""Reading a pre-#8390 Monte Carlo shard map without writing it, and the
fingerprint scheme every new map and checkpoint records (issue #11555):
``--attach <batch-shards.json> --collect-partial --adopt-legacy-fingerprint``,
where the flag does not apply, and what a hash mismatch says about the
scheme. The campaign fixture is :mod:`helpers.legacy_fingerprint_campaign`.
"""

from __future__ import annotations

import json

import pytest

from helpers.legacy_fingerprint_campaign import (
    CHECKPOINTED,
    FAILED,
    RETAINED,
    Fleet,
    bytes_of,
    legacy_campaign,
    passed,
    units,
)
from klayout_tools import sim
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_legacy_fingerprint as legacy
from klayout_tools.sim import SimError
from klayout_tools.sim_checkpoint_file import (
    FINGERPRINT_SCHEME,
    FINGERPRINT_SCHEME_KEY,
    LEGACY_FINGERPRINT_SCHEME,
)
from test_sim_batch_complete_resume import _mc_request

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

MISMATCH = "resume_fingerprint_mismatch"


def _attach(campaign, **flags):
    return sim.run_sim(
        campaign.path,
        artifacts_dir=str(campaign.artifacts),
        attach_job_id=str(campaign.map_path),
        collect_partial=True,
        **flags,
    )


@pytest.mark.parametrize("flag", [True, False])
def test_partial_attach_reports_verified_units_and_writes_nothing(
    tmp_path, monkeypatch, capsys, flag
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    before = bytes_of(campaign)
    launches = campaign.fleet.launches()

    if not flag:
        with pytest.raises(SimError) as err:
            _attach(campaign)
        assert err.value.code == MISMATCH and legacy.FLAG in str(err.value)
        assert bytes_of(campaign) == before
        return
    report = _attach(campaign, adopt_legacy_fingerprint=True)

    # An attach reads the fleet alone: every done shard is verified there.
    assert passed(report) == sorted(units(campaign, CHECKPOINTED + RETAINED))
    lost = {c["corner_id"] for c in report["corners"] if c["status"] != "pass"}
    assert lost == set(units(campaign, FAILED))
    assert campaign.fleet.uploads == [] and campaign.fleet.launches() == launches
    assert bytes_of(campaign) == before
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert block["stored_fingerprint"] == campaign.stored
    assert block["current_fingerprint"] == campaign.current_fingerprint()
    assert block["fingerprint_scheme"] == FINGERPRINT_SCHEME
    assert block["stored_fingerprint_scheme"] == LEGACY_FINGERPRINT_SCHEME
    assert sorted(block["verified_units"]) == sorted(
        units(campaign, CHECKPOINTED + RETAINED)
    )
    assert block["unverified_units"] == []
    assert "left as written" in capsys.readouterr().err


def test_partial_attach_lists_a_unit_whose_evidence_disagrees_apart(
    tmp_path, monkeypatch
):
    def mutate(corner, point):
        if point.sample_index == 4:
            corner["monte_carlo"]["seed"] += 1

    campaign = legacy_campaign(tmp_path, monkeypatch, mutate=mutate)
    before = bytes_of(campaign)

    report = _attach(campaign, adopt_legacy_fingerprint=True)

    disagreeing = campaign.units[0][4]
    done = set(units(campaign, CHECKPOINTED + RETAINED))
    assert passed(report) == sorted(done - {disagreeing})
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert block["unverified_units"] == [
        {"corner_id": disagreeing, "reason": legacy.OTHER_SEEDS}
    ]
    assert sorted(block["verified_units"]) == sorted(done - {disagreeing})
    assert campaign.fleet.uploads == [] and bytes_of(campaign) == before


# --- where the flag does not apply ---------------------------------------------


def test_the_flag_is_refused_where_nothing_can_be_adopted(tmp_path, monkeypatch):
    campaign = legacy_campaign(tmp_path, monkeypatch)

    with pytest.raises(SimError) as bare:
        sim.run_sim(
            campaign.path,
            artifacts_dir=str(campaign.artifacts),
            adopt_legacy_fingerprint=True,
        )
    assert bare.value.code == "adopt_legacy_requires_resume"
    with pytest.raises(SimError) as plain:
        sim.run_sim(
            campaign.path,
            artifacts_dir=str(campaign.artifacts),
            attach_job_id=str(campaign.map_path),
            adopt_legacy_fingerprint=True,
        )
    # A plain attach may launch a shard the map must then record.
    assert plain.value.code == MISMATCH and "needs --collect-partial" in str(
        plain.value
    )


def test_the_flag_does_not_apply_to_deck_requests(tmp_path):
    (tmp_path / "deck.spice").write_text("* deck\n.end\n")
    path = tmp_path / "decks.json"
    path.write_text(
        json.dumps(
            {
                "backend": "batch",
                "decks": [{"id": "d", "deck": "deck.spice", "outputs": []}],
            }
        )
    )

    with pytest.raises(SimError) as err:
        sim.run_sim(
            str(path),
            artifacts_dir=str(tmp_path / "o"),
            resume=True,
            adopt_legacy_fingerprint=True,
        )
    assert err.value.code == "adopt_legacy_requires_corners"


# --- the scheme is recorded and named ------------------------------------------


def test_new_maps_and_checkpoints_record_their_fingerprint_scheme(
    tmp_path, monkeypatch
):
    fleet = Fleet(monkeypatch)
    path = _mc_request(tmp_path)
    artifacts = tmp_path / "artifacts"
    fleet.fail_uploads = {3}  # one shard fails, so the run keeps its state

    sim.run_sim(path, artifacts_dir=str(artifacts), resume=True)

    for name in (sb.BATCH_SHARDS_FILENAME, "checkpoint.json"):
        document = json.loads((artifacts / name).read_text())
        assert document[FINGERPRINT_SCHEME_KEY] == FINGERPRINT_SCHEME


def test_an_unrecorded_scheme_matching_the_current_hash_opens_as_before(tmp_path):
    """A non-Monte Carlo request hashed the same before schemes were recorded,
    so its map needs no scheme to resume."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "fingerprint": "fp-same",
                "hosts": 2,
                "shards": [{"index": 0, "job_id": "klt-sim-a", "units_sha256": "aa"}],
            }
        )
    )

    manifest = sb._ShardManifest.open(str(tmp_path), "fp-same", hosts=2, resume=True)

    assert manifest.prior["0"]["job_id"] == "klt-sim-a"
    assert manifest._location[FINGERPRINT_SCHEME_KEY] is None  # a rewrite keeps it so


@pytest.mark.parametrize(
    ("recorded", "expected"),
    [
        (2, "written under fingerprint scheme 2, this client computes scheme 1"),
        (None, "records no fingerprint scheme"),
        (1, "a fingerprinted input changed"),
    ],
)
def test_a_mismatch_names_the_scheme_case(tmp_path, recorded, expected):
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    document = {
        "schema_version": 1,
        "fingerprint": "fp-old",
        "hosts": 2,
        "shards": [{"index": 0, "job_id": "klt-sim-a", "units_sha256": "aa"}],
    }
    if recorded is not None:
        document[FINGERPRINT_SCHEME_KEY] = recorded
    path.write_text(json.dumps(document))

    with pytest.raises(SimError) as err:
        sb._ShardManifest.open(str(tmp_path), "fp-new", hosts=2, resume=True)

    assert err.value.code == MISMATCH
    assert "fingerprint: map fp-old, request fp-new" in str(err.value)
    assert expected in str(err.value)


def test_partial_attach_leaves_an_unstarted_looking_shard_and_checkpoint_alone(
    tmp_path, monkeypatch
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    document = campaign.read_map()
    document["shards"][0]["state"] = "launching"  # though its job is done
    campaign.map_path.write_text(json.dumps(document))
    before = bytes_of(campaign)

    report = campaign.run(
        resume=True,  # as `options.resume` would: a checkpoint lifecycle
        attach_job_id=str(campaign.map_path),
        collect_partial=True,
        adopt_legacy_fingerprint=True,
    )

    assert set(campaign.units[0]) <= set(passed(report))
    assert bytes_of(campaign) == before
    assert campaign.fleet.uploads == [] and campaign.fleet.launches() == 0
