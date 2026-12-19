"""Unknown-field check shared by request-document verbs.

Lives outside ``_paths`` (per-file size ratchet, issue #2766) so both
``cli._request_document`` and ``post_route_sta`` can import it without a cycle.
"""

from __future__ import annotations

from typing import Any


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
    """
    fields = sorted(known)
    if section is None:
        fields.insert(0, "schema")
    unknown = sorted(request.keys() - fields)
    if unknown:
        location = "request document" if section is None else f"request.{section}"
        raise error_cls(
            f"unknown field(s) in `klt {verb}` {location}: "
            f"{', '.join(unknown)} -- known fields: {', '.join(fields)}"
        )
