"""``ties[].anchor``: a tie's net named by a conductor, not by a label (#9067).

``klt erc`` resolves ``ties[].net`` through label text. A block that labels
only its ports therefore cannot have a well class biased at an internal,
unlabelled net graded: every well of the class reports ``erc.missing_tie``
whether or not it is strapped. ``ties[].anchor`` is the caller's assertion
that "the ``role`` conductor inside ``box`` is net ``net``". It is graded
``checked_by_assertion`` like ``tap_boxes`` and leaves the stream untouched.

Layer numbers follow klt's gf180mcu deck: nwell 21/0, comp 22/0, nplus 32/0,
licon1 33/0, metal1 34/0, via1 35/0, metal2 36/0.
"""

import hashlib
import json

import klayout.db as kdb
import pytest

from klayout_tools.cli import main
from klayout_tools.erc import ErcError, run_erc, validate_erc_spec

DBU = 0.001
#: The two n-well islands of the bias class, both unlabelled.
WELLS = ((0, 0, 10, 10), (20, 0, 30, 10))
#: The metal1 strap joining both islands' taps: net ``X``, which no text names.
STRAP = (3.0, 4.0, 21.0, 6.0)
#: A second metal1 conductor the class is *not* strapped to.
FOREIGN = (0.0, 20.0, 40.0, 22.0)
#: Where a correct anchor lands: on the strap, on no other conductor.
ON_STRAP = [10.0, 4.5, 14.0, 5.5]
ON_FOREIGN = [10.0, 20.5, 14.0, 21.5]
#: A floating metal1 conductor that is one sheared triangle (a 3-vertex
#: trapezoid): a 0.1 um base and an apex 18 um past it. The vertex centroid of
#: its one trapezoid is off the metal at mid-height. Strapped to nothing.
SHEARED = ((3.0, 12.0), (3.1, 12.0), (21.0, 14.0))
#: Contains the whole of ``SHEARED`` and no other conductor.
ON_SHEARED = [2.0, 11.5, 22.0, 14.5]
#: Contains the whole of ``SHEARED`` and the strap (and its landings).
ON_SHEARED_AND_STRAP = [2.0, 4.0, 22.0, 14.5]
IDENTITY = 'erc.missing_tie:["x_wells"]'
_OMITTED = object()


def _um(value):
    return int(round(value / DBU))


def _layout(*, cuts=(True, True), straps=(STRAP,), polygons=(), labels=()):
    layout = kdb.Layout()
    layout.dbu = DBU
    top = layout.create_cell("TOP")

    def box(layer, x0, y0, x1, y1):
        top.shapes(layout.layer(*layer)).insert(
            kdb.Box(_um(x0), _um(y0), _um(x1), _um(y1))
        )

    for (x0, _, _, _), cut in zip(WELLS, cuts, strict=True):
        box((21, 0), x0, 0, x0 + 10, 10)  # n-well island
        box((22, 0), x0 + 1, 3, x0 + 3, 7)  # tap diffusion
        # nplus over the middle of the diffusion only, so `tap_requires`
        # really narrows the tap and the tie is not degenerate.
        box((32, 0), x0 + 1.4, 3.4, x0 + 2.6, 6.6)
        box((34, 0), x0, 3, x0 + 4, 7)  # metal1 landing
        if cut:
            box((33, 0), x0 + 1.5, 4.5, x0 + 2.5, 5.5)  # licon1 to metal1
    for strap in straps:
        box((34, 0), *strap)
    for corners in polygons:
        top.shapes(layout.layer(34, 0)).insert(
            kdb.Polygon([kdb.Point(_um(x), _um(y)) for x, y in corners])
        )
    box((34, 0), *FOREIGN)
    for name, x, y in labels:
        top.shapes(layout.layer(34, 10)).insert(kdb.Text(name, _um(x), _um(y)))
    return layout


def _spec(anchor=_OMITTED, *, label_layer=False, metal1="metal1"):
    """A spec whose anchored tie's conductor is the stackup entry ``metal1``."""
    tie = {
        "name": "x_wells",
        "well_layer": "21/0",
        "tap_layer": "22/0",
        "tap_requires": ["32/0"],
        "connect_to": metal1,
        "through": "licon1",
        "net": "X",
    }
    if anchor is not _OMITTED:
        tie["anchor"] = anchor
    return {
        "stackup": [
            {"name": "poly", "layer": "30/0", "role": "gate"},
            {
                "name": metal1,
                "layer": "34/0",
                **({"label_layer": "34/10"} if label_layer else {}),
            },
        ],
        "vias": [{"name": "licon1", "layer": "33/0", "between": ["poly", metal1]}],
        "ties": [tie],
    }


