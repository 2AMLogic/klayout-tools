"""``klt pex --check`` re-verifies a committed report's recorded inputs
(issue #10806), library level: :func:`klayout_tools.pex_report_check
.check_pex_report` over a fixture report. The CLI half is
``tests/test_pex_report_check_cli.py``.
"""

from __future__ import annotations

import gzip
import json
import os
from types import SimpleNamespace

import pytest

from helpers.pex_report_check import (
    BODY,
    DRIFTED,
    DUT,
    EDIT,
    FILES,
    LAYOUT_FIELD,
    REFERENCE,
    REQUEST,
    ROLES,
    _command_envelope,
    _drifted,
    _envelope,
    _extract_only_envelope,
    _row,
    _sha,
    _write,
)
from helpers.pex_report_check import tree as tree
from klayout_tools.pex_errors import PexError
from klayout_tools.pex_report_check import check_pex_report, pex_schematic_inputs

#: ``not_checked`` codes every report carries, whatever its mode.
ALWAYS_UNCHECKED = ["nested_includes", "deck", "def_pins", "extracted_netlist"]

#: Stands for "the report has no ``testbenches`` key".
NO_KEY = object()

#: ``checks[].field`` of a list that cannot be read or has lost an entry.
TESTBENCHES = "testbenches"


def _with_testbenches(data: dict, value) -> dict:
    if value is NO_KEY:
        del data["testbenches"]
    else:
        data["testbenches"] = value
    return data


def test_intact_report_matches_and_lists_every_recorded_identity(tree):
    result = check_pex_report(_write(tree, _envelope(tree)))
    assert result["status"] == "match"
    assert result["mode"] == "check"
    assert result["schema_version"] == 1
    assert [check["field"] for check in result["checks"]] == list(ROLES)
    for check in result["checks"]:
        assert check["match"] is True
        assert check["actual"] == check["expected"]
        assert check["expected"].startswith("sha256:")
        assert "error" not in check and "input_not_found" not in check
    assert result["not_checked"] == [*ALWAYS_UNCHECKED, "request_files"]


@pytest.mark.parametrize("role", ROLES)
def test_edited_input_is_drifted_naming_the_field(tree, role):
    report = _write(tree, _envelope(tree))
    getattr(tree, FILES[role]).write_bytes(
        getattr(tree, FILES[role]).read_bytes() + EDIT
    )
    result = check_pex_report(report)
    assert result["status"] == "drifted"
    assert _drifted(result) == DRIFTED[role]
    row = _row(result, DRIFTED[role][0])
    assert row["expected"] != row["actual"]
    assert row["actual"] == _sha(getattr(tree, FILES[role]))


@pytest.mark.parametrize("role", ROLES)
def test_deleted_input_is_a_non_match(tree, role):
    report = _write(tree, _envelope(tree))
    path = getattr(tree, FILES[role])
    recorded = _sha(path)
    path.unlink()
    result = check_pex_report(report)
    assert result["status"] == "drifted"
    assert _drifted(result) == DRIFTED[role]
    for field in DRIFTED[role]:
        row = _row(result, field)
        assert (row["expected"], row["actual"], row["match"]) == (
            recorded,
            None,
            False,
        )
        assert row["input_not_found"]["resolved"] == str(path)


@pytest.mark.parametrize("role", ROLES)
@pytest.mark.parametrize("scope", ["external", "absent"])
def test_redacted_path_is_a_non_match_never_a_pass(tree, role, scope):
    """A digest stays recorded when its path is redacted; the check must
    still refuse to call it verified (issue #10806 AC 4)."""
    data = _envelope(tree)
    if role == LAYOUT_FIELD:
        data["layout"] = {"path": None, "scope": scope}
    elif role == REFERENCE:
        data["reference_netlist"] = {"path": None, "scope": scope}
    else:
        key = role.split(".", 1)[1]
        data["testbenches"][0][key] = {"path": None, "scope": scope}
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    row = _row(result, role)
    assert (row["actual"], row["match"]) == (None, False)
    assert scope in row["error"]
    assert "input_not_found" not in row


