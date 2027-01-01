"""Item-8 metric bindings into a list: the element's own corner label
(issue #12507).

A digit segment in a binding's ``field`` (``result.1.fmax_mhz``) selects a
list element by position. klt's multi-corner reports label each element with
its corner, and nothing compared that label with the corner the binding is
filed under, so a mis-indexed binding attested one corner's value as
another's and passed. A metric check now fails when the selected element is
labelled as a *different declared corner*; a label that matches no declared
corner cannot be judged and is left alone.

Split from ``tests/test_signoff_attest_item8.py``, which sits at the per-file
size ratchet's 500-line limit. The walker both item 8 and item 9 read through
is covered in ``tests/test_signoff_attest_json_walk.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from klayout_tools import signoff_attest_item8 as item8
from klayout_tools.cli import main
from klayout_tools.signoff_attest import (
    build_attestation,
    check_attestation,
    render_envelope,
)
from klayout_tools.signoff_attest_metric_value import (
    element_corner,
    other_declared_corner,
)
from klayout_tools.signoff_attest_text import attestation_check_line
from test_signoff_attest_item8 import _PASS

_CITED = "sim/corners.json"
_LEAVES = {"fmax": "fmax_mhz", "area": "area_um2", "power": "power_mw"}
#: The issue's reproduction: one cited envelope, one list element per corner.
_ROWS = [
    {"corner": "tt", "fmax_mhz": 400.0, "area_um2": 10.0, "power_mw": 1.0},
    {"corner": "ss", "fmax_mhz": 300.0, "area_um2": 10.0, "power_mw": 0.9},
]
#: The keys a ``metric`` check carried before this change, and still does
#: when it passes: ``--check`` reports a fresh-only key as drift.
_PASSING_KEYS = {
    "check",
    "role",
    "corner",
    "metric",
    "envelope",
    "field",
    "value",
    "passed",
}


def _repo(tmp_path, **document) -> Path:
    """An item-8 repository citing one envelope that carries ``document``."""
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / "docs").mkdir()
    (repo / "sim").mkdir()
    (repo / "docs" / "report.md").write_text("# characterization\n")
    envelope = {
        "schema_version": 1,
        "kind": "generic",
        "status": "pass",
        "t1_item": 8,
        "summary": "corner sweep",
        "source": "docs/report.md",
        **document,
    }
    (repo / _CITED).write_text(json.dumps(envelope))
    return repo


def _inventory(corners=("tt", "ss"), prefix="result", **rebound) -> dict:
    """Every metric bound to its own corner's element (``<prefix>.<index>``),
    except the ``"<corner>.<metric>"`` pairs in ``rebound``, which take the
    given dotted field or whole binding."""
    metrics = {
        corner: {
            name: {"envelope": _CITED, "field": f"{prefix}.{index}.{leaf}"}
            for name, leaf in _LEAVES.items()
        }
        for index, corner in enumerate(corners)
    }
    for pair, binding in rebound.items():
        corner, name = pair.rsplit(".", 1)
        metrics[corner][name] = (
            {"envelope": _CITED, "field": binding}
            if isinstance(binding, str)
            else {"envelope": _CITED, **binding}
        )
    return {
        "schema_version": 1,
        "kind": "t1-attestation-inventory",
        "t1_item": 8,
        "report": "docs/report.md",
        "spec_rows": ["timing"],
        "citations": {"timing": [_CITED]},
        "envelope_checks": {_CITED: _PASS},
        "corners": list(corners),
        "metrics": metrics,
    }


def _write(repo: Path, inventory: dict) -> str:
    path = repo / "inventory.json"
    path.write_text(json.dumps(inventory))
    return str(path)


def _attest(repo: Path, inventory: dict) -> dict:
    return build_attestation(8, _write(repo, inventory))


def _metrics(envelope: dict) -> dict[tuple[str, str], dict]:
    return {
        (c["corner"], c["metric"]): c
        for c in envelope["attestation"]["checks"]
        if c["check"] == "metric"
    }


def _failed(envelope: dict) -> list[tuple[str, str]]:
    """``(corner, metric)`` of each failed check; anything else fails loudly."""
    return [
        (c["corner"], c["metric"])
        for c in envelope["attestation"]["checks"]
        if not c["passed"]
    ]


_MIS_INDEXED = {"tt.fmax": "result.1.fmax_mhz"}


# --------------------------------------------------------------------------- #
# The reproduction: tt/fmax reads the ss element
# --------------------------------------------------------------------------- #


def test_reproduction_fails_only_the_mis_indexed_check(tmp_path, capsys):
    repo = _repo(tmp_path, result=_ROWS)
    inventory = _write(repo, _inventory(**_MIS_INDEXED))
    capsys.readouterr()

    argv = ["signoff", "--attest", "8", "--inventory", inventory, "--format", "json"]
    code = main(argv)

    envelope = json.loads(capsys.readouterr().out)
    assert code != 0
    assert envelope["status"] == "fail"
    assert _failed(envelope) == [("tt", "fmax")]
    attestation = envelope["attestation"]
    assert (attestation["check_count"], attestation["passed_count"]) == (11, 10)
    # ``field`` and ``value`` are still recorded; the label is additive, so a
    # wrong corner is told apart from a missing value (``value: null``).
    assert _metrics(envelope)[("tt", "fmax")] == {
        "check": "metric",
        "role": "digital",
        "corner": "tt",
        "metric": "fmax",
        "envelope": _CITED,
        "field": "result.1.fmax_mhz",
        "value": 300.0,
        "passed": False,
        "element_corner": "ss",
    }


def test_text_line_names_both_corners(tmp_path, capsys):
    repo = _repo(tmp_path, result=_ROWS)
    inventory = _write(repo, _inventory(**_MIS_INDEXED))
    capsys.readouterr()

    assert main(["signoff", "--attest", "8", "--inventory", inventory]) != 0

    lines = capsys.readouterr().out.splitlines()
    assert (
        "[FAIL] digital tt fmax: 300.0 (field result.1.fmax_mhz selects the "
        "list element labelled ss, not tt)"
    ) in lines
    assert "[PASS] digital ss fmax: 300.0" in lines
    assert [line for line in lines if line.startswith("[FAIL]")] == [
        line for line in lines if "tt fmax" in line
    ]


def test_a_wrong_corner_with_no_usable_value_reports_both(tmp_path):
    rows = [dict(_ROWS[0]), {**_ROWS[1], "fmax_mhz": "n/a"}]
    repo = _repo(tmp_path, result=rows)

    check = _metrics(_attest(repo, _inventory(**_MIS_INDEXED)))[("tt", "fmax")]

    assert (check["value"], check["passed"]) == (None, False)
    assert check["element_corner"] == "ss"
    assert attestation_check_line(check) == (
        "[FAIL] digital tt fmax: missing (field result.1.fmax_mhz selects the "
        "list element labelled ss, not tt)"
    )


@pytest.mark.parametrize("name", sorted(_LEAVES))
def test_every_metric_is_covered(tmp_path, name):
    repo = _repo(tmp_path, result=_ROWS)
    rebound = {f"ss.{name}": f"result.0.{_LEAVES[name]}"}

    envelope = _attest(repo, _inventory(**rebound))

    assert _failed(envelope) == [("ss", name)]
    assert _metrics(envelope)[("ss", name)]["element_corner"] == "tt"


# --------------------------------------------------------------------------- #
# Where the label is read from
# --------------------------------------------------------------------------- #


def test_nested_leaf_is_judged_by_its_list_elements_label(tmp_path):
    """A ``klt sta``-shaped ``corners[]``: the label sits on the list element,
    not on the object that directly holds the leaf."""
    names = ("ss_100C_1v60", "tt_025C_1v80")
    rows = [
        {
            "corner": corner,
            "fmax_mhz": 300.0 + index,
            "area_um2": 10.0,
            "power_breakdown_mw": {"total": 0.9 + index, "leakage": 0.1},
        }
        for index, corner in enumerate(names)
    ]
    repo = _repo(tmp_path, corners=rows)
    rebound = {
        "ss_100C_1v60.power": "corners.1.power_breakdown_mw.total",
        "tt_025C_1v80.power": "corners.1.power_breakdown_mw.total",
    }

    envelope = _attest(repo, _inventory(names, "corners", **rebound))

    assert envelope["status"] == "fail"
    assert _failed(envelope) == [("ss_100C_1v60", "power")]
    check = _metrics(envelope)[("ss_100C_1v60", "power")]
    assert check["field"] == "corners.1.power_breakdown_mw.total"
    assert (check["value"], check["element_corner"]) == (1.9, "tt_025C_1v80")


def test_a_corner_id_label_is_checked_the_same_way(tmp_path):
    """A ``klt sim``-shaped ``corners[]`` labels its elements ``corner_id``."""
    rows = [{"corner_id": r["corner"], **r} for r in _ROWS]
    for row in rows:
        del row["corner"]
    repo = _repo(tmp_path, result=rows)

    envelope = _attest(repo, _inventory(**_MIS_INDEXED))

    assert envelope["status"] == "fail"
    assert _failed(envelope) == [("tt", "fmax")]
    assert _metrics(envelope)[("tt", "fmax")]["element_corner"] == "ss"


def test_a_reciprocal_binding_is_checked_the_same_way(tmp_path):
    rows = [{**r, "min_period_ns": 1000 / r["fmax_mhz"]} for r in _ROWS]
    repo = _repo(tmp_path, result=rows)
    period = {"transform": "reciprocal", "scale": 1000}
    rebound = {
        "tt.fmax": {"field": "result.1.min_period_ns", **period},
        "ss.fmax": {"field": "result.1.min_period_ns", **period},
    }

    envelope = _attest(repo, _inventory(**rebound))

    assert _failed(envelope) == [("tt", "fmax")]
    wrong, right = (_metrics(envelope)[(c, "fmax")] for c in ("tt", "ss"))
    assert wrong["element_corner"] == "ss"
    assert wrong["value"] == pytest.approx(300.0)
    assert (wrong["raw_value"], wrong["transform"], wrong["scale"]) == (
        rows[1]["min_period_ns"],
        "reciprocal",
        1000,
    )
    assert right["passed"] is True and "element_corner" not in right


_LEAF = {"f": 1}


@pytest.mark.parametrize(
    ("nodes", "label"),
    [
        pytest.param([[{}], {"corner": "ss"}, 1], "ss", id="corner"),
        pytest.param([[{}], {"corner_id": "ff"}, 1], "ff", id="corner_id"),
        pytest.param(
            [[{}], {"corner": "ss", "corner_id": "ff"}, 1], "ss", id="corner-first"
        ),
        # A non-string or empty ``corner`` is no label: ``corner_id`` is read.
        pytest.param(
            [[{}], {"corner": {"process": "tt"}, "corner_id": "ff"}, 1],
            "ff",
            id="non-string-corner",
        ),
        pytest.param(
            [[{}], {"corner": "", "corner_id": "ff"}, 1], "ff", id="empty-corner"
        ),
        pytest.param(
            [[{}], {"corner": 3, "corner_id": None}, 1], None, id="no-string-label"
        ),
        pytest.param([[{}], _LEAF, 1], None, id="unlabelled"),
        # The innermost labelled object wins; an unlabelled one below the
        # element does not hide the element's label.
        pytest.param(
            [[{}], {"corner": "ss"}, {"corner": "ff"}, 1], "ff", id="innermost"
        ),
        pytest.param([[{}], {"corner": "ss"}, _LEAF, 1], "ss", id="nested-leaf"),
        pytest.param(
            [[{}], {"corner": "ss"}, [{}], {"corner": "ff"}, 1], "ff", id="inner-list"
        ),
        pytest.param(
            [[{}], {"corner": "ss"}, [{}], _LEAF, 1], "ss", id="inner-list-unlabelled"
        ),
        # Nothing above the first selected list element is read.
        pytest.param(
            [{"corner": "ss"}, {"corner": "ss"}, 1], None, id="no-list-on-the-walk"
        ),
        pytest.param(
            [{"corner": "ss"}, [{}], _LEAF, 1], None, id="label-above-the-list"
        ),
        pytest.param([{"corner": "ss"}, [1, 2], 2], None, id="list-of-scalars"),
        pytest.param([{"corner": "ss"}, [{}]], None, id="walk-ends-at-the-list"),
        pytest.param([], None, id="empty-walk"),
    ],
)
def test_element_corner_reads_the_innermost_label_inside_the_element(nodes, label):
    assert element_corner(nodes) == label


@pytest.mark.parametrize(
    ("label", "expected"),
    [
        ("ss", "ss"),
        ("tt", None),  # the corner it is filed under
        ("tt_025C_1v80", None),  # matches no declared corner: not judged
        ("SS", None),  # names compare exactly
        (None, None),
    ],
)
def test_only_a_different_declared_corner_convicts(label, expected):
    assert other_declared_corner(label, "tt", ["tt", "ss"]) == expected


# --------------------------------------------------------------------------- #
# What keeps passing
# --------------------------------------------------------------------------- #


def _relabelled(**label) -> list[dict]:
    """``_ROWS`` with each element's ``corner`` label replaced by ``label``
    (a per-corner value), or dropped when none is given."""
    rows = []
    for row in _ROWS:
        rest = {k: v for k, v in row.items() if k != "corner"}
        rows.append({**{k: v[row["corner"]] for k, v in label.items()}, **rest})
    return rows


@pytest.mark.parametrize(
    ("document", "binding"),
    [
        pytest.param({"result": _ROWS}, {}, id="correct-bindings"),
        pytest.param(
            {
                "result": _relabelled(
                    corner={"tt": "tt_025C_1v80", "ss": "ss_100C_1v60"}
                )
            },
            _MIS_INDEXED,
            id="label-matches-no-declared-corner",
        ),
        pytest.param({"result": _relabelled()}, _MIS_INDEXED, id="no-label"),
        pytest.param(
            {"result": _relabelled(corner={"tt": {"process": "tt"}, "ss": 1})},
            _MIS_INDEXED,
            id="non-string-label",
        ),
        # ``result.0`` is a key of an object here, not a list position, and
        # each object is labelled as the *other* corner.
        pytest.param(
            {"result": {"0": _ROWS[1], "1": _ROWS[0]}}, {}, id="no-list-on-the-walk"
        ),
        pytest.param(
            {"run": {"corner": "ss", "rows": _relabelled()}},
            {"prefix": "run.rows"},
            id="label-outside-the-selected-element",
        ),
    ],
)
def test_bindings_that_cannot_be_convicted_keep_passing(tmp_path, document, binding):
    repo = _repo(tmp_path, **document)

    envelope = _attest(repo, _inventory(**binding))

    assert envelope["status"] == "pass"
    assert _failed(envelope) == []
    # A passing check gains no key, so a committed envelope does not drift.
    assert all(set(check) == _PASSING_KEYS for check in _metrics(envelope).values())


# --------------------------------------------------------------------------- #
# --check against an envelope committed before this change
# --------------------------------------------------------------------------- #


def _committed_before_the_change(repo: Path, inventory: dict, monkeypatch) -> str:
    """Write the envelope a klt without the label comparison produced: the
    same build with :func:`other_declared_corner` never convicting."""
    with monkeypatch.context() as patch:
        patch.setattr(item8, "other_declared_corner", lambda *_: None)
        envelope = _attest(repo, inventory)
    assert envelope["status"] == "pass"
    assert all(set(check) == _PASSING_KEYS for check in _metrics(envelope).values())
    committed = repo / "sim" / "item8.json"
    committed.write_text(render_envelope(envelope))
    return str(committed)


def test_check_matches_an_older_envelope_with_correct_bindings(tmp_path, monkeypatch):
    repo = _repo(tmp_path, result=_ROWS)
    inventory = _inventory()
    committed = _committed_before_the_change(repo, inventory, monkeypatch)

    result = check_attestation(8, _write(repo, inventory), committed)

    assert (result["status"], result["fresh_status"]) == ("match", "pass")
    assert result["drift"] == []


def test_check_drifts_on_an_older_envelope_with_a_mislabelled_binding(
    tmp_path, monkeypatch
):
    repo = _repo(tmp_path, result=_ROWS)
    inventory = _inventory(**_MIS_INDEXED)
    committed = _committed_before_the_change(repo, inventory, monkeypatch)

    result = check_attestation(8, _write(repo, inventory), committed)

    assert (result["status"], result["fresh_status"]) == ("drifted", "fail")
    named = {
        entry["field"].rsplit(".", 1)[-1]: entry
        for entry in result["drift"]
        if "check" in entry
    }
    assert set(named) == {"passed", "element_corner"}
    assert all(
        entry["check"]
        == {"role": "digital", "check": "metric", "corner": "tt", "metric": "fmax"}
        for entry in named.values()
    )
    assert (named["passed"]["committed"], named["passed"]["fresh"]) == (True, False)
    assert named["element_corner"]["fresh"] == "ss"