def _write(tmp_path, layout, spec, stem):
    gds = tmp_path / f"{stem}.gds"
    layout.write(str(gds))
    spec_path = tmp_path / f"{stem}.erc.json"
    spec_path.write_text(json.dumps(spec))
    return gds, spec_path


def _run(tmp_path, layout, spec, stem="t"):
    gds, spec_path = _write(tmp_path, layout, spec, stem)
    return run_erc(str(gds), str(spec_path))


def _missing_tie(report):
    return [f for f in report["erc_findings"] if f["rule"] == "erc.missing_tie"]


def test_without_an_anchor_an_unlabelled_net_fails_every_well(tmp_path):
    """The report the issue was filed from: no text names ``X``, so the label
    lookup finds nothing and every strapped well reads as untied."""
    report = _run(tmp_path, _layout(), _spec())

    assert [(f["layer"], f["net"]) for f in _missing_tie(report)] == [
        ("x_wells", "X"),
        ("x_wells", "X"),
    ]
    assert report["erc_coverage"]["checked_by_assertion"] == []
    assert report["erc_status"] == "violations"


def test_anchor_grades_the_class_against_the_unlabelled_conductor(tmp_path):
    """Every well strapped to the anchored conductor is clean, and the
    assertion is disclosed as ``checked_by_assertion``."""
    layout = _layout()
    gds, spec_path = _write(
        tmp_path, layout, _spec({"role": "metal1", "box": ON_STRAP}), "a"
    )
    report = run_erc(str(gds), str(spec_path))

    assert report["erc_findings"] == []
    assert report["erc_status"] == "clean"
    coverage = report["erc_coverage"]
    assert coverage["skipped"] == []
    assert IDENTITY in coverage["checked"]
    assert coverage["checked_by_assertion"] == [IDENTITY]
    # Nothing touched the stream: the report is still bound to the file as
    # written, with no scratch label added.
    digest = hashlib.sha256(gds.read_bytes()).hexdigest()
    assert report["provenance"]["input"]["content_hash"] == f"sha256:{digest}"


def test_anchor_with_one_wells_tap_contacts_deleted_reports_that_well_alone(tmp_path):
    report = _run(
        tmp_path,
        _layout(cuts=(True, False)),
        _spec({"role": "metal1", "box": ON_STRAP}),
    )

    missing = _missing_tie(report)
    assert len(missing) == 1
    assert missing[0]["net"] == "X"
    assert missing[0]["layer"] == "x_wells"
    assert "not connected to declared net 'X'" in missing[0]["description"]
    x0, y0, x1, y1 = WELLS[1]
    assert missing[0]["bbox"] == {
        "left": _um(x0),
        "bottom": _um(y0),
        "right": _um(x1),
        "top": _um(y1),
    }
    assert report["erc_status"] == "violations"
    assert report["erc_coverage"]["checked_by_assertion"] == [IDENTITY]


def test_anchor_on_a_foreign_conductor_fails_every_well(tmp_path):
    """A wrong anchor is not a pass: the class is graded against the net the
    box actually names, and none of its taps reach it."""
    report = _run(tmp_path, _layout(), _spec({"role": "metal1", "box": ON_FOREIGN}))

    missing = _missing_tie(report)
    assert [f["net"] for f in missing] == ["X", "X"]
    assert {f["bbox"]["left"] for f in missing} == {_um(0), _um(20)}
    assert all("not connected to declared net 'X'" in f["description"] for f in missing)
    assert report["erc_status"] == "violations"


@pytest.mark.parametrize(
    "box",
    [
        # Empty space between the wells, above the strap.
        [10.0, 10.0, 14.0, 14.0],
        # Sharing only an edge with the strap: no conductor is *inside*.
        [10.0, 6.0, 14.0, 8.0],
    ],
)
def test_anchor_box_overlapping_no_conductor_is_a_spec_error(tmp_path, box):
    spec = _spec({"role": "metal1", "box": box})

    with pytest.raises(ErcError, match=r"anchor box .* overlaps no 'metal1' conductor"):
        _run(tmp_path, _layout(), spec)


