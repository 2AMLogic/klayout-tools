"""The transcribed case tables and the LibreLane-config readers behind
``tests/test_librelane_step_layouts.py`` (issue #8208).

Split out of that module for the per-file size ratchet. Everything here is
either *data* -- what each upstream ``handler.py`` asserts for a case of
``librelane-step-unit-tests``, transcribed at the pin, never imported or
executed -- or a reader that resolves a case's own ``config.json`` the way
LibreLane's step does. The results tables, the pin SHA and the links to the
filed disagreements are in ``docs/design/librelane-step-layouts.md``.

A row names its verdict class -- ``clean``, ``violations`` or ``bad_input`` --
never a count: Magic reads a DEF against abstract LEFs while ``klt`` merges
standard-cell GDS geometry, and the curated deck is a different rule set from
the PDK-native one, so counts legitimately differ where the class agrees.
"""

from __future__ import annotations

import json
import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from helpers.librelane_corpus import corpus_root
from klayout_tools import pdk as pdk_module
from klayout_tools.cli import main
from klayout_tools.drc import DrcError
from klayout_tools.drc_klayout_app import _resolve_klayout_executable
from klayout_tools.lvs_base import LvsError
from klayout_tools.lvs_netgen import _resolve_netgen_binary

#: The corpus every row reads; its pin is attested per row from the cache.
CORPUS = "step-unit-tests"

#: Every case in the corpus targets sky130A.
VARIANT = "sky130A"

#: How a LibreLane config value names a file of the PDK.
PDK_DIR = "pdk_dir::"

#: Paths of the variant, relative to it: the native deck LibreLane's
#: ``KLayout.DRC`` step runs, and the standard-cell views the DEF→GDS merge
#: reads -- the two cell LEFs and the GDS view as files, the rest as the
#: directories a stand-in install can link wholesale.
NATIVE_DECK = "libs.tech/klayout/drc/sky130A_mr.drc"
CELL_LIB = "libs.ref/sky130_fd_sc_hd"
CELL_LEF = f"{CELL_LIB}/lef/sky130_fd_sc_hd.lef"
EF_CELL_LEF = f"{CELL_LIB}/lef/sky130_ef_sc_hd.lef"
CELL_GDS = f"{CELL_LIB}/gds/sky130_fd_sc_hd.gds"
CELL_DIRS = (f"{CELL_LIB}/techlef", f"{CELL_LIB}/gds", f"{CELL_LIB}/lib")

#: The case whose ``config.json`` names that deck and the ``-rd`` switches.
#: The ``magic.drc`` cases configure Magic's step, not KLayout's, so klt's
#: native column there reuses this deck: the one LibreLane runs on the PDK.
DECK_DONOR = ("klayout.drc", "001-drc_clean")

STREAM_UNKNOWN = "Stream has unknown format"
NO_PIN_ORDER = "no resolvable pin order"
SIMULATION_FORM = "simulation (subcircuit-call) form"

#: ``klt drc``'s exit code per verdict class. Exit ``4`` is a zero-finding run
#: whose rule coverage is unproven (``coverage_unknown``), never a clean one.
VERDICT_EXIT = {"clean": 0, "violations": 3}

NO_KLAYOUT = "klayout binary is not installed on this machine"
NO_NETGEN = "netgen is not installed on this machine"
#: The label difference of every valid XOR case: three label layers
#: (68/5, 70/5, 72/5) hold labels only the Magic stream carries.
XOR_LABEL_LAYERS_DIFFERING = 3


def klayout_binary() -> str | None:
    """The standalone KLayout executable ``klt drc --engine klayout`` will run:
    the engine's own resolution (``$KLT_KLAYOUT_BINARY``, else ``klayout`` on
    ``PATH``). ``None`` when none is runnable -- including a named override
    that is not, where the engine errors rather than falling back."""
    try:
        executable, _ = _resolve_klayout_executable(None)
    except DrcError:
        return None
    return shutil.which(executable)


def netgen_binary() -> str | None:
    """The Netgen executable ``klt lvs --engine netgen`` will launch: the
    engine's own resolution (``$KLT_NETGEN_BINARY``, then ``netgen``, then
    Debian/Ubuntu's ``netgen-lvs``). ``None`` when none resolves."""
    try:
        return _resolve_netgen_binary({}, os.getcwd())
    except LvsError:
        return None


@dataclass(frozen=True)
class KltRun:
    """One ``klt <verb> ... --format json`` invocation: its exit code, the
    parsed stdout payload (``None`` when stdout was empty) and its stderr."""

    code: int
    payload: dict | None
    stderr: str


