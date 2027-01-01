"""`klt tap-distance`'s net filter: which conductor the taps are connected to,
and what the report says when the filter leaves an island with no tap
(issue #12510).

The fixture is the one from the issue: one n-well, a diffusion, and a tap
contacted up to a `VSS`-labelled metal. The spec is a valid `klt erc` spec,
so its first `stackup` entry is the gate role, which no tap touches.
"""

from __future__ import annotations

import json

import pytest

from klayout_tools.cli import main
from klayout_tools.tap_distance import TapDistanceError, run_tap_distance
from test_tap_distance import _box, _cli, _write

_UNNAMED_VIA = {"layer": "67/44", "between": ["li1", "met1"]}
_ERC_SPEC = {
    "stackup": [
        {"name": "poly", "layer": "66/20", "role": "gate"},
        {"name": "li1", "layer": "67/20"},
        {"name": "met1", "layer": "68/20", "label_layer": "68/5"},
    ],
    "vias": [{**_UNNAMED_VIA, "name": "mcon"}],
    "nets": [{"name": "VSS", "kind": "supply"}],
    "ties": [
        {
            "name": "bias",
            "well_layer": "64/20",
            "tap_layer": "65/44",
            "tap_is_dedicated": True,
            "connect_to": "li1",
            "net": "VSS",
        }
    ],
}
#: Every layer of a tap contacted up to metal: tap, licon, li1, mcon, met1.
_TAP_STACK = [(65, 44), (66, 44), (67, 20), (67, 44), (68, 20)]
_NO_TAP = "island {} has no qualifying tap"


def _layout(tmp_path, wells):
    """One well per ``(x0, label)``: a 10 x 3 um well at ``x0`` holding a
    6 x 1 um diffusion and, when ``label`` is not ``None``, a 1 x 1 um tap
    stack whose metal carries that label."""
    layers: dict = {(64, 20): [], (65, 20): []}
    texts = []
    for x0, label in wells:
        layers[(64, 20)].append(_box(x0, 0, x0 + 10, 3))
        layers[(65, 20)].append(_box(x0 + 3, 1, x0 + 9, 2))
        if label is not None:
            for layer in _TAP_STACK:
                layers.setdefault(layer, []).append(_box(x0 + 1, 1, x0 + 2, 2))
            texts.append((x0 + 1.5, 1.5, label))
    return _write(tmp_path / "layout.gds", layers, texts={(68, 5): texts})


def _spec(tmp_path, name="spec.json", **extra):
    path = tmp_path / name
    path.write_text(json.dumps({**_ERC_SPEC, **extra}))
    return str(path)


def _argv(layout, spec, *options, net="VSS", limit="15"):
    return [
        "tap-distance",
        layout,
        "--subject",
        "65/20",
        "--taps",
        "65/44 & 66/44",
        *(["--tap-net", net] if net is not None else []),
        "--net-spec",
        spec,
        "--max-distance-um",
        limit,
        *options,
    ]


def _json(argv, capsys):
    code, out = _cli([*argv, "--format", "json"], capsys)
    assert out.out, out.err
    return code, json.loads(out.out)


def test_gate_first_spec_says_why_no_tap_qualified(tmp_path, capsys):
    layout = _layout(tmp_path, [(0, "VSS")])
    argv = _argv(layout, _spec(tmp_path))

    code, report = _json(argv, capsys)
    assert code == 3
    assert (report["status"], report["reason"]) == ("fail", None)
    assert report["tap_connect_to"] == "poly"
    assert report["tap_connect_to_source"] == "default"
    (island,) = report["islands"]
    assert island["tap_count"] == 0
    # The tap is drawn; it is the filter, through `poly`, that dropped it.
    assert island["unfiltered_tap_count"] == 1
    assert island["role_touching_tap_count"] == 0
    (violation,) = report["violations"]
    assert violation["rule"] == "tap_distance.no_tap"
    assert violation["kind"] == "no_tap"
    description = violation["description"]
    assert description.startswith(_NO_TAP.format(0) + ": ")
    for expected in (
        "stackup role 'poly' (the default, stackup[0])",
        "none of the 1 tap shape(s) drawn here touches",
        "none reaches net VSS",
        "--tap-connect-to",
    ):
        assert expected in description

    code, out = _cli([*argv, "--format", "text"], capsys)
    assert code == 3
    assert "tap_nets: VSS  tap_connect_to: poly (default)" in out.out.splitlines()
    assert description in out.out


