"""`klt equiv --check` re-hashes the input files ``sources`` does not cover
(issue #9665).

``_equiv_input_hash`` hashes only ``gold.sources + gate.sources``, and that
value was the sole comparison ``--check`` made. A committed ``equivalent``
report for a gate-level netlist therefore still read ``match`` after its
liberty was edited -- including an edit that flips the verdict, because a
gate-level proof is a function of the liberty's ``function`` strings. The
report now records ``provenance.input.aux_content_hash`` beside
``content_hash`` whenever a side declares a liberty, and ``--check`` compares
it.

Three groups:

- **What the report records**, with a stubbed engine: the new key beside an
  untouched ``content_hash``, and nothing new for a request without a
  liberty.
- **What ``--check`` answers**, against hand-committed envelopes -- the shape
  of a retrieved remote envelope and of a report written by an older ``klt``.
  No engine is involved.
- **Real Yosys**: the reproduction itself, on a gate netlist whose liberty
  cell is edited after the report was committed.
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path

import pytest

from helpers.subprocess_fakes import fake_completed
from klayout_tools import _paths as paths_module
from klayout_tools import equiv
from klayout_tools._digest import content_hash, legacy_combined_content_hash
from klayout_tools._provenance import combined_content_hash
from klayout_tools.cli import main
from klayout_tools.equiv import check_equiv_report, run_equiv

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

HAVE_YOSYS = shutil.which("yosys") is not None

SOURCES_FIELD = "provenance.input.content_hash"
AUX_FIELD = "provenance.input.aux_content_hash"
#: The per-side value checks (issue #9668), always present and placed right
#: after the content hash; the aux entry (issue #9665) is appended after them
#: so that no position an earlier contract fixed moves.
SIDE_VALUE_FIELDS = [
    "gold.defines",
    "gate.defines",
    "gold.parameters",
    "gate.parameters",
]

_RTL = "module top(input a, output y);\n  assign y = ~a;\nendmodule\n"

_GATE_NETLIST = "module top(input a, output y);\n  inv u0 (.A(a), .Y(y));\nendmodule\n"

_INVERTER_LIB = """\
library (demo) {
  technology (cmos);
  time_unit : "1ns";
  cell (inv) {
    area : 1.0;
    pin (A) { direction : input; capacitance : 0.0; }
    pin (Y) { direction : output; function : "A'"; }
  }
}
"""

_BUFFER_LIB = _INVERTER_LIB.replace('function : "A\'"', 'function : "A"')

_SAT_SUCCESS_TEXT = "SAT proof finished - no model found: SUCCESS!\n"
_NETLIST = "module top(a, y);\n  input a;\n  output y;\nendmodule\n"


@pytest.fixture(autouse=True)
def _bare_name_yosys_resolution(monkeypatch):
    """Resolve ``yosys`` to its bare name, so the stubbed-engine tests run on
    a host with no Yosys install (the stub ``tests/test_equiv_envelope.py``
    uses)."""
    real_which = shutil.which

    def fake_which(cmd, *args, **kwargs):
        if cmd == "yosys":
            return cmd
        return real_which(cmd, *args, **kwargs)

    monkeypatch.setattr(paths_module.shutil, "which", fake_which)


@pytest.fixture
def stubbed_yosys(monkeypatch):
    """A ``subprocess.run`` stand-in that proves every script and leaves the
    netlist behind, so ``run_equiv`` reaches ``_build_report``. A script that
    dumps a design (the pre-proof opaque-instance check, issue #10887) gets an
    empty one: no instance of a declared blackbox."""

    def run(cmd, **kwargs):
        if cmd[1:] == ["-V"]:
            return fake_completed(stdout="Yosys 0.67 (git sha1 deadbeef)\n")
        script = Path(cmd[2]).read_text(encoding="utf-8")
        for dump in re.findall(r"^write_json (\S+)$", script, re.MULTILINE):
            Path(dump).write_text('{"modules": {}}', encoding="utf-8")
        Path(cmd[2]).with_name("equiv_netlist.v").write_text(_NETLIST, encoding="utf-8")
        return fake_completed(stdout=_SAT_SUCCESS_TEXT)

    monkeypatch.setattr(equiv.subprocess, "run", run)


def _write(path: Path, text: str) -> str:
    path.write_text(text, encoding="utf-8")
    return str(path)


def _side(sources: list[str], **extra) -> dict:
    return {"sources": sources, "top": "top", **extra}


def _scenario(directory: Path, **request_extra) -> tuple[str, dict, dict]:
    """Write ``gold.v``/``gate.v`` and a request carrying ``request_extra``
    (e.g. ``gate={"liberty": "cells.lib"}``); the request path and the sides
    resolved the way a run and ``--check`` resolve them."""
    directory.mkdir(parents=True, exist_ok=True)
    _write(directory / "gold.v", _RTL)
    _write(directory / "gate.v", _GATE_NETLIST)
    request = {"gold": _side(["gold.v"]), "gate": _side(["gate.v"])}
    request.update(request_extra)
    request_path = _write(directory / "r.json", json.dumps(request))
    request_dir = str(directory)
    return (
        request_path,
        equiv._resolve_side(request["gold"], request_dir, "gold"),
        equiv._resolve_side(request["gate"], request_dir, "gate"),
    )


def _commit(tmp_path: Path, input_block: dict) -> str:
    """A committed envelope around a ``provenance.input`` block."""
    return _write(
        tmp_path / "report.json",
        json.dumps(
            {
                "schema_version": 1,
                "status": "equivalent",
                "provenance": {"input": input_block},
            }
        ),
    )


def _input_block(gold: dict, gate: dict, *liberties: Path) -> dict:
    """A ``provenance.input`` block: the sources-only digest of the resolved
    sides, plus -- when ``liberties`` are given -- their digest, written out
    rather than taken from the code under test."""
    block = {"content_hash": equiv._equiv_input_hash(gold, gate), "role": "source"}
    if len(liberties) == 1:
        block["aux_content_hash"] = content_hash(str(liberties[0]))
    elif liberties:
        block["aux_content_hash"] = combined_content_hash(
            [str(path) for path in liberties]
        )
    return block


def _entry(result: dict, field: str) -> dict:
    """The one ``checks[]`` entry named ``field``."""
    entries = [check for check in result["checks"] if check["field"] == field]
    assert len(entries) == 1, result["checks"]
    return entries[0]


def test_report_records_the_liberty_digest_beside_an_untouched_content_hash(
    tmp_path, stubbed_yosys
):
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    liberty_request, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], liberty="cells.lib")
    )
    plain_request, _, _ = _scenario(tmp_path / "plain")

    report = run_equiv(liberty_request)
    plain = run_equiv(plain_request)

    assert report["status"] == plain["status"] == "equivalent"
    assert report["provenance"]["input"] == _input_block(
        gold, gate, tmp_path / "cells.lib"
    )
    assert list(report["provenance"]["input"]) == [
        "content_hash",
        "role",
        "aux_content_hash",
    ]
    assert plain["provenance"]["input"] == {
        "content_hash": report["provenance"]["input"]["content_hash"],
        "role": "source",
    }


@pytest.mark.parametrize(
    ("gold_liberty", "gate_liberty", "hashed"),
    [
        (None, "cells.lib", ["cells.lib"]),
        ("cells.lib", None, ["cells.lib"]),
        ("cells.lib", "other.lib", ["cells.lib", "other.lib"]),
        ("cells.lib", "cells.lib", ["cells.lib", "cells.lib"]),
    ],
)
def test_aux_hash_recipe(tmp_path, gold_liberty, gate_liberty, hashed):
    """One file is its own content hash, several the combined digest -- the
    two shapes ``content_hash`` takes for ``sources``. One file on both
    sides is hashed twice, as a source that appears on both sides is."""
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    _write(tmp_path / "other.lib", _BUFFER_LIB)
    _, gold, gate = _scenario(
        tmp_path,
        gold=_side(["gold.v"], liberty=gold_liberty),
        gate=_side(["gate.v"], liberty=gate_liberty),
    )

    assert (
        equiv._equiv_aux_hash(gold, gate)
        == _input_block(gold, gate, *(tmp_path / name for name in hashed))[
            "aux_content_hash"
        ]
    )


def test_aux_hash_does_not_depend_on_which_side_declares_which_liberty(tmp_path):
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    _write(tmp_path / "other.lib", _BUFFER_LIB)
    _, gold, gate = _scenario(
        tmp_path,
        gold=_side(["gold.v"], liberty="cells.lib"),
        gate=_side(["gate.v"], liberty="other.lib"),
    )
    _, swapped_gold, swapped_gate = _scenario(
        tmp_path,
        gold=_side(["gold.v"], liberty="other.lib"),
        gate=_side(["gate.v"], liberty="cells.lib"),
    )

    assert equiv._equiv_aux_hash(gold, gate) == equiv._equiv_aux_hash(
        swapped_gold, swapped_gate
    )


def test_sides_without_a_liberty_hash_to_nothing(tmp_path):
    _, gold, gate = _scenario(tmp_path)

    assert equiv._equiv_aux_hash(gold, gate) is None


def test_check_legacy_source_digest_preserves_auxiliary_drift(tmp_path):
    liberty = tmp_path / "cells.lib"
    _write(liberty, _INVERTER_LIB)
    _write(tmp_path / "a_gold.v", _RTL)
    request, gold, gate = _scenario(
        tmp_path, gold=_side(["a_gold.v"]), gate=_side(["gate.v"], liberty=liberty.name)
    )
    block = _input_block(gold, gate, liberty)
    current = block["content_hash"]
    legacy = legacy_combined_content_hash(gold["sources"] + gate["sources"])
    assert legacy is not None and legacy != current
    committed = _commit(tmp_path, {**block, "content_hash": legacy})

    result = check_equiv_report(committed, request)
    assert result["status"] == "match"
    assert _entry(result, SOURCES_FIELD)["actual"] == current

    _write(liberty, _BUFFER_LIB)
    result = check_equiv_report(committed, request)
    assert result["status"] == "drifted"
    assert _entry(result, SOURCES_FIELD)["match"]
    assert not _entry(result, AUX_FIELD)["match"]

    _write(liberty, _INVERTER_LIB)
    _write(tmp_path / "a_gold.v", _RTL + "// edit\n")
    result = check_equiv_report(committed, request)
    assert result["status"] == "drifted"
    assert not _entry(result, SOURCES_FIELD)["match"]
    assert _entry(result, AUX_FIELD)["match"]


def test_check_matches_on_an_unchanged_liberty(tmp_path):
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], liberty="cells.lib")
    )
    committed = _commit(tmp_path, _input_block(gold, gate, tmp_path / "cells.lib"))

    result = check_equiv_report(committed, request_path)

    assert result["status"] == "match"
    assert [(check["field"], check["match"]) for check in result["checks"]] == [
        *[(field, True) for field in (SOURCES_FIELD, *SIDE_VALUE_FIELDS)],
        (AUX_FIELD, True),
    ]
    assert "skipped" not in result


@pytest.mark.parametrize("side", ["gold", "gate"])
def test_check_drifts_when_that_sides_liberty_is_edited(tmp_path, side):
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    source = "gold.v" if side == "gold" else "gate.v"
    request_path, gold, gate = _scenario(
        tmp_path, **{side: _side([source], liberty="cells.lib")}
    )
    recorded = content_hash(str(tmp_path / "cells.lib"))
    committed = _commit(tmp_path, _input_block(gold, gate, tmp_path / "cells.lib"))

    _write(tmp_path / "cells.lib", _BUFFER_LIB)
    result = check_equiv_report(committed, request_path)

    assert result["status"] == "drifted"
    assert _entry(result, SOURCES_FIELD)["match"] is True
    assert _entry(result, AUX_FIELD) == {
        "field": AUX_FIELD,
        "expected": recorded,
        "actual": content_hash(str(tmp_path / "cells.lib")),
        "match": False,
    }


def test_check_of_a_request_without_a_liberty_is_unchanged(tmp_path):
    request_path, gold, gate = _scenario(tmp_path)
    sources_hash = equiv._equiv_input_hash(gold, gate)
    committed = _commit(tmp_path, _input_block(gold, gate))

    result = check_equiv_report(committed, request_path)

    assert result["status"] == "match"
    assert [check["field"] for check in result["checks"]] == [
        SOURCES_FIELD,
        *SIDE_VALUE_FIELDS,
    ]
    assert result["checks"][0] == {
        "field": SOURCES_FIELD,
        "expected": sources_hash,
        "actual": sources_hash,
        "match": True,
    }
    assert "skipped" not in result


def test_check_of_a_report_predating_the_field_is_a_partial_match(tmp_path):
    """A report written before the field existed pins no liberty, so there is
    nothing to compare: the sources still verify, and the payload says the
    liberty is unverified instead of reading as a full ``match``."""
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], liberty="cells.lib")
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


def test_check_drifts_when_the_request_no_longer_declares_the_liberty(tmp_path):
    """The mirror case: the report was proved with a liberty the request has
    since dropped, so it does not reproduce from this request."""
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], liberty="cells.lib")
    )
    committed = _commit(tmp_path, _input_block(gold, gate, tmp_path / "cells.lib"))
    request_path, _, _ = _scenario(tmp_path)

    result = check_equiv_report(committed, request_path)

    assert result["status"] == "drifted"
    assert _entry(result, AUX_FIELD)["actual"] is None
    assert "skipped" not in result


def test_check_never_matches_a_recorded_null_aux_hash(tmp_path):
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], liberty="cells.lib")
    )
    committed = _commit(
        tmp_path, {**_input_block(gold, gate), "aux_content_hash": None}
    )

    result = check_equiv_report(committed, request_path)

    assert result["status"] == "drifted"
    assert _entry(result, AUX_FIELD)["match"] is False
    assert "skipped" not in result


def test_check_matches_the_same_bytes_at_a_different_absolute_path(tmp_path):
    """The remote round-trip (issue #2280): the report was written against
    one checkout's paths and is verified from a copy elsewhere."""
    remote, local = tmp_path / "remote", tmp_path / "local"
    for directory in (remote, local):
        directory.mkdir()
        _write(directory / "cells.lib", _INVERTER_LIB)
    gate = _side(["gate.v"], liberty="cells.lib")
    _, remote_gold, remote_gate = _scenario(remote, gate=gate)
    local_request, _, _ = _scenario(local, gate=gate)
    committed = _commit(
        tmp_path, _input_block(remote_gold, remote_gate, remote / "cells.lib")
    )

    result = check_equiv_report(committed, local_request)

    assert result["status"] == "match"
    assert _entry(result, AUX_FIELD)["match"] is True


def test_cli_names_the_drifted_liberty_hash(tmp_path, capsys):
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], liberty="cells.lib")
    )
    committed = _commit(tmp_path, _input_block(gold, gate, tmp_path / "cells.lib"))
    _write(tmp_path / "cells.lib", _BUFFER_LIB)

    assert main(["equiv", request_path, "--check", committed, "--format", "json"]) == 3
    assert json.loads(capsys.readouterr().out)["status"] == "drifted"

    assert main(["equiv", request_path, "--check", committed, "--format", "text"]) == 3
    out = capsys.readouterr().out
    assert "status: drifted" in out
    assert "  [OK] provenance.input.content_hash" in out
    assert "  [DRIFTED] provenance.input.aux_content_hash" in out


