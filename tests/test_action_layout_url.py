"""Exercise the klt verify Action against a loopback release server (#12451)."""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import klayout.db as kdb
import pytest

from _release_publish_stub import REPO_ROOT
from test_action_release_current_reports import ACTION_YAML, STEPS, _checkout

LAYOUT = (REPO_ROOT / "examples/drc/example.gds").read_bytes()
GZIPPED = gzip.compress(LAYOUT, mtime=0)
PIN = hashlib.sha256(LAYOUT).hexdigest()
CONTAINER_PIN = hashlib.sha256(GZIPPED).hexdigest()
CLEAN_LAYOUT = REPO_ROOT / "tests/corpus/sky130/sky130_fd_sc_hd__inv_1.gds"


@pytest.fixture(scope="module")
def oasis():
    layout = kdb.Layout()
    layout.read_bytes(LAYOUT)
    options = kdb.SaveLayoutOptions()
    options.format = "OASIS"
    return layout.write_bytes(options)


@pytest.fixture
def release(monkeypatch, oasis):
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.setenv(name, "127.0.0.1")
    requests = []
    assets = {
        "/chip.gds": LAYOUT,
        "/chip.oas.gz": gzip.compress(oasis),
        "/asset?signature=temporary": GZIPPED,
        "/bad.gds.gz": b"bad gzip",
        "/truncated.gds.gz": GZIPPED[:-4],
        "/truncated-inner.gds.gz": gzip.compress(GZIPPED[:-4]),
        "/short.gds": LAYOUT,
        # The .gz asset gzipped again in transit, then once more.
        "/twice.gds.gz": gzip.compress(GZIPPED),
        "/thrice.gds.gz": gzip.compress(gzip.compress(GZIPPED)),
    }
    redirects = {
        "/chip.gds.gz": "/asset?signature=temporary",
        "/ftp": "ftp://127.0.0.1:1/chip.gds",
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path in redirects:
                self.send_response(302)
                self.send_header("Location", redirects[self.path])
                self.end_headers()
            elif self.path in assets:
                data = assets[self.path]
                self.send_response(200)
                missing = self.path == "/short.gds"
                self.send_header("Content-Length", str(len(data) + missing))
                if (
                    data[:2] == b"\x1f\x8b"
                    and self.path != "/asset?signature=temporary"
                ):
                    self.send_header("Content-Encoding", "gzip")
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_error(404)

        def log_message(self, *args):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Handler) as server:
        thread = threading.Thread(
            target=server.serve_forever, args=(0.02,), daemon=True
        )
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", requests
        finally:
            server.shutdown()
            thread.join()


def _workspace(tmp_path, *, stub=True):
    work = _checkout(
        tmp_path,
        {"verbs": "drc,layout-metrics,render", "fail-on-findings": "false"},
        recording_klt=stub,
    )
    work.inputs.pop("layout")
    if stub:
        work.inputs["render-labels"] = "true"  # The stub has no render --help.
    runner = tmp_path / "runner temp"
    runner.mkdir()
    work.env.update(GITHUB_ACTION_PATH=str(REPO_ROOT), RUNNER_TEMP=str(runner))
    return work


@pytest.mark.parametrize("path", ["/chip.gds", "/chip.gds.gz", "/twice.gds.gz"])
def test_public_layout_reaches_real_verbs_summary_and_release(tmp_path, release, path):
    base, requests = release
    work = _workspace(tmp_path, stub=False)
    url = base + path
    work.inputs.update({"layout-url": url, "layout-sha256": PIN})
    # A preferred filename left in the workspace must not win metrics discovery.
    (tmp_path / "layout.gds").write_bytes(b"stale")
    result = work.produce()
    assert requests == (
        [path, "/asset?signature=temporary"] if path == "/chip.gds.gz" else [path]
    )
    assert "klt drc exited 3" in result.stdout
    assert "klt layout-metrics exited 0" in result.stdout
    assert "klt render exited 0" in result.stdout
    outputs = work.outputs()
    assert outputs["layout-sha256"] == PIN
    assert outputs["overall-status"] == "1"
    # Findings are data: the violating report is still summarized and uploaded.
    assert outputs["json-files"].splitlines() == [
        str(work.out / f"{verb}.json") for verb in ("drc", "layout-metrics", "render")
    ]
    drc = json.loads((work.out / "drc.json").read_text())
    assert drc["provenance"]["input"]["content_hash"] == f"sha256:{PIN}"
    metrics = json.loads((work.out / "layout-metrics.json").read_text())
    assert metrics["status"] == "ok"
    assert metrics["drc"]["violation_count"] == drc["violation_count"] == 5
    assert not list(Path(work.env["RUNNER_TEMP"]).iterdir())

    work.bind("report", outputs)
    report = work.run(STEPS["report"]["run"])
    assert report.returncode == 0, report.stderr
    summary = (work.out / "step-summary.md").read_text()
    assert summary == Path(work.env["GITHUB_STEP_SUMMARY"]).read_text()
    assert "violations" in summary
    published = work.publish(outputs)
    assert published.returncode == 0, published.stderr
    notes = (work.store / "notes").read_text()
    for text in (summary, notes):
        assert url in text and f"sha256:{PIN}" in text
        assert "signature=" not in text and CONTAINER_PIN not in text
    assert "downloaded" in notes and "matches this commit" not in notes
    assert "**5 violations**" in notes
    assert (work.store / "assets/overview.png").read_bytes() == (
        work.out / "renders/overview.png"
    ).read_bytes()
    work.bind("evaluate", outputs)
    assert work.run(STEPS["evaluate"]["run"]).returncode == 0
    assert work.outputs()["status"] == "failure"