def test_report_outside_every_checkout_cannot_place_repo_paths(tree):
    """A ``scope: "repo"`` echo resolves against the report's checkout; with
    none, every row is a non-match that says nothing was looked for."""
    (tree.root / ".git").rmdir()
    result = check_pex_report(_write(tree, _envelope(tree)))
    assert result["status"] == "drifted"
    assert _drifted(result) == list(ROLES)
    for check in result["checks"]:
        assert check["actual"] is None
        assert "no git checkout" in check["input_not_found"]["hint"]
        assert "error" not in check


@pytest.mark.parametrize(
    "provenance",
    [
        {"input": None},
        {"input": {"role": "layout"}},
        {},
        None,
    ],
)
def test_report_without_a_layout_hash_is_not_a_match(tree, provenance):
    data = _envelope(tree)
    data["provenance"] = provenance
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    row = _row(result, LAYOUT_FIELD)
    assert (row["expected"], row["match"]) == (None, False)
    assert "content_hash" in row["error"]
    assert _drifted(result) == [LAYOUT_FIELD]


def test_legacy_report_without_netlist_digests_is_not_a_match(tree):
    """A pre-#2875 envelope: no ``measurement`` block, no schematic-side
    digests. Its layout verifies; it is still not ``match``."""
    data = _envelope(tree)
    del data["measurement"]
    del data["reference_netlist_sha256"]
    for key in ("request_sha256", "netlist_sha256", "schematic_netlist_sha256"):
        del data["testbenches"][0][key]
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [REQUEST, BODY, DUT, REFERENCE]
    assert _row(result, LAYOUT_FIELD)["match"] is True
    for field in (REQUEST, BODY, DUT, REFERENCE):
        row = _row(result, field)
        assert (row["expected"], row["actual"], row["match"]) == (None, None, False)
        assert f"{field}_sha256" in row["error"]


def test_legacy_bare_string_paths_resolve_from_the_working_directory(tree, monkeypatch):
    """A pre-#1261 report echoes plain paths; they anchor to the cwd, as
    every other ``--check`` reads them."""
    data = _envelope(tree)
    data["layout"] = "top.gds"
    data["reference_netlist"] = "dut.spice"
    data["testbenches"][0].update(
        request="gain-tb.json", netlist="gain-tb.spice", schematic_netlist="dut.spice"
    )
    report = _write(tree, data)
    monkeypatch.chdir(tree.root)
    assert check_pex_report(report)["status"] == "match"
    monkeypatch.chdir(tree.root.parent)
    assert check_pex_report(report)["status"] == "drifted"


def test_null_digest_for_a_recorded_testbench_input_is_a_non_match(tree):
    data = _envelope(tree)
    data["testbenches"][0]["netlist_sha256"] = None
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [BODY]


def test_extract_only_without_a_reference_is_checked_on_the_layout_alone(tree):
    result = check_pex_report(_write(tree, _extract_only_envelope(tree)))
    assert result["status"] == "match"
    assert [check["field"] for check in result["checks"]] == [LAYOUT_FIELD]


def test_extract_only_edited_layout_is_drifted(tree):
    report = _write(tree, _extract_only_envelope(tree))
    tree.layout.write_bytes(b"\x00\x06\x00\x02other")
    assert check_pex_report(report)["status"] == "drifted"


def test_extract_only_with_a_reference_checks_it(tree):
    result = check_pex_report(
        _write(tree, _extract_only_envelope(tree, reference=True))
    )
    assert result["status"] == "match"
    assert [check["field"] for check in result["checks"]] == [
        LAYOUT_FIELD,
        REFERENCE,
    ]


def test_extract_only_reference_without_a_digest_is_a_non_match(tree):
    data = _extract_only_envelope(tree, reference=True)
    data["reference_netlist_sha256"] = None
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [REFERENCE]


def test_extract_only_names_no_reference_but_records_a_digest_is_checked(tree):
    """Every recorded digest is compared, even one the mode did not owe."""
    data = _extract_only_envelope(tree)
    data["reference_netlist_sha256"] = _sha(tree.dut)
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [REFERENCE]
    assert "absent" in _row(result, REFERENCE)["error"]


