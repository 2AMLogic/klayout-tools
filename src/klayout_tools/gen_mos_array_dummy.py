"""``mos_array``'s dummy units: placement, request checks, port prefixes.

Split out of ``gen.py``/``gen_describe.py`` (file-size ratchet, issue #11783).
``dummy`` adds unit-device columns on each side of the array and
``dummy_rows`` adds rows above and below it, so the two together draw a
complete ring, corners included. Whether those units carry the PDK's
dummy-device marker is a drawing choice made by
``gen_pcells._mos_array_shapes._insert_dummy_markers`` (``dummy_marker``).
"""

from __future__ import annotations

from typing import Any

from .gen_base import GenError


def _dummy_col_x0s(
    dc: int,
    cols: int,
    col_pitch: float,
    isolated_col_pitch: float,
    share_sd: bool,
) -> tuple[float, float]:
    """x0 of the ``dc``-th left/right dummy column. Under ``share_sd`` dummies
    stay at the isolated-unit pitch, measured from the abutted real columns."""
    if share_sd:
        return (
            -dc * isolated_col_pitch,
            (cols - 1) * col_pitch + dc * isolated_col_pitch,
        )
    return -dc * col_pitch, (cols - 1 + dc) * col_pitch


def _mos_array_dummy_cells(
    rows: int,
    cols: int,
    dummy: int,
    dummy_rows: int,
    col_pitch: float,
    isolated_col_pitch: float,
    row_pitch: float,
    share_sd: bool,
    mirror: bool,
) -> list[dict[str, Any]]:
    """Every dummy unit's ``row``/``col``/``x0_um``/``y0_um``. Real units span
    rows ``0..rows-1`` and columns ``0..cols-1``; dummies sit outside that.

    The side columns of the real rows come first. Each of the ``dummy_rows``
    rows below and above then repeats a full real row, dummy columns included,
    so it has the same x positions as the rows it protects: under
    ``share_sd`` the units over the real columns abut as the real ones do, and
    under ``mirror`` they are flipped like the column they belong to."""
    side_cols: list[tuple[int, float]] = []
    for dc in range(1, dummy + 1):
        left_x0, right_x0 = _dummy_col_x0s(
            dc, cols, col_pitch, isolated_col_pitch, share_sd
        )
        side_cols += [(-dc, left_x0), (cols - 1 + dc, right_x0)]
    dummy_cells = [
        {"row": r, "col": col, "x0_um": x0, "y0_um": r * row_pitch}
        for r in range(rows)
        for col, x0 in side_cols
    ]

    full_row = [(c, c * col_pitch, mirror and c % 2 == 1) for c in range(cols)]
    full_row += [(col, x0, False) for col, x0 in side_cols]
    for dr in range(1, dummy_rows + 1):
        for r in (-dr, rows - 1 + dr):
            dummy_cells += [
                {
                    "row": r,
                    "col": col,
                    "x0_um": x0,
                    "y0_um": r * row_pitch,
                    "mirrored": mirrored,
                }
                for col, x0, mirrored in full_row
            ]
    return dummy_cells


def _validate_mos_array_dummies(params: dict[str, Any]) -> None:
    for name in ("dummy", "dummy_rows"):
        if params[name] < 0:
            raise GenError(f"generator 'mos_array': params.{name} must be >= 0")


def _mos_array_port_cells(info: dict, dummy_ports: bool) -> list[tuple[str, dict]]:
    """``(port-name prefix, cell)`` pairs for a mos_array's reported units.

    #2904: opt-in ``dummy_ports`` also reports the dummy units' S/D/G as
    ``D<k>_*`` (k = row-major, bottom row first, left to right), so
    ``gen-compose`` connectivity can tie them off. Off by default --
    ``dummy`` defaults to 1, so reporting them unconditionally would change
    every default array.
    """
    port_cells = [(f"U{c['idx']}", c) for c in info["cells"]]
    if dummy_ports:
        ordered = sorted(info["dummy_cells"], key=lambda c: (c["row"], c["col"]))
        port_cells += [(f"D{k}", c) for k, c in enumerate(ordered)]
    return port_cells


def _unmarked_dummy_note(
    params: dict[str, Any], info: dict[str, Any], notes: list[str]
) -> None:
    """With ``dummy_marker`` off, say that extraction sees more devices than
    ``device_count`` reports."""
    if params["dummy_marker"] or not info["dummy_cells"]:
        return
    notes.append(
        f"params.dummy_marker is false: the {len(info['dummy_cells'])} dummy "
        "units carry no dummy-device marker, so `klt extract` reports them as "
        "devices in addition to device_count (which counts the rows x cols "
        "array only)"
    )
