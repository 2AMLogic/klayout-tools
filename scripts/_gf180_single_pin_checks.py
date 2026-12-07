"""Pure checks for the gf180mcu single-pin marker live verification (#9202).

Companion of ``scripts/gf180_single_pin_live_verify.py``: everything that
needs no ``klt`` run and no PDK -- the pinned reproducer inputs, the 2 x 2
dbu marker scan, the coarsened-marker check, the DEF single-pin net reader,
the refusal parser, the acceptance verdict and the shipped wheel's venv --
so the driver stays under the per-file size ratchet and the checks are
unit-tested offline in ``tests/test_gf180_single_pin_live_verify.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import zipfile
from pathlib import Path
from typing import Any

SCHEMA = "klt.gf180_single_pin_live_verify/1"
ISSUE = 9202

#: The shape property KLayout's LEF/DEF reader stamps a DEF net's name under
#: (`net_property_name`, default ``1``): the one `klt extract --def-net-names`
#: reads and the marker carries
#: (`klayout_tools.extract_abstract.DEF_NET_NAME_PROPERTY_ID`).
DEF_NET_NAME_PROPERTY_ID = 1
#: Edge length, in source dbu, of the single-pin marker
#: (`place_and_route_single_pin_nets._SINGLE_PIN_NET_MARKER_HALF_DBU == 1`).
MARKER_EDGES_DBU = 2

BLOCK_ID = "ring"
HDL_TOPLEVEL = "trng_top"
PDK_VARIANT = "gf180mcuD"
DECK = "gf180mcu"
ABSTRACT_CELLS = "gf180mcu_fd_sc_mcu9t5v0__*"

GF180_TRNG_REPO = "2AMLogic/gf180-trng"
GF180_TRNG_COMMIT = "ae55fe357ebe56fd953d96caf2a72e157bfbbc3c"
#: How the reproducer's own nightly provisions this PDK (gf180-trng
#: ``.github/workflows/pdk-nightly.yml``): ``ciel``, the maintained
#: successor of volare, enabling the published open_pdks build of one commit
#: (``fossi-foundation/ciel-releases`` tag ``gf180mcu-<commit>``) into
#: ``~/.ciel/<variant>``, a built-in ``klt pdk`` search root. The heavy
#: batch image ships no PDK of its own (2am `repo-script-batch.md`), so the
#: job carries its own the same way. Only the standard-cell library the
#: block uses is enabled; the shared ``common`` tarball (tech LEF, the
#: KLayout layer map) is always fetched, and no step here reads a
#: primitive, IO or SRAM library.
CIEL_VERSION = "2.6.1"
GF180MCU_OPEN_PDKS = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
PDK_LIBRARIES = ("gf180mcu_fd_sc_mcu9t5v0",)
#: The reproducer's inputs by repository path at ``GF180_TRNG_COMMIT``, each
#: cited by the sha256 of its bytes. ``trng_top.synth.v`` is the netlist the
#: committed route consumed (its hash is the committed P&R report's own
#: ``provenance.input.content_hash``); ``trng_top.def`` is that route's DEF,
#: whose six tie-cell output nets are unrouted; ``trng_top.gds`` is the stream
#: gf180-trng#1075 was refused over (git blob ``12011b15…``).
INPUTS = {
    "layout/digital/trng_top.def": (
        "1fcdf262ae772a6d36b615eafd970dd07e77277123ec68659b9aa9c15af3e208"
    ),
    "layout/digital/trng_top.gds": (
        "338a16684ecd4381bb9ea898c9b98e234c4f5c33700b6eac106d80f157b711a6"
    ),
    "design/trng_top/trng_top.synth.v": (
        "9acd58f5cf561df3c60d68d1031e633ebac27cb5807b92b62917c559449e7869"
    ),
}

#: The place-and-route request of the committed reproducer run: gf180-trng's
#: ``layout/digital/build.py`` ``_write_request`` at ``GF180_TRNG_COMMIT``,
#: the same ``request`` its ``reports/place_and_route.json`` echoes. The
#: ``netlist`` and ``outputs`` entries are filled in at run time.
PNR_REQUEST: dict[str, Any] = {
    "schema": "klt.place_and_route.request/1",
    "engine": "openroad",
    "hdl_toplevel": HDL_TOPLEVEL,
    "pdk": {"cell_library": "gf180mcu_fd_sc_mcu9t5v0", "corner": "ss_125C_3v00"},
    "floorplan": {
        "method": "utilization",
        "utilization_pct": 40,
        "aspect_ratio": 1.0,
        "core_margin_um": 10.0,
        "site": "GF018hv5v_green_sc9",
    },
    "io": {"layer_h": "Metal3", "layer_v": "Metal4"},
    "power": {
        "power_net": "vddd",
        "ground_net": "vss",
        "straps": [
            {"layer": "Metal1", "width_um": 0.9, "pitch_um": 5.04, "followpins": True},
            {"layer": "Metal4", "width_um": 4.48, "pitch_um": 44.8, "offset_um": 22.4},
            {"layer": "Metal5", "width_um": 4.48, "pitch_um": 89.6, "offset_um": 44.8},
        ],
    },
    "constraints": {
        "clock_port": "clk",
        "clock_period_ns": 50.0,
        "max_transition_ns": 4.0,
        "max_capacitance_pf": 0.35,
    },
    "seed": 1,
    "target_stage": "route",
}

#: Fields of a `klt place-and-route` response that say what the merge did.
MERGE_FIELDS = (
    "status",
    "stage_reached",
    "gds_dbu_um",
    "def_net_names",
    "layer_map",
    "engine_version",
    "warnings",
)


class InputMismatch(RuntimeError):
    """A shipped input is missing or is not the pinned bytes."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_inputs(inputs_dir: Path, expected: dict[str, str]) -> list[dict[str, Any]]:
    """Every pinned input under ``inputs_dir`` with its size and sha256, in
    pinned order; :class:`InputMismatch` names the first one that is missing
    or is not the pinned bytes, before anything is installed or run."""
    verified = []
    for relative, wanted in expected.items():
        path = inputs_dir / relative
        if not path.is_file():
            raise InputMismatch(f"input missing: {path}")
        got = sha256_file(path)
        if got != wanted:
            raise InputMismatch(
                f"input {relative} is sha256 {got}, not the pinned {wanted}"
            )
        verified.append({"path": relative, "sha256": got, "size": path.stat().st_size})
    return verified