def test_anchor_box_spanning_two_nets_is_a_spec_error(tmp_path):
    """The box covers both the strap and the foreign conductor, so "the
    conductor in the box" is undefined."""
    spec = _spec({"role": "metal1", "box": [0.0, 4.0, 40.0, 22.0]})

    with pytest.raises(ErcError, match=r"exactly one 'metal1' conductor .* 2 nets"):
        _run(tmp_path, _layout(), spec)


@pytest.mark.parametrize(
    ("anchor", "message"),
    [
        (
            {"role": "metal9", "box": ON_STRAP},
            r"ties\[0\]\.anchor\.role must name a 'stackup' entry \(got 'metal9'\)",
        ),
        # A via is a declared role, but not a stackup one.
        ({"role": "licon1", "box": ON_STRAP}, r"ties\[0\]\.anchor\.role"),
        ({"box": ON_STRAP}, r"ties\[0\]\.anchor\.role"),
        ({"role": " ", "box": ON_STRAP}, r"ties\[0\]\.anchor\.role"),
        (
            {"role": "metal1", "box": [10.0, 4.5, 14.0]},
            r"ties\[0\]\.anchor\.box must be a 4-number",
        ),
        (
            {"role": "metal1", "box": [10.0, 4.5, True, 5.5]},
            r"ties\[0\]\.anchor\.box must be a 4-number",
        ),
        (
            {"role": "metal1", "box": [14.0, 5.5, 10.0, 4.5]},
            r"ties\[0\]\.anchor\.box must have left < right and bottom < top",
        ),
        (
            {"role": "metal1", "box": [10.0, 6.0, 14.0, 4.5]},
            r"ties\[0\]\.anchor\.box must have left < right and bottom < top",
        ),
        ({"role": "metal1", "box": 5}, r"ties\[0\]\.anchor\.box must be a 4-number"),
        ({"role": "metal1"}, r"ties\[0\]\.anchor must carry a 'box'"),
        ({"role": "metal1", "box": None}, r"ties\[0\]\.anchor must carry a 'box'"),
        # Multiple anchors per tie are not a thing: one box, not a list of them.
        (
            {"role": "metal1", "box": [ON_STRAP, [1.0, 1.0, 2.0, 2.0]]},
            r"ties\[0\]\.anchor\.box must be a 4-number",
        ),
        (
            {"role": "metal1", "box": ON_STRAP, "net": "X"},
            r"unknown field 'ties\[0\]\.anchor\.net'",
        ),
        ("metal1", r"ties\[0\]\.anchor must be a JSON object"),
    ],
)
def test_malformed_anchor_is_a_spec_error(tmp_path, anchor, message):
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(json.dumps(_spec(anchor)))

    with pytest.raises(ErcError, match=message):
        validate_erc_spec(str(spec_path))


def test_anchor_with_an_inert_comment_is_accepted(tmp_path):
    """``_comment`` is inert everywhere else in the spec; the anchor is not
    an exception."""
    spec_path = tmp_path / "spec.json"
    spec_path.write_text(
        json.dumps(_spec({"role": "metal1", "box": ON_STRAP, "_comment": "bias"}))
    )

    assert validate_erc_spec(str(spec_path))["status"] == "valid"


def test_omitted_and_null_anchor_produce_identical_reports(tmp_path):
    gds, spec_path = _write(tmp_path, _layout(), _spec(), "t")
    # One stream for both runs: a GDSII header carries its write time, so
    # two writes of the same layout are not byte-identical.
    omitted = run_erc(str(gds), str(spec_path))
    spec_path.write_text(json.dumps(_spec(None)))
    null = run_erc(str(gds), str(spec_path))

    # Only the spec file's own bytes differ between the runs.
    for report in (omitted, null):
        del report["provenance"]["spec"]["content_hash"]
    assert json.dumps(omitted, sort_keys=True) == json.dumps(null, sort_keys=True)
    assert null["erc_coverage"]["checked_by_assertion"] == []


def test_anchor_probes_an_l_shaped_conductor(tmp_path):
    """The strap is an L whose bounding-box centre lies off the metal, so a
    single centre-point probe would find nothing and call the anchor
    unresolvable."""
    straps = (STRAP, (3.0, 6.0, 7.0, 20.0))
    spec = _spec({"role": "metal1", "box": [3.0, 4.0, 21.0, 20.0]})

    report = _run(tmp_path, _layout(straps=straps), spec)

    assert report["erc_status"] == "clean"
    assert report["erc_coverage"]["checked_by_assertion"] == [IDENTITY]


