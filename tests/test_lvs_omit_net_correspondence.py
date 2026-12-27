"""``klt lvs --omit-net-correspondence``: compact the passing case's report
(issue #11147), the ``net_correspondence`` counterpart of #5610's
``--omit-mismatches`` (see ``tests/test_lvs_omit_mismatches.py``)."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
import pytest

from helpers.lvs_runset_fixtures import install_fake_klayout
from helpers.lvs_runset_fixtures import request as _runset_request
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError
from klayout_tools.extract_net_renames import load_lvs_net_names
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs
from test_lvs_output import _SPICE, _write

_LVS_SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[1] / "docs/schemas/lvs-response.schema.json"
    ).read_text()
)

#: The only two fields the compaction is allowed to change.
_CHANGED_FIELDS = ("net_correspondence", "net_correspondence_omitted")

#: Everything the compaction must leave byte-identical: the verdict, the
#: tallies, the FinFET-ready ``power_connectivity`` block and the mismatches.
_UNCHANGED_FIELDS = (
    "status",
    "counts",
    "power_connectivity",
    "mismatches",
    "mismatches_omitted",
    "mismatch_count",
    "error_count",
    "category_counts",
)


@pytest.fixture
def tmp_path(tmp_path):
    """Seed a `.git` marker so tmp_path is the repo root (`scope: "repo"`),
    as in tests/test_lvs_output.py: the runset layout echo then keeps a
    repo-relative path ``--check --rerun`` can resolve."""
    (tmp_path / ".git").mkdir()
    return tmp_path


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return install_fake_klayout(monkeypatch, tmp_path)


def _request(tmp_path, width="W=0.65U") -> str:
    """A pre-extracted-netlist compare of the inverter: a ``match`` whose
    ``net_correspondence`` carries every net, or a ``mismatch`` (the
    reference device wider) when ``width`` differs from the layout's."""
    layout = _write(tmp_path / "layout.spice", _SPICE)
    reference = _write(tmp_path / "ref.spice", _SPICE.replace("W=0.65U", width))
    return json.dumps(
        {
            "layout": {"netlist": layout, "top": "inv"},
            "reference": {"netlist": reference, "top": "inv"},
        }
    )


def _compacted(tmp_path, request: str, **flags) -> tuple[dict, dict]:
    """``(plain, flagged)`` reports of the same request."""
    return run_lvs(request), run_lvs(request, omit_net_correspondence=True, **flags)


def _untimed(report: dict) -> dict:
    """``report`` minus its per-run ``timing`` object (issue #11432)."""
    return {k: v for k, v in report.items() if k != "timing"}


# --------------------------------------------------------------------------- #
# The flag and the request key
# --------------------------------------------------------------------------- #


def test_omit_net_correspondence_blanks_list_keeps_everything_else(tmp_path):
    """Issue #11147: with the flag, ``net_correspondence`` is ``[]`` (still
    present, still a list) beside ``net_correspondence_omitted: true`` and a
    ``net_correspondence_count`` equal to the rows dropped, while every
    other field is byte-identical to the same run without it. Without the
    flag the report carries the full list and the ``false`` echo."""
    plain, flagged = _compacted(tmp_path, _request(tmp_path))

    assert plain["status"] == "match"
    assert plain["net_correspondence"], "the unflagged run keeps the full list"
    assert plain["net_correspondence_omitted"] is False
    assert plain["net_correspondence_count"] == len(plain["net_correspondence"])
    assert plain["net_correspondence_count"] == plain["counts"]["nets"]["matched"]

    assert flagged["net_correspondence"] == []
    assert flagged["net_correspondence_omitted"] is True
    assert flagged["net_correspondence_count"] == len(plain["net_correspondence"])
    for field in _UNCHANGED_FIELDS:
        assert flagged[field] == plain[field], field
    assert {k: v for k, v in _untimed(flagged).items() if k not in _CHANGED_FIELDS} == {
        k: v for k, v in _untimed(plain).items() if k not in _CHANGED_FIELDS
    }


def test_omit_net_correspondence_request_field_matches_flag(tmp_path):
    """The request document's top-level boolean ``omit_net_correspondence``
    produces the same report as the flag; when both name it, the flag (a
    ``store_true``, so it can only raise the value to ``true``) wins."""
    request = json.loads(_request(tmp_path))
    flagged = run_lvs(json.dumps(request), omit_net_correspondence=True)

    from_request = run_lvs(json.dumps({**request, "omit_net_correspondence": True}))
    assert _untimed(from_request) == _untimed(flagged)

    from_both = run_lvs(
        json.dumps({**request, "omit_net_correspondence": True}),
        omit_net_correspondence=True,
    )
    assert _untimed(from_both) == _untimed(flagged)

    assert run_lvs(json.dumps(request))["net_correspondence_omitted"] is False


