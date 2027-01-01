"""Frontend evidence from the Verilog reads that produced an opaque-cut design.

Yosys flattens packed dimensions in RTLIL. Its unsimplified syntax tree still
distinguishes a plain vector from an array or a named type. Parameter probes
consume the same preprocessed Verilog compilation units as the flattened design.
"""

from __future__ import annotations

import io
import os
import re
from collections.abc import Callable, Iterator, Set
from contextlib import nullcontext
from pathlib import Path
from typing import Any, TextIO

from ._provenance import content_hash
from ._report_verify import get_path, hash_check
from ._yosys_script import yosys_path_token
from .equiv_aux import (
    REVISION_ATTEMPTS,
    DependencyRevision,
    ProofInputs,
    input_revision,
    read_at_one_revision,
    read_dependencies,
)
from .equiv_dir_moves import DirectoryMoves
from .equiv_errors import EquivError
from .equiv_opaque_check import OpaqueStop
from .equiv_opaque_parameters import CUT_FIELD, check_parameter_declarations

VERILOG_ATTRIBUTE = "klt_opaque_cut_verilog"
#: ``provenance.input`` key listing the files a cut read beyond the request's.
_INPUTS_KEY = "opaque_cut_inputs"
_ROOTS_KEY = "opaque_cut_input_roots"
_PATH_VERSION_KEY = "opaque_cut_input_path_version"
# Earlier manifests could collapse a symlink followed by '..'.
_PATH_VERSION = 2
_ROOT_FIELDS = (
    "sources",
    "blackbox_verilog",
    "blackbox_liberty",
    "liberty",
    "liberty_fallback",
)
_PP_START = "-- Verilog code after preprocessor --\n"
_PP_END = "-- END OF DUMP --\n"
_AST_MODULE = re.compile(r"^    AST_MODULE <[^\n]*> str='(?:\$abstract)?\\([^'\n]+)'")
#: One Yosys script token: a double-quoted file name, or a run of
#: non-whitespace. No other token of a ``read_verilog`` line is quoted.
_SCRIPT_TOKEN_RE = re.compile(r'"[^"]*"|\S+')
_MEMBER = re.compile(
    r"^      AST_(\w+) <[^\n]*> str='\\([^'\n]+)'([^\n]*)\n((?:        [^\n]*\n)*)",
    re.M,
)
# One gate primitive and the more deeply indented lines holding its arguments.
_PRIMITIVE = re.compile(
    r"^( +)AST_PRIMITIVE <([^\n]+)> str='(buf|bufif0|bufif1|and|or|xor)'[^\n]*\n"
    r"((?:\1  [^\n]*\n)*)",
    re.M,
)


def capture_declarations(
    commands: list[str], work_dir: str, label: str
) -> tuple[list[str], list[Path]]:
    lines = []
    logs: list[Path] = []
    for command in commands:
        if command.startswith("read_verilog "):
            log = Path(work_dir) / f"{label}_{len(logs)}.frontend.log"
            logs.append(log)
            options = command.removeprefix("read_verilog ")
            flags = f"-setattr {VERILOG_ATTRIBUTE} -ppdump -dump_ast1 -no_dump_ptr"
            log_token = yosys_path_token(log)
            command = f"tee -q -o {log_token} read_verilog {flags} {options}"
        lines.append(command)
    return lines, logs


def check_declarations(
    logs: list[Path],
    module: str,
    ports: set[str],
    parameters: dict[str, str],
    *,
    freeze: bool,
) -> None:
    found = False
    for log in logs:
        try:
            unit = log.with_suffix(".v")
            with log.open(encoding="utf-8") as handle:
                destination = (
                    unit.open("w", encoding="utf-8") if freeze else nullcontext()
                )
                with destination as out:
                    _capture_unit(handle, out)
                for body in _module_bodies(handle, module):
                    found = True
                    _check_layout(body, module, ports)
                    if parameters:
                        check_parameter_declarations(
                            unit.read_text(encoding="utf-8"), module, parameters
                        )
        except (OSError, UnicodeError) as exc:
            raise EquivError(
                f"{CUT_FIELD}: cannot read frontend evidence: {exc}"
            ) from exc
    if not found:
        raise EquivError(f"{CUT_FIELD}: cannot establish the port layout of '{module}'")


