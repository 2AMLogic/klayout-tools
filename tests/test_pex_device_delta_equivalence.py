"""``klt pex --device-equivalence <model>:<expr>`` (issue #9409): the
model-effective rule a caller declares, and the restricted arithmetic
evaluator behind it.

The hook exists for the case the per-parameter comparison cannot decide:
drawn geometry and a schematic card that follow different conventions and
are one device only under the compact model's rule (a gate twice as wide
and half as long on one side, at one ``w*l``). The expression is evaluated
by a recursive-descent parser over numbers, parameter names, ``+ - * / **``
and parentheses -- never ``eval`` -- and anything else is a usage error.
"""

from __future__ import annotations

import pytest

from klayout_tools.pex_device_delta import (
    DeviceEquivalenceError,
    _device_delta,
    compile_equivalence,
    parse_device_equivalence,
    require_device_equivalence,
)
from klayout_tools.pex_errors import PexError

NFET = "sky130_fd_pr__nfet_01v8"
PFET = "sky130_fd_pr__pfet_01v8"

#: One NFET at ``w=1 l=2``, the other at ``w=2 l=1``: the same ``w*l``.
LONG = f"XM1 d g s b {NFET} W=1 L=2\n"
WIDE = f"XM1 d g s b {NFET} W=2 L=1\n"


def _compare(tmp_path, reference: str, extracted: str, hook: dict[str, str]):
    reference_path = tmp_path / "reference.spice"
    reference_path.write_text(reference)
    extracted_path = tmp_path / "extracted.spice"
    extracted_path.write_text(extracted)
    return _device_delta(
        reference_netlist=str(reference_path),
        extracted_netlist=str(extracted_path),
        device_equivalence=require_device_equivalence(hook),
    )


def _hooked(parameter, reference, extracted, status, model=NFET):
    return {
        "model": model,
        "parameter": parameter,
        "reference": reference,
        "extracted": extracted,
        "status": status,
    }


# --------------------------------------------------------------------------- #
# The hook changes what a model's cards are compared on
# --------------------------------------------------------------------------- #


def test_two_cards_that_are_one_device_under_the_rule_read_equal(tmp_path):
    """The motivating case: parameter by parameter both `w` and `l` differ;
    through `w*l` the two cards are the same device."""
    assert _compare(tmp_path, LONG, WIDE, {NFET: "w*l"}) == [
        _hooked("w*l", [2.0], [2.0], "equal")
    ]
    assert _compare(tmp_path, LONG, WIDE, {NFET: "w+l"}) == [
        _hooked("w+l", [3.0], [3.0], "equal")
    ]
    assert _compare(tmp_path, LONG, WIDE, {NFET: "w-l"}) == [
        _hooked("w-l", [-1.0], [1.0], "differs")
    ]


def test_a_hooked_model_gets_exactly_one_entry_and_other_models_keep_theirs(
    tmp_path,
):
    """Under the rule the raw `w`/`l` differences are the point, not a
    finding, so they are not also reported; an unhooked model is compared
    parameter by parameter as before."""
    reference = LONG + f"XP1 d g s b {PFET} W=1 L=0.15\n"
    extracted = WIDE + f"XP1 d g s b {PFET} W=1 L=0.2\n"

    assert _compare(tmp_path, reference, extracted, {NFET: "w*l"}) == [
        _hooked("w*l", [2.0], [2.0], "equal"),
        {
            "model": PFET,
            "parameter": "l",
            "reference": ["0.15"],
            "extracted": ["0.2"],
            "status": "differs",
        },
    ]


def test_expression_values_compare_as_a_multiset_per_card(tmp_path):
    reference = LONG + f"XM2 d g s b {NFET} W=3 L=1\n"
    extracted = f"XM1 d g s b {NFET} W=1.5 L=2\nXM2 d g s b {NFET} W=3 L=1\n"

    assert _compare(tmp_path, reference, extracted, {NFET: "w*l"}) == [
        _hooked("w*l", [2.0, 3.0], [3.0, 3.0], "differs")
    ]


def test_a_card_that_cannot_evaluate_the_expression_is_unevaluated(tmp_path):
    """A missing parameter, a value that is not a plain number, a division by
    zero: `null` for that card and no verdict, never a guess."""
    hook = {NFET: "w*l"}
    assert _compare(tmp_path, LONG, f"XM1 d g s b {NFET} W=2\n", hook) == [
        _hooked("w*l", [2.0], [None], "unevaluated")
    ]
    assert _compare(tmp_path, LONG, f"XM1 d g s b {NFET} W=2 L='{{2*l0}}'\n", hook) == [
        _hooked("w*l", [2.0], [None], "unevaluated")
    ]
    assert _compare(tmp_path, LONG, f"XM1 d g s b {NFET} W=2 L=0\n", {NFET: "w/l"}) == [
        _hooked("w/l", [0.5], [None], "unevaluated")
    ]


