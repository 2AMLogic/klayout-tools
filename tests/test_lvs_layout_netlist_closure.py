"""Issue #8424: a pre-extracted ``layout.netlist``'s ``.include`` closure is
pinned in ``environment.layout_netlist_closure`` and re-hashed by ``klt lvs
--check``.

``environment.layout_sha256`` hashes only the top-level file, so before this an
edit two include levels down flipped the verdict while ``--check`` on the saved
report still answered ``match``. The fixture mirrors that repro: a top-level
file includes ``tech library/mid.spice`` (quoted, a space in the directory),
which includes ``leaf.spice`` (unquoted ``.inc``) holding the devices.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from klayout_tools import lvs_include_closure, sim_staging
from klayout_tools._digest import sha256_file
from klayout_tools._provenance import INPUT_ROLE_LAYOUT, INPUT_ROLE_NETLIST
from klayout_tools.cli import main
from klayout_tools.lvs import check_lvs_report, run_lvs

LEAF = ".subckt top a b c\nR1 a b 1k\nR2 b c 2k\n.ends\n"
# Same bytes-per-line shape, but R2 now shorts b to itself: a real mismatch.
LEAF_EDITED = ".subckt top a b c\nR1 a b 1k\nR2 b b 2k\n.ends\n"


def _repo(tmp_path: Path) -> Path:
    """A git repo, so the report records repo-scoped (committable) paths."""
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def _nested(tmp_path: Path) -> tuple[Path, Path]:
    """The two-level include fixture; returns ``(request_path, leaf_path)``."""
    root = _repo(tmp_path)
    lib = root / "tech library"
    lib.mkdir()
    (root / "top.spice").write_text('.include "tech library/mid.spice"\n')
    (lib / "mid.spice").write_text(".inc leaf.spice\n")
    leaf = lib / "leaf.spice"
    leaf.write_text(LEAF)
    (root / "ref.spice").write_text(LEAF)
    request = root / "req.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": "top.spice", "top": "top"},
                "reference": {"netlist": "ref.spice", "top": "top"},
            }
        )
    )
    return request, leaf


def _report(request: Path, name: str = "lvs.json") -> tuple[dict, Path]:
    report = run_lvs(str(request))
    path = request.parent / name
    path.write_text(json.dumps(report))
    return report, path


# --------------------------------------------------------------------------- #
# Producer: environment.layout_netlist_closure
# --------------------------------------------------------------------------- #


def test_nested_include_closure_is_recorded(tmp_path):
    request, leaf = _nested(tmp_path)
    report, _ = _report(request)
    env = report["environment"]

    assert "layout_netlist_closure_error" not in env
    closure = env["layout_netlist_closure"]
    assert [(e["path"], e["scope"]) for e in closure] == [
        ("top.spice", "repo"),
        ("tech library/mid.spice", "repo"),
        ("tech library/leaf.spice", "repo"),
    ]
    # Entry 0 is the top-level file: the hash layout_sha256 already records.
    assert closure[0]["sha256"] == env["layout_sha256"]
    assert closure[2]["sha256"] == sha256_file(str(leaf))
    # Key order: the closure sits right after the hash it extends.
    keys = list(env)
    assert keys.index("layout_netlist_closure") == keys.index("layout_sha256") + 1


def test_leaf_edit_moves_only_the_include_hash(tmp_path):
    request, leaf = _nested(tmp_path)
    intact, _ = _report(request, "intact.json")
    leaf.write_text(LEAF_EDITED)
    edited, _ = _report(request, "edited.json")
    leaf.write_text(LEAF)
    restored, _ = _report(request, "restored.json")

    assert (intact["status"], edited["status"], restored["status"]) == (
        "match",
        "mismatch",
        "match",
    )
    # The existing fields keep their meaning: top-level file only, unchanged.
    for field in (("environment", "layout_sha256"), ("provenance", "input")):
        values = [r[field[0]][field[1]] for r in (intact, edited, restored)]
        assert values[0] == values[1] == values[2]
    hashes = [
        [e["sha256"] for e in r["environment"]["layout_netlist_closure"]]
        for r in (intact, edited, restored)
    ]
    assert hashes[0][:2] == hashes[1][:2]
    assert hashes[0][2] != hashes[1][2]
    assert hashes[0] == hashes[2]


def test_netlist_without_includes_records_one_entry(tmp_path):
    root = _repo(tmp_path)
    (root / "flat.spice").write_text(LEAF)
    (root / "ref.spice").write_text(LEAF)
    report = run_lvs(
        json.dumps(
            {
                "layout": {"netlist": str(root / "flat.spice"), "top": "top"},
                "reference": {"netlist": str(root / "ref.spice"), "top": "top"},
            }
        )
    )
    env = report["environment"]
    assert env["layout_netlist_closure"] == [
        {
            "path": "flat.spice",
            "scope": "repo",
            "sha256": env["layout_sha256"],
        }
    ]


def test_stream_layout_records_neither_key(tmp_path):
    """``layout.file`` (GDS/OASIS) has no includes: the fragment is empty, so
    such a report keeps exactly its previous ``environment``."""
    gds = tmp_path / "chip.gds"
    gds.write_bytes(b"\x00\x06\x00\x02\x00\x07")
    assert (
        lvs_include_closure.closure_environment(
            str(gds), INPUT_ROLE_LAYOUT, repo_root=None
        )
        == {}
    )


def test_staging_quota_is_disclosed_and_compare_unchanged(tmp_path, monkeypatch):
    """A larger pre-extracted layout can exceed the shared resolver's staging
    quota. The compare must not change, and the report must say what is not
    pinned -- in LVS terms, not ``klt sim``'s off-host upload remedy."""
    request, _ = _nested(tmp_path)
    full, _ = _report(request, "full.json")
    monkeypatch.setattr(sim_staging, "MAX_STAGED_INCLUDES", 1)
    capped, _ = _report(request, "capped.json")

    env = capped["environment"]
    assert "layout_netlist_closure" not in env
    message = env["layout_netlist_closure_error"]
    assert message.startswith(
        "include closure not recorded: it exceeds the shared include "
        "resolver's limit of 1 files"
    )
    assert "leaf.spice" in message
    assert "covers only the top-level file" in message
    assert "off-host" not in message and "PDK root" not in message

    def compared(report: dict) -> dict:
        return {
            k: v for k, v in report.items() if k not in ("environment", "provenance")
        }

    assert compared(capped) == compared(full)
    assert (
        capped["environment"]["layout_sha256"] == full["environment"]["layout_sha256"]
    )


