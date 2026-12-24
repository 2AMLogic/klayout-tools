"""The digital-in-place claim covers transient benches only (issue #10445):
`klt pex --digital-in-place` refuses a run, and a `--dry-run`, in which any
testbench's request states no readable transient stop time, before anything
extracts or simulates. An `ac`, `dc` or `op` request holds a well-formed
`PULSE` card at its initial value, and a request with no single window has
nothing to hold a first edge against, so such a bench cannot be shown to
switch. A mixed suite is therefore two runs, and the last test grades the
citation `docs/cli/signoff.md` documents for it. The shared check's own tests
are `tests/test_pex_digital_in_place_static.py`; the entry-point refusals of
issue #10301 and the end-to-end example stay in
`tests/test_pex_digital_in_place_example.py`.
"""

from __future__ import annotations

import json

import pytest

from helpers.tool_probes import SKIP_NO_NGSPICE as _SKIP_NO_NGSPICE
from klayout_tools.pex import PexError, run_pex
from klayout_tools.pex_dry_run import run_pex_dry_run
from klayout_tools.signoff import build_tier_report
from klayout_tools.signoff_pex_disclosure import REASON_DIGITAL_NOT_IN_PLACE
from test_pex_digital_in_place_example import (
    _PINS,
    _PULSE_CARD,
    _pex,
    _unreachable,
)
from test_pex_digital_in_place_example import (
    example as example,
)
from test_signoff import PEX_PASS_ENVELOPE
from test_signoff_digital_in_place import _BLOCK, _COUPLED, SIGNOFF_DOC

_UNREADABLE = "states no readable transient stop time"
_REQUIREMENT = (
    "requires a scalar `tran` analysis with a readable, finite, positive stop time"
)
_OP_MEASUREMENTS = [
    {
        "name": "output_level",
        "expr": "v(VOUT)",
        "unit": "V",
        "limits": {"min": 0, "max": 2},
    }
]


def _request(example, name, **changes):
    """Write a variant of the example's request under `name`; a `None` value
    drops the key, so a step sequence can replace the scalar analysis."""
    spec = json.loads((example / "pex.request.json").read_text())
    for key, value in changes.items():
        if value is None:
            spec.pop(key, None)
        else:
            spec[key] = value
    path = example / name
    path.write_text(json.dumps(spec))
    return str(path)


def _declared(example, requests):
    """The example's layout and deck over `requests`, with its declaration."""
    args = (str(example / "mixed-signal.gds"), requests, "sky130")
    deck = dict(
        declared_pins=_PINS, digital_in_place_cell="INV", digital_switch_sources=["Vsw"]
    )
    return args, deck


@pytest.mark.parametrize("run", [run_pex_dry_run, run_pex])
@pytest.mark.parametrize(
    ("shape", "card"),
    [
        pytest.param(
            {
                "analysis": {"kind": "ac", "args": "dec 10 1 1g"},
                "measurements": [
                    {
                        "name": "gain",
                        "spice": ".meas ac gain FIND vdb(VOUT) AT=1meg",
                        "unit": "dB",
                    }
                ],
            },
            _PULSE_CARD,
            id="ac",
        ),
        pytest.param(
            {"analysis": {"kind": "op", "args": ""}, "measurements": _OP_MEASUREMENTS},
            _PULSE_CARD,
            id="op",
        ),
        pytest.param(
            {
                "analysis": None,
                "analysis_steps": [
                    {"name": "late", "analysis": {"kind": "tran", "args": "0.05n 200n"}}
                ],
            },
            "Vsw A 0 PULSE(0 1.8 900n 0.5n 0.5n 40n 80n)",
            id="analysis_steps",
        ),
    ],
)
def test_a_bench_whose_request_cannot_switch_is_refused_before_anything_runs(
    example, monkeypatch, run, shape, card
):
    """The `ac` and `op` requests keep the example's well-formed `PULSE`
    card; the 200 ns step sequence carries a 900 ns first pulse, which no
    window is stated to catch. Both entry points refuse the bench by name."""
    _unreachable(monkeypatch, "run_extract")
    _unreachable(monkeypatch, "run_sim")
    bench = example / "testbench.spice"
    bench.write_text(bench.read_text().replace(_PULSE_CARD, card))
    request = _request(example, "quiet.json", **shape)
    args, deck = _declared(example, [request])

    with pytest.raises(PexError) as exc:
        run(*args, **deck)

    message = str(exc.value)
    assert message.startswith(
        f"--digital-in-place: testbench '{request}' {_UNREADABLE}"
    )
    assert _REQUIREMENT in message


