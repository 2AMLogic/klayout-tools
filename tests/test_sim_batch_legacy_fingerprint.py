"""``klt sim --resume --adopt-legacy-fingerprint`` recovers a Monte Carlo
shard map and checkpoint written before #8390 keyed the drawn seeds, when the
retained evidence shows they belong to this request (issue #11555). Without
the flag such a map is still refused, now naming the scheme. The campaign
fixture is :mod:`helpers.legacy_fingerprint_campaign`.
"""

from __future__ import annotations

import inspect
import json

import pytest

from helpers.legacy_fingerprint_campaign import (
    CHECKPOINTED,
    FAILED,
    RETAINED,
    all_units,
    bytes_of,
    legacy_campaign,
    passed,
    units,
)
from klayout_tools import sim, sim_batch_shards, sim_checkpoint
from klayout_tools import sim_batch_legacy_fingerprint as legacy
from klayout_tools.sim import SimError
from klayout_tools.sim_checkpoint_file import (
    FINGERPRINT_SCHEME,
    FINGERPRINT_SCHEME_KEY,
    INIT_KEYED,
    LEGACY_FINGERPRINT_SCHEME,
)
from test_sim_checkpoint_mc_seed import (
    _BODY,
    LEGACY_MC_SEED42_FINGERPRINT,
    LEGACY_NON_MC_FINGERPRINT,
    _base,
    _mc,
)

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")

MISMATCH = "resume_fingerprint_mismatch"


def _fp(body, points, **scheme):
    return sim._checkpoint_fingerprint(
        netlist_path=body,
        models_lib=None,
        analysis={"type": "op"},
        measurements_spec=[],
        corner_points=points,
        timeout_s=1.0,
        engine="ngspice",
        **scheme,
    )


@pytest.fixture
def body(tmp_path):
    path = tmp_path / "body.cir"
    path.write_text(_BODY)
    return str(path)


def test_legacy_scheme_recomputes_the_pre_8390_hash(body):
    """The golden hashes ``test_sim_checkpoint_mc_seed`` pinned on a pre-#8390
    commit, reproduced under :data:`LEGACY_FINGERPRINT_SCHEME`."""
    assert (
        _fp(body, _mc(42), fingerprint_scheme=LEGACY_FINGERPRINT_SCHEME)
        == LEGACY_MC_SEED42_FINGERPRINT
    )
    assert (
        _fp(body, _base(), fingerprint_scheme=LEGACY_FINGERPRINT_SCHEME)
        == LEGACY_NON_MC_FINGERPRINT
        == _fp(body, _base())
    )
    assert _fp(body, _mc(42)) != LEGACY_MC_SEED42_FINGERPRINT


def _run_fingerprint(tmp_path, body, **inputs):
    """The run's own :class:`RunFingerprint` over ``inputs``, as ``run_sim``
    builds it, for a deck that includes nothing."""
    defaults = {
        name: parameter.default
        for name, parameter in inspect.signature(
            sim_checkpoint._checkpoint_fingerprint
        ).parameters.items()
        if parameter.default is not inspect.Parameter.empty
    }
    for keyed_later in ("netlist_closure", "snapshot", "fingerprint_scheme"):
        del defaults[keyed_later]
    required = dict(
        analysis={"type": "op"},
        measurements_spec=[],
        timeout_s=1.0,
        engine="ngspice",
    )
    return sim_checkpoint.resume_fingerprint(
        {}, {**required, **defaults, **inputs}, local=True, pdk_root=None
    )


def test_a_changed_model_library_ends_the_recognition(tmp_path, body):
    lib = tmp_path / "models.lib"
    lib.write_text("* models\n.end\n")
    points = _mc(42)
    inputs = dict(netlist_path=body, models_lib=str(lib), corner_points=points)

    current = _run_fingerprint(tmp_path, body, **inputs)
    old_map = {"fingerprint": current.legacy()}
    assert legacy.is_legacy(old_map, current)
    assert current.legacy() != current()

    lib.write_text("* edited\n.end\n")
    again = _run_fingerprint(tmp_path, body, **inputs)

    assert not legacy.is_legacy(old_map, again)


def test_a_request_without_drawn_seeds_is_never_legacy(tmp_path, body):
    """Without a Monte Carlo schedule the two schemes hash alike, so a map that
    differs only in init lines (a client before #11270) is not adopted."""
    inputs = dict(netlist_path=body, models_lib=None, corner_points=_base())
    older = _run_fingerprint(tmp_path, body, **inputs)
    current = _run_fingerprint(tmp_path, body, **inputs, ngspice_init=("set x=1",))

    assert current() != older()
    assert current.legacy() is None
    assert not legacy.is_legacy({"fingerprint": older()}, current)