def preprocessed_source(log: Path) -> str:
    """The preprocessed compilation unit recorded in one frontend log."""
    unit = io.StringIO()
    try:
        with log.open(encoding="utf-8") as handle:
            _capture_unit(handle, unit)
    except (OSError, UnicodeError) as exc:
        raise EquivError(f"{CUT_FIELD}: cannot read frontend evidence: {exc}") from exc
    return unit.getvalue()


def preprocessed_units(output: str) -> list[str]:
    """Every compilation unit a run's ``-ppdump`` reads printed, in order."""
    return [part.split(_PP_END)[0] for part in output.split(_PP_START)[1:]]


def wire_lowered_primitives(dump: str) -> Iterator[tuple[str, str]]:
    """``(gate, where)`` of each primitive in a syntax-tree dump that the
    frontend can lower to an ordinary connection: ``buf``, ``and``/``or``/
    ``xor`` with one input, and ``bufif0``/``bufif1`` with a constant enable.
    """
    for match in _PRIMITIVE.finditer(dump):
        indent, where, gate, body = match.groups()
        # Its own arguments only, not those of a call inside one. Beyond
        # an output and one input, the gate stays a cell.
        arguments = re.findall(rf"^{indent}  AST_ARGUMENT ", body, re.M)
        if gate not in ("and", "or", "xor") or len(arguments) <= 2:
            yield gate, where


def refuse_ambiguous_feedback(logs: list[Path], label: str) -> None:
    """Require four-state wire evidence before accepting direct macro wiring.

    After :func:`wire_lowered_primitives` the flattened design cannot
    establish whether a path that looks like a wire actually preserves Z.
    """
    for log in logs:
        with log.open(encoding="utf-8") as handle:
            _capture_unit(handle, None)
            dump = handle.read()
        for gate, where in wire_lowered_primitives(dump):
            raise EquivError(
                f"{CUT_FIELD}: {label} contains a Verilog {gate} primitive at "
                f"{where}. Yosys can lower it to a plain wire, although it turns "
                "a released ('z') value into 'x', so the cut cannot verify "
                "direct wiring between macro outputs and inputs on this side"
            )


def isolated_cwd(work_dir: str) -> str:
    """An empty directory for the planning Yosys runs to start in.

    Yosys looks for a relative `` `include `` or ``$readmem`` file in its
    working directory before the source's own, so a file in the invocation
    directory could replace a recorded one without changing anything cheap
    ``--check`` can see. It is nested so that ``../`` stays inside the private
    work dir too.
    """
    path = os.path.join(work_dir, *["cwd"] * 8)
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        raise EquivError(f"{CUT_FIELD} could not create a work dir: {exc}") from exc
    return path


def _capture_unit(lines: TextIO, out: TextIO | None) -> None:
    """Consume the preprocessor dump, saving the exact text only for a probe."""
    for line in lines:
        if line == _PP_START:
            break
    for line in lines:
        if line == _PP_END:
            return
        if line == _PP_START:
            break
        if out is not None:
            out.write(line)
    raise EquivError(f"{CUT_FIELD}: cannot isolate the preprocessed source")


def _module_bodies(lines: TextIO, module: str) -> Iterator[str]:
    """Stream past unrelated ASTs; a gate netlist's dump can be very large."""
    body: list[str] | None = None
    for line in lines:
        if line in (_PP_START, _PP_END):
            raise EquivError(f"{CUT_FIELD}: ambiguous Verilog frontend dump")
        if line.startswith("    AST_MODULE "):
            header = _AST_MODULE.match(line)
            body = [] if header and header[1] == module else None
        elif body is not None:
            if line.rstrip() == "--- END OF AST DUMP ---":
                yield "".join(body)
                body = None
            else:
                body.append(line)
    if body is not None:
        raise EquivError(f"{CUT_FIELD}: incomplete declaration of '{module}'")


def probe_reads(commands: list[str], logs: list[Path]) -> list[str]:
    """Replay each compilation unit in its original Verilog or library mode.
    Defines and includes were expanded by the read that produced the proof."""
    frozen = iter(log.with_suffix(".v") for log in logs)
    lines = []
    for command in commands:
        if command.startswith("read_verilog "):
            flags = _SCRIPT_TOKEN_RE.findall(command)[1:-1]
            mode = " ".join(flag for flag in ("-sv", "-lib", "-nowb") if flag in flags)
            unit = yosys_path_token(next(frozen))
            command = f"read_verilog -nopp -defer -pwires {mode} {unit}"
        lines.append(command)
    return lines


