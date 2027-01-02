"""A reported file that the job no longer has is not taken from disk (#12551).

A harvest installs into the directory the first collection used, so a local
file can already sit at the path the job's report names. When the job's store
has lost that file, nothing shows the local one to be the job's: the report
must say the file is unavailable instead of naming it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import sim_batch as sb
from klayout_tools import sim_reassess_corner
from klayout_tools.sim_batch_corner_jobs import JOB_ID_FIELD
from klayout_tools.sim_batch_hints import ARTIFACT_NOT_RETAINED_CODE as CODE
from test_sim_batch_kept_artifacts import REMOTE, _collected
from test_sim_batch_resume_kept_paths import FILES, _corner, _Fleet, _Run

pytestmark = pytest.mark.usefixtures("bare_name_ngspice_resolution")


class _LossyFleet(_Fleet):
    """A fleet whose store has lost the objects in :attr:`lost`, which the
    job's ``report.json`` still names."""

    def __init__(self) -> None:
        super().__init__()
        self.lost: set[str] = set()

    def job_outputs(self, job_id: str) -> dict[str, str]:
        outputs = super().job_outputs(job_id)
        return {name: text for name, text in outputs.items() if name not in self.lost}


@pytest.mark.parametrize("listed", [True, False], ids=["listed", "unlisted"])
@pytest.mark.parametrize("local", ["edited", "removed"])
@pytest.mark.parametrize("field", ["raw", "waveform", "deck"])
def test_resume_does_not_report_a_local_file_the_job_no_longer_has(
    tmp_path, monkeypatch, capsys, field, local, listed
):
    run = _Run(tmp_path, monkeypatch, capsys, fleet=_LossyFleet())
    fleet = run.fleet
    code, first = run()
    assert code == 4
    (job,) = fleet.launches()
    (unit,) = fleet.units[job]
    before = _corner(first, unit)
    assert before["diagnostics"] == []
    path = run.artifact(before, field)
    filler = b"x" * path.stat().st_size
    if local == "edited":
        path.write_bytes(filler)
    else:
        path.unlink()
    fleet.lost = {f"artifacts/{unit}/{FILES[field]}"}
    fleet.listing_fails = not listed
    run.release()

    code, second = run("--resume")
    calls, _transfers = run.marks()
    replay_code, third = run("--resume")

    assert code == replay_code == 0
    assert fleet.launches(calls) == []  # the third report is the saved result
    for report in (second, third):
        corner = _corner(report, unit)
        assert corner["status"] == "pass" and corner[JOB_ID_FIELD] == job
        assert corner["measurements"] == before["measurements"]
        assert corner["artifacts"] == {**before["artifacts"], field: None}
        (note,) = corner["diagnostics"]
        assert note["code"] == CODE and note["severity"] == "warning"
        assert note["fields"] == [f"artifacts.{field}"] and note["job_id"] == job
        # The other shards' files all came back.
        others = [c for c in report["corners"] if c["corner_id"] != unit]
        assert [c["diagnostics"] for c in others] == [[], []]
        assert all(Path(p).is_file() for c in others for p in c["artifacts"].values())
    if local == "edited":
        assert path.read_bytes() == filler  # the user's file is not touched
    else:
        assert not path.exists()


def test_each_uncollected_path_is_named_and_collected_ones_are_localized(tmp_path):
    """Passes have rawfiles of their own, and the log keeps its own note."""
    local = tmp_path / "local"
    (local / "tt").mkdir(parents=True)
    (local / "tt" / "pass2.raw").write_text("another run")
    corner = {
        "status": "pass",
        "diagnostics": None,
        "artifacts": {
            "log": f"{REMOTE}/tt/ngspice.log",
            "raw": f"{REMOTE}/tt/waveform.raw",
            "waveform": f"{REMOTE}/tt/waveform.json",
            "raw_bytes": 3,
            "deck": None,
        },
        "passes": [
            {"raw": f"{REMOTE}/tt/pass1.raw"},
            {"raw": f"{REMOTE}/tt/pass2.raw"},
            {"raw": None},
        ],
    }
    files = {"tt/ngspice.log": "log", "tt/waveform.raw": "raw", "tt/pass1.raw": "1"}

    sb._install_batch_artifacts(
        [corner],
        collected_dir=str(_collected(tmp_path, files)),
        artifacts_dir=str(local),
    )

    assert corner["artifacts"] == {
        "log": str(local / "tt/ngspice.log"),
        "raw": str(local / "tt/waveform.raw"),
        "waveform": None,
        "raw_bytes": 3,
        "deck": None,
    }
    assert [p["raw"] for p in corner["passes"]] == [
        str(local / "tt/pass1.raw"),
        None,
        None,
    ]
    (note,) = corner["diagnostics"]
    assert note["fields"] == ["artifacts.waveform", "passes[1].raw"]
    assert note["message"].startswith(
        "artifacts.waveform, passes[1].raw set to null: the batch job reported"
    )
    assert "job_id" not in note
    assert (local / "tt" / "pass2.raw").read_text() == "another run"
    # Added after grading, so reassessment does not grade it.
    assert sim_reassess_corner._split_post_grade([note], []) == ([], [note])


def test_a_corner_that_reports_only_its_passes_keeps_their_paths(tmp_path):
    """The passes alone then show where the worker kept its files."""
    local = tmp_path / "local"
    corner = {
        "status": "pass",
        "diagnostics": [],
        "artifacts": dict.fromkeys(FILES),
        "passes": [{"raw": f"{REMOTE}/tt/pass{n}.raw"} for n in (1, 2)],
    }
    files = {"tt/pass1.raw": "1", "tt/pass2.raw": "2"}

    sb._install_batch_artifacts(
        [corner],
        collected_dir=str(_collected(tmp_path, files)),
        artifacts_dir=str(local),
    )

    raws = [Path(p["raw"]) for p in corner["passes"]]
    assert raws == [local / "tt/pass1.raw", local / "tt/pass2.raw"]
    assert [raw.read_text() for raw in raws] == ["1", "2"]
    assert CODE not in [d["code"] for d in corner["diagnostics"]]
