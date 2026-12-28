"""Batch recovery for multi-top ``klt pex`` (issue #11583): ``--resume``,
``--submit-only`` and ``--attach`` with two or more ``--top`` values.

Those three were refused with ``pex_multi_top_unsupported`` on two grounds
that had both gone stale. A sharded leg's resume fingerprint already
content-hashes every ``.include``d file (issue #8395), and the extracted leg's
DUT ``.include`` names the *combined* netlist -- which differs per ``--top``
list -- so a shard map or completion record written for one list is refused
for another's. And the submit manifest round-trips ``top`` as a list in its
schema-2 ``request`` block, while ``AsyncLegs.verify`` compares the combined
netlist's own hash.

The ``--resume`` tests drive the real ``run_sim`` against the intercepted
batch transport of ``test_sim_batch``, so the shard map, its fingerprint and
the resume dispatch are the production ones.
"""

from __future__ import annotations

import json
import os

import pytest

from helpers.subprocess_fakes import fake_completed, uploaded_request_of
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from klayout_tools.pex_multi_top_flags import MULTI_TOP_UNSUPPORTED_CODE
from test_pex import _fake_async_sim, _measurement, _write_gds
from test_pex_multi_top import _make_two_top_resistor_layout, _two_top_request
from test_sim_batch import (
    FAKE_BUCKET,
    _FakeRunner,
    _install_fake_batch_transport,
    _provision_script,
    _sim_report,
    _status,
)

MISMATCH = "resume_fingerprint_mismatch"
TOPS = ["RESA", "RESB"]
FLIPPED = ["RESB", "RESA"]


def _top_flags(tops):
    return [part for top in tops for part in ("--top", top)]


@pytest.fixture
def two_top_layout(tmp_path):
    return _write_gds(_make_two_top_resistor_layout(), tmp_path / "two_tops.gds")


@pytest.fixture
def bench(tmp_path):
    return str(_two_top_request(tmp_path))


# --- the three refusals are gone ------------------------------------------- #


def test_resume_reaches_every_leg_with_two_tops(
    two_top_layout, bench, tmp_path, monkeypatch
):
    """``--resume`` is forwarded to each ``run_sim`` leg exactly as on a
    single-top run, instead of being refused before extraction."""
    calls: list = []
    _fake_async_sim(monkeypatch, calls)
    run_pex(
        two_top_layout,
        [bench],
        "sky130",
        top=TOPS,
        output=str(tmp_path / "combined.spice"),
        artifacts_dir=str(tmp_path / "art"),
        resume=True,
    )
    assert [os.path.basename(call["artifacts_dir"]) for call in calls] == [
        "schematic",
        "extracted",
    ]
    assert all(call["resume"] is True for call in calls)


def test_dry_run_multi_top_resume_validates_instead_of_refusing(
    two_top_layout, bench, tmp_path
):
    report = run_pex_dry_run(two_top_layout, [bench], "sky130", top=TOPS, resume=True)
    assert report["status"] == "valid"
    assert report["tops"] == [{"top": "RESA"}, {"top": "RESB"}]


@pytest.mark.parametrize(
    ("kwargs", "flag"),
    [
        ({"submit_only": True, "backend": "batch"}, "--submit-only"),
        ({"attach": "pex-submit.json", "backend": "batch"}, "--attach"),
    ],
    ids=["submit-only", "attach"],
)
def test_dry_run_multi_top_async_flags_are_the_dry_runs_own_refusal(
    two_top_layout, bench, kwargs, flag
):
    """A dry run neither submits nor collects, so it refuses the pair itself
    -- as for one top -- and never with the multi-top code."""
    with pytest.raises(PexError) as exc:
        run_pex_dry_run(two_top_layout, [bench], "sky130", top=TOPS, **kwargs)
    assert flag in str(exc.value)
    assert "--dry-run" in str(exc.value)
    assert exc.value.code != MULTI_TOP_UNSUPPORTED_CODE


# --- --resume --------------------------------------------------------------- #


def _fleet_request(tmp_path):
    """The two-top bench as a two-unit ``batch`` request on the fake fleet, so
    the real ``run_sim`` shards each leg in two."""
    path = _two_top_request(tmp_path)
    with open(path, encoding="utf-8") as handle:
        document = json.load(handle)
    document["corners"] = {"temperature_c": [0, 1]}
    document["models"] = {"pdk": "sky130A"}
    document["batch"] = {
        "bucket": FAKE_BUCKET,
        "region": "us-east-1",
        "provision_script_path": str(_provision_script(tmp_path)),
        "poll_interval_s": 0.0,
    }
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(document, handle)
    return str(path)


