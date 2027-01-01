"""The two forge reads of `scripts/_canary_release.py` and its digest
helpers (issue #12446), against a faked `gh` and, live, a real release."""

from __future__ import annotations

import gzip
import json
import subprocess
import tempfile
from pathlib import Path

import pytest

from ingest_canary_helpers import cr, ic
from ingest_canary_release_helpers import PUBLISHED, REPO, asset, sha256
from test_ingest_canary import _SKIP_NO_NETWORK


def _answered(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return lambda *a, **k: subprocess.CompletedProcess(
        a, returncode, stdout=stdout, stderr=stderr
    )


def test_release_assets_reads_every_page_skips_drafts_newest_first(monkeypatch):
    pages = [
        [
            {
                "tag_name": "v2",
                "draft": False,
                "published_at": PUBLISHED,
                "assets": [
                    {
                        "id": 2,
                        "name": "top.gds",
                        "browser_download_url": "u2",
                        "digest": "sha256:" + "a" * 64,
                    }
                ],
            },
            {
                "tag_name": "v3",
                "draft": True,
                "published_at": "2026-12-03T00:00:00Z",
                "assets": [
                    {"id": 3, "name": "draft.gds", "browser_download_url": "u3"}
                ],
            },
        ],
        [
            {
                "tag_name": "v1",
                "draft": False,
                "published_at": None,
                "assets": [{"id": 1, "name": "top.gds", "browser_download_url": "u1"}],
            }
        ],
    ]
    monkeypatch.setattr(cr.subprocess, "run", _answered(json.dumps(pages)))

    assert cr.release_assets(REPO) == [
        cr.ReleaseAsset(2, "v2", "top.gds", "u2", "a" * 64, PUBLISHED),
        cr.ReleaseAsset(1, "v1", "top.gds", "u1", None, ""),
    ]


_RECORD = {"id": 1, "name": "top.gds", "browser_download_url": "u"}


@pytest.mark.parametrize(
    "stdout",
    [
        "",
        "not json",
        '{"error": "nope"}',
        "[[3]]",
        json.dumps([[{"tag_name": "v1"}]]),
        json.dumps([[{"assets": [_RECORD]}]]),
        json.dumps([[{"tag_name": "v1", "assets": ["top.gds"]}]]),
        json.dumps([[{"tag_name": "v1", "assets": [{**_RECORD, "digest": 3}]}]]),
        json.dumps([[{"tag_name": "v1", "assets": [{**_RECORD, "name": None}]}]]),
        *(
            json.dumps(
                [
                    [
                        {
                            "tag_name": "v1",
                            "assets": [{k: v for k, v in _RECORD.items() if k != drop}],
                        }
                    ]
                ]
            )
            for drop in _RECORD
        ),
    ],
)
def test_release_assets_refuses_a_bad_answer(monkeypatch, stdout):
    monkeypatch.setattr(cr.subprocess, "run", _answered(stdout))
    with pytest.raises(ic.IngestError, match="did not return a list of release"):
        cr.release_assets(REPO)


def test_release_assets_refuses_a_failed_read(monkeypatch):
    monkeypatch.setattr(cr.subprocess, "run", _answered(returncode=1, stderr="gh: no"))
    with pytest.raises(ic.IngestError, match="could not list the releases"):
        cr.release_assets(REPO)


def test_download_asset_streams_by_id_and_refuses_a_failed_one(monkeypatch, tmp_path):
    listed = asset("v1", "top.gds", None, id=7)
    seen = []

    def fake_run(cmd, stdout, stderr):
        seen.append(cmd)
        stdout.write(b"\x00\x06gds")
        return subprocess.CompletedProcess(cmd, 0, stderr=b"")

    monkeypatch.setattr(cr.subprocess, "run", fake_run)
    assert cr.download_asset(REPO, listed, tmp_path) == tmp_path / "top.gds"
    assert (tmp_path / "top.gds").read_bytes() == b"\x00\x06gds"
    assert seen == [
        [
            "gh",
            "api",
            f"repos/{REPO}/releases/assets/7",
            "-H",
            "Accept: application/octet-stream",
        ]
    ]

    def partial(cmd, stdout, stderr):
        stdout.write(b"partial")
        return subprocess.CompletedProcess(cmd, 1, stderr=b"gh: HTTP 404")

    monkeypatch.setattr(cr.subprocess, "run", partial)
    with pytest.raises(
        ic.IngestError, match="v1/top.gds of .* is unavailable .*HTTP 404"
    ):
        cr.download_asset(REPO, listed, tmp_path)
    assert not (tmp_path / "top.gds").exists()

    monkeypatch.setattr(
        cr.subprocess,
        "run",
        lambda cmd, stdout, stderr: subprocess.CompletedProcess(cmd, 0, stderr=b""),
    )
    with pytest.raises(ic.IngestError, match="is unavailable"):
        cr.download_asset(REPO, listed, tmp_path)
    assert not (tmp_path / "top.gds").exists()


def test_served_and_inflated_digests(tmp_path):
    data = b"hello hello hello"
    gz = gzip.compress(data)
    plain, zipped = tmp_path / "a.gds", tmp_path / "b.gds.gz"
    plain.write_bytes(data)
    zipped.write_bytes(gz)
    assert cr.served_and_inflated_digests(plain) == (sha256(data), sha256(data))
    assert cr.served_and_inflated_digests(zipped) == (sha256(gz), sha256(data))


def test_matching_assets_orders_by_digest_then_release():
    base = sha256(b"base")
    v1 = asset("v1", "top.gds", None, id=1, published="2026-12-01T00:00:00Z")
    v2 = asset("v2", "top.gds.gz", b"x", id=2, published="2026-12-03T00:00:00Z")
    v3 = asset("v3", "top.gds", b"base", id=3, published="2026-12-02T00:00:00Z")
    other = asset("v4", "other.gds", b"base", id=4, published="2026-12-04T00:00:00Z")

    assert cr.matching_assets([v1, other, v2, v3], "layout/top.gds", {base}) == [
        v3,
        v2,
        v1,
    ]
    assert cr.matching_assets([v1, v2, v3], "layout/top.oas", {base}) == []


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ({"repo": REPO, "ref": "old", "path": "layout/top.gds"}, "layout/top.gds"),
        ({"repo": REPO, "path": "./layout//top.gds"}, "layout/top.gds"),
        (
            {
                "repo": REPO,
                "ref": "old",
                "path": "layout/top.gds",
                "url": "u",
                "sha256": "s",
            },
            "layout/top.gds",
        ),
        ({"repo": REPO, "ref": "old", "path": "."}, None),
        ({"repo": REPO, "ref": "old", "path": "../top.gds"}, None),
        ({"repo": REPO, "ref": "old", "path": 3}, None),
        ({"repo": REPO, "ref": "old", "path": "layout/report.json"}, None),
        ({"repo": "2AMLogic/other", "ref": "old", "path": "layout/top.gds"}, None),
    ],
)
def test_recorded_stream_name(tmp_path, source, expected):
    block = tmp_path / "blocks" / "x"
    (block / "output").mkdir(parents=True)
    (block / "output" / "layout.json").write_text(json.dumps({"source": source}))
    assert cr.recorded_stream_name(block, REPO) == expected
    assert cr.recorded_stream_name(tmp_path / "nowhere", REPO) is None


@_SKIP_NO_NETWORK
def test_live_release_assets_and_download_by_id():
    """`2AMLogic/gf180-efuse-otp`'s rolling `layout-latest` release carries
    one asset; the read-by-id download must re-hash to the listed digest."""
    assets = cr.release_assets("2AMLogic/gf180-efuse-otp")
    assert assets and all(a.digest is None or len(a.digest) == 64 for a in assets)
    assert assets == sorted(assets, key=lambda a: a.published_at, reverse=True)
    overview = next(a for a in assets if a.name == "overview.png")
    with tempfile.TemporaryDirectory() as dest:
        assert (
            sha256(
                cr.download_asset(
                    "2AMLogic/gf180-efuse-otp", overview, Path(dest)
                ).read_bytes()
            )
            == overview.digest
        )