def test_the_hook_matches_its_model_case_insensitively_and_keys_by_the_reference(
    tmp_path,
):
    shown = NFET.upper()
    reference = f"XM1 d g s b {shown} W=1 L=2\n"

    assert _compare(tmp_path, reference, WIDE, {NFET: "w*l"}) == [
        _hooked("w*l", [2.0], [2.0], "equal", model=shown)
    ]


def test_a_hook_for_a_model_one_side_lacks_emits_nothing(tmp_path):
    reference = f"XM1 d g s b {NFET} W=1 L=0.15\n"
    extracted = reference + f"XP1 d g s b {PFET} W=1 L=0.15\n"

    assert _compare(tmp_path, reference, extracted, {PFET: "w*l"}) == []


# --------------------------------------------------------------------------- #
# The restricted arithmetic evaluator
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("expression", "expected"),
    [
        ("w*l", 2.0),
        (" w * l ", 2.0),
        ("(w)", 1.0),
        ("+w", 1.0),
        ("-l", -2.0),
        ("w+l*2", 5.0),
        ("(w+l)*2", 6.0),
        ("w-(l-1)", 0.0),
        ("w/4", 0.25),
        ("2*-w", -2.0),
        ("-w**2", -1.0),
        ("(-w)**2", 1.0),
        ("2**3**2", 512.0),
        ("2**-3", 0.125),
        ("1u*w", 1e-6),
        ("1m*w", 1e-3),
        ("1meg*w", 1e6),
        (".5*w", 0.5),
        ("1.5e0*w", 1.5),
        ("W*L", 2.0),
    ],
)
def test_expression_grammar(expression, expected):
    assert compile_equivalence("nfet", expression).evaluate(
        {"w": "1", "l": "2"}
    ) == pytest.approx(expected)


@pytest.mark.parametrize(
    "spec",
    [
        "nfet",  # no colon
        "nfet:",  # empty expression
        ":w*l",  # empty model
        "nf et:w*l",  # a model is one word
        "nfet:w;l",
        "nfet:w==l",
        "nfet:w and l",
        "nfet:w,l",
        "nfet:w=1",
        "nfet:2w",  # two adjacent atoms
        "nfet:w l",
        "nfet:eval(w)",
        "nfet:o.__class__",
        "nfet:__import__('os')",
        "nfet:open(1)",
        "nfet:(w",
        "nfet:w)",
        "nfet:w**",
        "nfet:1e",
        "nfet:(",
        "nfet:)",
    ],
)
def test_anything_that_is_not_arithmetic_is_refused(spec):
    with pytest.raises(DeviceEquivalenceError):
        parse_device_equivalence([spec])


@pytest.mark.parametrize(
    ("expression", "card"),
    [
        ("1/l", {"w": "1", "l": "0"}),
        ("l**0.5", {"l": "-1"}),  # complex: a fractional power of a negative
        ("0**-l", {"l": "1"}),
        ("w*w", {"w": "1e308"}),  # overflows to inf
        ("l**l", {"l": "1e308"}),
        ("w*l", {"w": "1"}),  # `l` not on the card
        ("w*l", {"w": "1", "l": "{2*3}"}),  # not a plain number
    ],
)
def test_arithmetic_with_no_finite_result_is_unevaluated_not_an_error(expression, card):
    assert compile_equivalence("nfet", expression).evaluate(card) is None


def test_an_expression_nested_past_the_recursion_limit_is_refused_not_a_crash():
    with pytest.raises(DeviceEquivalenceError, match="nested too deeply"):
        compile_equivalence("nfet", "(" * 5000 + "w" + ")" * 5000)


# --------------------------------------------------------------------------- #
# The CLI spec and the library keyword
# --------------------------------------------------------------------------- #


def test_the_cli_spec_becomes_the_library_keyword():
    assert parse_device_equivalence(None) == {}
    assert parse_device_equivalence(["NFET: w * l", "pfet:w*l"]) == {
        "nfet": "w * l",
        "pfet": "w*l",
    }


def test_a_model_may_be_named_once():
    with pytest.raises(DeviceEquivalenceError, match="twice"):
        parse_device_equivalence(["nfet:w*l", "NFET:w+l"])
    with pytest.raises(PexError, match="twice"):
        require_device_equivalence({"nfet": "w*l", "NFET": "w+l"})


def test_a_library_callers_bad_expression_is_a_coded_pex_error():
    """`run_pex` has no argparse to catch it: the same mistake is the
    command's own error, before any file is read."""
    assert require_device_equivalence(None) == {}
    with pytest.raises(PexError) as caught:
        require_device_equivalence({"nfet": "w;l"})
    assert caught.value.code == "pex_device_equivalence_invalid"
