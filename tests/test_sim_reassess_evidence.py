"""Request identity and preservation of referenced simulation artifacts."""

import json
from pathlib import Path

import pytest

from helpers.sim_reassess_bench import (
    OTHER,
    PLAIN_LOG,
    STEPPING_LOG,
    TCROSS,
    archive,
    grade_view,
    opt_in,
    oracle,
    stub_engine,
    write_request,
)
from klayout_tools import sim_portable
from klayout_tools.sim_reassess import reassess_report
from test_sim_reassess_inputs import _archive, _cli, _edit, _error

pytestmark = pytest.mark.usefixtures(
    "real_build_identity_git", "bare_name_ngspice_resolution"
)


@pytest.mark.parametrize(
    "field, old, new",
    [
        ("limits", {"max": 2e-9}, {"max": 1e-9}),
        ("unit", "s", "V"),
        ("plausible_range", {"min": 0}, {"min": 1}),
        ("spec_row", "rise-time", "fall-time"),
    ],
)
def test_changed_sibling_grading_fields_refuse_the_report(
    tmp_path, monkeypatch, field, old, new
):
    request, report = _archive(tmp_path, monkeypatch, [TCROSS, {**OTHER, field: old}])
    _edit(request, lambda d: d["measurements"][1].update({field: new}))
    message = _error(tmp_path, request, report, "tcross")
    assert "other" in message and field in message


@pytest.mark.parametrize("deck_available, changed", [(True, 0), (True, 1), (False, 0)])
def test_reject_changed_card_even_under_the_original_name(
    tmp_path, monkeypatch, deck_available, changed
):
    request, report = _archive(tmp_path, monkeypatch)
    if not deck_available:
        _edit(report, lambda d: d["corners"][0]["artifacts"].update(deck=None))
    _edit(
        request,
        lambda d: d["measurements"][changed].update(
            spice=d["measurements"][changed]["spice"].replace("cross=1", "cross=2")
        ),
    )
    message = _error(tmp_path, request, report, "tcross")
    assert (TCROSS, OTHER)[changed]["name"] in message and "card" in message


@pytest.mark.parametrize("alias", ["direct", "symlink", "hardlink"])
def test_report_out_preserves_referenced_log_bytes(
    tmp_path, monkeypatch, capsys, alias
):
    request, report = _archive(tmp_path, monkeypatch)
    log = Path(json.loads(report.read_text())["corners"][0]["artifacts"]["log"])
    _edit(
        report,
        lambda d: d["corners"][0]["artifacts"].update(
            log=str(log.relative_to(tmp_path))
        ),
    )
    target = tmp_path / "destination"
    if alias == "symlink":
        target.symlink_to(log)
    elif alias == "hardlink":
        target.hardlink_to(log)
    else:
        target = log
    before = log.read_bytes()
    code, out, err = _cli(
        capsys, request, report, "--on-unreached-null", "tcross", "--report-out", target
    )
    assert (code, out) == (2, "")
    assert "existing path" in json.loads(err)["error"]["message"]
    assert log.read_bytes() == target.read_bytes() == before


def test_reject_different_failed_echo_even_when_deck_matches(tmp_path, monkeypatch):
    request, report = _archive(tmp_path, monkeypatch)
    _edit(report, lambda d: d["corners"][0].pop("log_sha256", None))
    log = Path(json.loads(report.read_text())["corners"][0]["artifacts"]["log"])
    log.write_text(log.read_text().replace("cross=1", "cross=2"))
    message = _error(tmp_path, request, report, "tcross")
    assert "tcross" in message and "failed card" in message


@pytest.mark.parametrize(
    "reference",
    ["deck", "values", "corner_plot", "report_plot", "measurement_plot", "pass_raw"],
)
def test_report_out_protects_other_referenced_files(
    tmp_path, monkeypatch, capsys, reference
):
    request, report = _archive(tmp_path, monkeypatch)
    doc = json.loads(report.read_text())
    corner = doc["corners"][0]
    if reference in ("deck", "values"):
        target = Path(corner["artifacts"][reference])
    else:
        target = tmp_path / "evidence"
        target.write_bytes(b"archived artifact")
        if reference == "corner_plot":
            corner["artifacts"]["plots"] = [{"path": target.name, "signal": "out"}]
        elif reference == "report_plot":
            doc["plots"] = [
                {"path": target.name, "signal": "out", "corner_id": corner["corner_id"]}
            ]
        elif reference == "measurement_plot":
            doc["measurements"][0]["plot"] = target.name
        elif reference == "pass_raw":
            corner["passes"] = [{"raw": target.name}]
        report.write_text(json.dumps(doc))
    before = target.read_bytes()
    code, out, err = _cli(
        capsys, request, report, "--on-unreached-null", "tcross", "--report-out", target
    )
    assert (code, out) == (2, "")
    assert "existing path" in json.loads(err)["error"]["message"]
    assert target.read_bytes() == before


