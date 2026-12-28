"""Run and strictly verify the pinned Tiny Tapeout DRC CI sample.

Uses the existing fetch/runner CLIs serially. The runner intentionally records
failures without exiting nonzero; this CI adapter requires every expected design
to have a pass record AND a clean DRC envelope. No corpus content is vendored.

The fetch CLI also exits 0 when one layout download fails and records the error
in that design's manifest, so the adapter re-reads the manifests after the
fetch. A design left without a layout is first served by the sample's second
source, the GitHub contents API, and then re-fetched with an escalating backoff;
whatever still has none is reported as an infrastructure error, never as a DRC
result.

The sample JSON pins every layout by ``gds_sha256``. Bytes from either source
must hash to that digest before DRC runs on them; anything else fails the job.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any, NamedTuple

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SAMPLE = ROOT / "tests/corpus/tt_gf0p2_drc_sample.json"
RETRY_DELAYS_S = (15.0, 30.0, 60.0, 120.0)
MAX_FETCH_ATTEMPTS = len(RETRY_DELAYS_S) + 1
API_HOST = "api.github.com"
API_ROUTE = "github-contents-api"
API_USER_AGENT = (
    "klayout-tools-tt-corpus/1 (+https://github.com/2AMLogic/klayout-tools)"
)
API_TIMEOUT_S = 30.0
TOKEN_ENV = "GH_TOKEN"
NO_TOKEN_HINT = (
    f"{TOKEN_ENV} is unset: pass the workflow's read-only token for the "
    "authenticated API rate limit"
)

# api_get(url, token) -> bytes; raises OSError when the API refuses.
ApiGet = Callable[[str, str | None], bytes]


class LayoutMismatch(RuntimeError):
    """A source served bytes that are not the pinned layout."""


class Pinned(NamedTuple):
    """One sampled layout: the bytes it must hash to and where else to read it."""

    sha256: str
    api_url: str


def verify(sample: dict[str, Any], summary: dict[str, Any], results_dir: Path) -> None:
    expected = {(p["macro"], sample["id"], "drc") for p in sample["projects"]}
    records = summary["records"]
    actual = {(r["macro"], r["shuttle"], r["stage"]) for r in records}
    if not expected or actual != expected or len(records) != len(expected):
        raise ValueError("sample records are missing, duplicated, or unexpected")
    for record in records:
        print(
            f"{record['macro']}: {record['outcome']}, {record['duration_s']} s",
            flush=True,
        )
    for record in records:
        macro = record["macro"]
        if record["outcome"] != "pass" or record["exit_code"] != 0:
            raise ValueError(f"{macro}: DRC did not pass: {record}")
        envelope = json.loads(
            (results_dir / sample["id"] / macro / "drc.envelope.json").read_text()
        )
        if (
            envelope.get("error")
            or envelope.get("status") != "clean"
            or envelope.get("violation_count") != 0
        ):
            raise ValueError(f"{macro}: DRC envelope is not clean")


def _run(command: list[str], log: Path) -> None:
    with log.open("w") as stdout:
        subprocess.run(
            [sys.executable, str(ROOT / "scripts" / command[0]), *command[1:]],
            stdout=stdout,
            check=True,
        )


def _manifest_path(sample: dict[str, Any], cache: Path, macro: str) -> Path:
    return cache / "manifests" / sample["id"] / f"{macro}.json"


def _read_manifest(sample: dict[str, Any], cache: Path, macro: str) -> dict[str, Any]:
    """The design's manifest, or ``{}`` when there is no readable JSON object."""
    try:
        manifest = json.loads(_manifest_path(sample, cache, macro).read_text())
    except (OSError, ValueError):
        return {}
    return manifest if isinstance(manifest, dict) else {}


def _missing_gds(sample: dict[str, Any], cache: Path) -> dict[str, str]:
    """``{macro: recorded reason}`` for sampled designs with no fetched layout."""
    missing = {}
    for project in sample["projects"]:
        macro = project["macro"]
        manifest = _read_manifest(sample, cache, macro)
        if not manifest:
            missing[macro] = "no readable manifest"
            continue
        gds = (manifest.get("artifacts") or {}).get("gds")
        if gds and "sha256" in gds:
            continue
        missing[macro] = (
            (gds or {}).get("error")
            or manifest.get("exclusion_reason")
            or "the fetch recorded no GDS"
        )
    return missing


