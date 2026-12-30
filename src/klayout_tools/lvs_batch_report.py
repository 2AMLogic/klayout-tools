"""The report half of ``klt lvs --backend batch`` (issue #10076): what comes
back.

Split out of :mod:`klayout_tools.lvs_batch`, which owns the job and the
transport. The runner extracts the tree into a git-less scratch directory, so
its report's provenance names nowhere a verifying host can resolve, and a
report is only evidence if it describes the bytes that were uploaded. Here:
:func:`staged_digests` (the uploaded bytes, read back from the archive),
:func:`verify_staged_inputs` (a report whose input digests disagree is
refused, never returned as a verdict) and :func:`bind_to_caller` (the
provenance rebound to the caller's checkout, as a local run writes it).
"""

from __future__ import annotations

import hashlib
import os
import re
import tarfile
from collections.abc import Mapping, Sequence
from typing import Any

from . import env_provenance
from ._provenance import INPUT_ROLE_LAYOUT
from ._report_verify import get_path
from .env_provenance_repo import find_checkout_root
from .env_provenance_walk import common_repo_root
from .lvs_batch_echo import echo_problems, net_correspondence_rows
from .lvs_batch_job import _NO_FALLBACK, LvsBatchError
from .lvs_composite_report import (
    bind_composite_to_caller,
    staged_composite_problems,
)
from .lvs_netgen_sources import portable_pin_order_files, portable_pin_order_sources
from .pdk_root_token import PDK_ROOT_TOKEN

#: ``error.code`` for a collected report whose input digests are not those of
#: the bytes the job was given.
BATCH_REPORT_INPUT_MISMATCH_CODE = "batch_report_input_mismatch"


def pinned_members(pinned: Mapping[str, Any]) -> list[str]:
    """Every staged member ``pinned`` (:func:`klayout_tools.lvs_batch_job.
    pinned_inputs`) names: the layout, the reference, each composite Verilog
    file, each pin-order library and each file those pull in."""
    return [
        pinned["layout"],
        pinned["reference"],
        *pinned["verilog"],
        *pinned["pin_order_files"],
        *(
            member
            for members in pinned["pin_order_includes"].values()
            for member in members
        ),
    ]


def staged_digests(
    tarball_path: str, members: Sequence[str], *, err_cls: type[LvsBatchError]
) -> dict[str, str]:
    """SHA-256 of each named member of the built ``tree.tar.gz`` -- the bytes
    the runner receives, read back from the archive rather than trusted from
    the checkout, so a later edit on this host cannot masquerade as the
    staged input. A named member missing from the archive, or not a regular
    file, is ``err_cls``."""
    wanted = set(members)
    digests: dict[str, str] = {}
    with tarfile.open(tarball_path, "r:gz") as archive:
        for member in archive:
            if member.name not in wanted:
                continue
            if not member.isreg():
                raise err_cls(
                    f"{member.name} is not a regular file in the staged tree; "
                    "--backend batch pins the report's input digests to the "
                    "bytes it uploads"
                )
            stream = archive.extractfile(member)
            assert stream is not None
            digest = hashlib.sha256()
            while chunk := stream.read(1 << 20):
                digest.update(chunk)
            digests[member.name] = digest.hexdigest()
    missing = sorted(wanted - set(digests))
    if missing:
        raise err_cls(f"staged tree has no {', '.join(missing)}")
    return digests


def _source_path(echoed: Any, root: str) -> str | None:
    """The file a pin-order source's recorded ``path`` names once re-rooted
    under ``root``: an absolute path as is, a ``{path, scope: "repo"}``
    envelope relative to ``root``, else nothing (a ``$PDK_ROOT/`` token names
    a runner-side library, which is not staged)."""
    if isinstance(echoed, str) and os.path.isabs(echoed):
        return os.path.realpath(echoed)
    if (
        isinstance(echoed, dict)
        and echoed.get("scope") == "repo"
        and isinstance(echoed.get("path"), str)
    ):
        return os.path.realpath(os.path.join(root, echoed["path"]))
    return None


def _member(echoed: Any, root: str) -> str | None:
    """The root-relative POSIX name of the staged file a recorded ``path``
    names, else nothing (a path outside ``root``, or a non-path)."""
    path = _source_path(echoed, root)
    if path is None:
        return None
    rel = os.path.relpath(path, os.path.realpath(root))
    if rel == os.pardir or rel.startswith(os.pardir + os.sep):
        return None
    return rel.replace(os.sep, "/")