def test_one_erc_spec_serves_both_commands(tmp_path, capsys):
    layout = _layout(tmp_path, [(0, "VSS")])
    spec = _spec(tmp_path)

    assert main(["erc", "--validate-spec", spec, "--format", "json"]) == 0
    capsys.readouterr()
    main(["erc", layout, spec, "--format", "json"])
    erc = json.loads(capsys.readouterr().out)
    assert erc["erc_status"] == "clean" and erc["erc_finding_count"] == 0
    assert 'erc.missing_tie:["bias"]' in erc["erc_coverage"]["checked"]

    code, report = _json(_argv(layout, spec, "--tap-connect-to", "li1"), capsys)
    assert code == 0 and report["status"] == "pass"
    assert report["tap_connect_to"] == "li1"
    assert report["tap_connect_to_source"] == "option"
    (island,) = report["islands"]
    assert island["tap_count"] == 1
    assert island["unfiltered_tap_count"] == 1
    assert island["role_touching_tap_count"] == 1
    # The tap ends at x = 2 and the diffusion at x = 9, on the same row.
    upper = report["measurement"]["measured_max_distance_um"]
    assert report["measurement"]["lower_bound_um"] <= 7.0 <= upper < 7.1


@pytest.mark.parametrize(
    ("gate_name", "via_name"),
    [("poly", None), ("poly", "tap"), ("tap", "mcon"), ("poly", "met1_label")],
)
def test_erc_layer_names_do_not_conflict_with_extraction(
    tmp_path, capsys, gate_name, via_name
):
    layout = _layout(tmp_path, [(0, "VSS")])
    gate, *metals = _ERC_SPEC["stackup"]
    via = _UNNAMED_VIA if via_name is None else {**_UNNAMED_VIA, "name": via_name}
    spec = _spec(tmp_path, stackup=[{**gate, "name": gate_name}, *metals], vias=[via])
    assert main(["erc", "--validate-spec", spec, "--format", "json"]) == 0
    capsys.readouterr()

    code, report = _json(_argv(layout, spec, "--tap-connect-to", "li1"), capsys)
    assert code == 0
    assert report["islands"][0]["tap_count"] == 1
    assert report["tap_connect_to"] == "li1"


def test_net_filter_still_ignores_extra_via_metadata(tmp_path, capsys):
    layout = _layout(tmp_path, [(0, "VSS")])
    via = {**_ERC_SPEC["vias"][0], "resistance_ohm": 1.0}
    spec = _spec(tmp_path, vias=[via])
    assert main(["erc", "--validate-spec", spec, "--format", "json"]) == 1
    assert "unknown field 'vias[0].resistance_ohm'" in capsys.readouterr().err

    code, report = _json(_argv(layout, spec, "--tap-connect-to", "li1"), capsys)
    assert code == 0 and report["islands"][0]["tap_count"] == 1


@pytest.mark.parametrize(
    ("vias", "message"),
    [
        ("mcon", "'vias' must be an array"),
        ([None], "vias[0] must be a JSON object"),
        ([{"layer": "67/44"}], "vias[0] missing 'between'"),
        (
            [_UNNAMED_VIA, {**_UNNAMED_VIA, "name": "via0"}],
            "duplicate via/stackup name 'via0'",
        ),
    ],
)
def test_invalid_vias_are_run_errors(tmp_path, capsys, vias, message):
    layout = _layout(tmp_path, [(0, "VSS")])
    argv = _argv(layout, _spec(tmp_path, vias=vias), "--format", "json")
    code, out = _cli(argv, capsys)
    assert code == 1 and not out.out
    assert message in json.loads(out.err)["error"]["message"]