def frontend_error(work_dir: str) -> str:
    """Recover the failed frontend's diagnostic redirected by Yosys tee -q."""
    for path in Path(work_dir).glob("*.frontend.log"):
        try:
            with path.open(encoding="utf-8", errors="replace") as handle:
                last = ""
                for line in handle:
                    if line.strip():
                        last = line.strip()
        except OSError:
            continue
        if ": ERROR:" in last or last.startswith("ERROR:"):
            return last
    return ""


def _check_layout(body: str, module: str, ports: set[str]) -> None:
    seen = set()
    for member in _MEMBER.finditer(body):
        kind, name, flags, children = member.groups()
        if name not in ports:
            continue
        shapes = re.findall(r"^        (AST_\w+)", children, re.M)
        if kind != "WIRE" or shapes not in ([], ["AST_RANGE"]) or "][" in flags:
            raise EquivError(
                f"{CUT_FIELD}: port '{name}' of '{module}' has a layout the cut "
                "cannot validate. Declare a scalar or one packed vector range"
            )
        seen.add(name)
    if missing := sorted(ports - seen):
        raise EquivError(
            f"{CUT_FIELD}: cannot establish port '{missing[0]}' layout in '{module}'"
        )


class PlanningInputs:
    """Pin each external file before Yosys reads it for a validated snapshot.

    A pass with previously unknown inputs is discovery only. Yosys's make
    dependency file names the files actually opened, including transitive
    Verilog includes and memory images. Later passes must use pinned inputs,
    and one that read a live file is repeated until its directories held still.
    """

    def __init__(
        self, sides: dict[str, dict[str, Any]], work_dir: str, output_dir: str
    ) -> None:
        self.opaque_stop: OpaqueStop | None = None
        self.work_dir = Path(work_dir)
        self.inputs = ProofInputs.capture(
            sides["gold"], sides["gate"], scratch_dir=output_dir
        )
        self.roots = _root_files(sides)
        self.captured_roots = _root_files(
            {"gold": self.inputs.gold, "gate": self.inputs.gate}
        )
        self.declared = frozenset(
            Path(path).absolute()
            for fields in self.captured_roots.values()
            for paths in fields.values()
            for path in paths
        )
        self.pinned = set(self.declared)
        self.moves = DirectoryMoves()
        self.revision = self._revision()

    def _revision(self) -> DependencyRevision:
        root = self.inputs.snapshot.root
        return input_revision(self.pinned, CUT_FIELD, root, self.moves)

    def provenance(self, request_dir: str) -> dict[str, Any]:
        """Pin discovered inputs and the request file selection that led to them."""
        mirror = Path(self.inputs.snapshot.root)
        external = sorted(self.pinned - self.declared)
        digests = read_at_one_revision(
            external,
            lambda pinned: {path: pinned.digest(str(path)) for path in external},
        )
        found = [
            {
                "path": _lookup_path(
                    Path(mirror.anchor) / path.relative_to(mirror)
                    if path.is_relative_to(mirror)
                    else path,
                    request_dir,
                ),
                "content_hash": digests[path],
            }
            for path in external
        ]
        if not found:
            return {}
        return {
            _INPUTS_KEY: found,
            _PATH_VERSION_KEY: _PATH_VERSION,
            _ROOTS_KEY: _root_manifest(self.roots, request_dir, self.captured_roots),
        }

    def _external_inputs(self, name: str, tee_log_tokens: Set[str]) -> set[Path]:
        deps = read_dependencies(
            self.work_dir / f"{name}.ys.d", CUT_FIELD, tee_log_tokens
        )
        return {p for p in deps if p.parent != self.work_dir}

    def discover(self, name: str, tee_log_tokens: Set[str]) -> bool:
        unknown = self._external_inputs(name, tee_log_tokens) - self.pinned
        self.check_revision()
        self.pinned |= unknown
        self.revision = self._revision()
        return bool(unknown)

    def read(
        self,
        name: str,
        run: Callable[[], None],
        tee_log_tokens: Set[str] = frozenset(),
    ) -> None:
        """Repeat the budgeted read until it sees only pinned inputs at one revision."""
        for _ in range(REVISION_ATTEMPTS):
            run()
            if self.verify(name, tee_log_tokens):
                return
        raise EquivError(
            f"{CUT_FIELD}: input directories changed during planning; "
            "rerun with stable inputs"
        )

    def verify(self, name: str, tee_log_tokens: Set[str]) -> bool:
        """Refuse a new or changed input. ``False`` if the pass read a live
        file and a directory moved since the last one, so it cannot be used."""
        opened = self._external_inputs(name, tee_log_tokens)
        if unknown := opened - self.pinned:
            raise EquivError(
                f"{CUT_FIELD}: Yosys opened a new input during validation: "
                f"{min(unknown)}"
            )
        previous, self.revision = self.revision, self.check_revision()
        return opened <= self.declared or self.revision.directories_held_since(previous)

    def check_revision(self) -> DependencyRevision:
        self.inputs.verified_hashes()
        current = self._revision()
        for path, state in current.files.items():
            if self.revision.files[path] != state:
                raise EquivError(
                    f"{CUT_FIELD}: input '{self.inputs.snapshot.restore(path)}' "
                    "changed during planning; rerun with stable inputs"
                )
        return current


