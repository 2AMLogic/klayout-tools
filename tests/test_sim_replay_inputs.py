"""Inputs, selection and tolerances of ``klt sim-replay`` (issue #11154)."""

from __future__ import annotations

import gzip
import hashlib
import json

import pytest

from helpers.sim_replay_reports import (
    BASE,
    cli,
    compare,
    error_of,
    measurement,
    report,
    run_cli,
    sample,
    two_samples,
    vout_edit,
    write,
)
from klayout_tools.sim_replay import compare_replay

# --------------------------------------------------------------------------- #
# Inputs that are not a comparable pair
# --------------------------------------------------------------------------- #


def test_a_report_without_monte_carlo_corners_is_an_error(tmp_path, capsys):
    plain = two_samples()
    for corner in plain["corners"]:
        corner["monte_carlo"] = None

    code, out, err = run_cli(tmp_path, capsys, two_samples(), plain, "--tolerance", "0")

    assert (code, out) == (1, "")
    error = json.loads(err)["error"]
    assert error["command"] == "sim-replay"
    assert "report B has no Monte Carlo corners" in error["message"]


@pytest.mark.parametrize(
    ("edit", "expected"),
    [
        (lambda r: r["corners"][1].update(monte_carlo=None), "no monte_carlo record"),
        (lambda r: r["corners"][1].update(corner_id=3), "string corner_id"),
        (
            lambda r: r["corners"][1]["monte_carlo"].update(sample_index=5),
            "does not match its corner_id",
        ),
        (lambda r: r["corners"][1].pop("status"), "has no status"),
        (
            lambda r: r.update(corners=[r["corners"][0]] * 2),
            "appears twice",
        ),
        (lambda r: r.pop("environment"), "environment.monte_carlo.n"),
        (
            lambda r: r["corners"][1].pop("measurements"),
            "no measurements[] list",
        ),
        (
            lambda r: r["corners"][1]["measurements"][0].pop("status"),
            "lacks a name or status",
        ),
        (
            lambda r: r["corners"][1]["measurements"].append(measurement("vout", 1.0)),
            "'vout' twice",
        ),
        (vout_edit(value="1.1"), "value is not a number"),
        (vout_edit(value=True), "value is not a number"),
        (lambda r: r.pop("measurements"), "no measurements[] rollup"),
    ],
)
def test_a_malformed_report_is_an_error(tmp_path, edit, expected):
    b = two_samples()
    edit(b)

    assert expected in error_of(tmp_path, two_samples(), b)


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, "not found"),
        (b"{not json", "not readable JSON"),
        (b"[" * 1_000_000, "not readable JSON"),
        (b'{"corners": ' + b"1" * 5000 + b"}", "not readable JSON"),
        (b"\x1f\x8btruncated", "not readable JSON"),
        (b"[1, 2]", "not a `klt sim --format json` report"),
        (b'{"corners": {}}', "not a `klt sim --format json` report"),
    ],
)
def test_an_unreadable_input_is_an_error(tmp_path, capsys, content, expected):
    good = write(tmp_path, "a.json", two_samples())
    bad = tmp_path / "b.json"
    if content is not None:
        bad.write_bytes(content)

    code, out, err = cli(capsys, good, str(bad), "--tolerance", "0", "--format", "json")

    assert (code, out) == (1, "")
    assert expected in json.loads(err)["error"]["message"]


def test_a_gzipped_report_is_read_and_hashed_as_stored(tmp_path):
    packed = tmp_path / "b.json.gz"
    packed.write_bytes(gzip.compress(json.dumps(two_samples()).encode()))

    result = compare_replay(
        write(tmp_path, "a.json", two_samples()), str(packed), tolerance=0.0
    )

    assert result["status"] == "pass"
    assert result["reports"]["b"]["content_hash"] == (
        "sha256:" + hashlib.sha256(packed.read_bytes()).hexdigest()
    )


