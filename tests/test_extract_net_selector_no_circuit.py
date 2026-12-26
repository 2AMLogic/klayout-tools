"""A net selector on a layout whose top cell extracts to no circuit
(issue #11095).

Every selector that resolves against the extracted nets -- a pattern,
``--critical-net-all``, a ``probe:`` name -- has nothing to resolve against
then: ``NetSelectors.resolve`` raises, so the run ends in the
``docs/json-contract.md`` error envelope instead of the ``AttributeError``
it used to crash with. Exact names and bare ``literal:`` escapes name their
net verbatim and keep succeeding.

The selectors' own behaviour is pinned in ``test_extract_probe_selectors.py``
and ``test_extract_probe_selector_errors.py``.
"""

from __future__ import annotations

import json

import klayout.db as kdb
import pytest

import klayout_tools.extract as extract_module
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, run_extract
from klayout_tools.extract_netselect import ExactNetSelectors, NetSelectors
from test_extract import _run_extract_json, _write_gds
from test_extract_probe_selector_errors import _Deck, _found

_PROBE_ON_NOTHING = {"name": "p", "layer": "metal1", "x": 0.0, "y": 0.0}

#: Every selector that resolves against the extracted nets, as the CLI flags
#: and as the ``run_extract`` request fields that mean the same.
_NO_CIRCUIT_SELECTORS = [
    pytest.param(["--critical-net-all"], {"critical_net_all": True}, id="all"),
    pytest.param(
        ["--critical-net-pattern", "x*"],
        {"critical_net_patterns": ["x*"]},
        id="critical-pattern",
    ),
    pytest.param(
        ["--parasitics-net-pattern", "x*"],
        {"parasitics_net_patterns": ["x*"]},
        id="parasitics-pattern",
    ),
    pytest.param(
        ["--critical-net", "probe:p", "--probe", "name=p,layer=metal1,x=0,y=0"],
        {"critical_nets": ["probe:p"], "probes": [_PROBE_ON_NOTHING]},
        id="probe",
    ),
]

#: What names a net verbatim, or asks for nothing, needs no circuit: the
#: request, the CLI flags that mean the same, and the ``critical_nets`` /
#: ``parasitics_nets`` the report echoes.
_NO_CIRCUIT_PASSTHROUGH = [
    pytest.param({}, [], ([], []), id="no-selector"),
    pytest.param(
        {"critical_nets": ["foo"]},
        ["--critical-net", "foo"],
        (["foo"], []),
        id="exact",
    ),
    pytest.param(
        {"critical_nets": ["literal:foo"]},
        ["--critical-net", "literal:foo"],
        (["foo"], []),
        id="literal-critical",
    ),
    pytest.param(
        {"parasitics_nets": ["literal:foo"]},
        ["--parasitics-net", "literal:foo"],
        ([], ["foo"]),
        id="literal-parasitics",
    ),
]


