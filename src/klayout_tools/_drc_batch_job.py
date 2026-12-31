"""The job half of ``klt drc --backend batch``: what runs on the runner.

Split out of :mod:`klayout_tools.drc_batch`, which owns the entry point, the
input tree, the transport calls and the collected report, so each file stays
under the per-file size ratchet (as :mod:`klayout_tools.lvs_batch_job` is for
LVS). Here: the job's constants, its error class and :func:`build_job_spec`.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

from . import (
    _batch_common,
    _drc_batch_deck_pin,
    _drc_batch_runner_floor,
    drc_checkpoint,
    sim_batch,
)
from ._batch_tree import BATCH_REQUEST_FILENAME
from .drc import DrcError

if TYPE_CHECKING:
    from ._drc_batch_release_input import ReleaseInput

#: ``--backend`` > ``$KLT_DRC_BACKEND`` > ``local``. A dedicated variable, as
#: for ``klt extract``: a host's blanket sim default must not reroute DRC.
BACKEND_ENV = "KLT_DRC_BACKEND"

BATCH_TREE_FILENAME = "tree.tar.gz"
BATCH_JOB_TOOL = "klayout"


class DrcBatchError(DrcError):
    """A :class:`~klayout_tools.drc.DrcError` that also carries the batch
    job id and the transport's ``details``, as :class:`ExtractError` does on
    the extract batch path. ``code`` becomes the envelope's ``error.code``."""

    def __init__(
        self,
        message: str = "",
        code: str | None = None,
        job_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, code=code)
        self.job_id = job_id
        self.details = {**(details or {}), **({"job_id": job_id} if job_id else {})}


def build_job_spec(
    *,
    tarball_path: str,
    pdk: str,
    timeout_s: float,
    client_version: str | None = None,
    version_check: str = "enforce",
    request: dict[str, Any] | None = None,
    release: ReleaseInput | None = None,
) -> sim_batch.BatchJobSpec:
    """The DRC job: runner-version preflight, the request's runner-version
    floors and curated deck-pin check (before the tree is unpacked), extract
    the tree, the ``klayout`` deck-pin check (from the tree's root), run
    ``klt drc request.json`` there under ``timeout`` (report to
    ``report.json``, stderr teed to ``stderr.log``, per-rule checkpoint to
    ``drc-checkpoint.ndjson``). Exit 3/4 are verdicts carried by the report
    and finish the job ``done``; other non-zero exits fail it. A ``release``
    layout (issue #12363) is fetched and verified just before ``klt drc``,
    which then gets what is left of ``timeout_s``."""
    request = request or {}
    budget = str(int(math.ceil(timeout_s)))
    fetch = ""
    if release is not None:
        fetch, budget = release.fetch_script(int(budget)), '"$kt"'
    command = _batch_common.build_job_command(
        tree_member=BATCH_TREE_FILENAME,
        run=(
            _drc_batch_deck_pin.in_tree_script(request, BATCH_REQUEST_FILENAME)
            + fetch
            + f'{drc_checkpoint.CHECKPOINT_ENV}="$EDA_OUTPUT_DIR/'
            f'{drc_checkpoint.CHECKPOINT_FILENAME}" '
            f"{BACKEND_ENV}=local timeout --kill-after=30 "
            f"{budget} "
            f"klt drc {BATCH_REQUEST_FILENAME} --format json"
        ),
        err_cls=DrcBatchError,
        stdout_target=sim_batch.BATCH_REPORT_FILENAME,
        client_version=client_version,
        version_check=version_check,
        tree_root_subdir="",
        extra_tail="case $rc in 3|4) rc=0;; esac",
        preflight_extra=(
            _drc_batch_runner_floor.preflight_script(request)
            + _drc_batch_deck_pin.preflight_script(request)
        ),
    )
    return _batch_common.build_job_spec(
        cmd=command,
        tool=BATCH_JOB_TOOL,
        pdk_variant=pdk,
        tree_member=BATCH_TREE_FILENAME,
        tree_label="layout tree",
        tarball_path=tarball_path,
        timeout_s=timeout_s,
    )
