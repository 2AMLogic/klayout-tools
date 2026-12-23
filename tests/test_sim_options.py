"""Tests for `klt sim`'s solver-option corner axis (`corners.options`, issue #3125).

A tolerance ladder (`.options reltol` rungs) cannot be a `.control` loop --
`.options` cannot be altered from the control language -- so the axis zips
equal-length arrays of numbers by index, sits innermost (below `params`), and
is emitted as one `.options` card per point in the generated deck. Sibling of
`tests/test_sim_params.py`: unit tests need no simulator, the order
measurement runs the real `ngspice -b` and skips without it.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import op_sanity, sim, sim_remote, sim_xyce_refusals

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _expand(corners: dict, exclude: list | None = None) -> list[sim.CornerPoint]:
    return sim.expand_corners(corners, exclude or [])


# --------------------------------------------------------------------------- #
# Expansion, identity, validation
# --------------------------------------------------------------------------- #


def test_two_reltol_rungs_make_two_corners_with_option_suffixed_ids():
    points = _expand({"options": {"reltol": [1e-3, 1e-4]}})
    assert [p.corner_id for p in points] == [
        "default/novdd/27C/options:reltol=0.001",
        "default/novdd/27C/options:reltol=0.0001",
    ]
    assert [p.options for p in points] == [{"reltol": 0.001}, {"reltol": 0.0001}]


def test_names_zip_by_index_and_are_lowercased():
    points = _expand({"options": {"RelTol": [1e-3, 1e-4], "itl4": [10, 100]}})
    assert [p.options for p in points] == [
        {"itl4": 10, "reltol": 0.001},
        {"itl4": 100, "reltol": 0.0001},
    ]


def test_options_axis_is_innermost_below_params():
    points = _expand(
        {
            "temperature_c": [27, 85],
            "params": {"r": [1, 2]},
            "options": {"reltol": [1e-3, 1e-4]},
        }
    )
    assert [p.corner_id for p in points[:4]] == [
        "default/novdd/27C/params:r=1/options:reltol=0.001",
        "default/novdd/27C/params:r=1/options:reltol=0.0001",
        "default/novdd/27C/params:r=2/options:reltol=0.001",
        "default/novdd/27C/params:r=2/options:reltol=0.0001",
    ]
    assert len(points) == 8


def test_omitted_or_empty_options_preserve_legacy_ids_and_slugs():
    legacy = _expand({"temperature_c": [27, 85]})
    for corners in (
        {"temperature_c": [27, 85], "options": {}},
        {"temperature_c": [27, 85], "options": None},
    ):
        points = _expand(corners)
        assert [p.corner_id for p in points] == [p.corner_id for p in legacy]
        assert [p.slug for p in points] == [p.slug for p in legacy]
        assert all(p.options == {} for p in points)


def test_slug_is_hashed_and_distinguishes_close_values():
    a, b = _expand({"options": {"reltol": [1e-4, 1.0000000000000002e-4]}})
    assert a.slug != b.slug
    assert "_params_" in a.slug and "/" not in a.slug and "=" not in a.slug
    both = _expand({"params": {"r": [1]}, "options": {"reltol": [1e-4]}})[0]
    assert both.slug.startswith("default_novdd_27C_params_")
    assert both.slug != _expand({"params": {"r": [1]}})[0].slug


def test_mc_suffix_follows_options():
    points, _ = sim._expand_monte_carlo(
        _expand({"options": {"reltol": [1e-3, 1e-4]}}),
        {"n": 2, "seed": 3, "vary": "both"},
    )
    assert points[0].corner_id == "default/novdd/27C/options:reltol=0.001/mc0"
    assert all(p.options for p in points)
    assert len({p.slug for p in points}) == len(points)


@pytest.mark.parametrize(
    ("options", "message"),
    [
        ("reltol", "must be an object"),
        ({"bogus": [1]}, "not a supported numeric solver option"),
        ({"method": [1]}, "not a supported numeric solver option"),
        ({"reltol": []}, "nonempty array"),
        ({"reltol": 1e-3}, "nonempty array"),
        ({"reltol": [True]}, "finite number"),
        ({"reltol": ["1e-3"]}, "finite number"),
        ({"reltol": [float("nan")]}, "finite number"),
        ({"reltol": [1e-3, 1e-4], "abstol": [1e-12]}, "same length"),
        ({"reltol": [1e-3, 1e-3]}, "twice"),
        ({"reltol": [1e-3], "RELTOL": [1e-4]}, "more than once"),
    ],
)
def test_malformed_options_are_rejected(options, message):
    with pytest.raises(sim.SimError, match=message):
        _expand({"options": options})


def test_allow_list_covers_the_documented_minimum():
    for name in ("reltol", "abstol", "vntol", "itl1", "itl2", "itl3", "itl4", "gmin"):
        assert name in sim.CORNER_OPTION_NAMES


@pytest.mark.parametrize(
    "options",
    [
        {"reltol": [0.5]},
        {"seed": [7, 8]},
        {"bogus": ["x"]},
        {"RelTol": [0.5], "abstol": [1e-12]},
    ],
)
def test_units_refuse_a_declared_options_axis(options):
    """Issue #10685: the units branch returned before it read ``corners.options``,
    so the axis was dropped without a word and the run reported ``pass``."""
    with pytest.raises(
        sim.SimError,
        match=r"corners\.units cannot be combined with corners\.options"
        r".*ngspice_options",
    ):
        _expand({"units": [{}], "options": options})


@pytest.mark.parametrize(
    "corners",
    [
        {"units": [{"process": "tt"}, {"temperature_c": 85}]},
        {"units": [{"process": "tt"}, {"temperature_c": 85}], "options": {}},
        {"units": [{"process": "tt"}, {"temperature_c": 85}], "options": None},
    ],
    ids=["alone", "empty-map", "null"],
)
def test_units_alone_or_with_an_empty_options_map_expand_as_before(corners):
    points = _expand(corners)
    assert [p.corner_id for p in points] == ["tt/novdd/27C", "default/novdd/85C"]
    assert [p.options for p in points] == [{}, {}]


# --------------------------------------------------------------------------- #
# exclude
# --------------------------------------------------------------------------- #


def test_exclude_options_selects_a_rung():
    points = _expand(
        {"temperature_c": [27, 85], "options": {"reltol": [1e-3, 1e-4]}},
        [{"temperature_c": 85, "options": {"reltol": 1e-4}}],
    )
    assert [p.corner_id for p in points] == [
        "default/novdd/27C/options:reltol=0.001",
        "default/novdd/27C/options:reltol=0.0001",
        "default/novdd/85C/options:reltol=0.001",
    ]


def test_exclude_unknown_option_name_is_rejected():
    with pytest.raises(sim.SimError, match="not a corners.options option"):
        _expand({"options": {"reltol": [1e-3]}}, [{"options": {"abstol": 1e-12}}])
    with pytest.raises(sim.SimError, match="not a corners.options option"):
        _expand({}, [{"options": {"reltol": 1e-3}}])
    with pytest.raises(sim.SimError, match="must be an object"):
        _expand({"options": {"reltol": [1e-3]}}, [{"options": 1}])


# --------------------------------------------------------------------------- #
# Wire, report, engine refusals
# --------------------------------------------------------------------------- #


def test_wire_round_trip_preserves_options():
    points, _ = sim._expand_monte_carlo(
        _expand({"params": {"r": [1]}, "options": {"reltol": [1e-3, 1e-4]}}),
        {"n": 2, "seed": 3, "vary": "both"},
    )
    back = sim._corner_points_from_wire(
        json.loads(json.dumps(sim._corner_points_to_wire(points)))
    )
    assert [p.corner_id for p in back] == [p.corner_id for p in points]
    assert [p.options for p in back] == [p.options for p in points]


def test_wire_omits_the_field_without_options_and_revalidates_it():
    (point,) = _expand({})
    assert "options" not in sim._corner_points_to_wire([point])[0]
    wire = sim._corner_points_to_wire(_expand({"options": {"reltol": [1e-3]}}))
    wire[0]["options"] = {"method": 1}
    with pytest.raises(sim.SimError, match="not a supported"):
        sim._corner_points_from_wire(wire)


def test_unrun_corner_report_carries_options():
    (point,) = _expand({"options": {"reltol": [1e-4]}})
    report = sim_remote._unrun_corner_report(point, [], "lost_shard")
    assert report["options"] == {"reltol": 0.0001}
    (legacy,) = _expand({})
    assert "options" not in sim_remote._unrun_corner_report(legacy, [], "lost_shard")


def test_xyce_refuses_an_options_axis():
    with pytest.raises(sim.SimError, match="corners.options"):
        sim_xyce_refusals.enforce_support_boundary(
            engine="xyce",
            backend="local",
            corners_spec={"options": {"reltol": [1e-3]}},
            monte_carlo_declared=False,
            fail_fast_probe=False,
        )


def _legacy_corner(point: sim.CornerPoint) -> dict:
    return {
        "corner_id": point.corner_id.split("/options:")[0],
        "status": "pass",
        "diagnostics": [],
    }


def _honest_corner(point: sim.CornerPoint) -> dict:
    return {
        "corner_id": point.corner_id,
        "options": dict(point.options),
        "status": "pass",
        "diagnostics": [],
    }


def test_updated_worker_echo_is_accepted():
    points = _expand({"options": {"reltol": [1e-3, 1e-4]}})
    sim._require_options_echo(points, [_honest_corner(p) for p in points])


def test_worker_that_drops_the_axis_cannot_return_a_compatible_pass():
    points = _expand({"options": {"reltol": [1e-3, 1e-4]}})
    with pytest.raises(sim.SimError) as raised:
        sim._require_options_echo(points, [_legacy_corner(p) for p in points])
    assert raised.value.code == sim.OPTIONS_UNSUPPORTED_WORKER_CODE


def test_requests_without_options_and_local_backends_are_never_gated():
    points = _expand({"temperature_c": [27, 85]})
    sim._require_options_echo(points, [_legacy_corner(p) for p in points])
    opt_points = _expand({"options": {"reltol": [1e-3]}})
    sim._require_options_echo(
        opt_points, [_legacy_corner(p) for p in opt_points], backend="local"
    )


def test_op_sanity_refuses_an_options_axis():
    (point,) = _expand({"options": {"reltol": [1e-3]}})
    with pytest.raises(op_sanity.OpSanityError, match="corners.options"):
        op_sanity._refuse_param_axis(point)


# --------------------------------------------------------------------------- #
# Deck emission and the measured injection order
# --------------------------------------------------------------------------- #


def _write_deck(tmp_path: Path, point: sim.CornerPoint, **kwargs) -> list[str]:
    deck = tmp_path / "deck.spice"
    sim._write_corner_deck(
        deck_path=str(deck),
        netlist_path=str(tmp_path / "body.spice"),
        models_lib=None,
        point=point,
        analysis={"kind": "op", "args": ""},
        measurements_spec=[],
        raw_path=None,
        **kwargs,
    )
    return deck.read_text().splitlines()


def test_decks_of_two_rungs_differ_only_by_the_options_card(tmp_path):
    first, second = _expand({"options": {"reltol": [1e-3, 1e-4]}})
    a = _write_deck(tmp_path, first)
    b = _write_deck(tmp_path, second)
    assert [x for x in a if x not in b] == [".options reltol=0.001"]
    assert [x for x in b if x not in a] == [".options reltol=0.0001"]
    assert len(a) == len(b)
    # Ahead of the body include and of the control block.
    assert a.index(".options reltol=0.001") < a.index(f".include {tmp_path}/body.spice")


def test_deck_without_options_is_unchanged(tmp_path):
    (point,) = _expand({})
    assert not any(line.startswith(".options") for line in _write_deck(tmp_path, point))


def test_options_card_precedes_request_level_ngspice_options(tmp_path):
    (point,) = _expand({"options": {"reltol": [1e-4], "itl4": [100]}})
    lines = _write_deck(tmp_path, point, ngspice_options={"reltol": 1e-2})
    assert ".options itl4=100 reltol=0.0001" in lines
    assert lines.index(".options itl4=100 reltol=0.0001") < lines.index(
        ".options reltol=0.01"
    )


@_SKIP_NO_NGSPICE
def test_real_ngspice_corner_card_wins_over_body_and_request_options(tmp_path):
    """Measured, not assumed: ngspice honors the FIRST `.options` card that
    sets a name, so the generated card (ahead of the `.include`) beats a
    body-level `.options reltol=` and `options.ngspice_options`."""
    (tmp_path / "body.spice").write_text("V1 in 0 1\nR1 in 0 1k\n.options reltol=0.5\n")
    (point,) = _expand({"options": {"reltol": [1e-4]}})
    lines = _write_deck(tmp_path, point, ngspice_options={"reltol": 0.25})
    # Report the effective option from inside the run.
    lines.insert(lines.index("quit"), "echo EFFECTIVE_RELTOL=$reltol")
    deck = tmp_path / "probe.spice"
    deck.write_text("\n".join(lines) + "\n")
    out = subprocess.run(
        ["ngspice", "-b", str(deck)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=tmp_path,
    ).stdout
    effective = [x for x in out.splitlines() if x.startswith("EFFECTIVE_RELTOL=")]
    assert effective and float(effective[0].split("=", 1)[1]) == pytest.approx(1e-4)

    # Control: without the corner axis the body-level card is the one in force.
    (plain,) = _expand({})
    base = _write_deck(tmp_path, plain, ngspice_options={"reltol": 0.25})
    base.insert(base.index("quit"), "echo EFFECTIVE_RELTOL=$reltol")
    deck.write_text("\n".join(base) + "\n")
    out = subprocess.run(
        ["ngspice", "-b", str(deck)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=tmp_path,
    ).stdout
    effective = [x for x in out.splitlines() if x.startswith("EFFECTIVE_RELTOL=")]
    assert float(effective[0].split("=", 1)[1]) == pytest.approx(0.5)


@_SKIP_NO_NGSPICE
def test_real_ngspice_run_sim_reports_each_rung(tmp_path):
    (tmp_path / "body.spice").write_text("V1 in 0 1\nR1 in 0 1k\n")
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "netlist": "body.spice",
                "analysis": {"kind": "op", "args": ""},
                "measurements": [{"name": "i1", "expr": "i(v1)", "unit": "A"}],
                "corners": {"options": {"reltol": [1e-3, 1e-4]}},
                "backend": "local",
            }
        )
    )
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "a"))
    assert report["status"] == "pass", [c["diagnostics"] for c in report["corners"]]
    assert [c["options"] for c in report["corners"]] == [
        {"reltol": 0.001},
        {"reltol": 0.0001},
    ]
    assert [c["corner_id"] for c in report["corners"]] == [
        "default/novdd/27C/options:reltol=0.001",
        "default/novdd/27C/options:reltol=0.0001",
    ]


# --------------------------------------------------------------------------- #
# The `seed` rung (issue #9014): a client-owned sample-seed list on the axis
# --------------------------------------------------------------------------- #


def test_seed_axis_makes_one_corner_per_seed_with_integer_option_ids():
    points = _expand({"options": {"seed": [101, 202, 303]}})
    assert [p.corner_id for p in points] == [
        "default/novdd/27C/options:seed=101",
        "default/novdd/27C/options:seed=202",
        "default/novdd/27C/options:seed=303",
    ]
    assert [p.options for p in points] == [{"seed": 101}, {"seed": 202}, {"seed": 303}]


@pytest.mark.parametrize("seed", [1, 2147483647, 101.0])
def test_seed_accepts_exactly_the_range_ngspice_honors(seed):
    """Measured on ngspice-47: `.options seed=` is honored from 1 through
    2147483647; `0`, a negative or a larger value is skipped with a warning
    and the run stays on ngspice's default (unseeded) stream."""
    (point,) = _expand({"options": {"seed": [seed]}})
    assert point.options == {"seed": int(seed)}
    assert point.corner_id == f"default/novdd/27C/options:seed={int(seed)}"


