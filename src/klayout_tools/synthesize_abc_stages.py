"""Stage Yosys runs for ABC timing capture and the generic ABC timeout."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from . import env_provenance
from .synthesize_abc import (
    AbcMapping,
    FastMode,
    generic_abc,
    record_mapping,
    synth_lines,
)
from .synthesize_abc_timing import AbcStatsCapture
from .synthesize_state import DEFAULT_STATE, StateOptions


class SynthesizeError(Exception):
    """A request, engine or artifact error during synthesis."""


@dataclass(frozen=True)
class SplitMapping:
    """Elaborate in the original cwd, then map in ABC's dump directory."""

    frontend: str
    tail: str


@dataclass(frozen=True)
class StagedMapping:
    frontend: str
    generic: str
    tail: str
    netlist: Path
    stats: Path
    timeout_s: float

    def check_checkpoint(self) -> None:
        for path in (self.netlist, self.stats, self.netlist.with_suffix(".il")):
            try:
                if path.is_file() and path.stat().st_size:
                    continue
            except OSError as exc:
                raise SynthesizeError(
                    f"could not inspect pre-ABC checkpoint '{path}': {exc}"
                ) from exc
            raise SynthesizeError(f"missing or empty pre-ABC checkpoint '{path}'")


class AbcTimeout(SynthesizeError):
    """Only the generic ABC invocation exceeded its own wall-clock budget."""

    def __init__(self, stages: StagedMapping, log: str):
        super().__init__(f"generic ABC exceeded {stages.timeout_s:g}s")
        self.stages = stages
        self.log = log

    def report(
        self,
        top: str,
        repo_root: str | None,
        provenance: dict[str, Any],
        mapping: AbcMapping | None,
        *,
        arithmetic: dict[str, Any] | None,
        verify_equivalence: bool,
        restructure_timing: bool,
        order_sensitivity: bool = False,
    ) -> dict[str, Any]:
        from .synthesize import (
            SCHEMA_VERSION,
            _read_produced_netlist,
            _read_stats,
            _summarize_warnings,
            yosys_version,
        )

        stages = self.stages
        _read_produced_netlist(str(stages.netlist))
        stats = _read_stats(str(stages.stats), top)
        counts = stats.get("num_cells_by_type")
        if not isinstance(counts, dict) or (not counts and stats["num_cells"]):
            raise SynthesizeError(f"missing pre-ABC cell counts in '{stages.stats}'")
        partial = {
            "stage": "pre_abc",
            "netlist_path": env_provenance.repo_relative_path(
                str(stages.netlist), repo_root=repo_root
            ),
            "stats_path": env_provenance.repo_relative_path(
                str(stages.stats), repo_root=repo_root
            ),
            "cell_counts": counts,
            "abc_timeout_s": stages.timeout_s,
        }
        skipped = {"status": "not_run", "reason": "abc_timeout"}
        response = {
            "schema_version": SCHEMA_VERSION,
            "engine": "yosys",
            "engine_version": yosys_version(),
            "hdl_toplevel": top,
            "parameters": provenance["parameters"],
            "defines": provenance["defines"],
            "run_id": stages.netlist.parent.name,
            "status": "inconclusive",
            "reason": "abc_timeout",
            "partial": partial,
            "provenance": provenance,
            "warnings": _summarize_warnings(self.log),
            "arithmetic": arithmetic,
            "equivalence": skipped if verify_equivalence else None,
            "restructuring": skipped if restructure_timing else None,
        }
        if "yosys_timeout_s" in provenance:
            response["yosys_timeout_s"] = provenance["yosys_timeout_s"]
        # Issue #10226: the `sensitivity` key exists exactly when the run
        # asked for it, so the inconclusive response says it was not run.
        if order_sensitivity:
            response["sensitivity"] = dict(skipped)
        record_mapping(mapping, response, provenance)
        return response


MappingScripts = str | SplitMapping | StagedMapping


def _requested_encfile(path: str | None, state: StateOptions) -> str | None:
    """The FSM encoding map to ask ``synth`` for. ``state.preserve_state``
    requests none and removes any already at ``path`` (issue #12093)."""
    if path is None or not state.preserve_state:
        return path
    try:
        Path(path).unlink(missing_ok=True)
    except OSError as exc:
        raise SynthesizeError(
            f"could not remove stale FSM encoding map '{path}': {exc}"
        ) from exc
    return None