@pytest.mark.parametrize("run", [run_pex_dry_run, run_pex])
@pytest.mark.parametrize("quiet_last", [True, False], ids=["quiet-last", "quiet-first"])
def test_a_suite_with_one_quiet_bench_is_refused_naming_that_bench(
    example, monkeypatch, run, quiet_last
):
    """The transient bench is eligible on its own; beside a bench whose
    request cannot switch, the declared run is refused as a whole and the
    message names the quiet one, wherever it sits."""
    _unreachable(monkeypatch, "run_extract")
    _unreachable(monkeypatch, "run_sim")
    quiet = _request(
        example,
        "op.json",
        analysis={"kind": "op", "args": ""},
        measurements=_OP_MEASUREMENTS,
    )
    valid = str(example / "pex.request.json")
    args, deck = _declared(example, [valid, quiet] if quiet_last else [quiet, valid])

    with pytest.raises(PexError) as exc:
        run(*args, **deck)

    message = str(exc.value)
    assert f"testbench '{quiet}' {_UNREADABLE}" in message
    assert valid not in message


@_SKIP_NO_NGSPICE
def test_a_readable_overridden_window_keeps_the_bench_eligible(
    example, capsys, monkeypatch
):
    """Readable corner overrides are no refusal: the longest declared window
    is the bound, and both entry points read the same one off the request."""
    monkeypatch.chdir(example.parents[2])
    request = _request(
        example, "long.json", analysis_overrides=[{"match": {}, "args": "0.05n 1u"}]
    )
    args, deck = _declared(example, [request])

    assert run_pex_dry_run(*args, **deck)["status"] == "valid"
    exit_code, report = _pex(
        example,
        capsys,
        "--digital-in-place",
        "INV",
        "--digital-switch-source",
        "Vsw",
        request=request,
    )

    assert exit_code == 0 and report["status"] == "pass"
    cards = report["digital_in_place"]["stimulus"]["cards"]
    assert [(c["card"], c["tran_stop_s"]) for c in cards] == [(_PULSE_CARD, 1e-06)]


def test_documented_mixed_suite_citation_grades_as_documented(tmp_path, monkeypatch):
    """`signoff.md`'s "A mixed suite is two runs" example: the declared run
    beside an ordinary one, the opt-in on the declared member alone."""
    heading = "#### Item 7: a coupled run grades the digital-in-place claim"
    section = SIGNOFF_DOC.read_text(encoding="utf-8").split(heading, 1)[1]
    _, _, mixed = section.split("```json\n")[:3]
    example_manifest = json.loads(mixed.split("```", 1)[0])

    monkeypatch.chdir(tmp_path)
    (tmp_path / "pex").mkdir()
    (tmp_path / "pex" / "declared.json").write_text(json.dumps(_COUPLED))
    (tmp_path / "pex" / "ac.json").write_text(json.dumps(PEX_PASS_ENVELOPE))

    def item_7(manifest):
        return next(
            i
            for i in build_tier_report(manifest)["items"]
            if i["id"] == 7 and i["partition"] == "analog"
        )

    item = item_7(example_manifest)
    assert (item["status"], item["reason"]) == ("met", None)
    assert item["citation"]["digital_in_place"] == _BLOCK
    assert [graded["status"] for graded in item["citations_graded"]] == ["met", "met"]

    # The same opt-in on the ordinary run's member is the documented refusal.
    opted_in = {
        **example_manifest,
        "evidence": {
            "7.analog": [
                example_manifest["evidence"]["7.analog"][0],
                {"file": "pex/ac.json", "require_digital_in_place": True},
            ]
        },
    }
    item = item_7(opted_in)
    assert (item["status"], item["reason"]) == ("unmet", REASON_DIGITAL_NOT_IN_PLACE)
    assert item["detail"]["failed_citations"] == ["pex/ac.json"]
