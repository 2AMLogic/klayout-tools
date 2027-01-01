"""A refreshed canary stages its source stream only within the limit.

The limit is 5,000,000 bytes as produced (issue #12446). A tree layout at the
limit is copied byte for byte; one byte more is measured and rendered where
it lies, and nothing enters `blocks/` -- nor does a gzip of it. The four
copies already committed above the limit are grandfathered: a refresh keeps
naming such a copy while it is byte-identical to upstream and never replaces
it. The 25 MiB Pages limit still decides whether a named copy is served.
"""

import filecmp
import gzip
import shutil

import klayout.db as db
import pytest

from ingest_canary_helpers import cr, ic

LIMIT = cr.MAX_STAGED_LAYOUT_BYTES
PAGES = cr.MAX_PAGES_ASSET_BYTES


def _padded_stream(path, padding_size):
    """A one-box GDS at `path`, zero-padded to `padding_size` bytes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    layout = db.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(34, 0)).insert(db.Box(0, 0, 2000, 1000))
    layout.write(str(path))
    if padding_size is not None:
        with path.open("ab") as handle:
            handle.truncate(padding_size)
    return path


def _gzipped(stream, name):
    """`stream` replaced by a gzip of its bytes, as `name` beside it."""
    data = gzip.compress(stream.read_bytes())
    stream.unlink()
    path = stream.with_name(name)
    path.write_bytes(data)
    return path


def _params(slug, block, repo="fixture/gf180-boundary"):
    return dict(repo=repo, ref="a" * 40, slug=slug, block_dir=block, pdk="gf180mcu")


@pytest.mark.parametrize(
    ("padding_size", "staged"),
    [(None, True), (LIMIT, True), (LIMIT + 1, False)],
    ids=["small", "exact-limit", "first-oversized-byte"],
)
def test_refresh_stages_only_within_the_limit(
    tmp_path, monkeypatch, capsys, padding_size, staged
):
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    source = tmp_path / "source"
    stream = _padded_stream(source / "layout" / "top.gds", padding_size)
    block = tmp_path / "block"
    params = _params("gf180-boundary", block)

    preview = ic.build_layout_json(source, dry_run=True, **params)
    assert preview["downloadable"] is staged
    assert ("layout_file" in preview) is staged
    assert not block.exists()

    for _ in range(2):
        record = ic.build_layout_json(source, **params)
        assert record["downloadable"] is staged
        assert ("layout_file" in record) is staged
        assert (
            record["source"]
            == preview["source"]
            == {
                "repo": params["repo"],
                "ref": params["ref"],
                "path": "layout/top.gds",
            }
        )
        assert record["status"] == preview["status"] == "ok"
        assert record["layer_count"] == record["cell_count"] == 1
        assert record["instance_count"] == 0
        output = block / "output"
        assert (output / "top.gds").exists() is staged
        if staged:
            assert record["layout_file"] == "top.gds"
            assert filecmp.cmp(output / "top.gds", stream, shallow=False)
        else:
            assert not list(output.glob("*.gds*"))
            assert "over the 5,000,000-byte staging limit" in capsys.readouterr().err
        assert (
            (output / record["renders"]["overview"])
            .read_bytes()
            .startswith(b"\x89PNG\r\n\x1a\n")
        )


@pytest.mark.parametrize(
    ("size", "downloadable"),
    [(LIMIT + 1, True), (PAGES, True), (PAGES + 1, False)],
    ids=["gf180-efuse-otp-shape", "pages-exact-limit", "asap7-riscv-core-shape"],
)
def test_committed_oversized_copy_stays_named_and_identical(
    tmp_path, monkeypatch, capsys, size, downloadable
):
    """The copy already under `output/` is named while it is byte-identical
    to upstream (served only under the Pages limit), and when upstream moves
    on it is neither replaced nor named -- the card then measures the new
    bytes in place."""
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    source = tmp_path / "source"
    stream = _padded_stream(source / "layout" / "top.gds", size)
    block = tmp_path / "block"
    committed = block / "output" / "top.gds"
    committed.parent.mkdir(parents=True)
    shutil.copyfile(stream, committed)
    before = committed.read_bytes()
    params = _params("gf180-boundary", block)

    record = ic.build_layout_json(source, **params)
    assert record["layout_file"] == "top.gds"
    assert record["downloadable"] is downloadable
    assert committed.read_bytes() == before
    assert "staging limit" not in capsys.readouterr().err

    newer = _padded_stream(stream, size + 1)
    record = ic.build_layout_json(source, **params)
    assert "layout_file" not in record
    assert record["downloadable"] is False
    assert record["source"]["path"] == "layout/top.gds"
    assert record["status"] == "ok"
    assert record["layer_count"] == 1
    assert committed.read_bytes() == before
    assert newer.stat().st_size == size + 1
    assert "over the 5,000,000-byte staging limit" in capsys.readouterr().err


def test_committed_oversized_copy_survives_an_upstream_that_fits(
    tmp_path, monkeypatch, capsys
):
    """asap7-ucie-phy's 5,309,268-byte copy against a small upstream file of
    the same name: the copy is not written over, and the card measures the
    upstream file without naming the copy."""
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    source = tmp_path / "source"
    _padded_stream(source / "layout" / "top.gds", None)
    block = tmp_path / "block"
    committed = _padded_stream(block / "output" / "top.gds", 5_309_268)
    before = committed.read_bytes()

    for dry_run in (True, False):
        record = ic.build_layout_json(
            source, dry_run=dry_run, **_params("gf180-boundary", block)
        )
        assert "layout_file" not in record
        assert record["downloadable"] is False
        assert record["status"] == "ok"
        assert record["layer_count"] == 1
        assert committed.read_bytes() == before
        assert "differs from the 5,309,268-byte committed copy" in (
            capsys.readouterr().err
        )


@pytest.mark.parametrize("name", ["top.gds.gz", "top.gds"])
@pytest.mark.parametrize("held", [False, True], ids=["new", "over-an-older-copy"])
@pytest.mark.parametrize(
    ("produced", "staged"), [(LIMIT, True), (LIMIT + 1, False), (LIMIT * 2, False)]
)
def test_a_gzipped_stream_is_measured_as_produced(
    tmp_path, monkeypatch, capsys, name, held, produced, staged
):
    """A gzip far under the limit, whatever its filename, is staged only
    when the layout inside is within it. A copy of an earlier revision is
    replaced or left alone accordingly."""
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    source = tmp_path / "source"
    stream = _gzipped(_padded_stream(source / "layout" / "top.gds", produced), name)
    assert stream.stat().st_size < LIMIT // 100
    block = tmp_path / "block"
    copy = block / "output" / name
    if held:
        copy.parent.mkdir(parents=True)
        copy.write_bytes(b"older copy")

    for dry_run in (True, False, False):
        record = ic.build_layout_json(
            source, dry_run=dry_run, **_params("gf180-boundary", block)
        )
        assert record["status"] == "ok"
        assert record["layer_count"] == 1
        assert record["source"]["path"] == f"layout/{name}"
        assert record["downloadable"] is staged
        assert record.get("layout_file") == (name if staged else None)
        if staged and not dry_run:
            assert filecmp.cmp(copy, stream, shallow=False)
        elif held:
            assert copy.read_bytes() == b"older copy"
        else:
            assert not copy.exists()
        refused = "of gzip, inflating to over the 5,000,000-byte staging limit"
        assert (refused in capsys.readouterr().err) is not staged


def test_a_damaged_gzip_is_not_staged(tmp_path, monkeypatch, capsys):
    """Its produced size is unknown, so nothing shows it is within the limit.
    A damaged copy from before does not block the repaired stream."""
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    source = tmp_path / "source"
    stream = _gzipped(_padded_stream(source / "layout" / "top.gds", None), "top.gds.gz")
    whole = stream.read_bytes()
    stream.write_bytes(whole[:-12])
    block = tmp_path / "block"

    record = ic.build_layout_json(source, **_params("gf180-boundary", block))
    assert "layout_file" not in record
    assert record["downloadable"] is False
    assert not list(block.glob("output/*.gds*"))
    assert "does not inflate" in capsys.readouterr().err

    copy = block / "output" / "top.gds.gz"
    copy.parent.mkdir(parents=True, exist_ok=True)
    copy.write_bytes(whole[:-12])
    stream.write_bytes(whole)
    record = ic.build_layout_json(source, **_params("gf180-boundary", block))
    assert record["layout_file"] == "top.gds.gz"
    assert copy.read_bytes() == whole


def test_a_layout_measured_in_place_counts_as_with_layout(tmp_path, monkeypatch):
    monkeypatch.setattr(ic, "repo_description", lambda repo: None)
    monkeypatch.setattr(ic, "assert_public_repo", lambda repo: None)
    source, blocks = tmp_path / "source", tmp_path / "blocks"
    _padded_stream(source / "layout" / "top.gds", LIMIT + 1)
    monkeypatch.setattr(ic, "clone_repo", lambda repo, cache, ref: (source, "a" * 40))

    assert "layout_file" not in ic.ingest("fixture/gf180-boundary", blocks_dir=blocks)
    assert ic.layout_counts(blocks, [{"slug": "gf180-boundary"}]) == (1, 0)
