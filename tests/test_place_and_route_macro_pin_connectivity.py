"""Hard-macro signal terminals in the real DEF-to-GDS route audit (#12518)."""

import pytest

from _place_and_route_macro_pin_support import _PORT, _route
from klayout_tools.place_and_route_macro_pin_connectivity import _port_vias
from test_place_and_route_pin_connectivity import audit_process as audit_process

pytestmark = pytest.mark.usefixtures("real_build_identity_git", "audit_process")

# No WIDTH of its own: the technology LEF supplies 0.2 um.
_PATH = "LAYER Metal2 ; PATH 0.1 1.3 0.5 1.3 ;"
_OTHER_PIN = "PIN {0} DIRECTION INPUT ; PORT {1} ; END END {0}"
# A via of another pin, on the wire. V2 is at the same point, two layers up.
_OTHER_VIA = _OTHER_PIN.format("B", "VIA 0.1 1.2 V23")
# The macro LEF's own via. KLayout also names V23 with MASK 1 this way.
_LOCAL_VIA = b"""VIA V23_1_0_0
  LAYER Metal4 ; RECT -0.1 -0.1 0.1 0.1 ;
  LAYER Via4 ; RECT -0.05 -0.05 0.05 0.05 ;
  LAYER Metal5 ; RECT -0.1 -0.1 0.1 0.1 ;
END V23_1_0_0
"""
# A via whose name KLayout reads whole. V23 is another via, two layers down.
_SEMICOLON_VIA = {
    "port": "VIA 0.1 1.2 V23;X ;",
    "comment": _LOCAL_VIA.replace(b"V23_1_0_0", b"V23;X"),
}
# Both on one point. With a FOREIGN the merge draws neither, so it accepts them.
_SAME_VIA_CELL = {
    "foreign": "FOREIGN blk 0 0 ;",
    "port": "VIA 0.1 1.2 V23_1_0_0 ;",
    "after": _OTHER_PIN.format("B", "VIA MASK 1 0.1 1.2 V23"),
    "comment": _LOCAL_VIA,
}


@pytest.mark.parametrize("view", ["abstract", "unlabeled", "labeled"])
@pytest.mark.parametrize(
    "orient,foreign,end", [("N", "", 5100), ("FN", "FOREIGN blk 0 0 ;", 6500)]
)
def test_wire_reaches_edge_of_placed_port(
    tmp_path, monkeypatch, view, orient, foreign, end
):
    status, partial, check = _route(
        tmp_path, monkeypatch, view=view, orient=orient, foreign=foreign, end=end
    )
    assert check["status"] == "checked", check
    assert check["checked_net_count"] == 2
    assert not check.get("unresolved_nets")
    assert check["open_nets"] == []
    assert (status, partial) == ("ok", 0)


