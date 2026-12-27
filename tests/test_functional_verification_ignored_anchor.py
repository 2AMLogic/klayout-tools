"""Outputs located when `klt functional-verification` withholds a handle (#11483).

A request in a git-ignored directory has every output envelope redacted to
`{"path": null, "scope": "external"}` (issues #9454, #9460), and the stderr
warning of #10993 only announced that: a JSON consumer could no longer find
the JUnit report it was asked to publish. The redaction stays byte for byte;
beside it, each withheld output carries an additive `request_dir_path`,
relative to the request's directory -- never absolute, never naming anything
above it, so a sandbox copy staged under an unrelated repository keeps that
repository's prefix out of the report. A `-o/--outdir` outside the request's
directory has no such locator, and the envelope says `null` rather than guess.
"""

from __future__ import annotations

import hashlib
import json
import ntpath
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from helpers.subprocess_fakes import _stub_verilator_coverage
from klayout_tools import _artifact_envelope, env_provenance_repo
from klayout_tools._artifact_envelope import (
    hashed_output_envelope,
    output_path_envelope,
    request_dir_locator,
)
from klayout_tools.cli import main
from klayout_tools.env_provenance_repo import NO_REPO_ROOT, find_checkout_root
from klayout_tools.functional_verification import (
    run_functional_verification,
    run_functional_verification_with_mutations,
)
from klayout_tools.functional_verification_sdf_timing_report import (
    sdf_timing_checks_verdict,
)
from test_functional_verification import (
    _MUTATION_BASELINE_XML,
    _MUTATION_DUT_RTL,
    _MUTATION_KILLED_XML,
    _RESULTS_XML_WITH_SKIP,
    _TESTBENCH,
    _base_request,
    _ContentAwareFakeRunner,
    _FakeRunner,
    _mutation_proposals_doc,
    _setup_inputs,
    _stub_mutation_runner,
    _stub_runner,
    _write,
    _write_proposals,
    _write_request,
)
from test_functional_verification_initial_state import (
    _request as _seeded_request,
)
from test_functional_verification_initial_state import (
    _SeedRecordingRunner,
    _state,
)
from test_functional_verification_initial_state import (
    _stage as _stage_seeded,
)
from test_functional_verification_initial_state import (
    _stub as _stub_seeded,
)
from test_functional_verification_sdf_timing_report import _report as _timing_report
from test_functional_verification_verilog_top import _stage as _stage_bench
from test_functional_verification_verilog_top import needs_icarus
from test_sim_relocated_checkout import _relocated, _repo

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_EXTERNAL = {"path": None, "scope": "external"}
_ARTIFACTS = ("results_xml", "test_log", "build_log")
_NAMES = ("results_icarus.xml", "test_icarus.log", "build_icarus.log")
_OUT = ".klt/functional-verification/"
_WARNING = (
    "klt: warning: this run's anchor directory is git-ignored "
    "(scratch/), so its output paths are reported as "
    '{"path": null, "scope": "external"}; the files are still written '
    "there, under .klt/functional-verification/ or -o/--outdir"
)

_RUNNER = """\
import json, os
from pathlib import Path
print("runner output belongs in its log")
summary = {"tests": [{"name": "replay", "status": "passed"}], "test_count": 1,
           "passed_count": 1, "failed_count": 0, "skipped_count": 0}
Path(os.environ["KLT_FV_SUMMARY"]).write_text(json.dumps(summary))
"""


@pytest.fixture(autouse=True)
def _nothing_announced_yet(monkeypatch):
    """The warning's once-per-directory memory never leaks across tests."""
    monkeypatch.setattr(env_provenance_repo, "_announced", set())


def _digest(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _ignored(tmp_path: Path) -> tuple[Path, Path]:
    """`(repo, scratch/)`: the issue's layout, `.gitignore` naming `scratch/`
    and `.klt/`, with the stubbed run's inputs in the ignored directory."""
    repo = _repo(tmp_path / "repo", gitignore="scratch/\n.klt/\n")
    anchor = repo / "scratch"
    anchor.mkdir()
    _setup_inputs(anchor)
    return repo, anchor


def _resolved(anchor: Path, envelope: dict) -> Path:
    """What a consumer does with the envelope: nothing but `{path, scope}`
    redacted, the locator beside the digest, joined to the request's own
    directory."""
    assert set(envelope) == {"path", "scope", "sha256", "request_dir_path"}
    assert {key: envelope[key] for key in ("path", "scope")} == _EXTERNAL
    located = anchor / envelope["request_dir_path"]
    assert located.is_file(), located
    assert envelope["sha256"] == _digest(located)
    return located


def _artifacts(report: dict) -> dict:
    return {key: report["environment"][key] for key in _ARTIFACTS}


# the primitives


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("out/results.xml", "out/results.xml"),
        (".klt/functional-verification/results.xml", f"{_OUT}results.xml"),
        (".", None),
        ("..", None),
        ("../elsewhere/results.xml", None),
    ],
)
def test_locator_never_climbs_above_the_request_directory(tmp_path, path, expected):
    anchor = tmp_path / "a" / "b"
    anchor.mkdir(parents=True)

    got = request_dir_locator(str(anchor / path), request_dir=str(anchor))

    assert got == expected


