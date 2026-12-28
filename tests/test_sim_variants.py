"""Issue #3252: ``corners.variants`` -- named, correlated source arrangements
crossed with the process x supply_v x temperature axes.

Also issue #10430: a variant source that resolves to a non-finite number is
refused through the CLI -- exit 1, empty stdout, one strictly parseable error
envelope naming the variant, the source and the value -- under ``--dry-run``
and before any corner is dispatched.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.subprocess_fakes import _stub_subprocess_run
from klayout_tools import sim, sim_xyce_refusals
from klayout_tools.cli import main


def _variants():
    return [
        {"name": "low", "sources": {"va": 1.0, "vb": "va"}},
        {"name": "high", "sources": {"va": 1.8, "vb": 3.3}},
    ]


def test_no_variants_is_unchanged():
    points = sim.expand_corners({"process": ["tt"], "temperature_c": [27]}, [])
    assert [p.corner_id for p in points] == ["tt/novdd/27C"]
    assert points[0].variant is None


def test_variants_cross_axes_with_unique_ids():
    points = sim.expand_corners(
        {"process": ["tt", "ss"], "variants": _variants(), "temperature_c": [27, 85]},
        [],
    )
    ids = [p.corner_id for p in points]
    assert len(points) == 8 and len(set(ids)) == 8
    assert len({p.slug for p in points}) == 8
    assert ids[0] == "tt/va=1.000_vb=1.000V/27C/@low"
    assert points[0].supply_v == {"va": 1.0, "vb": 1.0}
    assert points[2].supply_v == {"va": 1.8, "vb": 3.3}


def test_expression_resolution_order_independent_and_arithmetic():
    resolved = sim._parse_variants(
        [{"name": "x", "sources": {"b": "a*0.5 + (a - 0.2)", "a": 2}}]
    )
    assert resolved == [("x", {"b": pytest.approx(1.0 + 1.8), "a": 2.0})]


@pytest.mark.parametrize(
    "sources, fragment",
    [
        ({"a": "b", "b": "a"}, "cyclic"),
        ({"a": "nope + 1"}, "unknown source name 'nope'"),
        ({"a": "1 +"}, "unexpected end"),
        ({"a": "__import__('os')"}, "cannot parse"),
        ({"a": True}, "number or an arithmetic"),
        ({"a": 1, "b": "a/0"}, "division by zero"),
    ],
)
def test_bad_expressions_rejected_naming_offender(sources, fragment):
    with pytest.raises(sim.SimError) as err:
        sim._parse_variants([{"name": "v", "sources": sources}])
    assert fragment in str(err.value)
    assert "'v'" in str(err.value)


def test_slug_collisions_rejected():
    with pytest.raises(sim.SimError, match="artifact slug"):
        sim._parse_variants(
            [{"name": "a.b", "sources": {"a": 1}}, {"name": "apb", "sources": {"a": 2}}]
        )
    with pytest.raises(sim.SimError, match="artifact slug"):
        sim._parse_variants(
            [{"name": "a-b", "sources": {"a": 1}}, {"name": "anb", "sources": {"a": 2}}]
        )


def test_variants_cannot_combine_with_units():
    spec = {"units": [{"temperature_c": 27}], "variants": _variants()}
    with pytest.raises(
        sim.SimError, match="corners.units cannot be combined with corners.variants"
    ):
        sim.expand_corners(spec, [])


def test_duplicate_and_empty_rejected():
    with pytest.raises(sim.SimError, match="duplicate name 'v'"):
        sim._parse_variants(
            [{"name": "v", "sources": {"a": 1}}, {"name": "v", "sources": {"a": 2}}]
        )
    with pytest.raises(sim.SimError, match="non-empty array"):
        sim._parse_variants([])
    with pytest.raises(sim.SimError, match="sources must be"):
        sim._parse_variants([{"name": "v", "sources": {}}])
    with pytest.raises(sim.SimError, match="name must be"):
        sim._parse_variants([{"name": "a/b", "sources": {"a": 1}}])


def test_variant_overrides_matching_supply_v_key():
    points = sim.expand_corners(
        {
            "supply_v": {"va": [1.2, 1.5], "vc": [5.0, 6.0]},
            "variants": [{"name": "t", "sources": {"va": 0.9}}],
        },
        [],
    )
    assert [p.supply_v for p in points] == [
        {"va": 0.9, "vc": 5.0},
        {"va": 0.9, "vc": 6.0},
    ]


def test_variant_override_collapsing_two_rungs_to_one_id_is_refused():
    # Issue #5870: with every rung overridden to the same values the two
    # declared points resolve to one corner_id -- they would share one
    # artifact directory and one simulation would be mis-attributed to
    # both -- so the expansion refuses the grid instead of silently
    # returning the twin points it used to.
    with pytest.raises(sim.SimError, match="point 1 duplicates point 0"):
        sim.expand_corners(
            {
                "supply_v": {"va": [1.2, 1.5], "vc": [5.0, 5.0]},
                "variants": [{"name": "t", "sources": {"va": 0.9}}],
            },
            [],
        )


def test_exclude_matches_on_variant():
    points = sim.expand_corners({"variants": _variants()}, [{"variant": "high"}])
    assert [p.variant for p in points] == ["low"]


def test_wire_round_trip_with_and_without_variant():
    points = sim.expand_corners({"variants": _variants()}, [])
    wire = json.loads(json.dumps(sim._corner_points_to_wire(points)))
    restored = sim._corner_points_from_wire(wire)
    assert [p.corner_id for p in restored] == [p.corner_id for p in points]
    assert [p.supply_v for p in restored] == [p.supply_v for p in points]

    for entry in wire:  # an older payload has no `variant` key at all
        entry.pop("variant")
    legacy = sim._corner_points_from_wire(wire)
    assert [p.variant for p in legacy] == [None, None]


def test_alter_lines_are_per_variant():
    points = sim.expand_corners({"variants": _variants()}, [])
    kwargs = dict(
        analysis={"kind": "op", "args": ""},
        measurements_spec=[],
        raw_path=None,
        osdi_preload=(),
    )
    low = sim._corner_deck_control_lines(point=points[0], **kwargs)
    high = sim._corner_deck_control_lines(point=points[1], **kwargs)
    assert "alter vb=1.0" in low and "alter vb=3.3" in high


def test_monte_carlo_samples_keep_variant_ids_distinct():
    points = sim.expand_corners({"variants": _variants()}, [])
    sampled, _ = sim._expand_monte_carlo(
        points, {"n": 2, "seed": 1, "vary": "mismatch"}
    )
    ids = [p.corner_id for p in sampled]
    assert len(set(ids)) == 4 and ids[0].endswith("/@low/mc0")


def test_xyce_refuses_variants():
    with pytest.raises(sim.SimError, match="alter"):
        sim_xyce_refusals.enforce_support_boundary(
            engine="xyce",
            backend="local",
            corners_spec={"variants": _variants()},
            monte_carlo_declared=False,
            fail_fast_probe=False,
        )


# --------------------------------------------------------------------------- #
# A source that resolves to a non-finite number (issue #10430)
# --------------------------------------------------------------------------- #

#: ``id -> (the value as declared, what the refusal names as ``got``)``. The
#: request loader takes the bare literals, and an expression evaluates to them.
_NON_FINITE_SOURCES = {
    "NaN": (float("nan"), float("nan")),
    "Infinity": (float("inf"), float("inf")),
    "-Infinity": (float("-inf"), float("-inf")),
    "huge-int": (10**400, 10**400),
    "expr-1e999": ("1e999", float("inf")),
    "expr-inf-minus-inf": ("1e999 - 1e999", float("nan")),
    "expr-1e308-times-10": ("1e308 * 10", float("inf")),
}
_NON_FINITE_IDS = list(_NON_FINITE_SOURCES)
_NON_FINITE_VALUES = list(_NON_FINITE_SOURCES.values())

#: A divider whose ``Vdd`` source is the one a variant's ``vdd`` key alters.
_BODY = (
    ".param vdd=1.8\nVdd vdd 0 DC {vdd}\nR1 vdd out {1k*corner_scale}\n"
    "R2 out 0 1k\nC1 out 0 1n\n"
)
_LIB = ".lib tt\n.param corner_scale=1.0\n.endl tt\n"


@pytest.fixture(autouse=True)
def _host_independent(monkeypatch):
    """A worker's exported backend must not steer a CLI-level test."""
    monkeypatch.delenv(sim.BACKEND_ENV, raising=False)


