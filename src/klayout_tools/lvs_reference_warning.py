"""Warn when a saved ``klt lvs`` report omits a Git-ignored reference (#12214).

The early check runs before extraction, so a text-mode user hears of it before a
long run. The report-time check reads the checkout verdict that fills the
report's ``reference`` envelope, so it covers ignore rules changed mid-run.
"""

from __future__ import annotations

from typing import Any

from . import _warn, env_provenance
from ._paths import resolve_relative
from .env_provenance_repo import excluded_relative_path
from .env_provenance_walk import common_repo_root

_WARNING = (
    "klt: warning: request.reference.netlist names a Git-ignored file, so the "
    "saved report omits its location. Keep the reference and verify it with "
    "'klt lvs --check REPORT --reference PATH'."
)


def input_checkout(layout: str, reference: str) -> str | None:
    """The one checkout both of a report's input envelopes are scoped to."""
    return common_repo_root(
        [layout, reference], find_repo_root=env_provenance.find_checkout_root
    )


def warn_if_reference_ignored(
    layout: dict[str, Any], reference: dict[str, Any], request_dir: str
) -> bool:
    """Warn before extraction, and return whether the warning was printed.

    A deferred (``--format json``) warning is printed beside the finished report,
    so it is left to :func:`warn_if_report_omits_reference`. Path errors are left
    to LVS validation.
    """
    if _warn.is_armed():
        return False
    layout_name = layout.get("file", layout.get("netlist"))
    reference_name = reference.get("netlist")
    if not isinstance(layout_name, str) or not isinstance(reference_name, str):
        return False
    try:
        layout_path = resolve_relative(layout_name, request_dir)
        reference_path = resolve_relative(reference_name, request_dir)
        root = input_checkout(layout_path, reference_path)
        ignored_reference = excluded_relative_path(reference_path, root)
    except (OSError, ValueError):
        return False
    if ignored_reference is None:
        return False
    _warn.warn(_WARNING)
    return True


def warn_if_report_omits_reference(
    reference_path: str, repo_root: str | None, *, already_warned: bool
) -> None:
    """Warn from the verdict that fills the report, unless already warned."""
    if not already_warned and excluded_relative_path(reference_path, repo_root):
        _warn.warn(_WARNING)