def klt(capsys, *argv: str) -> KltRun:
    """Run one ``klt`` invocation in-process with ``--format json`` and
    capture its streams."""
    code = main([*argv, "--format", "json"])
    captured = capsys.readouterr()
    payload = json.loads(captured.out) if captured.out.strip() else None
    return KltRun(code, payload, captured.err)


def error_envelope(run: KltRun, command: str) -> dict:
    """Assert ``run`` is the contract error envelope (``docs/json-contract.md``
    → "Error shape"): exit ``1``, nothing on stdout and one JSON ``error``
    object at the end of stderr -- never a traceback. Progress lines may come
    ahead of it, so it is read as the trailing object that starts at column 0.
    Returns the ``error`` object."""
    assert run.code == 1, run
    assert run.payload is None, run.payload
    assert "Traceback" not in run.stderr
    # With no such object the slice is the whole stream, which fails to parse.
    start = 0 if run.stderr.startswith("{") else run.stderr.rfind("\n{") + 1
    envelope = json.loads(run.stderr[start:])
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == command
    assert envelope["error"]["message"]
    return envelope["error"]


def case_dir(step: str, name: str) -> Path:
    """A case's directory in the fetched corpus (which refuses a stale cache)."""
    return corpus_root(CORPUS) / "by_id" / step / name


def config_of(step: str, name: str) -> dict:
    return json.loads(
        (case_dir(step, name) / "config.json").read_text(encoding="utf-8")
    )


def state_of(step: str, name: str) -> dict:
    return json.loads(
        (case_dir(step, name) / "state_in.json").read_text(encoding="utf-8")
    )


@dataclass(frozen=True)
class Install:
    """A resolved sky130A install: its search root (``--pdk-root``), the
    variant directory under it, and the open_pdks version it reports."""

    root: Path
    variant_dir: Path
    version: str | None

    def path(self, relative: str) -> Path:
        return self.variant_dir / relative


def install(*relative: str) -> Install:
    """The sky130A install a row needs, or a skip naming the first of
    ``relative`` (each against the variant directory) that it does not ship."""
    try:
        info = pdk_module.find_pdk(variant=VARIANT)
    except pdk_module.PdkNotFoundError:
        pytest.skip(f"no {VARIANT} install resolves on this machine")
    root = Path(info["root"])
    for rel in relative:
        if not (root / VARIANT / rel).exists():
            pytest.skip(f"the {VARIANT} install at {root} does not ship {rel}")
    return Install(root, root / VARIANT, info.get("version"))


def resolve(entry: str, step: str, name: str, variant: Install | None) -> Path:
    """One path from a case's ``config.json``: ``pdk_dir::<relative>`` names a
    file of the variant (which needs the install), anything else a file of
    the case directory."""
    if entry.startswith(PDK_DIR):
        return (variant or install()).path(entry[len(PDK_DIR) :])
    return case_dir(step, name) / entry


def native_args(variant: Install, top: str) -> tuple[list[str], dict[str, str]]:
    """``klt drc --engine klayout`` arguments for the deck and ``-rd`` switches
    ``DECK_DONOR``'s ``config.json`` gives LibreLane's ``KLayout.DRC`` step,
    with the PDK pinned by ``--pdk``/``--pdk-root`` so ``provenance.pdk`` is
    recorded. Booleans render as LibreLane's ``run_sky130`` renders them.
    Returns the argv and the ``deck_vars`` the category listing must use."""
    step, name = DECK_DONOR
    config = config_of(step, name)
    deck = resolve(config["KLAYOUT_DRC_RUNSET"], step, name, variant)
    if not deck.is_file():
        pytest.skip(
            f"the {VARIANT} install at {variant.root} does not ship {deck.name}"
        )
    deck_vars = {
        key: str(value).lower() for key, value in config["KLAYOUT_DRC_OPTIONS"].items()
    }
    args = [
        "--engine",
        "klayout",
        "--pdk",
        VARIANT,
        "--pdk-root",
        str(variant.root),
        "--deck-file",
        str(deck),
        "--top",
        top,
    ]
    for key, value in deck_vars.items():
        args += ["--deck-var", f"{key}={value}"]
    return args, deck_vars


@dataclass(frozen=True)
class KlayoutDrcRow:
    """One ``klayout.drc`` case: the handler's assertion, transcribed at the
    pin, the verdict class it implies, and -- for the zero-count case -- the
    known-bad GDS the same deck must flag beside it."""

    case: str
    upstream: str
    verdict: str
    coverage_proof: bool = False
    negative_control: str | None = None


