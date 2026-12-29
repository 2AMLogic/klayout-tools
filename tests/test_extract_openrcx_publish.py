"""``klt extract`` with ``"engine": "openrcx"`` (issue #12076): how input
paths and the DEF header are read, what a failed publication leaves behind, and
which DEF revision and OpenROAD build the report names. Engine-free."""

from __future__ import annotations

from pathlib import Path

import pytest

import test_extract_openrcx as shared
from klayout_tools import extract_openrcx
from klayout_tools._openroad_engine import OpenRoadResult
from klayout_tools._openroad_input_mounts import tcl_words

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
    ],
    ids=["one-line", "split", "comments-history", "property-strings", "no-properties"],
)
def test_the_def_header_is_read_as_statements(tmp_path, text):
    path = tmp_path / "x.def"
    path.write_text(text, encoding="utf-8")

    assert extract_openrcx._def_header(str(path)) == ("top", 3)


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