class _Fleet:
    """The intercepted transport under the real ``run_sim``: each job's report
    covers its own shard's units. ``lose`` names upload ordinals whose outputs
    are gone when collected (a ``lost_shard``). The legs run in order, so
    ordinals 1-2 are the schematic shards and 3-4 the extracted ones."""

    def __init__(self, monkeypatch):
        self.runner = _FakeRunner()
        self.runner.default = fake_completed(_status("done"))
        _install_fake_batch_transport(monkeypatch, runner=self.runner)
        self.transport = sb._run_subprocess
        self.uploads: list[str] = []
        self.lose: set[int] = set()
        monkeypatch.setattr(sb, "_run_subprocess", self)

    def __call__(self, argv, timeout_s):
        captured = uploaded_request_of(argv)
        if captured is not None:
            document, job_id = captured
            self.uploads.append(job_id)
            report = json.loads(
                _sim_report(
                    corner_ids=tuple(
                        f"default/novdd/{int(point['temperature_c'])}C"
                        for point in document["_explicit_points"]
                    )
                )
            )
            for corner in report["corners"]:
                corner["measurements"] = [_measurement(1.4)]
            self.runner.outputs_by_job[job_id] = (
                {}
                if len(self.uploads) in self.lose
                else {"report.json": json.dumps(report)}
            )
        return self.transport(argv, timeout_s)

    def launches(self) -> int:
        return len(self.runner.argvs_matching("launch", "--apply"))


def _partial_run(tmp_path, two_top_layout, monkeypatch):
    """A sharded two-top run that lost one extracted shard: the client comes
    back with the lost side in ``unfinished[]`` and its shard map retained.
    Returns the fleet, the request and the kwargs every re-run reuses."""
    fleet = _Fleet(monkeypatch)
    request = _fleet_request(tmp_path)
    common = dict(
        artifacts_dir=str(tmp_path / "art"),
        backend="batch",
        hosts=2,
        output=str(tmp_path / "combined.spice"),
    )
    fleet.lose = {4}
    first = run_pex(two_top_layout, [request], "sky130", top=TOPS, **common)
    assert fleet.launches() == len(fleet.uploads) == 4
    assert first["status"] == "error"
    (lost,) = first["unfinished"]
    assert lost["side"] == "extracted" and lost["resumable"] is True
    assert all(
        row["extracted_value"] is None
        for row in first["delta"]
        if row["status"] == "error"
    )
    fleet.lose = set()
    return fleet, request, common


def test_resume_dispatches_only_the_lost_unit_of_a_partial_multi_top_run(
    tmp_path, two_top_layout, monkeypatch
):
    fleet, request, common = _partial_run(tmp_path, two_top_layout, monkeypatch)
    launches, uploads = fleet.launches(), len(fleet.uploads)

    second = run_pex(
        two_top_layout, [request], "sky130", top=TOPS, resume=True, **common
    )

    # Exactly the lost extracted shard is submitted again; the finished one
    # is harvested from the retained map and the schematic leg from its own
    # completion record.
    assert fleet.launches() == launches + 1
    assert len(fleet.uploads) == uploads + 1
    assert second["status"] == "pass"
    assert second["unfinished"] == []
    assert second["backend_failure"] is None
    assert [row["status"] for row in second["delta"]] == ["pass", "pass"]
    assert all(row["extracted_value"] == 1.4 for row in second["delta"])
    assert [entry["top"] for entry in second["tops"]] == TOPS


def test_resume_with_a_different_top_list_reuses_nothing_extracted(
    tmp_path, two_top_layout, monkeypatch
):
    """The same bench and ``-o`` directory, but a ``--top`` list whose
    combined netlist differs: the first run's extracted-side shard map is
    refused rather than harvested, nothing is launched, and no extracted
    value is reused. The schematic leg's inputs did not change, so its own
    results stand."""
    fleet, request, common = _partial_run(tmp_path, two_top_layout, monkeypatch)
    shard_map = os.path.join(
        common["artifacts_dir"], "00-request", "extracted", "batch-shards.json"
    )
    with open(shard_map, "rb") as handle:
        before = handle.read()
    launches, uploads = fleet.launches(), len(fleet.uploads)

    second = run_pex(
        two_top_layout, [request], "sky130", top=FLIPPED, resume=True, **common
    )

    assert fleet.launches() == launches and len(fleet.uploads) == uploads
    failure = second["backend_failure"]
    assert failure["side"] == "extracted" and failure["code"] == MISMATCH
    assert second["status"] == "error"
    assert [entry["top"] for entry in second["tops"]] == FLIPPED
    assert all(row["extracted_value"] is None for row in second["delta"])
    assert all(row["schematic_value"] == 1.4 for row in second["delta"])
    with open(shard_map, "rb") as handle:
        assert handle.read() == before


