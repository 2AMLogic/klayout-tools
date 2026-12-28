"""Optional-path renderer for :mod:`klayout_tools.env_provenance` (#8935).

``render_path_field`` turns one normalised ``{path, scope}`` field into text
but always answers: an unusable value reads ``<unresolved>``. A report
section that *may* carry the field wants the opposite default for what is
absent, so :func:`render_optional_path_field` decides only whether a value is
worth naming and leaves the rendering itself to ``render_path_field``. Split
out so ``env_provenance.py`` stays under its per-file size ceiling.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from .env_provenance import render_path_field

__all__ = ["render_optional_path_field"]


def render_optional_path_field(value: Any) -> str | None:
    """One optional normalised path field, rendered for a human report --
    ``None`` when there is nothing worth naming.

    A report renders *committed evidence of any vintage*, so the field may
    arrive in either shape a producer has emitted: the ``{path, scope}``
    object ``klt drc``/``klt lvs`` write since issue #2659 (``klt sim``/``klt
    pex`` since #1261) or the bare path string of every envelope predating
    those bumps. Both are displayable and go to
    :func:`~klayout_tools.env_provenance.render_path_field`, so an
    out-of-repo input reads ``<outside repo>`` -- never the producing host's
    absolute path -- and a legacy string is rendered verbatim.

    Anything else names nothing: ``None``, an empty string, or a wrongly
    typed value yields ``None``, and the caller omits the line -- a schema
    slip degrades to a less-informative report, never a traceback. An
    *empty* mapping still counts as displayable: it is a field the envelope
    carries but could not resolve, and reads ``<unresolved>`` -- deliberately
    unlike a *missing* field, which is omitted.
    """
    if isinstance(value, Mapping) or (isinstance(value, str) and value):
        return render_path_field(value)
    return None
