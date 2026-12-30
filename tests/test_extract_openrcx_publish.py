"""``klt extract`` with ``"engine": "openrcx"`` (issue #12076): how input
paths, the engine's design line and the written SPEFs are read, what
publication leaves behind, and which inputs and OpenROAD build the report
names. Engine-free."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import test_extract_openrcx as shared
from klayout_tools import extract_openrcx
from klayout_tools._openroad_engine import OpenRoadResult
from klayout_tools._openroad_input_mounts import tcl_words
from klayout_tools.cli import main

_CORNERS, _DEF, _request, _run = (
    shared._CORNERS,
    shared._DEF,
    shared._request,
    shared._run,
)
_sha, _spefs, _stub_engine = shared._sha, shared._spefs, shared._stub_engine
design, _local_backend = shared.design, shared._local_backend  # fixtures


def test_dot_dot_after_a_symlinked_directory_follows_the_filesystem(
    design, monkeypatch, capsys
):
    # `current/..` is `actual/`, not the request directory.
    (design / "actual" / "cells").mkdir(parents=True)
    (design / "current").symlink_to(design / "actual" / "cells")
    names = ("routed.def", "cells.lef", "tech_nom.tlef", "rules.nom")
    for name in names:
        (design / "actual" / name).write_text(
            _DEF if name == "routed.def" else f"the intended {name}\n",
            encoding="utf-8",
        )
    scripts = _stub_engine(monkeypatch)
    request = _request(
        ("nom",),
        file="current/../routed.def",
        lefs=["current/../cells.lef"],
        output_dir="current/../spef",
    )
    request["corners"]["nom"] = {
        "tech_lef": "current/../tech_nom.tlef",
        "rules": "current/../rules.nom",
    }

    code, report = _run(design, request, capsys)

    assert code == 0, report
    (extract,) = [x for x in scripts["nom"] if x.startswith("extract_parasitics")]
    words = list(tcl_words(extract))
    used = Path(words[words.index("-ext_model_file") + 1])
    assert used.read_text(encoding="utf-8") == "the intended rules.nom\n"
    nom = report["corners"]["nom"]
    for entry, name in (
        (report["def"], "routed.def"),
        (report["lefs"][0], "cells.lef"),
        (nom["tech_lef"], "tech_nom.tlef"),
        (nom["rules"], "rules.nom"),
    ):
        assert entry["sha256"] == _sha(design / "actual" / name)
    assert (design / "actual" / "spef" / "routed.nom.spef").is_file()
    assert not (design / "spef").exists()


def test_a_failed_publication_restores_the_previous_spefs(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    out = design / "spef"
    (out / "routed.nom.spef").mkdir(parents=True)  # the second rename fails
    previous = out / "routed.min.spef"
    previous.write_text("from an earlier run\n", encoding="utf-8")

    code, payload = _run(design, _request(), capsys)

    assert code == 1
    assert "could not write to output directory" in payload["error"]["message"]
    assert previous.read_text(encoding="utf-8") == "from an earlier run\n"
    assert _spefs(design) == ["routed.min.spef", "routed.nom.spef"]


def test_a_failure_after_publication_restores_the_previous_spefs(
    design, monkeypatch, capsys
):
    _stub_engine(monkeypatch)
    out = design / "spef"
    out.mkdir()
    previous = out / "routed.min.spef"
    previous.write_text("from an earlier run\n", encoding="utf-8")

    def unreadable(path, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(extract_openrcx, "_spef_envelope", unreadable)

    code, _ = _run(design, _request(), capsys)

    assert code == 1
    assert previous.read_text(encoding="utf-8") == "from an earlier run\n"
    assert _spefs(design) == ["routed.min.spef"]


def test_a_successful_run_replaces_the_previous_spefs(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    assert _run(design, _request(), capsys)[0] == 0

    code, _ = _run(design, _request(), capsys)

    assert code == 0
    assert _spefs(design) == [f"routed.{c}.spef" for c in sorted(_CORNERS)]


@pytest.mark.parametrize("name", ["top", "block;1", "block#1", "a b", "$m\\N=8"])
def test_the_design_is_the_one_the_engine_reports(design, monkeypatch, capsys, name):
    # The DEF's own `DESIGN` line says `top`; klt does not read it.
    _stub_engine(monkeypatch)
    stub = extract_openrcx.run_openroad

    def reports(*args, **kwargs):
        done = stub(*args, **kwargs)
        stdout = done.stdout.replace("design 2 top", f"design 3 {name}")
        return OpenRoadResult(0, stdout, "", {})

    monkeypatch.setattr(extract_openrcx, "run_openroad", reports)

    code, report = _run(design, _request(("nom",)), capsys)

    assert code == 0, report
    assert report["design"] == name
    assert report["def_net_count"] == 3


@pytest.mark.parametrize(
    "line",
    ["", "klt-openrcx-design \n", "klt-openrcx-design x top\n"],
    ids=["absent", "empty", "no-count"],
)
def test_a_run_without_a_design_line_is_an_error(design, monkeypatch, capsys, line):
    _stub_engine(monkeypatch)
    stub = extract_openrcx.run_openroad

    def reports(*args, **kwargs):
        done = stub(*args, **kwargs)
        stdout = done.stdout.replace("klt-openrcx-design 2 top\n", line)
        return OpenRoadResult(0, stdout, "", {})

    monkeypatch.setattr(extract_openrcx, "run_openroad", reports)

    code, payload = _run(design, _request(("nom",)), capsys)

    assert code == 1
    assert "did not report the design" in payload["error"]["message"]
    assert _spefs(design) == []


@pytest.mark.parametrize(
    "output, link",
    [
        ("routed.nom.spef", None),
        ("openrcx_routed_nom.tcl", None),
        ("openrcx_routed_nom.metrics.json", None),
        ("routed.nom.spef", os.symlink),
        ("openrcx_routed_nom.tcl", os.link),
    ],
    ids=["spef", "script", "metrics", "symlink-to-input", "hard-link-to-input"],
)
def test_an_output_that_is_an_input_is_refused(
    design, monkeypatch, capsys, output, link
):
    scripts = _stub_engine(monkeypatch)
    out = design / "spef"
    out.mkdir()
    original = (design / "rules.nom").read_bytes()
    request = _request(("nom",))
    if link is None:  # the input is the destination itself
        (out / output).write_bytes(original)
        request["corners"]["nom"]["rules"] = f"spef/{output}"
    else:
        link(design / "rules.nom", out / output)

    code, payload = _run(design, request, capsys)

    assert code == 1
    assert "would overwrite its own input" in payload["error"]["message"]
    assert (out / output).read_bytes() == original
    assert (design / "rules.nom").read_bytes() == original
    assert scripts == {}
    assert [p.name for p in out.iterdir()] == [output]


@pytest.mark.parametrize("hard_links", [True, False], ids=["link", "copy"])
def test_an_old_spef_stays_readable_while_it_is_replaced(
    design, monkeypatch, capsys, hard_links
):
    _stub_engine(monkeypatch)
    assert _run(design, _request(), capsys)[0] == 0
    finals = [design / "spef" / f"routed.{c}.spef" for c in _CORNERS]
    for final in finals:
        final.write_text("from an earlier run\n", encoding="utf-8")
    if not hard_links:

        def unsupported(*args, **kwargs):
            raise OSError("no hard links")

        monkeypatch.setattr(os, "link", unsupported)
    replace = os.replace
    seen = []

    def watched(source, target):
        replace(source, target)
        if Path(target) in finals:  # what a reader finds after each step
            seen.append([f.read_text(encoding="utf-8")[:5] for f in finals])

    monkeypatch.setattr(os, "replace", watched)

    code, _ = _run(design, _request(), capsys)

    assert code == 0
    assert seen == [
        ["*SPEF", "from ", "from "],
        ["*SPEF", "*SPEF", "from "],
        ["*SPEF", "*SPEF", "*SPEF"],
    ]
    assert _spefs(design) == sorted(f.name for f in finals)
    assert not list((design / "spef").glob(".openrcx-*"))


@pytest.mark.parametrize("hard_links", [True, False], ids=["link", "copy"])
def test_a_failed_rename_over_an_old_spef_leaves_nothing_behind(
    design, monkeypatch, capsys, hard_links
):
    _stub_engine(monkeypatch)
    out = design / "spef"
    out.mkdir()
    for corner in ("min", "nom"):
        (out / f"routed.{corner}.spef").write_text(f"old {corner}\n", "utf-8")
    if not hard_links:

        def unsupported(*args, **kwargs):
            raise OSError("no hard links")

        monkeypatch.setattr(os, "link", unsupported)
    replace = os.replace

    def no_nom(source, target):
        if str(source).endswith("routed.nom.spef"):
            raise OSError("no rename")
        replace(source, target)

    monkeypatch.setattr(os, "replace", no_nom)

    code, _ = _run(design, _request(), capsys)

    assert code == 1
    for corner in ("min", "nom"):
        final = out / f"routed.{corner}.spef"
        assert final.read_text(encoding="utf-8") == f"old {corner}\n"
    assert _spefs(design) == ["routed.min.spef", "routed.nom.spef"]
    assert not list(out.glob(".openrcx-*"))


def test_spefs_keep_the_def_stem_that_scripts_encode(design, monkeypatch, capsys):
    (design / ".git").mkdir()
    (design / "routed.def").rename(design / "top layout.def")
    scripts = _stub_engine(monkeypatch)

    code, report = _run(design, _request(("nom",), file="top layout.def"), capsys)

    assert code == 0, report
    assert report["corners"]["nom"]["spef"]["path"] == "spef/top layout.nom.spef"
    assert _spefs(design) == ["top layout.nom.spef"]
    assert (design / "spef" / "openrcx_top%20layout_nom.tcl").is_file()
    # What OpenRCX itself is asked to write holds no space.
    written = list(tcl_words(scripts["nom"][-1]))[1]
    assert os.path.basename(written) == "top%20layout.nom.spef"


def test_provenance_cites_the_def_revision_that_was_verified(
    design, monkeypatch, capsys
):
    _stub_engine(monkeypatch)
    verified = _sha(design / "routed.def")
    envelope = extract_openrcx._spef_envelope

    def replace_the_def(path, **kwargs):  # after the post-run input check
        (design / "routed.def").write_text("DESIGN other ;\n", encoding="utf-8")
        return envelope(path, **kwargs)

    monkeypatch.setattr(extract_openrcx, "_spef_envelope", replace_the_def)

    code, report = _run(design, _request(), capsys)

    assert code == 0
    assert report["design"] == "top"
    assert report["def"]["sha256"] == verified
    assert report["provenance"]["input"] == {"content_hash": verified, "role": "layout"}


@pytest.mark.parametrize(
    "builds, version",
    [(("26Q3", "26Q3"), "26Q3"), (("26Q3", "26Q4"), None)],
    ids=["one-build", "mixed"],
)
def test_engine_identity_comes_from_the_corner_runs(
    design, monkeypatch, capsys, builds, version
):
    _stub_engine(monkeypatch)
    stub = extract_openrcx.run_openroad
    banners = iter(builds)

    def fake(*args, **kwargs):
        done = stub(*args, **kwargs)
        stdout = done.stdout.replace("26Q3-1510-g6cb3f2b704", next(banners))
        return OpenRoadResult(0, stdout, done.stderr, {})

    monkeypatch.setattr(extract_openrcx, "run_openroad", fake)

    code, report = _run(design, _request(("min", "nom")), capsys)

    assert code == 0
    assert report["engine_version"] == version
    assert report["provenance"]["engine"] == {"name": "openroad", "version": version}
    corners = report["corners"]
    assert [corners[c]["engine_version"] for c in ("min", "nom")] == list(builds)
    mixed = [w for w in report["warnings"] if w.startswith("engine version mixed")]
    assert bool(mixed) is (version is None)
    assert all("min: 26Q3, nom: 26Q4" in w for w in mixed)


def test_an_unresolved_engine_version_is_null_and_warned(design, monkeypatch, capsys):
    _stub_engine(monkeypatch, stdout="")
    monkeypatch.setattr(extract_openrcx, "openroad_version", lambda: None)

    code, report = _run(design, _request(("nom",)), capsys)

    assert code == 0
    assert report["engine_version"] is None
    assert report["provenance"]["engine"] == {"name": "openroad", "version": None}
    assert report["warnings"] == ["engine version unresolved: engine_version is null"]


def test_a_request_path_through_a_symlink_anchors_where_it_was_read(
    design, monkeypatch, capsys
):
    # `current/..` is `revB/`: the request read there names `revB/` files.
    (design / "revB" / "cells").mkdir(parents=True)
    (design / "current").symlink_to(design / "revB" / "cells")
    for name in ("routed.def", "cells.lef", "tech_nom.tlef", "rules.nom"):
        (design / "revB" / name).write_text(
            _DEF if name == "routed.def" else f"revB {name}\n", encoding="utf-8"
        )
    (design / "revB" / "request.json").write_text(
        json.dumps(_request(("nom",), lefs=["cells.lef"])), encoding="utf-8"
    )
    _stub_engine(monkeypatch)
    monkeypatch.chdir(design)

    code = main(["extract", "current/../request.json", "--format", "json"])
    report = shared._envelope(code, capsys)

    assert code == 0, report
    rules = report["corners"]["nom"]["rules"]
    assert rules["sha256"] == _sha(design / "revB" / "rules.nom")
    assert (design / "revB" / "spef" / "routed.nom.spef").is_file()
    assert not (design / "spef").exists()


@pytest.mark.parametrize("fails", [False, True], ids=["success", "failed-publish"])
def test_files_the_run_did_not_create_survive(design, monkeypatch, capsys, fails):
    _stub_engine(monkeypatch)
    out = design / "spef"
    out.mkdir()
    kept = {
        "routed.min.spef.previous": "saved by the caller\n",
        "routed.min.spef.partial": "also the caller's\n",
    }
    for name, text in kept.items():
        (out / name).write_text(text, encoding="utf-8")
    (out / "routed.min.spef").write_text("from an earlier run\n", encoding="utf-8")
    if fails:
        (out / "routed.nom.spef").mkdir()  # the second rename fails

    code, _ = _run(design, _request(), capsys)

    assert code == int(fails)
    assert {name: (out / name).read_text(encoding="utf-8") for name in kept} == kept
    assert not list(out.glob(".openrcx-*"))


def test_a_spef_that_cannot_be_put_back_is_kept(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    out = design / "spef"
    out.mkdir()
    (out / "routed.min.spef").write_text("from an earlier run\n", encoding="utf-8")
    replace = os.replace

    def no_restore(source, target):
        if str(source).endswith(".previous"):
            raise OSError("no restore")
        replace(source, target)

    def unreadable(path, **kwargs):
        raise OSError("boom")

    monkeypatch.setattr(os, "replace", no_restore)
    monkeypatch.setattr(extract_openrcx, "_spef_envelope", unreadable)

    code, _ = _run(design, _request(("min",)), capsys)

    assert code == 1
    (saved,) = out.glob(".openrcx-*/routed.min.spef.previous")
    assert saved.read_text(encoding="utf-8") == "from an earlier run\n"


@pytest.mark.parametrize(
    "written",
    [
        "*D_NET",
        "*D_NET n0",
        "*D_NET n0 1.0",
        "*D_NET n0 1.0\n*CAP\n",
        "*D_NET n0 1.0\n*EN",
        "*D_NET n0 1.0\n*END\n\n*D_N",
        "*D_NET n0 1.0\n*D_NET n1 1.0\n*END\n",
    ],
    ids=["keyword", "no-cap", "header", "body", "cut-end", "cut-next", "unclosed"],
)
def test_a_truncated_spef_replaces_nothing(design, monkeypatch, capsys, written):
    _stub_engine(monkeypatch)
    stub = extract_openrcx.run_openroad

    def short_write(script_path, *args, **kwargs):
        done = stub(script_path, *args, **kwargs)
        write_spef = Path(script_path).read_text(encoding="utf-8").splitlines()[-1]
        spef = Path(list(tcl_words(write_spef))[1])
        spef.write_text(f"*SPEF x\n{written}", encoding="utf-8")
        return done

    monkeypatch.setattr(extract_openrcx, "run_openroad", short_write)
    out = design / "spef"
    out.mkdir()
    previous = out / "routed.nom.spef"
    previous.write_text("from an earlier run\n", encoding="utf-8")

    code, payload = _run(design, _request(("nom",)), capsys)

    assert code == 1
    assert "incomplete SPEF for the nom corner" in payload["error"]["message"]
    assert previous.read_text(encoding="utf-8") == "from an earlier run\n"
    assert _spefs(design) == ["routed.nom.spef"]


def test_a_moved_input_link_does_not_change_what_is_cited(design, monkeypatch, capsys):
    (design / ".git").mkdir()
    for name in ("nominee-A.rcx", "nominee-B.rcx"):
        (design / name).write_text(f"{name}\n", encoding="utf-8")
    link = design / "selected.rcx"
    link.symlink_to("nominee-A.rcx")
    scripts = _stub_engine(monkeypatch)
    envelope = extract_openrcx._spef_envelope

    def move_the_link(path, **kwargs):  # after the post-run input check
        link.unlink()
        link.symlink_to("nominee-B.rcx")
        return envelope(path, **kwargs)

    monkeypatch.setattr(extract_openrcx, "_spef_envelope", move_the_link)
    request = _request(("nom",))
    request["corners"]["nom"]["rules"] = "selected.rcx"

    code, report = _run(design, request, capsys)

    assert code == 0, report
    assert report["corners"]["nom"]["rules"] == {
        "path": "nominee-A.rcx",
        "scope": "repo",
        "sha256": _sha(design / "nominee-A.rcx"),
    }
    (extract,) = [x for x in scripts["nom"] if x.startswith("extract_parasitics")]
    words = list(tcl_words(extract))
    used = words[words.index("-ext_model_file") + 1]
    assert used == os.path.realpath(design / "nominee-A.rcx")


def test_a_linked_def_names_the_spefs_as_requested(design, monkeypatch, capsys):
    (design / "routed.def").rename(design / "rev7.def")
    (design / "routed.def").symlink_to("rev7.def")
    _stub_engine(monkeypatch)

    code, _ = _run(design, _request(("nom",)), capsys)

    assert code == 0
    assert _spefs(design) == ["routed.nom.spef"]
