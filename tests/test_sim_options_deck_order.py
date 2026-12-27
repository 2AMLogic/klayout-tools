"""Where `klt sim` writes the `corners.options` cards in a corner deck (issue #11398).

Sibling of `tests/test_sim_options.py`, which covers the axis's expansion,
identity and validation. Measured on ngspice-47, not assumed: the solver runs
a numeric tolerance from the LAST `.options` card that sets the name -- the
`option` listing reports that one, while `$reltol` misleadingly echoes the
first -- so the swept solver card follows the `.include`d body and
`options.ngspice_options`, and precedes any retry card. A swept `seed` is the
opposite case: the FIRST `.options seed=` card seeds the random stream, so
that card keeps leading the deck. Unit tests need no simulator; the order
measurements run the real `ngspice -b` and skip without it.
"""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools import sim

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_CURRENT_MEASUREMENT = [{"name": "i1", "expr": "i(v1)", "unit": "A"}]
_KEEP_ARTIFACTS = {"keep_artifacts": True}


def _expand(corners: dict, exclude: list | None = None) -> list[sim.CornerPoint]:
    return sim.expand_corners(corners, exclude or [])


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


# --------------------------------------------------------------------------- #
# The written deck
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


def _run_deck(tmp_path: Path, lines: list[str]) -> str:
    """Run a written deck and ask ngspice, from inside the run, for its own
    `option` listing -- the active solver settings, not the `$reltol` echo."""
    lines = list(lines)
    lines.insert(lines.index("quit"), "option")
    deck = tmp_path / "probe.spice"
    deck.write_text("\n".join(lines) + "\n")
    return subprocess.run(
        ["ngspice", "-b", str(deck)],
        capture_output=True,
        text=True,
        timeout=60,
        cwd=tmp_path,
    ).stdout


def _listed_reltol(text: str) -> float:
    """The `reltol (current)` value of an `option` listing."""
    match = re.search(r"^reltol\s+\(current\)\s*=\s*(\S+)", text, re.MULTILINE)
    assert match, text
    return float(match.group(1))


def test_decks_of_two_rungs_differ_only_by_the_options_card(tmp_path):
    first, second = _expand({"options": {"reltol": [1e-3, 1e-4]}})
    a = _write_deck(tmp_path, first)
    b = _write_deck(tmp_path, second)
    assert [x for x in a if x not in b] == [".options reltol=0.001"]
    assert [x for x in b if x not in a] == [".options reltol=0.0001"]
    assert len(a) == len(b)
    # After the body include, ahead of the control block.
    assert a.index(".options reltol=0.001") > a.index(f".include {tmp_path}/body.spice")
    assert a.index(".options reltol=0.001") < a.index(".control")


def test_deck_without_options_is_unchanged(tmp_path):
    (point,) = _expand({})
    assert not any(line.startswith(".options") for line in _write_deck(tmp_path, point))


def test_options_card_follows_body_and_request_level_ngspice_options(tmp_path):
    """The swept card is the last word on a numeric tolerance: it follows
    the `.include`d body, `.temp` and `options.ngspice_options`."""
    (point,) = _expand({"options": {"reltol": [1e-4], "itl4": [100]}})
    lines = _write_deck(tmp_path, point, ngspice_options={"reltol": 1e-2})
    assert ".options itl4=100 reltol=0.0001" in lines
    swept = lines.index(".options itl4=100 reltol=0.0001")
    assert swept > lines.index(f".include {tmp_path}/body.spice")
    assert swept > lines.index(".temp 27")
    assert swept > lines.index(".options reltol=0.01")


def test_options_card_precedes_the_convergence_retry_card(tmp_path):
    """A retry setting still wins on the retry attempt when its key is swept."""
    (point,) = _expand({"options": {"reltol": [1e-4], "itl4": [100]}})
    retry = sim._convergence_retry_deck_options({"reltol": 0.003, "method": "gear"})
    lines = _write_deck(tmp_path, point, extra_options_card=retry)
    assert lines.index(".options itl4=100 reltol=0.0001") < lines.index(retry)


def test_mixed_point_splits_into_a_leading_seed_card_and_a_trailing_solver_card(
    tmp_path,
):
    (point,) = _expand({"options": {"seed": [101], "reltol": [1e-3], "itl4": [100]}})
    lines = _write_deck(tmp_path, point)
    include = lines.index(f".include {tmp_path}/body.spice")
    cards = [i for i, line in enumerate(lines) if line.startswith(".options")]
    assert [lines[i] for i in cards] == [
        ".options seed=101",
        ".options itl4=100 reltol=0.001",
    ]
    assert cards[0] < include < cards[1]


