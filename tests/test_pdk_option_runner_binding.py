"""A runner binding that cannot be read is *unknown*, never the deck default
(issue #10314).

The LVS runner overrides the deck's defaults, so once a runner is present and
names an option, a default is no evidence of what the variant selects unless a
literal binding for the variant was read. The deck default stays the selection
only for a variant with no runner, or a runner that never mentions the option.
The fixtures are ``helpers.pdk_option_fixtures`` -- a trimmed gf180mcuD shape.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from helpers.pdk_option_fixtures import (
    VARIANT,
    deck_with,
    make_option_pdk,
    runner_with,
)
from klayout_tools import pdk
from klayout_tools.pdk_option_devices import option_device_families

pytestmark = pytest.mark.usefixtures("pdk_isolation")

#: Variant D's literal ``poly_res`` binding as the fixture runner writes it
#: (the last of the three such lines: A, B, D).
_D_BINDING = '        switches["poly_res"] = "1k"\n        switches["mim_cap"] = "2"\n'
_D_BRANCH = '    elif arguments["--variant"] == "D":\n'


def _runner_binding_d(replacement: str) -> str:
    """The fixture runner with variant D's ``poly_res`` line replaced."""
    runner = runner_with()
    head, branch, tail = runner.partition(_D_BRANCH)
    assert branch and _D_BINDING in tail
    return (
        head
        + branch
        + tail.replace(_D_BINDING, replacement + '        switches["mim_cap"] = "2"\n')
    )


def _without(runner: str, word: str) -> str:
    """``runner`` with every line naming ``word`` removed."""
    return "".join(
        line for line in runner.splitlines(keepends=True) if word not in line
    )


#: Forms that bind ``poly_res=2k`` for variant D and are not read.
_UNREADABLE = {
    "through_a_variable": _runner_binding_d(
        '        pr = "2k"; switches["poly_res"] = pr\n'
    ),
    "dict_update": _runner_binding_d('        switches.update({"poly_res": "2k"})\n'),
    "keyword_update": _runner_binding_d('        switches.update(poly_res="2k")\n'),
    "membership_test": _runner_binding_d(
        '        switches["poly_res"] = "2k"\n'
    ).replace(_D_BRANCH, '    elif arguments["--variant"] in ("C", "D"):\n'),
    "bound_only_for_other_variants": _runner_binding_d(""),
    "no_branch_for_the_variant": runner_with().replace('== "D"', '== "C"'),
}


#: Dict merges whose keys the reader cannot list: any of them may rebind any
#: option, so a literal read earlier is no longer evidence.
_UNLISTED_MERGES = {
    "positional_mapping": "switches.update(overrides)",
    "call_result": "switches.update(load_variant_table())",
    "splat_keywords": "switches.update(**overrides)",
    "splat_in_dict": "switches.update({**overrides})",
    "computed_key": 'switches.update({name: "2k"})',
    "key_value_pairs": 'switches.update([("poly_res", "2k")])',
    "merge_operator": "switches |= overrides",
}


def _runner_merging_after_d_bindings(statement: str) -> str:
    """The fixture runner running ``statement`` after variant D's literals."""
    head, branch, tail = runner_with().partition(_D_BRANCH)
    assert branch and _D_BINDING in tail
    merged = tail.replace(_D_BINDING, _D_BINDING + f"        {statement}\n")
    return head + branch + merged


def _families(tmp_path, **kwargs):
    root = make_option_pdk(tmp_path / "pdks", **kwargs)
    return option_device_families(pdk.find_pdk(variant=VARIANT, root=str(root)))


def _option(payload, name):
    (entry,) = [entry for entry in payload["options"] if entry["option"] == name]
    return entry


def _assert_unreadable(entry):
    assert entry["status"] == "unknown"
    assert entry["reason"] == "runner_binding_unreadable"
    assert entry["selected"] is None
    assert entry["selected_from"] is None
    assert entry["excluded"] == {}
    assert entry["deck_default"] == "1k" or entry["deck_default"] == "2"


@pytest.mark.parametrize("form", sorted(_UNREADABLE))
def test_an_unread_binding_never_falls_back_to_the_deck_default(tmp_path, form):
    families = _families(tmp_path, runner=_UNREADABLE[form])

    _assert_unreadable(_option(families, "poly_res"))