def test_gzipped_oasis_without_rolling_release(tmp_path, release, oasis):
    base, requests = release
    work = _workspace(tmp_path, stub=False)
    pin = hashlib.sha256(oasis).hexdigest()
    work.inputs.update(
        {
            "layout-url": base + "/chip.oas.gz",
            "layout-sha256": pin.upper(),
            "verbs": "layers,cells,stats,layout-metrics",
            "publish-release-tag": "",
        }
    )
    work.produce()
    assert requests == ["/chip.oas.gz"]
    outputs = work.outputs()
    assert outputs["overall-status"] == "0" and outputs["layout-sha256"] == pin
    assert outputs["render-files"] == ""
    metrics = json.loads((work.out / "layout-metrics.json").read_text())
    assert metrics["layout_file"] == "layout.oas" and metrics["status"] == "ok"
    work.bind("report", work.outputs())
    report = work.run(STEPS["report"]["run"])
    assert report.returncode == 0, report.stderr
    assert f"sha256:{pin}" in (work.out / "step-summary.md").read_text()


def test_stale_clean_report_never_gets_the_new_digest(tmp_path, release):
    base, _ = release
    work = _workspace(tmp_path, stub=False)
    report = work.out / "drc.json"
    work.inputs.update({"layout": str(CLEAN_LAYOUT), "verbs": "drc"})
    work.produce()
    work.bind("report", work.outputs())
    assert work.run(STEPS["report"]["run"]).returncode == 0
    summary = work.out / "step-summary.md"
    assert "No violations found" in summary.read_text()

    # Noclobber stands in for a read-only report, and also works as root.
    stale = report.read_bytes()
    Path(work.env["GITHUB_OUTPUT"]).write_text("")
    (work.out / ".report-files").unlink()
    work.inputs.pop("layout")
    work.inputs.update({"layout-url": base + "/chip.gds", "layout-sha256": PIN})
    result = work.produce("set -C\n")
    assert report.read_bytes() == stale
    assert f"::error::klt-action: could not write {report}" in result.stderr
    outputs = work.outputs()
    assert outputs["overall-status"] == "1" and outputs["json-files"] == ""

    work.bind("report", outputs)
    # A summary that cannot be replaced is not offered for upload either.
    blocked = work.run("set -C\n" + STEPS["report"]["run"])
    assert blocked.returncode != 0 and "summary-path" not in work.outputs()
    assert work.run(STEPS["report"]["run"]).returncode == 0
    assert work.outputs()["summary-path"] == str(summary)
    text = summary.read_text()
    assert f"sha256:{PIN}" in text and "No violations found" not in text


def test_changed_layout_cannot_authorize_publication(tmp_path, release):
    base, _ = release
    work = _workspace(tmp_path)
    work.inputs.update({"layout-url": base + "/chip.gds", "layout-sha256": PIN})
    work.bind("run-verbs")
    mutate = """
    klt() {
      if [[ "$1" == render ]]; then echo changed >> "$2"; fi
      command klt "$@"
    }
    """
    result = work.run(mutate + STEPS["run-verbs"]["run"])
    assert result.returncode != 0 and "layout changed" in result.stderr
    assert not Path(work.env["GITHUB_OUTPUT"]).exists()
    calls = work.calls()
    assert calls["render"][1] == calls["drc"][1]
    assert calls["layout-metrics"][1] == str(Path(calls["drc"][1]).parent)


