"""``klt sta``'s ``engine_version``: the build its own sessions announced
(issue #12595).

Every corner session opens its output with OpenROAD's ``OpenROAD <version>``
banner, which names the build that timed that corner. The one-shot
``openroad -version`` probe has a fixed 5 s budget, and behind a container
wrapper every invocation pays ``docker run`` startup, so on a loaded host the
probe can time out while every session, with its own larger budget, completes.
The banners are therefore read first, as ``klt place-and-route`` (issue
#10155) and ``klt extract``'s OpenRCX engine read theirs, and the probe is
the fallback for a run whose sessions printed none.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from ._openroad_engine import openroad_version
from ._openroad_io import openroad_banner_version

#: The ``warnings`` entry of a report that names no engine build at all.
UNRESOLVED_WARNING = (
    "engine version unresolved: engine_version is null because no corner "
    "session's output opens with the OpenROAD banner and the openroad "
    "-version probe failed, timed out or printed no version; this report "
    "does not name the engine build that produced it"
)

#: How :func:`mixed_warning` lists the sessions that printed no banner.
NO_BANNER = "no banner"

#: One corner session: ``_run_corner_session``'s ``resolution`` (its
#: ``corner`` and ``engine_build``) and the session's interconnect corner,
#: ``None`` unless the request's ``spef`` is a map.
Session = tuple[Mapping[str, Any], str | None]


def build(stdout: str) -> str | None:
    """The build one completed corner session's ``stdout`` opens with, or
    ``None`` (:func:`~._openroad_io.openroad_banner_version`'s strict rule:
    the first line, exactly the banner)."""
    return openroad_banner_version(stdout)


def _labelled(sessions: Sequence[Session]) -> list[tuple[str, str | None]]:
    """``(label, build)`` per session: ``<corner>``, or
    ``<corner>,<interconnect corner>`` on a map-form ``spef`` run, as
    ``--check`` labels the session's ``corners[]`` entry."""
    return [
        (
            ",".join(filter(None, (resolution["corner"], interconnect))),
            resolution["engine_build"],
        )
        for resolution, interconnect in sessions
    ]


def mixed_warning(builds: list[tuple[str, str | None]]) -> str:
    """The ``warnings`` entry of a ``corners[]`` report whose sessions name
    more than one build: each build with the corners it timed, in first-seen
    order, and the corners whose session printed no banner."""
    grouped: dict[str, list[str]] = {}
    for corner, named in builds:
        grouped.setdefault(named or NO_BANNER, []).append(corner)
    each = "; ".join(f"{named}: {', '.join(names)}" for named, names in grouped.items())
    return (
        "engine version mixed: engine_version is null because this run's "
        f"corner sessions name more than one OpenROAD build ({each}); this "
        "report does not name a single engine build"
    )


def resolve(sessions: Sequence[Session]) -> tuple[str | None, dict[str, Any]]:
    """One run's ``engine_version``, and its ``warnings`` field.

    ``sessions`` is every corner session of the run, in run order. When their
    banners name one build, that build is the version and the probe is not
    launched. When they name more than one, no single build is true of the
    run: the version is ``None`` and the warning names each build and its
    corners. Only when no session printed a banner is ``openroad -version``
    probed.

    The second value is merged into the response: ``{}`` for a resolved
    version, ``{"warnings": [entry]}`` for ``None``. The key is omitted, not
    emitted empty, so a report committed before the field existed still
    compares equal under ``--check --rerun``, which excludes
    ``engine_version`` but not ``warnings``.
    """
    builds = _labelled(sessions)
    named = {version for _corner, version in builds if version is not None}
    if len(named) == 1:
        return named.pop(), {}
    if named:
        return None, {"warnings": [mixed_warning(builds)]}
    version = openroad_version()
    if version is None:
        return None, {"warnings": [UNRESOLVED_WARNING]}
    return version, {}
