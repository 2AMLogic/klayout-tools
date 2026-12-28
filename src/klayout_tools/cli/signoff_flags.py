"""``klt signoff`` flag-combination validation (issue #5527).

The modes ``klt signoff`` offers are mutually exclusive, and several of its
flags only mean anything in one of them. Deciding that is pure
``args``-inspection with no I/O beyond one ``isdir``, so it lives here
rather than inside :func:`klayout_tools.cli.signoff_cmd.run` -- which keeps
that dispatcher under the complexity ratchet and lets
:mod:`klayout_tools.cli.signoff_repin_cmd` share the ``--repo-root`` check
instead of restating its wording.

Each function returns the one-line refusal message, or ``None`` when the
invocation is fine; the caller owns the envelope and the exit code. The one
exception is :func:`grading_scopes`: not a check but the per-run context the
report modes grade inside, entered as those flags ask for it (issue #10106).
"""

from __future__ import annotations

import argparse
import contextlib
import os
from collections.abc import Iterator

from ..signoff_artifact import artifact_resolution
from ..signoff_require_build import require_grading_ruleset_problem
from ..signoff_runset import reproducible_rendering


def repo_root_problem(repo_root: str | None) -> str | None:
    """Issue #2878: an explicit ``--repo-root`` that is not an existing
    directory is refused, never silently ignored -- grading that *looks*
    right while resolving against nothing would be worse than the error."""
    if repo_root is not None and not os.path.isdir(repo_root):
        return f"--repo-root '{repo_root}' is not an existing directory"
    return None


def mode_flag_problem(
    args: argparse.Namespace,
    manifest_source: str | None,
    fleet_source: str | None,
) -> str | None:
    """The reason the report modes cannot run as invoked, or ``None``.

    Extracted from :func:`run` (issue #5527) so adding ``--repin``'s own
    dispatch did not push it past the complexity ratchet; the checks, their
    order and their wording are unchanged.
    """
    graded = manifest_source or fleet_source
    if manifest_source and fleet_source:
        return "--manifest and --fleet are mutually exclusive"
    if getattr(args, "tiers_doc", None) and not graded:
        return (
            "--tiers-doc only applies to --manifest/--fleet (envelope "
            "aggregation does not read the design-evidence-tiers doc)"
        )
    if getattr(args, "check", None) and not graded:
        return (
            "--check only applies to --manifest/--fleet (it verifies a "
            "committed tier/fleet report still reproduces from its manifest; "
            "envelope aggregation produces no such report)"
        )
    repo_root = getattr(args, "repo_root", None)
    if repo_root is not None and not graded:
        return (
            "--repo-root only applies to --manifest/--fleet (envelope "
            "aggregation re-hashes no input artifacts)"
        )
    return repo_root_problem(repo_root)


def describe_grader_problem(
    args: argparse.Namespace, manifest_source: str | None, fleet_source: str | None
) -> str | None:
    """Reject inputs that would be ignored when describing this build's rules."""
    if args.files or manifest_source or fleet_source:
        return (
            "--describe-grader cannot be combined with <file> arguments, "
            "--manifest, or --fleet"
        )
    if getattr(args, "tiers_doc", None):
        return (
            "--tiers-doc is not meaningful with --describe-grader -- it "
            "always reports this build's own shipped grading rules, never "
            "an overridden doc's item list"
        )
    if getattr(args, "check", None):
        return (
            "--check is not meaningful with --describe-grader -- it verifies "
            "a committed tier/fleet report, and this mode renders none"
        )
    if getattr(args, "repo_root", None) is not None:
        return (
            "--repo-root is not meaningful with --describe-grader -- it "
            "grades no evidence, so there are no repo-scoped inputs to resolve"
        )
    return None


def reproducible_problem(
    args: argparse.Namespace, manifest_source: str | None, fleet_source: str | None
) -> str | None:
    """Issue #10106 (runset re-hash) and #11337 (``deck_drift``):
    ``--reproducible`` changes how the report modes render a cited deck's
    live comparison against this host, so it is refused wherever it would be
    silently ignored -- the same "only applies to" guard ``--repo-root``
    uses."""
    if getattr(args, "reproducible", False) and not (manifest_source or fleet_source):
        return (
            "--reproducible only applies to --manifest/--fleet (only a "
            "tier or fleet report cites a deck whose live comparison it "
            "could render without)"
        )
    return None


def pre_dispatch_problem(
    args: argparse.Namespace, manifest_source: str | None, fleet_source: str | None
) -> str | None:
    """Validate the grading pin, the artifact manifest and ``--reproducible``
    before any mode reads inputs."""
    return (
        require_grading_ruleset_problem(
            getattr(args, "require_grading_ruleset", None),
            manifest_source,
            fleet_source,
        )
        or artifact_manifest_problem(args, manifest_source, fleet_source)
        or reproducible_problem(args, manifest_source, fleet_source)
    )


@contextlib.contextmanager
def grading_scopes(args: argparse.Namespace) -> Iterator[None]:
    """The context the ``--manifest``/``--fleet`` report modes grade in, as
    their flags ask for it: artifact resolution for ``--artifact-manifest``
    (issue #4063), and the host-independent deck disclosures for
    ``--reproducible`` (issues #10106 and #11337), off unless asked for."""
    with (
        artifact_resolution(getattr(args, "artifact_manifest", None)),
        reproducible_rendering(getattr(args, "reproducible", False)),
    ):
        yield


def artifact_manifest_problem(
    args: argparse.Namespace, manifest_source: str | None, fleet_source: str | None
) -> str | None:
    if not getattr(args, "artifact_manifest", None):
        return None
    if (
        getattr(args, "repin", False)
        or getattr(args, "attest", None) is not None
        or getattr(args, "describe_grader", False)
    ):
        return "--artifact-manifest requires --manifest/--fleet report grading"
    if not (manifest_source or fleet_source):
        return (
            "--artifact-manifest only applies to --manifest/--fleet (envelope "
            "aggregation resolves no citations)"
        )
    return None
