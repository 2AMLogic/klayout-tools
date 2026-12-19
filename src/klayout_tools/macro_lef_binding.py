"""Bind single-master vendor LEFs to the cell names used by a physical design."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .env_provenance import repo_relative_path

# LEF is a whitespace-separated token stream: statements may share a line, and
# a keyword may be followed by its name on a later one. A comment runs to the
# end of its line; a quoted string keeps its `#` and spaces.
_TOKEN_RE = re.compile(rb'#[^\r\n]*|"[^"\r\n]*"|[^\s#"]+')


def _rename_master(data: bytes, master: str, cell: str) -> bytes:
    """Replace the two master-name tokens, preserving all other input bytes."""
    # A pin may have the same name as the macro. Its END closes the pin,
    # while FOREIGN and any comments naming the original master stay intact.
    old_name, new_name = master.encode(), cell.encode()
    start = depth = 0
    previous = b""
    for match in _TOKEN_RE.finditer(data):
        word = match.group()
        if word.startswith(b"#"):
            continue
        if word == old_name:
            if depth == 0 and previous == b"MACRO":
                start, depth = match.start(), 1
            elif depth and previous == b"PIN":
                depth += 1
            elif depth and previous == b"END":
                depth -= 1
                if depth == 0:
                    end = match.start()
                    size = len(old_name)
                    return (
                        data[:start]
                        + new_name
                        + data[start + size : end]
                        + new_name
                        + data[end + size :]
                    )
        previous = word
    raise ValueError(f"could not locate MACRO {master} and its closing END {master}")


def _write_bound_lef(
    source: str, output_dir: Path, master: str, cell: str, repo_root: str | None
) -> dict[str, Any]:
    data = _rename_master(Path(source).read_bytes(), master, cell)
    digest = hashlib.sha256(data).hexdigest()
    path = output_dir / f"macro_{digest}.lef"
    # Publish complete, content-addressed files. Repeated instances and STA
    # runs in the same directory can reuse them without overwriting an input.
    if path.exists():
        if path.read_bytes() != data:
            raise ValueError(
                f"derived LEF path already contains different bytes: {path}"
            )
    else:
        with TemporaryDirectory(dir=output_dir) as staging:
            temp = Path(staging) / path.name
            temp.write_bytes(data)
            temp.replace(path)
    location = (
        repo_relative_path(path, repo_root=repo_root)
        if repo_root is not None
        else {"path": None, "scope": "external"}
    )
    return {
        **location,
        "cell": cell,
        "lef_master": master,
        "filename": path.name,
        "content_hash": f"sha256:{digest}",
    }


def check_instance_bindings(
    macros: list[dict[str, Any]], error_cls: type[Exception]
) -> None:
    """OpenROAD has one master per name, even across different instances."""
    aliases = {m["cell_name"] for m in macros if m["cell_name"] != m["lef_master"]}
    sources: dict[str, str] = {}
    for macro in macros:
        cell, source = macro["cell_name"], macro["lef"]
        if cell in aliases and not os.path.samefile(
            sources.setdefault(cell, source), source
        ):
            raise error_cls(
                f"request.macros supplies different LEFs for netlist module '{cell}'"
            )


def bind_macro_lefs(
    macros: list[dict[str, Any]],
    output_dir: str,
    *,
    cell_key: str,
    repo_root: str | None,
    error_cls: type[Exception],
) -> dict[str, Any]:
    """Set the engine LEF on normalized records, and return additive provenance.

    The response echoes the caller's original LEF. Each distinct binding has
    one path and digest, even when several instances use it. The filename
    also identifies the artifact in run directories outside the request repo.
    """
    bindings: dict[tuple[str, str], dict[str, Any]] = {}
    for macro in macros:
        master = macro.get("lef_master")
        cell = macro[cell_key]
        if master is None or master == cell:
            continue
        source = macro["lef"]
        key = (os.path.realpath(source), cell)
        if key not in bindings:
            try:
                bindings[key] = _write_bound_lef(
                    source, Path(output_dir), master, cell, repo_root
                )
            except (OSError, ValueError) as exc:
                raise error_cls(
                    f"could not bind MACRO '{master}' to '{cell}' from {source}: {exc}"
                ) from exc
        macro["source_lef"] = source
        macro["lef"] = str(Path(output_dir) / bindings[key]["filename"])
    return {"derived_macro_lefs": list(bindings.values())} if bindings else {}