def _include_problems(
    source: dict[str, Any],
    index: int,
    expected: Sequence[str],
    staged: Mapping[str, str],
    root: str,
) -> list[str]:
    """What is wrong with one ``provenance.pin_order_sources[index].includes``
    list: a hashed record must name one of the ``expected`` staged includes
    with that file's staged digest, and every expected include must have its
    record. An unhashed record (``$VAR``, not found) pins nothing and is left
    to ``--check``."""
    records = source.get("includes")
    records = records if isinstance(records, list) else []
    problems: list[str] = []
    recorded: set[str] = set()
    for position, record in enumerate(records):
        if not isinstance(record, dict) or record.get("sha256") is None:
            continue
        where = f"provenance.pin_order_sources[{index}].includes[{position}]"
        member = _member(record.get("path"), root)
        if member is None or member not in expected:
            problems.append(f"{where} names no include the staged library pulls in")
            continue
        recorded.add(member)
        if record["sha256"] != staged[member]:
            problems.append(f"{where}.sha256 is not the digest of the staged {member}")
    problems.extend(
        f"provenance.pin_order_sources[{index}].includes has no record of the "
        f"staged include {member}"
        for member in expected
        if member not in recorded
    )
    return problems


def _closure_problems(
    report: dict[str, Any], pinned: dict[str, Any], staged: dict[str, str]
) -> list[str]:
    """A SPICE reference's recorded include closure, against the netlist
    alone: submission refuses a netlist that reads another file. Required of
    every SPICE reference; a Verilog one records none."""
    closure = get_path(report, ("environment", "reference_netlist_closure"))
    if closure is None and not pinned["spice_reference"]:
        return []
    if (
        isinstance(closure, list)
        and len(closure) == 1
        and isinstance(closure[0], dict)
        and closure[0].get("sha256") == staged[pinned["reference"]]
    ):
        return []
    return [
        "environment.reference_netlist_closure is not the staged "
        f"{pinned['reference']} alone"
    ]


def _input_problems(
    report: dict[str, Any], pinned: dict[str, Any], staged: dict[str, str]
) -> list[str]:
    """The layout and reference digests the report records, against the staged
    bytes: ``provenance.input`` and ``environment.*_sha256``."""
    problems: list[str] = []
    layout, reference = staged[pinned["layout"]], staged[pinned["reference"]]
    block = get_path(report, ("provenance", "input"))
    block = block if isinstance(block, dict) else {}
    if block.get("role") != INPUT_ROLE_LAYOUT:
        problems.append(
            f"provenance.input.role is {block.get('role')!r}, not {INPUT_ROLE_LAYOUT!r}"
        )
    if block.get("content_hash") != f"sha256:{layout}":
        problems.append(
            "provenance.input.content_hash is not the digest of the staged "
            f"{pinned['layout']}"
        )
    environment = report.get("environment")
    environment = environment if isinstance(environment, dict) else {}
    for field, digest, what in (
        ("layout_sha256", layout, pinned["layout"]),
        ("reference_sha256", reference, pinned["reference"]),
    ):
        if environment.get(field) != digest:
            problems.append(
                f"environment.{field} is not the digest of the staged {what}"
            )
    return problems


def _request_problems(
    report: dict[str, Any], pinned: dict[str, Any], root: str
) -> list[str]:
    """The request fields the report echoes against the staged request.

    The digests above bind the bytes; these bind the choices made over them.
    The same stream, reference and deck compare ``match`` under one
    ``abstract_cells`` pattern and ``mismatch`` under another, so a report of
    a different request is otherwise indistinguishable by digest. The whole
    request-side echo is compared, ``options`` block included
    (:func:`klayout_tools.lvs_batch_echo.echo_problems`)."""
    return echo_problems(report, pinned["request_echo"], root)


def _deck_problems(report: dict[str, Any], pinned: dict[str, Any]) -> list[str]:
    """``provenance.deck`` must name the requested deck and carry a hash."""
    problems: list[str] = []
    deck = get_path(report, ("provenance", "deck"))
    deck = deck if isinstance(deck, dict) else {}
    if deck.get("name") != pinned["deck"]:
        problems.append(
            f"provenance.deck.name is {deck.get('name')!r}, not the requested "
            f"deck {pinned['deck']!r}"
        )
    if not (isinstance(deck.get("content_hash"), str) and deck["content_hash"]):
        problems.append("provenance.deck.content_hash is absent")
    return problems


