"""Default ``pin_order_sources`` path tokenisation in ``run_lvs`` (issue
#5812): a pin-order file under the resolved PDK root is recorded as
``$PDK_ROOT/<rel>`` even without ``portable_paths``, while caller-supplied
files outside the PDK root stay absolute. Lives apart from ``test_lvs.py``
to respect the file-size ratchet, like ``test_lvs_repeated_label.py``.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

import test_lvs as base
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, check_lvs_report, rerun_lvs_report, run_lvs

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_run_lvs_portable_paths_default_tokenises_pdk_rooted_pin_order_sources(
    tmp_path,
):
    """Issue #5812 (narrow exception to #3798's byte-identical default):
    without `portable_paths`, a pin-order file under the PDK root is recorded
    as `$PDK_ROOT/<rel>` -- no absolute home path leaks -- and an explicit
    `portable_paths: false` is identical."""
    from klayout_tools.env_provenance import find_absolute_path_fields

    request, _ = base._portable_macro_request(tmp_path)
    explicit_false, _ = base._portable_macro_request(tmp_path, portable_paths=False)
    report = run_lvs(request)
    sources = report["provenance"]["pin_order_sources"]
    assert [entry["path"] for entry in sources] == [
        "$PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/spice/sky130_fd_sc_hd.spice",
        "$PDK_ROOT/sky130A/libs.ref/sky130_sram_macros/spice/"
        "sky130_sram_1kbyte_1rw1r_32x256_8.spice",
        "$PDK_ROOT/sky130A/libs.ref/sky130_sram_macros/spice/"
        "sky130_sram_2kbyte_1rw1r_32x512_8.spice",
    ]
    assert not [
        hit
        for hit in find_absolute_path_fields(report)
        if "pin_order_sources" in str(hit)
    ]
    assert run_lvs(explicit_false)["provenance"]["pin_order_sources"] == sources


def test_run_lvs_default_keeps_non_pdk_pin_order_files_absolute(tmp_path):
    """Issue #5812: only PDK-rooted sources are tokenised. A caller-supplied
    `reference.pin_order_files` entry outside the PDK root stays absolute by
    default, including a sibling dir whose name merely prefix-matches the PDK
    root."""
    root = base._make_fake_macro_pdk(tmp_path)
    lookalike = tmp_path / "pdk_install_extra"
    lookalike.mkdir()
    macro_path = base._write(lookalike / "macro.spice", base._SRAM_MACRO_SPICE)
    request = base._macro_request(
        tmp_path,
        {
            "library": "sky130_fd_sc_hd",
            "pdk": "sky130A",
            "pdk_root": root,
            "pin_order_files": [macro_path],
        },
    )
    sources = run_lvs(request)["provenance"]["pin_order_sources"]
    assert sources[0]["path"].startswith("$PDK_ROOT/")
    assert sources[-1]["library"] is None
    assert os.path.isabs(sources[-1]["path"])
    assert os.path.basename(sources[-1]["path"]) == "macro.spice"


def test_pin_order_tokenisation_preserves_existing_tokens_and_relative_paths(
    tmp_path, monkeypatch
):
    from klayout_tools.lvs_netgen_sources import portable_pin_order_sources

    monkeypatch.chdir(tmp_path)
    sources = [
        {"path": "$PDK_ROOT/lib.spice", "cells": 2},
        {"path": "relative/lib.spice", "cells": 1},
        {"path": {"path": "lib.spice", "scope": "repo"}, "cells": 3},
    ]
    assert portable_pin_order_sources(sources, str(tmp_path), str(tmp_path)) == sources


@pytest.mark.parametrize("source", ["libraries", "repo", "pdk", "repo-only"])
def test_portable_gate_level_report_replays_from_relocated_checkout(
    tmp_path, monkeypatch, capsys, source
):
    repo = tmp_path / "producer"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    if source == "libraries":
        raw, _ = base._portable_macro_request(repo)
    else:
        raw = base._gate_level_replay_request(repo, with_library=source != "repo-only")
    request = json.loads(raw)
    reference = request["reference"]
    if source == "pdk":
        # Leave variant selection to the producer environment and move the
        # explicit file under the installation so it gets a PDK token too.
        monkeypatch.setenv("PDK", reference.pop("pdk"))
        target = Path(reference["pdk_root"]) / "custom.spice"
        Path(reference["pin_order_files"][0]).rename(target)
        reference["pin_order_files"] = [str(target)]
    request["portable_paths"] = True
    original = run_lvs(json.dumps(request))
    assert original["status"] == "match"
    evidence = repo / "evidence"
    evidence.mkdir()
    report = Path(base._commit_report(evidence, original))
    saved = report.read_bytes()
    checkout = tmp_path / "verifier"
    monkeypatch.chdir(tmp_path)
    repo.rename(checkout)
    report = checkout / report.relative_to(repo)
    monkeypatch.setenv("PDK_ROOT", str(checkout / "pdk_install"))
    monkeypatch.setenv("PDK", "different-variant")
    args = ["lvs", "--check", str(report), "--rerun", "--format", "json"]
    assert main(args) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "match" and replay["drift"] == []
    assert replay["fresh"]["reference_conversion"] == original["reference_conversion"]
    assert report.read_bytes() == saved

    if source == "libraries":
        library = next((checkout / "pdk_install").rglob("sky130_fd_sc_hd.spice"))
        with library.open("a") as handle:
            handle.write("\n.subckt changed A B\n.ends changed\n")
        assert main(args) == 3
        drift = json.loads(capsys.readouterr().out)["drift"]
        assert any("pin_order_sources" in item["field"] for item in drift)


def test_portable_replay_identifies_unlocatable_explicit_pin_order_file(
    tmp_path, monkeypatch
):
    repo = tmp_path / "project"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.chdir(repo)
    request = json.loads(base._gate_level_replay_request(repo, with_library=False))
    source = Path(request["reference"]["pin_order_files"][0])
    external = tmp_path / source.name
    source.rename(external)
    request["reference"]["pin_order_files"] = [str(external)]
    request["portable_paths"] = True
    report = run_lvs(json.dumps(request))
    with pytest.raises(
        LvsError, match=r"reference_conversion\.pin_order_files\[0\].*external"
    ):
        rerun_lvs_report(base._commit_report(repo, report))


def test_pdk_rooted_library_include_is_pinned_under_the_portable_token(
    tmp_path, capsys
):
    """Issue #8306: a file a PDK-rooted library includes is hashed and recorded
    as ``$PDK_ROOT/<rel>`` like the library itself, so no host path leaks and
    ``--check`` still names it when it is edited or deleted."""
    (tmp_path / ".git").mkdir()
    root = base._make_fake_macro_pdk(tmp_path)
    spice_dir = Path(root) / "sky130A" / "libs.ref" / "sky130_fd_sc_hd" / "spice"
    extra = spice_dir / "extra.spice"
    extra.write_text("* extra models\n", encoding="utf-8")
    library = spice_dir / "sky130_fd_sc_hd.spice"
    library.write_text(
        library.read_text(encoding="utf-8") + "\n.include extra.spice\n",
        encoding="utf-8",
    )
    report = run_lvs(
        base._macro_request(
            tmp_path,
            {
                "library": ["sky130_fd_sc_hd", "sky130_sram_macros"],
                "pdk": "sky130A",
                "pdk_root": root,
            },
        )
    )
    (entry,) = [
        e
        for e in report["provenance"]["pin_order_sources"]
        if e["library"] == "sky130_fd_sc_hd"
    ]
    token = "$PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/spice/extra.spice"
    assert [i["path"] for i in entry["includes"]] == [token]
    assert all(i["sha256"] for i in entry["includes"])
    saved = tmp_path / "saved.json"
    saved.write_text(json.dumps(report), encoding="utf-8")
    args = ["lvs", "--check", str(saved), "--format", "json"]

    def failing() -> list[str]:
        checks = json.loads(capsys.readouterr().out)["checks"]
        return [c["file"] for c in checks if not c["match"]]

    assert main(args) == 0
    capsys.readouterr()
    extra.write_text("* edited\n", encoding="utf-8")
    assert main(args) == 3 and failing() == [token]
    extra.unlink()
    assert main(args) == 4 and failing() == [token]
    extra.write_text("* extra models\n", encoding="utf-8")
    assert main(args) == 0


# --------------------------------------------------------------------------- #
# Issue #9778: the default report spells a pin-order file by scope
# --------------------------------------------------------------------------- #


def _git_repo(path: Path) -> Path:
    subprocess.run(["git", "init", "-q", str(path)], check=True)
    return path


def _pin_order_spellings(report: dict) -> tuple[list, list]:
    """``(reference_conversion.pin_order_files, pin_order_sources[].path)``."""
    return (
        report["reference_conversion"]["pin_order_files"],
        [entry["path"] for entry in report["provenance"]["pin_order_sources"]],
    )


def test_default_report_records_a_repo_local_pin_order_file_repo_relative(
    tmp_path, monkeypatch
):
    """The repo-only case, no PDK: both fields carry the file as the committable
    ``{path, scope}`` envelope, never the producing checkout's absolute path."""
    repo = _git_repo(tmp_path / "project")
    monkeypatch.chdir(repo)
    report = run_lvs(base._gate_level_replay_request(repo, with_library=False))
    assert report["status"] == "match"
    envelope = {"path": "all_cells.spice", "scope": "repo"}
    assert _pin_order_spellings(report) == ([envelope], [envelope])
    assert str(repo) not in json.dumps(report["provenance"]["pin_order_sources"])
    base._assert_lvs_report_conforms(report)