def test_seed_deck_card_is_an_integer_ahead_of_the_body(tmp_path):
    for point in _expand({"options": {"seed": [101, 2147483647]}}):
        lines = _write_deck(tmp_path, point)
        card = f".options seed={point.options['seed']}"
        assert card in lines
        assert lines.index(card) < lines.index(f".include {tmp_path}/body.spice")


@_SKIP_NO_NGSPICE
def test_real_ngspice_swept_card_is_the_solver_reltol_over_body_and_request(tmp_path):
    """Measured, not assumed (issue #11398): ngspice runs a numeric tolerance
    from the LAST `.options` card that sets it, so the swept card -- after
    the `.include` and `options.ngspice_options` -- is the one in force."""
    (tmp_path / "body.spice").write_text("V1 in 0 1\nR1 in 0 1k\n.options reltol=0.5\n")
    (point,) = _expand({"options": {"reltol": [1e-4]}})
    lines = _write_deck(tmp_path, point, ngspice_options={"reltol": 0.25})
    assert _listed_reltol(_run_deck(tmp_path, lines)) == pytest.approx(1e-4)

    # Control: without the corner axis the fixed request setting (the later
    # card) is in force over the body's.
    (plain,) = _expand({})
    base = _write_deck(tmp_path, plain, ngspice_options={"reltol": 0.25})
    assert _listed_reltol(_run_deck(tmp_path, base)) == pytest.approx(0.25)


@_SKIP_NO_NGSPICE
def test_real_ngspice_retry_card_still_wins_over_a_swept_key(tmp_path):
    """The retry attempt differs from the first: with `reltol` swept, the
    retry card (written after the swept one) is the one in force, together
    with its integration method."""
    (tmp_path / "body.spice").write_text("V1 in 0 1\nR1 in 0 1k\n")
    (point,) = _expand({"options": {"reltol": [1e-4]}})
    first = _run_deck(tmp_path, _write_deck(tmp_path, point))
    assert _listed_reltol(first) == pytest.approx(1e-4)
    assert "Integration Method = TRAP" in first
    retry = sim._convergence_retry_deck_options({"reltol": 0.003, "method": "gear"})
    retried = _run_deck(
        tmp_path, _write_deck(tmp_path, point, extra_options_card=retry)
    )
    assert _listed_reltol(retried) == pytest.approx(0.003)
    assert "Integration Method = GEAR" in retried


_DIODE_BODY = "V1 a 0 0.7\nR1 a in 1k\nD1 in 0 DMOD\n.model DMOD D(is=1e-14 n=1.1)\n"


@_SKIP_NO_NGSPICE
def test_real_ngspice_swept_reltol_moves_a_nonlinear_result(tmp_path):
    """The listing is what the solver does: a looser active `reltol` stops
    the diode's Newton iteration earlier, so the two rungs reach different
    operating points, each the one a deck carrying only that rung reaches --
    over a body-level `.options reltol=` that used to mask both."""
    body = _DIODE_BODY + ".options reltol=1e-2\n"

    def nodes(name: str, rungs: list[float]) -> list[float]:
        request = _request_with(
            tmp_path,
            body,
            measurements=[{"name": "vin", "expr": "v(in)", "unit": "V"}],
            corners={"options": {"reltol": rungs}},
        )
        report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / name))
        assert report["status"] == "pass", [c["diagnostics"] for c in report["corners"]]
        return [c["measurements"][0]["value"] for c in report["corners"]]

    loose, tight = nodes("loose", [1e-1])[0], nodes("tight", [1e-6])[0]
    assert loose != tight
    assert nodes("both", [1e-1, 1e-6]) == [loose, tight]


# --------------------------------------------------------------------------- #
# Through `klt sim`, reading each corner's own log
# --------------------------------------------------------------------------- #

#: The issue's reproduction body: a body-level `.options reltol=` the sweep
#: must beat, and a `.control` block that has ngspice list its active options.
_PROBE_BODY = (
    "V1 in 0 1\nR1 in 0 1k\n.options reltol=0.002\n"
    ".control\nop\necho probe_reltol=$reltol\noption\n.endc\n"
)


