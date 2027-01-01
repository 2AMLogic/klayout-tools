"""``klt sim --attach <shard map>`` for a split run under
``options.require_pdk_match`` without a ``models.pdk_expect`` pin (issue
#10900): the gate keys the submitting host's own PDK stamp into the resume
fingerprint the shard map was written with, so a stamp corrected on the host
used to leave the paid-for shard jobs unattachable through their map. Split
from ``test_sim_batch_pdk_match.py`` to stay under the per-file size limit;
the runs are the real ``run_sim`` over the fake fleet of ``test_sim_batch``."""

from __future__ import annotations

import hashlib
import json

import pytest

from helpers.pdk_install_fixtures import scrub_pdk_search_space
from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim, sim_batch_pdk
from klayout_tools import sim_batch as sb
from klayout_tools import sim_batch_shard_fingerprint as sbf
from test_sim_batch import (
    _batch_request,
    _capture,
    _corner_points,
    _FakeRunner,
    _install_fake_batch_transport,
    _measurements_spec,
    _pin_client_version,
    _sim_report,
    _status,
    _write_body,
    _write_request,
)

#: Two ``SOURCES`` texts for the host's own PDK tree; the fleet's workers
#: report the stamp the first one hashes to.
_MATCHING_TREE = "open_pdks abc\n"
_OTHER_TREE = "open_pdks xyz\n"


def _tree_sha(text: str) -> str:
    """The stamp a host derives from a local tree's ``SOURCES`` text."""
    return hashlib.sha256(text.strip().encode()).hexdigest()


_WORKER_SHA = _tree_sha(_MATCHING_TREE)


def _requirement(tree: str, *, variant="sky130A") -> dict:
    return {
        "variant": variant,
        "scheme": "sources-sha256",
        "stamp_sha256": _tree_sha(tree),
        "staged": False,
    }


def _host(monkeypatch, tmp_path, tree: str) -> None:
    """A host whose only PDK install is a ``sky130A`` tree with ``tree`` as
    its ``SOURCES`` text."""
    scrub_pdk_search_space(monkeypatch)
    variant = tmp_path / "pdkroot" / "sky130A"
    variant.joinpath("libs.tech").mkdir(parents=True, exist_ok=True)
    variant.joinpath("SOURCES").write_text(tree)
    monkeypatch.setenv("PDK_ROOT", str(variant.parent))


def _rewrite_sources(tmp_path, tree: str) -> None:
    tmp_path.joinpath("pdkroot", "sky130A", "SOURCES").write_text(tree)