def test_locator_is_none_without_a_path_or_below_an_unrelated_directory(tmp_path):
    anchor = tmp_path / "a"
    anchor.mkdir()
    other = tmp_path / "c"
    other.mkdir()

    assert request_dir_locator(None, request_dir=str(anchor)) is None
    assert request_dir_locator(str(anchor / "x"), request_dir=str(anchor)) == "x"
    assert request_dir_locator(str(other / "x"), request_dir=str(anchor)) is None


def test_locator_resolves_a_symlinked_anchor(tmp_path):
    """The anchor reached through a symlink, the file written through the
    real path (or the other way round): one locator, resolved from either."""
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real, target_is_directory=True)
    (real / "out").mkdir()
    (real / "out" / "results.xml").write_text("x")

    through_real = request_dir_locator(
        str(real / "out" / "results.xml"), request_dir=str(link)
    )
    through_link = request_dir_locator(
        str(link / "out" / "results.xml"), request_dir=str(real)
    )

    assert through_real == through_link == "out/results.xml"


@pytest.mark.parametrize(
    ("windows_output", "expected"),
    [
        (r"C:\repo\scratch\out\results.xml", "out/results.xml"),
        (r"C:\repo\out\results.xml", None),
        (r"D:\out\results.xml", None),
        (r"\\server\share\out\results.xml", None),
    ],
)
def test_windows_output_locator_preserves_the_envelope(
    tmp_path, monkeypatch, windows_output, expected
):
    _repo_, anchor = _ignored(tmp_path)
    out = tmp_path / "results.xml"
    out.write_bytes(b"<testsuites/>\n")
    checkout = find_checkout_root(anchor)

    # Use Windows path arithmetic even on Linux, while Git and the digest
    # still operate on real files in the host filesystem.
    resolved_paths = {str(anchor): r"C:\repo\scratch", str(out): windows_output}
    monkeypatch.setattr(
        _artifact_envelope,
        "os",
        SimpleNamespace(
            path=SimpleNamespace(
                realpath=resolved_paths.__getitem__, relpath=ntpath.relpath
            ),
            curdir=ntpath.curdir,
            pardir=ntpath.pardir,
            sep=ntpath.sep,
        ),
    )

    assert hashed_output_envelope(str(out), checkout=checkout) == {
        **_EXTERNAL,
        "sha256": _digest(out),
        "request_dir_path": expected,
    }


def test_output_envelope_adds_the_locator_only_when_withheld(tmp_path):
    """Three roots, one shape: the request's checkout keeps the handle and
    carries no locator; an excluded one withholds it and locates the file;
    anything else is `path_envelope` unchanged."""
    repo, anchor = _ignored(tmp_path)
    (anchor / "out").mkdir()
    out = anchor / "out" / "results.xml"
    out.write_text("x")
    loose = tmp_path / "loose"
    loose.mkdir()
    (loose / "results.xml").write_text("x")

    kept = hashed_output_envelope(str(out), checkout=find_checkout_root(repo))
    assert kept == {
        "path": "scratch/out/results.xml",
        "scope": "repo",
        "sha256": _digest(out),
    }
    withheld = hashed_output_envelope(str(out), checkout=find_checkout_root(anchor))
    assert withheld == {
        **_EXTERNAL,
        "sha256": _digest(out),
        "request_dir_path": "out/results.xml",
    }
    absent = hashed_output_envelope(None, checkout=find_checkout_root(anchor))
    assert absent == {"path": None, "scope": "absent", "sha256": None}
    assert output_path_envelope(str(loose / "results.xml"), checkout=None) == _EXTERNAL
    assert output_path_envelope(str(out), checkout=NO_REPO_ROOT) == _EXTERNAL


# the verb, default output directory


def test_ignored_anchor_locates_every_artifact_from_the_envelope_alone(
    tmp_path, monkeypatch
):
    """The acceptance: given the request's directory, the report's envelope
    alone finds the JUnit report and both transcripts, each matching its
    digest, with nothing absolute and nothing above the anchor in the report."""
    _repo_, anchor = _ignored(tmp_path)
    request = _write_request(anchor / "request.json", _base_request())
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    report = run_functional_verification(request)

    artifacts = _artifacts(report)
    assert [
        _resolved(anchor, artifacts[key]).relative_to(anchor).as_posix()
        for key in _ARTIFACTS
    ] == [f"{_OUT}{name}" for name in _NAMES]
    assert report["status"] == "pass"
    dumped = json.dumps(report)
    assert str(tmp_path) not in dumped
    assert '"scope": "repo"' not in dumped  # the inputs are git's verdict