@pytest.mark.parametrize("flag", [False, True])
@pytest.mark.parametrize("value", ["yes", 1, None])
def test_omit_net_correspondence_non_boolean_request_field_raises(
    tmp_path, value, flag
):
    """A supplied non-boolean -- explicit ``null`` included -- is refused,
    even when the CLI flag already wins."""
    request = json.loads(_request(tmp_path))
    with pytest.raises(
        LvsError, match="request.omit_net_correspondence must be a boolean"
    ):
        run_lvs(
            json.dumps({**request, "omit_net_correspondence": value}),
            omit_net_correspondence=flag,
        )


def test_omit_net_correspondence_is_independent_of_omit_mismatches(tmp_path):
    """Each knob blanks its own list only: the flag leaves ``mismatches[]``
    and its echo alone, and ``--omit-mismatches`` leaves the correspondence."""
    request = _request(tmp_path, width="W=0.70U")
    plain = run_lvs(request)
    assert plain["status"] == "mismatch" and plain["mismatches"]

    compacted = run_lvs(request, omit_net_correspondence=True)
    assert compacted["mismatches"] == plain["mismatches"]
    assert compacted["mismatches_omitted"] is False
    assert compacted["net_correspondence"] == []

    blanked = run_lvs(request, omit_mismatches=True)
    assert blanked["mismatches"] == []
    assert blanked["net_correspondence"] == plain["net_correspondence"]

    both = run_lvs(request, omit_mismatches=True, omit_net_correspondence=True)
    assert both["mismatches"] == []
    assert both["net_correspondence"] == []
    assert both["mismatches_omitted"] is True
    assert both["net_correspondence_omitted"] is True


def test_omit_net_correspondence_report_conforms_to_schema(tmp_path):
    """Both the compacted and the plain report validate against the shipped
    response schema, which now requires the two always-present echoes; the
    ``schema_version`` is unchanged."""
    plain, flagged = _compacted(tmp_path, _request(tmp_path))
    validator = jsonschema.Draft202012Validator(_LVS_SCHEMA)
    validator.validate(plain)
    validator.validate(flagged)
    assert flagged["schema_version"] == 3
    assert {"net_correspondence_omitted", "net_correspondence_count"} <= set(
        _LVS_SCHEMA["required"]
    )
    negative = json.loads(json.dumps(flagged))
    negative["net_correspondence_count"] = -1
    with pytest.raises(jsonschema.ValidationError):
        validator.validate(negative)


def test_omit_net_correspondence_exit_codes_are_unchanged(tmp_path):
    """A ``match`` exits 0 and a ``mismatch`` exits 3 with the flag -- the
    verdict and every exit code are unchanged; only the per-row echo is
    dropped."""
    assert main(["lvs", _request(tmp_path), "--omit-net-correspondence"]) == 0
    assert (
        main(
            [
                "lvs",
                _request(tmp_path, width="W=0.70U"),
                "--omit-net-correspondence",
            ]
        )
        == 3
    )


# --------------------------------------------------------------------------- #
# `--check` / `--check --rerun`
# --------------------------------------------------------------------------- #


def test_omit_net_correspondence_check_passes(tmp_path, capsys):
    """Cheap ``--check`` on a compacted report still holds (``status:
    "match"``, exit 0): it reads only the recorded hashes, never
    ``net_correspondence[]``."""
    report_path = tmp_path / "lvs.json"
    report_path.write_text(
        json.dumps(run_lvs(_request(tmp_path), omit_net_correspondence=True))
    )

    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "match"


def test_omit_net_correspondence_rerun_replays_no_drift(tmp_path):
    """The load-bearing test: ``--check --rerun`` on a compacted report
    replays the omission from the committed ``net_correspondence_omitted``
    echo, so the fresh run is compacted the same way and reports no drift.
    Without the replay this fails on ``net_correspondence`` -- the compacted
    committed list diffing against a fresh full one."""
    report_path = tmp_path / "lvs.json"
    report_path.write_text(
        json.dumps(run_lvs(_request(tmp_path), omit_net_correspondence=True))
    )

    result = rerun_lvs_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["net_correspondence_omitted"] is True
    assert result["fresh"]["net_correspondence"] == []
    assert result["fresh"]["net_correspondence_count"] > 0


