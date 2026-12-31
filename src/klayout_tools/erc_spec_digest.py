"""The comment-blind digest of a ``klt erc`` supply spec (issue #12244).

``provenance.spec.content_hash`` pins the spec file's raw bytes, so fixing a
typo in a ``_comment`` annotation moves it although nothing that affects a
verdict changed. :func:`canonical_spec_hash` is the companion that does not:
it hashes the *parsed* document with the annotations removed. ``klt erc``
records it and ``klt signoff`` falls back to it, so both import it from here
and cannot disagree about what is documentation.
"""

from __future__ import annotations

import json
import math
from typing import Any

from ._digest import content_hash_bytes
from ._paths import ANNOTATION_KEY

#: Where each *spec object* sits -- every place ``klt erc`` accepts
#: ``_comment`` as an inert annotation (issue #2822). An allowlist on
#: purpose, never "every key so named": ``nets[].expected_conductor_boxes``
#: is keyed by ``stackup`` role name, and a role may be called ``_comment``,
#: where the key is data. A spec object missing from this list keeps its
#: annotation in the digest, which only costs a re-run of ERC.
#: None marks an array index and cannot collide with a JSON object key.
_SpecPath = tuple[str | None, ...]
_SPEC_OBJECTS: frozenset[_SpecPath] = frozenset(
    {
        (),
        ("stackup", None),
        ("vias", None),
        ("nets", None),
        ("ties", None),
        ("ties", None, "anchor"),
        ("ties_disclosure",),
        ("devices", None),
        ("antenna_limits", None),
        ("gate_antenna",),
        ("floating_gate_allowed", None),
        ("keepouts", None),
        ("rail_bindings",),
    }
)
_UNORDERED_OBJECTS = _SPEC_OBJECTS | {("nets", None, "expected_conductor_boxes")}


class _ObjectPairs(list[tuple[str, Any]]):
    """JSON object members, including repeats, distinguishable from an array."""


def _normalize(value: Any, path: _SpecPath, *, require_finite: bool) -> Any:
    """Remove annotations and order fields only where the spec defines an object."""
    if isinstance(value, (dict, _ObjectPairs)):
        pairs = value.items() if isinstance(value, dict) else value
        # Visit every retained member before assigning it, even one that a
        # duplicate will overwrite. Only an annotation's whole subtree is opaque.
        fields = {
            key: _normalize(child, (*path, key), require_finite=require_finite)
            for key, child in pairs
            if key != ANNOTATION_KEY or path not in _SPEC_OBJECTS
        }
        # ERC can stringify an object supplied as a name. Its insertion order
        # is part of the work identity, unlike the order of spec fields.
        return dict(sorted(fields.items())) if path in _UNORDERED_OBJECTS else fields
    if isinstance(value, list):
        return [
            _normalize(item, (*path, None), require_finite=require_finite)
            for item in value
        ]
    if require_finite and isinstance(value, float) and not math.isfinite(value):
        raise ValueError("non-finite number in ERC spec")
    return value


def parse_signoff_spec(text: str) -> Any:
    """Read a candidate, checking even shadowed values outside annotations."""
    return _normalize(
        json.loads(text, object_pairs_hook=_ObjectPairs), (), require_finite=True
    )


def canonical_spec_hash(document: Any) -> str | None:
    """Digest of the comment-free spec, or None if it is too deeply nested."""
    try:
        spec = _normalize(document, (), require_finite=False)
        return content_hash_bytes(
            json.dumps(spec, separators=(",", ":")).encode("ascii")
        )
    except RecursionError:
        return None
