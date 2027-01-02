"""Hand-built ``--batch-set`` manifests and member directories for ``klt sim
--cancel <dir>/set-manifest.json`` tests (issue #12616). The fake fleet is
:func:`helpers.cancel_map_fakes.install`; nothing calls the cloud."""

from __future__ import annotations

import json

from helpers.cancel_map_fakes import destination
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main
from klayout_tools.sim_set import MANIFEST_FILENAME


def receipt(job, **fields):
    """A member's ``batch-receipt.json``: one job, and no bucket."""
    location = destination()
    del location["bucket_sha256"]
    return {"job_id": job, **location, "state": None, **fields}


def write_request(path, **batch):
    """A member request whose ``batch`` block declares ``batch``."""
    document = {"netlist": "amp.spice", "analysis": {"type": "op"}}
    path.write_text(json.dumps({**document, "batch": batch} if batch else document))


def write_set(tmp_path, id_lists, statuses=(), *, receipts=True):
    """A manifest as a stopped set leaves it: one member per list of job IDs,
    each with the receipt of its last job and a request that leaves the
    destination to the environment. ``statuses`` default to ``error``."""
    out = tmp_path / "out"
    members = []
    for index, ids in enumerate(id_lists):
        directory = out / f"req{index}"
        directory.mkdir(parents=True, exist_ok=True)
        if ids and receipts:
            (directory / sb.BATCH_RECEIPT_FILENAME).write_text(
                json.dumps(receipt(ids[-1]))
            )
        request = tmp_path / f"req{index}.request.json"
        write_request(request)
        status = statuses[index] if index < len(statuses) else "error"
        member = {
            "index": index,
            "request": str(request),
            "dir": str(directory),
            "status": status,
            "job_id": ids[0] if len(ids) == 1 else None,
            "job_ids": list(ids),
            "attempts": len(ids),
        }
        if status == "error":
            member["error_code"] = "set_interrupted"
        members.append(member)
    path = out / MANIFEST_FILENAME
    path.write_text(
        json.dumps({"schema_version": 1, "requests": members}, indent=2) + "\n"
    )
    return path


def cancel(path, capsys, *extra, request=None):
    """The exit status and the JSON envelope of one set cancel."""
    argv = ["sim", *([str(request)] if request else []), "--cancel", str(path)]
    code = main([*argv, "--format", "json", *extra])
    return code, json.loads(capsys.readouterr().out)


def records(path):
    """Each recorded cancel outcome, by job ID."""
    return {
        record["job_id"]: record["outcome"]
        for member in json.loads(path.read_text())["requests"]
        for record in member.get("cancel", [])
    }


def without_records(path):
    """The manifest as the set wrote it."""
    document = json.loads(path.read_text())
    for member in document["requests"]:
        member.pop("cancel", None)
    return document
