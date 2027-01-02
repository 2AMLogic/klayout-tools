"""Stage Yosys runs for ABC timing capture and the generic ABC timeout."""

from __future__ import annotations

import subprocess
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


def write_mapping(
    script_path: str,
    frontend: list[str],
    tail: list[str],
    top: str,
    fast: FastMode,
    timeout_s: float | None,
    *,
    repo_root: str | None,
    pdk_root: str | None,
    split_frontend: bool = False,
    run_frontend: list[str] | None = None,
    run_tail: list[str] | None = None,
    encfile_path: str | None = None,
    state: StateOptions = DEFAULT_STATE,
) -> MappingScripts:
    """Write the mapping scripts. ``encfile_path`` (issue #10176) is the
    absolute FSM encoding map path ``synth -encfile`` writes; it takes the
    same path form as every other embedded output path (repo-relative in the
    commit form, absolute in the runnable one). ``state.preserve_state``
    requests no map and removes any already at that path (issue #12093)."""
    from .synthesize_script import _publish_script, _script_path_text

    if state.preserve_state and encfile_path is not None:
        try:
            Path(encfile_path).unlink(missing_ok=True)
        except OSError as exc:
            raise SynthesizeError(
                f"could not remove stale FSM encoding map '{encfile_path}': {exc}"
            ) from exc
        encfile_path = None

    def encfile(repo: str | None) -> str | None:
        return (
            _script_path_text(encfile_path, repo_root=repo)
            if encfile_path is not None
            else None
        )

    script = Path(script_path)

    def path_text(path: Path, repo: str | None) -> str:
        return _script_path_text(str(path), repo_root=repo)

    if timeout_s is None:
        # The fast WASI path needs two working directories. Checkpoint just
        # after elaboration, before synth expands the design into gates.
        pre_script = None
        if split_frontend:
            checkpoint = script.parent / f"{top}_frontend.il"
            relative = path_text(checkpoint, repo_root)
            pre_script = _publish_script(
                str(script.with_suffix(".frontend.ys")),
                [*frontend, f"write_rtlil {relative}"],
                pdk_root,
            )
            frontend = [f"read_rtlil {relative}"]
            run_frontend = (
                [f"read_rtlil {path_text(checkpoint, None)}"]
                if run_frontend is not None
                else None
            )
        synth = synth_lines(top, fast, encfile(repo_root), **asdict(state))
        run_lines = None
        if run_frontend is not None:
            run_synth = synth_lines(top, fast, encfile(None), **asdict(state))
            run_lines = run_frontend + run_synth + (run_tail or [])
        tail_script = _publish_script(
            script_path,
            frontend + synth + tail,
            pdk_root,
            run_lines=run_lines,
        )
        return SplitMapping(pre_script, tail_script) if pre_script else tail_script

    netlist = script.parent / f"{top}_pre_abc.v"
    stats = script.parent / f"{top}_pre_abc.json"

    def script_lines(
        active_frontend: list[str], active_tail: list[str], repo: str | None
    ):
        before = path_text(netlist.with_suffix(".il"), repo)
        after = path_text(script.parent / f"{top}_post_abc.il", repo)
        enc = (
            ""
            if encfile_path is None
            else f" -encfile {path_text(Path(encfile_path), repo)}"
        )
        pre = [
            *active_frontend,
            f"synth -noabc -top {top}{state.synth_flags}{enc}",
            f"write_rtlil {before}",
            # The checkpoint netlist and its counts name real cell types.
            *state.restore_lines(),
            f"write_verilog -noattr {path_text(netlist, repo)}",
            f"tee -q -o {path_text(stats, repo)} stat -json -top {top}",
        ]
        generic = [f"read_rtlil {before}", generic_abc(fast), f"write_rtlil {after}"]
        return pre, generic, [f"read_rtlil {after}", "opt -fast", *active_tail]

    commit_pre, commit_generic, commit_tail = script_lines(frontend, tail, repo_root)
    run_triple = None
    if run_frontend is not None and repo_root is not None:
        run_triple = script_lines(run_frontend or [], run_tail or [], None)
    pre_script = _publish_script(
        str(script.with_suffix(".pre_abc.ys")),
        commit_pre,
        pdk_root,
        run_lines=run_triple[0] if run_triple else None,
    )
    generic_script = _publish_script(
        str(script.with_suffix(".generic_abc.ys")),
        commit_generic,
        pdk_root,
        run_lines=run_triple[1] if run_triple else None,
    )
    tail_script = _publish_script(
        script_path,
        commit_tail,
        pdk_root,
        run_lines=run_triple[2] if run_triple else None,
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
