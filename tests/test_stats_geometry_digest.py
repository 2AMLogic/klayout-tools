"""`klt stats` geometry digest and input provenance.

Lives beside `test_stats.py` rather than inside it: that module is over the
repository's per-file line limit and may not grow. Fixtures are reused from it,
the way `tests/test_sim_stub_delegation.py` reuses `test_sim`'s.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys

import jsonschema
import klayout
import klayout.db as kdb
import pytest

from klayout_tools import build_identity
from klayout_tools.cli import main
from klayout_tools.stats import stats_report
from test_stats import _SCHEMA, _make_layout, _make_multi_top_layout


def test_geometry_digest_equals_layout_geometry_digest(tmp_path):
    """The reported field is exactly the digest the signoff grader recomputes."""
    from klayout_tools._provenance import layout_geometry_digest

    path = tmp_path / "design.gds"
    _make_layout().write(str(path))

    report = stats_report(str(path), geometry_digest=True)

    assert report["geometry_digest"] == layout_geometry_digest(str(path))
    assert report["geometry_digest"].startswith("sha256:")
    assert len(report["geometry_digest"]) == len("sha256:") + 64


def test_geometry_digest_ignores_the_embedded_write_timestamp(tmp_path):
    """Two writes of identical geometry whose GDS timestamp records differ are
    byte-different but share one `geometry_digest` -- the whole point of using
    it rather than a raw-byte hash for a regeneration claim.

    The timestamp is toggled explicitly (`gds2_write_timestamps`) rather than
    by writing twice and hoping the wall clock ticked between them, so the
    byte difference is deterministic and comes from the timestamp alone.
    """
    with_stamp = tmp_path / "with-timestamp.gds"
    without_stamp = tmp_path / "without-timestamp.gds"

    stamped = kdb.SaveLayoutOptions()
    stamped.gds2_write_timestamps = True
    unstamped = kdb.SaveLayoutOptions()
    unstamped.gds2_write_timestamps = False
    _make_layout().write(str(with_stamp), stamped)
    _make_layout().write(str(without_stamp), unstamped)

    # Guard the premise: identical bytes would make the assertion below pass
    # for the wrong reason.
    assert with_stamp.read_bytes() != without_stamp.read_bytes()

    first = stats_report(str(with_stamp), geometry_digest=True)
    second = stats_report(str(without_stamp), geometry_digest=True)
    assert first["geometry_digest"] == second["geometry_digest"]
    assert (
        first["provenance"]["input"]["content_hash"]
        != second["provenance"]["input"]["content_hash"]
    )


@pytest.mark.parametrize("suffix", [".gds", ".oas"])
@pytest.mark.parametrize("flags", [[], ["--geometry-digest"]])
def test_cli_provenance_identifies_stream_and_producer(tmp_path, capsys, suffix, flags):
    path = tmp_path / f"design{suffix}"
    _make_layout().write(str(path))
    assert main(["stats", str(path), "--format", "json", *flags]) == 0
    report = json.loads(capsys.readouterr().out)

    provenance = report["provenance"]
    assert provenance["input"]["role"] == "layout"
    assert provenance["input"]["content_hash"] == (
        "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    )
    build = build_identity.version_report()
    assert provenance["klt_version"] == build["version"]
    assert provenance["klt_git_commit"] == build["git_commit"]
    assert provenance["klt_reinstall_spec"] == build["reinstall_spec"]
    assert provenance["klayout_version"] == klayout.__version__
    assert (report["geometry_digest"] is not None) == bool(flags)
    jsonschema.validate(report, _SCHEMA)


@pytest.mark.skipif(not os.path.lexists("/dev/stdin"), reason="requires /dev/stdin")
@pytest.mark.parametrize("suffix", [".gds", ".oas"])
@pytest.mark.parametrize("flags", [[], ["--geometry-digest"]])
def test_cli_stats_from_pipe(tmp_path, suffix, flags):
    from klayout_tools._provenance import layout_geometry_digest

    path = tmp_path / f"design{suffix}"
    _make_layout().write(str(path))
    stream = path.read_bytes()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "klayout_tools.cli",
            "stats",
            "/dev/stdin",
            "--format",
            "json",
            *flags,
        ],
        input=stream,
        capture_output=True,
        timeout=30,
    )

    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["file"] == "/dev/stdin"
    assert report["total"]["area_um2"] == 2.125
    assert report["provenance"]["input"]["content_hash"] == (
        "sha256:" + hashlib.sha256(stream).hexdigest()
    )
    assert report["geometry_digest"] == (
        layout_geometry_digest(str(path)) if flags else None
    )


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="requires POSIX FIFOs")
def test_cli_stats_from_named_fifo(tmp_path):
    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    fifo = tmp_path / "published.gds"
    os.mkfifo(fifo)
    os.utime(fifo, (1, 1))

    # The writer waits for stats to open the FIFO before delivering the bytes.
    with (
        path.open("rb") as fixture,
        subprocess.Popen(
            ["tee", str(fifo)], stdin=fixture, stdout=subprocess.DEVNULL
        ) as writer,
    ):
        try:
            result = subprocess.run(
                [sys.executable, "-m", "klayout_tools.cli", "stats", str(fifo)],
                capture_output=True,
                text=True,
                timeout=30,
            )
        finally:
            writer.kill()

    assert result.returncode == 0, result.stderr
    assert "area_um2: 2.125" in result.stdout.splitlines()


def test_default_text_stats_with_limited_scratch_space(tmp_path):
    resource = pytest.importorskip("resource")
    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    limit = 128
    assert path.stat().st_size > limit

    result = subprocess.run(
        [sys.executable, "-B", "-m", "klayout_tools.cli", "stats", str(path)],
        preexec_fn=lambda: resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit)),
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "area_um2: 2.125" in result.stdout.splitlines()


def test_stats_rejects_device_before_copying(capsys, monkeypatch):
    def unexpected_copy(*args, **kwargs):
        pytest.fail("stats tried to spool a character device")

    monkeypatch.setattr(shutil, "copyfileobj", unexpected_copy)
    assert main(["stats", os.devnull, "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    error = json.loads(captured.err)["error"]
    assert error["command"] == "stats"
    assert os.devnull in error["message"]
    assert "expected a regular file or FIFO" in error["message"]


def test_v1_schema_accepts_older_reports_and_checks_provenance(tmp_path):
    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    report = stats_report(str(path))
    provenance = report.pop("provenance")
    assert report["schema_version"] == 1
    jsonschema.validate(report, _SCHEMA)

    provenance["input"]["content_hash"] = "0" * 64
    report["provenance"] = provenance
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(report, _SCHEMA)


def test_stats_fails_if_input_disappears_after_decode(tmp_path, capsys, monkeypatch):
    from klayout_tools import stats

    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    load_layout = stats.load_layout

    def load_then_remove(*args):
        layout = load_layout(*args)
        path.unlink()
        return layout

    monkeypatch.setattr(stats, "load_layout", load_then_remove)
    assert main(["stats", str(path), "--format", "json"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err)["error"]["message"] == (
        f"layout changed while it was being read: {path}"
    )


def _publish_wider_box(path):
    """Atomically replace ``path`` with a different layout, the way a layout
    generator publishes its output (write a sibling, then rename over)."""
    layout = kdb.Layout()
    top = layout.create_cell("TOP")
    top.shapes(layout.layer(1, 0)).insert(kdb.Box(0, 0, 3000, 2000))
    sibling = path.with_name("replacement" + path.suffix)
    layout.write(str(sibling))
    sibling.replace(path)


@pytest.mark.parametrize(
    ("reader", "flags"),
    [
        ("build_provenance", []),
        ("build_provenance", ["--geometry-digest"]),
        ("layout_geometry_digest", ["--geometry-digest"]),
    ],
)
def test_stats_hashes_original_layout_during_publish_and_rollback(
    tmp_path, capsys, monkeypatch, reader, flags
):
    from klayout_tools import stats

    original = tmp_path / "original.gds"
    _make_layout().write(str(original))
    published = tmp_path / "published.gds"
    _publish_wider_box(published)
    current = tmp_path / "current.gds"
    current.symlink_to(original)
    incoming = tmp_path / "incoming"
    incoming.symlink_to(published)
    rollback = tmp_path / "rollback"
    rollback.symlink_to(original)
    expected_hash = "sha256:" + hashlib.sha256(original.read_bytes()).hexdigest()
    expected_digest = stats.layout_geometry_digest(str(original)) if flags else None
    read = getattr(stats, reader)

    def read_during_publish(*args, **kwargs):
        incoming.replace(current)
        try:
            return read(*args, **kwargs)
        finally:
            rollback.replace(current)

    monkeypatch.setattr(stats, reader, read_during_publish)
    assert main(["stats", str(current), "--format", "json", *flags]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["file"] == str(current)
    assert report["total"]["area_um2"] == 2.125
    assert report["provenance"]["input"]["content_hash"] == expected_hash
    assert report["geometry_digest"] == expected_digest


@pytest.mark.parametrize("flags", [[], ["--geometry-digest"]])
def test_stats_rejects_input_replaced_after_decode(
    tmp_path, capsys, monkeypatch, flags
):
    """Replacing the file after KLayout decoded it must not yield a report that
    pairs the old file's measurements with the new file's hashes (#8844)."""
    from klayout_tools import stats

    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    load_layout = stats.load_layout

    def load_then_replace(*args):
        layout = load_layout(*args)
        _publish_wider_box(path)
        return layout

    monkeypatch.setattr(stats, "load_layout", load_then_replace)
    assert main(["stats", str(path), "--format", "json", *flags]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "changed" in json.loads(captured.err)["error"]["message"]


def test_stats_rejects_input_replaced_before_geometry_digest(
    tmp_path, capsys, monkeypatch
):
    """The geometry digest reopens the path last; a swap just before it is
    caught as well, not only one between decode and the byte hash."""
    from klayout_tools import stats

    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    digest = stats.layout_geometry_digest

    def replace_then_digest(*args):
        _publish_wider_box(path)
        return digest(*args)

    monkeypatch.setattr(stats, "layout_geometry_digest", replace_then_digest)
    assert main(["stats", str(path), "--format", "json", "--geometry-digest"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "changed" in json.loads(captured.err)["error"]["message"]


def test_geometry_digest_is_format_independent(tmp_path):
    """The same geometry hashes identically as GDS and as OASIS, so a
    regeneration claim survives a generator that writes the other format."""
    gds = tmp_path / "design.gds"
    oas = tmp_path / "design.oas"
    _make_layout().write(str(gds))
    _make_layout().write(str(oas))

    assert gds.read_bytes() != oas.read_bytes()
    assert (
        stats_report(str(gds), geometry_digest=True)["geometry_digest"]
        == stats_report(str(oas), geometry_digest=True)["geometry_digest"]
    )


def test_geometry_digest_changes_when_geometry_changes(tmp_path):
    path = tmp_path / "base.gds"
    _make_layout().write(str(path))
    baseline = stats_report(str(path), geometry_digest=True)["geometry_digest"]

    changed_path = tmp_path / "changed.gds"
    changed = _make_layout()
    changed.cell("TOP").shapes(changed.layer(1, 0)).insert(
        kdb.Box(1500, 1500, 1600, 1600)
    )
    changed.write(str(changed_path))

    assert (
        stats_report(str(changed_path), geometry_digest=True)["geometry_digest"]
        != baseline
    )


def test_geometry_digest_is_whole_stream_not_scoped_by_top(tmp_path):
    """`--top` scopes the area/count figures but not the digest: the signoff
    grader hashes the whole bound stream, so a `--top`-scoped digest would be
    a value that never grades `met`."""
    path = tmp_path / "multi.oas"
    _make_multi_top_layout().write(str(path))

    scoped = stats_report(str(path), top="BLOCK_A", geometry_digest=True)
    other = stats_report(str(path), top="BLOCK_B", geometry_digest=True)

    assert scoped["geometry_digest"] == other["geometry_digest"]


def test_geometry_digest_reported_for_empty_layout(tmp_path):
    path = tmp_path / "empty.gds"
    kdb.Layout().write(str(path))

    report = stats_report(str(path), geometry_digest=True)

    assert report["top_cell"] is None
    assert report["geometry_digest"].startswith("sha256:")


def test_geometry_digest_in_text_output(tmp_path, capsys):
    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    expected = stats_report(str(path), geometry_digest=True)["geometry_digest"]

    assert main(["stats", str(path), "--geometry-digest"]) == 0

    assert f"geometry_digest: {expected}" in capsys.readouterr().out


def test_schema_rejects_a_non_digest_geometry_digest(tmp_path, capsys):
    """The shipped schema pins the field's shape, so a consumer validating
    against it catches a raw hex `canonical_hash` substituted in."""
    path = tmp_path / "design.gds"
    _make_layout().write(str(path))
    assert main(["stats", str(path), "--geometry-digest", "--format", "json"]) == 0
    data = json.loads(capsys.readouterr().out)

    jsonschema.validate(data, _SCHEMA, cls=jsonschema.Draft202012Validator)

    # A bare 64-hex digest (what `klt diff` reports as `canonical_hash`) is
    # not the `sha256:`-prefixed shape this field promises.
    data["geometry_digest"] = "2e572c0e" + "0" * 56
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate(data, _SCHEMA, cls=jsonschema.Draft202012Validator)


def test_geometry_digest_is_null_by_default_and_not_computed(
    tmp_path, capsys, monkeypatch
):
    """Issue #5583: the digest is opt-in; without the flag it is `null` and
    `layout_geometry_digest` is never called."""
    import klayout_tools.stats as stats_mod

    path = tmp_path / "design.gds"
    _make_layout().write(str(path))

    def _boom(_path):
        raise AssertionError("layout_geometry_digest must not run by default")

    monkeypatch.setattr(stats_mod, "layout_geometry_digest", _boom)

    assert stats_report(str(path))["geometry_digest"] is None

    assert main(["stats", str(path), "--format", "json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["geometry_digest"] is None
    jsonschema.validate(payload, _SCHEMA)

    assert main(["stats", str(path)]) == 0
    assert "geometry_digest: -" in capsys.readouterr().out