def _net_head(statement: str) -> str:
    """A DEF net statement up to its first net-level ``+`` clause -- the
    part that holds its ``( <instance> <pin> )`` terminals. ``+`` inside the
    parentheses (``+ SYNTHESIZED``) belongs to a terminal and is kept."""
    depth = 0
    for index, char in enumerate(statement):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "+" and depth == 0:
            return statement[:index]
    return statement


def def_single_pin_nets(text: str) -> dict[str, tuple[str, str]]:
    """The unrouted nets of a DEF ``NETS`` section with exactly one instance
    terminal: ``{net name: (instance, pin)}``.

    Mirrors what `klt place-and-route` itself stamps
    (`place_and_route_single_pin_nets.stamp_single_pin_def_net_names` over
    `extract_spef_def.def_net_instance_pins`): a ``PIN`` terminal is a port,
    not an instance pin, and a net the router drew has no marker because
    KLayout's reader already names its wire geometry."""
    section = re.search(r"^NETS\s+\d+\s*;(.*?)^END NETS", text, re.S | re.M)
    if section is None:
        return {}
    nets: dict[str, tuple[str, str]] = {}
    for statement in section.group(1).split(";"):
        statement = statement.strip()
        if not statement.startswith("-"):
            continue
        if re.search(r"\+\s*(?:ROUTED|FIXED|COVER)\b", statement):
            continue
        head = _net_head(statement)
        terminals = [
            (instance, pin)
            for instance, pin in re.findall(r"\(\s*([^()\s]+)\s+([^()\s]+)", head)
            if instance != "PIN"
        ]
        if len(terminals) == 1:
            nets[statement.split()[1]] = terminals[0]
    return nets


def _named_boxes(cell: Any, layout: Any) -> dict[str, set[tuple[Any, ...]]]:
    """``{net name: {(layer, left, bottom, right, top)}}`` over a cell's own
    box shapes carrying the DEF net-name property."""
    boxes: dict[str, set[tuple[Any, ...]]] = {}
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        for shape in cell.shapes(layer_index).each():
            name = shape.property(DEF_NET_NAME_PROPERTY_ID)
            if isinstance(name, str) and name and shape.is_box():
                box = shape.box
                boxes.setdefault(name, set()).add(
                    (
                        f"{info.layer}/{info.datatype}",
                        box.left,
                        box.bottom,
                        box.right,
                        box.top,
                    )
                )
    return boxes