def test_resolver_failure_is_disclosed_not_raised(tmp_path, monkeypatch):
    def refuse(*_args, **_kwargs):
        raise sim_staging.IncludeStagingError(
            "netlist '/x/top.spice' line 1: `.include` target 'y' does not resolve "
            "to a readable file on this host (looked for '/x/y'). An off-host "
            "backend stages the netlist's whole include closure, so it cannot ship"
        )

    monkeypatch.setattr(lvs_include_closure, "netlist_closure", refuse)
    fragment = lvs_include_closure.closure_environment(
        str(tmp_path / "top.spice"), INPUT_ROLE_NETLIST, repo_root=None
    )
    message = fragment["layout_netlist_closure_error"]
    assert list(fragment) == ["layout_netlist_closure_error"]
    assert (
        "does not resolve to a readable file on this host (looked for '/x/y')"
        in message
    )
    assert "off-host" not in message


# --------------------------------------------------------------------------- #
# Consumer: klt lvs --check
# --------------------------------------------------------------------------- #


def test_check_names_the_moved_include_and_recovers(tmp_path, capsys):
    request, leaf = _nested(tmp_path)
    _, report_path = _report(request)
    capsys.readouterr()

    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 0
    clean = json.loads(capsys.readouterr().out)
    assert clean["status"] == "match"
    assert [c["field"] for c in clean["checks"]][-2:] == [
        "environment.layout_netlist_closure[1].sha256",
        "environment.layout_netlist_closure[2].sha256",
    ]
    assert "skipped" not in clean

    leaf.write_text(LEAF_EDITED)
    assert main(["lvs", "--check", str(report_path), "--format", "json"]) == 3
    drifted = json.loads(capsys.readouterr().out)
    assert drifted["status"] == "drifted"
    moved = [c for c in drifted["checks"] if not c["match"]]
    assert [(c["field"], c["file"]) for c in moved] == [
        ("environment.layout_netlist_closure[2].sha256", "tech library/leaf.spice")
    ]
    # The top-level hash still matches: the include check is what caught it.
    assert drifted["checks"][0]["field"] == "environment.layout_sha256"
    assert drifted["checks"][0]["match"] is True

    assert main(["lvs", "--check", str(report_path)]) == 3
    text = capsys.readouterr().out
    assert "[DRIFTED] environment.layout_netlist_closure[2].sha256" in text
    assert "file:     tech library/leaf.spice" in text

    leaf.write_text(LEAF)
    assert main(["lvs", "--check", str(report_path)]) == 0