def _unpinned(
    sample: dict[str, Any], cache: Path, pinned: dict[str, Pinned]
) -> dict[str, str]:
    """``{macro: why}`` for fetched layouts whose sha256 is not the pinned one."""
    wrong = {}
    for project in sample["projects"]:
        macro = project["macro"]
        gds = (_read_manifest(sample, cache, macro).get("artifacts") or {}).get("gds")
        if (
            isinstance(gds, dict)
            and "sha256" in gds
            and gds["sha256"] != pinned[macro].sha256
        ):
            wrong[macro] = (
                f"sha256 {gds['sha256']} from {gds.get('url')}, "
                f"pinned {pinned[macro].sha256}"
            )
    return wrong


def _describe(why: dict[str, str]) -> str:
    return "; ".join(f"{macro}: {reason}" for macro, reason in why.items())


def _targets(sample: dict[str, Any]) -> dict[str, Pinned]:
    """``{macro: pinned digest and GitHub contents API URL}`` for the sample."""
    repo = urllib.parse.urlsplit(sample.get("repo") or "").path.strip("/")
    if not re.fullmatch(r"[^/\s]+/[^/\s]+", repo):
        raise ValueError(f"sample repo is not a GitHub owner/repo URL: {repo!r}")
    targets = {}
    for project in sample["projects"]:
        macro = project["macro"]
        digest = project.get("gds_sha256")
        if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise ValueError(f"sample project {macro} pins no 64-hex gds_sha256")
        try:
            url = sample["gds_api_url_template"].format(
                shuttle_repo=repo, shuttle_commit=sample["commit"], macro=macro
            )
        except KeyError as exc:
            raise ValueError(f"sample names no {exc} for {API_ROUTE}") from exc
        if urllib.parse.urlsplit(url).netloc != API_HOST:
            raise ValueError(f"{API_ROUTE} reads {API_HOST} only, not {url}")
        targets[macro] = Pinned(digest, url)
    return targets