KLAYOUT_DRC = [
    KlayoutDrcRow(
        "001-drc_clean", "assert drc_count > 0 ('Expected DRC: > 0')", "violations"
    ),
    KlayoutDrcRow(
        "002-drc_vios",
        "assert drc_count == 0 ('Expected DRC: 0')",
        "clean",
        coverage_proof=True,
        negative_control="001-drc_clean/inverter.gds",
    ),
    KlayoutDrcRow(
        "003-drc_bad_gds",
        "StepError raised and 'Stream has unknown format' in the log",
        "bad_input",
    ),
]


@dataclass(frozen=True)
class XorRow:
    """One ``klayout.xor`` case: the handler's assertion (or its absence) and
    the polygon-difference count LibreLane's ``design__xor_difference__count``
    reports -- from the handler where it asserts one, else from the operator's
    run of the pinned upstream script. ``None`` marks a malformed input."""

    case: str
    upstream: str
    expected: int | None
    #: ``klt diff``'s nonzero ``xor_polygon_count`` per ``(layer, datatype)``,
    #: whole stream and ignore list included, measured on the pinned inputs.
    layers: dict[tuple[int, int], int] = field(default_factory=dict)


KLAYOUT_XOR = [
    XorRow("001-success", "no handler.py: the default one, the step must finish", 0),
    XorRow(
        "002-failure", "assert design__xor_difference__count == 1", 1, {(69, 20): 1}
    ),
    XorRow(
        "003-ignored_layer",
        "assert design__xor_difference__count == 0",
        0,
        {(69, 20): 1},
    ),
    XorRow(
        "004-bad_gds",
        "StepError raised and 'Stream has unknown format' in the log",
        None,
    ),
    XorRow(
        "005-multithread",
        "asserts the peak thread count only; no geometry assertion",
        0,
    ),
    XorRow("006-tilesize", "greps the log for the tile size; no geometry assertion", 0),
]


@dataclass(frozen=True)
class MagicDrcRow:
    """One ``magic.drc`` case and its handler's assertion, transcribed at the
    pin, as a verdict class. Magic's own count is in the results document."""

    case: str
    upstream: str
    verdict: str


_MAGIC_BAD_INPUT = (
    "StepError: 'Encountered one or more fatal errors while running Magic'"
)
MAGIC_DRC = [
    MagicDrcRow("001-drc-gds", "assert drc_count > 0", "violations"),
    MagicDrcRow("002-drc-def", "assert drc_count > 0", "violations"),
    MagicDrcRow("003-no-drc", "assert drc_count == 0", "clean"),
    MagicDrcRow("005-bad-def", _MAGIC_BAD_INPUT, "bad_input"),
    MagicDrcRow("006-bad-gds", _MAGIC_BAD_INPUT, "bad_input"),
    MagicDrcRow("007-bad-lef", _MAGIC_BAD_INPUT, "bad_input"),
    MagicDrcRow(
        "ignored-004-no-drc-def", "assert drc_count == 0; ignored upstream", "clean"
    ),
]
MAGIC_VALID = [row for row in MAGIC_DRC if row.verdict != "bad_input"]
#: Valid-input rows that are listed, run and recorded but whose class is not
#: asserted. Upstream skips ``ignored-004`` because Magic's own count (7) does
#: not match its handler's ``== 0``, so that handler is no oracle; the row
#: asserts only that klt's two engines agree with each other.
MAGIC_UNASSERTED = frozenset({"ignored-004-no-drc-def"})
#: The malformed-input rows (``005-bad-def``'s stray statement terminator was
#: #8289, fixed by #8296).
MAGIC_BAD = [row for row in MAGIC_DRC if row.verdict == "bad_input"]


def merge_def(capsys, tmp_path: Path, case_name: str, variant: Install) -> KltRun:
    """``klt place-and-route --from-def`` on the case's DEF, which is how a
    ``MAGIC_DRC_USE_GDS=false`` case reaches klt: Magic reads the DEF against
    the cell LEFs, klt merges it with the cell GDS. The stream lands under
    ``tmp_path``."""
    config = config_of("magic.drc", case_name)
    request = tmp_path / "merge-request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.place_and_route.request/1",
                "hdl_toplevel": config["DESIGN_NAME"],
                "pdk": {"cell_library": config["STD_CELL_LIBRARY"]},
                "outputs": {"dir": str(tmp_path / "merged")},
            }
        ),
        encoding="utf-8",
    )
    return klt(
        capsys,
        "place-and-route",
        str(request),
        "--from-def",
        str(case_dir("magic.drc", case_name) / "inverter.def"),
        "--pdk",
        VARIANT,
        "--pdk-root",
        str(variant.root),
    )


