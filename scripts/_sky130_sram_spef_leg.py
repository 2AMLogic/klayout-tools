"""One leg of the sky130 SRAM `post_route_spef` live benchmark, inside a wheel's
venv (#9372).

Companion of ``scripts/sky130_sram_spef_live_bench.py``. The driver installs
each wheel into its own venv and runs this module with that venv's
interpreter: it runs the real ``klt place-and-route`` **in process** and keeps
what the command does not report -- the stage timings of the
``post_route_spef`` pass's own ``run_extract`` call.

That call is not re-issued here and its arguments are not mirrored: the pass
makes it, and :func:`narrated_extraction` wraps ``run_extract`` for the
duration of the run to set ``progress=True`` -- the instrument the issue's own
baseline used, which adds the per-stage ``timing`` object and the stderr
narration -- and to keep that object and the parasitics report when the pass
drops them. Nothing else about the call changes.

Writes ``<output-dir>/leg.json`` (the exit code, the wall time, the captured
extraction and the response's own fields) and ``<output-dir>/response.json``
(the response envelope) or ``error.json``; the caller hashes and ships them.
"""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import re
import sys
import time
import traceback
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from _sky130_sram_spef_checks import json_envelope, write_json

#: Response fields the leg keeps whole: what the flow did and what the
#: `post_route_spef` pass concluded.
RESPONSE_FIELDS = (
    "status",
    "stage_reached",
    "resume",
    "hdl_toplevel",
    "def_path",
    "gds_path",
    "gds_dbu_um",
    "verilog_path",
    "engine_version",
    "spef_sta",
    "def_net_names",
    "timing_repair",
    "corners",
    "worst_setup_slack_ns",
    "worst_hold_slack_ns",
    "route_drc_violation_count",
    "antenna_violation_count",
)
#: Report fields of the pass's extraction that say what it extracted.
REPORT_FIELDS = ("status", "device_count", "net_count", "abstracted_cells")
#: ``run_extract`` keyword arguments kept in the record, with a set, mapping
#: or sequence reduced to its size and a path to its shipped-relative name.
CALL_FIELDS = (
    "top",
    "parasitics",
    "spef_output",
    "def_net_names",
    "declared_pins",
    "def_net_connections",
    "abstract_cell_patterns",
    "abstract_cell_lef_paths",
    "pdk_variant",
    "pdk_root",
)

_ERROR_ENVELOPE_RE = re.compile(r"(?ms)^\{\n.*?^\}$")


class _Tee(io.TextIOBase):
    """``sys.stderr`` as the CLI sees it: the real stream, and a copy."""

    def __init__(self, stream: Any) -> None:
        self._stream = stream
        self.buffer = io.StringIO()

    def write(self, text: str) -> int:
        self.buffer.write(text)
        return self._stream.write(text)

    def flush(self) -> None:
        self._stream.flush()

    def isatty(self) -> bool:
        return False


def _call_value(value: Any) -> Any:
    if isinstance(value, (set, frozenset, dict)) or (
        isinstance(value, (list, tuple)) and len(value) > 4
    ):
        return {"count": len(value), "first": sorted(map(str, value))[:3]}
    if isinstance(value, (list, tuple)):
        return list(value)
    return value


def _keep_call(kwargs: dict[str, Any]) -> dict[str, Any]:
    kept: dict[str, Any] = {"progress": True}
    for name in CALL_FIELDS:
        if name in kwargs and kwargs[name] is not None:
            kept[name] = _call_value(kwargs[name])
    return kept


