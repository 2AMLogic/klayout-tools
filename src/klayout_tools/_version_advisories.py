"""``--check``'s non-fatal engine-version advisories (issues #1373, #9670).

Split out of :mod:`klayout_tools._provenance` for its file-size ratchet
ceiling -- the :mod:`klayout_tools._engine_remedy` precedent: re-imported
there by name, so ``_provenance.version_drift_advisories`` keeps resolving
for ``klt lvs`` and ``klt erc``. Reads only ``build_identity`` and the shared
path getter, never :mod:`klayout_tools._provenance`.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from . import build_identity
from ._report_verify import get_path

#: `provenance` fields `--check` treats as a non-fatal *advisory*
#: rather than a hash-integrity failure (issue #1373). `klt_version` and
#: `klayout_version` are included because they answer the question `--check`
#: was previously silent on: "did the engine itself change between the
#: committed run and now". `provenance.pdk.version` is deliberately left out
#: -- unlike the tool build, a PDK release routinely differs by design
#: between machines/CI runners without implying anything about *this*
#: report's reproducibility, so folding it in here would make the advisory
#: noisy rather than informative. This mirrors -- but is a distinct read
#: path from -- `_report_verify.VOLATILE_PROVENANCE_PATHS`, which excludes
#: all three fields from `--rerun`'s drift diff (#1106); that exclusion is
#: unchanged by this constant.
#:
#: `klayout_module_version` (issues #5660/#9670) is the wheel axis of a
#: *binary-backed* report, whose `klayout_version` is the standalone
#: application's own -- not comparable with the running wheel, so
#: :func:`version_drift_advisories` swaps it for this entry there.
VERSION_ADVISORY_FIELDS: tuple[tuple[str, Callable[[], str | None]], ...] = (
    ("klt_version", build_identity.build_version),
    ("klayout_version", build_identity.klayout_version),
    ("klayout_module_version", build_identity.klayout_version),
)


def version_drift_advisories(committed: dict[str, Any]) -> list[dict[str, Any]]:
    """Non-fatal advisories (issue #1373) naming any `provenance.<field>` in
    `VERSION_ADVISORY_FIELDS` that differs between `committed` and the
    engine currently running `--check`. A missing value on either side (an
    older report predating these fields, or an unresolvable current
    version) is "unknown", not "drift" -- it is silently skipped rather than
    reported, so `--check` never crashes or false-positives on a report
    format gap.

    A report carrying `provenance.klayout_module_version` is binary-backed
    (issues #5660/#9670): its `klayout_version` names the application that
    ran the deck, which the running wheel says nothing about, so only the
    wheel axis is compared (`klt env-provenance check-engine` compares the
    application).
    """
    advisories = []
    provenance = committed.get("provenance")
    binary_backed = isinstance(provenance, dict) and (
        "klayout_module_version" in provenance
    )
    for field, current_getter in VERSION_ADVISORY_FIELDS:
        if binary_backed and field == "klayout_version":
            continue
        report_value = get_path(committed, ("provenance", field))
        current_value = current_getter()
        if report_value is None or current_value is None:
            continue
        if report_value == current_value:
            continue
        advisories.append(
            {
                "field": f"provenance.{field}",
                "report": report_value,
                "current": current_value,
            }
        )
    return advisories