@pytest.mark.parametrize("placement", ["repo", "pdk", "outside"])
def test_default_report_spells_each_pin_order_file_by_scope(
    tmp_path, monkeypatch, placement
):
    """A file under the resolved PDK root is a ``$PDK_ROOT`` token even though
    this PDK sits inside the checkout; one inside the checkout is repo-relative;
    one in neither scope keeps the absolute path it was read from. The library
    resolved from the PDK is a token whatever the file beside it is."""
    repo = _git_repo(tmp_path / "project")
    monkeypatch.chdir(repo)
    request = json.loads(base._gate_level_replay_request(repo, with_library=True))
    reference = request["reference"]
    macro = Path(reference["pin_order_files"][0])
    expected: object = {"path": "macro.spice", "scope": "repo"}
    if placement != "repo":
        target = (
            Path(reference["pdk_root"]) / "custom.spice"
            if placement == "pdk"
            else tmp_path / "macro.spice"
        )
        macro.rename(target)
        reference["pin_order_files"] = [str(target)]
        expected = "$PDK_ROOT/custom.spice" if placement == "pdk" else str(target)
    report = run_lvs(json.dumps(request))
    assert report["status"] == "match"
    files, paths = _pin_order_spellings(report)
    assert files == [expected] and paths[-1] == expected
    assert paths[0].startswith("$PDK_ROOT/sky130A/libs.ref/sky130_fd_sc_hd/")
    base._assert_lvs_report_conforms(report)
    # A token expands against the root the request named (it is not in the
    # environment here), and replay finds each file in its recorded scope.
    monkeypatch.delenv("PDK_ROOT", raising=False)
    result = rerun_lvs_report(base._commit_report(repo, report))
    assert result["status"] == "match" and result["drift"] == []


