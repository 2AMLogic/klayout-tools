"""`klt extract --spef` reports the SPEF as a `{path, scope}` envelope (issue #9586).

Before `schema_version` 5 the top-level `spef_path` was a plain absolute host
path, so a committed `--spef` report carried its producing checkout. It is now
the same envelope `file` is (`env_provenance.repo_relative_path`, against the
repo root of the input layout), with a `spef_content_hash` beside it binding
the report to the SPEF's bytes instead of its location. `netlist_path` and
`abstracted_cells[].lef_path` stay plain strings (out of scope here).

The `tmp_path` seeding in `tests/test_extract.py` is module-local, so every
test below builds its own `.git`-marked repo explicitly and the repo / external
split is under test control.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_extract as te
from klayout_tools._report_verify import strip_path_only_keys
from klayout_tools.cli import main
from klayout_tools.cli.extract_text import _print_text
from klayout_tools.env_provenance import lint_envelope_files
from klayout_tools.extract import (
    SCHEMA_VERSION,
    check_extract_report,
    rerun_extract_report,
    run_extract,
)


def _repo(root: Path) -> Path:
    """A `.git`-marked directory `find_repo_root` recognises as a repo root."""
    (root / ".git").mkdir(parents=True)
    return root


def _layout(root: Path, rel: str = "layout/digital/block.gds") -> str:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    return te._write_gds_without_timestamps(te._make_inverter_layout(), path)


def _extract(root: Path, spef: Path | None, **extra) -> dict:
    """One `run_extract` of the inverter in `root`, SPEF written to `spef`."""
    gds = _layout(root)
    # `--no-netlist` contradicts `-o`: there is no netlist to place.
    netlist = None if extra.get("no_netlist") else root / "layout/digital/block.spice"
    return run_extract(
        gds,
        "sky130",
        output=None if netlist is None else str(netlist),
        parasitics=True,
        spef_output=None if spef is None else str(spef),
        **extra,
    )


def _sha256(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def test_schema_version_is_5():
    assert SCHEMA_VERSION == 5


def test_spef_inside_the_repo_is_a_repo_scoped_envelope(tmp_path):
    root = _repo(tmp_path / "checkout")
    spef = root / "layout" / "digital" / "block.spef"

    report = _extract(root, spef)

    assert report["schema_version"] == 5
    assert report["spef_path"] == {
        "path": "layout/digital/block.spef",
        "scope": "repo",
    }
    assert report["file"] == {"path": "layout/digital/block.gds", "scope": "repo"}
    assert str(tmp_path) not in json.dumps(report["spef_path"])


def test_spef_content_hash_is_the_sha256_of_the_written_file(tmp_path):
    root = _repo(tmp_path / "checkout")
    spef = root / "layout" / "digital" / "block.spef"

    report = _extract(root, spef)

    assert spef.is_file()
    assert report["spef_content_hash"] == _sha256(spef)
    assert report["spef_content_hash"].startswith("sha256:")


def test_spef_outside_the_repo_is_external_and_still_hashed(tmp_path):
    root = _repo(tmp_path / "checkout")
    outside = tmp_path / "elsewhere"
    spef = outside / "block.spef"

    report = _extract(root, spef)

    assert report["spef_path"] == {"path": None, "scope": "external"}
    assert str(outside) not in json.dumps(report["spef_path"])
    # The hash is the caller's only machine-readable handle on an external
    # SPEF: it is reported whatever the scope.
    assert report["spef_content_hash"] == _sha256(spef)


def test_spef_omitted_reports_null_for_both_fields(tmp_path):
    root = _repo(tmp_path / "checkout")

    report = _extract(root, None)

    assert report["spef_path"] is None  # not {"path": null, "scope": "absent"}
    assert report["spef_content_hash"] is None
    assert not list(root.rglob("*.spef"))


def test_no_netlist_with_spef_keeps_the_envelope_and_hash(tmp_path):
    root = _repo(tmp_path / "checkout")
    spef = root / "layout" / "digital" / "nn.spef"

    report = _extract(root, spef, no_netlist=True)

    assert report["netlist_path"] is None
    assert report["spef_path"] == {"path": "layout/digital/nn.spef", "scope": "repo"}
    assert report["spef_content_hash"] == _sha256(spef)


def test_slim_report_keeps_the_envelope_and_hash(tmp_path):
    root = _repo(tmp_path / "checkout")
    spef = root / "layout" / "digital" / "slim.spef"

    report = _extract(root, spef, report_parasitics="slim")

    assert report["parasitics"]["report_shape"] == "slim"
    assert report["spef_path"] == {"path": "layout/digital/slim.spef", "scope": "repo"}
    assert report["spef_content_hash"] == _sha256(spef)


def test_spef_through_a_symlinked_directory_is_external(tmp_path):
    """The #9454 rule: an output reached through a symlink that leaves the
    repo is judged on where it really lives, never on its in-repo spelling."""
    root = _repo(tmp_path / "checkout")
    real = tmp_path / "real-outputs"
    real.mkdir()
    link = root / "linked"
    try:
        link.symlink_to(real, target_is_directory=True)
    except OSError:  # pragma: no cover - platform without symlinks
        pytest.skip("symlinks unavailable")

    report = _extract(root, link / "block.spef")

    assert (real / "block.spef").is_file()
    assert report["spef_path"] == {"path": None, "scope": "external"}
    assert report["spef_content_hash"] == _sha256(real / "block.spef")


@pytest.mark.skipif(shutil.which("git") is None, reason="needs the git binary")
def test_spef_in_a_git_ignored_directory_is_external(tmp_path):
    """The #9460 rule: a path the repository excludes cannot be cited by a
    committed report, so it reports `external` like any other output."""
    root = tmp_path / "checkout"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / ".gitignore").write_text("scratch/\n")

    ignored = _extract(root, root / "scratch" / "block.spef")
    kept = _extract(root, root / "outputs" / "block.spef")

    assert ignored["spef_path"] == {"path": None, "scope": "external"}
    assert kept["spef_path"] == {"path": "outputs/block.spef", "scope": "repo"}


def test_two_checkouts_agree_on_the_envelope_and_the_hash(tmp_path):
    """The point of the retype: the same request in two clones of one repo
    yields the same SPEF citation, so a committed report is portable."""
    reports = []
    for name in ("clone_a", "nested/clone_b"):
        root = _repo(tmp_path / name)
        reports.append(_extract(root, root / "layout" / "digital" / "block.spef"))
    report_a, report_b = reports

    assert report_a["spef_path"] == report_b["spef_path"]
    assert report_a["spef_content_hash"] == report_b["spef_content_hash"]
    assert (
        report_a["spef_content_hash"] is not None
    )  # equal-because-both-null would prove nothing


def test_path_only_registry_strips_spef_path_but_keeps_the_hash(tmp_path):
    """`spef_path` stays path-only (its value legitimately differs with the
    caller's layout of outputs); `spef_content_hash` is a result and is
    compared."""
    root_a, root_b = _repo(tmp_path / "a"), _repo(tmp_path / "b")
    report_a = _extract(root_a, root_a / "layout" / "digital" / "one.spef")
    report_b = _extract(root_b, root_b / "layout" / "digital" / "two.spef")

    assert report_a["spef_path"] != report_b["spef_path"]
    stripped_a = strip_path_only_keys(report_a, "extract")
    stripped_b = strip_path_only_keys(report_b, "extract")
    assert "spef_path" not in stripped_a
    assert stripped_a["spef_content_hash"] == report_a["spef_content_hash"]
    assert stripped_a == stripped_b

    # A SPEF whose bytes differ is a real difference, not a path one.
    stripped_b["spef_content_hash"] = "sha256:" + "0" * 64
    assert stripped_a != stripped_b


def _write_request(directory: Path, **fields) -> Path:
    request = directory / "spef_request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.extract.request/1",
                "file": "block.gds",
                "deck": "sky130",
                "parasitics": True,
                **fields,
            }
        )
    )
    return request


def test_request_form_relative_spef_reports_a_repo_relative_envelope(
    tmp_path, capsys, monkeypatch
):
    """The issue's own reproduction: a request inside a repo whose `spef` is
    relative to the request, run from the request's directory."""
    root = _repo(tmp_path / "worktree")
    _layout(root)
    directory = root / "layout" / "digital"
    request = _write_request(directory, spef="block.spef")
    monkeypatch.chdir(directory)

    assert main(["extract", request.name, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)

    assert report["spef_path"] == {"path": "layout/digital/block.spef", "scope": "repo"}
    assert report["spef_content_hash"] == _sha256(directory / "block.spef")


def test_report_passes_lint_envelope_for_the_spef_field(tmp_path, capsys, monkeypatch):
    """`klt env-provenance lint-envelope` no longer flags `spef_path`.

    With `--no-netlist` the whole report is clean. Without it, the one
    remaining finding is the sibling `netlist_path` -- a plain output string
    this issue deliberately leaves alone -- so the default run is pinned to
    flag *only* that field: a regression on `spef_path` would add a second.
    """
    root = _repo(tmp_path / "worktree")
    _layout(root)
    directory = root / "layout" / "digital"
    monkeypatch.chdir(directory)

    reports = {}
    for label, extra in (("no_netlist", {"no_netlist": True}), ("default", {})):
        request = _write_request(directory, spef=f"{label}.spef", **extra)
        assert main(["extract", request.name, "--format", "json"]) == 0
        path = tmp_path / f"{label}.json"
        path.write_text(capsys.readouterr().out)
        reports[label] = lint_envelope_files([str(path)])

    assert reports["no_netlist"]["status"] == "clean"
    assert reports["no_netlist"]["finding_count"] == 0
    flagged = {
        finding["field"]
        for entry in reports["default"]["files"]
        for finding in entry["findings"]
    }
    assert flagged == {"netlist_path"}


def test_text_format_renders_the_envelope_without_the_absolute_path(
    tmp_path, capsys, monkeypatch
):
    root = _repo(tmp_path / "worktree")
    _layout(root)
    directory = root / "layout" / "digital"
    monkeypatch.chdir(directory)

    request = _write_request(directory, spef="block.spef")
    assert main(["extract", request.name]) == 0
    text = capsys.readouterr().out
    assert "spef_path: layout/digital/block.spef" in text.splitlines()

    outside = tmp_path / "elsewhere" / "block.spef"
    request = _write_request(directory, spef=str(outside))
    assert main(["extract", request.name]) == 0
    text = capsys.readouterr().out
    assert "spef_path: <outside repo>" in text.splitlines()
    assert str(outside) not in text


def _rendered_lines(report: dict, capsys) -> list[str]:
    _print_text(report)
    return capsys.readouterr().out.splitlines()


def _text_report(**overrides) -> dict:
    """The keys `_print_text` reads unconditionally (see test_extract_text.py)."""
    report = {
        "file": {"path": "blocks/inv/inv.gds", "scope": "repo"},
        "deck": "sky130",
        "top": "TOP",
        "dbu_um": 0.001,
        "status": "ok",
        "netlist_path": "blocks/inv/inv.spice",
        "netlist_sha256": "a" * 64,
        "netlist_normalized_sha256": "b" * 64,
        "device_count": 2,
        "net_count": 4,
        "pin_count": 3,
        "pdk": None,
        "device_counts": {},
        "warnings": [],
    }
    report.update(overrides)
    return report


@pytest.mark.parametrize(
    ("spef_path", "expected"),
    [
        (
            {"path": "blocks/inv/inv.spef", "scope": "repo"},
            "spef_path: blocks/inv/inv.spef",
        ),
        ({"path": None, "scope": "external"}, "spef_path: <outside repo>"),
        # A report committed at `schema_version` 4 carries the plain absolute
        # string; the renderer must still print it, never a traceback.
        ("/old/checkout/inv.spef", "spef_path: /old/checkout/inv.spef"),
    ],
    ids=["repo", "external", "schema-4-plain-string"],
)
def test_renderer_prints_either_spef_path_shape(capsys, spef_path, expected):
    """`render_path_field` handles the envelope and the legacy string alike."""
    lines = _rendered_lines(_text_report(spef_path=spef_path), capsys)

    assert expected in lines


def test_renderer_is_silent_when_spef_was_omitted(capsys):
    lines = _rendered_lines(_text_report(spef_path=None), capsys)

    assert not any(line.startswith("spef_path:") for line in lines)


def test_check_passes_on_a_schema_5_report_from_another_checkout(tmp_path):
    """`--check` re-hashes the input layout and the deck only; a schema-5
    `--spef` report written in one checkout verifies from a copy of it."""
    root = _repo(tmp_path / "checkout")
    directory = root / "layout" / "digital"
    report = _extract(root, directory / "block.spef")
    report_path = directory / "report.json"
    report_path.write_text(json.dumps(report))

    clone = tmp_path / "clone"
    shutil.copytree(root, clone)

    verdict = check_extract_report(str(clone / "layout" / "digital" / "report.json"))

    assert verdict["status"] == "match"


def test_rerun_passes_on_a_schema_5_report_without_spef_from_another_checkout(
    tmp_path,
):
    """Without `--spef` the new fields are `null` on both sides, so a rerun
    from another checkout still matches. (`--rerun` has never replayed
    `--parasitics`/`--spef`; a report written with them drifts there, before
    and after this change -- see `rerun_extract_report`'s docstring.)"""
    root = _repo(tmp_path / "checkout")
    directory = root / "layout" / "digital"
    gds = _layout(root)
    report = run_extract(gds, "sky130", output=str(directory / "block.spice"))
    assert report["spef_path"] is None
    assert report["spef_content_hash"] is None
    (directory / "report.json").write_text(json.dumps(report))

    clone = tmp_path / "clone"
    shutil.copytree(root, clone)

    verdict = rerun_extract_report(str(clone / "layout" / "digital" / "report.json"))

    assert verdict["status"] == "match", verdict.get("drift")