def test_check_ignores_files_outside_the_closure(tmp_path):
    request, _ = _nested(tmp_path)
    _, report_path = _report(request)
    (tmp_path / "unrelated.spice").write_text("* not included anywhere\n")
    (tmp_path / "tech library" / "sibling.spice").write_text("* nor this\n")
    assert check_lvs_report(str(report_path))["status"] == "match"


def test_check_missing_include_is_unverifiable(tmp_path):
    request, leaf = _nested(tmp_path)
    _, report_path = _report(request)
    leaf.unlink()
    result = check_lvs_report(str(report_path))
    assert result["status"] == "unverifiable"
    (missing,) = [c for c in result["checks"] if not c["match"]]
    assert missing["file"] == "tech library/leaf.spice"
    assert missing["actual"] is None and missing["status"] == "unverifiable"


def test_legacy_report_checks_exactly_as_before(tmp_path):
    """A report written before #8424 has neither key: same checks, no
    ``skipped`` key, and (as before) an include edit is invisible to it."""
    request, leaf = _nested(tmp_path)
    report, report_path = _report(request)
    del report["environment"]["layout_netlist_closure"]
    report_path.write_text(json.dumps(report))

    result = check_lvs_report(str(report_path))
    assert [c["field"] for c in result["checks"]] == [
        "environment.layout_sha256",
        "environment.reference_sha256",
    ]
    assert "skipped" not in result
    assert result["status"] == "match"
    leaf.write_text(LEAF_EDITED)
    assert check_lvs_report(str(report_path))["status"] == "match"


def test_recorded_closure_error_is_listed_as_skipped(tmp_path, monkeypatch):
    request, leaf = _nested(tmp_path)
    monkeypatch.setattr(sim_staging, "MAX_STAGED_INCLUDES", 1)
    report, report_path = _report(request)
    monkeypatch.undo()

    result = check_lvs_report(str(report_path))
    # Status is the top-level check such a report always had ...
    assert result["status"] == "match"
    # ... but the gap is named, so a match is never read as full coverage.
    assert result["skipped"] == [
        {
            "field": "environment.layout_netlist_closure",
            "reason": report["environment"]["layout_netlist_closure_error"],
        }
    ]


