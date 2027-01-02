"""``klt extract`` with ``"engine": "openrcx"`` (issue #12076): the generated
Tcl, the report's digests and the error paths, without an engine. The live
half is ``tests/test_extract_openrcx_live.py``."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

import pytest

from klayout_tools import extract_openrcx, extract_openrcx_files
from klayout_tools._openroad_engine import OpenRoadResult
from klayout_tools._openroad_input_mounts import script_input_files, tcl_words
from klayout_tools._sta_spef_inputs import resolve_spef_map
from klayout_tools.cli import main
from klayout_tools.extract import ExtractError, check_extract_report
from klayout_tools.output_lock import OutputDirLockedError

_BANNER = "OpenROAD 26Q3-1510-g6cb3f2b704 \n"
_DESIGN_LINE = "klt-openrcx-design 2 top\n"
_DEF = "VERSION 5.8 ;\nDESIGN top ;\nSPECIALNETS 2 ;\nNETS 2 ;\n"
_CORNERS = ("min", "nom", "max")


@pytest.fixture(autouse=True)
def _local_backend(monkeypatch):
    monkeypatch.delenv("KLT_EXTRACT_BACKEND", raising=False)


@pytest.fixture
def design(tmp_path: Path) -> Path:
    """A request directory: DEF, two LEFs, and a tech LEF and rules file per
    corner, each with distinct bytes."""
    (tmp_path / "routed.def").write_text(_DEF, encoding="utf-8")
    for name in (
        "cells.lef",
        "macro.lef",
        *(f"tech_{c}.tlef" for c in _CORNERS),
        *(f"rules.{c}" for c in _CORNERS),
    ):
        (tmp_path / name).write_text(f"contents of {name}\n", encoding="utf-8")
    return tmp_path


def _request(corners=_CORNERS, **overrides) -> dict:
    return {
        "schema": "klt.extract.request/1",
        "engine": "openrcx",
        "file": "routed.def",
        "lefs": ["cells.lef", "macro.lef"],
        "corners": {
            c: {"tech_lef": f"tech_{c}.tlef", "rules": f"rules.{c}"} for c in corners
        },
        "output_dir": "spef",
        **overrides,
    }


def _run(design: Path, request: dict, capsys, *args: str) -> tuple[int, dict]:
    path = design / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    code = main(["extract", str(path), "--format", "json", *args])
    return code, _envelope(code, capsys)


def _envelope(code: int, capsys) -> dict:
    """A report goes to stdout, an error envelope to stderr."""
    captured = capsys.readouterr()
    return json.loads(captured.out if code == 0 else captured.err)


def _sha(path: Path) -> str:
    return "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()


def _stub_engine(monkeypatch, *, nets=2, stdout=_BANNER, fail=None, during=None):
    """Stand in for ``openroad``: record each script, print the design line its
    query would, and write the SPEF its ``write_spef`` names. ``fail`` is a
    corner whose run exits 1; ``nets=None`` writes no SPEF."""
    scripts: dict[str, list[str]] = {}

    def fake(script_path, metrics_path, *, error_cls, threads, repo_root):
        assert threads is None  # a `klt extract` request names no count
        corner = Path(script_path).stem.rsplit("_", 1)[1]
        lines = Path(script_path).read_text(encoding="utf-8").splitlines()
        scripts[corner] = lines
        if corner == fail:
            error = "[ERROR RCX-0487] No RC model read from the extraction model!\n"
            return OpenRoadResult(1, stdout + error, "", {})
        if nets is not None:
            spef = list(tcl_words(lines[-1]))[1]
            body = "".join(f"*D_NET n{i} 1.0\n*END\n" for i in range(nets))
            Path(spef).write_text(f"*SPEF {corner}\n{body}", encoding="utf-8")
        if during is not None:
            during()
        return OpenRoadResult(0, stdout + _DESIGN_LINE, "", {})

    monkeypatch.setattr(extract_openrcx, "run_openroad", fake)
    return scripts


def _spefs(design: Path) -> list[str]:
    return sorted(p.name for p in (design / "spef").glob("*.spef*"))


def test_script_reads_the_tech_lef_first_and_names_the_rules_file():
    lines = extract_openrcx.script_lines(
        tech_lef="/p/t.tlef",
        lefs=["/p/c.lef", "/p/m.lef"],
        def_path="/d/top.def",
        rules="/p/my rules",
        spef_path="/o/top.spef",
        merge_via_res=True,
    )
    assert lines == [
        "read_lef /p/t.tlef",
        "read_lef /p/c.lef",
        "read_lef /p/m.lef",
        "read_def /d/top.def",
        extract_openrcx_files.DESIGN_QUERY,
        "define_process_corner -ext_model_index 0 X",
        "extract_parasitics -ext_model_file /p/my\\ rules -lef_res",
        "write_spef /o/top.spef",
    ]


def test_each_corner_gets_its_own_tech_lef_and_rules(design, monkeypatch, capsys):
    scripts = _stub_engine(monkeypatch)
    code, _ = _run(design, _request(merge_via_res=False), capsys)

    assert code == 0
    assert list(scripts) == list(_CORNERS)
    for corner, lines in scripts.items():
        assert lines[0].endswith(f"tech_{corner}.tlef")
        (extract,) = [x for x in lines if x.startswith("extract_parasitics")]
        words = list(tcl_words(extract))
        assert words[words.index("-ext_model_file") + 1] == str(
            design / f"rules.{corner}"
        )
        assert "-no_merge_via_res" in words


def test_the_docker_wrapper_is_told_about_the_rules_file(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    _run(design, _request(("nom",)), capsys)

    inputs = script_input_files(str(design / "spef" / "openrcx_routed_nom.tcl"))

    assert str(design / "rules.nom") in inputs
    assert str(design / "tech_nom.tlef") in inputs


def test_report_records_every_digest(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    code, report = _run(design, _request(), capsys)

    assert code == 0
    assert report["engine"] == "openrcx"
    assert report["engine_version"] == "26Q3-1510-g6cb3f2b704"
    assert report["design"] == "top"
    assert report["def_net_count"] == 2
    assert report["merge_via_res"] is True
    assert report["def"]["sha256"] == _sha(design / "routed.def")
    assert report["provenance"]["input"]["content_hash"] == report["def"]["sha256"]
    assert [lef["sha256"] for lef in report["lefs"]] == [
        _sha(design / "cells.lef"),
        _sha(design / "macro.lef"),
    ]
    assert list(report["corners"]) == list(_CORNERS)
    for corner, entry in report["corners"].items():
        assert entry["net_count"] == 2
        assert entry["rules"]["sha256"] == _sha(design / f"rules.{corner}")
        assert entry["tech_lef"]["sha256"] == _sha(design / f"tech_{corner}.tlef")
        assert entry["spef"]["sha256"] == _sha(
            design / "spef" / f"routed.{corner}.spef"
        )
    assert report["warnings"] == []
    assert _spefs(design) == sorted(f"routed.{c}.spef" for c in _CORNERS)
    # No absolute host path anywhere in a report for an out-of-repo request.
    assert str(design) not in json.dumps(report)


def test_reported_spefs_feed_the_sta_spef_map(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    _, report = _run(design, _request(), capsys)

    spef_map = {
        corner: entry["spef"]["request_dir_path"]
        for corner, entry in report["corners"].items()
    }

    assert resolve_spef_map(spef_map, str(design)) == {
        corner: os.path.realpath(design / "spef" / f"routed.{corner}.spef")
        for corner in _CORNERS
    }


def test_paths_are_repository_relative_inside_a_checkout(design, monkeypatch, capsys):
    (design / ".git").mkdir()
    _stub_engine(monkeypatch)
    _, report = _run(design, _request(("max",)), capsys)

    assert report["def"]["path"] == "routed.def"
    assert report["corners"]["max"]["spef"]["path"] == "spef/routed.max.spef"
    assert "request_dir_path" not in report["corners"]["max"]["spef"]


def test_default_output_dir_and_a_corner_subset(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    request = _request(("nom",))
    del request["output_dir"]
    request["merge_via_res"] = None  # `null` means the default, `true`

    code, report = _run(design, request, capsys)

    assert code == 0
    assert list(report["corners"]) == ["nom"]
    assert report["merge_via_res"] is True
    assert (design / ".klt" / "openrcx" / "routed.nom.spef").is_file()


def test_engine_warnings_and_missing_nets_are_reported(design, monkeypatch, capsys):
    stdout = (
        _BANNER
        + "[WARNING RCX-0514] The ext_model_file option is deprecated.\n"
        + "[WARNING RCX-0999] something about one net\n"
    )
    _stub_engine(monkeypatch, nets=1, stdout=stdout)

    code, report = _run(design, _request(("nom",)), capsys)

    assert code == 0
    assert report["warnings"] == [
        "nom: [WARNING RCX-0999] something about one net",
        "nom: the SPEF has 1 nets but the DEF declares 2; the others have no "
        "parasitics",
    ]


def test_text_format_lists_each_spef(design, monkeypatch, capsys):
    _stub_engine(monkeypatch, nets=1)
    path = design / "request.json"
    path.write_text(json.dumps(_request(("nom",))), encoding="utf-8")

    assert main(["extract", str(path), "--format", "text"]) == 0

    out = capsys.readouterr().out
    assert "engine: openrcx 26Q3-1510-g6cb3f2b704" in out
    assert "nom: spef=spef/routed.nom.spef nets=1 sha256:" in out
    assert "warning: nom: the SPEF has 1 nets" in out


def _drop(key):
    return lambda r: r.pop(key)


def _put(key, value):
    return lambda r: r.__setitem__(key, value)


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda r: r["corners"]["nom"].update(rules="absent.rules"),
            "'corners.nom.rules' names a file that was not found",
        ),
        (
            lambda r: r["corners"]["max"].update(tech_lef="absent.tlef"),
            "'corners.max.tech_lef' names a file that was not found",
        ),
        (_put("lefs", ["cells.lef", "absent.lef"]), "'lefs[1]' names a file"),
        (_put("file", "absent.def"), "'file' names a file that was not found"),
        (
            _put("corners", {"typ": {"tech_lef": "tech_nom.tlef", "rules": "x"}}),
            "unknown interconnect corner 'typ'",
        ),
        (_put("corners", {}), "'corners' must be a non-empty object"),
        (_drop("corners"), "'corners' must be a non-empty object"),
        (_put("corners", {"nom": {"rules": "rules.nom"}}), "exactly 'rules'"),
        (_put("lefs", []), "'lefs' must be a non-empty array"),
        (_put("lefs", "cells.lef"), "'lefs' must be a non-empty array"),
        (_put("lefs", [3]), "'lefs[0]' must be a non-empty string"),
        (_put("merge_via_res", "no"), "'merge_via_res' must be a boolean"),
        (_put("output_dir", ""), "'output_dir' must be a non-empty string"),
        (_put("deck", "sky130"), "unknown field(s)"),
    ],
)
def test_a_bad_request_never_reaches_the_engine(
    design, monkeypatch, capsys, mutate, message
):
    scripts = _stub_engine(monkeypatch)
    request = _request()
    mutate(request)

    code, payload = _run(design, request, capsys)

    assert code == 1
    assert message in payload["error"]["message"]
    assert scripts == {}
    assert not (design / "spef").exists()


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0,
    reason="needs a user file permissions apply to",
)
def test_an_unreadable_rules_file_is_refused(design, monkeypatch, capsys):
    scripts = _stub_engine(monkeypatch)
    (design / "rules.min").chmod(0)

    code, payload = _run(design, _request(), capsys)

    assert code == 1
    assert (
        "'corners.min.rules' names a file that cannot be read"
        in (payload["error"]["message"])
    )
    assert scripts == {}


def test_a_failed_corner_publishes_no_spef(design, monkeypatch, capsys):
    _stub_engine(monkeypatch, fail="max")
    (design / "spef").mkdir()
    previous = design / "spef" / "routed.min.spef"
    previous.write_text("from an earlier run\n", encoding="utf-8")

    code, payload = _run(design, _request(), capsys)

    assert code == 1
    message = payload["error"]["message"]
    assert "OpenRCX run for the max corner failed" in message
    assert "RCX-0487" in message
    assert _spefs(design) == ["routed.min.spef"]
    assert previous.read_text(encoding="utf-8") == "from an earlier run\n"


@pytest.mark.parametrize("nets", [None, 0], ids=["no-spef", "spef-without-nets"])
def test_a_spef_without_nets_is_an_error(design, monkeypatch, capsys, nets):
    stdout = _BANNER + "[WARNING RCX-0107] Nothing is extracted out of 8 nets!\n"
    _stub_engine(monkeypatch, nets=nets, stdout=stdout)

    code, payload = _run(design, _request(), capsys)

    assert code == 1
    message = payload["error"]["message"]
    assert "OpenRCX wrote no nets for the min corner" in message
    assert "RCX-0107" in message
    assert _spefs(design) == []


def test_an_input_that_changes_during_the_run_is_an_error(design, monkeypatch, capsys):
    rules = design / "rules.nom"
    _stub_engine(monkeypatch, during=lambda: rules.write_text("edited\n"))

    code, payload = _run(design, _request(), capsys)

    assert code == 1
    assert "changed during extraction" in payload["error"]["message"]
    assert _spefs(design) == []


def test_a_missing_openroad_binary_is_a_structured_error(design, monkeypatch, capsys):
    empty = design / "empty-path"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))

    code, payload = _run(design, _request(("nom",)), capsys)

    assert code == 1
    assert "could not launch openroad" in payload["error"]["message"]


def test_an_unusable_output_dir_is_an_error(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)

    code, payload = _run(design, _request(output_dir="cells.lef"), capsys)

    assert code == 1
    assert "output" in payload["error"]["message"]


def test_a_locked_output_dir_keeps_its_error_code(design, monkeypatch, capsys):
    def locked(path):
        raise OutputDirLockedError(path)

    monkeypatch.setattr(extract_openrcx, "hold_output_dir", locked)

    code, payload = _run(design, _request(), capsys)

    assert code == 1
    assert payload["error"]["code"] == "outdir_locked"


def test_argv_input_flags_are_refused(design, capsys):
    code, payload = _run(design, _request(), capsys, "--deck", "sky130")

    assert code == 1
    assert "mutually exclusive" in payload["error"]["message"]


@pytest.mark.parametrize("selector", ["flag", "environment"])
def test_the_batch_backend_is_refused(design, monkeypatch, capsys, selector):
    scripts = _stub_engine(monkeypatch)
    args = ("--backend", "batch") if selector == "flag" else ()
    if not args:
        monkeypatch.setenv("KLT_EXTRACT_BACKEND", "batch")

    code, payload = _run(design, _request(), capsys, *args)

    assert code == 1
    assert "cannot be used with --backend batch" in payload["error"]["message"]
    assert scripts == {}


def test_check_refuses_an_openrcx_report(design, monkeypatch, capsys):
    _stub_engine(monkeypatch)
    _, report = _run(design, _request(), capsys)
    committed = design / "report.json"
    committed.write_text(json.dumps(report), encoding="utf-8")

    for extra in ([], ["--rerun"]):
        code = main(["extract", "--check", str(committed), *extra, "--format", "json"])
        payload = _envelope(code, capsys)
        assert code == 1
        assert "does not support engine 'openrcx'" in payload["error"]["message"]

    with pytest.raises(ExtractError, match="does not support engine 'openrcx'"):
        check_extract_report(str(committed))