def test_sandbox_copy_locator_carries_no_prefix(tmp_path, monkeypatch):
    """The #9454 layout: a `.git`-less copy of a checkout staged under an
    unrelated repository that ignores it. The locator names the file from the
    copy's own directory down, never `loom-nt/...` -- which would name
    nothing in the checkout a report is committed into."""
    _repo_, baseline = _relocated(tmp_path)
    _setup_inputs(baseline)
    request = _write_request(baseline / "request.json", _base_request())
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    report = run_functional_verification(request)

    for key in _ARTIFACTS:
        located = _resolved(baseline, report["environment"][key])
        assert located.relative_to(baseline).as_posix().startswith(_OUT)
    dumped = json.dumps(report)
    assert "loom-nt" not in dumped and str(tmp_path) not in dumped
    assert '"scope": "repo"' not in dumped


@pytest.mark.parametrize("layout", ["plain-checkout", "no-repository"])
def test_a_kept_handle_carries_no_locator(tmp_path, monkeypatch, layout):
    """Byte-identical where nothing was withheld: an ordinary checkout whose
    `.klt/` is ignored by convention keeps `scope: "repo"`, and a request
    outside every repository is `external` as it always was -- neither grows
    the key."""
    if layout == "plain-checkout":
        anchor = _repo(tmp_path / "repo", gitignore=".klt/\n")
    else:
        anchor = tmp_path / "loose"
        anchor.mkdir()
    _setup_inputs(anchor)
    request = _write_request(anchor / "request.json", _base_request())
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))

    report = run_functional_verification(request)

    for key in _ARTIFACTS:
        envelope = report["environment"][key]
        assert set(envelope) == {"path", "scope", "sha256"}
        assert envelope["scope"] == (
            "repo" if layout == "plain-checkout" else "external"
        )


def test_per_seed_results_are_located(tmp_path, monkeypatch):
    """`environment.initial_state.runs[].results_xml` follows: one locator
    per seeded run, each matching the file the fake runner wrote for it."""
    _repo_, anchor = _ignored(tmp_path)
    _stage_seeded(anchor)
    _stub_seeded(monkeypatch, _SeedRecordingRunner())

    report = run_functional_verification(
        _seeded_request(anchor, _state(seeds=[11, -5]))
    )

    runs = report["environment"]["initial_state"]["runs"]
    assert [
        _resolved(anchor, run["results_xml"]).relative_to(anchor).as_posix()
        for run in runs
    ] == [
        f"{_OUT}results_icarus_init_seed11.xml",
        f"{_OUT}results_icarus_init_seed-5.xml",
    ]


def test_coverage_info_is_located(tmp_path, monkeypatch):
    _repo_, anchor = _ignored(tmp_path)
    request = _write_request(
        anchor / "request.json",
        _base_request(engine="verilator", options={"coverage": True}),
    )
    _stub_runner(
        monkeypatch,
        _FakeRunner(_RESULTS_XML_WITH_SKIP, coverage_dat_text="# fake coverage\n"),
    )
    _stub_verilator_coverage(monkeypatch)

    report = run_functional_verification(request)

    assert (
        _resolved(anchor, report["coverage"]["info_path"])
        .relative_to(anchor)
        .as_posix()
        == f"{_OUT}coverage.info"
    )


def test_timing_check_log_is_located(tmp_path):
    """`environment.sdf.timing_checks.log` is an output like the rest: the
    request's checkout decides its handle."""
    _repo_, anchor = _ignored(tmp_path)
    sdf, report = _timing_report(anchor, "RUN 0\nE 1 5000000\n")

    assert not sdf_timing_checks_verdict(
        sdf, report, ({"seed": None},), bench="tb", repo_root=find_checkout_root(anchor)
    )

    _resolved(anchor, report["environment"]["sdf"]["timing_checks"]["log"])