def _refusal_message(got) -> str:
    return f"corners.variants['a'].sources['vdd'] must be finite (got {got!r})"


def _variant_request(path: Path, source) -> str:
    """A one-corner request whose single variant declares ``source`` for
    ``vdd``. ``json.dumps`` spells a non-finite float as the bare token."""
    (path.parent / "body.spice").write_text(_BODY, encoding="utf-8")
    (path.parent / "corner.lib").write_text(_LIB, encoding="utf-8")
    request = {
        "netlist": "body.spice",
        "models": {"lib": "corner.lib"},
        "corners": {
            "process": ["tt"],
            "variants": [{"name": "a", "sources": {"vdd": source}}],
        },
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "measurements": [
            {
                "name": "vout",
                "spice": ".meas tran vout FIND v(out) AT=1u",
                "unit": "V",
            }
        ],
    }
    path.write_text(json.dumps(request), encoding="utf-8")
    return str(path)


def _refuse_constant(token: str) -> None:
    raise ValueError(f"non-standard JSON literal {token}")


def _refusal(capsys, argv: list[str]) -> str:
    """The ``error.message`` of a ``klt sim`` that exited 1 with nothing on
    stdout and exactly one error envelope, strictly parseable, on stderr."""
    assert main(argv) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "Traceback" not in captured.err
    envelope = json.loads(captured.err, parse_constant=_refuse_constant)
    assert envelope["schema_version"] == 1
    assert envelope["error"]["command"] == "sim"
    return envelope["error"]["message"]