def _run_sweep(tmp_path: Path, name: str, body: str, **request_fields) -> list[dict]:
    request = _request_with(
        tmp_path, body, measurements=_CURRENT_MEASUREMENT, **request_fields
    )
    report = sim.run_sim(str(request), artifacts_dir=str(tmp_path / name))
    assert report["status"] == "pass", [c["diagnostics"] for c in report["corners"]]
    return report["corners"]


@_SKIP_NO_NGSPICE
@pytest.mark.parametrize(
    "request_options",
    [{"ngspice_options": {"reltol": 0.005}}, {}],
    ids=["body-and-request-conflict", "body-only-conflict"],
)
def test_real_ngspice_sweep_applies_each_rung_over_body_and_request(
    tmp_path, request_options
):
    """The issue's reproduction, through `klt sim`: against a body-level
    `.options reltol=` (and, in one case, a request-level one too) every
    corner's log shows its own swept rung as the solver's current `reltol`,
    and the report still names the corner and its rung."""
    corners = _run_sweep(
        tmp_path,
        "a",
        _PROBE_BODY,
        corners={"options": {"reltol": [1e-4, 2e-4]}},
        options={**_KEEP_ARTIFACTS, **request_options},
    )
    assert [c["corner_id"] for c in corners] == [
        "default/novdd/27C/options:reltol=0.0001",
        "default/novdd/27C/options:reltol=0.0002",
    ]
    for corner, rung in zip(corners, [1e-4, 2e-4], strict=True):
        assert corner["options"] == {"reltol": rung}
        log = Path(corner["artifacts"]["log"]).read_text()
        assert _listed_reltol(log) == pytest.approx(rung)


@_SKIP_NO_NGSPICE
def test_real_ngspice_without_a_sweep_the_request_setting_beats_the_body(tmp_path):
    """The control: with no sweep the fixed request setting is the later card
    and is the one in force over the body's."""
    (corner,) = _run_sweep(
        tmp_path,
        "a",
        _PROBE_BODY,
        options={**_KEEP_ARTIFACTS, "ngspice_options": {"reltol": 0.005}},
    )
    assert "options" not in corner
    assert _listed_reltol(
        Path(corner["artifacts"]["log"]).read_text()
    ) == pytest.approx(0.005)


_AGAUSS_BODY = "V1 in 0 1\nR1 in 0 {agauss(1k,100,3)}\n"
_LISTING_BODY = ".control\nop\noption\n.endc\n"


@_SKIP_NO_NGSPICE
def test_real_ngspice_mixed_seed_and_reltol_sweep_keeps_the_draws_and_applies_the_rungs(
    tmp_path,
):
    """Seed and solver rungs in one sweep: the draws stay seed-specific and
    repeatable, and each corner's solver runs with its own `reltol` rung.
    Measured on ngspice-47: the first `.options seed=` card is the one that
    seeds the stream, so the swept seed card still leading the deck is what
    keeps a body-level `.options seed=` from displacing it."""
    mixed = {"options": {"seed": [1, 2], "reltol": [1e-3, 1e-4]}}

    def sweep(name: str, body_seed: str = "", **extra) -> list[dict]:
        body = _AGAUSS_BODY + body_seed + _LISTING_BODY
        return _run_sweep(tmp_path, name, body, options=_KEEP_ARTIFACTS, **extra)

    corners = sweep("a1", corners=mixed)
    assert [c["options"] for c in corners] == [
        {"reltol": 1e-3, "seed": 1},
        {"reltol": 1e-4, "seed": 2},
    ]
    assert [
        _listed_reltol(Path(c["artifacts"]["log"]).read_text()) for c in corners
    ] == [pytest.approx(1e-3), pytest.approx(1e-4)]
    values = [c["measurements"][0]["value"] for c in corners]
    assert values[0] != values[1]
    assert values == [c["measurements"][0]["value"] for c in sweep("a2", corners=mixed)]
    # Adding the solver rung to a seed sweep leaves the stream alone, and a
    # body-level seed does not displace the swept one.
    seed_only = {"options": {"seed": [1, 2]}}
    assert values == [
        c["measurements"][0]["value"] for c in sweep("b", corners=seed_only)
    ]
    assert values == [
        c["measurements"][0]["value"]
        for c in sweep("c", ".options seed=101\n", corners=mixed)
    ]
