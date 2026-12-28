"""Builders for complementary CMOS strip scheduler tests.

``sizes`` gives a ``klt.cmos_row.input/1`` document DBU dimensions, ``layout``
hand-builds a ``klt.cmos_row.plan/1`` from readable trails, and the ``devices``
/ ``regions`` / ``access`` lookups flatten a ``klt.cmos_row.geometry/1``.
"""

from cmos_row_plan_support import cell  # noqa: F401 -- shared input builder


def sizes(row, w=1000, length=150, pdk=None, **per_device):
    """Give every device a size, with (w_dbu, l_dbu) overrides by ID."""
    if pdk is not None:
        row["pdk"] = pdk
    for device in row["devices"]:
        device["w_dbu"], device["l_dbu"] = per_device.get(device["id"], (w, length))
    return row


def layout(n="", p="", pairs=()):
    """Hand-build a plan from `ID[S-D]` trails, with `|` before each break."""
    rows, breaks = {}, {}
    for pol, trail in (("n", n), ("p", p)):
        rows[pol], breaks[pol], pending = [], [], False
        for token in trail.split():
            if token == "|":
                pending = True
                continue
            device_id, labels = token.split("[")
            left, right = labels.rstrip("]").split("-")
            rows[pol].append({"id": device_id, "left": left, "right": right})
            if pending:
                breaks[pol].append(device_id)
                pending = False
    return {
        "schema_version": "klt.cmos_row.plan/1",
        "rows": rows,
        "breaks_before": breaks,
        "gate_pairs": [
            dict(zip(("n", "p", "net"), pair, strict=True)) for pair in pairs
        ],
    }


def devices(geometry, pol):
    """Placed devices of one strip keyed by ID."""
    return {
        d["id"]: d
        for segment in geometry["strips"][pol]["segments"]
        for d in segment["devices"]
    }


def regions(geometry, pol):
    """Contact regions of one strip, left to right across its segments."""
    return [
        r for segment in geometry["strips"][pol]["segments"] for r in segment["regions"]
    ]


def access(geometry, device_id, terminal):
    """The access entry of one device terminal."""
    return next(
        a
        for a in geometry["access"]
        if (a["device_id"], a["terminal"]) == (device_id, terminal)
    )