@pytest.mark.parametrize(
    "case",
    [
        {"view": "unlabeled", "end": 4000},
        {"view": "labeled", "end": 4000},
        {"view": "unlabeled", "layer": "Metal3"},
        # The only label proves a different pad than the LEF would suggest.
        {"view": "remote-label"},
        {"view": "unlabeled", "end": 4000, "comment": b"# \xa9 Vendor\n"},
        {"view": "unlabeled", "end": 4000, "lef_name": "blk.plef"},
        {"view": "unlabeled", "end": 4000, "lef_name": "blk.lef.txt"},
        {"view": "unlabeled", "end": 4000, "lef_name": "a" * 252},
        {"view": "unlabeled", "end": 4000, "foreign": "FOREIGN blk 0 0 ;"},
        {"view": "unlabeled", "end": 4000, "foreign": "FOREIGN blk ( 0 0 ) ;"},
        {"view": "unlabeled", "end": 4000, "foreign": "FOREIGN blk ( 0 0 ) n ;"},
        {"view": "unlabeled", "end": 4000, "port": _PATH},
        {"view": "unlabeled", "end": 4000, "port": "VIA 0.3 1.3 V23 ;"},
        {"view": "stacked-vias", "port": "VIA 0.1 1.2 V2 ;", "after": _OTHER_VIA},
        {"view": "stacked-vias", **_SAME_VIA_CELL},
        {"view": "stacked-vias", **_SEMICOLON_VIA},
        {
            "view": "unlabeled",
            "end": 4000,
            "port": "VIA 0.1 1.2 V23 ;",
            "via_in_cell_lef": True,
        },
        # KLayout uses the last FOREIGN. The first would put the port off the pad.
        {
            "view": "unlabeled",
            "end": 4000,
            "foreign": "FOREIGN blk 0 9 ; FOREIGN blk 0 0 ;",
        },
    ],
    ids=[
        "gap",
        "labeled-gap",
        "wrong-layer",
        "prefer-label",
        "non-utf8-lef",
        "plef",
        "lef-txt",
        "long-lef-name",
        "foreign",
        "foreign-parentheses",
        "foreign-orientation",
        "default-width-path",
        "port-via",
        "port-via-above-another",
        "port-via-named-like-a-masked-one",
        "port-via-with-semicolon",
        "port-via-defined-in-cell-lef",
        "last-foreign",
    ],
)
def test_isolated_drawn_pad_fails_route(tmp_path, monkeypatch, case):
    status, partial, check = _route(tmp_path, monkeypatch, **case)
    assert check["status"] == "open", check
    assert check["checked_net_count"] == 2
    (opened,) = check["open_nets"]
    assert opened["net"] == "sig"
    assert opened["affected_pins"] == [{"instance": "u", "pin": "I"}]
    assert (status, partial) == ("failed", 1)


@pytest.mark.parametrize("view", ["abstract", "unlabeled"])
@pytest.mark.parametrize(
    "lef", [{"comment": b"# \xa9 Vendor\n"}, {"lef_name": "blk.Lef"}]
)
def test_accepted_lef_resolves_connected_pin(tmp_path, monkeypatch, view, lef):
    status, partial, check = _route(tmp_path, monkeypatch, view=view, **lef)
    assert (status, partial, check["status"]) == ("ok", 0, "checked"), check
    assert check["checked_net_count"] == 2


def test_unusable_lef_geometry_names_file_and_error(tmp_path, monkeypatch):
    _, _, check = _route(
        tmp_path, monkeypatch, view="unlabeled", foreign="FOREIGN blk 0 0 E ;"
    )
    assert check["status"] == "unchecked"
    lef = tmp_path / "blk.lef"
    assert f"from '{lef}': rotated FOREIGN frame" in check["reason"]


def test_undefined_port_via_names_pin_and_via(tmp_path, monkeypatch):
    """The other contact is connected, but this one could be on another island."""
    _, _, check = _route(
        tmp_path,
        monkeypatch,
        view="unlabeled",
        port=_PORT + " VIA 1.3 1.3 NOPE ;",
        # Unused, so not a reason why a net is unresolved.
        after=_OTHER_PIN.format("B", "VIA 1 1 ALSO_UNDEFINED"),
    )
    assert check["status"] == "unchecked"
    lef = tmp_path / "blk.lef"
    assert f"from '{lef}': pin I: VIA '1.3 1.3 NOPE' was not placed" in check["reason"]
    assert "ALSO_UNDEFINED" not in check["reason"]


def test_via_that_klayout_reads_differently_is_not_trusted(tmp_path, monkeypatch):
    """``V23;END`` is one name for KLayout. Here it looks like V23 and an END."""
    _, _, check = _route(
        tmp_path,
        monkeypatch,
        port="VIA 0.1 1.2 V23;END ;",
        comment=_LOCAL_VIA.replace(b"V23_1_0_0", b"V23;END"),
    )
    assert check["status"] == "unchecked"
    assert "KLayout reads other vias in its PORTs" in check["reason"]


