"""Tests for the docs cross-reference fragment gate (issue #8629).

`scripts/check_docs_fragments.py` resolves every relative
`[x](path.md#fragment)` link under `docs/` to a heading slug or an explicit
`<a id>` / `<a name>` anchor. It is exercised on synthetic doc trees, plus the
real `docs/` tree and the CI wiring so the gate cannot be silently dropped or
made advisory.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parent.parent
SCRIPT = REPO_ROOT / "scripts" / "check_docs_fragments.py"

_spec = importlib.util.spec_from_file_location("check_docs_fragments", SCRIPT)
assert _spec is not None and _spec.loader is not None
cdf = importlib.util.module_from_spec(_spec)
sys.modules["check_docs_fragments"] = cdf
_spec.loader.exec_module(cdf)


def _write(directory: Path, name: str, text: str | bytes) -> Path:
    path = directory / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8", newline="")
    return path


def _run(directory: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), "--dir", str(directory)],
        capture_output=True,
        text=True,
        check=False,
    )


def _broken(directory: Path) -> list[tuple[str, int, str, str]]:
    """``(file name, line, target, reason)`` for every violation."""
    return [
        (v.source.name, v.line, v.target, v.reason)
        for v in cdf.check_directory(directory).violations
    ]


def _anchors(text: str) -> frozenset[str]:
    return cdf.parse_markdown(text).anchors


# --- heading slugs -----------------------------------------------------------


@pytest.mark.parametrize(
    ("heading", "slug"),
    [
        ("Hello World", "hello-world"),
        # Inline-code text is kept literally: `<run_id>` is not an HTML tag and
        # `_LV` is not emphasis, only the punctuation GitHub strips goes.
        (
            "Artifacts written to `.klt/synthesize/<run_id>/`",
            "artifacts-written-to-kltsynthesizerun_id",
        ),
        (
            "Voltage-domain rule pairs (`_LV`/`_MV`, issue #1110)",
            "voltage-domain-rule-pairs-_lv_mv-issue-1110",
        ),
        # What backticks change: `<id>` is kept as text, but a bare <id> is an
        # HTML tag (valid tag name) and is stripped, leaving two spaces.
        ("Run `<id>` now", "run-id-now"),
        ("Run <id> now", "run--now"),
        # Tag names are [A-Za-z][A-Za-z0-9-]*, so a bare <run_id> is NOT a tag
        # (CommonMark): it stays literal text and only `<`/`>` are dropped.
        ("Run <run_id> now", "run-run_id-now"),
        # Punctuation is removed, not replaced: a slash joins its neighbours.
        (
            "Power/ground connectivity (issue #1952)",
            "powerground-connectivity-issue-1952",
        ),
        # `--` survives, and removed punctuation between spaces leaves a hyphen
        # for each space: `a -- b` is four hyphens, `a — b` is two.
        ("A -- B", "a----b"),
        ("A — B", "a--b"),
        (
            "PDK-shipped PCells (`--list-pdk-pcells` / `--pdk-pcell`)",
            "pdk-shipped-pcells---list-pdk-pcells----pdk-pcell",
        ),
        ("**Bold** and _italic_ words", "bold-and-italic-words"),
        ("snake_case_name stays", "snake_case_name-stays"),
        ("See [the docs](x.md#y) now", "see-the-docs-now"),
        ("![logo](a.png) Title", "-title"),
        ("Foo <b>bar</b>", "foo-bar"),
        ("R&amp;D", "rd"),
        ("Café Ünïcode", "café-ünïcode"),
        ("Version 2.0", "version-20"),
    ],
)
def test_slugify_matches_github(heading: str, slug: str) -> None:
    assert cdf.slugify(heading) == slug


def test_atx_closing_hashes_and_hash_in_text() -> None:
    assert _anchors("## Title ##\n\n### C#\n") == {"title", "c"}


def test_duplicate_headings_get_numeric_suffixes() -> None:
    anchors = _anchors("## Same\n\ntext\n\n## Same\n\n## Same\n\n## Other\n")
    assert anchors == {"same", "same-1", "same-2", "other"}


def test_heading_needs_the_space_after_the_hashes() -> None:
    assert _anchors("#nospace\n\n####### seven\n") == frozenset()


def test_headings_in_fences_and_comments_are_not_anchors() -> None:
    text = (
        "```\n# in fence\n```\n\n"
        "~~~md\n## in tilde fence\n~~~\n\n"
        "<!--\n## in comment\n-->\n\n"
        "## Real\n"
    )
    assert _anchors(text) == {"real"}


def test_longer_fence_is_not_closed_by_a_shorter_one() -> None:
    text = "````\n```\n# still inside\n```\n````\n\n## After\n"
    assert _anchors(text) == {"after"}


# --- explicit anchors --------------------------------------------------------


def test_a_id_and_a_name_anchors_both_resolve() -> None:
    text = (
        '<a id="by-id"></a>\n'
        '<a name="by-name"></a>\n'
        "<a id='single'></a>\n"
        '- <a id="on-a-bullet"></a>**Bold lead.** body\n'
        '<A NAME="shouting"></A>\n'
    )
    assert _anchors(text) == {
        "by-id",
        "by-name",
        "single",
        "on-a-bullet",
        "shouting",
    }


def test_anchor_lookalikes_are_not_anchors() -> None:
    text = (
        '<a data-id="no"></a>\n'
        '<a href="x" aria-name="nope"></a>\n'
        '<span id="not-an-a-tag"></span>\n'
        '`<a id="in-code-span"></a>`\n'
        '```\n<a id="in-fence"></a>\n```\n'
        '<!-- <a id="in-comment"></a> -->\n'
    )
    assert _anchors(text) == frozenset()


def test_anchor_tag_may_wrap_its_attributes_across_lines() -> None:
    assert _anchors('<a\n  class="x"\n  id="wrapped"></a>\n') == {"wrapped"}


# --- link resolution ---------------------------------------------------------


def test_same_file_links_resolve_to_headings_and_anchors(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "a.md",
        '# Top\n\n<a id="pin"></a>\n\n[up](#top) [pin](#pin)\n',
    )
    assert _broken(tmp_path) == []
    assert _run(tmp_path).returncode == 0


def test_same_file_dangling_fragment_is_reported(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", "# Top\n\ntext\n\n[gone](#nope)\n")
    assert _broken(tmp_path) == [("a.md", 5, "#nope", "unresolved fragment")]


def test_cross_file_links_resolve(tmp_path: Path) -> None:
    _write(tmp_path, "cli/b.md", "# B\n\n## Sub section\n")
    _write(
        tmp_path,
        "a.md",
        "[x](cli/b.md#sub-section) [y](./cli/b.md#b) [z](cli/../cli/b.md#b)\n",
    )
    assert _broken(tmp_path) == []


def test_cross_file_dangling_fragment_is_reported(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(tmp_path, "a.md", "\n[x](b.md#renamed)\n")
    assert _broken(tmp_path) == [("a.md", 2, "b.md#renamed", "unresolved fragment")]


def test_missing_target_file_is_reported(tmp_path: Path) -> None:
    _write(tmp_path, "a.md", "[x](gone.md#frag)\n")
    assert _broken(tmp_path) == [("a.md", 1, "gone.md#frag", "missing target file")]


def test_directory_named_like_markdown_is_a_missing_file(tmp_path: Path) -> None:
    (tmp_path / "dir.md").mkdir()
    _write(tmp_path, "a.md", "[x](dir.md#frag)\n")
    assert [r for *_, r in _broken(tmp_path)] == ["missing target file"]


def test_target_outside_the_scanned_directory_is_resolved(tmp_path: Path) -> None:
    _write(tmp_path, "pdks/README.md", "# PDKs\n\n## sky130\n")
    _write(
        tmp_path,
        "docs/a.md",
        "[ok](../pdks/README.md#sky130) [bad](../pdks/README.md#gf180)\n",
    )
    assert _broken(tmp_path / "docs") == [
        ("a.md", 1, "../pdks/README.md#gf180", "unresolved fragment")
    ]


def test_wrapped_label_is_checked_and_reported_on_the_target_line(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(
        tmp_path,
        "a.md",
        "This sentence has a [long link label that\n"
        "wraps onto a second line](b.md#nope) in it.\n",
    )
    assert _broken(tmp_path) == [("a.md", 2, "b.md#nope", "unresolved fragment")]
    _write(
        tmp_path,
        "a.md",
        "A [long link label that\nwraps](b.md#b) in it.\n",
    )
    assert _broken(tmp_path) == []


def test_label_with_backticked_brackets_is_checked(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(tmp_path, "a.md", "[`measurements[]`](b.md#nope) [`x[]`](b.md#b)\n")
    assert _broken(tmp_path) == [("a.md", 1, "b.md#nope", "unresolved fragment")]


def test_angle_bracket_target_and_title_are_understood(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(tmp_path, "a.md", '[x](<b.md#b>) [y](b.md#b "a title") [z](b.md#c "t")\n')
    assert _broken(tmp_path) == [("a.md", 1, "b.md#c", "unresolved fragment")]


def test_percent_encoded_fragment_is_decoded(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "## Café\n")
    _write(tmp_path, "a.md", "[x](b.md#caf%C3%A9)\n")
    assert _broken(tmp_path) == []


def test_fragment_matching_is_exact(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "## Title\n")
    _write(tmp_path, "a.md", "[x](b.md#Title)\n")
    assert [r for *_, r in _broken(tmp_path)] == ["unresolved fragment"]


def test_target_that_is_not_a_slug_of_a_duplicate_heading(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "## Same\n\n## Same\n")
    _write(tmp_path, "a.md", "[1](b.md#same) [2](b.md#same-1) [3](b.md#same-2)\n")
    assert _broken(tmp_path) == [("a.md", 1, "b.md#same-2", "unresolved fragment")]


# --- what is deliberately not checked ---------------------------------------


def test_fenced_and_inline_code_links_are_ignored(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(
        tmp_path,
        "a.md",
        "```md\n[x](b.md#nope)\n```\n\n"
        "~~~\n[x](b.md#nope)\n~~~\n\n"
        "inline `[x](b.md#nope)` and ``[y](b.md#`nope`)`` text\n",
    )
    assert _broken(tmp_path) == []


def test_unclosed_backtick_does_not_swallow_the_next_paragraph(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(
        tmp_path,
        "a.md",
        "A stray ` backtick here.\n\nNext paragraph [x](b.md#nope) and another `\n",
    )
    assert _broken(tmp_path) == [("a.md", 3, "b.md#nope", "unresolved fragment")]


def test_html_comment_links_are_ignored(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(tmp_path, "a.md", "<!-- [x](b.md#nope) -->\n\n<!--\n[y](b.md#nope)\n-->\n")
    assert _broken(tmp_path) == []


@pytest.mark.parametrize(
    "target",
    [
        "https://example.com/a.md#nope",
        "http://example.com/#nope",
        "mailto:someone@example.com#nope",
        "//example.com/a.md#nope",
        "src/mod.py#L10",
        "image.png#frag",
        "b.md",  # no fragment at all, even though b.md does not exist
        "b.md#",  # empty fragment
        "#",
        "gone.md",
    ],
)
def test_unchecked_link_kinds_are_skipped(tmp_path: Path, target: str) -> None:
    _write(tmp_path, "a.md", f"[x]({target})\n")
    assert _broken(tmp_path) == []
    assert _run(tmp_path).returncode == 0


def test_only_markdown_files_are_scanned_as_sources(tmp_path: Path) -> None:
    _write(tmp_path, "notes.txt", "[x](b.md#nope)\n")
    _write(tmp_path, "a.md", "# A\n")
    assert _broken(tmp_path) == []


# --- reporting ---------------------------------------------------------------


def test_exit_one_names_file_line_target_and_reason(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(tmp_path, "sub/a.md", "\n\n[x](../b.md#gone) [y](../nope.md#z)\n")
    result = _run(tmp_path)
    assert result.returncode == 1
    lines = result.stderr.splitlines()
    assert any(
        line.endswith("a.md:3: ../b.md#gone: unresolved fragment") for line in lines
    )
    assert any(
        line.endswith("a.md:3: ../nope.md#z: missing target file") for line in lines
    )
    assert "Traceback" not in result.stderr


def test_violations_are_sorted_by_file_then_line(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(tmp_path, "z.md", "[1](b.md#x)\n")
    _write(tmp_path, "a.md", "[1](b.md#x)\n\n[2](b.md#y) [3](b.md#w)\n")
    names = [(name, line) for name, line, *_ in _broken(tmp_path)]
    assert names == [("a.md", 1), ("a.md", 3), ("a.md", 3), ("z.md", 1)]


def test_clean_run_reports_what_it_checked(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", "# B\n")
    _write(tmp_path, "a.md", "[x](b.md#b) [y](#a)\n\n# A\n")
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "2 cross-reference fragment link(s)" in result.stdout
    assert "2 Markdown file(s)" in result.stdout


def test_missing_directory_is_an_error_not_a_pass(tmp_path: Path) -> None:
    result = _run(tmp_path / "does-not-exist")
    assert result.returncode == 2
    assert "does-not-exist" in result.stderr


def test_crlf_and_bom_files_are_handled(tmp_path: Path) -> None:
    _write(tmp_path, "b.md", b"\xef\xbb\xbf# B\r\n\r\n## Sub\r\n")
    _write(tmp_path, "a.md", b"[x](b.md#b) [y](b.md#sub) [z](b.md#nope)\r\n")
    assert _broken(tmp_path) == [("a.md", 1, "b.md#nope", "unresolved fragment")]


def test_invalid_utf8_is_not_a_traceback(tmp_path: Path) -> None:
    # Bad bytes in prose are replaced, not fatal; the heading and link still work.
    _write(tmp_path, "b.md", b"# B\n\ncaf\xe9 body\n")
    _write(tmp_path, "a.md", b"[x](b.md#b) caf\xe9\n")
    result = _run(tmp_path)
    assert result.returncode == 0, result.stderr
    assert "Traceback" not in result.stderr


# --- the failure modes the gate exists for ----------------------------------


def test_deleting_an_anchor_breaks_the_gate(tmp_path: Path) -> None:
    _write(tmp_path, "sim.md", '# Sim\n\n<a id="summary"></a>\n\nbody\n')
    _write(tmp_path, "json.md", "[x](sim.md#summary)\n")
    assert _run(tmp_path).returncode == 0
    _write(tmp_path, "sim.md", "# Sim\n\nbody\n")
    result = _run(tmp_path)
    assert result.returncode == 1
    assert "json.md:1: sim.md#summary: unresolved fragment" in result.stderr


def test_renaming_a_heading_breaks_the_gate(tmp_path: Path) -> None:
    _write(tmp_path, "sim.md", "# Sim\n\n## Batch summary\n")
    _write(tmp_path, "json.md", "[x](sim.md#batch-summary)\n")
    assert _run(tmp_path).returncode == 0
    _write(tmp_path, "sim.md", "# Sim\n\n## Batch summary (issue #1)\n")
    result = _run(tmp_path)
    assert result.returncode == 1
    assert "json.md:1: sim.md#batch-summary: unresolved fragment" in result.stderr


# --- the real tree and the CI wiring ----------------------------------------


def test_real_docs_tree_is_clean() -> None:
    report = cdf.check_directory(REPO_ROOT / "docs")
    assert not report.violations, "\n".join(
        f"{cdf._display(v.source)}:{v.line}: {v.target}: {v.reason}"
        for v in report.violations
    )
    # Not vacuous: docs/ carries hundreds of fragment links across ~200 files.
    assert report.links > 100
    assert report.files > 100


def test_ci_runs_gate_in_lint_job_without_continue_on_error() -> None:
    workflow = yaml.safe_load(
        (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    steps = workflow["jobs"]["lint"]["steps"]
    gates = [s for s in steps if "scripts/check_docs_fragments.py" in s.get("run", "")]
    assert len(gates) == 1, "exactly one lint step must run the docs-fragment gate"
    gate = gates[0]
    assert "continue-on-error" not in gate
    assert "continue-on-error" not in workflow["jobs"]["lint"]
    # It must also not be a step conditioned away on pull requests.
    assert "if" not in gate


def test_scripts_readme_lists_the_gate() -> None:
    readme = (REPO_ROOT / "scripts" / "README.md").read_text(encoding="utf-8")
    assert "check_docs_fragments.py" in readme
    assert "## `check_docs_fragments.py`" in readme