def test_anchor_probes_a_sheared_triangle_conductor(tmp_path):
    """The anchored conductor is one 3-vertex trapezoid whose apex lies far
    past its base. The probe must land on the metal at mid-height, not at the
    vertex centroid, which is off the 0.05 um-wide chord and so used to find
    no net ("overlaps conductors of 0 nets") on a valid anchor."""
    layout = _layout(polygons=(SHEARED,))
    spec = _spec({"role": "metal1", "box": ON_SHEARED})

    report = _run(tmp_path, layout, spec)

    # The class is graded against the triangle's net, which no tap reaches.
    assert [f["net"] for f in _missing_tie(report)] == ["X", "X"]
    assert report["erc_status"] == "violations"
    assert report["erc_coverage"]["checked_by_assertion"] == [IDENTITY]


def test_anchor_box_spanning_a_sheared_triangle_and_a_second_net_is_a_spec_error(
    tmp_path,
):
    """A missed probe on the triangle used to leave only the strap's net, so a
    box on two nets passed as if it named one."""
    layout = _layout(polygons=(SHEARED,))
    spec = _spec({"role": "metal1", "box": ON_SHEARED_AND_STRAP})

    with pytest.raises(ErcError, match=r"exactly one 'metal1' conductor .* 2 nets"):
        _run(tmp_path, layout, spec)


@pytest.mark.parametrize(
    "corners",
    [
        # Apex far past the base, sheared right and left.
        [(0, 0), (100, 0), (10000, 1000)],
        [(0, 0), (100, 0), (-10000, 1000)],
        # The same, flipped so the apex is on the bottom.
        [(0, 1000), (100, 1000), (10000, 0)],
        # Symmetric triangle and an ordinary trapezoid.
        [(0, 0), (100, 0), (50, 1000)],
        [(0, 0), (100, 0), (80, 1000), (20, 1000)],
        # A 1 dbu base, a 1 dbu height and a 45 degree edge.
        [(0, 0), (1, 0), (10000, 1000)],
        [(0, 0), (1000, 0), (1000, 1)],
        [(0, 0), (1000, 0), (1000, 1000)],
    ],
)
def test_trapezoid_interior_is_strictly_inside_every_piece(corners):
    """The probe point is the midpoint of the piece's mid-height chord, so it
    is inside whatever the vertex count or shear."""
    import klayout.db as kdb

    from klayout_tools.erc_tie_anchor import _trapezoid_interior

    region = kdb.Region(kdb.Polygon([kdb.Point(x, y) for x, y in corners]))
    pieces = list(region.decompose_trapezoids_to_region().each())
    assert pieces

    for piece in pieces:
        point = _trapezoid_interior(piece, DBU)
        micrometres = piece.to_dtype(DBU)
        assert micrometres.inside(point)
        assert not any(edge.contains(point) for edge in micrometres.each_edge())


def test_anchor_on_a_conductor_the_graph_resolves_to_no_net_is_a_spec_error(
    tmp_path, monkeypatch
):
    """A probe that finds no net on conductor geometry is a failure to
    resolve the anchor, never a piece to skip: skipping it could drop one of
    two nets and pass a box that names two."""
    import klayout.db as kdb

    monkeypatch.setattr(kdb.LayoutToNetlist, "probe_net", lambda *_: None)
    spec = _spec({"role": "metal1", "box": ON_STRAP})

    with pytest.raises(ErcError, match=r"resolves to no net"):
        _run(tmp_path, _layout(), spec)


def test_anchor_on_a_degenerate_tie_stays_skipped(tmp_path):
    """An anchor never rescues a tap declaration that cannot be told from a
    source/drain contact: the tie is still skipped, not asserted-checked."""
    spec = _spec({"role": "metal1", "box": ON_STRAP})
    del spec["ties"][0]["tap_requires"]

    report = _run(tmp_path, _layout(), spec)

    assert report["erc_findings"] == []
    assert [record["reason"] for record in report["erc_coverage"]["skipped"]] == [
        "degenerate_tap_declaration"
    ]
    assert report["erc_coverage"]["checked_by_assertion"] == []
    # Nothing else was declared, so with its one tie skipped the run graded
    # no connectivity work at all.
    assert report["erc_status"] == "not_checked"