def test_omit_net_correspondence_cli_rerun_on_a_compacted_report(tmp_path, capsys):
    """The same through the CLI: ``--check <report> --rerun`` exits 0."""
    report_path = tmp_path / "lvs.json"
    report_path.write_text(
        json.dumps(run_lvs(_request(tmp_path), omit_net_correspondence=True))
    )
    assert (
        main(["lvs", "--check", str(report_path), "--rerun", "--format", "json"]) == 0
    )
    assert json.loads(capsys.readouterr().out)["drift"] == []


def test_omit_net_correspondence_legacy_report_reruns_clean(tmp_path):
    """A report committed before the fields existed (no
    ``net_correspondence_omitted``/``net_correspondence_count``, full list)
    still checks clean and reruns with no drift: the replay leaves it
    uncompacted and the fresh run's new echoes are excluded from the diff."""
    report = run_lvs(_request(tmp_path))
    del report["net_correspondence_omitted"]
    del report["net_correspondence_count"]
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(report))

    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 0
    result = rerun_lvs_report(str(report_path))
    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["net_correspondence"] == report["net_correspondence"]
    assert result["fresh"]["net_correspondence_omitted"] is False


@pytest.mark.parametrize("omit", [False, True])
@pytest.mark.parametrize(
    "missing", ["net_correspondence_omitted", "net_correspondence_count"]
)
def test_partial_compaction_metadata_drifts_on_rerun(tmp_path, capsys, omit, missing):
    report = run_lvs(_request(tmp_path), omit_net_correspondence=omit)
    del report[missing]
    path = tmp_path / "lvs.json"
    path.write_text(json.dumps(report))

    assert main(["lvs", "--check", str(path), "--rerun", "--format", "json"]) == 3
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "drifted"
    assert missing in {entry["field"] for entry in result["drift"]}


def test_omit_net_correspondence_rejected_with_check(tmp_path, capsys):
    """The flag applies to a fresh run; ``--check`` reads the committed report
    as-is (a compacted one already carries the omission, and ``--rerun``
    replays it from the echo) -- the combination is a clean error, exit 1,
    with or without ``--rerun``."""
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps(run_lvs(_request(tmp_path))))

    for extra in ([], ["--rerun"]):
        assert (
            main(
                [
                    "lvs",
                    "--check",
                    str(report_path),
                    "--omit-net-correspondence",
                    "--format",
                    "json",
                    *extra,
                ]
            )
            == 1
        )
        error = json.loads(capsys.readouterr().err)
        assert (
            "--omit-net-correspondence applies to a fresh run"
            in error["error"]["message"]
        )


def test_reconstruct_replays_omit_net_correspondence():
    """``true`` is replayed by ``--check --rerun`` from the committed echo, on
    both reconstructors; a report without it (or with ``false``) replays
    uncompacted, and the default is never injected."""
    from klayout_tools import lvs

    committed = {
        "net_correspondence_omitted": True,
        "layout": "layout.spice",
        "reference": "ref.spice",
        "top": "inv",
    }
    assert lvs._reconstruct_lvs_request(committed)["omit_net_correspondence"] is True
    runset = {
        "engine": "klayout-runset",
        "layout": "l.gds",
        "reference": "r.sp",
        "deck_file": "pdk.lvs",
        "net_correspondence_omitted": True,
    }
    assert lvs._reconstruct_runset_request(runset)["omit_net_correspondence"] is True

    for legacy in (committed, runset):
        del legacy["net_correspondence_omitted"]
        assert "omit_net_correspondence" not in lvs._reconstruct_lvs_request(legacy)
        assert "omit_net_correspondence" not in lvs._reconstruct_runset_request(legacy)
    committed["net_correspondence_omitted"] = False
    assert "omit_net_correspondence" not in lvs._reconstruct_lvs_request(committed)


# --------------------------------------------------------------------------- #
# Engines
# --------------------------------------------------------------------------- #


def test_omit_net_correspondence_runset_engine_compacts_after_tallying(
    tmp_path, fake_klayout
):
    """``engine: "klayout-runset"``: the runset's own correspondence (issue
    #2870) is blanked after the report was built, the count naming the rows
    dropped; ``status`` and ``counts`` stay those of the unflagged run."""
    plain, flagged = _compacted(tmp_path, _runset_request(tmp_path, 1))

    assert plain["status"] == "match"
    assert plain["net_correspondence"]
    assert plain["net_correspondence_count"] == plain["counts"]["nets"]["matched"]
    assert flagged["net_correspondence"] == []
    assert flagged["net_correspondence_omitted"] is True
    assert flagged["net_correspondence_count"] == len(plain["net_correspondence"])
    assert flagged["status"] == plain["status"]
    assert flagged["counts"] == plain["counts"]

    from_request = run_lvs(
        _runset_request(tmp_path, 1, omit_net_correspondence=True),
        omit_mismatches=True,
    )
    assert from_request["net_correspondence_omitted"] is True
    assert from_request["net_correspondence"] == []
    assert from_request["mismatches_omitted"] is True


