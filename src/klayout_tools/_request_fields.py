"""Unknown-field check shared by request-document verbs.

Lives outside ``_paths`` (per-file size ratchet, issue #2766) so both
``cli._request_document`` and ``post_route_sta`` can import it without a cycle.
"""

from __future__ import annotations

from typing import Any

from ._paths import ANNOTATION_KEY


def check_known_fields(
    request: dict[str, Any],
    known: tuple[str, ...],
    *,
    verb: str,
    error_cls: type[Exception],
    section: str | None = None,
) -> None:
    """Reject unknown fields in a request document or named section.

    A request document mirrors the command's flag surface one-for-one, so an
    unrecognised key is almost always a typo or a field from a newer build --
    either way, silently ignoring it would drop an input the caller believed
    was applied, which is precisely what the hashable-request contract exists
    to prevent.

    Exactly one key is exempt, at the top level and in a section alike:
    ``_comment`` (:data:`klayout_tools._paths.ANNOTATION_KEY`, issue #2822),
    the inert annotation ``klt synthesize``, ``klt place-and-route`` and
    ``klt sta`` already accept. A generated request carries its re-run
    instruction there, so a committed one replays as committed (issue
    #10096). Its value may be any JSON value and is never read, so it is
    not added to the known fields; it satisfies none of them either. It is
    deliberately not a prefix rule: ``_typo`` and ``_other`` are rejected.
    """
    fields = sorted(known)
    if section is None:
        fields.insert(0, "schema")
    unknown = sorted(request.keys() - fields - {ANNOTATION_KEY})
    if unknown:
        location = "request document" if section is None else f"request.{section}"
        raise error_cls(
            f"unknown field(s) in `klt {verb}` {location}: "
            f"{', '.join(unknown)} -- known fields: {', '.join(fields)}"
        )