@pytest.mark.parametrize(("source", "got"), _NON_FINITE_VALUES, ids=_NON_FINITE_IDS)
def test_non_finite_source_refused_naming_variant_source_and_value(source, got):
    with pytest.raises(sim.SimError) as err:
        sim._parse_variants([{"name": "a", "sources": {"vdd": source}}])
    assert str(err.value) == _refusal_message(got)


@pytest.mark.parametrize(
    "sources",
    [
        {"avdd": float("nan"), "vdd": "avdd * 2"},
        {"vdd": "avdd * 2", "avdd": float("nan")},
    ],
)
def test_non_finite_source_is_named_over_the_expression_referencing_it(sources):
    """Whichever key is resolved first, the refusal names the source that
    holds the value, not the expression that reached it."""
    with pytest.raises(sim.SimError) as err:
        sim._parse_variants([{"name": "a", "sources": sources}])
    assert str(err.value) == (
        "corners.variants['a'].sources['avdd'] must be finite (got nan)"
    )


def test_expression_that_overflows_is_refused_naming_itself():
    """Each operand is finite; only their product is not."""
    with pytest.raises(sim.SimError) as err:
        sim._parse_variants([{"name": "a", "sources": {"a": 1e308, "b": "a * 10"}}])
    assert (
        str(err.value) == "corners.variants['a'].sources['b'] must be finite (got inf)"
    )


@pytest.mark.parametrize(
    ("sources", "fragment"),
    [
        ({"a": True}, "must be a number or an arithmetic expression string"),
        ({"a": "a"}, "cyclic"),
        ({"a": "nope + 1e999"}, "unknown source name 'nope'"),
        ({"a": "1e999 / 0"}, "division by zero"),
        ({"a": "1e999 +"}, "unexpected end"),
    ],
)
def test_refusals_that_predate_the_finite_rule_keep_their_wording(sources, fragment):
    with pytest.raises(sim.SimError) as err:
        sim._parse_variants([{"name": "a", "sources": sources}])
    assert fragment in str(err.value)
    assert "must be finite" not in str(err.value)


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
@pytest.mark.parametrize(("source", "got"), _NON_FINITE_VALUES, ids=_NON_FINITE_IDS)
def test_dry_run_refuses_a_non_finite_variant_source(tmp_path, capsys, source, got):
    path = _variant_request(tmp_path / "request.json", source)
    argv = ["sim", path, "--dry-run", "--format", "json"]
    assert _refusal(capsys, argv) == _refusal_message(got)


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
@pytest.mark.parametrize(("source", "got"), _NON_FINITE_VALUES, ids=_NON_FINITE_IDS)
def test_local_run_refuses_a_non_finite_variant_source_before_any_corner_starts(
    tmp_path, capsys, monkeypatch, source, got
):
    """``alter vdd=nan`` never reaches the deck: a corner used to run under
    the netlist's own supply and be graded ``pass`` as if the variant applied."""

    def unexpected(*args, **kwargs):
        pytest.fail("a corner was dispatched")

    monkeypatch.setattr(sim, "_run_corner", unexpected)
    _stub_subprocess_run(monkeypatch)
    path = _variant_request(tmp_path / "request.json", source)
    argv = ["sim", path, "--backend", "local", "--format", "json"]
    assert _refusal(capsys, argv) == _refusal_message(got)


@pytest.mark.usefixtures("real_build_identity_git", "bare_name_ngspice_resolution")
@pytest.mark.parametrize(
    ("source", "corner_id"),
    [
        (1.62, "tt/1.620V/27C/@a"),
        (2, "tt/2.000V/27C/@a"),
        (0, "tt/0.000V/27C/@a"),
        (-1.8, "tt/-1.800V/27C/@a"),
        ("0.9 * 2", "tt/1.800V/27C/@a"),
    ],
)
def test_dry_run_keeps_accepting_a_finite_variant_source(
    tmp_path, capsys, source, corner_id
):
    path = _variant_request(tmp_path / "request.json", source)
    assert main(["sim", path, "--dry-run", "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out, parse_constant=_refuse_constant)
    assert report["status"] == "valid"
    assert report["dry_run"] is True
    assert [unit["corner_id"] for unit in report["units"]] == [corner_id]