def test_omit_net_correspondence_runset_rerun_replays_no_drift(tmp_path, fake_klayout):
    """The runset counterpart of the load-bearing test: a compacted runset
    report reruns through ``_reconstruct_runset_request``, which replays the
    omission from the echo, and reports no drift."""
    report_path = tmp_path / "lvs.json"
    report_path.write_text(
        json.dumps(run_lvs(_runset_request(tmp_path, 1), omit_net_correspondence=True))
    )

    result = rerun_lvs_report(str(report_path))

    assert result["status"] == "match"
    assert result["drift"] == []
    assert result["fresh"]["net_correspondence"] == []
    assert result["fresh"]["net_correspondence_omitted"] is True


@pytest.mark.skipif(
    not any(__import__("shutil").which(name) for name in ("netgen", "netgen-lvs")),
    reason="neither 'netgen' nor 'netgen-lvs' is installed on this machine",
)
def test_omit_net_correspondence_netgen_engine_has_nothing_to_drop(tmp_path):
    """``"engine": "netgen"`` records no correspondence (``[]`` always), so
    the flag changes nothing but the echo: ``net_correspondence_omitted`` is
    ``true`` because it was given, and the count is ``0`` -- the number of
    rows dropped. Documented as such in ``docs/cli/lvs.md``."""
    request = json.dumps(
        {**json.loads(_request(tmp_path)), "engine": "netgen"}, indent=None
    )
    plain = run_lvs(request)
    flagged = run_lvs(request, omit_net_correspondence=True)

    assert plain["net_correspondence"] == []
    assert plain["net_correspondence_omitted"] is False
    assert plain["net_correspondence_count"] == 0
    assert flagged["net_correspondence"] == []
    assert flagged["net_correspondence_omitted"] is True
    assert flagged["net_correspondence_count"] == 0
    assert flagged["status"] == plain["status"] == "match"
    assert flagged["counts"] == plain["counts"]


# --------------------------------------------------------------------------- #
# Readers of a saved report
# --------------------------------------------------------------------------- #


def test_extract_net_names_refuses_a_compacted_report(tmp_path):
    """``klt extract --net-names-from-lvs`` needs the rows, so a compacted
    report is refused by its echo -- ``lvs_report_unreadable``, the message
    naming ``--omit-net-correspondence`` and the count -- rather than applied
    as a valid report that renames nothing."""
    report_path = tmp_path / "lvs.json"
    report = run_lvs(_request(tmp_path), omit_net_correspondence=True)
    report_path.write_text(json.dumps(report))

    with pytest.raises(ExtractError) as exc:
        load_lvs_net_names(str(report_path))
    assert exc.value.code == "lvs_report_unreadable"
    assert "--omit-net-correspondence" in str(exc.value)
    assert f"{report['net_correspondence_count']} rows omitted" in str(exc.value)
    assert "net_correspondence_omitted: true" in str(exc.value)

    # The same report uncompacted is read, rows and all.
    plain = run_lvs(_request(tmp_path))
    report_path.write_text(json.dumps(plain))
    assert len(load_lvs_net_names(str(report_path)).rows) == len(
        plain["net_correspondence"]
    )


def test_extract_net_names_reads_an_empty_correspondence_without_the_echo(tmp_path):
    """Only the echo refuses: a report whose correspondence is genuinely
    empty (no ``net_correspondence_omitted``, the pre-#11147 shape) is still
    read as before, and the zero-rename warning path stays with the caller."""
    report_path = tmp_path / "lvs.json"
    report_path.write_text(json.dumps({"status": "match", "net_correspondence": []}))
    assert load_lvs_net_names(str(report_path)).rows == ()


def test_a_compacted_netgen_report_names_both_reasons(tmp_path):
    path = tmp_path / "lvs.json"
    path.write_text(
        json.dumps(
            {
                "engine": "netgen",
                "status": "match",
                "net_correspondence": [],
                "net_correspondence_omitted": True,
                "net_correspondence_count": 0,
            }
        )
    )
    with pytest.raises(ExtractError) as exc:
        load_lvs_net_names(str(path))
    assert exc.value.code == "lvs_report_unreadable"
    assert "'netgen' engine" in str(exc.value)
    assert "records no net correspondence" in str(exc.value)
    assert "--omit-net-correspondence" in str(exc.value)
    assert "net_correspondence_omitted: true" in str(exc.value)
    assert "0 rows omitted" in str(exc.value)
    assert "--engine klayout" in str(exc.value)