def magic_layout(
    capsys, tmp_path: Path, row: MagicDrcRow, record_property
) -> tuple[Path, Install | None]:
    """The stream a ``magic.drc`` case hands klt -- its GDS, or its DEF merged
    first -- and the install that produced it (``None`` for a GDS case)."""
    if config_of("magic.drc", row.case)["MAGIC_DRC_USE_GDS"]:
        return case_dir("magic.drc", row.case) / "inverter.gds", None
    variant = install(CELL_LEF, CELL_GDS)
    merged = merge_def(capsys, tmp_path, row.case, variant)
    assert (merged.code, merged.payload["status"]) == (0, "ok"), merged
    inputs = merged.payload["from_def"]
    record_property(
        "klt_from_def",
        json.dumps({key: inputs[key] for key in ("tech_lef", "cell_lef", "cell_gds")}),
    )
    return Path(merged.payload["gds_path"]), variant


def shadow_install(tmp_path: Path, variant: Install, bad_lef: Path) -> Install:
    """A stand-in for the resolved install, under ``tmp_path``, whose cell LEF
    is ``bad_lef`` -- the ``CELL_LEFS`` entry the case names in its own
    directory -- and everything else the merge reads a symlink to the real
    variant. Neither the cache nor the install is touched."""
    root = tmp_path / "shadow-install"
    shadow = root / VARIANT
    (shadow / CELL_LIB / "lef").mkdir(parents=True)
    (shadow / "libs.tech").symlink_to(variant.path("libs.tech"))
    for directory in CELL_DIRS:
        (shadow / directory).symlink_to(variant.path(directory))
    (shadow / EF_CELL_LEF).symlink_to(variant.path(EF_CELL_LEF))
    (shadow / CELL_LEF).write_bytes(bad_lef.read_bytes())
    return Install(root, shadow, variant.version)


@dataclass(frozen=True)
class LvsOutcome:
    """What ``klt lvs`` reports for a compared case on one engine: the exit
    code, the report ``status``, the ``error_count`` and the per-category
    ``category_error_counts``. A klt measurement, not Netgen's own count."""

    exit_code: int
    status: str
    errors: int
    categories: dict[str, int]


@dataclass(frozen=True)
class LvsRow:
    """One ``netgen.lvs`` case: the handler's assertion at the pin, the error
    count the operator's native Netgen replay gave, and what klt does with it.

    ``probes`` are the inputs klt still refuses before any compare -- each the
    reference Verilog files to feed and the diagnostic substrings the error
    envelope must carry. ``compared`` is the per-engine outcome of a case klt
    now compares; the native replay count in ``netgen_replay`` is a separate
    measurement and is never asserted against klt's counts."""

    case: str
    upstream: str
    netgen_replay: str
    probes: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = ()
    compared: dict[str, LvsOutcome] = field(default_factory=dict)


#: ``spm.pnl.v`` still instantiates the zero-port ``test_cell test_instance();``
#: (#8298 made klt accept that); the two engines then disagree about *why* the
#: design does not match, so each engine's outcome is pinned on its own.
SPM_COMPARED = {
    "klayout": LvsOutcome(3, "mismatch", 2, {"topology": 2}),
    "netgen": LvsOutcome(3, "mismatch", 1, {"net.unmatched": 1}),
}


NETGEN_LVS = [
    LvsRow(
        "001-success-top-level-pins",
        "assert design__lvs_error__count == 0",
        "0 errors",
        (
            (("aes_core.pnl.v",), ("aes_decipher_block", NO_PIN_ORDER)),
            (
                ("aes_core.pnl.v", "aes_decipher_block.pnl.v"),
                (SIMULATION_FORM, "sky130_fd_pr__nfet_01v8"),
            ),
        ),
    ),
    LvsRow(
        "002-success-flatten",
        "no handler.py: the default one, the step must finish "
        "(LVS_FLATTEN_CELLS = ['test_cell'])",
        "step finished, 2 errors",
        compared=SPM_COMPARED,
    ),
    LvsRow(
        "003-fail-no-flatten",
        "assert design__lvs_error__count == 4 (upstream later moved it to 2)",
        "2 errors",
        compared=SPM_COMPARED,
    ),
]