def _fake_fleet(
    monkeypatch, tmp_path, *, worker_stamp: str | None, **worker_pdk
) -> _FakeRunner:
    """The fake transport under the real ``run_sim``: each job's report covers
    its own shard's units, and its worker leaves a ``worker_environment.json``
    reporting ``worker_stamp`` (``worker_pdk`` overrides other ``pdk`` fields)."""
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    pdk = json.loads(_capture())["pdk"]
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _pin_client_version(monkeypatch)

    def _run(argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            # A shard's corners are read positionally, so any distinct ids do.
            count = len(document["_explicit_points"])
            runner.outputs_by_job[job_id] = {
                "report.json": _sim_report(
                    corner_ids=tuple(f"tt_1.800_{i}" for i in range(count))
                ),
                "worker_environment.json": _capture(
                    pdk={**pdk, "stamp_sha256": worker_stamp, **worker_pdk}
                ),
            }
        return runner(argv, timeout_s)

    monkeypatch.setattr(sb, "_run_subprocess", _run)
    return runner


def _request(tmp_path, *, pin: str | None = None, gated: bool = True) -> str:
    """A two-unit ``batch`` request split into one unit per shard, under the
    gate unless ``gated`` is false."""
    _write_body(tmp_path)
    request = _batch_request(
        tmp_path,
        corners={"supply_v": {"vdd": [1.6, 1.8]}, "temperature_c": [27]},
        options={"require_pdk_match": True} if gated else {},
    )
    request["batch"]["max_units_per_job"] = 1  # one unit per shard
    if pin is not None:
        request["models"]["pdk_expect"] = {"stamp_sha256": pin}
    return str(_write_request(tmp_path, request))


def _submit(tmp_path, path):
    return sim.run_sim(path, submit_only=True, artifacts_dir=str(tmp_path / "art"))


def _attach(tmp_path, path, manifest):
    return sim.run_sim(
        path, attach_job_id=manifest, artifacts_dir=str(tmp_path / "art")
    )


def _codes(report: dict) -> list[str]:
    return [
        diagnostic["code"]
        for corner in report["corners"]
        for diagnostic in corner["diagnostics"]
    ]


def _launches(runner: _FakeRunner) -> int:
    return len(runner.argvs_matching("launch", "--apply"))


def _map(manifest: str) -> dict:
    with open(manifest, encoding="utf-8") as handle:
        return json.load(handle)


def _write_map(manifest: str, document: dict) -> bytes:
    with open(manifest, "w", encoding="utf-8") as handle:
        json.dump(document, handle)
    with open(manifest, "rb") as handle:
        return handle.read()


def test_attach_collects_once_the_host_stamp_matches_the_workers(
    tmp_path, monkeypatch, capsys
):
    """Issue #10900: the first attach withholds every corner (the host's stamp
    is not the workers'). Correcting the host's stamp does not make the map
    unattachable: the same ``--attach <map>`` collects every shard, grades
    against the host's current stamp and launches nothing."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    submitted = _submit(tmp_path, path)
    manifest = submitted["manifest_path"]
    assert len(submitted["shards"]) == 2
    launches = _launches(runner)
    assert launches == 2

    withheld = _attach(tmp_path, path, manifest)
    assert withheld["status"] == "error"
    assert _codes(withheld) == ["pdk_stamp_mismatch"] * 2
    assert "submitted under another PDK requirement" not in capsys.readouterr().err
    assert _launches(runner) == launches

    _rewrite_sources(tmp_path, _MATCHING_TREE)
    fingerprint = _map(manifest)["fingerprint"]
    collected = _attach(tmp_path, path, manifest)

    assert [corner["status"] for corner in collected["corners"]] == ["pass", "pass"]
    assert _codes(collected) == []
    assert _launches(runner) == launches
    assert "was submitted under another PDK requirement" in capsys.readouterr().err
    # The map keeps the fingerprint and the requirement it was written with.
    document = _map(manifest)
    assert document["fingerprint"] == fingerprint
    assert document["pdk_requirement"] == _requirement(_OTHER_TREE)
    assert [entry["state"] for entry in document["shards"]] == ["collected"] * 2
    comparison = collected["environment"]["remote"]["fleet"][0]["worker_environment"][
        "pdk_stamp_comparison"
    ]
    assert comparison["status"] == "match"


def test_attach_refusal_names_the_pdk_requirement_and_the_per_shard_route(
    tmp_path, monkeypatch
):
    """A map written before it recorded its PDK requirement cannot be told
    apart from a map of another request, so it is refused -- without the
    ``--resume`` wording that advised deleting the route to the shard jobs,
    naming the PDK requirement as a possible cause and ``--attach <job id>``
    as the per-shard route, leaving the map and the fleet untouched."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    submitted = _submit(tmp_path, path)
    manifest = submitted["manifest_path"]
    document = _map(manifest)
    del document["pdk_requirement"]  # as a map written before #10900
    before = _write_map(manifest, document)
    _rewrite_sources(tmp_path, _MATCHING_TREE)
    launches, calls = _launches(runner), len(runner.calls)

    with pytest.raises(sim.SimError) as err:
        _attach(tmp_path, path, manifest)

    message = str(err.value)
    assert err.value.code == "resume_fingerprint_mismatch"
    assert message.startswith(f"--attach: shard map {manifest}")
    assert "--resume" not in message
    assert "delete" not in message
    assert "Possible cause: the PDK requirement" in message
    assert _tree_sha(_MATCHING_TREE)[:12] in message  # the host's stamp now
    route = "`--attach <job id>` (shard job ids: "
    assert (
        route + ", ".join(shard["job_id"] for shard in submitted["shards"]) + ")"
        in message
    )
    assert open(manifest, "rb").read() == before
    assert _launches(runner) == launches
    assert len(runner.calls) == calls  # refused before any S3 read


@pytest.mark.parametrize("restamp", [False, True], ids=["netlist", "netlist+stamp"])
def test_attach_still_refuses_a_changed_netlist(tmp_path, monkeypatch, restamp):
    """Tolerance is for the PDK requirement alone: a netlist edited after the
    submit is refused with the same code, whether or not the host's stamp
    changed with it, and the map is kept."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    submitted = _submit(tmp_path, path)
    manifest = submitted["manifest_path"]
    before = open(manifest, "rb").read()
    _write_body(tmp_path).write_text(".param vdd=2.4\nVdd vdd 0 DC {vdd}\n")
    if restamp:
        _rewrite_sources(tmp_path, _MATCHING_TREE)
    calls = len(runner.calls)

    with pytest.raises(sim.SimError) as err:
        _attach(tmp_path, path, manifest)

    message = str(err.value)
    assert err.value.code == "resume_fingerprint_mismatch"
    assert message.startswith("--attach:")
    assert "--resume" not in message
    assert "delete" not in message
    expected = (
        "The PDK requirement changed too: the map was submitted under "
        f"{sbf.requirement_text(_requirement(_OTHER_TREE))}, this host's stamp "
        f"is now {sbf.requirement_text(_requirement(_MATCHING_TREE))}, and "
        "something else in the fingerprint changed as well."
        if restamp
        else "The PDK requirement is unchanged "
        f"({sbf.requirement_text(_requirement(_OTHER_TREE))}), so the change "
        "is elsewhere in the fingerprint."
    )
    assert expected in message
    assert open(manifest, "rb").read() == before
    assert len(runner.calls) == calls


def test_an_edited_requirement_in_the_map_does_not_buy_tolerance(tmp_path, monkeypatch):
    """The recorded requirement is taken only in the shape a submit writes:
    anything else cannot reproduce the map's fingerprint, so it is refused."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path)
    submitted = _submit(tmp_path, path)
    manifest = submitted["manifest_path"]
    _rewrite_sources(tmp_path, _MATCHING_TREE)

    for forged in (
        _requirement(_MATCHING_TREE),  # the host's stamp now: not what was keyed in
        {**_requirement(_OTHER_TREE), "extra": 1},
        "sky130A",
        None,
    ):
        document = _map(manifest)
        if forged is None:
            del document["pdk_requirement"]
        else:
            document["pdk_requirement"] = forged
        _write_map(manifest, document)
        with pytest.raises(sim.SimError) as err:
            _attach(tmp_path, path, manifest)
        assert err.value.code == "resume_fingerprint_mismatch"
    assert _launches(runner) == 2


def test_a_pinned_request_does_not_key_in_the_host_stamp(tmp_path, monkeypatch):
    """With ``models.pdk_expect`` the requirement is the pin's, so the map
    records none (issue #10900: it would read like a host stamp) and a changed
    host stamp neither refuses the attach nor is named by a refusal."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    path = _request(tmp_path, pin=_WORKER_SHA)
    submitted = _submit(tmp_path, path)
    manifest = submitted["manifest_path"]
    assert "pdk_requirement" not in _map(manifest)
    _rewrite_sources(tmp_path, _MATCHING_TREE)
    launches = _launches(runner)

    collected = _attach(tmp_path, path, manifest)

    assert [corner["status"] for corner in collected["corners"]] == ["pass", "pass"]
    assert _launches(runner) == launches
    _write_body(tmp_path).write_text(".param vdd=2.4\nVdd vdd 0 DC {vdd}\n")
    with pytest.raises(sim.SimError) as err:
        _attach(tmp_path, path, manifest)
    assert err.value.code == "resume_fingerprint_mismatch"
    assert "PDK requirement" not in str(err.value)


@pytest.mark.parametrize("stamp", [_WORKER_SHA, "b" * 64], ids=["equal", "other"])
def test_a_pinned_map_is_graded_under_the_workers_own_scheme(
    tmp_path, monkeypatch, stamp
):
    """Issue #12455: a pin read off a ``store-version-sha256`` worker passes
    the gate when its map is collected. The requirement keyed into the map's
    fingerprint is the one a pin has always given, so a saved map still
    attaches."""
    scrub_pdk_search_space(monkeypatch)
    runner = _fake_fleet(
        monkeypatch, tmp_path, worker_stamp=stamp, stamp_scheme="store-version-sha256"
    )
    path = _request(tmp_path, pin=_WORKER_SHA)
    with open(path, encoding="utf-8") as handle:
        keyed = sim_batch_pdk.checkpoint_requirement(json.load(handle))
    assert keyed == _requirement(_MATCHING_TREE)
    submitted = _submit(tmp_path, path)
    launches = _launches(runner)

    collected = _attach(tmp_path, path, submitted["manifest_path"])

    assert _launches(runner) == launches
    comparisons = [
        member["worker_environment"]["pdk_stamp_comparison"]
        for member in collected["environment"]["remote"]["fleet"]
    ]
    assert [c["expected"] for c in comparisons] == [{"stamp_sha256": _WORKER_SHA}] * 2
    if stamp == _WORKER_SHA:
        assert [c["status"] for c in comparisons] == ["match"] * 2
        assert [c["status"] for c in collected["corners"]] == ["pass", "pass"]
        assert _codes(collected) == []
    else:
        assert [c["status"] for c in comparisons] == ["mismatch"] * 2
        assert _codes(collected) == ["pdk_stamp_mismatch"] * 2


def test_an_ungated_map_records_no_pdk_requirement(tmp_path, monkeypatch):
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    _fake_fleet(monkeypatch, tmp_path, worker_stamp=_WORKER_SHA)
    submitted = _submit(tmp_path, _request(tmp_path, gated=False))
    assert "pdk_requirement" not in _map(submitted["manifest_path"])


def test_opaque_fingerprint_does_not_claim_a_host_stamp(tmp_path, monkeypatch):
    """A caller supplying a digest alone cannot attest to its PDK inputs."""
    _host(monkeypatch, tmp_path, _OTHER_TREE)
    runner = _FakeRunner()
    runner.default = fake_completed(_status("done"))
    _install_fake_batch_transport(monkeypatch, runner=runner)
    monkeypatch.delenv(sb.MAX_JOB_SECONDS_ENV, raising=False)
    _pin_client_version(monkeypatch)
    request = json.load(open(_request(tmp_path), encoding="utf-8"))

    sb._run_batch_fleet(
        corner_points=_corner_points(2),
        netlist_path=str(_write_body(tmp_path)),
        timeout_s=30.0,
        keep_artifacts=False,
        want_waveforms=False,
        artifacts_dir=str(tmp_path / "art"),
        request=request,
        hosts=2,
        measurements_spec=_measurements_spec(),
        shard_fingerprint="fp-blocking",
    )

    document = _map(str(tmp_path / "art" / sb.BATCH_SHARDS_FILENAME))
    assert document["fingerprint"] == "fp-blocking"
    assert "pdk_requirement" not in document


def test_attach_refusal_wording_is_shared_by_the_manifest_open(tmp_path):
    """The manifest's own refusals on the attach path are worded for
    ``--attach`` too: the per-shard route is named, never ``--resume`` nor a
    deletion."""
    path = tmp_path / sb.BATCH_SHARDS_FILENAME
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "fingerprint": "fp-old",
                "hosts": 1,
                "shards": [{"index": 0, "job_id": "klt-sim-a", "units_sha256": "aa"}],
            }
        )
    )
    with pytest.raises(sim.SimError) as err:
        sb._ShardManifest.open(
            str(tmp_path), "fp-new", hosts=1, resume=True, attach=True
        )
    message = str(err.value)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert message.startswith(
        f"--attach: shard map {path} was written for a different request"
    )
    assert "`--attach <job id>` (shard job ids: klt-sim-a)" in message
    assert "If the run was gated (options.require_pdk_match)" in message
    assert "--resume" not in message
    assert "delete" not in message

    path.write_text("{not json")
    with pytest.raises(sim.SimError) as err:
        sb._ShardManifest.open(
            str(tmp_path), "fp-new", hosts=1, resume=True, attach=True
        )
    message = str(err.value)
    assert err.value.code == sb.BATCH_SHARD_MANIFEST_CODE
    assert message.startswith(f"--attach: shard map {path} is unreadable")
    assert "--resume" not in message
    assert "delete" not in message


def test_run_fingerprint_is_computed_once_per_requirement():
    calls: list = []
    keyed: list = []

    def compute(requirement, closure):
        calls.append(requirement)
        keyed.append(closure)
        return json.dumps(requirement, sort_keys=True)

    own = {"variant": "sky130A", "scheme": "sources-sha256", "stamp_sha256": "a"}
    closure = [{"host_resolved": "$PDK_ROOT/x", "reason": "env_var", "nonce": "n"}]
    run = sbf.RunFingerprint(compute, own, lambda: closure)

    assert run() == run() == json.dumps(own, sort_keys=True)
    assert calls == [own]
    other = {**own, "stamp_sha256": "b"}
    assert run.matches_recorded_stamp(other, json.dumps(other, sort_keys=True))
    assert run.matches_recorded_stamp(dict(other), json.dumps(other, sort_keys=True))
    assert calls == [own, other]
    # Issue #11581: the run's own closure key is read once, never re-keyed
    # (a fresh nonce would make the second hashing miss), and a recorded
    # key can stand in for it.
    assert keyed == [closure, closure]
    assert run.closure is closure
    recorded = [{**closure[0], "nonce": "recorded"}]
    assert run.under(own, recorded) == json.dumps(own, sort_keys=True)
    assert keyed == [closure, closure, recorded]
    # A run keyed with no requirement (ungated) is cached the same way.
    assert sbf.RunFingerprint(compute, None)() == "null"
    assert sbf.RunFingerprint(compute, None).closure is None


def test_attach_fingerprint_with_a_plain_or_missing_fingerprint():
    """A caller that hands ``--attach <shard map>`` no fingerprint (a direct
    ``_run_batch``) is compared against nothing: the map's own is used, as
    before. A plain string is compared like the run's own."""
    document = {
        "fingerprint": "fp-map",
        "hosts": 1,
        "shards": [{"index": 0, "job_id": "klt-sim-a", "units_sha256": "aa"}],
    }

    assert sbf.attach_fingerprint("m.json", document, {}, None) is None
    assert sbf.attach_fingerprint("m.json", document, {}, "fp-map") == "fp-map"
    with pytest.raises(sim.SimError) as err:
        sbf.attach_fingerprint("m.json", document, {}, "fp-other")
    assert err.value.code == "resume_fingerprint_mismatch"
    assert str(err.value).startswith(
        "--attach: shard map m.json was written for a different request"
    )


def test_kept_map_route_without_readable_job_ids():
    assert "shard job ids: none recorded" in sbf.kept_map_route({"hosts": "many"})