def test_cli_prints_the_unverified_liberty_of_an_older_report(tmp_path, capsys):
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    request_path, gold, gate = _scenario(
        tmp_path, gate=_side(["gate.v"], liberty="cells.lib")
    )
    committed = _commit(tmp_path, _input_block(gold, gate))

    assert main(["equiv", request_path, "--check", committed, "--format", "text"]) == 0
    out = capsys.readouterr().out
    assert "status: match" in out
    assert "  [OK] provenance.input.content_hash" in out
    assert "  [SKIPPED] provenance.input.aux_content_hash: " in out
    assert "unverified" in out


@pytest.mark.skipif(not HAVE_YOSYS, reason="yosys is not installed on this machine")
@pytest.mark.parametrize("engine", ["yosys", "yosys-sequential"])
@pytest.mark.parametrize(
    ("edited", "fresh_exit"),
    [
        (_BUFFER_LIB, 3),
        (_INVERTER_LIB + "/* revised */\n", 0),
    ],
    ids=["verdict-flipping-edit", "comment-only-edit"],
)
def test_edited_liberty_drifts_a_committed_real_report(
    tmp_path, capsys, engine, edited, fresh_exit
):
    """Commit an ``equivalent`` report, edit only the liberty, and the check
    drifts -- where a fresh proof returns ``fresh_exit`` (a counterexample
    for the buffer, ``equivalent`` for the comment)."""
    _write(tmp_path / "cells.lib", _INVERTER_LIB)
    request_path, _, _ = _scenario(
        tmp_path, gate=_side(["gate.v"], liberty="cells.lib"), engine=engine
    )

    assert main(["equiv", request_path, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "equivalent"
    assert report["provenance"]["input"] == _input_block(
        report["gold"], report["gate"], tmp_path / "cells.lib"
    )
    committed = _commit(tmp_path, report["provenance"]["input"])
    assert main(["equiv", request_path, "--check", committed, "--format", "json"]) == 0
    capsys.readouterr()

    _write(tmp_path / "cells.lib", edited)

    assert main(["equiv", request_path, "--check", committed, "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert _entry(result, SOURCES_FIELD)["match"] is True
    assert _entry(result, AUX_FIELD)["match"] is False
    assert main(["equiv", request_path, "--format", "json"]) == fresh_exit