def test_spec_key_selects_the_role_and_the_option_overrides_it(tmp_path, capsys):
    layout = _layout(tmp_path, [(0, "VSS")])
    spec = _spec(tmp_path, "tap.json", tap_connect_to="li1")

    code, report = _json(_argv(layout, spec), capsys)
    assert code == 0 and report["islands"][0]["tap_count"] == 1
    assert report["tap_connect_to"] == "li1"
    assert report["tap_connect_to_source"] == "net_spec"
    # `klt erc` does not take that key, which is why the option exists.
    assert main(["erc", "--validate-spec", spec, "--format", "json"]) == 1
    assert "unknown field 'tap_connect_to'" in capsys.readouterr().err

    code, report = _json(_argv(layout, spec, "--tap-connect-to", "poly"), capsys)
    assert code == 3
    assert report["tap_connect_to"] == "poly"
    assert report["tap_connect_to_source"] == "option"
    description = report["violations"][0]["description"]
    assert "stackup role 'poly' (--tap-connect-to)" in description


def test_distinct_outcomes_survive_on_a_valid_tap_spec(tmp_path, capsys):
    # The second well holds a diffusion and no tap at all.
    layout = _layout(tmp_path, [(0, "VSS"), (30, None)])
    spec = _spec(tmp_path)
    role = ["--tap-connect-to", "li1"]

    code, report = _json(_argv(layout, spec, *role, net="NOPE"), capsys)
    assert code == 4
    assert (report["status"], report["reason"]) == ("unsupported", "net_not_found")
    assert report["tap_connect_to"] == "li1"

    code, report = _json(_argv(layout, spec, *role, limit="1"), capsys)
    assert code == 3
    assert {v["kind"] for v in report["violations"]} == {"too_far"}
    assert report["islands"][0]["tap_count"] == 1

    code, report = _json(_argv(layout, spec, *role, "--island", "64/20"), capsys)
    assert code == 3
    statuses = {e["index"]: e["status"] for e in report["islands"]}
    assert sorted(statuses.values()) == ["fail", "pass"]
    (violation,) = report["violations"]
    assert statuses[violation["island"]] == "fail"
    # Nothing is drawn there, so there is nothing for the filter to explain.
    assert violation["kind"] == "no_tap"
    assert violation["description"] == _NO_TAP.format(violation["island"])
    empty = report["islands"][violation["island"]]
    assert empty["tap_count"] == 0 and empty["unfiltered_tap_count"] == 0
    assert empty["role_touching_tap_count"] == 0


def test_tap_on_another_net_is_told_apart_from_a_wrong_role(tmp_path, capsys):
    # Both wells have a tap wired up to metal; only the first one's is VSS.
    layout = _layout(tmp_path, [(0, "VSS"), (30, "VDD")])
    spec = _spec(tmp_path)
    argv = _argv(layout, spec, "--island", "64/20")

    code, report = _json([*argv, "--tap-connect-to", "li1"], capsys)
    assert code == 3
    (violation,) = report["violations"]
    other = report["islands"][violation["island"]]
    assert other["tap_count"] == 0
    assert other["unfiltered_tap_count"] == 1
    assert other["role_touching_tap_count"] == 1
    assert violation["description"] == (
        _NO_TAP.format(violation["island"])
        + ": 1 of the 1 tap shape(s) drawn here touch stackup role 'li1' "
        "(--tap-connect-to), but none is wired to net VSS"
    )

    # With the gate-first default neither net reaches a tap, in either well.
    code, report = _json([*argv, "--tap-net", "VDD"], capsys)
    assert code == 3
    assert [v["kind"] for v in report["violations"]] == ["no_tap", "no_tap"]
    for violation in report["violations"]:
        assert "so none reaches any of nets VSS, VDD" in violation["description"]