# --- --resume with the flag ---------------------------------------------------


def test_resume_adopts_map_and_checkpoint_and_runs_only_what_must_run(
    tmp_path, monkeypatch, capsys
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    reused = units(campaign, CHECKPOINTED + RETAINED)
    outstanding = units(campaign, FAILED)
    assert sorted(reused + outstanding) == all_units(campaign)

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert report["status"] == "pass" and passed(report) == all_units(campaign)
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(outstanding)
    assert campaign.fleet.launches() == 1
    assert report["environment"]["resume"]["resumed_corners"] == len(reused)
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert block["stored_fingerprint"] == campaign.stored
    assert block["current_fingerprint"] == campaign.current_fingerprint()
    assert block["fingerprint_scheme"] == FINGERPRINT_SCHEME
    assert block["stored_fingerprint_scheme"] == LEGACY_FINGERPRINT_SCHEME
    # Nothing ties this checkpoint to the map's jobs, so they are read again.
    assert sorted(block["verified_units"]) == sorted(reused)
    assert block["unverified_units"] == []
    assert "so it is adopted under the current one" in capsys.readouterr().err


def test_the_adoption_is_recorded_in_the_state_an_unfinished_resume_leaves(
    tmp_path, monkeypatch
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    campaign.fleet.fail_uploads = {1}  # the replacement job fails too

    unfinished = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert passed(unfinished) == sorted(units(campaign, CHECKPOINTED + RETAINED))
    current = unfinished["environment"]["remote"]["legacy_fingerprint"][
        "current_fingerprint"
    ]
    document = campaign.read_map()
    assert document["fingerprint"] == current != campaign.stored
    assert document[FINGERPRINT_SCHEME_KEY] == FINGERPRINT_SCHEME
    assert document[legacy.ADOPTED_KEY] == {
        "fingerprint": campaign.stored,
        "fingerprint_scheme": LEGACY_FINGERPRINT_SCHEME,
    }
    checkpoint = json.loads(campaign.checkpoint_path.read_text())
    assert checkpoint["fingerprint"] == current
    assert checkpoint[FINGERPRINT_SCHEME_KEY] == FINGERPRINT_SCHEME
    # Written before #11270: the digest the map verified lets the file name
    # the request, and the fingerprint it now carries keys the init lines.
    assert checkpoint[INIT_KEYED] is True
    assert checkpoint["request_sha256"] == sim_batch_shards.resume_request_sha256(
        json.loads(open(campaign.path).read())
    )


def test_a_repeat_resume_needs_no_flag_and_loses_no_completed_unit(
    tmp_path, monkeypatch
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    campaign.fleet.fail_uploads = {1}
    campaign.run(resume=True, adopt_legacy_fingerprint=True)
    uploads = campaign.fleet.uploaded_ids()

    report = campaign.run(resume=True)

    assert report["status"] == "pass" and passed(report) == all_units(campaign)
    assert sorted(campaign.fleet.uploaded_ids()[len(uploads) :]) == sorted(
        units(campaign, FAILED)
    )
    assert not campaign.map_path.exists()  # a finished sweep drops its map
    # The adoption outlives the invocation that made it.
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert block["stored_fingerprint"] == campaign.stored


def test_without_the_flag_a_legacy_map_is_refused_before_any_change(
    tmp_path, monkeypatch
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    before = bytes_of(campaign)

    with pytest.raises(SimError) as err:
        campaign.run(resume=True)

    assert err.value.code == MISMATCH
    assert legacy.LEGACY_SCHEME in str(err.value) and legacy.FLAG in str(err.value)
    assert campaign.fleet.uploads == [] and campaign.fleet.launches() == 0
    assert bytes_of(campaign) == before


@pytest.mark.parametrize("reason", [legacy.NO_EVIDENCE, legacy.OTHER_SEEDS])
def test_resume_runs_units_without_matching_worker_evidence_again(
    tmp_path, monkeypatch, reason
):
    missing = reason == legacy.NO_EVIDENCE
    shard, at = (3, 2) if missing else (0, 4)

    def mutate(corner, point):
        if point.sample_index == (17 if missing else 4):
            if missing:
                del corner["monte_carlo"]["process_seed"]
            else:
                corner["monte_carlo"]["seed"] += 1

    campaign = legacy_campaign(tmp_path, monkeypatch, mutate=mutate, attributed=missing)
    # Sample 17 sits in the checkpoint; sample 4 on a shard this resume harvests.
    unverified = {campaign.units[shard][at]}
    campaign.fleet.fail_uploads = {1}  # the first replacement job fails

    report = campaign.run(resume=True, adopt_legacy_fingerprint=True)

    # Only the outstanding and the unverified units were submitted; the first
    # replacement job fails, so three of them stay unrun in this invocation.
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(
        units(campaign, FAILED) + list(unverified)
    )
    assert set(units(campaign, CHECKPOINTED + RETAINED)) - unverified <= set(
        passed(report)
    )
    assert set(all_units(campaign)) - set(passed(report)) <= set(
        units(campaign, FAILED) + list(unverified)
    )
    assert report["environment"]["resume"]["resumed_corners"] == 24
    block = report["environment"]["remote"]["legacy_fingerprint"]
    assert {row["corner_id"] for row in block["unverified_units"]} == unverified
    assert all(row["reason"] == reason for row in block["unverified_units"])
    assert set(units(campaign, RETAINED)) - unverified <= set(block["verified_units"])
    assert unverified.isdisjoint(block["verified_units"])
    # The checkpoint's verdict rides the map's adoption record.
    record = campaign.read_map().get(legacy.ADOPTED_KEY, {})
    assert record.get(legacy.CHECKPOINT_EXCLUDED_KEY) == (
        {campaign.units[shard][at]: reason} if missing else None
    )


# --- what the adoption refuses -------------------------------------------------


@pytest.mark.parametrize(
    ("missing", "expected", "names_flag"),
    [
        ("another seed", "submitted from a different request", False),
        ("a blocking map", "records no request digest", True),
    ],
)
def test_adoption_requires_evidence_of_the_drawn_seeds(
    tmp_path, monkeypatch, missing, expected, names_flag
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    if missing == "another seed":
        request = json.loads(open(campaign.path).read())
        request["monte_carlo"]["seed"] = 43  # the same corner ids, other draws
        open(campaign.path, "w").write(json.dumps(request))
    else:
        document = campaign.read_map()
        del document["request_sha256"], document["request_sections"]
        campaign.map_path.write_text(json.dumps(document))
    before = bytes_of(campaign)

    with pytest.raises(SimError) as err:
        campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert err.value.code == MISMATCH
    assert expected in str(err.value) and legacy.LEGACY_SCHEME in str(err.value)
    assert (legacy.FLAG in str(err.value)) is names_flag
    assert campaign.fleet.uploads == [] and campaign.fleet.launches() == 0
    assert bytes_of(campaign) == before


@pytest.mark.parametrize("changed", ["netlist", "measurement"])
def test_a_changed_fingerprinted_input_is_refused_as_before(
    tmp_path, monkeypatch, changed
):
    campaign = legacy_campaign(tmp_path, monkeypatch)
    if changed == "netlist":
        (tmp_path / "body.spice").write_text("* edited\nR1 a 0 2k\n.end\n")
    else:
        request = json.loads(open(campaign.path).read())
        request["measurements"][0]["expr"] = "v(out2)"
        open(campaign.path, "w").write(json.dumps(request))
    before = bytes_of(campaign)

    with pytest.raises(SimError) as err:
        campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert err.value.code == MISMATCH
    assert "records no fingerprint scheme" in str(err.value)
    assert campaign.fleet.uploads == [] and campaign.fleet.launches() == 0
    assert bytes_of(campaign) == before


def test_a_deck_with_a_transitive_include_is_refused_naming_the_closure(
    tmp_path, monkeypatch
):
    def with_include(tmp_path):
        (tmp_path / "deep.spice").write_text(".sub deep\n.ends\n")
        (tmp_path / "inc.spice").write_text(".include deep.spice\n")
        body = tmp_path / "body.spice"
        body.write_text(body.read_text() + ".include inc.spice\n")

    campaign = legacy_campaign(tmp_path, monkeypatch, prepare=with_include)
    before = bytes_of(campaign)

    with pytest.raises(SimError) as err:
        campaign.run(resume=True, adopt_legacy_fingerprint=True)

    assert err.value.code == MISMATCH
    assert "did not key the netlist .include closure" in str(err.value)
    assert campaign.fleet.uploads == [] and bytes_of(campaign) == before


# --- --batch-set -----------------------------------------------------------------


def test_a_batch_set_member_adopts_its_legacy_map(tmp_path, monkeypatch):
    from klayout_tools import sim_set

    artifacts = tmp_path / "req"  # the set's member directory for req.json
    campaign = legacy_campaign(tmp_path, monkeypatch, artifacts=artifacts)

    report = sim_set.run_sim_set(
        [campaign.path],
        outdir=str(tmp_path),
        resume=True,
        adopt_legacy_fingerprint=True,
    )

    assert report["requests"][0]["status"] == "pass"
    assert sorted(campaign.fleet.uploaded_ids()) == sorted(units(campaign, FAILED))
