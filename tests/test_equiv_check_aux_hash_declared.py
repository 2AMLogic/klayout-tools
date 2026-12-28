"""`klt equiv --check` re-hashes the declaration files #9652 added (issue #9665).

``tests/test_equiv_check_aux_hash.py`` covers the ``liberty`` half of
``provenance.input.aux_content_hash``. A side can also declare
``liberty_fallback`` (one path) and ``blackbox_verilog`` / ``blackbox_liberty``
(a list of paths) -- all input files ``content_hash`` does not see and a proof
reads as logic or as opaque cells. Left out of the digest they reproduce the
false pass #9665 fixes: edit the file, flip the verdict, ``--check`` still says
``match`` -- and for a side declaring *only* one of them, with no ``skipped[]``
caveat either.

Each field is exercised alone (the sharper case: no ``liberty`` to anchor the
digest), on both sides, and in one request beside a ``liberty``.
"""

# ruff: noqa: F401, F811  (fixtures imported from the sibling test module)

from __future__ import annotations

import pytest

from klayout_tools import equiv as equiv_module
from klayout_tools import equiv_aux
from klayout_tools._digest import content_hash
from klayout_tools.equiv import check_equiv_report, run_equiv
from test_equiv_check_aux_hash import (
    _BUFFER_LIB,
    _GATE_NETLIST,
    _INVERTER_LIB,
    AUX_FIELD,
    SIDE_VALUE_FIELDS,
    SOURCES_FIELD,
    _bare_name_yosys_resolution,  # autouse: the stub runs on a host with no Yosys
    _commit,
    _entry,
    _input_block,
    _scenario,
    _side,
    _write,
    stubbed_yosys,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_BLACKBOX_V = "(* blackbox *) module macro(input a, output y);\nendmodule\n"

#: (request key, whether it takes a list of paths, the file's text).
#: ``liberty_fallback`` is a single path; the ``blackbox_*`` fields are lists.
_FIELDS = [
    pytest.param("liberty_fallback", False, _INVERTER_LIB, id="liberty_fallback"),
    pytest.param("blackbox_verilog", True, _BLACKBOX_V, id="blackbox_verilog"),
    pytest.param("blackbox_liberty", True, _INVERTER_LIB, id="blackbox_liberty"),
]


def _declare(key: str, as_list: bool, names: list[str]) -> dict:
    return {key: names if as_list else names[0]}


def _edited(text: str) -> str:
    """``text`` changed in a way that flips a proof (a different liberty
    function) or at least its bytes (a blackbox stub)."""
    return text.replace('function : "A\'"', 'function : "A"') + "// edited\n"


@pytest.mark.parametrize("side", ["gold", "gate"])
@pytest.mark.parametrize(("key", "as_list", "text"), _FIELDS)
def test_report_records_a_digest_for_a_side_declaring_only_that_file(
    tmp_path,
    stubbed_yosys,
    key,
    as_list,
    text,
    side,
):
    """The report pins the file with no ``liberty`` anywhere in the request,
    and ``content_hash`` is not the field that carries it."""
    _write(tmp_path / "decl.file", text)
    source = "gold.v" if side == "gold" else "gate.v"
    request_path, gold, gate = _scenario(
        tmp_path, **{side: _side([source], **_declare(key, as_list, ["decl.file"]))}
    )

    report = run_equiv(request_path)

    assert report["status"] == "equivalent"
    assert report["provenance"]["input"] == _input_block(
        gold, gate, tmp_path / "decl.file"
    )
    assert report["provenance"]["input"]["aux_content_hash"] == content_hash(
        str(tmp_path / "decl.file")
    )


@pytest.mark.parametrize("side", ["gold", "gate"])
@pytest.mark.parametrize(("key", "as_list", "text"), _FIELDS)
def test_check_drifts_when_a_declared_file_is_edited(
    tmp_path, key, as_list, text, side
):
    """The false pass itself: a verdict-relevant edit to the file, the sources
    untouched. Before #9665 covered it, ``--check`` read ``match``."""
    _write(tmp_path / "decl.file", text)
    source = "gold.v" if side == "gold" else "gate.v"
    request_path, gold, gate = _scenario(
        tmp_path, **{side: _side([source], **_declare(key, as_list, ["decl.file"]))}
    )
    recorded = content_hash(str(tmp_path / "decl.file"))
    committed = _commit(tmp_path, _input_block(gold, gate, tmp_path / "decl.file"))
    assert check_equiv_report(committed, request_path)["status"] == "match"

    _write(tmp_path / "decl.file", _edited(text))
    result = check_equiv_report(committed, request_path)

    assert result["status"] == "drifted"
    assert _entry(result, SOURCES_FIELD)["match"] is True
    assert _entry(result, AUX_FIELD) == {
        "field": AUX_FIELD,
        "expected": recorded,
        "actual": content_hash(str(tmp_path / "decl.file")),
        "match": False,
    }


@pytest.mark.parametrize(("key", "as_list", "text"), _FIELDS)
def test_check_of_a_report_predating_the_field_flags_the_declared_file(
    tmp_path, key, as_list, text
):
    """A request whose only extra input is one of these files still gets the
    partial-verification ``skipped[]`` entry from an older report -- not a
    bare ``match`` that reads as full verification."""
    _write(tmp_path / "decl.file", text)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], **_declare(key, as_list, ["decl.file"]))
    )
    committed = _commit(tmp_path, _input_block(gold, gate))

    result = check_equiv_report(committed, request_path)

    assert result["status"] == "match"
    assert [check["field"] for check in result["checks"]] == [
        SOURCES_FIELD,
        *SIDE_VALUE_FIELDS,
    ]
    assert [entry["field"] for entry in result["skipped"]] == [AUX_FIELD]
    assert "unverified" in result["skipped"][0]["reason"]


