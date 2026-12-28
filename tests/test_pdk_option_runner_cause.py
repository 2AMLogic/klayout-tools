"""An unread runner says why (issue #10314).

An unknown option emits no warning, so a runner this reader should follow and
does not would otherwise look like one that is legitimately unreadable.
"""

from __future__ import annotations

import ast

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.pdk_option_fixtures import (
    LAUNCH_CALL,
    VARIANT,
    make_option_pdk,
    runner_with,
)
from klayout_tools import pdk
from klayout_tools.cli import main
from klayout_tools.pdk_option_devices import option_device_families
from klayout_tools.pdk_option_runner import read_runner

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_CALL = LAUNCH_CALL
_D_POLY = 'switches["poly_res"] = "1k"\n        switches["mim_cap"] = "2"\n    else'


def _runner(old: str, new: str) -> str:
    text = runner_with()
    assert text.count(old) == 1
    return text.replace(old, new)


#: Loses the flag link, as a runner of an unlisted shape would.
_UNTRACED = _runner(_CALL, "print(switches)")

_CAUSES = {
    "unreadable_file": (None, "unreadable_file"),
    "not_python": ("if (:\n", "parse_failed (SyntaxError)"),
    "flags_not_traced": (_UNTRACED, "flags_not_traced"),
    "starred_loop_target": (
        _runner("for k, v in sws.items()", "for k, *v in sws.items()"),
        "flags_not_traced",
    ),
    "attribute_loop_target": (
        _runner("for k, v in sws.items()", "for sws.k, v in sws.items()"),
        "flags_not_traced",
    ),
    "unlisted_keys": (
        _runner(
            "def main(arguments):\n",
            "def override(table, extra):\n    table.update(extra)\n\n\n"
            "def main(arguments):\n",
        ),
        "unlisted_keys_written",
    ),
    "empty_variant_branch": (
        _runner('== "D":\n', '== "D":\n        pass\n    elif False:\n'),
        "variant_branch_binds_nothing",
    ),
}


def test_the_fixture_runner_is_read_in_full():
    runner = read_runner(runner_with(), VARIANT)

    assert runner.cause is None
    assert runner.bindings["poly_res"] == "1k"


@pytest.mark.parametrize("text, cause", _CAUSES.values(), ids=_CAUSES)
def test_an_unread_runner_names_its_cause(text, cause):
    runner = read_runner(text, VARIANT)

    assert runner.cause == cause
    if "poly_res" not in runner.bindings:
        assert runner.hidden_by("poly_res") == cause


def test_a_key_named_but_not_bound_by_a_literal_says_so():
    text = _runner(
        _D_POLY, 'switches["mim_cap"] = "2"\n        read("poly_res")\n    else'
    )

    runner = read_runner(text, VARIANT)

    assert runner.cause is None
    assert runner.hidden_by("poly_res") == "no_literal_binding"
    assert runner.hidden_by("never_named") is None


def test_running_out_of_memory_is_not_reported_as_an_unread_runner(monkeypatch):
    def exhausted(*args, **kwargs):
        raise MemoryError

    monkeypatch.setattr(ast, "parse", exhausted)

    with pytest.raises(MemoryError):
        read_runner(runner_with(), VARIANT)


def test_the_capability_carries_the_cause(tmp_path):
    root = make_option_pdk(tmp_path / "pdks", runner=_UNTRACED)

    families = option_device_families(pdk.find_pdk(variant=VARIANT, root=str(root)))

    assert families["reason"] == "no_resolved_option"
    assert [entry["runner_cause"] for entry in families["options"]] == [
        "flags_not_traced",
        "flags_not_traced",
    ]


def test_a_read_option_has_no_cause(tmp_path):
    root = make_option_pdk(tmp_path / "pdks")

    families = option_device_families(pdk.find_pdk(variant=VARIANT, root=str(root)))

    assert [entry["runner_cause"] for entry in families["options"]] == [None, None]


def test_the_text_report_prints_the_cause(tmp_path, capsys):
    root = make_option_pdk(tmp_path / "pdks", runner=_UNTRACED)
    netlist = tmp_path / "dut.spice"
    netlist.write_text("X1 a b c ppolyf_u_1k_6p0\n", encoding="utf-8")

    code = main(
        [
            "sim",
            "--check-models",
            str(netlist),
            "--pdk",
            VARIANT,
            "--pdk-root",
            str(root),
        ]
    )

    assert code == 4
    assert (
        "capability: unknown (no_resolved_option: runner flags_not_traced)"
        in capsys.readouterr().out
    )