def test_counts_without_a_net_filter(tmp_path):
    layout = _layout(tmp_path, [(0, "VSS")])
    report = run_tap_distance(layout, "65/20", "65/44", 15)
    assert report["status"] == "pass"
    assert report["tap_connect_to"] is None
    assert report["tap_connect_to_source"] is None
    (island,) = report["islands"]
    assert island["tap_count"] == island["unfiltered_tap_count"] == 1
    assert island["role_touching_tap_count"] is None

    # An island with no subject still reports the same tap counts.
    elsewhere = _layout(tmp_path, [(0, "VSS"), (30, None)])
    report = run_tap_distance(elsewhere, "65/20", "65/44", 15, region_um=(0, 0, 10, 3))
    assert report["status"] == "pass"
    report = run_tap_distance(
        elsewhere, "65/20", "65/44", 15, island="64/20", region_um=(0, 0, 10, 3)
    )
    skipped = next(e for e in report["islands"] if e["status"] == "no_subject")
    assert skipped["tap_count"] == skipped["unfiltered_tap_count"] == 0
    assert skipped["role_touching_tap_count"] is None


def test_spec_alone_does_not_report_a_connection_role(tmp_path, capsys):
    layout = _layout(tmp_path, [(0, "VSS")])
    spec = _spec(tmp_path)
    code, report = _json(_argv(layout, spec, net=None), capsys)
    assert code == 0
    assert report["net_spec"] == spec
    assert report["tap_connect_to"] is None
    assert report["tap_connect_to_source"] is None
    assert report["islands"][0]["tap_count"] == 1
    assert report["islands"][0]["role_touching_tap_count"] is None


def test_empty_taps_stop_before_net_extraction(tmp_path, capsys):
    layout = _layout(tmp_path, [(0, None)])
    argv = _argv(layout, _spec(tmp_path), "--tap-connect-to", "li1")
    code, report = _json(argv, capsys)
    assert code == 4 and report["reason"] == "taps_empty"
    assert report["tap_connect_to"] is None
    assert report["tap_connect_to_source"] is None


def test_role_option_needs_a_tap_net(tmp_path, capsys):
    layout = _layout(tmp_path, [(0, "VSS")])
    argv = _argv(layout, _spec(tmp_path), "--tap-connect-to", "li1", net=None)
    code, out = _cli([*argv, "--format", "json"], capsys)
    assert code == 1 and not out.out
    error = json.loads(out.err)["error"]
    assert error["command"] == "tap-distance"
    assert "--tap-connect-to" in error["message"] and "--tap-net" in error["message"]


def test_role_option_needs_a_spec_and_a_stackup_name(tmp_path, capsys):
    layout = _layout(tmp_path, [(0, "VSS")])
    spec = _spec(tmp_path)

    with pytest.raises(TapDistanceError, match="--tap-connect-to needs --net-spec"):
        run_tap_distance(layout, "65/20", "65/44", 15, tap_connect_to="li1")

    code, out = _cli(_argv(layout, spec, "--tap-connect-to", "met9"), capsys)
    assert code == 1
    assert (
        "--tap-connect-to 'met9' is not a stackup name (stackup: poly, li1, met1)"
        in out.err
    )
    bad = _spec(tmp_path, "bad.json", tap_connect_to="met9")
    with pytest.raises(TapDistanceError, match="tap_connect_to 'met9' is not"):
        run_tap_distance(layout, "65/20", "65/44", 15, tap_nets=["VSS"], net_spec=bad)


def test_help_says_how_the_connection_role_is_chosen(capsys):
    with pytest.raises(SystemExit):
        main(["tap-distance", "--help"])
    help_text = " ".join(capsys.readouterr().out.split())
    assert "--tap-connect-to ROLE" in help_text
    assert "needs --tap-net and --net-spec" in help_text
    assert "Overrides the spec's 'tap_connect_to'" in help_text
    assert "A klt erc spec is accepted as it stands" in help_text