def test_port_vias_belong_to_their_own_pin():
    body = """
      PIN VIA DIRECTION INPUT ; PORT LAYER VIA ; RECT 0 0 1 1 ; END END VIA
      PIN A PORT LAYER VIA SPACING 1 ; via 1 2 V12 ; VIA ( 3 4 ) V23 ; END
        PORT VIA MASK 1 5 6 V12 ; VIA iterate mask 2 5 6 V12 DO 2 BY 1 STEP 1 0 ; END
      END A
      OBS VIA 7 8 V12 ; END
      PIN pin PORT LAYER M1 ; RECT 0 0 1 1 ; END END pin
      PIN B PORT VIA 9 9 V12 ; END END B
      PIN obs PORT VIA 1 1 V12 ; END END obs PIN C PORT VIA 2 2 V12;END END C
      PIN I;B PORT VIA 3 3 V12;X ; VIA 4 4 V12;VIA 5 5 V12 ; END END I;B
    """
    assert _port_vias(body) == [
        ("A", "1 2 V12"),
        ("A", "( 3 4 ) V23"),
        ("A", "5 6 V12"),
        ("A", "iterate 5 6 V12 DO 2 BY 1 STEP 1 0"),
        ("B", "9 9 V12"),
        ("obs", "1 1 V12"),
        ("C", "2 2 V12"),
        ("I;B", "3 3 V12;X"),
        ("I;B", "4 4 V12"),
        ("I;B", "5 5 V12"),
    ]


@pytest.mark.parametrize("view", ["abstract", "unlabeled"])
def test_via_landing_on_pin_layer_counts(tmp_path, monkeypatch, view):
    status, partial, check = _route(
        tmp_path, monkeypatch, view=view, layer="Metal3", extra="V23"
    )
    assert (status, partial, check["status"]) == ("ok", 0, "checked")


@pytest.mark.parametrize(
    "case",
    [
        {"master": "vendor", "output_dbu_um": 0.0005},
        {
            "foreign": "FOREIGN blk 0 1 ; ORIGIN 0 0.8 ;",
            "port": "LAYER Metal2 ; RECT 0 0.2 0.6 0.8 ;",
        },
        {
            "foreign": "FOREIGN blk ( 0 1 ) ; ORIGIN 0 0.8 ;",
            "port": "VIA ( 0.1 0.4 ) V23 ;",
        },
        {"port": _PATH},
        # Connected by the upper landing of the PORT's own via.
        {"layer": "Metal3", "port": "VIA 0.1 1.2 V23 ;"},
        {"port": "VIA ITERATE MASK 1 0.1 1.2 V23 DO 3 BY 2 STEP 0.3004 0.2 ;"},
        {"port": "VIA ITERATE 0.1 1.2 V23 DO +1 BY 1 STEP 0 0 ;"},
        {
            "layer": "Metal4",
            "port": "VIA 0.1 1.2 V23_1_0_0 ;",
            "comment": _LOCAL_VIA,
        },
        {"layer": "Metal4", **_SEMICOLON_VIA},
        {"port": "VIA 0.1 1.2 V23 ;", "via_in_cell_lef": True},
        {"port": "LAYER Metal2 ; POLYGON 0 1 0.6 1 0.6 1.2 0.2 1.2 0.2 1.6 0 1.6 ;"},
        {"foreign": "FOREIGN alt 0 0 ; FOREIGN blk 0 0.6 ;"},
        {
            "port": "VIA 0.1 1.2 V23 ;",
            "after": "OBS LAYER Metal3 ; RECT ITERATE 0 0 0.1 0.1 DO 2 BY 1 STEP 1 0 ; "
            "VIA ITERATE 1 0.2 V23 DO 2 BY 1 STEP 0.5 0 ; END",
        },
    ],
    ids=[
        "bound-lef-finer-dbu",
        "foreign-origin",
        "foreign-origin-via",
        "default-width-path",
        "via-upper-landing",
        "via-array",
        "via-array-signed-count",
        "via-defined-in-macro-lef",
        "via-with-semicolon",
        "via-defined-in-cell-lef",
        "polygon",
        "last-foreign",
        "obstruction-arrays",
    ],
)
def test_placed_port_geometry(tmp_path, monkeypatch, case):
    status, partial, check = _route(tmp_path, monkeypatch, **case)
    assert (status, partial, check["status"]) == ("ok", 0, "checked")


