"""``klt extract`` with ``"engine": "openrcx"`` (issue #12076): how input
paths, the DEF header and the written SPEFs are read, what publication leaves
behind, and which inputs and OpenROAD build the report names. Engine-free."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

import test_extract_openrcx as shared
from klayout_tools import extract_openrcx, extract_openrcx_files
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


@pytest.mark.parametrize(
    "text",
    [
        'VERSION 5.8 ; BUSBITCHARS "[]" ; DESIGN top ; NETS 3 ;\n',
        "DESIGN\ntop\n;\nSPECIALNETS 1 ;\nEND SPECIALNETS NETS\n3 ;\n",
        "# DESIGN no ; NETS 9 ;\nHISTORY NETS 9 ;\nDESIGN top;\nNETS 3 ; # c\n",
        'PROPERTYDEFINITIONS\nDESIGN p STRING "; NETS 9 ;" ;\nEND PROPERTYDEFINITIONS\n'
        "DESIGN top ;\nNETS 3 ;\n",
        "DESIGN top ;\nPROPERTYDEFINITIONS\nEND PROPERTYDEFINITIONS\nNETS 3 ;\n",
        "\ufeffDesign top ;\nnets 3 ;\nend design\n",
    ],
    ids=[
        "one-line",
        "split",
        "comments-history",
        "property-strings",
        "no-properties",
        "keyword-case",
    ],
)
def test_the_def_header_is_read_as_statements(tmp_path, text):
    path = tmp_path / "x.def"
    path.write_text(text, encoding="utf-8")

    assert extract_openrcx_files.def_header(str(path)) == ("top", 3)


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
        return OpenRoadResult(0, f"OpenROAD {next(banners)} \n", done.stderr, {})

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