def test_default_report_keeps_a_git_ignored_pin_order_file_absolute(
    tmp_path, monkeypatch
):
    """The existing checkout rules apply: a path the repository excludes names
    nothing a clone holds, so it is not recorded under ``scope: "repo"``."""
    repo = _git_repo(tmp_path / "project")
    (repo / ".gitignore").write_text("vendor/\n", encoding="utf-8")
    monkeypatch.chdir(repo)
    request = json.loads(base._gate_level_replay_request(repo, with_library=False))
    ignored = repo / "vendor" / "all_cells.spice"
    ignored.parent.mkdir()
    Path(request["reference"]["pin_order_files"][0]).rename(ignored)
    request["reference"]["pin_order_files"] = [str(ignored)]
    report = run_lvs(json.dumps(request))
    files, paths = _pin_order_spellings(report)
    assert [Path(item).resolve() for item in (*files, *paths)] == [
        ignored.resolve()
    ] * 2
    assert all(
        isinstance(item, str) and os.path.isabs(item) for item in (*files, *paths)
    )


@pytest.mark.parametrize("use_env", [False, True], ids=["explicit-pdk", "env-pdk"])
def test_default_report_spells_library_includes_by_scope(
    tmp_path, monkeypatch, use_env
):
    repo = _git_repo(tmp_path / "project")
    monkeypatch.chdir(repo)
    request = json.loads(base._gate_level_replay_request(repo, with_library=True))
    reference = request["reference"]
    (repo / ".gitignore").write_text("ignored.spice\n", encoding="utf-8")
    pdk = Path(reference["pdk_root"])
    if use_env:
        monkeypatch.setenv("PDK_ROOT", reference.pop("pdk_root"))
    paths = (
        repo / "extra.spice",
        repo / "ignored.spice",
        pdk / "model.spice",
        tmp_path / "external.spice",
    )
    with Path(reference["pin_order_files"][0]).open("a", encoding="utf-8") as library:
        for path in paths:
            path.write_text("* model\n", encoding="utf-8")
            library.write(f"\n.include {os.path.relpath(path, repo)}\n")
    report = run_lvs(json.dumps({**request, "portable_paths": False}))
    base._assert_lvs_report_conforms(report)
    includes = report["provenance"]["pin_order_sources"][-1]["includes"]
    assert [entry["path"] for entry in includes] == [
        {"path": "extra.spice", "scope": "repo"},
        str(repo / "ignored.spice"),
        "$PDK_ROOT/model.spice",
        str(tmp_path / "external.spice"),
    ]
    for entry, path in zip(includes, paths, strict=True):
        entry["path"] = str(path)
    saved = base._commit_report(repo, report)
    assert check_lvs_report(saved)["status"] == "match"
    assert rerun_lvs_report(saved)["drift"] == []


