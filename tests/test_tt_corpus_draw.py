"""Offline tests for `scripts/tt_corpus_draw.py` (issue #8183, Epic #520).

All network access is a fake transport; the only real index bytes read are
the captured slice in `tests/fixtures/tt_corpus/`.
"""

from __future__ import annotations

import hashlib
import importlib.util
import io
import json
import sys
import tarfile
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[1]
APACHE = "Apache License\nVersion 2.0, January 2004\n"
SEED = "klt-tt-wide-v1"


def _load(name: str):
    spec = importlib.util.spec_from_file_location(
        name, REPO_ROOT / "scripts" / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


fetch = _load("tt_corpus_fetch")
draw_tool = _load("tt_corpus_draw")  # imports tt_corpus_fetch from sys.modules


def _tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, text in files.items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


class FakeTransport:
    def __init__(self, routes: dict[str, bytes]) -> None:
        self.routes = routes
        self.calls: list[str] = []

    def __call__(self, url: str) -> bytes:
        self.calls.append(url)
        if url not in self.routes:
            raise fetch.FetchError(f"{url}: 404")
        return self.routes[url]


def _index(shuttle: str, count: int) -> dict:
    projects = []
    for i in range(count):
        projects.append(
            {
                "macro": f"tt_um_{shuttle}_{i}",
                "title": f"Design {i}",
                "author": f"Author {i}",
                "tiles": "1x1" if i % 2 else "1x2",
                "analog_pins": [5, 0] if i % 7 == 0 else [],
                "repo": f"https://github.com/example/{shuttle}-{i}",
                "commit": f"{i:040x}",
            }
        )
    return {"id": shuttle, "projects": projects}


def _rule_order(index: dict, shuttle: str, count: int, seed: str = SEED) -> list[str]:
    """The documented rule, written out independently of the tool."""
    keys = {
        project["macro"]: hashlib.sha256(
            b"\0".join(
                field.encode()
                for field in (
                    seed,
                    shuttle,
                    project["macro"],
                    project.get("commit", ""),
                )
            )
        ).hexdigest()
        for project in index["projects"]
    }
    return sorted(keys, key=lambda macro: (keys[macro], shuttle, macro))[:count]


def _by_macro(index: dict) -> dict:
    return {project["macro"]: project for project in index["projects"]}


def test_draw_follows_the_documented_rule_and_ignores_index_order():
    index = _index("tt06", 30)
    rows = draw_tool.draw(index, shuttle="tt06", per_shuttle=12)
    order = _rule_order(index, "tt06", 12)
    assert [row["macro"] for row in rows] == order
    assert order != [project["macro"] for project in index["projects"][:12]]
    projects = _by_macro(index)
    assert rows == [
        {
            "shuttle": "tt06",
            "macro": macro,
            "repo": projects[macro]["repo"],
            "commit": projects[macro]["commit"],
            "title": projects[macro]["title"],
            "author": projects[macro]["author"],
            "tiles": projects[macro]["tiles"],
            "analog_pins": projects[macro]["analog_pins"],
        }
        for macro in order
    ]
    shuffled = {**index, "projects": list(reversed(index["projects"]))}
    assert draw_tool.draw(shuffled, shuttle="tt06", per_shuttle=12) == rows
    other = draw_tool.draw(index, shuttle="tt06", per_shuttle=12, seed="other-seed")
    assert [row["macro"] for row in other] != order


@pytest.mark.parametrize("address", [235, 0])
def test_empty_macro_uses_address_and_keeps_attribution(address):
    index = _index("tt06", 2)
    project, named = index["projects"]
    project.update(macro="", address=address, analog_pins=[0, 1, 2, 3, 4, 5])
    named["address"] = 1

    rows = draw_tool.draw(index, shuttle="tt06")
    assert rows == draw_tool.draw(
        {**index, "projects": [named, project]}, shuttle="tt06"
    )
    by_macro = {row["macro"]: row for row in rows}
    assert set(by_macro) == {str(address), named["macro"]}
    for field in ("author", "tiles", "analog_pins", "title"):
        assert by_macro[str(address)][field] == project[field]
        assert by_macro[named["macro"]][field] == named[field]


def test_equal_rank_keys_fall_back_to_shuttle_macro_commit(monkeypatch):
    monkeypatch.setattr(draw_tool, "rank_key", lambda *args: "0" * 64)
    rows = draw_tool.draw(_index("tt06", 5), shuttle="tt06", per_shuttle=3)
    assert [row["macro"] for row in rows] == [f"tt_um_tt06_{i}" for i in range(3)]


def test_draw_keeps_rows_that_cannot_be_measured():
    index = _index("tt06", 6)
    index["projects"][0]["analog_pins"] = [5, 0]
    del index["projects"][1]["commit"]
    index["projects"][2]["repo"] = "https://gitlab.com/example/tt06-2"
    index["projects"][3]["pdk"] = "gf180mcuD"
    rows = draw_tool.draw(index, shuttle="tt06", per_shuttle=10)
    by = {row["macro"]: row for row in rows}
    assert set(by) == {f"tt_um_tt06_{i}" for i in range(6)} - {"tt_um_tt06_3"}
    assert by["tt_um_tt06_0"]["analog_pins"] == [5, 0]
    assert by["tt_um_tt06_1"]["commit"] == ""
    assert by["tt_um_tt06_2"]["repo"] == "https://gitlab.com/example/tt06-2"
    assert by["tt_um_tt06_4"]["analog_pins"] == []


def test_a_shuttle_with_fewer_rows_than_requested():
    rows = draw_tool.draw(_index("tt07", 3), shuttle="tt07", per_shuttle=20)
    assert [row["macro"] for row in rows] == _rule_order(_index("tt07", 3), "tt07", 3)
    assert draw_tool.draw(_index("tt07", 3), shuttle="tt07", per_shuttle=0) == []


def test_draw_refuses_a_shuttle_that_is_not_sky130a():
    with pytest.raises(ValueError, match="is not a sky130A shuttle"):
        draw_tool.draw(_index("ttgf0p2", 3), shuttle="ttgf0p2")


def test_rows_digest_is_the_tab_separated_identities():
    rows = [
        {"shuttle": "tt06", "macro": "a", "commit": "1" * 40},
        {"shuttle": "tt07", "macro": "b", "commit": "2" * 40},
    ]
    text = f"tt06\ta\t{'1' * 40}\ntt07\tb\t{'2' * 40}\n"
    assert draw_tool.rows_digest(rows) == hashlib.sha256(text.encode()).hexdigest()


def _fixture_arguments(
    fixture: Path, digest: str, output: Path, cache: Path
) -> list[str]:
    return [
        "--shuttle",
        "tt06",
        "--index-file",
        f"tt06={fixture}",
        "--index-sha256",
        f"tt06={digest}",
        "--cache-dir",
        str(cache),
        "--output",
        str(output),
    ]


def test_cli_draws_from_a_local_index_offline(tmp_path, capsys):
    fixture = REPO_ROOT / "tests/fixtures/tt_corpus/tt06_index_captured.json"
    output = tmp_path / "sample.json"
    rc = draw_tool.main(
        [
            *_fixture_arguments(
                fixture,
                hashlib.sha256(fixture.read_bytes()).hexdigest(),
                output,
                tmp_path / "cache",
            ),
            "--per-shuttle",
            "3",
        ],
        transport=FakeTransport({}),
    )
    assert rc == 0
    sample = json.loads(output.read_text())
    assert (sample["id"], sample["shuttles"]) == ("sky130-wide", ["tt06"])
    assert sample["source_indexes"] == [
        {
            "shuttle": "tt06",
            "file": str(fixture),
            "sha256": hashlib.sha256(fixture.read_bytes()).hexdigest(),
        }
    ]
    assert sample["draw"]["per_shuttle"] == 3
    assert sample["draw"]["rows_sha256"] == draw_tool.rows_digest(sample["projects"])
    assert [row["macro"] for row in sample["projects"]] == _rule_order(
        json.loads(fixture.read_text()), "tt06", 3
    )
    assert output.read_text() == json.dumps(sample, indent=2) + "\n"
    summary = json.loads(capsys.readouterr().out)
    assert (summary["total"], summary["by_shuttle"]) == (3, {"tt06": 3})
    assert summary["rows_sha256"] == sample["draw"]["rows_sha256"]
    assert not (tmp_path / "cache").exists()  # a local index needs no cache


def test_cli_refuses_a_mismatched_digest_and_bad_arguments(tmp_path, capsys):
    fixture = REPO_ROOT / "tests/fixtures/tt_corpus/tt06_index_captured.json"
    gf180 = tmp_path / "gf180.json"
    gf180.write_text(json.dumps({**json.loads(fixture.read_text()), "id": "ttgf0p2"}))
    sha = hashlib.sha256(fixture.read_bytes()).hexdigest()
    gf_sha = hashlib.sha256(gf180.read_bytes()).hexdigest()
    output = tmp_path / "sample.json"
    common = ["--cache-dir", str(tmp_path / "cache"), "--output", str(output)]
    cases = {
        "is not the pinned": _fixture_arguments(
            fixture, "f" * 64, output, tmp_path / "cache"
        ),
        "--index-sha256 is missing tt07": [
            "--shuttle",
            "tt06",
            "--shuttle",
            "tt07",
            "--index-file",
            f"tt06={fixture}",
            "--index-sha256",
            f"tt06={sha}",
        ],
        "repeats a shuttle": [
            "--shuttle",
            "tt06",
            "--shuttle",
            "tt06",
            "--index-file",
            f"tt06={fixture}",
            "--index-sha256",
            f"tt06={sha}",
        ],
        "is not a sky130A shuttle": [
            "--shuttle",
            "ttgf0p2",
            "--index-file",
            f"ttgf0p2={gf180}",
            "--index-sha256",
            f"ttgf0p2={gf_sha}",
        ],
        "declares id": [
            "--shuttle",
            "ttgf0p2",
            "--index-file",
            f"ttgf0p2={fixture}",
            "--index-sha256",
            f"ttgf0p2={sha}",
        ],
        "must be at least 1": [
            *_fixture_arguments(fixture, sha, output, tmp_path / "cache"),
            "--per-shuttle",
            "0",
        ],
        "--index-commit is required": [
            "--shuttle",
            "tt06",
            "--index-sha256",
            f"tt06={sha}",
        ],
        "expects SHUTTLE=VALUE": [
            "--shuttle",
            "tt06",
            "--index-sha256",
            "tt06",
            "--index-file",
            f"tt06={fixture}",
        ],
    }
    for message, arguments in cases.items():
        rc = draw_tool.main([*arguments, *common], transport=FakeTransport({}))
        assert rc == 2, message
        error = json.loads(capsys.readouterr().out)["error"]
        assert message in error, (message, error)
        assert not output.exists()


def test_cli_fetches_the_pinned_index_once_through_the_cache(tmp_path):
    commit = "c" * 40
    url = draw_tool.RAW_INDEX_URL.format(commit=commit, shuttle="tt06")
    index_bytes = json.dumps(_index("tt06", 4)).encode()
    digest = hashlib.sha256(index_bytes).hexdigest()
    arguments = [
        "--shuttle",
        "tt06",
        "--index-commit",
        commit,
        "--index-sha256",
        f"tt06={digest}",
        "--cache-dir",
        str(tmp_path / "cache"),
        "--output",
        str(tmp_path / "sample.json"),
    ]
    first = FakeTransport({url: index_bytes})
    assert draw_tool.main(arguments, transport=first) == 0
    assert first.calls == [url]
    sample = json.loads((tmp_path / "sample.json").read_text())
    assert sample["source_indexes"] == [
        {
            "shuttle": "tt06",
            "repo": draw_tool.INDEX_REPO,
            "commit": commit,
            "path": "index/tt06.json",
            "sha256": digest,
        }
    ]
    second = FakeTransport({})
    assert draw_tool.main(arguments, transport=second) == 0
    assert second.calls == []


def test_ingest_fetches_each_drawn_archive_once_under_its_shuttle(tmp_path, capsys):
    archive_url = "https://github.com/example/{shuttle}-{i}/archive/{commit}.tar.gz"

    def archive(shuttle: str, i: int) -> str:
        return archive_url.format(shuttle=shuttle, i=i, commit=f"{i:040x}")

    routes = {}
    for shuttle in ("tt06", "tt07"):
        for i in range(2):
            routes[archive(shuttle, i)] = _tar(
                {
                    f"r-{shuttle}-{i}/LICENSE": APACHE,
                    f"r-{shuttle}-{i}/info.yaml": yaml.safe_dump(
                        {
                            "project": {
                                "top_module": f"tt_um_{shuttle}_{i}",
                                "source_files": [],
                            }
                        }
                    ),
                }
            )
    raw_index = {
        shuttle: json.dumps(_index(shuttle, 2)).encode() for shuttle in ("tt06", "tt07")
    }
    commit = "d" * 40
    for shuttle, data in raw_index.items():
        routes[draw_tool.RAW_INDEX_URL.format(commit=commit, shuttle=shuttle)] = data
    del routes[archive("tt07", 1)]  # a pinned archive that returns 404
    transport = FakeTransport(routes)
    output = tmp_path / "sample.json"
    arguments = [
        "--shuttle",
        "tt06",
        "--shuttle",
        "tt07",
        "--index-commit",
        commit,
        *[
            piece
            for shuttle, data in raw_index.items()
            for piece in (
                "--index-sha256",
                f"{shuttle}={hashlib.sha256(data).hexdigest()}",
            )
        ],
        "--cache-dir",
        str(tmp_path / "cache"),
        "--output",
        str(output),
        "--ingest",
    ]
    assert draw_tool.main(arguments, transport=transport) == 0
    sample = json.loads(output.read_text())
    assert [(row["shuttle"], row["macro"]) for row in sample["projects"]] == [
        (shuttle, f"tt_um_{shuttle}_{i}")
        for shuttle in ("tt06", "tt07")
        for i in range(2)
    ]
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert [
        (line["shuttle"], line["included"], line["excluded"]) for line in lines[1:]
    ] == [
        ("tt06", 2, 0),
        ("tt07", 1, 1),
    ]
    assert len(transport.calls) == len(routes) + 1  # every route once, plus the 404
    assert lines[0]["network_requests"] == len(transport.calls)
    assert lines[0]["index_requests"] == 2
    assert [line["network_requests"] for line in lines[1:]] == [2, 2]
    for shuttle in ("tt06", "tt07"):
        for i in range(2):
            manifest = json.loads(
                (
                    tmp_path / f"cache/manifests/{shuttle}/tt_um_{shuttle}_{i}.json"
                ).read_text()
            )
            assert (manifest["shuttle"], manifest["title"]) == (shuttle, f"Design {i}")
            assert manifest["excluded"] == ((shuttle, i) == ("tt07", 1))
            if manifest["excluded"]:
                assert manifest["exclusion_reason"].startswith("source fetch failed")
                assert manifest["license"] == {"spdx": None, "file": None}
            else:
                assert manifest["license"] == {"spdx": "Apache-2.0", "file": "LICENSE"}
    calls_before = len(transport.calls)
    assert draw_tool.main(arguments, transport=transport) == 0
    assert transport.calls[calls_before:] == [archive("tt07", 1)]
    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert lines[0]["network_requests"] == 1
    assert lines[0]["index_requests"] == 0
    assert [line["network_requests"] for line in lines[1:]] == [0, 1]