@pytest.mark.parametrize("seed", [0, -1, 2147483648, 2**40, 1.5])
def test_seed_outside_that_range_is_rejected(seed):
    with pytest.raises(sim.SimError, match="1 through 2147483647") as raised:
        _expand({"options": {"seed": [seed]}})
    assert "corners.options.seed[0]" in str(raised.value)


@pytest.mark.parametrize("seed", [True, "101", None])
def test_seed_that_is_not_a_number_is_rejected(seed):
    with pytest.raises(sim.SimError, match="finite number") as raised:
        _expand({"options": {"seed": [seed]}})
    assert "corners.options.seed[0]" in str(raised.value)


def test_only_seed_demands_an_integer():
    (point,) = _expand({"options": {"reltol": [1.5e-3], "itl4": [10.5]}})
    assert point.options == {"itl4": 10.5, "reltol": 0.0015}


def test_seed_zips_by_index_and_duplicate_seeds_are_refused():
    points = _expand({"options": {"seed": [101, 202], "reltol": [1e-3, 1e-4]}})
    assert [p.options for p in points] == [
        {"reltol": 0.001, "seed": 101},
        {"reltol": 0.0001, "seed": 202},
    ]
    assert points[0].corner_id == "default/novdd/27C/options:reltol=0.001,seed=101"
    with pytest.raises(sim.SimError, match="row 'seed=101' twice"):
        _expand({"options": {"seed": [101, 101]}})