def scan_single_pin_markers(gds_path: Path, top_cell: str) -> dict[str, Any]:
    """The top cell's shapes carrying the DEF net-name property that are
    2 x 2 dbu boxes -- the single-pin markers -- each with its layer, its
    edges in dbu, and whether every edge is an even source-dbu coordinate
    (the property #9197 put on them, which a 2x coarsening needs)."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(gds_path))
    cell = layout.cell(top_cell)
    if cell is None:
        raise RuntimeError(f"{gds_path} has no cell '{top_cell}'")
    named = 0
    markers: list[dict[str, Any]] = []
    for layer_index in layout.layer_indexes():
        info = layout.get_info(layer_index)
        for shape in cell.shapes(layer_index).each():
            name = shape.property(DEF_NET_NAME_PROPERTY_ID)
            if not (isinstance(name, str) and name):
                continue
            named += 1
            if not shape.is_box():
                continue
            box = shape.box
            if box.width() != MARKER_EDGES_DBU or box.height() != MARKER_EDGES_DBU:
                continue
            edges = [box.left, box.bottom, box.right, box.top]
            markers.append(
                {
                    "net": name,
                    "layer": f"{info.layer}/{info.datatype}",
                    "box_dbu": edges,
                    "edges_even": all(edge % 2 == 0 for edge in edges),
                }
            )
    markers.sort(key=lambda marker: (marker["box_dbu"][1], marker["box_dbu"][0]))
    return {
        "dbu_um": layout.dbu,
        "top_cell": cell.name,
        "named_top_cell_shapes": named,
        "markers": markers,
    }


def markers_taken_exactly(
    markers: list[dict[str, Any]], composed_gds: Path, cell_name: str
) -> list[dict[str, Any]]:
    """Whether the composer's 2x coarsening carried each marker: the
    composed stream must hold a 1 x 1 box at the marker's halved edges, on
    the same layer, still carrying the net name. Only an even-edged marker
    halves exactly, so an odd one is reported as not taken."""
    import klayout.db as kdb

    layout = kdb.Layout()
    layout.read(str(composed_gds))
    cell = layout.cell(cell_name)
    boxes = _named_boxes(cell, layout) if cell is not None else {}
    taken = []
    for marker in markers:
        left, bottom, right, top = marker["box_dbu"]
        halved = [left // 2, bottom // 2, right // 2, top // 2]
        taken.append(
            {
                "net": marker["net"],
                "layer": marker["layer"],
                "box_dbu_at_composed_dbu": halved,
                "taken_exactly": marker["edges_even"]
                and (marker["layer"], *halved) in boxes.get(marker["net"], set()),
            }
        )
    return taken


def parse_refusal(message: str | None) -> dict[str, Any]:
    """What a `klt gen-compose` refusal names: the block, the required dbu,
    the offending layer, cell and coordinate, and the verbatim message."""
    if not message:
        return {"refused": False, "message": None}
    block = re.search(r"block '([^']+)': gds '", message)
    dbu = re.search(r"required dbu=([0-9.]+): ", message)
    layer = re.search(r"layer (\d+/\d+) in cell '([^']+)'", message)
    cell_only = re.search(r"in cell '([^']+)'", message)
    coordinate = re.search(r"coordinate \((-?\d+), (-?\d+)\)", message)
    return {
        "refused": True,
        "message": message,
        "block": block.group(1) if block else None,
        "required_dbu_um": float(dbu.group(1)) if dbu else None,
        "layer": layer.group(1) if layer else None,
        "cell": (
            (layer.group(2) if layer else cell_only.group(1))
            if (layer or cell_only)
            else None
        ),
        "coordinate": [int(value) for value in coordinate.groups()]
        if coordinate
        else None,
    }


def is_dbu_refusal(refusal: dict[str, Any]) -> bool:
    """Whether a refusal is the exact-grid dbu refusal over ``BLOCK_ID`` --
    the one gf180-trng#1075 reported -- rather than any other failure."""
    return bool(
        refusal.get("refused")
        and refusal.get("block") == BLOCK_ID
        and refusal.get("required_dbu_um") is not None
    )


def refusal_names_a_marker(
    refusal: dict[str, Any], markers: list[dict[str, Any]]
) -> bool:
    """Whether a refusal's coordinate is a corner of a listed marker on the
    same layer -- the failure #9197 fixed -- rather than of another shape,
    which would be a separate finding to report by layer and coordinate."""
    coordinate = refusal.get("coordinate")
    if coordinate is None:
        return False
    x, y = coordinate
    return any(
        refusal.get("layer") == marker["layer"]
        and x in (marker["box_dbu"][0], marker["box_dbu"][2])
        and y in (marker["box_dbu"][1], marker["box_dbu"][3])
        for marker in markers
    )