def test_measure_command_report_is_checked_and_names_the_command_unchecked(tree):
    result = check_pex_report(_write(tree, _command_envelope(tree)))
    assert result["status"] == "match"
    assert [check["field"] for check in result["checks"]] == [
        LAYOUT_FIELD,
        REFERENCE,
    ]
    assert result["not_checked"] == [*ALWAYS_UNCHECKED, "measure_command"]


def test_measure_command_report_edited_reference_is_drifted(tree):
    report = _write(tree, _command_envelope(tree))
    tree.dut.write_bytes(tree.dut.read_bytes() + EDIT)
    result = check_pex_report(report)
    assert result["status"] == "drifted"
    assert _drifted(result) == [REFERENCE]


def test_measure_command_report_without_a_reference_digest_is_not_a_match(tree):
    data = _command_envelope(tree)
    data["reference_netlist_sha256"] = None
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [REFERENCE]


def test_a_testbench_mode_null_reference_digest_is_a_non_match(tree):
    """Only ``--extract-only`` may record no reference: a testbench-mode
    report owes one whatever its ``reference_netlist`` echo says."""
    data = _envelope(tree)
    data["reference_netlist"] = {"path": None, "scope": "absent"}
    data["reference_netlist_sha256"] = None
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [REFERENCE]


def test_gzip_report_is_read_by_content(tmp_path):
    tree = SimpleNamespace(
        root=tmp_path,
        layout=tmp_path / "top.gds",
        request=tmp_path / "r.json",
        body=tmp_path / "b.spice",
        dut=tmp_path / "d.spice",
    )
    (tmp_path / ".git").mkdir()
    for path in (tree.layout, tree.request, tree.body, tree.dut):
        path.write_bytes(b"x")
    report = tmp_path / "pex.json.gz"
    with gzip.open(report, "wt", encoding="utf-8") as handle:
        json.dump(_envelope(tree), handle)
    assert check_pex_report(str(report))["status"] == "match"


@pytest.mark.parametrize(
    "content",
    [b"", b"{not json", b"[1, 2]", b"null"],
)
def test_unparseable_report_raises_pex_error(tmp_path, content):
    report = tmp_path / "pex.json"
    report.write_bytes(content)
    with pytest.raises(PexError):
        check_pex_report(str(report))


def test_missing_report_raises_pex_error(tmp_path):
    with pytest.raises(PexError, match="file not found"):
        check_pex_report(str(tmp_path / "absent.json"))


def test_directory_report_raises_pex_error(tmp_path):
    with pytest.raises(PexError, match="not a file"):
        check_pex_report(str(tmp_path))


def test_signoff_and_check_share_one_enumeration():
    from klayout_tools import signoff

    assert signoff._pex_schematic_inputs is pex_schematic_inputs


def test_schematic_inputs_skip_digests_a_report_does_not_carry():
    envelope = {
        "testbenches": [
            {"request_sha256": "sha256:1"},
            "not an entry",
            {"request": {"path": "b.json", "scope": "repo"}},
        ],
        "reference_netlist_sha256": None,
    }
    assert pex_schematic_inputs(envelope) == [
        ("testbenches[0].request", None, "sha256:1")
    ]


def test_report_with_no_testbenches_key_is_checked_on_what_it_names(tree):
    """A report that omits ``testbenches`` altogether (nothing recorded it)
    owes no testbench digest; the layout and reference are still checked."""
    data = _command_envelope(tree)
    del data["testbenches"]
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "match"
    assert [check["field"] for check in result["checks"]] == [
        LAYOUT_FIELD,
        REFERENCE,
    ]
    assert pex_schematic_inputs(data) == [
        (REFERENCE, data["reference_netlist"], data["reference_netlist_sha256"])
    ]


@pytest.mark.parametrize("mode", ["testbench", "unknown-mode", None, NO_KEY])
@pytest.mark.parametrize(
    "value, field",
    [
        ([], "testbenches"),
        (NO_KEY, "testbenches"),
        (None, "testbenches"),
        ({}, "testbenches"),
        ("", "testbenches"),
        ([None], "testbenches[0]"),
    ],
)
def test_testbenches_that_cannot_be_read_are_not_a_match(tree, mode, value, field):
    """Only ``command`` and ``extract-only`` reports may have no testbench:
    anywhere else a lost or damaged list means the request and the simulation
    body were never compared."""
    data = _with_testbenches(_envelope(tree), value)
    if mode is NO_KEY:
        del data["measurement"]
    else:
        data["measurement"]["mode"] = mode
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [field]
    row = _row(result, field)
    assert (row["expected"], row["actual"]) == (None, None)
    assert f"{field} is absent, empty or malformed" in row["error"]


