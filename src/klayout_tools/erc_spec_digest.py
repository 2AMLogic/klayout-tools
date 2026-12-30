"""The comment-blind digest of a ``klt erc`` supply spec (issue #12244).

``provenance.spec.content_hash`` pins the spec file's raw bytes, so fixing a
typo in a ``_comment`` annotation moves it although nothing that affects a
verdict changed. :func:`canonical_spec_hash` is the companion that does not:
it hashes the *parsed* document with the annotations removed. ``klt erc``
records it and ``klt signoff`` falls back to it, so both import it from here
and cannot disagree about what is documentation.
"""

from __future__ import annotations

from typing import Any

from ._digest import canonical_json_sha256
from ._paths import ANNOTATION_KEY
from ._report_verify import LIST_ITEM, strip_path_patterns

#: Where each *spec object* sits -- every place ``klt erc`` accepts
#: ``_comment`` as an inert annotation (issue #2822). An allowlist on
#: purpose, never "every key so named": ``nets[].expected_conductor_boxes``
#: is keyed by ``stackup`` role name, and a role may be called ``_comment``,
#: where the key is data. A spec object missing from this list keeps its
#: annotation in the digest, which only costs a re-run of ERC.
_SPEC_OBJECTS: tuple[tuple[str, ...], ...] = (
    (),
    ("stackup", LIST_ITEM),
    ("vias", LIST_ITEM),
    ("nets", LIST_ITEM),
    ("ties", LIST_ITEM),
    ("ties", LIST_ITEM, "anchor"),
    ("ties_disclosure",),
    ("devices", LIST_ITEM),
    ("antenna_limits", LIST_ITEM),
    ("gate_antenna",),
    ("floating_gate_allowed", LIST_ITEM),
    ("keepouts", LIST_ITEM),
    ("rail_bindings",),
)

_ANNOTATIONS = frozenset((*path, ANNOTATION_KEY) for path in _SPEC_OBJECTS)


def strip_annotations(document: Any) -> Any:
    """``document`` without its ``_comment`` annotations."""
    return strip_path_patterns(document, _ANNOTATIONS)


def canonical_spec_hash(document: Any) -> str | None:
    """``sha256:`` digest of the parsed spec ``document`` without its
    ``_comment`` annotations, as canonical JSON: whitespace and object key
    order do not move it, array order and every other key or value do.
    ``None`` for a document nested too deeply to walk."""
    try:
        return f"sha256:{canonical_json_sha256(strip_annotations(document))}"
    except RecursionError:
        return None