def test_unhashed_pdk_root_include_is_skipped_not_drift(tmp_path, monkeypatch):
    """An absolute include under this host's ``$PDK_ROOT`` is recorded unhashed,
    as ``klt sim`` records it; ``--check`` lists it under ``skipped``."""
    request, _ = _nested(tmp_path)
    pdk = tmp_path / "pdk"
    pdk.mkdir()
    (pdk / "extra.spice").write_text("* shared library, no devices\n")
    monkeypatch.setenv("PDK_ROOT", str(pdk))
    top = tmp_path / "top.spice"
    # Quoted: KLayout cuts an unquoted path at `-` (issue #4605), and the
    # pytest tmp path contains one.
    top.write_text(top.read_text() + f'.include "{pdk / "extra.spice"}"\n')
    report, report_path = _report(request)

    closure = report["environment"]["layout_netlist_closure"]
    assert closure[-1] == {
        "target": "$PDK_ROOT/extra.spice",
        "sha256": None,
        "unhashed_reason": "env_var",
    }
    result = check_lvs_report(str(report_path))
    assert result["status"] == "match"
    (skipped,) = result["skipped"]
    assert (
        skipped["field"]
        == f"environment.layout_netlist_closure[{len(closure) - 1}].sha256"
    )
    assert "$PDK_ROOT/extra.spice" in skipped["reason"]


def test_external_scope_include_is_unverifiable(tmp_path):
    """Issue #8547: a hashed include recorded ``scope: "external"`` was pinned,
    so ``--check`` cannot file it under ``skipped`` as never covered. Like any
    other recorded digest whose input cannot be read here, it is an
    ``unverifiable`` check."""
    report_path = tmp_path / "lvs.json"
    report_path.write_text(
        json.dumps(
            {
                "environment": {
                    "layout_netlist_closure": [
                        {"path": None, "scope": "external", "sha256": "a" * 64},
                        {"path": None, "scope": "external", "sha256": "b" * 64},
                    ]
                }
            }
        )
    )
    result = lvs_include_closure.closure_check_result(
        json.loads(report_path.read_text()), str(report_path), []
    )
    assert result["status"] == "unverifiable"
    assert "skipped" not in result
    (check,) = result["checks"]
    assert check["field"] == "environment.layout_netlist_closure[1].sha256"
    assert check["expected"] == "b" * 64
    assert check["actual"] is None and check["match"] is False
    assert check["status"] == "unverifiable"
    assert "'external'" in check["reason"]