def evaluate_leg(leg: dict[str, Any], expected_nets: list[str]) -> dict[str, Any]:
    """The three acceptance boxes of #9202 over one leg's recorded steps."""
    markers = (leg.get("scan") or {}).get("markers", [])
    reported = ((leg.get("merge") or {}).get("payload") or {}).get(
        "def_net_names"
    ) or {}
    compose = leg.get("compose") or {}
    extract = leg.get("extract") or {}
    names = {net.get("name") for net in extract.get("nets", [])}
    even = bool(markers) and all(marker["edges_even"] for marker in markers)
    boxes = {
        "markers_even_edged": {
            "markers_found": len(markers),
            "reported_by_merge": reported.get("single_pin_markers"),
            "unresolved_by_merge": reported.get("unresolved_single_pin_nets"),
            "odd_edged": [marker for marker in markers if not marker["edges_even"]],
            "passed": even and len(markers) == reported.get("single_pin_markers"),
        },
        "compose_accepts": {
            "exit_code": compose.get("exit_code"),
            "refusal": compose.get("refusal"),
            "passed": compose.get("exit_code") == 0,
        },
        "extract_keeps_names": {
            "exit_code": extract.get("exit_code"),
            "net_count": extract.get("net_count"),
            "found": {net: net in names for net in expected_nets},
            "passed": extract.get("exit_code") == 0
            and all(net in names for net in expected_nets),
        },
    }
    boxes["all_passed"] = all(box["passed"] for box in boxes.values())
    return boxes


def compose_request(gds_path: Path, output: Path, cell_name: str) -> dict[str, Any]:
    """The `ring` block of gf180-trng#1075's refused ring-fit request, as the
    ``blocks[].cell`` form klt documents for a cell no `klt gen` verb produced
    (that request wrapped the same stream in a generator report; both feed the
    same dbu reconciliation). Same block id, same ``explicit`` placement
    strategy and same PDK family as the refused request, so the same required
    stream dbu it was refused over; the block sits at the origin because the
    reconciliation does not depend on where it is placed."""
    return {
        "blocks": [
            {
                "id": BLOCK_ID,
                "cell": {"gds_path": str(gds_path), "cell_name": HDL_TOPLEVEL},
            }
        ],
        "placement": {
            "strategy": "explicit",
            "order": [BLOCK_ID],
            "origins_um": {BLOCK_ID: {"x": 0.0, "y": 0.0}},
        },
        "pdk": {"variant": PDK_VARIANT},
        "options": {"cell_name": cell_name, "output": str(output)},
    }


def _rel(path: str | None) -> str | None:
    """A path the tools echoed, relative to the source root when under it, so
    the record names the shipped inputs and outputs, not the instance."""
    if not path:
        return path
    try:
        return str(Path(path).resolve().relative_to(Path.cwd().resolve()))
    except ValueError:
        return path


def _json(text: str) -> dict[str, Any]:
    try:
        value = json.loads(text)
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def _scrub(text: str | None) -> str | None:
    """Drop the source-root prefix ``klt``'s own messages echo (a rescale
    warning names the block's absolute ``gds_path``), so a committed record
    names files by the paths they were shipped under. Applied to what the
    record keeps, never to a path a later step still opens."""
    if text is None:
        return None
    return text.replace(str(Path.cwd().resolve()) + os.sep, "")


def _portable(value: Any) -> Any:
    """``_scrub`` over every string in a parsed ``klt`` payload or envelope."""
    if isinstance(value, dict):
        return {key: _portable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_portable(item) for item in value]
    return _scrub(value) if isinstance(value, str) else value


def write_json(path: Path, payload: Any) -> None:
    """A request document or the record, sorted so two runs diff cleanly."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n")


def wheel_expected_klayout(wheel: Path) -> str | None:
    """``KLAYOUT_VERSION_EXPECTED`` from the wheel's generated
    ``_build_info.py`` -- the KLayout the commit's ``uv.lock`` pins, so the
    job installs the engine the build was validated against."""
    with zipfile.ZipFile(wheel) as archive:
        text = archive.read("klayout_tools/_build_info.py").decode()
    match = re.search(r"KLAYOUT_VERSION_EXPECTED = ['\"]([^'\"]+)['\"]", text)
    return match.group(1) if match else None


def check_klt_identity(record: dict[str, Any]) -> None:
    """The running ``klt`` must be the commit the job was submitted for, so
    the image's own baked ``klt`` is never the one verified."""
    commit = (record["klt"].get("version") or {}).get("git_commit")
    submitted = record["job"]["rs_commit"]
    if submitted and commit != submitted:
        raise RuntimeError(
            f"running klt is built from {commit}, not the submitted commit {submitted}"
        )