@pytest.mark.parametrize("envelope", [_command_envelope, _extract_only_envelope])
@pytest.mark.parametrize(
    "value, field",
    [({}, "testbenches"), ("", "testbenches"), ([None], "testbenches[0]")],
)
def test_malformed_testbenches_are_not_a_match_in_any_mode(
    tree, envelope, value, field
):
    result = check_pex_report(_write(tree, _with_testbenches(envelope(tree), value)))
    assert _drifted(result) == [field]


@pytest.mark.parametrize("role", ROLES)
def test_unreadable_input_is_a_drifted_row_with_an_error(tree, role):
    report = _write(tree, _envelope(tree))
    path = getattr(tree, FILES[role])
    recorded = _sha(path)
    path.chmod(0)
    if os.access(path, os.R_OK):
        pytest.skip("this user can read a mode-000 file")
    result = check_pex_report(report)
    assert result["status"] == "drifted"
    assert _drifted(result) == DRIFTED[role]
    for field in DRIFTED[role]:
        row = _row(result, field)
        assert (row["expected"], row["actual"]) == (recorded, None)
        assert row["error"].startswith("could not read this input: ")
        assert "Permission denied" in row["error"]


def _two_testbench_envelope(tree) -> dict:
    """Two testbenches, each named by a ``delta[]`` row."""
    data = _envelope(tree)
    data["testbenches"] *= 2
    data["delta"] = [{"testbench": "a"}, {"testbench": "a"}, {"testbench": "b"}]
    return data


def test_delta_naming_every_listed_testbench_is_a_match(tree):
    result = check_pex_report(_write(tree, _two_testbench_envelope(tree)))
    assert result["status"] == "match"
    assert TESTBENCHES not in [check["field"] for check in result["checks"]]


@pytest.mark.parametrize("removed", [0, 1])
def test_one_removed_testbenches_entry_of_several_is_not_a_match(tree, removed):
    data = _two_testbench_envelope(tree)
    del data["testbenches"][removed]
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "drifted"
    assert _drifted(result) == [TESTBENCHES]
    assert result["checks"][1]["field"] == TESTBENCHES
    assert (
        "name 2 testbench(es) but testbenches holds 1"
        in (_row(result, TESTBENCHES)["error"])
    )


@pytest.mark.parametrize("envelope", [_command_envelope, _extract_only_envelope])
def test_emptied_testbenches_with_delta_rows_is_not_a_match_in_any_mode(tree, envelope):
    data = envelope(tree)
    data["delta"] = [{"testbench": "a"}]
    result = check_pex_report(_write(tree, data))
    assert _drifted(result) == [TESTBENCHES]
    assert (
        "name 1 testbench(es) but testbenches holds 0"
        in (_row(result, TESTBENCHES)["error"])
    )


@pytest.mark.parametrize(
    "delta",
    [None, {}, ["not a row"], [{}], [{"testbench": None}], [{"testbench": ["a"]}]],
)
def test_delta_rows_naming_no_testbench_owe_none(tree, delta):
    data = _command_envelope(tree)
    data["delta"] = delta
    assert check_pex_report(_write(tree, data))["status"] == "match"


@pytest.mark.parametrize(
    "key, value, code",
    [
        (
            "device_only_netlist",
            {"path": "device-only.spice", "scope": "repo"},
            "device_only_netlist",
        ),
        (
            "schematic_flatten",
            {"netlist": {"path": None, "scope": "external"}},
            "flattened_schematic",
        ),
    ],
)
def test_output_netlists_a_report_records_are_named_unchecked(tree, key, value, code):
    data = _envelope(tree)
    data[key] = value
    result = check_pex_report(_write(tree, data))
    assert result["status"] == "match"
    assert result["not_checked"] == [*ALWAYS_UNCHECKED, "request_files", code]
    data[key] = None
    assert code not in check_pex_report(_write(tree, data))["not_checked"]