@pytest.mark.parametrize(("key", "as_list", "text"), _FIELDS)
def test_check_drifts_when_the_request_no_longer_declares_the_file(
    tmp_path, key, as_list, text
):
    _write(tmp_path / "decl.file", text)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], **_declare(key, as_list, ["decl.file"]))
    )
    committed = _commit(tmp_path, _input_block(gold, gate, tmp_path / "decl.file"))
    request_path, _, _ = _scenario(tmp_path)

    result = check_equiv_report(committed, request_path)

    assert result["status"] == "drifted"
    assert _entry(result, AUX_FIELD)["actual"] is None


@pytest.mark.parametrize("key", ["blackbox_verilog", "blackbox_liberty"])
def test_every_entry_of_a_blackbox_list_is_hashed(tmp_path, key):
    """The list fields hash each entry, not just the first."""
    _write(tmp_path / "first.file", _BLACKBOX_V)
    _write(tmp_path / "second.file", _INVERTER_LIB)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], **{key: ["first.file", "second.file"]})
    )
    committed = _commit(
        tmp_path,
        _input_block(gold, gate, tmp_path / "first.file", tmp_path / "second.file"),
    )
    assert check_equiv_report(committed, request_path)["status"] == "match"

    _write(tmp_path / "second.file", _BUFFER_LIB)
    result = check_equiv_report(committed, request_path)

    assert result["status"] == "drifted"
    assert _entry(result, AUX_FIELD)["match"] is False


def test_every_input_file_a_resolved_side_carries_is_hashed(tmp_path):
    """The seam guard. #9665 covered ``liberty``, then #9652 added three more
    input files that the digest missed: a field ``_resolve_side`` emits and
    ``_AUX_FILE_KEYS`` omits is the same false pass again. Name every key a
    fully-declared side carries, minus the non-file ones, and it must be the
    set the digest hashes."""
    _write(tmp_path / "gate.v", _GATE_NETLIST)
    for name in ("cells.lib", "fallback.lib", "macro.v", "macro.lib"):
        _write(tmp_path / name, _INVERTER_LIB)
    side = equiv_module._resolve_side(
        {
            "top": "top",
            "sources": ["gate.v"],
            "liberty": "cells.lib",
            "liberty_fallback": "fallback.lib",
            "blackbox_verilog": ["macro.v"],
            "blackbox_liberty": ["macro.lib"],
        },
        str(tmp_path),
        "gate",
    )

    non_file_keys = {"top", "sources", "parameters", "defines"}
    assert set(side) - non_file_keys == set(equiv_aux._AUX_FILE_KEYS)


def test_one_digest_covers_a_liberty_and_every_declared_file(tmp_path):
    """A request declaring all four: an edit to the fallback liberty alone --
    ``liberty`` untouched -- moves the one digest. Before, the digest covered
    ``liberty`` only and this edit left it byte-identical."""
    for name, text in (
        ("cells.lib", _INVERTER_LIB),
        ("fallback.lib", _INVERTER_LIB),
        ("macro.v", _BLACKBOX_V),
        ("macro.lib", _INVERTER_LIB),
    ):
        _write(tmp_path / name, text)
    request_path, gold, gate = _scenario(
        tmp_path,
        gate=_side(
            ["gate.v"],
            liberty="cells.lib",
            liberty_fallback="fallback.lib",
            blackbox_verilog=["macro.v"],
            blackbox_liberty=["macro.lib"],
        ),
    )
    committed = _commit(
        tmp_path,
        _input_block(
            gold,
            gate,
            *(
                tmp_path / n
                for n in ("cells.lib", "fallback.lib", "macro.v", "macro.lib")
            ),
        ),
    )
    assert check_equiv_report(committed, request_path)["status"] == "match"

    _write(tmp_path / "fallback.lib", _BUFFER_LIB)
    result = check_equiv_report(committed, request_path)

    assert result["status"] == "drifted"
    assert _entry(result, AUX_FIELD)["match"] is False
