"""Every ``CATEGORY_*`` value in ``src/klayout_tools/lvs*.py`` is documented.

The changelog and its archive document which categories exist as of a given
date. ``docs/json-contract.md`` directs contributors to record new categories
in ``changelog.d/``. The release notes include those fragments, which stay in
the repository. Check all three sources and the category row in the CLI
response-field table.

The glob (issue #5927, widening issue #5864's single-file scope) covers the
full "every ``mismatches[].category`` value ``klt lvs`` can emit" invariant
for the ``lvs*`` modules: ``lvs.py`` plus the sibling modules categories
migrated into for file-size reasons (``lvs_runset.py``,
``lvs_mos_options.py``, ``lvs_gate_level_convert.py``) and any module added
later, so a category in a new ``lvs_*.py`` is picked up without editing this
guard. Engine-specific categories are **not** exempt --
``runset.incomplete`` and ``coverage.no_devices_recognized`` are published
``mismatches[].category`` values of ``klt lvs`` like any other.

Coverage is limited to module-level ``CATEGORY_*`` constants (one
``CATEGORY_X = "value"`` assignment per line, at column 0). A category literal
passed straight to ``_mismatch(...)`` is not seen by this guard, so a new
category must be declared as a ``CATEGORY_*`` constant to be checked (issue
#6162 promoted ``net.supply_fragmented`` and ``topology.known_limitation`` for
this reason).

Changelog matching uses plain substring containment. A category mentioned
only in an example report also satisfies that check. The CLI table check
requires an exact backtick-delimited category in the response-field row.
"""

import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_LVS_SOURCES = sorted((_REPO_ROOT / "src" / "klayout_tools").glob("lvs*.py"))
_CORE_SOURCE = _REPO_ROOT / "src" / "klayout_tools" / "lvs.py"

_CATEGORY_DEF_RE = re.compile(r'^(CATEGORY_[A-Z_]+)\s*=\s*"([^"]+)"', re.MULTILINE)


def _category_values() -> set[str]:
    assert _LVS_SOURCES, (
        "no src/klayout_tools/lvs*.py modules found — the package layout "
        "changed; update this guard rather than letting it pass vacuously"
    )
    assert _CORE_SOURCE in _LVS_SOURCES, (
        f"{_CORE_SOURCE} is missing from the lvs*.py glob — the categories' "
        "home module moved or was renamed; update this guard rather than "
        "letting it pass vacuously"
    )
    values = {
        value
        for source in _LVS_SOURCES
        for _, value in _CATEGORY_DEF_RE.findall(source.read_text(encoding="utf-8"))
    }
    assert values, (
        "no CATEGORY_* definitions found in any src/klayout_tools/lvs*.py — "
        "the assignment format changed; update this guard rather than "
        "letting it pass vacuously"
    )
    return values


def _assert_recorded(values: set[str], root: Path) -> None:
    fragment_dir = root / "changelog.d"
    assert fragment_dir.is_dir(), (
        f"Missing changelog fragment directory: {fragment_dir}"
    )
    fragments = (
        path
        for path in fragment_dir.glob("*.md")
        if path.is_file() and path.name != "README.md"
    )
    records = (root / "CHANGELOG.md", root / "CHANGELOG-archive.md", *fragments)
    changelog = "\n".join(path.read_text(encoding="utf-8") for path in records)
    missing = sorted(value for value in values if value not in changelog)
    assert not missing, (
        "CATEGORY_* values emitted by klt lvs are missing from the changelog, "
        "its archive and changelog.d entries. Record each new category in "
        "CHANGELOG.md or a changelog.d/ fragment: " + ", ".join(missing)
    )


def test_every_category_value_appears_in_changelog():
    _assert_recorded(_category_values(), _REPO_ROOT)


def test_every_category_value_appears_in_response_field_table():
    docs = (_REPO_ROOT / "docs/cli/lvs.md").read_text(encoding="utf-8")
    rows = [
        line for line in docs.splitlines() if line.startswith("| `category` | string |")
    ]
    assert len(rows) == 1, "expected one mismatches[].category row in docs/cli/lvs.md"
    documented = set(re.findall(r"`([^`]+)`", rows[0]))
    missing = sorted(_category_values() - documented)
    assert not missing, "Missing from the LVS category row: " + ", ".join(missing)


_VALUE = "hints.example_new_category"


@pytest.fixture
def changelog_tree(tmp_path):
    (tmp_path / "CHANGELOG.md").write_text("", encoding="utf-8")
    (tmp_path / "CHANGELOG-archive.md").write_text("", encoding="utf-8")
    (tmp_path / "changelog.d").mkdir()
    return tmp_path


@pytest.mark.parametrize(
    "record", ["CHANGELOG.md", "CHANGELOG-archive.md", "changelog.d/1-new.md"]
)
def test_value_in_one_record_is_accepted(changelog_tree, record):
    (changelog_tree / record).write_text(f"- `{_VALUE}` (#1).\n", encoding="utf-8")
    _assert_recorded({_VALUE}, changelog_tree)


def test_missing_values_name_both_recording_options(changelog_tree):
    with pytest.raises(AssertionError) as excinfo:
        _assert_recorded({_VALUE, "hints.other"}, changelog_tree)
    message = str(excinfo.value)
    assert "CHANGELOG.md or a changelog.d/ fragment" in message
    assert "hints.example_new_category, hints.other" in message


def test_fragment_readme_mention_is_not_a_record(changelog_tree):
    (changelog_tree / "changelog.d/README.md").write_text(_VALUE, encoding="utf-8")
    with pytest.raises(AssertionError, match=re.escape(_VALUE)):
        _assert_recorded({_VALUE}, changelog_tree)


def test_missing_fragment_directory_fails_even_with_changelog_entry(changelog_tree):
    (changelog_tree / "CHANGELOG.md").write_text(_VALUE, encoding="utf-8")
    (changelog_tree / "changelog.d").rmdir()
    with pytest.raises(AssertionError, match="Missing changelog fragment directory"):
        _assert_recorded({_VALUE}, changelog_tree)
