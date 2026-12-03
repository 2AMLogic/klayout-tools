"""A refreshed canary keeps its source stream at every Pages download size."""

import filecmp

import klayout.db as db
import pytest

from ingest_canary_helpers import ic


@pytest.mark.parametrize(
    ("padding_size", "downloadable"),
    [(None, True), (25 * 1024**2, True), (25 * 1024**2 + 1, False)],
    ids=["small", "exact-limit", "first-oversized-byte"],
)
def test_refresh_respects_pages_limit(
    tmp_path, monkeypatch, padding_size, downloadable
):
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    source = tmp_path / "source"
    stream = source / "layout" / "top.gds"
    stream.parent.mkdir(parents=True)
    layout = db.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(34, 0)).insert(db.Box(0, 0, 2000, 1000))
    layout.write(str(stream))
    if padding_size is not None:
        with stream.open("ab") as handle:
            handle.truncate(padding_size)

    block = tmp_path / "block"
    repo = "fixture/gf180-boundary"
    ref = "a" * 40
    params = dict(
        repo=repo, ref=ref, slug="gf180-boundary", block_dir=block, pdk="gf180mcu"
    )
    preview = ic.build_layout_json(source, dry_run=True, **params)
    assert preview["downloadable"] is downloadable
    assert not block.exists()

    for _ in range(2):
        record = ic.build_layout_json(source, **params)
        assert record["downloadable"] is downloadable
        assert (
            record["source"]
            == preview["source"]
            == {"repo": repo, "ref": ref, "path": "layout/top.gds"}
        )
        assert record["status"] == preview["status"] == "ok"
        assert record["layer_count"] == record["cell_count"] == 1
        assert record["instance_count"] == 0
        assert record["layout_file"] == stream.name
        output = block / "output"
        assert filecmp.cmp(output / record["layout_file"], stream, shallow=False)
        assert (
            (output / record["renders"]["overview"])
            .read_bytes()
            .startswith(b"\x89PNG\r\n\x1a\n")
        )