def _external_leaf(tmp_path: Path) -> tuple[Path, Path]:
    """Issue #8547's isolating fixture: request, reference, top netlist and mid
    include inside a git repo, **only the leaf outside it** (a sibling of the
    repo directory, reached by an absolute include). The leaf is hashed, but
    recorded ``scope: "external"`` with no path. Returns ``(request, leaf)``."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _repo(repo)
    lib = repo / "tech library"
    lib.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    leaf = outside / "leaf.spice"
    leaf.write_text(LEAF)
    (repo / "top.spice").write_text('.include "tech library/mid.spice"\n')
    # Quoted: KLayout cuts an unquoted path at `-` (issue #4605), and the
    # pytest tmp path contains one.
    (lib / "mid.spice").write_text(f'.include "{leaf}"\n')
    (repo / "ref.spice").write_text(LEAF)
    request = repo / "req.json"
    request.write_text(
        json.dumps(
            {
                "layout": {"netlist": "top.spice", "top": "top"},
                "reference": {"netlist": "ref.spice", "top": "top"},
            }
        )
    )
    return request, leaf


def _check_plain(report_path: Path, capsys) -> tuple[int, dict]:
    capsys.readouterr()
    rc = main(["lvs", "--check", str(report_path), "--format", "json"])
    return rc, json.loads(capsys.readouterr().out)


def test_check_external_leaf_is_unverifiable_not_match(tmp_path, capsys):
    """The false pass of issue #8547, through the CLI. Every top-level input
    and the mid include verify, so before #8547 the external leaf's
    ``[SKIPPED]`` line left the report ``match`` (exit 0) -- intact or
    edited. Plain ``--check`` now answers ``unverifiable`` (exit 4) either
    way: the recorded hash cannot be re-read, which is not a pass."""
    request, leaf = _external_leaf(tmp_path)
    report, report_path = _report(request)
    assert report["status"] == "match"
    assert [e["scope"] for e in report["environment"]["layout_netlist_closure"]] == [
        "repo",
        "repo",
        "external",
    ]
    capsys.readouterr()

    rc, intact = _check_plain(report_path, capsys)
    assert (rc, intact["status"]) == (4, "unverifiable")
    assert "skipped" not in intact
    (unverifiable,) = [c for c in intact["checks"] if not c["match"]]
    assert unverifiable["field"] == "environment.layout_netlist_closure[2].sha256"
    assert unverifiable["actual"] is None
    assert unverifiable["status"] == "unverifiable"
    assert "'external'" in unverifiable["reason"]

    leaf.write_text(LEAF_EDITED)
    rc, edited = _check_plain(report_path, capsys)
    assert (rc, edited["status"]) == (4, "unverifiable")
    assert "skipped" not in edited
    # Text mode marks the field instead of the old disclosure-only [SKIPPED].
    assert main(["lvs", "--check", str(report_path)]) == 4
    text = capsys.readouterr().out
    assert "  [UNVERIFIABLE] environment.layout_netlist_closure[2].sha256" in text
    assert "[SKIPPED]" not in text

    # --layout re-walks the includes from the selected file, so the leaf is
    # read again: the edit is drift (3), and restoring it is match (0).
    top = request.parent / "top.spice"
    rc, out = _check_override(report_path, top, capsys)
    assert (rc, out["status"]) == (3, "drifted")
    assert [c["field"] for c in out["checks"] if not c["match"]] == [
        "environment.layout_netlist_closure[2].sha256"
    ]
    assert "skipped" not in out
    leaf.write_text(LEAF)
    rc, out = _check_override(report_path, top, capsys)
    assert (rc, out["status"]) == (0, "match")


def test_check_drifted_include_outranks_external_one(tmp_path, capsys):
    """One drifted in-repo include plus one external include: an edit is
    known, so the report is ``drifted`` (exit 3) -- not softened to
    ``unverifiable`` -- and both entries stay visible."""
    request, _ = _external_leaf(tmp_path)
    _, report_path = _report(request)
    mid = request.parent / "tech library" / "mid.spice"
    mid.write_text(mid.read_text() + "* edited\n")

    rc, out = _check_plain(report_path, capsys)
    assert (rc, out["status"]) == (3, "drifted")
    assert "skipped" not in out
    failed = {c["field"]: c for c in out["checks"] if not c["match"]}
    assert list(failed) == [
        "environment.layout_netlist_closure[1].sha256",
        "environment.layout_netlist_closure[2].sha256",
    ]
    assert failed["environment.layout_netlist_closure[1].sha256"]["actual"] is not None
    assert "status" not in failed["environment.layout_netlist_closure[1].sha256"]
    external = failed["environment.layout_netlist_closure[2].sha256"]
    assert external["actual"] is None and external["status"] == "unverifiable"


# --------------------------------------------------------------------------- #
# --rerun: a report predating the keys is not drift
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("environment", "expected"),
    [
        (
            {"layout_sha256": "x"},
            {
                ("environment", "layout_netlist_closure"),
                ("environment", "layout_netlist_closure_error"),
            },
        ),
        ({"layout_netlist_closure": []}, set()),
        ({"layout_netlist_closure_error": "e"}, set()),
    ],
)
def test_rerun_excludes_only_for_reports_predating_the_keys(environment, expected):
    committed = {"environment": environment}
    assert lvs_include_closure.closure_rerun_excludes(committed) == expected


# --------------------------------------------------------------------------- #
# Consumer: --check --layout re-walks the includes from the selected file
# --------------------------------------------------------------------------- #


def _two_trees(tmp_path: Path, *, absolute: bool = False):
    """Identical top-level files in ``A`` and ``B``, each with its own
    ``tech library/mid.spice`` -> ``leaf.spice``. With ``absolute``, B's
    top-level (the report's own layout) includes A's mid by absolute path, so
    B's own tree is unused."""
    root = _repo(tmp_path)
    dirs = {}
    for name in ("A", "B"):
        d = root / name
        (d / "tech library").mkdir(parents=True)
        (d / "top.spice").write_text('.include "tech library/mid.spice"\n')
        (d / "tech library" / "mid.spice").write_text(".inc leaf.spice\n")
        (d / "tech library" / "leaf.spice").write_text(LEAF)
        dirs[name] = d
    if absolute:
        mid_a = dirs["A"] / "tech library" / "mid.spice"
        (dirs["B"] / "top.spice").write_text(f'.include "{mid_a}"\n')
    (root / "ref.spice").write_text(LEAF)
    request = root / "req.json"
    request.write_text(
        json.dumps(
            {
                "layout": {
                    "netlist": ("B" if absolute else "A") + "/top.spice",
                    "top": "top",
                },
                "reference": {"netlist": "ref.spice", "top": "top"},
            }
        )
    )
    _, report_path = _report(request)
    return dirs, report_path


def _check_override(report_path: Path, layout: Path, capsys) -> tuple[int, dict]:
    capsys.readouterr()
    rc = main(
        [
            "lvs",
            "--check",
            str(report_path),
            "--layout",
            str(layout),
            "--format",
            "json",
        ]
    )
    return rc, json.loads(capsys.readouterr().out)


def _leaf(d: Path) -> Path:
    return d / "tech library" / "leaf.spice"


def test_override_b_short_a_intact_drifts(tmp_path, capsys):
    dirs, report = _two_trees(tmp_path)
    _leaf(dirs["B"]).write_text(LEAF_EDITED)
    rc, out = _check_override(report, dirs["B"] / "top.spice", capsys)
    assert (rc, out["status"]) == (3, "drifted")
    moved = [c for c in out["checks"] if not c["match"]]
    assert [c["field"] for c in moved] == [
        "environment.layout_netlist_closure[2].sha256"
    ]
    assert moved[0]["file"] == "B/tech library/leaf.spice"


def test_override_b_intact_a_short_matches(tmp_path, capsys):
    dirs, report = _two_trees(tmp_path)
    _leaf(dirs["A"]).write_text(LEAF_EDITED)
    rc, out = _check_override(report, dirs["B"] / "top.spice", capsys)
    assert (rc, out["status"]) == (0, "match")


def test_override_missing_b_leaf_is_unverifiable(tmp_path, capsys):
    dirs, report = _two_trees(tmp_path)
    _leaf(dirs["B"]).unlink()
    rc, out = _check_override(report, dirs["B"] / "top.spice", capsys)
    assert (rc, out["status"]) == (4, "unverifiable")


def test_override_changed_include_count_drifts(tmp_path, capsys):
    dirs, report = _two_trees(tmp_path)
    mid = dirs["B"] / "tech library" / "mid.spice"
    mid.write_text(".inc leaf.spice\n.inc extra.spice\n")
    (mid.parent / "extra.spice").write_text("* extra\n")
    rc, out = _check_override(report, dirs["B"] / "top.spice", capsys)
    assert (rc, out["status"]) == (3, "drifted")
    assert "environment.layout_netlist_closure.count" in [
        c["field"] for c in out["checks"] if not c["match"]
    ]


def test_override_absolute_include_keeps_absolute_semantics(tmp_path, capsys):
    dirs, report = _two_trees(tmp_path, absolute=True)
    top_b = dirs["B"] / "top.spice"
    rc, out = _check_override(report, top_b, capsys)
    assert (rc, out["status"]) == (0, "match")
    # B's own (unused) leaf is not part of the closure.
    _leaf(dirs["B"]).write_text(LEAF_EDITED)
    assert _check_override(report, top_b, capsys)[0] == 0
    _leaf(dirs["B"]).unlink()
    assert _check_override(report, top_b, capsys)[0] == 0
    # A's leaf, reached by the absolute path, is.
    _leaf(dirs["A"]).write_text(LEAF_EDITED)
    rc, out = _check_override(report, top_b, capsys)
    assert (rc, out["status"]) == (3, "drifted")