@pytest.mark.parametrize("merge", sorted(_UNLISTED_MERGES))
def test_an_unlisted_merge_forgets_every_earlier_binding(tmp_path, merge):
    runner = _runner_merging_after_d_bindings(_UNLISTED_MERGES[merge])

    families = _families(tmp_path, runner=runner)

    assert families["reason"] == "no_resolved_option"
    for name in ("poly_res", "mim_cap"):
        _assert_unreadable(_option(families, name))


def test_an_unlisted_merge_hides_an_option_the_runner_never_names(tmp_path):
    runner = _without(runner_with(), "poly_res").replace(
        _D_BRANCH, _D_BRANCH + "        switches.update(overrides)\n"
    )

    families = _families(tmp_path, runner=runner)

    _assert_unreadable(_option(families, "poly_res"))
    assert _option(families, "mim_cap")["selected_from"] == "runner"


def test_a_literal_written_after_an_unlisted_merge_is_read(tmp_path):
    runner = _runner_binding_d(
        '        switches.update(overrides)\n        switches["poly_res"] = "2k"\n'
    )

    families = _families(tmp_path, runner=runner)

    poly = _option(families, "poly_res")
    assert (poly["selected"], poly["selected_from"]) == ("2k", "runner")


def test_an_unlisted_merge_for_another_variant_changes_nothing(tmp_path):
    runner = runner_with().replace(
        '== "A":\n', '== "A":\n        switches.update(overrides)\n'
    )
    assert "switches.update(overrides)" in runner

    families = _families(tmp_path, runner=runner)

    assert _option(families, "poly_res")["selected_from"] == "runner"
    assert _option(families, "mim_cap")["selected_from"] == "runner"


def test_a_literal_wrapped_across_lines_is_read_from_the_runner(tmp_path):
    """The runner is parsed, so layout does not hide a literal binding."""
    wrapped = '        switches["poly_res"] = (\n            "2k"\n        )\n'
    families = _families(tmp_path, runner=_runner_binding_d(wrapped))

    poly = _option(families, "poly_res")
    assert (poly["selected"], poly["selected_from"]) == ("2k", "runner")


def test_the_options_the_runner_does_bind_stay_known(tmp_path):
    families = _families(tmp_path, runner=_UNREADABLE["dict_update"])

    assert families["status"] == "known"
    assert _option(families, "mim_cap")["selected_from"] == "runner"


def test_a_runner_that_never_names_the_option_leaves_the_deck_default(tmp_path):
    families = _families(
        tmp_path,
        runner=_without(runner_with(), "poly_res"),
        deck=deck_with(poly="2k"),
    )

    poly = _option(families, "poly_res")
    assert (poly["selected"], poly["selected_from"]) == ("2k", "deck_default")
    assert poly["excluded"]["ppolyf_u_1k_6p0"] == ["1k"]


def test_an_option_named_only_in_a_comment_is_not_named(tmp_path):
    runner = _without(runner_with(), "poly_res") + "# poly_res: deck default\n"

    families = _families(tmp_path, runner=runner)

    assert _option(families, "poly_res")["selected_from"] == "deck_default"


def test_a_variant_branch_with_nothing_readable_leaves_every_option_unknown(tmp_path):
    """The variant has its own branch and not one binding in it can be read,
    so it may bind options the runner never names."""
    runner = (
        "def build_switches(arguments):\n"
        '    if arguments["--variant"] == "D":\n'
        "        switches.update(load_variant_table())\n"
    )

    families = _families(tmp_path, runner=runner)

    assert families["status"] == "unknown"
    assert families["reason"] == "no_resolved_option"
    for name in ("poly_res", "mim_cap"):
        _assert_unreadable(_option(families, name))


def test_a_runner_that_is_not_text_leaves_every_option_unknown(tmp_path):
    root = make_option_pdk(tmp_path / "pdks")
    lvs = root / VARIANT / "libs.tech" / "klayout" / "tech" / "lvs"
    (lvs / "run_lvs.py").write_bytes(b"\xff\xfe\x00r\x00u\x00n")

    families = option_device_families(pdk.find_pdk(variant=VARIANT, root=str(root)))

    assert families["reason"] == "no_resolved_option"
    for name in ("poly_res", "mim_cap"):
        _assert_unreadable(_option(families, name))


def test_a_runset_with_every_option_unresolved_is_unknown(tmp_path):
    """No option's selection resolves against the deck: the capability is
    unknown as a whole, never ``known`` with nothing excluded."""
    families = _families(tmp_path, runner=runner_with(poly_res="4k", mim_cap="9"))

    assert families["status"] == "unknown"
    assert families["reason"] == "no_resolved_option"
    assert [entry["status"] for entry in families["options"]] == ["unknown", "unknown"]
