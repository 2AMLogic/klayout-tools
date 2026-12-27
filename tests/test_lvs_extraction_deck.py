"""The inherited extraction deck of a pre-extracted ``layout.netlist`` (issue #11045).

``request.layout.extract_report`` names the ``klt extract`` report that wrote
the layout netlist. Its deck is recorded under ``provenance.extraction_deck``
once the report's ``netlist_sha256`` is shown to be the netlist's digest,
``klt lvs --check`` compares that hash, and ``--check --rerun`` replays the
report. ``klt signoff``'s reading of the block is covered in
``test_signoff_deck_drift_lvs_erc.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from klayout_tools._digest import sha256_file
from klayout_tools.cli import main
from klayout_tools.decks import deck_content_hash
from klayout_tools.extract import run_extract
from klayout_tools.lvs import (
    LvsError,
    _reconstruct_lvs_request,
    rerun_lvs_report,
    run_lvs,
)
from test_lvs import _write_flat_inverter_gds

RUNNING = deck_content_hash("sky130")
OTHER = "sha256:" + "ab" * 32
CHECK_FIELD = "provenance.extraction_deck.content_hash"
SCHEMA = Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
_SPICE = ".SUBCKT top A B\nR1 A B 1k\n.ENDS top\n"
_BLOCK = {"name": "sky130", "content_hash": RUNNING}
_REPO_REPORT = {"path": "extract.json", "scope": "repo"}
_CHECK_STATUSES = {0: "match", 3: "drifted", 4: "unverifiable"}


@pytest.fixture
def tmp_path(tmp_path):
    """Seed a ``.git`` marker so the report's paths are ``scope: "repo"``,
    the shape ``--rerun`` resolves (``test_lvs.py``'s own override)."""
    (tmp_path / ".git").mkdir()
    return tmp_path


def _write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def _netlists(tmp_path, text: str = _SPICE) -> None:
    """The pre-extracted layout netlist and an identical reference."""
    for name in ("layout.spice", "reference.spice"):
        (tmp_path / name).write_text(text)


def _extract_report(
    netlist: Path, deck_hash: str = RUNNING, *, deck_name: str = "sky130", **overrides
) -> dict:
    """A ``klt extract`` report for ``netlist``: enough of the envelope
    ``layout.extract_report`` reads."""
    report = {
        "schema_version": 8,
        "status": "extracted",
        "deck": deck_name,
        "netlist_path": "design.spice",
        "netlist_sha256": sha256_file(str(netlist)),
        "provenance": {
            "klt_version": "0.8.0",
            "deck": {"name": deck_name, "content_hash": deck_hash},
        },
    }
    report.update(overrides)
    return report


def _request(
    tmp_path,
    extract_report="extract.json",
    layout_extra=None,
    reference=None,
    *,
    request_dir=None,
) -> str:
    """A two-step request: the pre-extracted ``layout.spice`` against the
    reference, naming ``extract_report`` unless it is ``None``."""
    layout = {"netlist": str(tmp_path / "layout.spice"), "top": "top"}
    if extract_report is not None:
        layout["extract_report"] = extract_report
    layout.update(layout_extra or {})
    request = {
        "layout": layout,
        "reference": {
            "netlist": reference or str(tmp_path / "reference.spice"),
            "top": "top",
        },
    }
    return _write((request_dir or tmp_path) / "request.json", json.dumps(request))


def _flow(tmp_path, deck_hash: str = RUNNING, **overrides) -> tuple[str, str]:
    """Write both netlists and a matching extract report; return ``(request
    path, extract report path)``."""
    _netlists(tmp_path)
    report = _extract_report(tmp_path / "layout.spice", deck_hash, **overrides)
    return _request(tmp_path), _write(tmp_path / "extract.json", json.dumps(report))


def _commit(tmp_path, report: dict) -> str:
    return _write(tmp_path / "lvs.json", json.dumps(report))


def _check(capsys, path: str, *flags) -> dict:
    exit_status = main(["lvs", "--check", path, "--format", "json", *flags])
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == _CHECK_STATUSES[exit_status]
    return result


def _rows(result: dict) -> dict:
    return {check["field"]: check for check in result["checks"]}


def test_extract_report_records_the_deck_that_extracted_the_netlist(tmp_path):
    request, _ = _flow(tmp_path)

    report = run_lvs(request)

    assert report["status"] == "match"
    assert report["provenance"]["deck"] is None
    assert report["provenance"]["extraction_deck"] == {**_BLOCK, "report": _REPO_REPORT}
    jsonschema.validate(report, json.loads(SCHEMA.read_text()))


def test_request_without_extract_report_is_unchanged(tmp_path):
    _flow(tmp_path)
    without = run_lvs(_request(tmp_path, None))
    nulled = run_lvs(_request(tmp_path, "extract.json", {"extract_report": None}))

    assert "extraction_deck" not in without["provenance"]
    # Wall seconds are each run's own (issue #11432); nothing else differs.
    nulled.pop("timing"), without.pop("timing")
    assert nulled == without


def test_extract_report_is_honoured_beside_layout_deck(tmp_path):
    _flow(tmp_path, OTHER)

    report = run_lvs(_request(tmp_path, layout_extra={"deck": "sky130"}))

    assert report["provenance"]["deck"]["content_hash"] == RUNNING
    assert report["provenance"]["extraction_deck"]["content_hash"] == OTHER


def test_relative_extract_report_resolves_against_the_request_directory(tmp_path):
    _netlists(tmp_path)
    _write(
        tmp_path / "extract.json",
        json.dumps(_extract_report(tmp_path / "layout.spice")),
    )
    (tmp_path / "req").mkdir()

    report = run_lvs(
        _request(
            tmp_path,
            "../extract.json",
            {"netlist": "../layout.spice"},
            str(tmp_path / "reference.spice"),
            request_dir=tmp_path / "req",
        )
    )

    assert report["provenance"]["extraction_deck"]["report"] == _REPO_REPORT


def test_extract_report_outside_the_repository_is_recorded_as_external(
    tmp_path, tmp_path_factory
):
    _netlists(tmp_path)
    outside = tmp_path_factory.mktemp("outside")
    extract_report = _write(
        outside / "extract.json",
        json.dumps(_extract_report(tmp_path / "layout.spice")),
    )

    report = run_lvs(_request(tmp_path, extract_report))

    assert report["provenance"]["extraction_deck"]["report"] == {
        "path": None,
        "scope": "external",
    }


def test_a_real_extract_report_is_read_as_written(tmp_path):
    """The two-step flow of the issue, end to end: ``klt extract`` writes the
    netlist and its report, ``klt lvs`` inherits the deck from the report."""
    gds = _write_flat_inverter_gds(tmp_path / "inv.gds")
    netlist = str(tmp_path / "design.spice")
    extracted = run_extract(gds, "sky130", output=netlist)
    _write(tmp_path / "extract.json", json.dumps(extracted))

    report = run_lvs(
        _request(tmp_path, layout_extra={"netlist": netlist}, reference=netlist)
    )

    assert report["status"] == "match"
    assert report["provenance"]["extraction_deck"] == {
        "name": "sky130",
        "content_hash": extracted["provenance"]["deck"]["content_hash"],
        "report": _REPO_REPORT,
    }


def test_extract_report_with_layout_file_is_refused(tmp_path):
    request = _write(
        tmp_path / "inline.json",
        json.dumps(
            {
                "layout": {
                    "file": "design.gds",
                    "deck": "sky130",
                    "extract_report": "extract.json",
                },
                "reference": {"netlist": str(tmp_path / "reference.spice")},
            }
        ),
    )

    with pytest.raises(
        LvsError, match="requires the pre-extracted request.layout.netlist"
    ):
        run_lvs(request)


@pytest.mark.parametrize("value", ["", 3, ["extract.json"], {"path": "extract.json"}])
def test_extract_report_must_be_a_path_string(tmp_path, value):
    with pytest.raises(LvsError, match="must be a klt extract report path string"):
        run_lvs(_request(tmp_path, value))


def test_missing_extract_report_is_an_error_envelope(tmp_path, capsys):
    _netlists(tmp_path)
    request = _request(tmp_path, "extract.json")

    assert main(["lvs", request, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "lvs"
    assert error["message"] == (
        f"request.layout.extract_report: file not found: {tmp_path / 'extract.json'}"
    )


def test_directory_extract_report_is_refused(tmp_path):
    _netlists(tmp_path)
    (tmp_path / "extract.json").mkdir()

    with pytest.raises(LvsError, match="extract_report: not a file:"):
        run_lvs(_request(tmp_path))


def test_corrupt_gzip_extract_report_is_refused(tmp_path):
    _netlists(tmp_path)
    (tmp_path / "extract.json").write_bytes(b"\x1f\x8b" + b"\x00" * 32)

    with pytest.raises(LvsError, match="could not read extract report"):
        run_lvs(_request(tmp_path))


def test_unparseable_extract_report_is_refused(tmp_path):
    _netlists(tmp_path)
    (tmp_path / "extract.json").write_text("{not json")

    with pytest.raises(LvsError, match="is not valid JSON"):
        run_lvs(_request(tmp_path))


@pytest.mark.parametrize(
    ("payload", "cause"),
    [
        ([], "must be a JSON object"),
        ({"status": "clean"}, "is not a klt extract report \\(status: 'clean'"),
        ({"netlist_sha256": "x"}, "is not a klt extract report \\(status: None"),
    ],
)
def test_report_that_is_not_an_extract_report_is_refused(tmp_path, payload, cause):
    _netlists(tmp_path)
    (tmp_path / "extract.json").write_text(json.dumps(payload))

    with pytest.raises(LvsError, match=cause):
        run_lvs(_request(tmp_path))


@pytest.mark.parametrize("netlist_sha256", [None, "", 42])
def test_extract_report_without_netlist_sha256_is_refused(tmp_path, netlist_sha256):
    request, _ = _flow(tmp_path, netlist_sha256=netlist_sha256)

    with pytest.raises(LvsError, match="records no netlist_sha256"):
        run_lvs(request)


_NO_DECK = [
    None,
    {"name": "sky130"},
    {"content_hash": RUNNING},
    {"name": "", "content_hash": RUNNING},
]


@pytest.mark.parametrize("deck", _NO_DECK)
def test_extract_report_without_a_deck_is_refused(tmp_path, deck):
    request, extract_report = _flow(tmp_path)
    report = json.loads(Path(extract_report).read_text())
    report["provenance"]["deck"] = deck
    _write(tmp_path / "extract.json", json.dumps(report))

    with pytest.raises(
        LvsError, match="records no provenance.deck name and content_hash"
    ):
        run_lvs(request)


def test_extract_report_without_provenance_is_refused(tmp_path):
    request, extract_report = _flow(tmp_path)
    report = json.loads(Path(extract_report).read_text())
    del report["provenance"]
    _write(tmp_path / "extract.json", json.dumps(report))

    with pytest.raises(
        LvsError, match="records no provenance.deck name and content_hash"
    ):
        run_lvs(request)


@pytest.mark.parametrize(
    "content_hash",
    ["not-a-hash", "ab" * 32, "sha256:abcd", "sha256:" + "AB" * 32, RUNNING + "\n"],
)
def test_extract_report_with_a_malformed_deck_hash_is_refused(tmp_path, content_hash):
    """The response schema constrains the inherited ``content_hash``, so a
    value of another shape must never reach the report."""
    request, _ = _flow(tmp_path, content_hash)

    with pytest.raises(LvsError, match="request.layout.extract_report: .*sha256:<64"):
        run_lvs(request)


def test_runset_engine_extract_report_is_refused(tmp_path, capsys):
    """Its deck name is the runset's filename, which ``--check`` could only
    ever read as ``unverifiable``."""
    request, _ = _flow(tmp_path, deck_name="sky130.lvs", engine="klayout-runset")

    assert main(["lvs", request, "--format", "json"]) == 1

    message = json.loads(capsys.readouterr().err)["error"]["message"]
    assert message.startswith("request.layout.extract_report: ")
    assert "engine 'klayout-runset'" in message


def test_extract_report_for_another_netlist_is_refused(tmp_path):
    request, _ = _flow(tmp_path)
    _write(tmp_path / "layout.spice", _SPICE.replace("1k", "2k"))

    with pytest.raises(
        LvsError, match="did not produce this layout.netlist"
    ) as excinfo:
        run_lvs(request)

    message = str(excinfo.value)
    assert sha256_file(str(tmp_path / "layout.spice")) in message
    assert sha256_file(str(tmp_path / "reference.spice")) in message


def test_check_compares_the_extraction_deck_hash(tmp_path, capsys):
    request, _ = _flow(tmp_path, OTHER)

    result = _check(capsys, _commit(tmp_path, run_lvs(request)))

    row = _rows(result)[CHECK_FIELD]
    assert (row["expected"], row["actual"], row["match"]) == (OTHER, RUNNING, False)


def test_check_passes_when_the_extraction_deck_is_current(tmp_path, capsys):
    request, _ = _flow(tmp_path)

    result = _check(capsys, _commit(tmp_path, run_lvs(request)))

    assert result["status"] == "match"
    assert _rows(result)[CHECK_FIELD] == {
        "field": CHECK_FIELD,
        "expected": RUNNING,
        "actual": RUNNING,
        "match": True,
    }


def test_check_names_a_deck_this_install_does_not_ship(tmp_path, capsys):
    request, _ = _flow(tmp_path, deck_name="no_such_deck")

    result = _check(capsys, _commit(tmp_path, run_lvs(request)))

    assert result["status"] == "unverifiable"
    assert _rows(result)[CHECK_FIELD]["actual"] is None


def test_check_of_a_report_without_an_extract_report_has_no_row(tmp_path, capsys):
    _flow(tmp_path)
    bare = _commit(tmp_path, run_lvs(_request(tmp_path, None)))

    assert CHECK_FIELD not in _rows(_check(capsys, bare))


def test_rerun_replays_the_extract_report_and_shows_no_drift(tmp_path):
    request, _ = _flow(tmp_path)
    committed = _commit(tmp_path, run_lvs(request))

    result = rerun_lvs_report(committed)

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["provenance"]["extraction_deck"] == {
        **_BLOCK,
        "report": _REPO_REPORT,
    }
    (pair,) = result["fresh"]["device_correspondence"]
    assert pair["layout"]["members"][0]["source"]["instance"] == "R1"
    assert pair["reference"]["members"][0]["source"]["instance"] == "R1"
    reconstructed = _reconstruct_lvs_request(
        json.loads(Path(committed).read_text()), report_path=committed
    )
    assert reconstructed["layout"]["extract_report"] == str(tmp_path / "extract.json")


def test_rerun_of_a_report_without_an_extract_report_is_unchanged(tmp_path):
    _flow(tmp_path)
    committed = _commit(tmp_path, run_lvs(_request(tmp_path, None)))

    result = rerun_lvs_report(committed)

    assert result["status"] == "match"
    assert "extraction_deck" not in result["fresh"]["provenance"]


def test_rerun_reports_a_changed_extraction_deck(tmp_path):
    request, extract_report = _flow(tmp_path)
    committed = _commit(tmp_path, run_lvs(request))
    report = json.loads(Path(extract_report).read_text())
    report["provenance"]["deck"]["content_hash"] = OTHER
    _write(tmp_path / "extract.json", json.dumps(report))

    result = rerun_lvs_report(committed)

    assert result["status"] == "drifted"
    assert [entry["field"] for entry in result["drift"]] == [CHECK_FIELD]


def test_rerun_refuses_an_extract_report_it_cannot_locate(tmp_path):
    request, _ = _flow(tmp_path)
    report = run_lvs(request)
    report["provenance"]["extraction_deck"]["report"] = {
        "path": None,
        "scope": "external",
    }
    committed = _commit(tmp_path, report)

    with pytest.raises(LvsError, match="provenance.extraction_deck.report") as excinfo:
        rerun_lvs_report(committed)

    assert "klt lvs --check <report> (without --rerun)" in str(excinfo.value)


def test_rerun_with_another_layout_netlist_is_refused(tmp_path):
    request, _ = _flow(tmp_path)
    committed = _commit(tmp_path, run_lvs(request))
    other = _write(tmp_path / "other.spice", _SPICE.replace("1k", "2k"))

    with pytest.raises(LvsError, match="did not produce this layout.netlist"):
        rerun_lvs_report(committed, layout_path=other)
