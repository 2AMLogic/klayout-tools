"""Helpers for the item-6 ``not_applicable`` form of :mod:`.signoff`: the
conservative statistical-row scan, the markdown-table spec parser, the
``reviewed_not_statistical`` row ids (issues #2766 size ratchet, #4793) and
the spec/statement row checks the grader reaches through one call,
:func:`na_rows_refusal` (issue #8824): ratification, row shape, partition
coverage, the statistical scan and the statement's accounting, in that order.
The grader keeps loading and hash-checking the two documents and assembling
the report from the rows these checks accept."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any, cast

from .env_provenance import repo_root_for
from .signoff_unmet_reasons import _REASON_INVALID_EVIDENCE

_NA_STATISTICAL_KEY_RE = re.compile(
    r"sigma|σ|yield|cpk|ppk|offset|mismatch|monte[_ -]?carlo|std[_ -]?dev",
    re.IGNORECASE,
)
_NA_STATISTICAL_TEXT_RE = re.compile(
    r"σ|\bsigma\b|\bcpk\b|\bppk\b|\byield\b|\bmonte[ _-]?carlo\b"
    r"|\bmismatch\b|\bmatching\b|\boffset\b|\baccuracy\b",
    re.IGNORECASE,
)

_NA_TEXT_HIT_HINT = (
    "a string value (the row id included) matches the statistical text "
    "pattern (sigma, yield, cpk, ppk, monte-carlo, mismatch, matching, offset, "
    "accuracy); rename it, or set 'reviewed_not_statistical': true on this "
    "row's statement row to waive text hits (key hits are never waived)"
)


def _na_statistical_detail(row: dict[str, Any], hit: str) -> dict[str, Any]:
    """Refusal detail for a statistical spec-row hit; a text-only hit (the
    waiver applies) also carries the ``hint``."""
    detail: dict[str, Any] = {
        "row": row["id"],
        "field": hit or "id",
        "document": "spec",
    }
    if _na_scan_statistical(row, "", False) is None:
        detail["hint"] = _NA_TEXT_HIT_HINT
    return detail


def _na_scan_dict(value: dict[str, Any], path: str, text: bool) -> str | None:
    """:func:`_na_scan_statistical` for a JSON object."""
    for key, child in value.items():
        key_path = f"{path}.{key}" if path else str(key)
        if str(key).lower() == "statistical":
            if child not in (None, False, 0, "", "false", "no"):
                return key_path
            continue
        keyed = _NA_STATISTICAL_KEY_RE.search(str(key)) and child not in (
            None,
            False,
            "",
            [],
            {},
        )
        if keyed:
            return key_path
        hit = _na_scan_statistical(child, key_path, text)
        if hit is not None:
            return hit
    return None


def _na_scan_statistical(value: Any, path: str, text: bool = True) -> str | None:
    """Conservative scan of one spec/statement row for anything statistical.

    Returns a ``path`` description of the first hit, or ``None``. A key named
    ``statistical`` hits only when truthy (``statistical: false`` is the
    honest declaration); a key naming sigma/yield/Cpk/offset/mismatch/Monte
    Carlo hits on any non-empty value; any string value mentioning one of
    those (or ``3σ``, accuracy, matching) hits. False positives refuse, which
    is the safe direction -- the author fixes the row's wording or cites real
    ``klt yield`` evidence. ``text=False`` skips the string-value pattern only
    (issue #4793: a reviewed row); key and ``statistical`` hits still fire.
    """
    if isinstance(value, dict):
        return _na_scan_dict(value, path, text)
    if isinstance(value, list):
        for index, child in enumerate(value):
            hit = _na_scan_statistical(child, f"{path}[{index}]", text)
            if hit is not None:
                return hit
        return None
    if text and isinstance(value, str) and _NA_STATISTICAL_TEXT_RE.search(value):
        return path
    return None


_NA_FORMAT_JSON = "json"
_NA_FORMAT_MARKDOWN = "markdown-table"
_NA_MD_STATUS_RE = re.compile(
    r"^\s*(?:[-*>]\s*)?[*_]*status[*_]*\s*:\s*[*_]*\s*([A-Za-z][\w-]*)",
    re.IGNORECASE,
)
# Match the declaration through the opening parenthesis. The destination
# parser handles nested parentheses in the filename.
_NA_MD_RATIFIED_PREFIX_RE = re.compile(
    r"^ {0,3}(?:[-*>][ \t]*)?[*_]*ratified\s+by[*_]*\s*"
    r"\[\s*[*_]*decision\s+record[*_]*\s+(\d+)[*_]*\s*\]\(",
    re.IGNORECASE,
)
_NA_MD_TITLE_RE = re.compile(r"^ {0,3}#(?:[ \t]|$)")
_NA_MD_BODY_START_RE = re.compile(
    r"^ {0,3}(?:[-*>][ \t]*)?(?:#{1,6}(?:[ \t]|$)|\||`{3,}|~{3,}|<!--|[-=]{3,}[ \t]*$)"
)
_NA_MD_LINK_PARENS_RE = re.compile(r"\\[\\()]|[()]")
_NA_MD_PATH_SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
_NA_MD_PIPE_RE = re.compile(r"(?<!\\)\|")


def _na_md_link_destination(text: str) -> str | None:
    """Read a bare Markdown destination through its matching closing delimiter."""
    depth = 0
    for match in _NA_MD_LINK_PARENS_RE.finditer(text):
        if match[0] == "(":
            depth += 1
        elif match[0] == ")":
            if depth == 0:
                target = text[: match.start()].strip()
                if (
                    target
                    and not target.startswith("<")
                    and not re.search(r"\s", target)
                ):
                    return re.sub(r"\\([\\()])", r"\1", target)
                return None
            depth -= 1
    return None


def _na_md_ratification_link(lines: list[str]) -> tuple[str, str] | None:
    """Find a decision-record declaration in the metadata before the body."""
    for index, line in enumerate(line for line in lines if line.strip()):
        if index == 0 and _NA_MD_TITLE_RE.match(line):
            continue
        if _NA_MD_BODY_START_RE.match(line):
            break
        prefix = _NA_MD_RATIFIED_PREFIX_RE.match(line)
        if prefix and (target := _na_md_link_destination(line[prefix.end() :])):
            return prefix[1], target
    return None


def _na_md_record_problem(
    target: str, spec_dir: Path, repo_root: str | Path | None
) -> str | None:
    if target.startswith(("/", "\\")) or _NA_MD_PATH_SCHEME_RE.match(target):
        return f"decision record path must be relative to the spec: {target}"
    if repo_root is None:
        return f"cannot locate the repository root for decision record: {target}"
    try:
        record = (spec_dir / target).resolve()
        if not record.is_relative_to(Path(repo_root).resolve()):
            return f"decision record path is outside the repository: {target}"
        if not record.is_file():
            return f"decision record links to a missing file: {target}"
    except (OSError, RuntimeError, ValueError):
        return f"cannot resolve decision record path: {target}"
    return None


def _na_md_cells(line: str) -> list[str]:
    """Cells of one pipe-table line (``\\|`` is a literal pipe)."""
    body = line.strip()
    body = body[1:] if body.startswith("|") else body
    body = body[:-1] if body.endswith("|") and not body.endswith("\\|") else body
    return [cell.replace("\\|", "|").strip() for cell in _NA_MD_PIPE_RE.split(body)]


def _na_md_is_alignment(line: str) -> bool:
    cells = _na_md_cells(line)
    return bool(cells) and all(re.fullmatch(r":?-+:?", c) for c in cells)


def _na_parse_markdown(
    text: str, id_column: str, spec_dir: Path, repo_root: str | Path | None
) -> tuple[dict[str, Any] | None, str | None]:
    """Markdown spec -> ``({"status", "rows"}, None)`` or ``(None, problem)``.

    ``status`` is the first ``Status: <word>`` line; the rows are those of the
    first pipe table whose header has an ``id_column`` cell, each row a
    ``{header: cell}`` dict with ``id`` set from that column (issue #4793).
    A spec with no ``Status:`` line is ``ratified`` when it carries a
    header ``Ratified by [decision record N](<path>)`` whose relative path
    resolves from ``spec_dir`` to a file under ``repo_root`` (issue #9257).
    An invalid or missing record is a problem naming the path. With both
    lines present, a ``Status: ratified`` line suffices. Any other status
    disagrees with the decision-record line.
    """
    lines = text.splitlines()
    status = next((m.group(1) for m in map(_NA_MD_STATUS_RE.match, lines) if m), None)
    link = _na_md_ratification_link(lines)
    if status is None:
        if link is None:
            return (
                None,
                "no 'Status: <value>' or 'Ratified by [decision record N](<path>)' "
                "line found",
            )
        if problem := _na_md_record_problem(link[1], spec_dir, repo_root):
            return None, problem
        status = "ratified"
    elif link is not None and status.lower() != "ratified":
        return None, (
            f"'Status: {status}' disagrees with the 'Ratified by decision "
            f"record {link[0]}' line"
        )
    for index, line in enumerate(lines[:-1]):
        if not line.lstrip().startswith("|"):
            continue
        header = _na_md_cells(line)
        if id_column not in header or not _na_md_is_alignment(lines[index + 1]):
            continue
        rows: list[dict[str, Any]] = []
        for body in lines[index + 2 :]:
            if not body.lstrip().startswith("|"):
                break
            cells = _na_md_cells(body)
            row = {h: c for h, c in zip(header, cells, strict=False) if h}
            row["id"] = (
                cells[header.index(id_column)]
                if len(cells) > header.index(id_column)
                else ""
            )
            rows.append(row)
        return {"status": status, "rows": rows}, None
    return None, f"no pipe table with an '{id_column}' header cell found"


def _na_read_markdown(
    spec_file: str, id_column: str, repo_root: str | Path | None
) -> tuple[dict[str, Any] | None, str | None]:
    """:func:`_na_parse_markdown` over the spec at ``spec_file``, whose
    decision-record links resolve against the spec's own directory and must
    stay inside its checkout or the designated repository root."""
    root = repo_root if repo_root is not None else repo_root_for(spec_file)
    with open(spec_file, encoding="utf-8") as handle:
        return _na_parse_markdown(
            handle.read(), id_column, Path(spec_file).parent, root
        )


def _na_reviewed_ids(statement_rows: Any) -> set[str]:
    """Ids of statement rows carrying ``reviewed_not_statistical: true``."""
    if not isinstance(statement_rows, list):
        return set()
    return {
        row["id"]
        for row in statement_rows
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and row.get("reviewed_not_statistical") is True
    }


def _na_spec_format(raw: dict[str, Any], ref: dict[str, Any]) -> str | None:
    """Validate a spec reference's ``format``/``id_column``; fill ``ref``.

    Returns a problem string, or ``None`` when the reference is fine.
    """
    fmt = raw.get("format", _NA_FORMAT_JSON)
    column = raw.get("id_column")
    if fmt not in (_NA_FORMAT_JSON, _NA_FORMAT_MARKDOWN):
        return f"'format' must be 'json' or '{_NA_FORMAT_MARKDOWN}'"
    if fmt == _NA_FORMAT_MARKDOWN:
        if not isinstance(column, str) or not column.strip():
            return "a markdown-table spec needs a string 'id_column'"
        ref["format"] = fmt
        ref["id_column"] = column.strip()
    elif column is not None:
        return "'id_column' applies only to format 'markdown-table'"
    return None


# Sets of digital and analog IDs normalized from the manifest. The hash-bound
# spec remains the authority on which IDs actually exist.
NaScope = tuple[set[str], set[str]]


def digital_na_scope(
    declarations: dict[tuple[int, str | None], list[dict[str, Any]] | None],
) -> NaScope | None:
    digital = declarations.get((6, "digital"))
    analog = declarations.get((6, "analog"), [])
    if not digital or analog is None:
        return None
    if any(
        row["gap"] or row["justified_gap"] or row["structural"] or not row["ratified"]
        for row in digital
    ):
        return None
    return {r["id"] for r in digital}, {r["id"] for r in analog}


def partition_coverage_problem(
    rows: list[dict[str, Any]], scope: NaScope
) -> dict[str, Any] | None:
    assigned = scope[0] | scope[1]
    ids = {row["id"] for row in rows}
    if assigned == ids:
        return None
    return {
        "document": "spec",
        "unassigned_row_ids": sorted(ids - assigned),
        "unknown_row_ids": sorted(assigned - ids),
    }


_NaRefusal = tuple[str, str | None, None, dict[str, Any]]


def _na_refusal(reason: str | None, detail: dict[str, Any]) -> _NaRefusal:
    """An ``unmet`` :func:`~klayout_tools.signoff._grade_not_applicable` result."""
    return "unmet", reason, None, detail


#: The cited spec's ``status`` is not ``"ratified"``.
_REASON_NOT_APPLICABLE_SPEC_UNRATIFIED = "not_applicable_spec_unratified"
#: The cited spec (or the statement) contains a row that is, or looks,
#: statistical; ``detail.row`` names it. The statement file is the primary
#: claim; this scan is a conservative backstop.
_REASON_NOT_APPLICABLE_STATISTICAL_ROW = "not_applicable_statistical_row"
#: The statement does not account for exactly the spec's rows (a spec row
#: with no statement row, a statement row naming no spec row, a row without a
#: ``class``/``reason``, or a spec with no rows at all).
_REASON_NOT_APPLICABLE_STATEMENT_INCOMPLETE = "not_applicable_statement_incomplete"


def _na_spec_shape_refusal(spec_rows: Any) -> _NaRefusal | None:
    """Refuse a spec whose ``rows`` are malformed, duplicated or empty."""
    if not isinstance(spec_rows, list) or not all(
        isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]
        for row in spec_rows
    ):
        return _na_refusal(
            _REASON_INVALID_EVIDENCE,
            {
                "document": "spec",
                "problem": "'rows' must be a list of objects each with a string 'id'",
            },
        )
    spec_ids = [row["id"] for row in spec_rows]
    if len(set(spec_ids)) != len(spec_ids):
        return _na_refusal(
            _REASON_INVALID_EVIDENCE,
            {"document": "spec", "problem": "duplicate row ids"},
        )
    if not spec_rows:
        return _na_refusal(
            _REASON_NOT_APPLICABLE_STATEMENT_INCOMPLETE,
            {"problem": "the cited spec has no rows"},
        )
    return None


def _na_spec_refusal(
    spec_doc: dict[str, Any],
    reviewed: frozenset[str] | set[str] = frozenset(),
    scope: NaScope | None = None,
) -> _NaRefusal | None:
    """Ratification, row shape and the statistical scan of the spec.

    A row id in ``reviewed`` skips the string-value pattern only (issue #4793).
    """
    status_value = spec_doc.get("status")
    if not (
        isinstance(status_value, str) and status_value.strip().lower() == "ratified"
    ):
        return _na_refusal(
            _REASON_NOT_APPLICABLE_SPEC_UNRATIFIED, {"spec_status": status_value}
        )
    spec_rows = spec_doc.get("rows")
    shape = _na_spec_shape_refusal(spec_rows)
    if shape is not None:
        return shape
    rows = cast("list[dict[str, Any]]", spec_rows)
    if scope is not None:
        problem = partition_coverage_problem(rows, scope)
        if problem is not None:
            return _na_refusal(_REASON_INVALID_EVIDENCE, problem)
    for row in rows:
        if scope is not None and row["id"] not in scope[0]:
            continue
        hit = _na_scan_statistical(row, "", row["id"] not in reviewed)
        if hit is not None:
            detail = _na_statistical_detail(row, hit)
            return _na_refusal(_REASON_NOT_APPLICABLE_STATISTICAL_ROW, detail)
    return None


def _na_statement_refusal(
    statement_rows: Any, spec_ids: list[str]
) -> _NaRefusal | None:
    """Shape, statistical-class and coverage checks of the statement."""
    if not isinstance(statement_rows, list) or not all(
        isinstance(row, dict)
        and all(
            isinstance(row.get(key), str) and row[key].strip()
            for key in ("id", "class", "reason")
        )
        for row in statement_rows
    ):
        return _na_refusal(
            _REASON_NOT_APPLICABLE_STATEMENT_INCOMPLETE,
            {"problem": "statement 'rows' needs string id, class and reason per row"},
        )
    for row in statement_rows:
        # The statement's own class must not concede a statistical row.
        reviewed = row.get("reviewed_not_statistical") is True
        if _na_scan_statistical({"class": row["class"]}, "", not reviewed) is not None:
            return _na_refusal(
                _REASON_NOT_APPLICABLE_STATISTICAL_ROW,
                {"row": row["id"], "field": "class", "document": "statement"},
            )
    statement_ids = [row["id"] for row in statement_rows]
    uncovered = [rid for rid in spec_ids if rid not in statement_ids]
    unknown = [rid for rid in statement_ids if rid not in spec_ids]
    if uncovered or unknown or len(set(statement_ids)) != len(statement_ids):
        return _na_refusal(
            _REASON_NOT_APPLICABLE_STATEMENT_INCOMPLETE,
            {"uncovered_row_ids": uncovered, "unknown_row_ids": unknown},
        )
    return None


def na_rows_refusal(
    spec_doc: dict[str, Any],
    statement_doc: dict[str, Any],
    scope: NaScope | None = None,
) -> _NaRefusal | None:
    """The first refusal the loaded spec and statement earn, else ``None``.

    The spec goes first (:func:`_na_spec_refusal`: ratification, row shape,
    ``scope``'s partition coverage, then the statistical scan, with the
    statement's reviewed ids waiving text hits), then the statement
    (:func:`_na_statement_refusal`) against the graded spec rows -- every row
    without a ``scope``, the digital ones with one. The grader loads and
    hash-checks both documents and assembles the report itself (issue #8824).
    """
    refusal = _na_spec_refusal(
        spec_doc, _na_reviewed_ids(statement_doc.get("rows")), scope
    )
    if refusal is not None:
        return refusal
    spec_rows = spec_doc["rows"]
    ids = [r["id"] for r in spec_rows if scope is None or r["id"] in scope[0]]
    return _na_statement_refusal(statement_doc.get("rows"), ids)


def na_citation(
    spec_ref: dict[str, Any],
    statement_ref: dict[str, Any],
    row_count: int,
    statement_rows: list[dict[str, Any]],
) -> dict[str, Any]:
    """Bind the original full spec and the statement covering the graded rows."""
    spec_block: dict[str, Any] = {
        "file": spec_ref["file"],
        "content_hash": spec_ref["content_hash"],
        "status": "ratified",
        "row_count": row_count,
    }
    if "format" in spec_ref:
        spec_block["format"] = spec_ref["format"]
        spec_block["id_column"] = spec_ref["id_column"]
    return {
        "spec": spec_block,
        "statement": {
            "file": statement_ref["file"],
            "content_hash": statement_ref["content_hash"],
            "rows": [
                {
                    "id": r["id"],
                    "class": r["class"],
                    "reason": r["reason"],
                    **(
                        {"reviewed_not_statistical": True}
                        if r.get("reviewed_not_statistical") is True
                        else {}
                    ),
                }
                for r in statement_rows
            ],
        },
    }
