"""`parse_spec_summary`'s `status_note` is the heading's whole parenthetical.

Issue #9195: the old `[^)]*` note body stopped at the first `)`, so a markdown
link inside the parenthetical cut the note at the link's closing paren and
dropped any qualifier after it. The capture is nesting-aware (one level); a
heading with no parenthetical, or whose parens do not balance, yields no note
rather than a fragment, and its table still parses.
"""

import pytest

from ingest_canary_helpers import ic


@pytest.mark.parametrize(
    ("heading", "expected_note"),
    [
        (
            "## Target specification (RATIFIED — see [spec.md](spec.md))",
            "RATIFIED — see [spec.md](spec.md)",
        ),
        (
            "## Target specification (DRAFT — see [spec.md](spec.md), "
            "awaiting ratification)",
            "DRAFT — see [spec.md](spec.md), awaiting ratification",
        ),
        ("## Target specification (a (nested) note)", "a (nested) note"),
        ("## Target specification", None),
        ("## Target specification (RATIFIED — see [spec.md](spec.md)", None),
        ("## Target specification (a (b) c", None),
    ],
    ids=[
        "link",
        "link-then-qualifier",
        "nested-paren",
        "no-parenthetical",
        "unbalanced-after-link",
        "unbalanced-nested",
    ],
)
def test_parse_spec_summary_status_note_captured_to_matching_close_paren(
    heading, expected_note
):
    readme = f"""\
# some-block

{heading}

| Parameter | Target |
|---|---|
| Area | < 0.10 mm^2 |
"""
    result = ic.parse_spec_summary(readme)
    assert result is not None
    assert len(result["rows"]) == 1
    if expected_note is None:
        assert "status_note" not in result
    else:
        assert result["status_note"] == expected_note