def _root_files(sides: dict[str, dict[str, Any]]) -> dict[str, dict[str, list[str]]]:
    return {
        label: {
            field: value if isinstance(value, list) else [value]
            for field in _ROOT_FIELDS
            if (value := side.get(field))
        }
        for label, side in sides.items()
    }


def _lookup_path(path: str | Path, request_dir: str) -> str:
    """Rebase an absolute lookup without collapsing any of its components."""
    target, base = Path(path), Path(request_dir)
    if target.is_relative_to(base):
        return str(target.relative_to(base))
    # '..' out of a symlinked request directory climbs its physical parent.
    # Compute only the climb from that base; keep the whole target suffix.
    base = base.resolve()
    if target.drive != base.drive:
        return str(target)
    common = os.path.commonpath((base, target))
    return str(Path(os.path.relpath(common, base)) / target.relative_to(common))


def _root_manifest(
    roots: dict[str, dict[str, list[str]]],
    request_dir: str,
    captured_roots: dict[str, dict[str, list[str]]] | None = None,
) -> dict[str, dict[str, list[dict[str, str | None]]]]:
    # Keep side, order and the file at each location. A content hash over the
    # union of sources would also match a swapped file or a relocated source.
    captured = roots if captured_roots is None else captured_roots
    return {
        label: {
            field: [
                {
                    "path": _lookup_path(path, request_dir),
                    "content_hash": content_hash(proof_path),
                }
                for path, proof_path in zip(paths, captured[label][field], strict=True)
            ]
            for field, paths in fields.items()
        }
        for label, fields in roots.items()
    }


def recorded_input_checks(
    committed: dict[str, Any], sides: dict[str, dict[str, Any]], request_dir: str
) -> list[dict[str, Any]]:
    """Rehash discovered inputs only as evidence for the recorded source selection."""
    checks = []
    for entry in get_path(committed, ("provenance", "input", _INPUTS_KEY)) or []:
        path = os.path.join(request_dir, str(entry.get("path")))
        actual = content_hash(path) if os.path.isfile(path) else None
        field = f"provenance.input.{_INPUTS_KEY}[{entry.get('path')}]"
        checks.append(hash_check(field, entry.get("content_hash"), actual))
    if checks:
        version = get_path(committed, ("provenance", "input", _PATH_VERSION_KEY))
        checks.append(
            {
                "field": f"provenance.input.{_PATH_VERSION_KEY}",
                "expected": version,
                "actual": _PATH_VERSION,
                "match": version == _PATH_VERSION,
            }
        )
        expected = get_path(committed, ("provenance", "input", _ROOTS_KEY))
        actual_roots = _root_manifest(_root_files(sides), request_dir)
        checks.append(
            {
                "field": f"provenance.input.{_ROOTS_KEY}",
                "expected": expected,
                "actual": actual_roots,
                "match": expected == actual_roots,
            }
        )
    return checks