def test_optional_miss_without_log_retains_absent(tmp_path, monkeypatch, capsys):
    request, report = _archive(
        tmp_path, monkeypatch, [{**TCROSS, "optional": True}, OTHER]
    )
    _edit(report, lambda d: d["corners"][0]["artifacts"].update(log=None))
    code, out, _ = _cli(capsys, request, report, "--on-unreached-null", "tcross")
    (row,) = json.loads(out)["reassess"]["candidates"]
    assert (code, row["reason"]) == (0, "log_not_retained")
    assert row["measurement_status"] == {"from": "absent", "to": "absent"}


@pytest.mark.parametrize("on_corner", [False, True])
def test_portable_report_artifacts_resolve_below_its_outdir(
    tmp_path, monkeypatch, capsys, on_corner
):
    """``klt sim --portable-paths`` names artifacts relative to ``outdir``, not to
    wherever the report was saved; a merge of unlike bases moves it per corner."""
    (tmp_path / ".git").mkdir()
    request, report = _archive(tmp_path, monkeypatch)
    portable = sim_portable.portable_report(
        json.loads(report.read_text()),
        enabled=True,
        request=str(request),
        backend="local",
        outdir=None,
    )
    assert not Path(portable["corners"][0]["artifacts"]["log"]).is_absolute()
    if on_corner:
        portable["corners"][0]["outdir"] = portable.pop("outdir")
    saved = tmp_path / "records" / "report.json"
    saved.parent.mkdir()
    saved.write_text(json.dumps(portable))

    code, out, _ = _cli(capsys, request, saved, "--on-unreached-null", "tcross")

    (row,) = json.loads(out)["reassess"]["candidates"]
    assert (code, row["outcome"]) == (0, "regraded")


@pytest.mark.parametrize("codes", [[], ["singular_matrix"]])
def test_legacy_archive_counts_recovery_for_missed_and_reached_corners(
    tmp_path, monkeypatch, codes
):
    reached = STEPPING_LOG.removesuffix(PLAIN_LOG) + "tcross = 2e-8\nother = 1.5e-9\n"
    stub_engine(monkeypatch, {"1.8": STEPPING_LOG, "1.62": reached})
    corners = {"supply_v": {"vvdd": [1.8, 1.62]}}
    options = {"fail_on_diagnostic": codes}
    request = write_request(tmp_path, [TCROSS, OTHER], corners=corners, options=options)
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())
    for corner in archived["corners"]:
        corner["diagnostics"] = [
            d for d in corner["diagnostics"] if d["code"] != "transient_op_recovery"
        ]
    # Even older reports can corroborate the miss from its card and log.
    del archived["corners"][0]["log_sha256"]
    report.write_text(json.dumps(archived))

    derived = reassess_report(str(request), str(report), ["tcross"])
    assert derived["reassess"]["regraded"] == 1
    assert derived["diagnostic_counts"]["by_code"]["transient_op_recovery"] == 2
    fresh = oracle(tmp_path, opt_in(TCROSS, OTHER), corners=corners, options=options)
    assert grade_view(derived) == grade_view(fresh)


def test_reached_corner_ignores_recovery_from_a_replaced_log(tmp_path, monkeypatch):
    stub_engine(monkeypatch, "tcross = 2e-8\nother = 1.5e-9\n")
    request = write_request(tmp_path, [TCROSS, OTHER])
    report = archive(tmp_path, request)
    archived = json.loads(report.read_text())
    log = Path(archived["corners"][0]["artifacts"]["log"])
    log.write_text(log.read_text() + "Note: Transient op finished successfully\n")

    derived = reassess_report(str(request), str(report), ["tcross"])
    assert derived["corners"] == archived["corners"]
    assert derived["diagnostic_counts"] == archived["diagnostic_counts"]
