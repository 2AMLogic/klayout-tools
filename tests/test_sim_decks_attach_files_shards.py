"""Issue #12422 for the other attach routes: a shard map (with and without
``--collect-partial``), one shard's job id under ``--attach-deck``, and a job
killed at its ceiling. ``tests/test_sim_decks_attach_files.py`` has the plain
job-id attach and says why the fleet here keeps the submitted bytes.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

import test_sim_decks
from helpers.frozen_deck_fleet import (
    FILES,
    drop_uploaded,
    edit,
    freeze,
    limit_evidence,
    request_with_own_files,
    run,
    watch_input_downloads,
)
from klayout_tools import sim_batch as sb
from klayout_tools import sim_decks_attach_files as files
from klayout_tools.sim import SimError
from test_sim_decks_attach_mismatch import _collected_trees, _tree
from test_sim_decks_batch_split import _MultiFleet
from test_sim_decks_batch_timeout_recovery import _KilledFleet

_MISMATCH = "attach_request_mismatch"
_UNTOUCHED = "refused before the output directory was modified"
_IDS = ["d0", "d1", "d2", "d3"]


def _codes(unit: dict) -> list[str]:
    return [diagnostic["code"] for diagnostic in unit["diagnostics"]]


def _submit_split(tmp_path: Path, monkeypatch, fleet=None):
    """Submit four decks as two jobs of two into ``out``. Returns the
    request, the cleared call log and the two job ids."""
    fleet = freeze(fleet or _MultiFleet(), tmp_path / "uploaded")
    calls = test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)
    request = request_with_own_files(tmp_path, count=4)
    run(tmp_path, request, submit_only=True, max_units_per_job=2)
    calls.clear()
    return request, calls, [shard["job_id"] for shard in _map(tmp_path)["shards"]]


def _map_path(tmp_path: Path) -> Path:
    return tmp_path / "out" / sb.BATCH_SHARDS_FILENAME


def _map(tmp_path: Path) -> dict:
    return json.loads(_map_path(tmp_path).read_text(encoding="utf-8"))


def _attach_map(tmp_path: Path, request: dict, outdir: str = "out", **kwargs):
    return run(
        tmp_path,
        request,
        outdir,
        attach_job_id=str(_map_path(tmp_path)),
        max_units_per_job=2,
        **kwargs,
    )


def _without_deck_digests(tmp_path: Path) -> None:
    """Make the map one written before it recorded a digest per deck."""
    document = _map(tmp_path)
    for shard in document["shards"]:
        del shard["deck_inputs"]
    _map_path(tmp_path).write_text(json.dumps(document), encoding="utf-8")


@pytest.fixture(params=[False, True], ids=["wait", "collect-partial"])
def collect_partial(request) -> bool:
    return request.param


class TestShardMapAttach:
    @pytest.mark.parametrize("kind", sorted(FILES))
    def test_one_changed_deck_refuses_every_shard(
        self, tmp_path, monkeypatch, kind, collect_partial
    ):
        """The changed deck is in the second shard. The first is not
        collected either: nothing under ``-o`` changes, the map included."""
        request, calls, jobs = _submit_split(tmp_path, monkeypatch)
        label = edit(tmp_path, kind, 3)
        _collected_trees(tmp_path / "out", _IDS)
        before = _tree(tmp_path / "out")

        with pytest.raises(SimError) as err:
            _attach_map(tmp_path, request, collect_partial=collect_partial)

        assert err.value.code == _MISMATCH
        assert calls == []
        assert _tree(tmp_path / "out") == before
        assert "deck(s) d3 differ" in str(err.value)
        assert f"(d3: {label}, batch job {jobs[1]})" in str(err.value)
        assert _UNTOUCHED in str(err.value)

    @pytest.mark.parametrize("missing", ["stim3.txt", "d3.spice", "include-list"])
    def test_incomplete_second_shard_cannot_publish_either_shard(
        self, tmp_path, monkeypatch, missing, collect_partial
    ):
        request, calls, jobs = _submit_split(tmp_path, monkeypatch)
        label = edit(tmp_path, "deck", 3)

        def damage(directory):
            if missing == "include-list":
                path = directory / "request.json"
                document = json.loads(path.read_text())
                document["decks"][1].pop("includes")
                path.write_text(json.dumps(document))
            else:
                drop_uploaded(missing)(directory)

        watch_input_downloads(monkeypatch, damage)
        _collected_trees(tmp_path / "out", _IDS)
        before = _tree(tmp_path / "out")

        with pytest.raises(SimError) as err:
            _attach_map(tmp_path, request, collect_partial=collect_partial)

        assert err.value.code == _MISMATCH
        assert f"d3: {label}, batch job {jobs[1]}" in str(err.value)
        assert calls == (["poll", "collect"] * 2 if missing == "d3.spice" else [])
        assert _tree(tmp_path / "out") == before

    def test_all_missing_uploads_are_checked_before_publishing(
        self, tmp_path, monkeypatch, collect_partial
    ):
        request, calls, jobs = _submit_split(tmp_path, monkeypatch)
        first, second = edit(tmp_path, "input", 1), edit(tmp_path, "deck", 2)
        watch_input_downloads(monkeypatch, lambda d: (d / "request.json").unlink())
        before = _tree(tmp_path / "out")

        with pytest.raises(SimError) as err:
            _attach_map(tmp_path, request, collect_partial=collect_partial)

        assert err.value.code == _MISMATCH
        assert f"d1: {first}, batch job {jobs[0]}" in str(err.value)
        assert f"d2: {second}, batch job {jobs[1]}" in str(err.value)
        assert calls == ["poll", "collect"] * 2
        assert _tree(tmp_path / "out") == before

    def test_matching_evidence_publishes_both_shards_and_map(
        self, tmp_path, monkeypatch, collect_partial
    ):
        request, calls, _jobs = _submit_split(tmp_path, monkeypatch)
        _without_deck_digests(tmp_path)
        watch_input_downloads(monkeypatch, lambda d: (d / "request.json").unlink())

        report = _attach_map(tmp_path, request, collect_partial=collect_partial)

        assert report["status"] == "pass"
        assert calls == ["poll", "collect"] * 2
        assert all(files.FILES_NOT_COMPARED not in _codes(u) for u in report["units"])
        assert all((tmp_path / "out" / u["stdout"]).is_file() for u in report["units"])
        assert [s["state"] for s in _map(tmp_path)["shards"]] == ["collected"] * 2

    def test_decks_of_two_shards_are_named_with_their_own_jobs(
        self, tmp_path, monkeypatch
    ):
        request, _calls, jobs = _submit_split(tmp_path, monkeypatch)
        first, second = edit(tmp_path, "input", 1), edit(tmp_path, "deck", 2)

        with pytest.raises(SimError) as err:
            _attach_map(tmp_path, request)

        assert "deck(s) d1, d2 differ" in str(err.value)
        assert f"d1: {first}, batch job {jobs[0]}; " in str(err.value)
        assert f"d2: {second}, batch job {jobs[1]})" in str(err.value)

    @pytest.mark.parametrize("outdir", ["out", "fresh"])
    def test_unchanged_files_collect_without_reading_any_inputs(
        self, tmp_path, monkeypatch, outdir, collect_partial
    ):
        """The map records a digest per deck, wherever ``-o`` points."""
        request, calls, _jobs = _submit_split(tmp_path, monkeypatch)
        downloads = watch_input_downloads(monkeypatch)

        report = _attach_map(tmp_path, request, outdir, collect_partial=collect_partial)

        assert report["status"] == "pass"
        assert [unit["id"] for unit in report["units"]] == _IDS
        assert "launch" not in calls and "submit" not in calls
        assert downloads == []

    @pytest.mark.parametrize("damage", ["outside", "other-id"])
    def test_bad_uploaded_reference_uses_the_collected_report(
        self, tmp_path, monkeypatch, damage
    ):
        request, calls, _jobs = _submit_split(tmp_path, monkeypatch)
        _without_deck_digests(tmp_path)

        def rewrite(directory):
            path = directory / "request.json"
            document = json.loads(path.read_text())
            unit = document["decks"][1]
            if damage == "outside":
                # Reading this file outside the download would cause a false mismatch.
                unit["deck"]["staged"] = str(tmp_path / "stim0.txt")
            else:
                unit["id"] = "other"
            path.write_text(json.dumps(document))

        watch_input_downloads(monkeypatch, rewrite)
        limit_evidence(monkeypatch, records=False)
        report = _attach_map(tmp_path, request)

        assert report["status"] == "pass"
        assert calls == ["poll", "collect"] * 2
        assert all(files.FILES_NOT_COMPARED not in _codes(u) for u in report["units"])

    def test_a_map_without_deck_digests_reads_each_jobs_inputs(
        self, tmp_path, monkeypatch
    ):
        request, _calls, jobs = _submit_split(tmp_path, monkeypatch)
        _without_deck_digests(tmp_path)
        downloads = watch_input_downloads(monkeypatch)

        report = _attach_map(tmp_path, request)

        assert report["status"] == "pass"
        assert downloads == jobs
        assert all(files.FILES_NOT_COMPARED not in _codes(u) for u in report["units"])

        label = edit(tmp_path, "include", 0)
        before = _tree(tmp_path / "out")
        with pytest.raises(SimError) as err:
            _attach_map(tmp_path, request)
        assert f"(d0: {label}, batch job {jobs[0]})" in str(err.value)
        assert _tree(tmp_path / "out") == before

    def test_decks_of_a_shard_without_readable_inputs_carry_the_warning(
        self, tmp_path, monkeypatch
    ):
        request, _calls, jobs = _submit_split(tmp_path, monkeypatch)
        _without_deck_digests(tmp_path)

        def damage(directory: Path) -> None:
            if any(directory.glob("*d2.spice")):  # the second job's inputs
                (directory / "request.json").unlink()

        watch_input_downloads(monkeypatch, damage)
        limit_evidence(monkeypatch, rows=False, records=False)

        report = _attach_map(tmp_path, request)

        assert report["status"] == "pass"
        flagged = {
            unit["id"]: [
                d["message"]
                for d in unit["diagnostics"]
                if d["code"] == (files.FILES_NOT_COMPARED)
            ]
            for unit in report["units"]
        }
        assert [deck for deck, found in flagged.items() if found] == ["d2", "d3"]
        assert jobs[1] in flagged["d2"][0] and jobs[1] in flagged["d3"][0]

    def test_deferred_partial_collection_leaves_running_shard_trees_alone(
        self, tmp_path, monkeypatch
    ):
        fleet = _MultiFleet()
        request, calls, jobs = _submit_split(tmp_path, monkeypatch, fleet)
        _without_deck_digests(tmp_path)
        fleet.statuses[jobs[1]] = {"state": "running"}
        watch_input_downloads(monkeypatch, lambda d: (d / "request.json").unlink())
        _collected_trees(tmp_path / "out", _IDS)
        before = _tree(tmp_path / "out" / "d2")

        report = _attach_map(tmp_path, request, collect_partial=True)

        assert calls == ["poll", "collect"]
        assert [s["state"] for s in _map(tmp_path)["shards"]] == [
            "collected",
            "launched",
        ]
        assert _tree(tmp_path / "out" / "d2") == before
        assert (tmp_path / "out" / report["units"][0]["stdout"]).is_file()
        assert [
            u["id"] for u in report["units"] if files.FILES_NOT_COMPARED in _codes(u)
        ] == ["d2", "d3"]

    def test_an_unverified_location_disables_only_its_shards_shortcut(
        self, tmp_path, monkeypatch
    ):
        request, _calls, jobs = _submit_split(tmp_path, monkeypatch)
        document = _map(tmp_path)
        document["shards"][1]["location"]["jobs_prefix"] = "other"
        _map_path(tmp_path).write_text(json.dumps(document))
        downloads = watch_input_downloads(monkeypatch)

        report = _attach_map(tmp_path, request)

        assert report["status"] == "pass"
        assert downloads == [jobs[1]]

    def test_a_killed_shard_is_checked_before_any_results_are_published(
        self, tmp_path, monkeypatch, collect_partial
    ):
        request, calls, jobs = _submit_split(tmp_path, monkeypatch, _KilledFleet())
        edit(tmp_path, "include", 3)
        watch_input_downloads(monkeypatch, drop_uploaded("inc3.inc"))
        _collected_trees(tmp_path / "out", _IDS)
        before = _tree(tmp_path / "out")

        with pytest.raises(SimError) as err:
            _attach_map(tmp_path, request, collect_partial=collect_partial)

        assert err.value.code == _MISMATCH
        assert f"d3: include inc3.inc, batch job {jobs[1]}" in str(err.value)
        assert calls == ["poll", "collect"] * 2 and _tree(tmp_path / "out") == before

    def test_a_shard_held_back_at_the_submit_has_no_job_to_compare(
        self, tmp_path, monkeypatch
    ):
        """Its decks ran nowhere, so an edit to one of them is no mismatch."""
        request, _calls, _jobs = _submit_split(tmp_path, monkeypatch)
        document = _map(tmp_path)
        document["shards"][0].update(state="failed", runner_version_refusal="held")
        _map_path(tmp_path).write_text(json.dumps(document), encoding="utf-8")
        edit(tmp_path, "deck", 0)
        downloads = watch_input_downloads(monkeypatch)

        report = _attach_map(tmp_path, request)

        assert downloads == []
        assert [unit["status"] for unit in report["units"]] == [
            "error",
            "error",
            "pass",
            "pass",
        ]

    def test_an_unresolvable_fleet_refuses_before_any_shard(
        self, tmp_path, monkeypatch
    ):
        request, calls, _jobs = _submit_split(tmp_path, monkeypatch)
        edit(tmp_path, "deck", 0)
        before = _tree(tmp_path / "out")

        def unresolvable(*args, **kwargs):
            raise sb.BatchError("no fleet here", code="batch_not_configured")

        monkeypatch.setattr(sb, "resolve_batch_config", unresolvable)

        with pytest.raises(SimError) as err:
            _attach_map(tmp_path, request)

        assert str(err.value) == "batch backend failed: no fleet here"
        assert err.value.code == "batch_not_configured"
        assert calls == [] and _tree(tmp_path / "out") == before


class TestAttachDeck:
    """``--attach <one shard's job id> --attach-deck ...`` compares the
    selected decks only."""

    @pytest.mark.parametrize("outdir", ["out", "fresh"])
    def test_an_edit_to_an_unselected_deck_does_not_block(
        self, tmp_path, monkeypatch, outdir
    ):
        request, calls, jobs = _submit_split(tmp_path, monkeypatch)
        for kind in FILES:
            edit(tmp_path, kind, 0)

        report = run(
            tmp_path, request, outdir, attach_job_id=jobs[1], attach_decks=["d2", "d3"]
        )

        assert report["status"] == "pass"
        assert [unit["id"] for unit in report["units"]] == ["d2", "d3"]
        assert calls == ["poll", "collect"]

    @pytest.mark.parametrize("outdir", ["out", "fresh"])
    def test_an_edit_to_a_selected_deck_is_refused(self, tmp_path, monkeypatch, outdir):
        request, calls, jobs = _submit_split(tmp_path, monkeypatch)
        edit(tmp_path, "deck", 0)
        label = edit(tmp_path, "deck", 3)
        _collected_trees(tmp_path / outdir, _IDS)
        before = _tree(tmp_path / outdir)

        with pytest.raises(SimError) as err:
            run(
                tmp_path,
                request,
                outdir,
                attach_job_id=jobs[1],
                attach_decks=["d2", "d3"],
            )

        assert err.value.code == _MISMATCH
        assert "deck(s) d3 differ" in str(err.value)
        assert f"(d3: {label}, batch job {jobs[1]})" in str(err.value)
        assert calls == [] and _tree(tmp_path / outdir) == before


class TestCeilingKilledJob:
    """A job killed at its ceiling leaves no deck report; its finished decks
    are recovered from their ``unit.json``."""

    @staticmethod
    def _submit(tmp_path: Path, monkeypatch, damage=None):
        fleet = freeze(_KilledFleet(damage), tmp_path / "uploaded")
        calls = test_sim_decks.TestBatchAsync.install(monkeypatch, fleet)
        request = request_with_own_files(tmp_path)
        submitted = run(tmp_path, request, submit_only=True)
        calls.clear()
        return request, calls, submitted["job_id"]

    def test_unchanged_decks_are_still_recovered(self, tmp_path, monkeypatch):
        request, calls, job_id = self._submit(tmp_path, monkeypatch)

        report = run(tmp_path, request, "fresh", attach_job_id=job_id)

        assert calls == ["poll", "collect"]
        assert report["status"] == "error"
        assert [unit["status"] for unit in report["units"]] == ["pass", "pass"]

    @pytest.mark.parametrize("outdir", ["out", "fresh"])
    def test_no_unit_is_recovered_for_a_deck_that_differs(
        self, tmp_path, monkeypatch, outdir
    ):
        request, calls, job_id = self._submit(tmp_path, monkeypatch)
        edit(tmp_path, "deck", 1)
        _collected_trees(tmp_path / outdir, ["d0", "d1"])
        before = _tree(tmp_path / outdir)

        with pytest.raises(SimError) as err:
            run(tmp_path, request, outdir, attach_job_id=job_id)

        assert err.value.code == _MISMATCH
        assert "deck(s) d1 differ" in str(err.value)
        assert calls == [] and _tree(tmp_path / outdir) == before

    def test_a_verified_unit_refuses_an_edit_when_the_upload_is_missing(
        self, tmp_path, monkeypatch
    ):
        request, calls, job_id = self._submit(tmp_path, monkeypatch)
        edit(tmp_path, "deck", 1)
        watch_input_downloads(monkeypatch, drop_uploaded("d1.spice"))
        _collected_trees(tmp_path / "out", ["d0", "d1"])
        before = _tree(tmp_path / "out")

        with pytest.raises(SimError) as err:
            run(tmp_path, request, attach_job_id=job_id)

        assert err.value.code == _MISMATCH
        assert f"d1: deck d1.spice, batch job {job_id}" in str(err.value)
        assert calls == ["poll", "collect"] and _tree(tmp_path / "out") == before

    def test_a_damaged_unit_cannot_supply_a_missing_digest(self, tmp_path, monkeypatch):
        def corrupt_stream(directory):
            (directory / "stdout.bin").write_bytes(b"changed after completion")

        request, calls, job_id = self._submit(
            tmp_path, monkeypatch, {"d1": [corrupt_stream]}
        )
        edit(tmp_path, "deck", 1)
        watch_input_downloads(monkeypatch, drop_uploaded("d1.spice"))

        report = run(tmp_path, request, "fresh", attach_job_id=job_id)

        assert calls == ["poll", "collect"]
        assert [u["status"] for u in report["units"]] == ["pass", "error"]
        assert files.FILES_NOT_COMPARED not in _codes(report["units"][0])
        assert files.FILES_NOT_COMPARED in _codes(report["units"][1])