def test_mutation_log_paths_are_located(tmp_path, monkeypatch, capsys):
    """`mutation_testing.results[].log_path`: the killed and the surviving
    mutant's transcripts are located, and the baseline's own root choice
    announces the verb's layout once for the whole run."""
    _repo_, anchor = _ignored(tmp_path)
    _write(anchor / "dut.v", _MUTATION_DUT_RTL)
    _write(anchor / "test_dut.py", _TESTBENCH)
    request = _write_request(
        anchor / "request.json",
        _base_request(
            sources=["dut.v"],
            hdl_toplevel="dut",
            testbench={"module": "test_dut", "testcase": None},
        ),
    )
    proposals = _write_proposals(tmp_path / "proposals.json", _mutation_proposals_doc())
    _stub_mutation_runner(
        monkeypatch,
        _ContentAwareFakeRunner(
            _MUTATION_BASELINE_XML, _MUTATION_KILLED_XML, "wire a = 9;"
        ),
    )

    report = run_functional_verification_with_mutations(request, proposals)

    results = report["mutation_testing"]["results"]
    assert [result["status"] for result in results] == ["killed", "survived"]
    for index, result in enumerate(results, start=1):
        assert set(result["log_path"]) == {"path", "scope", "request_dir_path"}
        assert (
            result["log_path"]["request_dir_path"]
            == f"{_OUT}mutants/mutant_{index}.log"
        )
        assert (anchor / result["log_path"]["request_dir_path"]).is_file()
    assert '"scope": "repo"' not in json.dumps(report)
    assert [
        line
        for line in capsys.readouterr().err.splitlines()
        if line.startswith("klt: warning:")
    ] == [_WARNING]


@needs_icarus
def test_verilog_top_transcripts_are_located(tmp_path):
    """The Verilog-bench path has no JUnit file: `results_xml` stays `absent`
    without a locator, and the two transcripts are located."""
    _repo_, anchor = _ignored(tmp_path)
    request = str(_stage_bench(anchor))

    report = run_functional_verification(request)

    environment = report["environment"]
    assert environment["results_xml"] == {
        "path": None,
        "scope": "absent",
        "sha256": None,
    }
    assert (
        _resolved(anchor, environment["test_log"]).relative_to(anchor).as_posix()
        == f"{_OUT}test_icarus.log"
    )
    assert (
        _resolved(anchor, environment["build_log"]).relative_to(anchor).as_posix()
        == f"{_OUT}build_icarus.log"
    )


# -o/--outdir under an ignored anchor


@pytest.mark.parametrize("given", ["absolute", "relative-to-cwd"], ids=["abs", "cwd"])
def test_outdir_inside_the_anchor_is_located(tmp_path, monkeypatch, given):
    """`-o` under the request's directory: still `external` (outputs follow
    the ignored anchor), and located from that directory."""
    _repo_, anchor = _ignored(tmp_path)
    request = _write_request(anchor / "request.json", _base_request())
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))
    monkeypatch.chdir(anchor)
    outdir = str(anchor / "out") if given == "absolute" else "out"

    report = run_functional_verification(request, outdir)

    for key, name in zip(_ARTIFACTS, _NAMES, strict=True):
        located = _resolved(anchor, report["environment"][key])
        assert located.relative_to(anchor).as_posix() == f"out/{name}"


@pytest.mark.parametrize(
    "where",
    ["un-ignored-sibling", "outside-the-repository"],
    ids=["sibling", "outside"],
)
def test_outdir_outside_the_anchor_says_so(tmp_path, monkeypatch, where):
    """`-o` anywhere but under the request's directory: a relative path
    would climb above the anchor with `..`, so there is no locator to give
    and the envelope says `null`. The caller chose the directory; the files
    are where it asked, and their digests still pin them."""
    repo, anchor = _ignored(tmp_path)
    request = _write_request(anchor / "request.json", _base_request())
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))
    out = (repo if where == "un-ignored-sibling" else tmp_path) / "kept" / "out"

    report = run_functional_verification(request, str(out))

    for key, name in zip(_ARTIFACTS, _NAMES, strict=True):
        written = out / name
        assert written.is_file()
        assert report["environment"][key] == {
            **_EXTERNAL,
            "sha256": _digest(written),
            "request_dir_path": None,
        }
    dumped = json.dumps(report)
    assert ".." not in dumped and str(out) not in dumped and str(tmp_path) not in dumped


# the CLI: the warning names this verb's layout


def test_cli_warning_names_where_this_verb_writes(tmp_path, capsys):
    """`klt functional-verification <ignored>/request.json --format json`,
    end to end through a real scoring command: one stderr line naming this
    verb's own layout (`.klt/functional-verification/`, or `-o/--outdir` --
    no `<run_id>/` level), stdout the report, the log located from it."""
    _repo_, anchor = _ignored(tmp_path)
    (anchor / "runner.py").write_text(_RUNNER)
    request = anchor / "request.json"
    request.write_text(
        json.dumps(
            {
                "sources": ["gcd.v"],
                "hdl_toplevel": "gcd",
                "testbench": {
                    "command": {
                        "argv": [sys.executable, "runner.py"],
                        "inputs": ["runner.py"],
                    }
                },
            }
        )
    )

    exit_code = main(["functional-verification", str(request), "--format", "json"])

    captured = capsys.readouterr()
    assert exit_code == 0
    assert captured.err.splitlines() == [_WARNING]
    log = _resolved(anchor, json.loads(captured.out)["environment"]["test_log"])
    assert log.name == "runner.log"
    assert "runner output belongs in its log" in log.read_text()