def _add_sibling_include(pin_order_file: Path) -> Path:
    include = pin_order_file.with_name("extra.spice")
    include.write_text("* original\n", encoding="utf-8")
    with pin_order_file.open("a", encoding="utf-8") as library:
        library.write("\n.include extra.spice\n")
    return include


@pytest.mark.parametrize("pdk", [False, True], ids=["repo-only", "with-pdk"])
def test_default_report_checks_and_replays_from_a_relocated_checkout(
    tmp_path, monkeypatch, capsys, pdk
):
    """The report is saved under a subdirectory of the checkout, the checkout
    moves so the producer's paths are gone, and the verifier runs from outside
    it: ``--check`` is clean, 3 when the pin-order file's bytes change, 4 when it
    is missing, and ``--rerun`` reports no drift."""
    repo = _git_repo(tmp_path / "producer")
    monkeypatch.chdir(repo)
    if pdk:
        monkeypatch.setenv("PDK_ROOT", base._make_fake_macro_pdk(repo))
        macro = base._write(repo / "macro.spice", base._SRAM_MACRO_SPICE)
        extra = {"library": "sky130_fd_sc_hd", "pdk": "sky130A"}
        request = base._macro_request(repo, {**extra, "pin_order_files": [macro]})
    else:
        request = base._gate_level_replay_request(repo, with_library=False)
    library_name = "macro.spice" if pdk else "all_cells.spice"
    _add_sibling_include(repo / library_name)
    report = run_lvs(request)
    assert report["status"] == "match"
    evidence = repo / "evidence"
    evidence.mkdir()
    committed = Path(base._commit_report(evidence, report))
    saved = committed.read_bytes()

    checkout = tmp_path / "verifier"
    monkeypatch.chdir(tmp_path)
    repo.rename(checkout)
    committed = checkout / committed.relative_to(repo)
    if pdk:
        monkeypatch.setenv("PDK_ROOT", str(checkout / "pdk_install"))
    check = ["lvs", "--check", str(committed), "--format", "json"]
    source = f"provenance.pin_order_sources[{1 if pdk else 0}]"

    def failing() -> list[str]:
        checks = json.loads(capsys.readouterr().out)["checks"]
        return [item["field"] for item in checks if not item["match"]]

    assert main(check) == 0
    capsys.readouterr()
    for path, field in (
        (checkout / library_name, f"{source}.sha256"),
        (checkout / "extra.spice", f"{source}.includes[0].sha256"),
    ):
        original = path.read_bytes()
        path.write_bytes(original + b"\n* edited\n")
        assert main(check) == 3 and failing() == [field]
        path.unlink()
        assert main(check) == 4 and failing() == [field]
        path.write_bytes(original)
    assert main([*check, "--rerun"]) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "match" and replay["drift"] == []
    assert committed.read_bytes() == saved


def test_report_with_absolute_pin_order_paths_still_checks_and_replays(
    tmp_path, monkeypatch
):
    """A report an earlier build wrote -- the files spelled as absolute paths --
    verifies and replays where those paths resolve, with no drift for how this
    build would have spelled them."""
    repo = _git_repo(tmp_path / "project")
    monkeypatch.chdir(repo)
    request = base._gate_level_replay_request(repo, with_library=False)
    include = _add_sibling_include(repo / "all_cells.spice")
    report = run_lvs(request)
    pins = str(repo / "all_cells.spice")
    report["reference_conversion"]["pin_order_files"] = [pins]
    (source,) = report["provenance"]["pin_order_sources"]
    source["path"] = pins
    source["includes"][0]["path"] = str(include)
    committed = base._commit_report(repo, report)
    assert check_lvs_report(committed)["status"] == "match"
    result = rerun_lvs_report(committed)
    assert result["status"] == "match" and result["drift"] == []
    include.write_text("* changed\n", encoding="utf-8")
    assert [item["field"] for item in rerun_lvs_report(committed)["drift"]] == [
        "provenance.pin_order_sources.0.includes.0.sha256"
    ]
    # A different recorded file with identical bytes is a real path change.
    other = repo / "other.spice"
    other.write_bytes(include.read_bytes())
    report = run_lvs(request)
    report["provenance"]["pin_order_sources"][0]["includes"][0]["path"] = str(other)
    result = rerun_lvs_report(base._commit_report(repo, report))
    assert [item["field"] for item in result["drift"]] == [
        "provenance.pin_order_sources.0.includes.0.path"
    ]