@pytest.mark.parametrize(
    ("path", "pin", "diagnostic"),
    [
        ("/missing.gds", PIN, "404"),
        ("/ftp", PIN, "HTTP(S)"),
        ("/bad.gds.gz", PIN, "gzip"),
        ("/truncated.gds.gz", PIN, "end-of-stream"),
        ("/truncated-inner.gds.gz", PIN, "end-of-stream"),
        ("/chip.gds", "0" * 64, "SHA-256 mismatch"),
        ("/chip.gds.gz", CONTAINER_PIN, "SHA-256 mismatch"),
        ("/twice.gds.gz", CONTAINER_PIN, "SHA-256 mismatch"),
        ("/thrice.gds.gz", CONTAINER_PIN, "still gzip"),
        ("/short.gds", PIN, "1 bytes missing"),
    ],
)
def test_download_failure_stops_even_on_reused_runner(
    tmp_path, release, path, pin, diagnostic
):
    base, requests = release
    work = _workspace(tmp_path)
    work.inputs.update({"layout-url": base + "/chip.gds", "layout-sha256": PIN})
    work.produce()
    assert work.outputs()["overall-status"] == "0"
    stale = {p: p.read_bytes() for p in work.out.rglob("*") if p.is_file()}
    Path(work.env["GITHUB_OUTPUT"]).write_text("")
    work.klt_log.write_text("")
    requests.clear()

    work.inputs.update({"layout-url": base + path, "layout-sha256": pin})
    work.bind("run-verbs")
    failed = work.run(STEPS["run-verbs"]["run"])
    assert requests[0] == path
    assert failed.returncode != 0
    assert "::error::" in failed.stderr and diagnostic in failed.stderr
    assert "Traceback" not in failed.stderr
    assert work.outputs() == {} and work.calls() == {}
    assert not list(Path(work.env["RUNNER_TEMP"]).iterdir())
    assert {p: p.read_bytes() for p in work.out.rglob("*") if p.is_file()} == stale
    assert work.publish({}).returncode != 0
    assert not (work.store / "log").exists()
    work.bind("evaluate", {})
    assert work.run(STEPS["evaluate"]["run"]).returncode != 0
    assert work.outputs()["status"] == "failure"


def test_stale_reports_uploads_and_publishing_require_successful_producer():
    assert not ACTION_YAML["inputs"]["layout"]["required"]
    producer = STEPS["run-verbs"]
    assert not producer.get("continue-on-error")
    gate = "steps.run-verbs.outcome == 'success'"
    for name in ("report", "upload-json"):
        assert STEPS[name]["if"] == f"always() && {gate}"
    # Uploads take this run's own files, never a glob over the reused directory.
    produced = "steps.run-verbs.outputs"
    assert STEPS["upload-json"]["with"]["path"].splitlines() == [
        f"${{{{ {produced}.json-files }}}}",
        "${{ steps.report.outputs.summary-path }}",
    ]
    renders = STEPS["upload-renders"]
    assert renders["if"] == f"always() && {gate} && {produced}.render-files != ''"
    assert renders["with"]["path"] == f"${{{{ {produced}.render-files }}}}"
    # Retry gates require a failed initial upload, so a skipped upload cannot retry.
    assert gate in STEPS["publish-release"]["if"]


@pytest.mark.parametrize(
    "inputs",
    [
        {},
        {"layout": "missing.gds"},
        {"layout": "chip.gds", "layout-sha256": PIN},
        {"layout": "chip.gds", "layout-url": "/chip.gds", "layout-sha256": PIN},
        {"layout-url": "/chip.gds"},
        {"layout-sha256": PIN},
        {"layout-url": "/chip.gds", "layout-sha256": "f" * 63},
        {"layout-url": "/chip.gds", "layout-sha256": "x" * 64},
        {"layout-url": "/chip.gds", "layout-sha256": PIN + "\n"},
        {"layout-url": "/chip.gds?token=private", "layout-sha256": PIN},
        {"layout-url": "file:///chip.gds", "layout-sha256": PIN},
    ],
)
def test_invalid_source_fails_before_download_or_verbs(tmp_path, release, inputs):
    base, requests = release
    work = _workspace(tmp_path)
    work.inputs.update(inputs)
    if inputs.get("layout-url", "").startswith("/"):
        work.inputs["layout-url"] = base + inputs["layout-url"]
    work.bind("run-verbs")
    result = work.run(STEPS["run-verbs"]["run"])
    assert result.returncode != 0 and "::error::" in result.stderr
    assert requests == [] and not work.klt_log.exists()


def test_absolute_local_path_keeps_its_block_and_needs_no_download(tmp_path, release):
    _, requests = release
    work = _workspace(tmp_path)
    layout = tmp_path / "chip.gds"
    work.inputs["layout"] = str(layout)
    work.produce()
    assert requests == []
    assert work.calls()["drc"][1] == str(layout)
    assert work.calls()["layout-metrics"][1] == str(layout.parent)
    assert work.calls()["render"][1] == str(layout)
