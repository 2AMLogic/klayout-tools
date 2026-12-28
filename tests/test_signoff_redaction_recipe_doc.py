"""Issue #11068: the digest recipe of ``docs/cli/signoff.md``'s
"Confidential decks" paragraph is pinned to
:func:`.signoff_coverage_redaction.field_digest`.

Under ``redact_coverage_names`` (issue #11001) no `klt` verb computes a
digest for a claimant, so the ``python`` fence after the bold lead is the
only specification a confidential-deck project has for producing a
declaration `klt signoff` grades as ``met``.
``test_signoff_coverage_redaction.py`` tests the digest's properties and
derives its expected digests from ``field_digest`` itself, so a change to
the canonical form would keep the suite green while every recipe-derived
declaration drifted. Here the fence is read out of the guide and executed,
as ``test_sim_harness_snippet.py`` does, and its ``digest`` is compared
with ``field_digest`` over the cases the canonical form is made of.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools.signoff_coverage_redaction import field_digest

_GUIDE = Path(__file__).resolve().parent.parent / "docs" / "cli" / "signoff.md"
_SECTION = "### DRC coverage is reported, not graded"
_LEAD = "**Confidential decks: `redact_coverage_names` (issue #11001).**"

_SALT = "unit-test-salt-0123456789abcdef"


def _recipe() -> dict:
    """The namespace the first ``python`` fence after ``_LEAD``, within
    ``_SECTION``, defines."""
    text = _GUIDE.read_text(encoding="utf-8")
    section = re.search(
        rf"^{re.escape(_SECTION)}[ \t]*\n(.*?)(?=^#{{1,3}} |\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    assert section is not None, f"{_GUIDE}: missing {_SECTION!r}"
    body = section[1]
    lead = re.search(rf"^{re.escape(_LEAD)}", body, flags=re.MULTILINE)
    assert lead is not None, f"{_GUIDE}: {_SECTION!r} has no paragraph led by {_LEAD!r}"
    block = re.search(
        r"^```python[ \t]*\n(.*?)^```[ \t]*$",
        body[lead.start() :],
        flags=re.MULTILINE | re.DOTALL,
    )
    assert block is not None, (
        f"{_GUIDE}: no python block follows {_LEAD!r} in {_SECTION!r}"
    )
    source = block[1]
    assert "klayout_tools" not in source, (
        f"{_GUIDE}: the recipe after {_LEAD!r} must stand alone, not import klt"
    )
    namespace: dict = {"__name__": "redaction_digest_recipe"}
    exec(compile(source, str(_GUIDE), "exec"), namespace)  # noqa: S102
    assert callable(namespace.get("digest")), (
        f"{_GUIDE}: the python block after {_LEAD!r} defines no `digest` function"
    )
    return namespace


@pytest.mark.parametrize(
    ("field", "keys"),
    [
        ("rules_skipped", []),
        ("rules_skipped", ["met5.4", "met5.5", "met5.4"]),
        ("layers_in_stream_without_rules", ["mét1.2", "层.1"]),
        ("deck_scope", ["full", "extracted"]),
        ("deck_scope", ["extracted", "full"]),
    ],
    ids=["empty", "repeated", "non-ascii", "two-keys", "two-keys-reversed"],
)
def test_doc_recipe_digest_is_field_digest(field, keys):
    """AC: over an empty, a repeated, a non-ASCII and an order-varying key
    list, the recipe a claimant copies equals the digest `klt signoff`
    grades with."""
    assert _recipe()["digest"](_SALT, field, keys) == field_digest(_SALT, field, keys)
