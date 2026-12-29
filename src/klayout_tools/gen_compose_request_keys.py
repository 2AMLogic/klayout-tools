"""The closed key sets of ``klt gen-compose``'s ``request.options`` and
``request.pdk``: an unrecognised key is an application error, never a silently
dropped input.
"""

from __future__ import annotations

from typing import Any

from ._request_fields import check_known_fields
from .gen_compose_base import GenComposeError

#: Allowed keys in ``request.options``, besides the ``_comment`` annotation. A
#: misspelt ``output`` was dropped, and the stream went to the default path in
#: the current directory instead (#12004).
_OPTIONS_KEYS = ("boundary", "cell_name", "check_placement", "compact", "output")

#: Allowed keys in ``request.pdk`` (spike section 2). Any other key is an
#: application error rather than a silent fallback -- see #328: a typo such
#: as ``{"pdk": {"name": "gf180mcuD"}}`` (``name`` being what ``klt gen``'s
#: own response calls this field) would otherwise be silently treated as
#: ``request.pdk == {}`` and resolve whatever ``$PDK``/the default search
#: order picks, with no indication the request's own value was never read.
_ALLOWED_PDK_KEYS = {"variant", "root"}


def check_option_keys(options: object) -> None:
    """Reject unknown ``request.options`` keys. A non-object is left for
    ``compose()`` to report."""
    if isinstance(options, dict):
        check_known_fields(
            options,
            _OPTIONS_KEYS,
            verb="gen-compose",
            error_cls=GenComposeError,
            section="options",
        )


def parse_pdk_request(raw: object) -> dict[str, Any]:
    """``request.pdk`` as an object holding only ``variant``/``root``; an
    absent or empty value is ``{}``."""
    pdk_request = raw or {}
    if not isinstance(pdk_request, dict):
        raise GenComposeError("request.pdk must be a JSON object")
    unknown_pdk_keys = set(pdk_request) - _ALLOWED_PDK_KEYS
    if unknown_pdk_keys:
        allowed = ", ".join(sorted(_ALLOWED_PDK_KEYS))
        raise GenComposeError(
            "request.pdk has unknown field(s): "
            f"{', '.join(sorted(unknown_pdk_keys))} -- allowed: {allowed}"
        )
    return pdk_request
