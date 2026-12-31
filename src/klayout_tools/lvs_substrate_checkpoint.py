"""Evidence retained by the flat substrate-pin check of an inline LVS.

The flat extractor sees every NMOS, irrespective of the pins and expected
rails to be graded later. Repeated placements often have identical bulk nets
and cell-name paths. Keep one counted row per such pair.
"""

from __future__ import annotations

import json
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._digest import canonical_json_sha256, sha256_file_required
from ._provenance import klayout_version, klt_version
from .decks import deck_content_hash
from .decks.user_deck import registered_deck
from .lvs_base import LvsError
from .lvs_portable import lvs_artifacts_dir
from .lvs_power_pins import _EXCLUDED_SUBSTRATE_NO_NMOS_REASON


@dataclass(frozen=True)
class NmosBody:
    """Bodies sharing a bulk-net spelling and an outermost-first GDS cell path.

    A disconnected body has ``net=None``. An empty path attributes the body to
    no placed cell. A fresh device contributes one, a census row its full count.
    """

    net: str | None
    cells: tuple[str, ...] = ()
    count: int = 1


@dataclass(frozen=True)
class FlatNmosBulk:
    """Census of attributable and unattributed bodies, or why none was available."""

    devices: tuple[NmosBody, ...] = ()
    substrate_net: str = "vsubs"
    reason: str | None = None

    @classmethod
    def completed(
        cls, devices: tuple[NmosBody, ...], substrate_net: str
    ) -> FlatNmosBulk:
        return cls(
            devices,
            substrate_net,
            None if devices else _EXCLUDED_SUBSTRATE_NO_NMOS_REASON,
        )


def census_path(
    request_dir: str, layout_file: str, deck_name: str, extract_options: dict[str, Any]
) -> Path | None:
    """Key the census by the same resolved arguments passed to the flat extractor."""
    user_deck = registered_deck(deck_name)
    deck_hash = user_deck.sha256 if user_deck else deck_content_hash(deck_name)
    engine_version = klayout_version()
    if deck_hash is None or engine_version is None:
        return None
    identity = {
        "kind": "klt.lvs.substrate-bulk/1",
        "layout_sha256": sha256_file_required(layout_file),
        "deck": deck_name,
        "deck_hash": deck_hash,
        "klt_version": klt_version(),
        "klayout_version": engine_version,
        "options": {
            name: sorted(value) if isinstance(value, frozenset) else value
            for name, value in extract_options.items()
        },
    }
    return (
        Path(lvs_artifacts_dir(request_dir))
        / f"substrate-bulk-{canonical_json_sha256(identity)}.json"
    )


def read_census(path: Path) -> FlatNmosBulk | None:
    """Accept a complete record for this input key, including a zero-device census."""
    try:
        record = json.loads(path.read_bytes())
        data = record["census"]
        if record["sha256"] != canonical_json_sha256([path.name, data]):
            return None
        substrate_net, rows = data["substrate_net"], data["devices"]
        if not isinstance(substrate_net, str) or not isinstance(rows, list):
            return None
        devices = []
        for net, cells, count in rows:
            if (
                (net is not None and not isinstance(net, str))
                or not isinstance(cells, list)
                or not all(isinstance(cell, str) for cell in cells)
                or type(count) is not int
                or count < 1
            ):
                return None
            devices.append(NmosBody(net, tuple(cells), count))
        return FlatNmosBulk.completed(tuple(devices), substrate_net)
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        return None


def write_census(path: Path, bulk: FlatNmosBulk) -> None:
    """Publish after extraction completes. Readers see either complete generation."""
    data = {
        "substrate_net": bulk.substrate_net,
        "devices": [[d.net, d.cells, d.count] for d in bulk.devices],
    }
    record = {"census": data, "sha256": canonical_json_sha256([path.name, data])}
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as directory:
            staged = Path(directory) / path.name
            with staged.open("w", encoding="utf-8") as stream:
                json.dump(record, stream, separators=(",", ":"))
            staged.replace(path)
    except OSError as exc:
        raise LvsError(
            f"could not retain substrate bulk census '{path}': {exc}"
        ) from exc