def _source_problems(
    source: dict[str, Any],
    index: int,
    rel: str,
    pinned: dict[str, Any],
    staged: dict[str, str],
    root: str,
) -> list[str]:
    """One ``provenance.pin_order_sources[index]`` entry naming the staged
    library ``rel``: its digest and its include records."""
    problems: list[str] = []
    if source.get("sha256") != staged[rel]:
        problems.append(
            f"provenance.pin_order_sources[{index}].sha256 is not the "
            f"digest of the staged {rel}"
        )
    expected = pinned["pin_order_includes"].get(rel, ())
    problems.extend(_include_problems(source, index, expected, staged, root))
    return problems


def _pdk_source_path(path: Any) -> bool:
    """Can a verifying host locate this file relative to its PDK root?"""
    prefix = PDK_ROOT_TOKEN + "/"
    if not isinstance(path, str) or not path.startswith(prefix) or "\x00" in path:
        return False
    return all(part not in ("", ".", "..") for part in path[len(prefix) :].split("/"))


def _pdk_library_problems(sources: list[Any], libraries: Sequence[str]) -> list[str]:
    """Every requested runner library needs evidence that cheap check can rehash."""
    problems = []
    for library in libraries:
        records = [
            (i, source)
            for i, source in enumerate(sources)
            if isinstance(source, dict) and source.get("library") == library
        ]
        if not records:
            problems.append(
                f"no provenance.pin_order_sources entry names library {library!r}"
            )
        for index, source in records:
            where = f"provenance.pin_order_sources[{index}] for library {library!r}"
            if not _pdk_source_path(source.get("path")):
                problems.append(f"{where} needs a file path under {PDK_ROOT_TOKEN}")
            digest = source.get("sha256")
            if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
                problems.append(f"{where} needs a SHA-256 digest")
    return problems


def _pin_order_problems(
    report: dict[str, Any],
    pinned: dict[str, Any],
    staged: dict[str, str],
    root: str,
) -> list[str]:
    """Every staged pin-order library must have a record in the report."""
    sources = get_path(report, ("provenance", "pin_order_sources"))
    sources = sources if isinstance(sources, list) else []
    problems = _pdk_library_problems(sources, pinned["libraries"])
    for rel in pinned["pin_order_files"]:
        staged_path = os.path.realpath(os.path.join(root, rel))
        records = [
            (index, source)
            for index, source in enumerate(sources)
            if isinstance(source, dict)
            and _source_path(source.get("path"), root) == staged_path
        ]
        if not records:
            problems.append(f"no provenance.pin_order_sources entry names {rel}")
        for index, source in records:
            problems.extend(_source_problems(source, index, rel, pinned, staged, root))
    return problems


def upgrade_legacy_report(
    report: dict[str, Any], pinned: dict[str, Any]
) -> dict[str, Any]:
    """``report`` with the response fields of issue #11147 filled in when the
    runner predates them. The fleet admits any build of the client's
    major/minor, and such a runner writes the full list with neither field,
    which answers a staged request that did not ask for compaction.

    Returned unchanged, so :func:`verify_staged_inputs` refuses it, when
    compaction was staged, when the report carries either field, or when
    ``net_correspondence`` is not a list of rows."""
    if pinned["request_echo"]["fields"]["net_correspondence_omitted"]:
        return report
    if report.keys() & {"net_correspondence_omitted", "net_correspondence_count"}:
        return report
    rows = net_correspondence_rows(report)
    if rows is None:
        return report
    return {
        **report,
        "net_correspondence_omitted": False,
        "net_correspondence_count": len(rows),
    }


def verify_staged_inputs(
    report: dict[str, Any],
    pinned: dict[str, Any],
    staged: dict[str, str],
    root: str,
    *,
    job_id: str,
) -> None:
    """Refuse a collected report that does not describe the staged inputs.

    Checked, against the staged request: every request-side echo -- the
    ``options`` block, ``top`` / ``reference_top``, ``reference_conversion``,
    ``parameter_tolerance``, the ``layout`` echoes and the passed deck
    options (``pinned["request_echo"]``, see
    :mod:`klayout_tools.lvs_batch_echo`), so a report of another request
    over the same bytes is refused, not written as this request's verdict.

    Checked, against the bytes uploaded: ``provenance.input`` (role
    ``layout`` and ``content_hash``), ``environment.layout_sha256`` and
    ``environment.reference_sha256`` (so ``klt lvs --check`` re-hashes the
    very bytes the runner compared), every ``provenance.pin_order_sources
    []`` entry naming a staged pin-order file together with the includes
    that library pulls in (``pinned["pin_order_includes"]``), and
    ``provenance.deck``, which must name the requested deck
    (``pinned["deck"]``) and carry its ``content_hash``: ``klt lvs --check``
    re-hashes the deck only from that block, so a report without it would be
    graded with the deck unverified. The report's paths are read
    after :func:`klayout_tools._batch_common.rewrite_runner_paths`, so a
    staged file appears under ``root``. Runner-side PDK libraries are not
    staged. Each needs a recorded path and digest for ``--check``."""
    problems = [
        *_input_problems(report, pinned, staged),
        *_closure_problems(report, pinned, staged),
        *_deck_problems(report, pinned),
        *staged_composite_problems(report, pinned, staged),
        *_request_problems(report, pinned, root),
        *_pin_order_problems(report, pinned, staged, root),
    ]
    if problems:
        raise LvsBatchError(
            f"batch job {job_id}: the collected report does not describe the "
            f"staged inputs: {'; '.join(problems)} {_NO_FALLBACK}",
            code=BATCH_REPORT_INPUT_MISMATCH_CODE,
            job_id=job_id,
            details={"input_mismatches": problems},
        )