# --------------------------------------------------------------------------- #
# Selection and tolerances
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("requested", [None, ["iq"]])
@pytest.mark.parametrize("lacking", ["a", "b"])
def test_a_measurement_missing_from_one_report_is_an_error(
    tmp_path, requested, lacking
):
    reports = {"a": two_samples(), "b": two_samples()}
    reports[lacking] = report(*(sample(i, {"vout": 1.0}) for i in range(2)))

    message = error_of(tmp_path, reports["a"], reports["b"], measurements=requested)

    assert f"'iq' is missing from report {lacking.upper()}" in message


def test_measurement_restricts_the_selection(tmp_path, capsys):
    b = two_samples(iq=(9.0, 9.0))

    code, out, _ = run_cli(
        tmp_path,
        capsys,
        two_samples(),
        b,
        "--tolerance",
        "0",
        "--measurement",
        "vout",
        "--measurement",
        "vout",
    )

    assert code == 0
    assert [m["name"] for m in json.loads(out)["measurements"]] == ["vout"]


def test_a_declared_measurement_no_sample_reported_is_inconclusive(tmp_path):
    a = report(sample(0, {"vout": 1.0}), names=["vout", "gain"])

    result = compare(tmp_path, a, a)

    assert result["status"] == "inconclusive"
    assert result["measurements"][1]["name"] == "gain"


@pytest.mark.parametrize("key", ["derive", "statistic"])
def test_a_grid_wide_figure_has_nothing_to_replay(tmp_path, key):
    a = two_samples()
    a["measurements"].append({"name": "spread", key: {}})

    result = compare(tmp_path, a, a)

    assert [m["name"] for m in result["measurements"]] == ["vout", "iq"]
    assert "no per-sample value" in error_of(tmp_path, a, a, measurements=["spread"])


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"tolerance": None}, "no tolerance declared for measurement 'vout'"),
        (
            {"tolerance": None, "measurement_tolerances": {"vout": 0.0}},
            "no tolerance declared for measurement 'iq'",
        ),
        ({"tolerance": -1.0}, "finite number >= 0"),
        ({"tolerance": float("nan")}, "finite number >= 0"),
        ({"tolerance": float("inf")}, "finite number >= 0"),
        ({"measurement_tolerances": {"vout": -0.5}}, "finite number >= 0"),
        ({"measurement_tolerances": {"gain": 1.0}}, "not a selected measurement"),
    ],
)
def test_a_missing_or_bad_tolerance_is_an_error(tmp_path, kwargs, expected):
    assert expected in error_of(tmp_path, two_samples(), two_samples(), **kwargs)


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        (["vout"], "must be NAME=X"),
        (["=1"], "must be NAME=X"),
        (["vout=abc"], "must be NAME=X"),
        (["vout=1", "vout=2"], "given twice"),
    ],
)
def test_a_malformed_measurement_tolerance_is_a_usage_error(
    tmp_path, capsys, flags, expected
):
    argv = [a for flag in flags for a in ("--measurement-tolerance", flag)]

    code, out, err = run_cli(tmp_path, capsys, two_samples(), two_samples(), *argv)

    assert (code, out) == (2, "")
    assert expected in json.loads(err)["error"]["message"]


def test_text_output_lists_differences_and_gaps(tmp_path, capsys):
    b = two_samples(vout=(1.0, 1.5))
    b["corners"][0]["status"] = "error"

    code, out, _ = cli(
        capsys,
        write(tmp_path, "a.json", two_samples()),
        write(tmp_path, "b.json", b),
        "--tolerance",
        "0",
    )

    assert code == 3
    assert out.startswith("klt sim-replay: fail\n")
    assert f"differs: vout at {BASE}/mc1 (sample 1): a=1.1 b=1.5" in out
    assert f"not compared: iq at {BASE}/mc0 (sample 0): corner status 'error'" in out
    assert "sha256:" in out
