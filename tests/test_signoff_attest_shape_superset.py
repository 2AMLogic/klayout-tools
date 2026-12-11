"""``klt signoff --attest --check`` never reports a ``shape_mismatch``
alongside ``status: "match"`` (issue #6627).

The #5866 carve-out files a scalar the committed report carries and the
fresh one lacks somewhere under ``provenance`` in ``not_compared`` -- away
from ``drift``, so away from the verdict. That is right for a field the
fresh run merely does not write (``provenance.gds_sha256``, spliced in by
a downstream wrapper) and wrong for ``provenance.input`` when the two
bindings' key sets differ: there the committed-only scalar *is* the shape
change ``shape_mismatch`` names, and a response carrying
``shape_mismatch`` with ``status: "match"`` (exit ``0``) is the false pass
``docs/cli/signoff.md`` rules out. ``drift_result`` moves those entries
into ``drift[]``, so the verdict follows a field pointer.

The fixtures are ``test_signoff``'s; the 0.8.0-vs-0.9.x binding change
itself is ``test_signoff_attest_shape``'s subject. Here a fresh item-1
envelope is attested, edited into the committed one, and checked."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path

import pytest

from klayout_tools.cli import main
from klayout_tools.signoff_attest import (
    build_attestation,
    check_attestation,
    render_envelope,
)
from klayout_tools.signoff_attest_shape import promote_committed_only_input_scalars
from test_signoff import _attest_repo, _write_inventory
from test_signoff_attest_shape import _committed_old_shape

Edit = Callable[[dict], None]


# --------------------------------------------------------------------------- #
# Committed envelopes
# --------------------------------------------------------------------------- #


def _committed_item_1(repo: Path, inventory: str, edit: Edit) -> str:
    """A committed item-1 envelope: a freshly attested one, then edited."""
    envelope = build_attestation(1, inventory)
    edit(envelope)
    committed = repo / "evidence" / "item1.json"
    committed.write_text(render_envelope(envelope))
    return str(committed)


def _extra_scalar(envelope: dict) -> None:
    """Case B: the committed binding is the fresh one plus a scalar key."""
    envelope["provenance"]["input"]["legacy_marker"] = "m"


def _dotted_sibling(envelope: dict) -> None:
    """A scalar under ``provenance.input`` **and** one at the literal key
    ``provenance["input.old"]``: the two render the same pointer."""
    envelope["provenance"]["input"]["old"] = "subtree"
    envelope["provenance"]["input.old"] = "dotted"


def _scalar_outside_input(envelope: dict) -> None:
    envelope["provenance"]["gds_sha256"] = "abc"


def _with_input_key(key: str, value: object) -> Edit:
    def edit(envelope: dict) -> None:
        envelope["provenance"]["input"][key] = value

    return edit


def _item_1(tmp_path, edit: Edit) -> tuple[str, str]:
    """``(inventory, committed)`` for an item-1 envelope edited from a fresh one."""
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1)
    return inventory, _committed_item_1(repo, inventory, edit)


def _item_1_with(edit: Edit):
    def build(tmp_path) -> tuple[str, str]:
        return _item_1(tmp_path, edit)

    return build


def _check(tmp_path, edit: Edit) -> dict:
    inventory, committed = _item_1(tmp_path, edit)
    return check_attestation(1, inventory, committed)


def _cli_check(inventory: str, committed: str, capsys) -> tuple[int, dict]:
    code = main(
        [
            "signoff",
            "--attest",
            "1",
            "--inventory",
            inventory,
            "--check",
            committed,
            "--format",
            "json",
        ]
    )
    return code, json.loads(capsys.readouterr().out)


# --------------------------------------------------------------------------- #
# Case B: a committed superset by one scalar key
# --------------------------------------------------------------------------- #


def test_a_committed_only_input_scalar_is_drift_and_exits_three(tmp_path, capsys):
    inventory, committed = _item_1(tmp_path, _extra_scalar)

    code, result = _cli_check(inventory, committed, capsys)

    assert code == 3
    assert result["status"] == "drifted"
    assert result["drift"] == [
        {"field": "provenance.input.legacy_marker", "committed": "m", "fresh": None}
    ]
    assert result["shape_mismatch"]["keys_committed"] == [
        "content_hash",
        "legacy_marker",
        "paths",
    ]
    assert "not_compared" not in result


# --------------------------------------------------------------------------- #
# The pointer is lossy: classify by the subtree, not the rendered field
# --------------------------------------------------------------------------- #


def test_a_dotted_sibling_key_stays_not_compared(tmp_path):
    result = _check(tmp_path, _dotted_sibling)

    assert result["status"] == "drifted"
    assert result["drift"] == [
        {"field": "provenance.input.old", "committed": "subtree", "fresh": None}
    ]
    assert result["not_compared"] == [
        {"field": "provenance.input.old", "committed": "dotted"}
    ]


@pytest.mark.parametrize(("nested", "literal"), [(1, True), (1.0, 1), (-0.0, 0.0)])
def test_colliding_input_paths_preserve_both_json_values(
    tmp_path, capsys, nested, literal
):
    def edit(envelope):
        binding = envelope["provenance"]["input"]
        binding["paths"][0]["old"] = nested
        binding["paths.0.old"] = literal

    inventory, committed = _item_1(tmp_path, edit)
    code, result = _cli_check(inventory, committed, capsys)

    assert code == 3
    [drift] = result["drift"]
    [uncompared] = result["not_compared"]
    assert drift["field"] == uncompared["field"] == "provenance.input.paths.0.old"
    assert drift["fresh"] is None
    assert json.dumps(drift["committed"]) == json.dumps(literal)
    assert json.dumps(uncompared["committed"]) == json.dumps(nested)


# --------------------------------------------------------------------------- #
# The #5866 carve-out is unchanged outside ``provenance.input``
# --------------------------------------------------------------------------- #


def test_a_scalar_outside_the_input_binding_still_matches(tmp_path, capsys):
    inventory, committed = _item_1(tmp_path, _scalar_outside_input)

    code, result = _cli_check(inventory, committed, capsys)

    assert code == 0
    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["not_compared"] == [
        {"field": "provenance.gds_sha256", "committed": "abc"}
    ]
    assert "shape_mismatch" not in result


# --------------------------------------------------------------------------- #
# The 0.8.0 ``path`` vs 0.9.x ``paths`` report is unchanged
# --------------------------------------------------------------------------- #


def _pre_04764_shape(tmp_path) -> tuple[str, str]:
    repo = _attest_repo(tmp_path)
    inventory = _write_inventory(repo, 1)
    return inventory, _committed_old_shape(repo, inventory)


def test_the_pre_04764_binding_change_reports_what_it_did(tmp_path):
    inventory, committed = _pre_04764_shape(tmp_path)

    result = check_attestation(1, inventory, committed)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [
        "provenance.input.content_hash",
        "provenance.input.path",
        "provenance.input.paths",
    ]
    assert "not_compared" not in result


# --------------------------------------------------------------------------- #
# The invariant: ``shape_mismatch`` present implies ``status != "match"``
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "build, shape_changed",
    [
        (_item_1_with(_extra_scalar), True),
        (_item_1_with(_with_input_key("notes", None)), True),
        (_item_1_with(_with_input_key("notes", 0)), True),
        (_item_1_with(_dotted_sibling), True),
        (_item_1_with(_scalar_outside_input), False),
        (_pre_04764_shape, True),
    ],
    ids=[
        "scalar",
        "null",
        "zero",
        "dotted-collision",
        "outside-input",
        "pre-04764-shape",
    ],
)
def test_a_shape_mismatch_never_accompanies_a_match(tmp_path, build, shape_changed):
    inventory, committed = build(tmp_path)

    result = check_attestation(1, inventory, committed)

    assert ("shape_mismatch" in result) is shape_changed
    assert "shape_mismatch" not in result or result["status"] != "match"


# --------------------------------------------------------------------------- #
# Edges: what is not a promotable scalar
# --------------------------------------------------------------------------- #


def test_a_committed_only_input_block_is_not_reported_twice(tmp_path):
    result = _check(tmp_path, _with_input_key("legacy", {"path": "a"}))

    assert result["status"] == "drifted"
    assert result["drift"] == [
        {"field": "provenance.input.legacy", "committed": {"path": "a"}, "fresh": None}
    ]
    assert "not_compared" not in result


def _replace_input(binding: object) -> Edit:
    def edit(envelope: dict) -> None:
        envelope["provenance"]["input"] = binding

    return edit


def _drop_input(envelope: dict) -> None:
    del envelope["provenance"]["input"]


@pytest.mark.parametrize(
    "edit",
    [_drop_input, _replace_input(None), _replace_input("x"), _replace_input(3)],
    ids=["absent", "null", "str", "int"],
)
def test_a_committed_binding_that_is_no_mapping_is_left_to_the_ordinary_diff(
    tmp_path, edit
):
    result = _check(tmp_path, edit)

    assert "shape_mismatch" not in result
    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == ["provenance.input"]
    assert "not_compared" not in result


def test_the_promotion_needs_a_mapping_on_both_sides():
    result = {
        "status": "match",
        "drift": [],
        "not_compared": [{"field": "provenance.input.old", "committed": "x"}],
    }
    committed = {"provenance": {"input": {"old": "x"}}}
    fresh = {"provenance": {"input": {}}}

    for left, right in (
        ({}, fresh),
        ({"provenance": "x"}, fresh),
        ({"provenance": {"input": None}}, fresh),
        (committed, {}),
        (committed, {"provenance": {"input": 3}}),
    ):
        before = deepcopy(result)

        promote_committed_only_input_scalars(result, left, right)

        assert result == before
