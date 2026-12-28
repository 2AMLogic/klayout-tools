"""The git-index state of a record-format records file (issue #11578).

Both gates of the record format read the committed records file, and only
one of them asked whether git tracks it. ``klt signoff --manifest`` drops an
untracked candidate before opening it (issue #5857,
:mod:`klayout_tools._git_tracked`), so a records file nobody had ``git
add``ed -- the state ``--records`` leaves the pair in -- graded
``unverifiable_provenance`` under the one ``records_unreadable`` reason a
missing or malformed file also carries, with no ``detail.hint``; ``--attest
--check`` reads the working tree and said ``match``. This module names that
condition for each gate: :func:`grader_reason` for the member ``reason``
and the ``hint`` that goes with it, :func:`untracked` for ``--check``.

The index is a membership filter, not the content source: a tracked records
file is read from the working tree, and staged-but-modified is the line
drift ``--check`` already reports. Nothing here grades.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from ._git_tracked import is_untracked_working_tree_file, repo_scoped_candidates
from .signoff_store_pin import _graded_checkout_root

#: The records file's own ``reason`` on an ``unverifiable``
#: ``detail.artifact_binding.members[]`` entry, beside the ``records_*``
#: vocabulary of :func:`~.signoff_input_set.fold_records`: the grading
#: checkout's index does not track the file.
UNTRACKED = "records_untracked"

#: ``detail.hint`` for each records-file ``reason`` that has a remedy.
REASONS: dict[str, str] = {
    UNTRACKED: (
        "the git index does not track the records file, and the index is the "
        "grading basis (issue #5857): `git add` it and commit it with the "
        "envelope, then grade again"
    ),
}


def grader_reason(
    records: str,
    spec: Mapping[str, Any],
    evidence_dir: str | None,
    repo_root: str | Path | None,
) -> str:
    """Why the grader could not read the repo-relative ``records`` file:
    :data:`UNTRACKED` when the graded checkout's index does not track it --
    the #5857 filter dropped the one candidate before it was opened -- else
    ``records_unreadable``: a file that is missing, malformed or empty. Asked
    of the filter's own candidates and root (issue #9327), so the two cannot
    disagree; a tree with no index to ask never says untracked."""
    candidates = repo_scoped_candidates(
        {"path": records, "scope": "repo"}, spec, evidence_dir, repo_root
    )
    root = _graded_checkout_root(spec, repo_root)
    if any(is_untracked_working_tree_file(c, checkout_root=root) for c in candidates):
        return UNTRACKED
    return "records_unreadable"


def untracked(records_file: str | None) -> bool:
    """Whether the git index of ``records_file``'s own checkout does not
    track it: ``False`` for no file, or a tree with no index to ask."""
    return records_file is not None and is_untracked_working_tree_file(records_file)
