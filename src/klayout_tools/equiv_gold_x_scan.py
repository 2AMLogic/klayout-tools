"""Which gold outputs of a ``klt equiv`` proof can be ``x`` (#11742).

A proof run with ``request.ignore_gold_x`` (see ``equiv_gold_x``) may have
leaned on don't-cares, so its report names the outputs where it could have.
The question is put to Yosys's ``sat`` on the very miter the proof ran on, so
"can be ``x``" means exactly what the proof's mask saw.
"""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from ._yosys_script import yosys_path_token
from .equiv_gold_x import GOLD_X_OUTPUTS_FIELD
from .equiv_yosys import (
    _SAT_MODEL_RE,
    _SAT_NO_MODEL_RE,
    _SAT_PASS_RE,
    _SAT_TIMEOUT_RE,
    _write_yosys_log,
    _YosysRunResult,
)

#: The miter's own prefix for a gold output port.
_GOLD_PREFIX = "gold_"


def _write_scan_inputs(
    miter_json_path: str, safe_json_path: str, script_path: str, timeout_s: int
) -> list[str]:
    """Write the scan script and the miter it reads; return the gold output
    port names, in the order the script queries them.

    The gold outputs are renamed in a copy of the miter's JSON, so no
    design-chosen name appears in the script: a port ending in ``;`` would
    split the ``sat`` command line.
    """
    with open(miter_json_path, encoding="utf-8") as handle:
        design = json.load(handle)
    miter = design["modules"]["miter"]
    ports = sorted(name for name in miter["ports"] if name.startswith(_GOLD_PREFIX))
    lines = [f"read_json {yosys_path_token(safe_json_path)}"]
    for index, port in enumerate(ports):
        alias = f"klt_gold_x_{index}"
        for section in ("ports", "netnames"):
            miter[section][alias] = miter[section].pop(port)
        lines.append(
            "sat -enable_undef -set-def-inputs "
            f"-set-any-undef {alias} -timeout {timeout_s} miter"
        )
    with open(safe_json_path, "w", encoding="utf-8") as handle:
        json.dump(design, handle)
    with open(script_path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")
    return [port[len(_GOLD_PREFIX) :] for port in ports]


def _classify_scan(stdout: str, ports: list[str]) -> list[str] | None:
    """The ``ports`` for which ``sat`` found an ``x`` model, or ``None`` when
    any one query has no verdict: a partial list would read as a complete
    one."""
    sections = _SAT_PASS_RE.split(stdout)[1:]
    if len(sections) != len(ports):
        return None
    found: list[str] = []
    for port, section in zip(ports, sections, strict=True):
        if _SAT_TIMEOUT_RE.search(section):
            return None
        if _SAT_MODEL_RE.search(section):
            found.append(port)
        elif not _SAT_NO_MODEL_RE.search(section):
            return None
    return found


def scan_gold_x_outputs(
    *,
    miter_json_path: str,
    output_dir: str,
    timeout_s: float,
    yosys_binary: str,
    run_yosys: Callable[[str, float, str], _YosysRunResult],
) -> tuple[list[str] | None, list[dict[str, str]], float]:
    """The gold output ports that can be ``x`` for some Boolean input:
    ``(names, diagnostics, elapsed_s)``.

    ``names`` is ``[]`` when every port was shown never ``x``, and ``None``,
    with a ``gold_x_scan_incomplete`` warning, when that was not established
    for every port. ``timeout_s`` bounds the whole scan.
    """
    safe_json_path = os.path.join(output_dir, "gold_x_miter_scan.json")
    script_path = os.path.join(output_dir, "equiv_gold_x.ys")
    log_path = os.path.join(output_dir, "equiv_gold_x.log")

    def _incomplete(reason: str, elapsed_s: float) -> tuple[Any, ...]:
        diagnostic = {
            "severity": "warning",
            "code": "gold_x_scan_incomplete",
            "message": "could not determine which gold outputs can be x "
            f"({reason}) -- {GOLD_X_OUTPUTS_FIELD} is null, which is not an "
            "empty list",
        }
        return None, [diagnostic], elapsed_s

    try:
        ports = _write_scan_inputs(
            miter_json_path, safe_json_path, script_path, max(1, round(timeout_s))
        )
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return _incomplete(f"could not prepare the scan: {exc}", 0.0)

    run = run_yosys(script_path, timeout_s, yosys_binary)
    _write_yosys_log(log_path, run)
    if run.timed_out:
        return _incomplete(f"yosys did not complete within {timeout_s}s", run.elapsed_s)
    if run.returncode != 0:
        return _incomplete(f"yosys failed, see {log_path}", run.elapsed_s)
    names = _classify_scan(run.stdout, ports)
    if names is None:
        return _incomplete(f"a query had no verdict, see {log_path}", run.elapsed_s)
    return names, [], run.elapsed_s