def test_exclude_options_can_drop_one_seed():
    points = _expand({"options": {"seed": [101, 202]}}, [{"options": {"seed": 101}}])
    assert [p.corner_id for p in points] == ["default/novdd/27C/options:seed=202"]


def test_seed_deck_card_is_an_integer_ahead_of_the_body(tmp_path):
    for point in _expand({"options": {"seed": [101, 2147483647]}}):
        lines = _write_deck(tmp_path, point)
        card = f".options seed={point.options['seed']}"
        assert card in lines
        assert lines.index(card) < lines.index(f".include {tmp_path}/body.spice")


def test_wire_revalidates_the_seed_range():
    wire = sim._corner_points_to_wire(_expand({"options": {"seed": [101]}}))
    assert wire[0]["options"] == {"seed": 101}
    wire[0]["options"] = {"seed": 0}
    with pytest.raises(
        sim.SimError, match=r"request\._explicit_points\[\]\.options\.seed"
    ):
        sim._corner_points_from_wire(wire)


_AGAUSS_BODY = "V1 in 0 1\nR1 in 0 {agauss(1k,100,3)}\n"


def _request_with(tmp_path: Path, body: str | None = None, **extra) -> Path:
    (tmp_path / "body.spice").write_text(body or "V1 in 0 1\nR1 in 0 1k\n")
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "op", "args": ""},
        "backend": "local",
        **extra,
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path