def write_mapping(
    script_path: str,
    render: Callable[..., tuple[list[str], list[str]]],
    top: str,
    fast: FastMode,
    timeout_s: float | None,
    *,
    repo_root: str | None,
    pdk_root: str | None,
    capture: bool = False,
    encfile_path: str | None = None,
    state: StateOptions = DEFAULT_STATE,
) -> MappingScripts:
    """Write the mapping scripts from ``render(repo_root=...)``'s frontend and
    tail lines.

    Scripts carry unquoted paths, which Yosys splits at whitespace. Keep the
    checkout's own path out of them by naming files relative to the directory
    each script runs in (#12647). Stages before the Liberty pass run from
    ``repo_root``, so they use the commit form. With ``capture`` the script
    holding that pass runs from the run directory and its runnable sibling is
    rendered for that directory. When one captured script does everything it
    also reads the RTL there, and keeps absolute paths.

    ``encfile_path`` (issue #10176) is the absolute FSM encoding map path
    ``synth -encfile`` writes."""
    from .synthesize_script import _publish_script, _script_path_text

    encfile_path = _requested_encfile(encfile_path, state)
    script = Path(script_path)
    run_dir = str(script.parent)

    def local(name: str, root: str | None) -> str:
        return _script_path_text(os.path.join(run_dir, name), repo_root=root)

    def encfile(root: str | None) -> str | None:
        if encfile_path is None:
            return None
        return _script_path_text(encfile_path, repo_root=root)

    def synth(root: str | None) -> list[str]:
        return synth_lines(top, fast, encfile(root), **asdict(state))

    def publish_stage(name: str, lines: list[str]) -> str:
        return _publish_script(str(script.with_suffix(name)), lines, pdk_root)

    def publish_mapping(
        head: Callable[[str | None], list[str]], run_root: str | None = run_dir
    ) -> str:
        def lines(root: str | None) -> list[str]:
            return head(root) + render(repo_root=root)[1]

        # Without a repo the commit form is already absolute.
        needs_run_form = capture and repo_root is not None
        return _publish_script(
            script_path,
            lines(repo_root),
            pdk_root,
            run_lines=lines(run_root) if needs_run_form else None,
        )

    frontend = render(repo_root=repo_root)[0]
    if timeout_s is None:
        if not capture or fast is None:
            return publish_mapping(
                lambda root: render(repo_root=root)[0] + synth(root), run_root=None
            )
        # The fast WASI path needs two working directories. Checkpoint just
        # after elaboration, before synth expands the design into gates.
        checkpoint = f"{top}_frontend.il"
        return SplitMapping(
            publish_stage(
                ".frontend.ys",
                [*frontend, f"write_rtlil {local(checkpoint, repo_root)}"],
            ),
            publish_mapping(
                lambda root: [f"read_rtlil {local(checkpoint, root)}", *synth(root)]
            ),
        )

    netlist = script.parent / f"{top}_pre_abc.v"
    stats = script.parent / f"{top}_pre_abc.json"
    before = local(f"{top}_pre_abc.il", repo_root)
    post_abc = f"{top}_post_abc.il"
    enc = encfile(repo_root)
    enc_flag = "" if enc is None else f" -encfile {enc}"
    pre_script = publish_stage(
        ".pre_abc.ys",
        [
            *frontend,
            f"synth -noabc -top {top}{state.synth_flags}{enc_flag}",
            f"write_rtlil {before}",
            # The checkpoint netlist and its counts name real cell types.
            *state.restore_lines(),
            f"write_verilog -noattr {local(netlist.name, repo_root)}",
            f"tee -q -o {local(stats.name, repo_root)} stat -json -top {top}",
        ],
    )
    generic_script = publish_stage(
        ".generic_abc.ys",
        [
            f"read_rtlil {before}",
            generic_abc(fast),
            f"write_rtlil {local(post_abc, repo_root)}",
        ],
    )
    tail_script = publish_mapping(
        lambda root: [f"read_rtlil {local(post_abc, root)}", "opt -fast"]
    )
    return StagedMapping(
        pre_script, generic_script, tail_script, netlist, stats, timeout_s
    )


def run_mapping(
    scripts: MappingScripts,
    *,
    cwd: str | None = None,
    capture: AbcStatsCapture | None = None,
    abc_log_path: str | None = None,
) -> tuple[str, str]:
    """Return the mapped-output script and the logs from the executed stages.

    Only the script with the Liberty ``abc`` pass needs the capture directory.
    Run a separate frontend in the original cwd so relative RTL inputs like
    ``$readmemh`` resolve the same way as they do without capture.
    """
    from .synthesize import _run_yosys

    mapping_cwd = str(Path(capture.stats_path).parent) if capture else cwd
    if isinstance(scripts, str):
        return scripts, _run_yosys(scripts, cwd=mapping_cwd, abc_log_path=abc_log_path)

    frontend_log = _run_yosys(scripts.frontend, cwd=cwd)
    logs = [frontend_log]
    if isinstance(scripts, StagedMapping):
        logs.append(_run_generic(scripts, cwd, frontend_log))
    logs.append(_run_yosys(scripts.tail, cwd=mapping_cwd, abc_log_path=abc_log_path))
    return scripts.tail, "\n".join(logs)


def _run_generic(scripts: StagedMapping, cwd: str | None, frontend_log: str) -> str:
    from .synthesize import _run_yosys

    scripts.check_checkpoint()
    try:
        return _run_yosys(scripts.generic, timeout_s=scripts.timeout_s, cwd=cwd)
    except SynthesizeError as exc:
        if not isinstance(exc.__cause__, subprocess.TimeoutExpired):
            raise
        output = exc.__cause__.stdout or ""
        if isinstance(output, bytes):
            output = output.decode("utf-8", errors="replace")
        raise AbcTimeout(scripts, frontend_log + "\n" + output) from exc
