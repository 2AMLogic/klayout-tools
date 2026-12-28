"""The pre-launch checks a batch submit makes against the published runner
identities, beyond the version gate (:mod:`klayout_tools.sim_batch_runner_version`):
the request-feature gate (issues #2901, #3249) and the ``engine_version``
*minimum* warning (issue #11264). Both read the one snapshot
:func:`klayout_tools.sim_batch.resolve_batch_config` takes of the batch image
pointer, before any S3 write or launch.

The request-feature gate refuses, or warns and reports, when every candidate
image's ``klt`` predates a request feature the request uses; it moved here
from :mod:`klayout_tools.sim_batch` when that module hit its size ratchet.

The minimum warning: a ``">=MAJOR"`` / ``">=MAJOR.MINOR"`` pin (issue #11215,
merge ``8370dd954``) is forwarded to the runner unchanged, and a runner ``klt``
built before the form existed rejects it as an invalid ``engine_version`` --
on the instance, after launch, before any corner simulates -- so the submitter
pays for a job whose units report ``batch_job_failed`` and whose missing
version then fails the post-run check with ``engine_version_unreported``. Neither
earlier pre-submit check sees that coming: the engine-pin refusal
(:func:`klayout_tools.sim_pin_settle._enforce_published_engine_version_pin`)
compares *ngspice* versions, and the runner gate compares ``klt`` major.minor
only. So for a request whose pin is a minimum, config resolution leaves a
diagnostic naming the old or unknown candidates on the config, under either
``runner_version_check``. Its stderr line is held back
(:class:`HeldWarning`) until every refusal check has passed -- the submit path
prints it right before the first S3 write, a dry run after its job assessment
-- so a refused request announces no launch risk. It never refuses: the
pointer is publication metadata, not a probe of the instance that launches,
and a development build's version does not say which commits it contains.
The existing refusals and the post-run check stay authoritative,
and ``runner_version_check`` does not relax the warning -- the form is a
request-level need, not version-skew policy.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any, Final, Literal

from . import _warn
from .sim_batch_contract import BATCH_RUNNER_FEATURE_CODE
from .sim_batch_contract_spec import (
    _MANDATORY_RUNNER_FEATURES,
    _missing_runner_features,
    _release_key,
    _request_features,
)
from .sim_batch_features import _feature_diagnostic, warn_unverified_features
from .sim_batch_image import separate_image_profile
from .sim_batch_runner_version import _UNKNOWN_RUNNER_CAUSES
from .sim_engine_version import (
    ENGINE_VERSION_UNREPORTED_CODE,
    MinimumVersion,
    format_pin,
    validate_engine_version_pin,
)
from .sim_errors import SimError

if TYPE_CHECKING:
    from .sim_batch import BatchConfig

# --- the request-feature gate (issues #2901, #3249) --------------------- #


def _enforce_published_runner_features(
    request: dict[str, Any], assessment: dict[str, Any]
) -> dict[str, Any] | None:
    """Check all features before upload or launch (#3249). A legacy entry, unknown
    runner version or capable image defers to runner preflight. With no images,
    warn_unverified_features warns for mandatory features (#7062). If all images lack
    features, mandatory gaps always refuse. Other gaps refuse under enforce or warn
    on stderr and return the _feature_diagnostic result under warn (#2901)."""
    features = _request_features(request)
    images = assessment["images"]
    if not images:
        return warn_unverified_features(
            sorted(_MANDATORY_RUNNER_FEATURES.intersection(features)),
            assessment.get("client_klt_version"),
        )
    if not features:
        return None
    gaps = [
        _missing_runner_features(features, image["klt_version"]) for image in images
    ]
    if any(not gap for gap in gaps):  # unknown (None) or complete (empty)
        return None
    missing = sorted({name for gap in gaps for name in gap or ()})
    mandatory = bool(_MANDATORY_RUNNER_FEATURES.intersection(missing))
    versions = ", ".join(sorted({str(image["klt_version"]) for image in images}))
    message = (
        f"the request uses {', '.join(missing)}, which the fleet runner image "
        f"(klt {versions}) predates; the submitting client is klt "
        f"{assessment['client_klt_version']}"
    )
    if mandatory:
        raise SimError(
            f"backend 'batch' refused before submission: {message} -- the "
            "request was not submitted and no instance was launched; a "
            "runner that predates this feature would drop it, so "
            "runner_version_check does not relax this (rebuild the runner "
            "image from a release that has the feature; see docs/cli/sim.md)",
            code=BATCH_RUNNER_FEATURE_CODE,
        )
    if assessment["check"] != "enforce":
        _warn.warn(f"klt sim: warning: {message}; submitting anyway")
        return _feature_diagnostic(
            missing, versions, assessment["client_klt_version"], "manifest"
        )
    raise SimError(
        f"backend 'batch' refused before submission: {message} -- the request "
        "was not submitted and no instance was launched (rebuild the runner "
        "image from a release that has the feature, or set "
        'request.batch.runner_version_check to "warn"; see docs/cli/sim.md)',
        code=BATCH_RUNNER_FEATURE_CODE,
    )


# --- the engine_version minimum warning (issue #11264) -------------------- #


#: The newest klt release verified to lack the minimum form: tag ``v0.10.13``
#: has no ``sim_engine_version.py``.
LAST_RELEASE_WITHOUT_ENGINE_MINIMUM: Final = "0.10.13"

#: The first klt release whose runner parses the minimum form (merge
#: ``8370dd954``). ``None`` while this is not recorded: releases up to
#: :data:`LAST_RELEASE_WITHOUT_ENGINE_MINIMUM` then predate the form and later
#: ones are unverified -- the automated version bump does not edit this file,
#: so a released client can carry ``None``. Set it to the release segment
#: ``git tag --contains 8370dd954`` names, never to a guess; the comparison is
#: patch-aware from then on.
ENGINE_MINIMUM_RUNNER_RELEASE: str | None = None

#: Top-level ``diagnostics[]`` warning: at least one candidate image runs a
#: released ``klt`` that predates the minimum form.
BATCH_RUNNER_LACKS_ENGINE_MINIMUM_CODE = "batch_runner_lacks_engine_version_minimum"
#: Top-level ``diagnostics[]`` warning: no candidate is known to predate the
#: form, but at least one's support could not be read (no published identity,
#: an unreadable version or a development build).
BATCH_RUNNER_ENGINE_MINIMUM_UNVERIFIED_CODE = (
    "batch_runner_engine_version_minimum_unverified"
)

#: How a runner ``klt`` version reads for the minimum form. A diagnostic's
#: ``images[].support`` is the latter two: the image is known to predate the
#: form, or its support could not be read.
RunnerSupport = Literal["supported", "predates", "unknown"]

_KNOWN: Final[RunnerSupport] = "supported"
_PREDATES: Final[RunnerSupport] = "predates"
_UNKNOWN: Final[RunnerSupport] = "unknown"


#: A complete klt version identity, the shapes
#: :func:`klayout_tools._version_scheme.render` declares: a release, an
#: optional ``.devN`` and an optional local label. Anything else is unreadable;
#: a numeric prefix alone does not identify a build.
_IDENTITY: Final = re.compile(
    r"(?P<release>\d+(?:\.\d+)+)(?P<dev>\.dev\d+)?"
    r"(?:\+[0-9A-Za-z]+(?:\.[0-9A-Za-z]+)*)?"
)


def minimum_runner_support(version: str | None) -> RunnerSupport:
    """Whether a runner ``klt`` version is known to parse the minimum form:
    ``"supported"`` or ``"predates"`` for a release, compared patch-aware
    against :data:`ENGINE_MINIMUM_RUNNER_RELEASE`; ``"unknown"`` for an
    unreadable version, a development build, or -- with no boundary recorded
    -- a release newer than :data:`LAST_RELEASE_WITHOUT_ENGINE_MINIMUM`. A
    development build's ``X.Y.(Z+1).devN`` segment names the release it is
    working towards, not the commits it contains, so it cannot be read for the
    form."""
    identity = _IDENTITY.fullmatch(version or "")
    if identity is None or identity["dev"]:
        return _UNKNOWN
    boundary = ENGINE_MINIMUM_RUNNER_RELEASE
    runner = _release_key(identity["release"])
    edge = _release_key(boundary or LAST_RELEASE_WITHOUT_ENGINE_MINIMUM)
    assert runner is not None and edge is not None
    if boundary is None:
        return _PREDATES if runner <= edge else _UNKNOWN
    return _PREDATES if runner < edge else _KNOWN


def _minimum_pin(request: dict[str, Any]) -> MinimumVersion | None:
    """The request's pin when it is a minimum. A malformed pin is not this
    module's finding: ``klt sim`` refused it before resolving a config, so
    nothing is raised here."""
    try:
        pin = validate_engine_version_pin(request)
    except SimError:
        return None
    return pin if isinstance(pin, MinimumVersion) else None


def _running(image: dict[str, Any]) -> str:
    version = image.get("klt_version") or "<unknown>"
    return f"pdk {image.get('pdk')}, region {image.get('region')} running klt {version}"


def _remedy() -> str:
    if ENGINE_MINIMUM_RUNNER_RELEASE is None:
        return (
            "update the runner image to a klt release that has the form (newer "
            f"than {LAST_RELEASE_WITHOUT_ENGINE_MINIMUM}), or rebuild it from a "
            "build of main that includes it"
        )
    return (
        f"update the runner image to klt {ENGINE_MINIMUM_RUNNER_RELEASE} or "
        "later, or rebuild it from a build that includes the form"
    )


def _unknown_causes(
    request: dict[str, Any], unknown: list[dict[str, Any]], reason: str | None
) -> str:
    """Why support cannot be verified: the unknown candidates, or -- with no
    published identity at all -- the pointer's own reason."""
    if not unknown:
        pdk = (request.get("models") or {}).get("pdk")
        if separate_image_profile(str(pdk) if pdk else None):
            return (
                f"pdk {pdk} runs on a separate image profile whose runner the "
                "batch pointer does not describe"
            )
        cause = _UNKNOWN_RUNNER_CAUSES.get(reason, _UNKNOWN_RUNNER_CAUSES[None])[0]
        return (
            "the batch image pointer publishes no runner klt identity for this request"
            + cause
        )
    causes = []
    for image in unknown:
        identity = _IDENTITY.fullmatch(str(image.get("klt_version") or ""))
        if identity is None:
            cause = "carries no readable klt version"
        elif identity["dev"]:
            cause = (
                "is a development build, whose version does not show whether it "
                "includes the form"
            )
        else:
            cause = (
                f"is a release newer than {LAST_RELEASE_WITHOUT_ENGINE_MINIMUM}, "
                "and this client does not record which release first has the form"
            )
        causes.append(f"{_running(image)} {cause}")
    return "; ".join(causes)


class HeldWarning:
    """A stderr warning line held back until the refusal checks have passed,
    then printed once however many jobs the run submits: shards share it."""

    def __init__(self, diagnostic: dict[str, Any]) -> None:
        self._line: str | None = f"klt sim: warning: {diagnostic['message']}"
        self._lock = threading.Lock()

    def announce(self) -> None:
        """Print the line unless it already was. A second shard's thread waits
        for the first one's print, so no upload overtakes it."""
        with self._lock:
            line, self._line = self._line, None
            if line is not None:
                _warn.warn(line)


def engine_minimum_diagnostic(
    request: dict[str, Any], assessment: dict[str, Any]
) -> dict[str, Any] | None:
    """The top-level ``diagnostics[]`` warning for a minimum ``engine_version``
    pin; ``None`` for an exact pin, no pin, or a published image set whose
    every candidate is a release that has the form. Prints nothing
    (:class:`HeldWarning` does, later).

    ``assessment`` is :func:`klayout_tools.sim_batch._assess_published_runner`'s
    -- its ``images`` are the pointer snapshot, reused without another read.
    Every old or unknown candidate is a possible risk and is listed under
    ``images[]`` with its ``support``, even when another candidate has the
    form: which image the fleet launches is not the client's to pick. With no
    published identity at all the entry says support cannot be verified. The
    finding is advisory only; the caller submits as before.
    """
    pin = _minimum_pin(request)
    if pin is None:
        return None
    images = assessment["images"]
    graded = [
        (image, minimum_runner_support(image.get("klt_version"))) for image in images
    ]
    risk = [(image, found) for image, found in graded if found != _KNOWN]
    if images and not risk:
        return None
    pin_text = format_pin(pin)
    if ENGINE_MINIMUM_RUNNER_RELEASE is None:
        boundary = (
            f"klt releases through {LAST_RELEASE_WITHOUT_ENGINE_MINIMUM} lack "
            "it; the first supporting release was pending when this client was "
            "built"
        )
    else:
        boundary = f"a runner klt understands it from {ENGINE_MINIMUM_RUNNER_RELEASE}"
    consequence = (
        "a runner without the form would reject the pin as invalid after "
        "launch, before any corner simulates, and the run would still fail "
        f"closed with {ENGINE_VERSION_UNREPORTED_CODE}"
    )
    names = "; ".join(_running(image) for image, _ in risk)
    if any(found == _PREDATES for _, found in risk):
        code = BATCH_RUNNER_LACKS_ENGINE_MINIMUM_CODE
        plural = len(risk) > 1
        finding = (
            f"engine_version {pin_text} is a minimum, and the fleet runner "
            f"image{'s' if plural else ''} the batch pointer publishes ({names}) "
            f"{'predate' if plural else 'predates'}"
        )
        if any(found == _UNKNOWN for _, found in risk):
            finding += " or may predate"
        finding += f" the minimum form ({boundary})"
        current = [image for image, found in graded if found == _KNOWN]
        if current:
            has = "have" if len(current) > 1 else "has"
            finding += (
                f" -- while {'; '.join(_running(image) for image in current)} "
                f"{has} it, but which image launches is the fleet's choice"
            )
        finding += f"; {consequence}"
    else:
        code = BATCH_RUNNER_ENGINE_MINIMUM_UNVERIFIED_CODE
        finding = (
            f"engine_version {pin_text} is a minimum, and whether the fleet "
            "runner knows the minimum form cannot be verified before launch: "
            + _unknown_causes(
                request, [image for image, _ in risk], assessment.get("reason")
            )
            + f" -- {consequence}"
        )
    message = f"{finding} -- {_remedy()} (see docs/cli/sim.md)"
    return {
        "code": code,
        "severity": "warning",
        "message": message,
        "engine_version": pin_text,
        "first_supporting_release": ENGINE_MINIMUM_RUNNER_RELEASE,
        "images": [
            {
                "pdk": image.get("pdk"),
                "region": image.get("region"),
                "klt_version": image.get("klt_version"),
                "support": found,
            }
            for image, found in risk
        ],
        "runner_klt_version": ", ".join(
            sorted(
                {
                    str(image["klt_version"])
                    for image, _ in risk
                    if image.get("klt_version")
                }
            )
        )
        or None,
        "client_klt_version": assessment.get("client_klt_version"),
        "source": "manifest",
    }


def reconcile_engine_minimum(
    request: dict[str, Any], configs: Sequence[BatchConfig]
) -> list[BatchConfig]:
    """``configs`` -- one per job of a split deck list, each holding its own
    pointer read -- sharing one minimum-pin finding and one stderr line. The
    finding is rebuilt from every image any read returned, so a read that
    failed cannot hide an old runner another one saw."""
    found = [c.engine_minimum_diagnostic for c in configs]
    first = next((diagnostic for diagnostic in found if diagnostic), None)
    if first is None:
        return list(configs)
    images = {
        (image.get("pdk"), image.get("region"), image.get("klt_version")): image
        for config in configs
        for image in config.runner_images or []
    }
    diagnostic = engine_minimum_diagnostic(
        request,
        {
            "images": list(images.values()),
            "reason": next(
                (c.runner_read_reason for c in configs if c.runner_read_reason), None
            ),
            "client_klt_version": first["client_klt_version"],
        },
    )
    held = HeldWarning(diagnostic) if diagnostic else None
    return [
        replace(config, engine_minimum_diagnostic=diagnostic, held_warning=held)
        for config in configs
    ]