class _ApiRedirects(urllib.request.HTTPRedirectHandler):
    """Follow the API's redirects within its own host only: a token never leaves it."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        original, target = (
            urllib.parse.urlsplit(url).netloc for url in (req.full_url, newurl)
        )
        if original != target:
            raise OSError(f"{req.full_url}: refusing redirect to {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _api_get(url: str, token: str | None) -> bytes:
    """GET ``url`` from the GitHub API; ``token`` goes to that host only."""
    if urllib.parse.urlsplit(url).netloc != API_HOST:
        raise ValueError(f"{API_ROUTE} reads {API_HOST} only, not {url}")
    headers = {
        "User-Agent": API_USER_AGENT,
        "Accept": "application/vnd.github.raw+json",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    request = urllib.request.Request(url, headers=headers)  # noqa: S310
    opener = urllib.request.build_opener(_ApiRedirects)
    with opener.open(request, timeout=API_TIMEOUT_S) as response:
        return response.read()


def _record_layout(
    cache: Path,
    path: Path,
    manifest: dict[str, Any],
    url: str,
    data: bytes,
    digest: str,
) -> None:
    """Lay out ``data`` as the fetch CLI records a successful download of ``url``."""
    blob = cache / "blobs" / digest
    blob.parent.mkdir(parents=True, exist_ok=True)
    blob.write_bytes(data)
    urls_path = cache / "urls.json"
    urls = json.loads(urls_path.read_text()) if urls_path.is_file() else {}
    urls[url] = digest
    urls_path.write_text(json.dumps(urls, indent=2, sort_keys=True) + "\n")
    manifest["artifacts"]["gds"] = {
        "url": url,
        "sha256": digest,
        "bytes": len(data),
        "from_cache": False,
        "route": API_ROUTE,
    }
    path.write_text(json.dumps(manifest, indent=2, sort_keys=True) + "\n")


def _fetch_via_api(
    sample: dict[str, Any],
    cache: Path,
    missing: dict[str, str],
    pinned: dict[str, Pinned],
    api_get: ApiGet,
    token: str | None,
) -> dict[str, str]:
    """Record the layouts in ``missing`` from the GitHub contents API.

    Returns the designs still without one, each reason extended with what the
    API said. Bytes that are not the pinned layout raise instead.
    """
    still = {}
    for macro, reason in missing.items():
        path = _manifest_path(sample, cache, macro)
        manifest = _read_manifest(sample, cache, macro)
        gds = (manifest.get("artifacts") or {}).get("gds")
        if not isinstance(gds, dict) or not gds.get("url") or not gds.get("error"):
            still[macro] = f"{reason}; {API_ROUTE} only serves a failed layout download"
            continue
        try:
            data = api_get(pinned[macro].api_url, token)
        except OSError as exc:
            still[macro] = f"{reason}; {API_ROUTE}: {exc}" + (
                "" if token else f" ({NO_TOKEN_HINT})"
            )
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest != pinned[macro].sha256:
            raise LayoutMismatch(
                f"{macro}: {API_ROUTE} served sha256 {digest}, "
                f"pinned {pinned[macro].sha256}"
            )
        _record_layout(cache, path, manifest, gds["url"], data, digest)
        print(
            f"{macro}: layout obtained through {API_ROUTE} after {reason}",
            flush=True,
        )
    return still


def _fetch(
    sample: dict[str, Any],
    cache: Path,
    command: list[str],
    log: Path,
    pinned: dict[str, Pinned],
    api_get: ApiGet,
    token: str | None,
) -> dict[str, str]:
    """Run the fetch until every design has its pinned layout; return those without."""
    missing = {}
    for attempt in range(1, MAX_FETCH_ATTEMPTS + 1):
        _run(command, log)
        if wrong := _unpinned(sample, cache, pinned):
            raise LayoutMismatch(_describe(wrong))
        missing = _missing_gds(sample, cache)
        if missing:
            missing = _fetch_via_api(sample, cache, missing, pinned, api_get, token)
        if not missing:
            break
        if attempt < MAX_FETCH_ATTEMPTS:
            delay = RETRY_DELAYS_S[attempt - 1]
            print(
                f"fetch attempt {attempt} of {MAX_FETCH_ATTEMPTS} left no GDS: "
                f"{_describe(missing)}; retrying in {delay:g} s",
                flush=True,
            )
            time.sleep(delay)
    return missing


def main(argv: list[str] | None = None, api_get: ApiGet | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--sample", type=Path, default=DEFAULT_SAMPLE)
    parser.add_argument("--output-dir", type=Path, default=Path(".cache/tt-drc-sample"))
    args = parser.parse_args(argv)
    output = args.output_dir.resolve()
    output.mkdir(parents=True, exist_ok=True)
    sample = json.loads(args.sample.read_text())
    if not 1 <= len(sample["projects"]) <= 10:
        raise ValueError("sample must contain 1-10 designs")
    cache = output / "cache"
    results = output / "results"
    fetch_command = [
        "tt_corpus_fetch.py",
        "--index-file",
        str(args.sample.resolve()),
        "--shuttle",
        sample["id"],
        "--pdk",
        "gf180mcuD",
        "--cache-dir",
        str(cache),
        "--gds-url-template",
        sample["gds_url_template"],
    ]
    run_command = [
        "tt_corpus_run.py",
        "--shuttle",
        sample["id"],
        "--cache-dir",
        str(cache),
        "--results-dir",
        str(results),
        "--stages",
        "drc",
        "--timeout-s",
        "300",
        "--force",
        "--klt",
        str(Path(sys.executable).parent / "klt"),
    ]
    try:
        pinned = _targets(sample)
        token = os.environ.get(TOKEN_ENV) or None
        if missing := _fetch(
            sample,
            cache,
            fetch_command,
            output / "fetch.json",
            pinned,
            api_get or _api_get,
            token,
        ):
            print(
                "TT DRC sample failed: infrastructure error, not a DRC result: no GDS "
                f"after {MAX_FETCH_ATTEMPTS} fetch attempts: {_describe(missing)}",
                file=sys.stderr,
            )
            return 1
        _run(run_command, output / "run.json")
        verify(sample, json.loads((output / "run.json").read_text()), results)
    except LayoutMismatch as exc:
        print(
            f"TT DRC sample failed: pinned layout mismatch, not a DRC result: {exc}",
            file=sys.stderr,
        )
        return 1
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as exc:
        print(f"TT DRC sample failed: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
