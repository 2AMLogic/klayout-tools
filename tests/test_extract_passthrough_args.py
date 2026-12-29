"""Parity of the ``klt extract`` options ``klt pex`` forwards (issue #8406).

The options ``klt pex`` passes through to ``klt extract`` declare their
argparse attributes once, in
:mod:`klayout_tools.cli._extract_passthrough_args`. These tests pin that
contract from the outside:

* the membership of the shared set is pinned independently of the
  intersection of the two parsers, so deleting or renaming one registration on
  only one verb fails instead of silently shrinking the shared set;
* every other flag both verbs spell the same is classified explicitly, so a new
  common flag has to be either routed through the shared spec or listed here;
* the three same-name flags that differ on purpose (``--top``, ``--timeout-s``,
  ``--backend``) stay out of the spec and stay different;
* the two pex-only options stay pex-only.

Help prose is per verb and pinned by ``tests/test_cli_help_snapshot.py``.
"""

from __future__ import annotations

import argparse

import pytest

from klayout_tools.cli._extract_passthrough_args import SHARED_EXTRACT_ARGS
from klayout_tools.cli.parser import create_parser

# The deliberate shared set (issue #8406), spelled out independently of both
# the spec module and the parsers.
PEX_PASSTHROUGH_FLAGS = frozenset(
    {
        "--deck-option",
        "--pins",
        "--rename-declared-pins",
        "--top-cell-pins",
        "--def-pins",
        "--pin-source-cells",
        "--label-layer",
        "--device-model",
        "--critical-net",
        "--critical-net-pattern",
        "--critical-net-all",
        "--critical-net-exclude",
        "--distributed-rc",
        "--resistance-graph",
        "--resistance-graph-r-cut",
        "--resistance-graph-max-terminals",
        "--resistance-graph-max-cells",
        "--resistance-graph-max-nodes",
        "--resistance-graph-max-edges",
        "--resistance-graph-max-net-seconds",
        "--parasitic-variant",
        "--parasitics-file",
        "--resistance-temperature-c",
        "--resistance-tempco-file",
        "--substrate-tie-ohms",
        "--mom-rlc-net",
        "--mom-rlc-resistance-ohm",
        "--mom-rlc-capacitance-ff",
        "--mom-rlc-inductance-nh",
        "--engine",
        "--deck-file",
        "--deck-var",
        "--device-param",
        "--runset-timeout",
    }
)

# Same spelling on both verbs, intentionally different declarations: the
# attribute that must keep differing, with each verb's value.
DELIBERATELY_DIVERGENT = {
    "--top": ("action", argparse._StoreAction, argparse._AppendAction),
    "--timeout-s": ("default", 3000.0, None),
    "--backend": ("choices", ("local", "batch"), None),
    "--no-progress": (
        "action",
        argparse.BooleanOptionalAction,
        argparse._StoreTrueAction,
    ),
}

# Same spelling on both verbs, declared per verb and outside this issue's scope.
OTHER_COMMON_FLAGS = frozenset(
    {
        "-h",
        "--help",
        "-o",
        "--output",
        "--check",
        "--deck",
        "--format",
        "--pdk",
        "--pdk-root",
        "--tie-declared-pins",
    }
)

PEX_ONLY_FLAGS = frozenset({"--tie-net", "--resistance-network"})

ATTRIBUTES = (
    "dest",
    "type",
    "default",
    "choices",
    "metavar",
    "nargs",
    "const",
    "required",
)


def _verb_options(verb: str) -> dict[str, argparse.Action]:
    parser = create_parser()
    subparsers = next(
        a for a in parser._actions if isinstance(a, argparse._SubParsersAction)
    )
    return {
        option: action
        for action in subparsers.choices[verb]._actions
        for option in action.option_strings
    }


@pytest.fixture(scope="module")
def extract_options() -> dict[str, argparse.Action]:
    return _verb_options("extract")


@pytest.fixture(scope="module")
def pex_options() -> dict[str, argparse.Action]:
    return _verb_options("pex")


def _signature(action: argparse.Action) -> tuple[object, ...]:
    return (type(action), *(getattr(action, name) for name in ATTRIBUTES))


def test_pinned_set_has_34_flags() -> None:
    assert len(PEX_PASSTHROUGH_FLAGS) == 34


def test_spec_holds_exactly_the_pinned_set() -> None:
    assert set(SHARED_EXTRACT_ARGS) == PEX_PASSTHROUGH_FLAGS


@pytest.mark.parametrize("verb", ["extract", "pex"])
def test_every_pinned_flag_is_registered(
    verb: str,
    extract_options: dict[str, argparse.Action],
    pex_options: dict[str, argparse.Action],
) -> None:
    options = extract_options if verb == "extract" else pex_options
    missing = sorted(PEX_PASSTHROUGH_FLAGS - set(options))
    assert not missing, f"klt {verb} no longer registers {missing}"


def test_common_flags_are_all_classified(
    extract_options: dict[str, argparse.Action],
    pex_options: dict[str, argparse.Action],
) -> None:
    common = set(extract_options) & set(pex_options)
    expected = PEX_PASSTHROUGH_FLAGS | set(DELIBERATELY_DIVERGENT) | OTHER_COMMON_FLAGS
    assert common == expected, (
        "flags both verbs spell the same changed: "
        f"new={sorted(common - expected)} gone={sorted(expected - common)}; "
        "route a forwarded option through "
        "klayout_tools.cli._extract_passthrough_args or classify it here"
    )


@pytest.mark.parametrize("flag", sorted(PEX_PASSTHROUGH_FLAGS))
def test_shared_flag_attributes_match(
    flag: str,
    extract_options: dict[str, argparse.Action],
    pex_options: dict[str, argparse.Action],
) -> None:
    extract_action = extract_options[flag]
    pex_action = pex_options[flag]
    assert _signature(pex_action) == _signature(extract_action)
    # Each verb registers the flag under its own spelling only (no alias).
    assert extract_action.option_strings == [flag]
    assert pex_action.option_strings == [flag]
    # And the registration carries the single spec, not a local override.
    spec = SHARED_EXTRACT_ARGS[flag]
    for name, value in spec.items():
        if name == "action":
            continue
        assert getattr(extract_action, name) == value, (flag, name)


@pytest.mark.parametrize("flag", sorted(PEX_PASSTHROUGH_FLAGS))
def test_shared_flag_help_is_per_verb(
    flag: str,
    extract_options: dict[str, argparse.Action],
    pex_options: dict[str, argparse.Action],
) -> None:
    assert extract_options[flag].help
    assert pex_options[flag].help


@pytest.mark.parametrize("flag", sorted(DELIBERATELY_DIVERGENT))
def test_divergent_flags_stay_divergent(
    flag: str,
    extract_options: dict[str, argparse.Action],
    pex_options: dict[str, argparse.Action],
) -> None:
    assert flag not in SHARED_EXTRACT_ARGS
    attribute, extract_value, pex_value = DELIBERATELY_DIVERGENT[flag]
    if attribute == "action":
        assert type(extract_options[flag]) is extract_value
        assert type(pex_options[flag]) is pex_value
    else:
        assert getattr(extract_options[flag], attribute) == extract_value
        assert getattr(pex_options[flag], attribute) == pex_value


def test_pex_only_flags_stay_pex_only(
    extract_options: dict[str, argparse.Action],
    pex_options: dict[str, argparse.Action],
) -> None:
    assert PEX_ONLY_FLAGS <= set(pex_options)
    assert not PEX_ONLY_FLAGS & set(extract_options)
    assert not PEX_ONLY_FLAGS & set(SHARED_EXTRACT_ARGS)