def test_dry_run_lists_one_unit_per_seed(tmp_path):
    request = _request_with(tmp_path, corners={"options": {"seed": [101, 202, 303]}})
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / "a"), dry_run=True)
    assert report["unit_count"] == 3
    assert [unit["corner_id"] for unit in report["units"]] == [
        "default/novdd/27C/options:seed=101",
        "default/novdd/27C/options:seed=202",
        "default/novdd/27C/options:seed=303",
    ]
    assert not (tmp_path / "a").exists()


@pytest.mark.parametrize("name", ["seed", "SEED"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_seed_axis_is_refused_with_monte_carlo_before_any_corner_runs(
    tmp_path, name, dry_run
):
    request = _request_with(
        tmp_path,
        corners={"options": {name: [101, 202]}},
        monte_carlo={"n": 2, "seed": 3, "vary": "both"},
    )
    with pytest.raises(sim.SimError, match=r"corners\.options\.seed.*monte_carlo"):
        sim.run_sim(str(request), artifacts_dir=str(tmp_path / "a"), dry_run=dry_run)
    assert not (tmp_path / "a").exists()


def test_monte_carlo_expansion_refuses_only_a_swept_seed():
    spec = {"n": 2, "seed": 3, "vary": "both"}
    plain = _expand({"options": {"reltol": [1e-3]}})
    assert len(sim._expand_monte_carlo(plain, spec)[0]) == 2
    with pytest.raises(sim.SimError, match=r"corners\.options\.seed.*monte_carlo"):
        sim._expand_monte_carlo(_expand({"options": {"seed": [101]}}), spec)


@pytest.mark.parametrize("dry_run", [False, True])
def test_units_with_options_is_refused_before_any_corner_runs(tmp_path, dry_run):
    """The issue's reproduction: ngspice reports one passing corner with no
    ``options`` on it, so the refused request must leave no artifact directory."""
    request = _request_with(
        tmp_path,
        corners={"units": [{}], "options": {"reltol": [0.5]}},
        measurements=[{"name": "i", "expr": "i(v1)"}],
    )
    with pytest.raises(
        sim.SimError, match=r"corners\.units cannot be combined with corners\.options"
    ):
        sim.run_sim(str(request), artifacts_dir=str(tmp_path / "a"), dry_run=dry_run)
    assert not (tmp_path / "a").exists()


@_SKIP_NO_NGSPICE
def test_real_ngspice_swept_seed_pins_the_random_stream(tmp_path):
    """Measured, not assumed: the swept card replays each corner's own
    stream run after run, and two fixed seeds disagree for this fixture.
    Unseeded draws are not compared: two of them may coincide (#10351)."""
    measurement = [{"name": "i1", "expr": "i(v1)", "unit": "A"}]

    def draws(name: str, **extra) -> list:
        request = _request_with(
            tmp_path, _AGAUSS_BODY, measurements=measurement, **extra
        )
        report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / name))
        return [c["measurements"][0]["value"] for c in report["corners"]]

    seeded = {"corners": {"options": {"seed": [1, 2]}}}
    first = draws("a1", **seeded)
    assert first == draws("a2", **seeded)
    assert first[0] != first[1]
