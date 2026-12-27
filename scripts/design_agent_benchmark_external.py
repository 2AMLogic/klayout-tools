"""Independent DRC and LVS for the layout benchmark (issue #10783).

``klt drc`` / ``klt lvs`` may do the scoring, but a grader that only trusts
its own toolkit cannot show that it is fair to an agent that did not use it.
This module runs the PDK's native open-source checkers on a private copy of a
layout -- Magic's DRC and Netgen's LVS -- through the same PDK install
``klt`` resolves, and reports a verdict the scorer combines with ``klt``'s
own: a run passes a check only when both agree.

Protocol 2.0.0 (``benchmarks/design-agent/layout-protocol-v2.json``) declares
which Magic rules are enforced and which are waived, with the reason; nothing
here decides that. Everything runs headless, needs no credentials, and never
imports ``klt``'s DRC or LVS engine.

Magic reports each error area through ``drc find``; this host's Netgen build
cannot read GDS, so LVS extracts with Magic first and compares SPICE against
SPICE. The extracted netlist is translated by two fixed, task-independent
rules before Netgen sees it: a PDK device subcircuit becomes the abstract
MOS device the frozen netlists use (``sky130_fd_pr__nfet_01v8`` -> ``nfet``),
with lengths written in the same ``U`` suffix as the reference so Netgen's
property check compares like units, and the top circuit carries the top
cell's name. The reference netlist is never rewritten.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

#: Magic stops listing errors after this many areas; a layout that reaches it
#: is reported as truncated and fails the check (fail closed).
DRC_ERROR_CAP = 2000

DRC_STYLE = "drc(full)"
MAGIC_TIMEOUT_S = 600.0
NETGEN_TIMEOUT_S = 600.0

_RULE_RE = re.compile(r"\(([A-Za-z0-9_./\-]+)\)\s*$")
_AREA_RE = re.compile(r"^Error area #(\d+):")
#: ``X<name> d g s b sky130_fd_pr__<n|p>fet_01v8 ... w=<w> l=<l> ...``
_DEVICE_RE = re.compile(
    r"^X(?P<name>\S+)\s+(?P<d>\S+)\s+(?P<g>\S+)\s+(?P<s>\S+)\s+(?P<b>\S+)\s+"
    r"sky130_fd_pr__(?P<kind>[np])fet_01v8\b(?P<rest>.*)$"
)
_VALUE_RE = {
    "w": re.compile(r"\bw=([\d.eE+-]+)"),
    "l": re.compile(r"\bl=([\d.eE+-]+)"),
}
#: What ``drc find n`` prints past the last error area.
_NO_MORE = "There aren't that many errors"
#: What it prints instead when there are none at all.
_NO_ERRORS = "There are no errors in"
_TOP_LEVEL_RE = re.compile(r"^\* Top level circuit (\S+)")
_SUBCKT_RE = re.compile(r"^\.subckt\s+(\S+)")
_VERSION_RES = {
    "magic": (re.compile(r"Magic (\S+) revision (\S+)"), "{0} revision {1}"),
    "netgen": (re.compile(r"Netgen (\S+) compiled"), "{0}"),
}


class ExternalCheckError(Exception):
    """The independent checker could not run (tool or PDK missing)."""


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def pdk_tool_paths(pdk: dict[str, Any]) -> dict[str, str]:
    """Magic tech file and Netgen setup script of a resolved ``klt`` PDK."""
    assets = pdk.get("assets") or {}
    magic_dir, netgen_dir = assets.get("magic"), assets.get("netgen")
    if not magic_dir or not netgen_dir:
        raise ExternalCheckError(
            f"pdk {pdk.get('variant')!r} has no magic/netgen assets"
        )
    variant = pdk["variant"]
    tech = Path(magic_dir) / f"{variant}.tech"
    setup = Path(netgen_dir) / f"{variant}_setup.tcl"
    for path in (tech, setup):
        if not path.is_file():
            raise ExternalCheckError(f"pdk file not found: {path}")
    return {"tech": str(tech), "setup": str(setup)}


def _require_tool(name: str) -> str:
    found = shutil.which(name)
    if not found:
        raise ExternalCheckError(f"{name!r} is not on PATH")
    return found


def _run(
    cmd: list[str],
    *,
    cwd: Path,
    timeout_s: float,
    log: Path,
    stdin: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    with log.open("w") as handle:
        try:
            return subprocess.run(  # -- caller-controlled external checker
                cmd,
                cwd=str(cwd),
                stdin=None if stdin is None else stdin.open("rb"),
                stdout=handle,
                stderr=subprocess.STDOUT,
                text=True,
                timeout=timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise ExternalCheckError(
                f"{cmd[0]} timed out after {timeout_s:g}s"
            ) from exc


def _version(tool: str, text: str) -> str | None:
    pattern, template = _VERSION_RES[tool]
    match = pattern.search(text)
    return template.format(*match.groups()) if match else None


# --------------------------------------------------------------------------
# Magic DRC
# --------------------------------------------------------------------------


def drc_script(gds: Path, top: str, cap: int = DRC_ERROR_CAP) -> str:
    """The Magic batch script: read, load, check under ``drc(full)``, then list
    every error area (``drc find n`` prints an area and its reasons; past the
    last one it prints that there are no more)."""
    lines = [
        f"drc style {DRC_STYLE}",
        f"gds read {gds}",
        f"load {top}",
        "drc on",
        "drc catchup",
        "drc check",
        "drc catchup",
    ]
    lines += [f"drc find {n}" for n in range(1, cap + 1)]
    lines += ["quit -noprompt"]
    return "\n".join(lines) + "\n"


def parse_magic_drc(log: str, cap: int = DRC_ERROR_CAP) -> dict[str, Any]:
    """Per-rule error counts from a Magic log written by :func:`drc_script`.

    A reason line ends in ``(rule)``; one without a rule token is counted as
    ``unparsed`` and fails the check, since it is an error nobody classified.
    """
    reasons: list[str] = []
    areas = 0
    in_area = False
    for raw in log.splitlines():
        line = raw.strip()
        if _AREA_RE.match(line):
            areas += 1
            in_area = True
        elif in_area and line and _NO_MORE not in line:
            reasons.append(line)
        else:
            in_area = False
    by_rule: dict[str, int] = {}
    for reason in reasons:
        match = _RULE_RE.search(reason)
        rule = match.group(1) if match else "unparsed"
        by_rule[rule] = by_rule.get(rule, 0) + 1
    return {
        "error_count": len(reasons),
        "by_rule": dict(sorted(by_rule.items())),
        "truncated": areas >= cap and _NO_MORE not in log,
    }


def run_magic_drc(
    gds: Path,
    top: str,
    workdir: Path,
    *,
    tech: str,
    waives: Iterable[str] = (),
    magic: str = "magic",
    cap: int = DRC_ERROR_CAP,
) -> dict[str, Any]:
    """Magic DRC of the single top cell ``top`` in ``gds`` on a private copy.
    ``waives`` are the protocol's waived rule names: errors on them are
    reported under ``waived`` and do not fail the check."""
    workdir.mkdir(parents=True, exist_ok=True)
    private = workdir / "magic-drc.gds"
    shutil.copyfile(gds, private)
    script = workdir / "drc.tcl"
    script.write_text(drc_script(private, top, cap))
    log_path = workdir / "magic-drc.log"
    try:
        proc = _run(
            [
                _require_tool(magic),
                "-T",
                tech,
                "-dnull",
                "-noconsole",
                "-rcfile",
                os.devnull,
                str(script),
            ],
            cwd=workdir,
            timeout_s=MAGIC_TIMEOUT_S,
            log=log_path,
        )
    except ExternalCheckError as exc:
        return {"status": "error", "error": str(exc)}
    log = log_path.read_text()
    return {
        "tool": "magic",
        "version": _version("magic", log),
        "style": DRC_STYLE,
        **_drc_verdict(log, proc.returncode, waives, cap),
        "gds_sha256": file_sha256(private),
        "log": log_path.name,
    }


def _drc_verdict(
    log: str, returncode: int, waives: Iterable[str], cap: int
) -> dict[str, Any]:
    waived_set = set(waives)
    if returncode != 0 or "Loading" not in log or "couldn't be read" in log:
        return {"status": "error", "error": f"magic exited {returncode}"}
    if f'DRC style is now "{DRC_STYLE}"' not in log:
        return {"status": "error", "error": f"magic did not select {DRC_STYLE}"}
    counts = parse_magic_drc(log, cap)
    if not counts["truncated"] and _NO_MORE not in log and _NO_ERRORS not in log:
        return {"status": "error", "error": "magic reported no DRC result"}
    by_rule = counts["by_rule"]
    violations = {r: n for r, n in by_rule.items() if r not in waived_set}
    return {
        "status": "violations" if violations or counts["truncated"] else "clean",
        "error": None,
        "error_count": counts["error_count"],
        "by_rule": by_rule,
        "violations": violations,
        "waived": {r: n for r, n in by_rule.items() if r in waived_set},
        "waives": sorted(waived_set),
        "truncated": counts["truncated"],
    }


# --------------------------------------------------------------------------
# Netgen LVS (through Magic extraction)
# --------------------------------------------------------------------------


def extract_script(gds: Path, top: str, out_spice: Path) -> str:
    """Magic batch script that extracts ``top`` as a *flat* cell. Netgen drops
    a net that hangs on one pin inside a subcell it flattens (an n-well island
    tied only to a device bulk), so hierarchy is removed before extraction."""
    flat = f"{top}__flat"
    return (
        "\n".join(
            [
                f"gds read {gds}",
                f"load {top}",
                f"flatten {flat}",
                f"load {flat}",
                "extract all",
                "ext2spice lvs",
                f"ext2spice -o {out_spice} {flat}",
                "quit -noprompt",
            ]
        )
        + "\n"
    )


def translate_extracted(spice: str, top: str) -> str:
    """The two documented translations: PDK device subcircuits become the
    abstract MOS devices of the frozen netlists (same ``U`` units), and the
    top circuit is named after the top cell."""
    out: list[str] = []
    renamed = False
    for line in spice.splitlines():
        device = _DEVICE_RE.match(line)
        if device:
            rest = device.group("rest")
            values = {
                key: (
                    _VALUE_RE[key].search(rest).group(1)
                    if _VALUE_RE[key].search(rest)
                    else "0"
                )
                for key in ("w", "l")
            }
            out.append(
                f"M{device.group('name')} {device.group('d')} {device.group('g')} "
                f"{device.group('s')} {device.group('b')} {device.group('kind')}fet "
                f"w={values['w']}U l={values['l']}U"
            )
            continue
        match = _SUBCKT_RE.match(line)
        if match and not renamed:
            out.append(f".subckt {top}")
            renamed = True
            continue
        match = _TOP_LEVEL_RE.match(line)
        if match and not renamed:
            out.append(f".subckt {top}")
            renamed = True
            continue
        out.append(line)
    if not renamed:
        raise ExternalCheckError("extracted netlist has no top circuit")
    return "\n".join(out) + "\n"


def netgen_verdict(console: str) -> dict[str, Any]:
    """Match only when Netgen says the circuits match uniquely *and* no device
    property (W, L) differs -- a resized device is a mismatch, not a warning."""
    if (
        "Result: Circuits match uniquely." in console
        and "Property errors" not in console
    ):
        return {"status": "match", "error": None}
    if "Result: Netlists do not match." in console or "Property errors" in console:
        return {"status": "mismatch", "error": None}
    return {"status": "error", "error": "netgen reported no result"}


def run_netgen_lvs(
    gds: Path,
    top: str,
    netlist: Path,
    workdir: Path,
    *,
    tech: str,
    setup: str,
    magic: str = "magic",
    netgen: str = "netgen",
) -> dict[str, Any]:
    """Netgen LVS of ``top`` in ``gds`` against ``netlist`` (both named ``top``)
    on a private copy of the layout: Magic extracts a flat SPICE netlist, it
    is translated (:func:`translate_extracted`), and Netgen compares."""
    workdir.mkdir(parents=True, exist_ok=True)
    private = workdir / "netgen-lvs.gds"
    shutil.copyfile(gds, private)
    raw = workdir / "extracted-raw.spice"
    script = workdir / "extract.tcl"
    script.write_text(extract_script(private, top, raw))
    magic_log = workdir / "magic-extract.log"
    try:
        proc = _run(
            [
                _require_tool(magic),
                "-T",
                tech,
                "-dnull",
                "-noconsole",
                "-rcfile",
                os.devnull,
                str(script),
            ],
            cwd=workdir,
            timeout_s=MAGIC_TIMEOUT_S,
            log=magic_log,
        )
        if proc.returncode != 0 or not raw.is_file():
            return {
                "status": "error",
                "error": f"magic extraction exited {proc.returncode}",
            }
        flat = workdir / "extracted.spice"
        flat.write_text(translate_extracted(raw.read_text(), top))
        netgen_log = workdir / "netgen-lvs.log"
        proc = _run(
            [
                _require_tool(netgen),
                "-batch",
                "lvs",
                f"{flat} {top}",
                f"{netlist} {top}",
                setup,
                str(workdir / "netgen-lvs.com"),
            ],
            cwd=workdir,
            timeout_s=NETGEN_TIMEOUT_S,
            log=netgen_log,
        )
    except ExternalCheckError as exc:
        return {"status": "error", "error": str(exc)}
    console = netgen_log.read_text()
    return {
        "tool": "netgen",
        "version": _version("netgen", console),
        **netgen_verdict(console),
        "magic_version": _version("magic", magic_log.read_text()),
        "gds_sha256": file_sha256(private),
        "netlist_sha256": file_sha256(netlist),
        "log": netgen_log.name,
    }


# --------------------------------------------------------------------------
# Both checks, one entry point
# --------------------------------------------------------------------------


def run_external_checks(
    gds: Path,
    top: str,
    netlist: Path,
    workdir: Path,
    *,
    pdk: dict[str, Any],
    waives: Iterable[str] = (),
) -> dict[str, Any]:
    """Magic DRC and Netgen LVS of one layout against one netlist, under the
    protocol's waived rules. Each report binds itself to the copy it checked
    (``gds_sha256``) and, for LVS, to the reference (``netlist_sha256``)."""
    paths = pdk_tool_paths(pdk)
    return {
        "drc": run_magic_drc(
            gds, top, workdir / "magic", tech=paths["tech"], waives=waives
        ),
        "lvs": run_netgen_lvs(
            gds,
            top,
            netlist,
            workdir / "netgen",
            tech=paths["tech"],
            setup=paths["setup"],
        ),
    }


def external_passes(report: dict[str, Any]) -> bool:
    """A report passes when its checker ran and found nothing enforced."""
    return report.get("status") in ("clean", "match")


def main(argv: list[str] | None = None) -> int:
    """``python scripts/design_agent_benchmark_external.py GDS NETLIST TOP
    [--pdk sky130] [--waive RULE ...]``: run both checks and print the JSON."""
    import argparse

    from klayout_tools.pdk import find_pdk_for_deck

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("gds")
    parser.add_argument("netlist")
    parser.add_argument("top")
    parser.add_argument("--pdk", default="sky130")
    parser.add_argument("--waive", action="append", default=[])
    parser.add_argument("--workdir", default=None)
    args = parser.parse_args(argv)
    workdir = Path(args.workdir) if args.workdir else None
    if workdir is None:
        workdir = Path(tempfile.mkdtemp(prefix="external-checks-"))
    report = run_external_checks(
        Path(args.gds),
        args.top,
        Path(args.netlist),
        workdir,
        pdk=find_pdk_for_deck(args.pdk),
        waives=args.waive,
    )
    print(json.dumps(report, indent=2))
    print(f"workdir: {workdir}", file=sys.stderr)
    return 0 if all(external_passes(report[k]) for k in ("drc", "lvs")) else 1


if __name__ == "__main__":
    raise SystemExit(main())
