"""``help(run_sim)`` must describe what :func:`klayout_tools.sim.run_sim`
routes (issue #8956): all three request forms, and the deck-list job-ceiling
assessment the guide documents. The detailed backend policy and report shapes
live in ``docs/cli/sim.md``; the docstring points there, so every pointer it
makes must resolve to a real section of the guide."""

from __future__ import annotations

import inspect
import re
from pathlib import Path

import pytest

from klayout_tools import sim

_GUIDE = Path(__file__).resolve().parent.parent / "docs" / "cli" / "sim.md"
_HEADING = re.compile(r"#{1,6} ")

# ``docs/cli/sim.md`` sections the docstring hands the caller to.
_CITED_SECTIONS = (
    "Execution backends",
    "Remote backend",
    "Batch backend",
    "Asynchronous submit, status and cancel",
    "Capacity refusal and `batch_no_capacity`",
    "Pre-composed decks (`decks` requests)",
    "Deck-list jobs and the fleet's whole-job ceiling",
    "Operator-approved commands (`commands` requests)",
    "Fleet sharding (`remote.hosts`)",
    "Three budgets, and the fleet's whole-job ceiling",
    "Wall-clock budget, orphan safety, and resume",
    "Timeout-budget preflight",
    "Requiring a PDK revision match",
    "Grading a recovered diagnostic as inconclusive",
    "Waveform plots",
    "JSON schema (the contract)",
    "Output-directory ownership",
    "Exit codes",
)


def _doc() -> str:
    assert sim.run_sim.__doc__ is not None, "run_sim must carry a docstring"
    return sim.run_sim.__doc__


def _guide_headings() -> list[str]:
    return [
        line.lstrip("#").strip()
        for line in _GUIDE.read_text(encoding="utf-8").splitlines()
        if _HEADING.match(line)
    ]


def test_help_names_all_three_request_forms():
    doc = _doc()
    assert "three request forms" in doc
    for field in ("corners", "decks", "commands"):
        assert f"``{field}``" in doc, f"help(run_sim) does not name `{field}`"
    assert "two request kinds" not in doc


def test_submit_only_points_at_the_documented_deck_list_assessment():
    doc = _doc()
    assert "null ceiling" not in doc
    assert "job_ceiling" in doc
    assert "batch.job_timeout_s" in doc
    assert "Deck-list jobs and the fleet's whole-job ceiling" in doc


def test_every_signature_argument_is_documented():
    parameters = inspect.signature(sim.run_sim).parameters
    undocumented = [name for name in parameters if f"``{name}``" not in _doc()]
    assert not undocumented, f"help(run_sim) does not name {undocumented}"


@pytest.mark.parametrize("title", _CITED_SECTIONS)
def test_cited_guide_section_exists(title):
    assert title in _doc(), f"run_sim's docstring no longer cites {title!r}"
    headings = _guide_headings()
    assert any(h.startswith(title) for h in headings), (
        f"{title!r} is no longer a heading in docs/cli/sim.md"
    )
