"""The output paths a detached deck submit refuses or reserves.

Split out of ``sim_decks_split_submit.py`` to keep it within its per-file
size ceiling. These checks run before the first upload, under the submit's
output-directory lock.
"""

from __future__ import annotations

import os

from . import sim_batch
from .sim_errors import SimError
from .sim_report_destination import protect_recovery_files

#: ``error.code`` when the receipt or implicit attach report would replace the map.
REPORT_OUT_COLLISION_CODE = "batch_shard_manifest_report_out"
#: A submit output would occupy a directory needed to collect a deck.
DECK_DIRECTORY_COLLISION_CODE = "batch_deck_directory_collision"


def protect_single_receipt(outdir: str, artifacts_dir: str | None) -> None:
    """Reserve the receipt of a list that is submitted as one job."""
    if artifacts_dir is not None:
        protect_recovery_files(os.path.join(outdir, sim_batch.BATCH_RECEIPT_FILENAME))


def refuse_report_out(report_out: str | None, map_path: str) -> None:
    """Check the caller's receipt destination against the actual split map."""
    if report_out and os.path.realpath(report_out) == os.path.realpath(map_path):
        raise SimError(
            f"--report-out '{report_out}' is the shard map this --submit-only "
            f"writes ('{map_path}'): the submitted receipt would replace the only "
            "map --attach can read. Pass another --report-out path",
            code=REPORT_OUT_COLLISION_CODE,
        )


def check_collection_dirs(
    slice_ids: list[list[str]],
    outdir: str,
    map_path: str,
    report_out: str | None,
    artifacts_dir: str | None,
) -> None:
    """Reserve the files written at submit, on each worker, and at attach."""
    resolved_map = os.path.realpath(map_path)
    outputs = {resolved_map: f"the shard map '{map_path}'"}
    if artifacts_dir:
        report = os.path.join(artifacts_dir, sim_batch.BATCH_REPORT_FILENAME)
        resolved_report = os.path.realpath(report)
        if resolved_report == resolved_map:
            raise SimError(
                f"The implicit attach report '{report}' resolves to the shard map "
                f"'{map_path}' and would replace it during collection. "
                "Move the report path or choose a different -o directory",
                code=REPORT_OUT_COLLISION_CODE,
            )
        outputs[resolved_report] = f"the attach report '{report}'"
    if report_out:
        outputs[os.path.realpath(report_out)] = f"--report-out '{report_out}'"
    for ids in slice_ids:
        for deck_id in ids:
            directory = os.path.join(outdir, deck_id)
            output = outputs.get(os.path.realpath(directory))
            if deck_id == sim_batch.BATCH_REPORT_FILENAME:
                output = f"the worker report '{deck_id}'"
            if output is not None:
                raise SimError(
                    f"Deck '{deck_id}' needs the directory '{directory}', "
                    f"which conflicts with {output}",
                    code=DECK_DIRECTORY_COLLISION_CODE,
                )
    protect_recovery_files(map_path)  # rechecked at publication