def _restore_layout_paths(
    report: dict[str, Any], spellings: Mapping[str, str]
) -> dict[str, Any]:
    """Restore request echoes and the resolved LEF paths that replay compares."""
    restored: dict[str, Any] = {}
    for key in ("abstract_cell_lef", "def_pins"):
        echoed = report.get(key)
        if isinstance(echoed, str):
            restored[key] = spellings.get(echoed, echoed)
        elif isinstance(echoed, list):
            restored[key] = [
                spellings.get(item, item) if isinstance(item, str) else item
                for item in echoed
            ]
    cells = report.get("abstracted_cells")
    if isinstance(cells, list):
        restored["abstracted_cells"] = [
            {**cell, "lef_path": spellings.get(cell["lef_path"], cell["lef_path"])}
            if isinstance(cell, dict) and isinstance(cell.get("lef_path"), str)
            else cell
            for cell in cells
        ]
    return restored


def _bind_closure_to_caller(
    bound: dict[str, Any], reference: str, repo_root: str | None
) -> None:
    """Name the caller's netlist in the one-entry include closure
    (:func:`_closure_problems`) of a SPICE reference."""
    environment = bound.get("environment")
    if not isinstance(environment, dict):
        return
    closure = environment.get("reference_netlist_closure")
    if closure:
        entry = env_provenance.repo_relative_path(reference, repo_root=repo_root)
        bound["environment"] = {
            **environment,
            "reference_netlist_closure": [{**closure[0], **entry}],
        }


def bind_to_caller(
    report: dict[str, Any],
    *,
    layout: str,
    reference: str,
    spellings: Mapping[str, str],
) -> dict[str, Any]:
    """The collected report with its provenance bound to the caller's
    checkout, as a local run would have written it.

    The runner's tree has no repository, so its report records ``layout`` /
    ``reference`` as ``{"path": null, "scope": "external"}`` and its
    pin-order files under the scratch root. Both are rebuilt here from the
    caller's own files, against the one checkout root a local run picks
    (:func:`env_provenance_walk.common_repo_root`); a ``$PDK_ROOT/`` token
    the runner wrote for its own PDK's libraries passes through unchanged.
    The ``abstract_cell_lef`` / ``def_pins`` echoes go back to the caller's
    spelling, which ``--check --rerun`` replays."""
    repo_root = common_repo_root([layout, reference], find_repo_root=find_checkout_root)
    bound: dict[str, Any] = {
        **report,
        **_restore_layout_paths(report, spellings),
        "layout": env_provenance.repo_relative_path(layout, repo_root=repo_root),
        "reference": env_provenance.repo_relative_path(reference, repo_root=repo_root),
    }
    conversion = report.get("reference_conversion")
    if isinstance(conversion, dict) and isinstance(
        conversion.get("pin_order_files"), list
    ):
        bound["reference_conversion"] = {
            **conversion,
            "pin_order_files": portable_pin_order_files(
                conversion["pin_order_files"], None, repo_root
            ),
        }
    _bind_closure_to_caller(bound, reference, repo_root)
    bind_composite_to_caller(bound, repo_root)
    provenance = report.get("provenance")
    if isinstance(provenance, dict) and isinstance(
        provenance.get("pin_order_sources"), list
    ):
        bound["provenance"] = {
            **provenance,
            "pin_order_sources": portable_pin_order_sources(
                provenance["pin_order_sources"], None, repo_root
            ),
        }
    return bound


__all__ = [
    "BATCH_REPORT_INPUT_MISMATCH_CODE",
    "bind_to_caller",
    "pinned_members",
    "staged_digests",
    "upgrade_legacy_report",
    "verify_staged_inputs",
]