def _empty_top_cell(tmp_path) -> str:
    """A top cell in which the deck recognizes no device, named net or
    subcircuit, so it extracts to no circuit at all."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    layout.create_cell("TOP")
    return _write_gds(layout, tmp_path / "empty.gds")


def _extract_streams(capsys, argv: list[str]) -> tuple[int, str, str]:
    """``(exit code, stdout, stderr)`` of ``klt extract <argv> --format json``."""
    capsys.readouterr()
    code = main(["extract", *argv, "--format", "json"])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


# ---------------------------------------------------------------------------
# Every selector: an error, before any parasitics is computed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("argv, fields", _NO_CIRCUIT_SELECTORS)
def test_selector_without_a_circuit_is_an_error_before_parasitics_compute(
    tmp_path, monkeypatch, argv, fields
):
    """The top cell extracted to no circuit, so the selector has nothing to
    resolve against: an ``ExtractError`` naming the flag, raised before the
    expensive pass -- never the ``'NoneType' object has no attribute
    'each_net'`` crash this used to be."""
    computed = []
    monkeypatch.setattr(
        extract_module,
        "_compute_parasitics",
        lambda *args, **kwargs: computed.append(args),
    )
    with pytest.raises(
        ExtractError, match=r"the top cell extracted to no circuit"
    ) as excinfo:
        run_extract(
            _empty_top_cell(tmp_path),
            "sky130",
            output=str(tmp_path / "empty.spice"),
            top="TOP",
            parasitics=True,
            **fields,
        )
    message = str(excinfo.value)
    assert "nothing to resolve against" in message
    assert argv[0] in message
    assert computed == []


@pytest.mark.parametrize("argv, fields", _NO_CIRCUIT_SELECTORS)
def test_selector_without_a_circuit_through_the_cli_is_the_error_envelope(
    tmp_path, capsys, argv, fields
):
    """The ``docs/json-contract.md`` error shape: exit 1, the envelope alone
    on stderr, stdout empty and no traceback anywhere."""
    code, out, err = _extract_streams(
        capsys,
        [
            _empty_top_cell(tmp_path),
            "--deck",
            "sky130",
            "--top",
            "TOP",
            "--parasitics",
            "-o",
            str(tmp_path / "empty.spice"),
            *argv,
        ],
    )
    assert code == 1
    assert out == ""
    assert "Traceback" not in err
    error = json.loads(err)
    assert error["schema_version"] == 1
    assert error["error"]["command"] == "extract"
    assert "the top cell extracted to no circuit" in error["error"]["message"]
    assert "nothing to resolve against" in error["error"]["message"]


# ---------------------------------------------------------------------------
# Exact names: no circuit is no error, exactly as on any other layout
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("fields, argv, echoed", _NO_CIRCUIT_PASSTHROUGH)
def test_exact_names_need_no_circuit_to_resolve_against(
    tmp_path, capsys, fields, argv, echoed
):
    """No selector, an exact name and a bare ``literal:`` escape all keep
    succeeding on a top cell that extracts to no circuit: a name matching no
    net is a warning there, exactly as on any other layout."""
    path = _empty_top_cell(tmp_path)
    report = run_extract(
        path,
        "sky130",
        output=str(tmp_path / "empty.spice"),
        top="TOP",
        parasitics=True,
        **fields,
    )
    assert (report["device_count"], report["net_count"]) == (0, 0)
    assert (
        report["parasitics"]["critical_nets"],
        report["parasitics"]["parasitics_nets"],
    ) == echoed
    named = [*fields.get("critical_nets", ()), *fields.get("parasitics_nets", ())]
    assert sum(
        "match no net with ground-eligible parasitics geometry" in warning
        for warning in report["warnings"]
    ) == len(named)

    code, cli_report = _run_extract_json(
        capsys,
        [
            path,
            "--deck",
            "sky130",
            "--top",
            "TOP",
            "--parasitics",
            "-o",
            str(tmp_path / "cli.spice"),
            *argv,
        ],
    )
    assert code == 0
    assert (
        cli_report["parasitics"]["critical_nets"],
        cli_report["parasitics"]["parasitics_nets"],
    ) == echoed


# ---------------------------------------------------------------------------
# Unit level: `NetSelectors.resolve` with no circuit to resolve against
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "selectors, flag",
    [
        (NetSelectors(critical_all=True), "--critical-net-all"),
        (NetSelectors(critical_patterns=("x",)), "--critical-net-pattern 'x'"),
        (NetSelectors(parasitics_patterns=("x",)), "--parasitics-net-pattern 'x'"),
        (
            NetSelectors(
                critical_exact=ExactNetSelectors(probes=("p",), resolved=True)
            ),
            "--critical-net probe:'p'",
        ),
        (
            NetSelectors(
                parasitics_exact=ExactNetSelectors(probes=("p",), resolved=True)
            ),
            "--parasitics-net probe:'p'",
        ),
    ],
)
def test_resolve_without_a_circuit_refuses_each_selector(selectors, flag):
    """``circuit`` is ``None`` when the top cell extracted to no circuit:
    each selector then has nothing to resolve against -- an error naming the
    flag that gave it, raised before any probe row is read."""
    with pytest.raises(ValueError) as excinfo:
        selectors.resolve(
            None, _Deck(), None, None, probe_results=[_found("p", "$1", 1)]
        )
    message = str(excinfo.value)
    assert message.startswith(f"{flag}: the top cell extracted to no circuit")
    assert "the selector has nothing to resolve against" in message


def test_resolve_without_a_circuit_names_every_selector():
    selectors = NetSelectors(
        critical_all=True, critical_patterns=("x",), parasitics_patterns=("y",)
    )
    with pytest.raises(ValueError) as excinfo:
        selectors.resolve(None, _Deck(), None, None)
    assert str(excinfo.value).startswith(
        "--critical-net-all, --critical-net-pattern 'x', "
        "--parasitics-net-pattern 'y': the top cell extracted to no circuit"
    )
    assert "the selectors have nothing to resolve against" in str(excinfo.value)


def test_resolve_without_a_circuit_passes_literal_names_through():
    """A ``literal:`` escape names its net verbatim, like the plain name: it
    has nothing to resolve, so a missing circuit is no error for it."""
    selectors = NetSelectors(
        critical_exact=ExactNetSelectors(names=("foo",), resolved=True),
        parasitics_exact=ExactNetSelectors(names=("bar",), resolved=True),
    )
    assert selectors.resolve(None, _Deck(), frozenset({"foo"}), None) == (
        frozenset({"foo"}),
        None,
    )
    assert selectors.echo() == {}
    assert selectors.warnings == []
