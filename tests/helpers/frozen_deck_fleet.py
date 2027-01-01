"""Deck requests and a fake fleet for tests that edit a file after the submit
(issue #12422).

``test_sim_decks._FakeFleet`` copies each input from its source path when the
job is collected, and ``batch_memory_fakes`` serves a download of a job's
``inputs/`` the same way. A file edited after the submit is therefore what the
fake worker runs and what the fake bucket holds, which is the opposite of a
real job. :func:`freeze` copies every input when the job is submitted and
points the stored spec at the copies.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import replace
from pathlib import Path

from klayout_tools import sim
from klayout_tools import sim_batch as sb
from test_sim_decks import batch_deck_request, write_request

#: The file of each kind that deck ``d<i>`` alone uses, and the label a
#: refusal gives it.
FILES = {
    "deck": ("d{}.spice", "deck d{}.spice"),
    "input": ("stim{}.txt", "input stim{}.txt"),
    "include": ("inc{}.inc", "include inc{}.inc"),
}


def freeze(fleet, root: Path):
    """Make ``fleet`` keep the bytes each job was submitted with, under
    ``root``. Call it before the fleet is installed."""
    submit = fleet.submit

    def frozen_submit(config, job_id, spec, **kwargs):
        kept = root / job_id
        kept.mkdir(parents=True)
        inputs = []
        for item in spec.inputs:
            if item.local_path is not None:
                shutil.copyfile(item.local_path, kept / item.name)
                item = replace(item, local_path=str(kept / item.name))
            inputs.append(item)
        return submit(config, job_id, replace(spec, inputs=tuple(inputs)), **kwargs)

    fleet.submit = frozen_submit
    return fleet


def request_with_own_files(tmp_path: Path, count: int = 2, **batch) -> dict:
    """``count`` decks ``d<i>``, each with its own deck file, declared input
    and staged include, so that one edit changes one deck."""
    request = batch_deck_request(tmp_path)
    request["decks"] = []
    for i in range(count):
        (tmp_path / f"inc{i}.inc").write_text(f"* include {i}\n", encoding="utf-8")
        (tmp_path / f"stim{i}.txt").write_text(f"stimulus {i}\n", encoding="utf-8")
        (tmp_path / f"d{i}.spice").write_text(
            f'* deck {i}\n.include "inc{i}.inc"\n* stub-output: out/measure.raw 300\n',
            encoding="utf-8",
        )
        request["decks"].append(
            {
                "id": f"d{i}",
                "deck": f"d{i}.spice",
                "inputs": [f"stim{i}.txt"],
                "outputs": ["out/measure.raw"],
                "timeout_s": 30,
            }
        )
    request["batch"].update(batch)
    return request


def edit(tmp_path: Path, kind: str, index: int) -> str:
    """Append a line to the ``kind`` file of deck ``d<index>``; returns the
    label a refusal gives that file."""
    name, label = FILES[kind]
    with open(tmp_path / name.format(index), "a", encoding="utf-8") as handle:
        handle.write("* edited after the submit\n")
    return label.format(index)


def run(tmp_path: Path, request: dict, outdir: str = "out", **kwargs) -> dict:
    path = write_request(tmp_path, request)
    return sim.run_sim(
        str(path), backend="batch", artifacts_dir=str(tmp_path / outdir), **kwargs
    )


def watch_input_downloads(monkeypatch, damage=None) -> list[str]:
    """The job id of every ``inputs/`` download made from now on, in order.
    ``damage(directory)`` edits each downloaded tree before klt reads it."""
    inner = sb._run_subprocess
    seen: list[str] = []

    def run(argv, timeout_s):
        result = inner(argv, timeout_s)
        if "--recursive" in argv:
            source, directory = argv[argv.index("cp") + 1 :][:2]
            seen.append(source.split("/")[-3])
            if damage is not None:
                damage(Path(directory))
        return result

    monkeypatch.setattr(sb, "_run_subprocess", run)
    return seen


def drop_uploaded(name: str):
    """Remove one file from the recursive download, keeping its manifest entry."""

    def damage(directory: Path) -> None:
        (path,) = directory.glob(f"*-{name}")
        path.unlink()

    return damage


def limit_evidence(monkeypatch, *, rows=True, records=True) -> None:
    """Simulate missing report hashes or unavailable completion records."""
    collect = sb.collect_outputs

    def limited(config, job_id, local_dir, **kwargs):
        collect(config, job_id, local_dir, **kwargs)
        path = Path(local_dir) / sb.BATCH_REPORT_FILENAME
        report = json.loads(path.read_text(encoding="utf-8"))
        for row in report["units"]:
            if not rows:
                row.update(deck_sha256=None, input_sha256=None, include_sha256=None)
            if not records:
                unit = Path(local_dir) / sb.BATCH_ARTIFACTS_DIRNAME / row["id"]
                (unit / "unit.json").unlink()
        path.write_text(json.dumps(report), encoding="utf-8")

    monkeypatch.setattr(sb, "collect_outputs", limited)
