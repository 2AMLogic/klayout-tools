"""Offline failure-gate tests; real pinned layouts are exercised by the CI job."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import subprocess
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
GDS_ERROR = "HTTP Error 503: Backend.max_conn reached"
API_ERROR = "HTTP Error 403: API rate limit exceeded for 20.1.2.3"
HINT = "GH_TOKEN is unset"
ROUTE = "github-contents-api"
DELAYS = (15.0, 30.0, 60.0, 120.0)
FETCH, REFUSED = "fetched", "refused"
OTHER = b"%SEMI-OASIS\r\n\x01not the pinned layout"
FETCHED = {"artifacts": {"gds": {"url": "https://example.org/a.oas", "sha256": "abc"}}}
UNFETCHED = {
    "artifacts": {"gds": {"url": "https://example.org/a.oas", "error": GDS_ERROR}}
}


def load_sample():
    return json.loads((ROOT / "tests/corpus/tt_gf0p2_drc_sample.json").read_text())


def layout(macro: str) -> bytes:
    """Stand-in bytes for a sampled layout; the real ones are never vendored."""
    return b"%SEMI-OASIS\r\n\x01" + macro.encode()


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _url(sample, template: str, macro: str) -> str:
    return sample[template].format(
        shuttle_repo=sample["repo"].removeprefix("https://github.com/"),
        shuttle_commit=sample["commit"],
        macro=macro,
    )


def raw_url(sample, macro: str) -> str:
    return _url(sample, "gds_url_template", macro)


def api_url(sample, macro: str) -> str:
    return _url(sample, "gds_api_url_template", macro)


def designs(sample, *states) -> dict:
    """``{macro: manifest}``: each design with ``FETCH``, ``REFUSED``, ``None``
    (no manifest) or other bytes, as the fetch CLI leaves it behind."""
    manifests = {}
    for project, state in zip(sample["projects"], states, strict=True):
        macro, url = project["macro"], raw_url(sample, project["macro"])
        if state == REFUSED:
            manifests[macro] = {"artifacts": {"gds": {"url": url, "error": GDS_ERROR}}}
        elif state is not None:
            data = state if isinstance(state, bytes) else layout(macro)
            manifests[macro] = {
                "artifacts": {
                    "gds": {
                        "url": url,
                        "sha256": sha256(data),
                        "bytes": len(data),
                        "from_cache": False,
                    }
                }
            }
    return manifests


def write_manifest(cache, sample, macro, manifest):
    """Write ``manifest`` for one design: a dict, raw text, or ``None`` for none."""
    if manifest is None:
        return
    path = cache / "manifests" / sample["id"] / f"{macro}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(manifest if isinstance(manifest, str) else json.dumps(manifest))


def read_manifest(cache, sample, macro) -> dict:
    return json.loads(
        (cache / "manifests" / sample["id"] / f"{macro}.json").read_text()
    )


def stage_run(results, sample, cache):
    """Lay out what ``tt_corpus_run.py`` leaves behind: a design with a layout
    passes, and one without is recorded ``skipped`` with no envelope."""
    records = []
    for project in sample["projects"]:
        macro = project["macro"]
        gds = read_manifest(cache, sample, macro)["artifacts"]["gds"] or {}
        passed = "sha256" in gds
        if passed:
            directory = results / sample["id"] / macro
            directory.mkdir(parents=True)
            (directory / "drc.envelope.json").write_text(
                json.dumps({"status": "clean", "violation_count": 0})
            )
        records.append(
            {
                "macro": macro,
                "shuttle": sample["id"],
                "stage": "drc",
                "outcome": "pass" if passed else "skipped",
                "exit_code": 0 if passed else None,
                "duration_s": 51.2 if passed else 0.0,
            }
        )
    (results.parent / "run.json").write_text(json.dumps({"records": records}))


def refusing(*_args) -> bytes:
    raise OSError(API_ERROR)


@pytest.fixture(autouse=True)
def no_token_in_the_environment(monkeypatch):
    monkeypatch.delenv("GH_TOKEN", raising=False)


@pytest.fixture
def sample_tool():
    spec = importlib.util.spec_from_file_location(
        "tt_corpus_sample", ROOT / "scripts/tt_corpus_sample.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def pinned(tmp_path):
    """The real sample, each layout digest replaced by that of its stand-in bytes."""
    sample = load_sample()
    for project in sample["projects"]:
        project["gds_sha256"] = sha256(layout(project["macro"]))
    path = tmp_path / "sample.json"
    path.write_text(json.dumps(sample))
    return sample, path


@pytest.fixture
def run_adapter(sample_tool, pinned, tmp_path, monkeypatch, capsys):
    """``run(raw, api=refusing)``: the adapter on the pinned sample, stubbed end
    to end.

    ``raw(attempt)`` gives ``{macro: manifest}`` for what the fetch CLI leaves
    behind; ``api(call, url)`` gives the bytes the GitHub contents API serves
    or raises. The result carries ``code``, ``calls`` (script names),
    ``api_calls`` (``(url, token)``), ``sleeps``, ``out``, ``err`` and ``cache``.
    """
    sample, path = pinned
    output = tmp_path / "out"
    cache = output / "cache"

    def run(raw, api=refusing):
        calls, api_calls, sleeps = [], [], []
        monkeypatch.setattr(time, "sleep", sleeps.append)

        def api_get(url, token):
            api_calls.append((url, token))
            return api(len(api_calls), url)

        def fake(command, **_):
            name = Path(command[1]).name
            calls.append(name)
            if name == "tt_corpus_fetch.py":
                for macro, manifest in raw(calls.count(name)).items():
                    write_manifest(cache, sample, macro, manifest)
            else:
                stage_run(output / "results", sample, cache)

        monkeypatch.setattr(sample_tool.subprocess, "run", fake)
        argv = ["--sample", str(path), "--output-dir", str(output)]
        code = sample_tool.main(argv, api_get=api_get)
        captured = capsys.readouterr()
        return SimpleNamespace(
            code=code,
            calls=calls,
            api_calls=api_calls,
            sleeps=sleeps,
            out=captured.out,
            err=captured.err,
            cache=cache,
        )

    return run


@pytest.mark.parametrize(
    "manifest, reason",
    [
        (FETCHED, None),
        (UNFETCHED, GDS_ERROR),
        ({"artifacts": {"gds": None}}, "the fetch recorded no GDS"),
        (
            {"excluded": True, "exclusion_reason": "source fetch failed: 503"},
            "source fetch failed: 503",
        ),
        (None, "no readable manifest"),
        ("{not json", "no readable manifest"),
    ],
    ids=["fetched", "fetch-error", "no-gds", "excluded", "no-manifest", "bad-json"],
)
def test_missing_gds_reports_why_a_design_has_no_layout(
    sample_tool, tmp_path, manifest, reason
):
    sample = load_sample()
    first, second = [project["macro"] for project in sample["projects"]]
    write_manifest(tmp_path, sample, first, manifest)
    write_manifest(tmp_path, sample, second, FETCHED)
    missing = {} if reason is None else {first: reason}
    assert sample_tool._missing_gds(sample, tmp_path) == missing


def test_retry_schedule_is_minutes_long_and_within_the_job_budget(sample_tool):
    assert sample_tool.RETRY_DELAYS_S == DELAYS
    assert sample_tool.MAX_FETCH_ATTEMPTS == 5
    assert sum(sample_tool.RETRY_DELAYS_S) <= 240


def test_clean_fetch_runs_each_script_once(run_adapter, pinned):
    sample, _ = pinned
    got = run_adapter(lambda attempt: designs(sample, FETCH, FETCH))
    assert got.code == 0
    assert got.calls == ["tt_corpus_fetch.py", "tt_corpus_run.py"]
    assert got.api_calls == got.sleeps == []
    assert got.err == ""


@pytest.mark.parametrize("recovers_on", [2, 5], ids=["second-attempt", "last-attempt"])
def test_transient_fetch_error_is_retried(run_adapter, pinned, recovers_on):
    sample, _ = pinned
    flaky = sample["projects"][1]["macro"]

    def raw(attempt):
        return designs(sample, FETCH, FETCH if attempt >= recovers_on else REFUSED)

    got = run_adapter(raw)
    assert got.code == 0
    assert got.calls == ["tt_corpus_fetch.py"] * recovers_on + ["tt_corpus_run.py"]
    assert f"{flaky}: {GDS_ERROR}; {ROUTE}: {API_ERROR}" in got.out
    assert "retrying" in got.out
    assert got.sleeps == list(DELAYS[: recovers_on - 1])
    assert len(got.api_calls) == recovers_on - 1


@pytest.mark.parametrize("unfetched", [[1], [0, 1]], ids=["one-design", "every-design"])
@pytest.mark.parametrize("state", [REFUSED, None], ids=["fetch-error", "no-manifest"])
def test_exhausted_retries_is_an_infrastructure_error(
    run_adapter, pinned, unfetched, state
):
    sample, _ = pinned
    macros = [project["macro"] for project in sample["projects"]]
    states = [state if index in unfetched else FETCH for index in range(len(macros))]
    got = run_adapter(lambda attempt: designs(sample, *states))
    assert got.code == 1
    assert got.calls == ["tt_corpus_fetch.py"] * 5
    assert "infrastructure error, not a DRC result" in got.err
    assert "DRC did not pass" not in got.err
    recorded = GDS_ERROR if state else "no readable manifest"
    for index in unfetched:
        assert f"{macros[index]}: {recorded}" in got.err
    assert got.sleeps == list(DELAYS)
    if state is None:
        assert got.api_calls == [] and "only serves a failed layout" in got.err
    else:
        assert len(got.api_calls) == 5 * len(unfetched)
        assert f"{ROUTE}: {API_ERROR} ({HINT}" in got.err


def test_second_source_serves_what_raw_refuses_without_sleeping(run_adapter, pinned):
    sample, _ = pinned
    flaky = sample["projects"][1]["macro"]
    data = layout(flaky)
    got = run_adapter(
        lambda attempt: designs(sample, FETCH, REFUSED), lambda c, u: data
    )
    assert got.code == 0
    assert got.calls == ["tt_corpus_fetch.py", "tt_corpus_run.py"]
    assert got.api_calls == [(api_url(sample, flaky), None)]
    assert got.sleeps == []
    assert (got.cache / "blobs" / sha256(data)).read_bytes() == data
    assert json.loads((got.cache / "urls.json").read_text()) == {
        raw_url(sample, flaky): sha256(data)
    }
    assert read_manifest(got.cache, sample, flaky)["artifacts"]["gds"] == {
        "url": raw_url(sample, flaky),
        "sha256": sha256(data),
        "bytes": len(data),
        "from_cache": False,
        "route": ROUTE,
    }
    assert f"{flaky}: layout obtained through {ROUTE}" in got.out


def test_second_source_is_retried_alongside_the_raw_fetch(run_adapter, pinned):
    sample, _ = pinned
    flaky = sample["projects"][1]["macro"]
    got = run_adapter(
        lambda attempt: designs(sample, FETCH, REFUSED),
        lambda call, url: refusing() if call == 1 else layout(flaky),
    )
    assert got.code == 0
    assert got.calls == ["tt_corpus_fetch.py"] * 2 + ["tt_corpus_run.py"]
    assert len(got.api_calls) == 2 and got.sleeps == [15.0]


@pytest.mark.parametrize("served_by", [ROUTE, "raw"])
def test_layout_that_is_not_the_pinned_bytes_never_reaches_drc(
    run_adapter, pinned, served_by
):
    sample, _ = pinned
    flaky = sample["projects"][1]["macro"]

    def raw(attempt):
        return designs(sample, FETCH, REFUSED if served_by == ROUTE else OTHER)

    got = run_adapter(raw, lambda call, url: OTHER)
    assert got.code == 1 and got.calls == ["tt_corpus_fetch.py"]
    assert len(got.api_calls) == (served_by == ROUTE) and got.sleeps == []
    served = (
        f"{ROUTE} served sha256 {sha256(OTHER)}"
        if served_by == ROUTE
        else f"sha256 {sha256(OTHER)} from {raw_url(sample, flaky)}"
    )
    assert (
        f"pinned layout mismatch, not a DRC result: {flaky}: {served}, "
        f"pinned {sha256(layout(flaky))}"
    ) in got.err
    if served_by == ROUTE:
        gds = read_manifest(got.cache, sample, flaky)["artifacts"]["gds"]
        assert gds == {"url": raw_url(sample, flaky), "error": GDS_ERROR}
        assert not (got.cache / "blobs").exists()


@pytest.mark.parametrize("token", [None, "sekret"], ids=["no-token", "token"])
def test_api_refusal_names_a_missing_token_and_never_prints_one(
    run_adapter, pinned, monkeypatch, token
):
    sample, _ = pinned
    if token:
        monkeypatch.setenv("GH_TOKEN", token)
    got = run_adapter(lambda attempt: designs(sample, REFUSED, REFUSED))
    assert got.code == 1
    assert {given for _, given in got.api_calls} == {token}
    assert (HINT in got.err) == (token is None)
    assert "sekret" not in got.err + got.out


@pytest.mark.parametrize(
    "mutate, message",
    [
        (lambda s: s["projects"][0].pop("gds_sha256"), "pins no 64-hex gds_sha256"),
        (lambda s: s["projects"][0].__setitem__("gds_sha256", "abc"), "pins no 64-hex"),
        (lambda s: s.pop("gds_api_url_template"), "names no 'gds_api_url_template'"),
        (
            lambda s: s.__setitem__(
                "gds_api_url_template", "https://example.org/{macro}"
            ),
            "reads api.github.com only",
        ),
        (lambda s: s.__setitem__("repo", "https://gitlab.com/a/b/c"), "owner/repo"),
    ],
    ids=["no-digest", "short-digest", "no-template", "other-host", "bad-repo"],
)
def test_sample_must_pin_every_layout_and_name_an_api_source(
    run_adapter, pinned, mutate, message
):
    sample, path = pinned
    mutate(sample)
    path.write_text(json.dumps(sample))
    got = run_adapter(lambda attempt: designs(sample, FETCH, FETCH))
    assert got.code == 1 and got.calls == [] and got.api_calls == []
    assert message in got.err


def test_api_get_sends_the_token_to_the_api_host_only(sample_tool, monkeypatch):
    sent = []

    class Opener:
        def open(self, request, timeout):
            sent.append((request, timeout))
            return io.BytesIO(layout("served"))

    monkeypatch.setattr(
        sample_tool.urllib.request, "build_opener", lambda *handlers: Opener()
    )
    url = "https://api.github.com/repos/o/r/contents/x.oas?ref=abc"
    assert sample_tool._api_get(url, "sekret") == layout("served")
    assert sample_tool._api_get(url, None) == layout("served")
    (request, timeout), (anonymous, _) = sent
    assert request.full_url == url and timeout == sample_tool.API_TIMEOUT_S
    assert request.get_header("Authorization") == "Bearer sekret"
    assert request.get_header("Accept") == "application/vnd.github.raw+json"
    assert "klayout-tools" in request.get_header("User-agent")
    assert anonymous.get_header("Authorization") is None
    with pytest.raises(ValueError, match="api.github.com only"):
        sample_tool._api_get("https://raw.githubusercontent.com/o/r/x.oas", "sekret")
    assert len(sent) == 2


def test_api_redirects_stay_on_the_api_host(sample_tool):
    handler = sample_tool._ApiRedirects()
    request = urllib.request.Request("https://api.github.com/repos/o/r/contents/x")
    moved = handler.redirect_request(
        request, None, 302, "Found", {}, "https://api.github.com/x"
    )
    assert moved.full_url == "https://api.github.com/x"
    with pytest.raises(OSError, match="refusing redirect"):
        handler.redirect_request(
            request, None, 302, "Found", {}, "https://raw.githubusercontent.com/o/r/x"
        )


def test_workflow_hands_the_fetch_its_read_only_token():
    workflow = yaml.safe_load(
        (ROOT / ".github/workflows/tt-corpus-sample.yml").read_text()
    )
    assert workflow["permissions"] == {"contents": "read"}
    job = workflow["jobs"]["tt-drc-sample"]
    assert "permissions" not in job
    (step,) = [s for s in job["steps"] if "tt_corpus_sample.py" in s.get("run", "")]
    assert step["env"] == {"GH_TOKEN": "${{ github.token }}"}


def test_no_sampled_layout_is_vendored():
    tracked = subprocess.run(
        ["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.splitlines()
    macros = {project["macro"] for project in load_sample()["projects"]}
    assert not [path for path in tracked if Path(path).stem in macros]


@pytest.mark.parametrize("failed_script", ["tt_corpus_fetch.py", "tt_corpus_run.py"])
def test_nonzero_fetch_or_runner_fails(
    sample_tool, pinned, tmp_path, monkeypatch, failed_script
):
    sample, path = pinned
    for macro, manifest in designs(sample, FETCH, FETCH).items():
        write_manifest(tmp_path / "cache", sample, macro, manifest)
    calls = []

    def fail(command, **_):
        calls.append(Path(command[1]).name)
        if calls[-1] == failed_script:
            raise subprocess.CalledProcessError(2, command)

    monkeypatch.setattr(sample_tool.subprocess, "run", fail)
    argv = ["--sample", str(path), "--output-dir", str(tmp_path)]
    assert sample_tool.main(argv, api_get=refusing) == 1
    assert calls[-1] == failed_script