def test_resume_with_a_different_top_list_after_a_complete_run_is_refused(
    tmp_path, two_top_layout, monkeypatch
):
    """The completion-record path: a finished two-top run re-run with
    ``--resume`` and another ``--top`` list is refused on the extracted leg
    before anything is submitted, instead of re-reporting the other list's
    result."""
    fleet = _Fleet(monkeypatch)
    request = _fleet_request(tmp_path)
    common = dict(
        artifacts_dir=str(tmp_path / "art"),
        backend="batch",
        hosts=2,
        output=str(tmp_path / "combined.spice"),
    )
    assert (
        run_pex(two_top_layout, [request], "sky130", top=TOPS, **common)["status"]
        == "pass"
    )
    launches, uploads = fleet.launches(), len(fleet.uploads)

    second = run_pex(
        two_top_layout, [request], "sky130", top=FLIPPED, resume=True, **common
    )

    assert fleet.launches() == launches and len(fleet.uploads) == uploads
    failure = second["backend_failure"]
    assert failure["side"] == "extracted" and failure["code"] == MISMATCH
    assert all(row["extracted_value"] is None for row in second["delta"])

    # The same list again is the run the record was written for: re-reported
    # from it, with nothing submitted.
    third = run_pex(
        two_top_layout, [request], "sky130", top=TOPS, resume=True, **common
    )
    assert fleet.launches() == launches and len(fleet.uploads) == uploads
    assert third["status"] == "pass" and third["backend_failure"] is None


def test_reextracting_the_same_tops_gives_a_byte_identical_combined_netlist(
    two_top_layout, bench, tmp_path, monkeypatch
):
    """What lets ``--resume`` and ``--attach`` accept their own run: the
    combined netlist carries nothing of the path or moment it was written
    at, so a second extraction elsewhere hashes the same. Another ``--top``
    order is another netlist."""
    _fake_async_sim(monkeypatch, [])
    hashes = {}
    for name, tops in (("a", TOPS), ("b", TOPS), ("c", FLIPPED)):
        report = run_pex(
            two_top_layout,
            [bench],
            "sky130",
            top=tops,
            output=str(tmp_path / name / "combined.spice"),
            artifacts_dir=str(tmp_path / name / "art"),
        )
        hashes[name] = report["extraction"]["netlist_sha256"]
    assert hashes["a"] == hashes["b"] != hashes["c"]
    assert (tmp_path / "a" / "combined.spice").read_bytes() == (
        tmp_path / "b" / "combined.spice"
    ).read_bytes()


# --- --submit-only / --attach ---------------------------------------------- #


def test_cli_submit_only_records_the_top_list_and_bare_attach_restores_it(
    two_top_layout, bench, tmp_path, monkeypatch, capsys
):
    """The manifest's ``request`` keeps ``top`` as the list, so a bare
    ``--attach`` from another working directory rebuilds the run with every
    top in order and grades the same ``tops[]`` and ``delta[]`` a blocking
    run does."""
    _fake_async_sim(monkeypatch, [])
    common = [
        "--deck",
        "sky130",
        *_top_flags(TOPS),
        "-o",
        str(tmp_path / "combined.spice"),
    ]
    assert main(["pex", two_top_layout, bench, *common, "--format", "json"]) == 0
    blocking = json.loads(capsys.readouterr().out)

    assert (
        main(
            [
                "pex",
                two_top_layout,
                bench,
                *common,
                "--backend",
                "batch",
                "--submit-only",
                "--outdir",
                str(tmp_path / "art"),
                "--format",
                "json",
            ]
        )
        == 0
    )
    submitted = json.loads(capsys.readouterr().out)
    with open(submitted["manifest_path"], encoding="utf-8") as handle:
        manifest = json.load(handle)
    assert manifest["request"]["top"] == TOPS
    assert (
        manifest["extracted_netlist_sha256"] == blocking["extraction"]["netlist_sha256"]
    )
    assert [leg["side"] for leg in submitted["legs"]] == ["schematic", "extracted"]

    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert (
        main(["pex", "--attach", submitted["manifest_path"], "--format", "json"]) == 0
    )
    bare = json.loads(capsys.readouterr().out)
    assert [entry["top"] for entry in bare["tops"]] == TOPS
    assert bare["tops"] == blocking["tops"]
    assert bare["delta"] == blocking["delta"]
    assert bare["status"] == blocking["status"] == "pass"


def test_attach_with_a_different_top_list_is_refused(
    two_top_layout, bench, tmp_path, monkeypatch, capsys
):
    """A non-bare ``--attach`` whose ``--top`` list is not the submitted one
    names a different combined netlist, so the manifest is refused."""
    _fake_async_sim(monkeypatch, [])
    common = [
        "--deck",
        "sky130",
        "-o",
        str(tmp_path / "combined.spice"),
        "--outdir",
        str(tmp_path / "art"),
        "--format",
        "json",
    ]
    assert (
        main(
            [
                "pex",
                two_top_layout,
                bench,
                *common,
                *_top_flags(TOPS),
                "--backend",
                "batch",
                "--submit-only",
            ]
        )
        == 0
    )
    submitted = json.loads(capsys.readouterr().out)

    code = main(
        [
            "pex",
            two_top_layout,
            bench,
            *common,
            *_top_flags(FLIPPED),
            "--backend",
            "batch",
            "--attach",
            submitted["manifest_path"],
        ]
    )
    assert code == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == MISMATCH