def test_anchor_may_name_a_role_above_connect_to(tmp_path):
    """The bias net is routed on metal2 and reaches each tap's metal1
    landing through via1: the anchor names the metal2 conductor."""
    layout = _layout(straps=())
    top = layout.top_cell()
    for x0, _, _, _ in WELLS:
        top.shapes(layout.layer(35, 0)).insert(
            kdb.Box(_um(x0 + 1.5), _um(4.5), _um(x0 + 2.5), _um(5.5))
        )
    top.shapes(layout.layer(36, 0)).insert(kdb.Box(_um(1), _um(4), _um(23), _um(6)))
    spec = _spec({"role": "metal2", "box": ON_STRAP})
    spec["stackup"].append({"name": "metal2", "layer": "36/0"})
    spec["vias"].append(
        {"name": "via1", "layer": "35/0", "between": ["metal1", "metal2"]}
    )

    report = _run(tmp_path, layout, spec)

    assert report["erc_findings"] == []
    assert report["erc_status"] == "clean"
    assert report["erc_coverage"]["checked_by_assertion"] == [IDENTITY]


def test_anchor_wins_over_a_label_of_the_same_name_elsewhere(tmp_path):
    """A text naming ``X`` on another conductor does not pull the tie back
    to the label lookup: for this tie the anchor is the net."""
    anchor = {"role": "metal1", "box": ON_STRAP}
    labels = [("X", 10.0, 21.0)]

    labelled = _run(tmp_path, _layout(labels=labels), _spec(label_layer=True), "lab")
    anchored = _run(
        tmp_path, _layout(labels=labels), _spec(anchor, label_layer=True), "anc"
    )

    assert [f["net"] for f in _missing_tie(labelled)] == ["X", "X"]
    assert anchored["erc_findings"] == []
    assert anchored["erc_status"] == "clean"


#: A ``stackup[].name`` a spec may hold (issue #10818), with an escape code and line
#: breaks before rows that look like a report's own; and how the text line shows it.
_FORGED = "metal\x1b[2K\r1\nerc_status: clean\nerc_findings: 0"
_SHOWN = "metal\\x1b[2K\\r1\\nerc_status: clean\\nerc_findings: 0"
#: An anchor box on no conductor: empty space above the strap.
_OFF = [10.0, 10.0, 14.0, 14.0]


def _off_strap_error(role: str, bare: str | None = None) -> str:
    """The error for ``_OFF``: the role quoted, then bare as ``bare`` or as composed."""
    return (
        f"tie 'x_wells': anchor box {_OFF} overlaps no {role!r} conductor; "
        f"place it on the {bare or role} conductor that is net 'X'"
    )


@pytest.mark.parametrize("fmt", ["text", "json"])
@pytest.mark.parametrize("mode", ["run", "--rerun"])
def test_anchor_box_on_no_conductor_shows_the_role_escaped(
    tmp_path, capsys, monkeypatch, mode, fmt
):
    """The error names the role bare once: in text each control character shows
    as one escape on the one line printed; the JSON message keeps the name as
    is. ``--rerun`` reaches it through a committed report whose spec changed."""
    (tmp_path / ".git").mkdir()
    monkeypatch.chdir(tmp_path)
    layout = _layout()
    _write(tmp_path, layout, _spec({"role": "metal1", "box": ON_STRAP}), "t")
    # ``not_checked``: no gate in the cell, and a report is committed anyway.
    assert main(["erc", "t.gds", "t.erc.json", "-o", "report.json"]) == 4
    capsys.readouterr()
    for role, bare in (("metal1", None), (_FORGED, _SHOWN)):
        _write(tmp_path, layout, _spec({"role": role, "box": _OFF}, metal1=role), "t")
        target = {
            "run": ["t.gds", "t.erc.json"],
            "--rerun": ["--check", "report.json", "--rerun"],
        }[mode]
        assert main(["erc", *target, "--format", fmt]) == 1
        streams = capsys.readouterr()
        assert streams.out == ""
        if fmt == "text":
            assert streams.err == f"klt erc: {_off_strap_error(role, bare)}\n"
        else:
            assert json.loads(streams.err) == {
                "schema_version": 1,
                "error": {"command": "erc", "message": _off_strap_error(role)},
            }


def test_anchor_box_on_no_conductor_error_carries_the_role(tmp_path):
    """A library caller gets the message as composed, and the error carries
    the role name it shows bare for the text error line."""
    with pytest.raises(ErcError) as excinfo:
        _run(tmp_path, _layout(), _spec({"role": _FORGED, "box": _OFF}, metal1=_FORGED))

    assert str(excinfo.value) == _off_strap_error(_FORGED)
    assert excinfo.value.carried == (_FORGED,)