@pytest.mark.parametrize(
    "case",
    [
        {"end": 4000},
        {"port": "LAYER Unmapped ; RECT 0 1 0.6 1.6 ;"},
        {"foreign": "FOREIGN blk 0 0 ; ORIGIN 0 0.8 ;"},
        {"foreign": "FOREIGN blk 0 0 E ;"},
        {"layer": "Metal3"},
        {"orient": "FN", "end": 5100},
        # The wire crosses the bounding box, in the polygon's empty notch.
        {"port": "LAYER Metal2 ; POLYGON 0 1.4 0.4 1.4 0.4 1 0.6 1 0.6 1.6 0 1.6 ;"},
        {"view": "missing"},
        {"view": "duplicate"},
        {"view": "split", "port": _PORT + " RECT 1 1 1.6 1.6 ;"},
        {"view": "split", "port": _PORT + " PATH 1.1 1.3 1.5 1.3 ;"},
        {"view": "via", "port": _PORT + " VIA 1.3 1.3 V23 ;"},
        {"view": "via", "port": "VIA ITERATE 0.3 1.3 V23 DO 2 BY 1 STEP 1 0 ;"},
        {
            "view": "via",
            "port": _PORT + " VIA 1.3 1.3 V23 ;",
            "before": _OTHER_PIN.format("pin", "LAYER Metal2 ; RECT 1.7 1.7 1.8 1.8"),
        },
        # The wire only reaches a via of something else.
        {"port": "VIA 0.1 1.2 V2 ;", "after": _OTHER_VIA},
        {"port": "VIA 0.1 1.2 V2 ;", "after": "OBS VIA 0.1 1.2 V23 ; END"},
        {"view": "unlabeled", "port": "VIA 0.1 1.2 V ; VIA 0.1 1.2 V23 ;"},
        _SAME_VIA_CELL,
        _SEMICOLON_VIA,
        {
            "port": "VIA 0.1 1.2 V2 ;",
            "after": _OTHER_PIN.format("I;B", "VIA 0.1 1.2 V23"),
        },
        # The first FOREIGN would leave the port on the wire.
        {
            "foreign": "FOREIGN alt 0 0 ; FOREIGN blk 0 0.6 ;",
            "port": "LAYER Metal2 ; RECT 0 1.6 0.6 2 ;",
        },
        {"foreign": "FOREIGN blk 0 0.6 ;", "port": "LAYER Metal2 ; RECT 0 1.6 0.6 2 ;"},
        # Both segments are in the same DEF net and hit a single LEF RECT.
        {"extra": "NEW Metal2 ( 5500 3200 ) ( 5800 3200 )"},
    ],
    ids=[
        "gap",
        "unmapped",
        "shifted-gap",
        "unsupported-foreign-rotation",
        "wrong-layer",
        "mirror-gap",
        "polygon",
        "missing-pad",
        "duplicate-label",
        "disconnected-pads",
        "disconnected-path-pad",
        "disconnected-via-pad",
        "disconnected-via-array",
        "disconnected-via-after-pin-named-pin",
        "via-above-another-pin",
        "via-above-obstruction",
        "undefined-via-name-prefix",
        "via-named-like-a-masked-one",
        "via-with-semicolon",
        "via-above-pin-with-semicolon",
        "last-foreign-gap",
        "single-foreign-gap",
        "disconnected-wires",
    ],
)
def test_unresolved_macro_keeps_other_confirmed_open(tmp_path, monkeypatch, case):
    status, partial, check = _route(tmp_path, monkeypatch, control=4000, **case)
    assert check["status"] == "unchecked", check
    assert "macro pin" in check["reason"]
    assert check["unresolved_nets"] == [
        {"net": "sig", "pins": [{"instance": "u", "pin": "I"}]}
    ]
    assert check["checked_net_count"] == 1
    (opened,) = check["open_nets"]
    assert opened["net"] == "CTRL"
    assert opened["affected_pins"] == [{"instance": "c", "pin": "A"}]
    assert (status, partial) == ("failed", None)