@contextlib.contextmanager
def narrated_extraction(captured: dict[str, Any]) -> Any:
    """Wrap ``klayout_tools.extract.run_extract`` so the next call made
    through it -- the ``post_route_spef`` pass's, which imports the name when
    it runs -- narrates its stages and leaves its ``timing``, its parasitics
    report and its call in ``captured``. The wrapper is removed afterwards,
    and an exception propagates unchanged after being noted."""
    import klayout_tools.extract as extract_module

    real = extract_module.run_extract

    def narrated(path: str, deck_name: str, *args: Any, **kwargs: Any) -> Any:
        kwargs["progress"] = True
        captured["call"] = _keep_call(kwargs)
        started = time.monotonic()
        try:
            report = real(path, deck_name, *args, **kwargs)
        except BaseException as exc:
            captured["error"] = f"{type(exc).__name__}: {exc}"
            raise
        captured["wall_s"] = round(time.monotonic() - started, 3)
        captured["timing"] = report.get("timing")
        captured["report"] = {name: report.get(name) for name in REPORT_FIELDS}
        captured["parasitics"] = report.get("parasitics")
        return report

    extract_module.run_extract = narrated
    try:
        yield captured
    finally:
        extract_module.run_extract = real


def _identity(cli_main: Any) -> dict[str, Any]:
    """``klt version --format json`` from the interpreter that runs the leg."""
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        cli_main(["version", "--format", "json"])
    payload = json_envelope(out.getvalue())
    return {
        name: payload.get(name)
        for name in (
            "version",
            "git_commit",
            "git_tag",
            "dirty",
            "is_release",
            "klayout_version",
            "klayout_version_expected",
        )
    }


def run_leg(request: Path, output_dir: Path, *, resume: bool) -> dict[str, Any]:
    """``klt place-and-route <request> --backend local [--resume]`` in this
    interpreter, under :func:`narrated_extraction`. Returns what happened; the
    same document is ``leg.json``."""
    from klayout_tools.cli import main as cli_main

    output_dir.mkdir(parents=True, exist_ok=True)
    argv = [
        "place-and-route",
        str(request),
        "--pdk",
        "sky130A",
        "--backend",
        "local",
        "--format",
        "json",
        *(["--resume"] if resume else []),
    ]
    captured: dict[str, Any] = {}
    stdout, stderr = io.StringIO(), _Tee(sys.stderr)
    started = time.monotonic()
    code: Any = None
    try:
        with (
            contextlib.redirect_stdout(stdout),
            contextlib.redirect_stderr(stderr),
            narrated_extraction(captured),
        ):
            code = cli_main(argv)
    except SystemExit as exc:
        code = exc.code if isinstance(exc.code, int) else 1
    except BaseException as exc:  # the record must say what stopped the leg
        code = 1
        captured["error"] = f"{type(exc).__name__}: {exc}"
        captured["error_traceback_tail"] = traceback.format_exc()[-4000:]
    wall_s = round(time.monotonic() - started, 3)

    response = json_envelope(stdout.getvalue())
    write_json(output_dir / "response.json", response)
    err_text = stderr.buffer.getvalue()
    envelopes = _ERROR_ENVELOPE_RE.findall(err_text)
    error = json_envelope(envelopes[-1]) if envelopes else {}
    if error:
        write_json(output_dir / "error.json", error)
    extraction = {
        key: captured.get(key)
        for key in (
            "call",
            "wall_s",
            "timing",
            "report",
            "error",
            "error_traceback_tail",
        )
    }
    parasitics = captured.get("parasitics")
    if parasitics is not None:
        write_json(output_dir / "parasitics.json", parasitics)
    return {
        "exit_code": code,
        "argv": argv,
        "wall_s": wall_s,
        "klt": _identity(cli_main),
        "response": {name: response.get(name) for name in RESPONSE_FIELDS},
        "warning_count": len(response.get("warnings") or []),
        "error": (error or {}).get("error"),
        "stderr_tail": err_text[-4000:],
        "extraction": extraction,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args(argv)
    leg = run_leg(args.request.resolve(), args.output_dir.resolve(), resume=args.resume)
    write_json(args.output_dir / "leg.json", leg)
    print(json.dumps({"exit_code": leg["exit_code"], "wall_s": leg["wall_s"]}))
    return 0 if leg["exit_code"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
