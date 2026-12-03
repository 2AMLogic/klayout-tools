"""Pinned acquisition of the ASAP7 RVT/TT Verilog models (issue #8772).

Every tree is fabricated under ``tmp_path`` -- no vendored PDK data and no
network: the ``upstream`` fixture plays the pinned ``Verilog/`` directory
through a ``file://`` URL, and the pin table is swapped for the digests of the
fixture's bytes (the installed :data:`PINNED_MODELS` stays the real table).
The Icarus cases additionally need ``iverilog``/``vvp``.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import urllib.error
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space
from helpers.tool_probes import SKIP_NO_ICARUS
from klayout_tools import pdk_asap7_models as models
from klayout_tools.cli import main
from klayout_tools.liberty_merge import CACHE_ENV
from klayout_tools.pdk import find_pdk
from klayout_tools.pdk_asap7_models import PinnedModel, acquire_asap7_models
from klayout_tools.pdk_cell_models import resolve_cell_models_for_cell_library
from klayout_tools.pdk_descriptor import load_descriptor

LIBRARY = models.CELL_LIBRARY
ROOT_NAME = f"pdk-models/{LIBRARY}-tt-{models.CELLS_COMMIT[:12]}"
UNREACHABLE = "http://127.0.0.1:9/Verilog"
INVBUF = "asap7sc7p5t_INVBUF_RVT_TT_201020.v"
SEQ = "asap7sc7p5t_SEQ_RVT_TT_220101.v"
GROUP_DATES = {
    "AO": "201020",
    "INVBUF": "201020",
    "OA": "201020",
    "SEQ": "220101",
    "SIMPLE": "201020",
}

# The cells the gate-level bench instantiates: the real upstream names and
# pins, with the real libraries' zero-delay specify blocks.
AND2 = """`timescale 1ns/10ps
`celldefine
module AND2x2_ASAP7_75t_R (Y, A, B);
	output Y;
	input A, B;
	and (Y, A, B);
	specify
		(A => Y) = 0;
		(B => Y) = 0;
	endspecify
endmodule
`endcelldefine
"""
INV = """`timescale 1ns/10ps
`celldefine
module INVx2_ASAP7_75t_R (Y, A);
	output Y;
	input A;
	not (Y, A);
	specify
		(A => Y) = 0;
	endspecify
endmodule
`endcelldefine
"""

GATE_NETLIST = """`timescale 1ns/10ps
// Gate-level AND2 + INV: y = a & b, n = ~y.
module nand2_gate(input a, input b, output y, output n);
  wire mid;
  AND2x2_ASAP7_75t_R u_and (.Y(mid), .A(a), .B(b));
  INVx2_ASAP7_75t_R u_inv (.Y(n), .A(mid));
  assign y = mid;
endmodule
"""
# Four vectors, each checked against the AND and the inverter.
BENCH = """`timescale 1ns/10ps
module tb_nand2;
  reg a, b;
  wire y, n;
  integer errors = 0;
  nand2_gate dut(.a(a), .b(b), .y(y), .n(n));
  task check(input exp);
    begin
      #1;
      if (y !== exp || n !== !exp) begin
        $display("FAIL: a=%b b=%b y=%b n=%b want y=%b", a, b, y, n, exp);
        errors = errors + 1;
      end
    end
  endtask
  initial begin
    a = 0; b = 0; check(0);
    a = 0; b = 1; check(0);
    a = 1; b = 0; check(0);
    a = 1; b = 1; check(1);
    if (errors == 0) $display("PASS");
    $finish;
  end
endmodule
"""


def _model_bytes(model: PinnedModel) -> bytes:
    group = model.name.removeprefix("asap7sc7p5t_").split("_")[0]
    if group == "INVBUF":
        return INV.encode()
    if group == "SIMPLE":
        return AND2.encode()
    return f"module {group.lower()}_fixture; endmodule\n".encode()


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    isolate_pdk_search_space(monkeypatch, tmp_path)
    monkeypatch.delenv(CACHE_ENV, raising=False)
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    """A local ``Verilog/`` directory holding the five models, plus the pin
    table for its bytes installed as the module's :data:`PINNED_MODELS`."""
    folder = tmp_path / "upstream" / "Verilog"
    folder.mkdir(parents=True)
    pins = []
    for model in models.PINNED_MODELS:
        data = _model_bytes(model)
        (folder / model.name).write_bytes(data)
        pins.append(PinnedModel(model.name, hashlib.sha256(data).hexdigest()))
    monkeypatch.setattr(models, "PINNED_MODELS", tuple(pins))
    return folder.as_uri(), tuple(pins)


def _run(cache, *options):
    return main(["pdk", "asap7-models", "--cache-dir", str(cache), *options])


def _run_json(capsys, cache, *options):
    code = _run(cache, "--format", "json", *options)
    captured = capsys.readouterr()
    return code, json.loads(captured.err if code else captured.out), captured


def _verilog(root: str) -> Path:
    return Path(root) / "libs" / LIBRARY / "verilog"


# --- the pin table -----------------------------------------------------------


def test_pinned_table_names_the_assembler_groups_in_its_order():
    assert [model.name for model in models.PINNED_MODELS] == [
        f"asap7sc7p5t_{group}_RVT_TT_{date}.v" for group, date in GROUP_DATES.items()
    ]
    assert list(GROUP_DATES) == ["AO", "INVBUF", "OA", "SEQ", "SIMPLE"]
    assert LIBRARY == "asap7sc7p5t_rvt" and models.VARIANT == "asap7"
    assert models.CELLS_COMMIT == models.DEFAULT_URL_BASE.split("/")[-2]
    assert models.DEFAULT_URL_BASE.endswith(f"/{models.CELLS_COMMIT}/Verilog")
    for model in models.PINNED_MODELS:
        assert len(model.sha256) == 64 and model.sha256 == model.sha256.lower()
        int(model.sha256, 16)
        assert models.model_relpath(model) == f"libs/{LIBRARY}/verilog/{model.name}"


def test_root_is_named_for_the_library_corner_and_cells_revision(tmp_path):
    assert models.model_root(tmp_path / "cache") == tmp_path / "cache" / ROOT_NAME
    assert models.model_root("relative") == Path.cwd() / "relative" / ROOT_NAME


@pytest.mark.parametrize(
    "env, expected",
    [
        ({"KLT_CACHE_DIR": "{home}/klt-cache"}, "{home}/klt-cache"),
        ({"XDG_CACHE_HOME": "{home}/xdg"}, "{home}/xdg/klt"),
        ({}, "{home}/.cache/klt"),
    ],
)
def test_default_cache_location_follows_the_klt_cache_convention(
    tmp_path, monkeypatch, capsys, upstream, env, expected
):
    url, _ = upstream
    home = tmp_path / "home"
    for name, value in env.items():
        monkeypatch.setenv(name, value.format(home=home))
    assert main(["pdk", "asap7-models", "--from", url, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["root"] == str(Path(expected.format(home=home)) / ROOT_NAME)


# --- acquisition and cache reuse ---------------------------------------------


def test_empty_cache_acquires_every_model_from_the_upstream(tmp_path, capsys, upstream):
    url, pins = upstream
    code, report, _ = _run_json(capsys, tmp_path / "cache", "--from", url)
    assert code == 0
    root = models.model_root(tmp_path / "cache")
    assert report == {
        "schema_version": 1,
        "root": str(root),
        "variant": "asap7",
        "cell_library": LIBRARY,
        "revision": models.CELLS_COMMIT,
        "asap7_commit": models.ASAP7_COMMIT,
        "cached": 0,
        "fetched": 5,
        "models": [
            {"path": models.model_relpath(m), "sha256": m.sha256, "status": "fetched"}
            for m in pins
        ],
        "pdk": {"variant": "asap7", "root": str(root), "cell_library": LIBRARY},
    }
    for model in pins:
        assert (_verilog(report["root"]) / model.name).read_bytes() == _model_bytes(
            model
        )
    descriptor = load_descriptor(report["root"])
    assert descriptor["variant"] == "asap7"
    assert descriptor["views"][LIBRARY]["verilog"] == [
        str(root / models.model_relpath(m)) for m in pins
    ]
    sidecar = json.loads((root / "klt-pdk-sources.json").read_text())
    assert sidecar == {
        "schema_version": 1,
        "commits": {".": models.ASAP7_COMMIT, "asap7sc7p5t_28": models.CELLS_COMMIT},
        "inputs": {f"asap7sc7p5t_28/Verilog/{m.name}": m.sha256 for m in pins},
        "outputs": {
            "klt-pdk.json": hashlib.sha256(
                (root / "klt-pdk.json").read_bytes()
            ).hexdigest(),
            **{models.model_relpath(m): m.sha256 for m in pins},
        },
        "normalizations": {},
        "acquisition": {"repository": "The-OpenROAD-Project/asap7sc7p5t_28"},
    }
    assert sorted(p.name for p in root.iterdir()) == [
        "klt-pdk-sources.json",
        "klt-pdk.json",
        "libs",
    ]
    info = find_pdk(variant="asap7", root=report["root"])
    assert info["layout"] == "descriptor" and info["root"] == str(root)
    assert resolve_cell_models_for_cell_library(
        LIBRARY, ValueError, variant="asap7", root=report["root"]
    )[0] == [str(root / models.model_relpath(m)) for m in pins]


def test_populated_cache_returns_the_same_root_without_the_upstream(
    tmp_path, capsys, upstream, monkeypatch
):
    url, pins = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)

    def _never(*_args, **_kwargs):
        raise AssertionError("the upstream was contacted although the cache verifies")

    monkeypatch.setattr(models, "_fetch_url", _never)
    shutil.rmtree(Path(url.removeprefix("file://")))
    code, again, _ = _run_json(capsys, cache, "--from", url)
    assert code == 0
    assert again["root"] == first["root"] == str(models.model_root(cache))
    assert (again["cached"], again["fetched"]) == (5, 0)
    assert (
        [(m["path"], m["sha256"]) for m in again["models"]]
        == [(m["path"], m["sha256"]) for m in first["models"]]
        == [(models.model_relpath(p), p.sha256) for p in pins]
    )
    assert [m["status"] for m in again["models"]] == ["cached"] * 5
    assert not list(cache.glob(".asap7sc7p5t_rvt-tt-*.stage-*"))


def test_text_output_prints_the_root_then_each_model(tmp_path, capsys, upstream):
    url, pins = upstream
    assert _run(tmp_path / "cache", "--from", url) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines == [
        f"root: {models.model_root(tmp_path / 'cache')}",
        "variant: asap7",
        f"cell_library: {LIBRARY}",
        f"revision: {models.CELLS_COMMIT}",
        "models: 5 (5 fetched, 0 cached)",
        *(f"  {models.model_relpath(m)}  {m.sha256}  [fetched]" for m in pins),
    ]


@pytest.mark.parametrize("damage", ["changed", "missing"])
def test_damaged_cached_model_is_restored_and_verified(
    tmp_path, capsys, upstream, damage
):
    url, pins = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    invbuf = _verilog(first["root"]) / INVBUF
    if damage == "changed":
        # The revision and every recorded hash stay intact; only the bytes move.
        invbuf.write_bytes(b"module tampered; endmodule\n")
    else:
        invbuf.unlink()
    sidecar = (Path(first["root"]) / "klt-pdk-sources.json").read_bytes()
    assert models.verify_root(Path(first["root"]), pins) == [
        models.model_relpath(pins[1])
    ]
    code, repaired, _ = _run_json(capsys, cache, "--from", url)
    assert code == 0 and repaired["root"] == first["root"]
    assert (repaired["cached"], repaired["fetched"]) == (4, 1)
    assert [m["status"] for m in repaired["models"]] == [
        "cached",
        "fetched",
        "cached",
        "cached",
        "cached",
    ]
    assert invbuf.read_bytes() == _model_bytes(pins[1])
    assert models.verify_root(Path(repaired["root"]), pins) == []
    assert (Path(repaired["root"]) / "klt-pdk-sources.json").read_bytes() == sidecar


def test_damaged_descriptor_is_restored_from_the_intact_models(
    tmp_path, capsys, upstream, monkeypatch
):
    url, pins = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    (Path(first["root"]) / "klt-pdk.json").write_text("{}")
    monkeypatch.setattr(
        models, "_fetch_url", lambda *_: pytest.fail("no model needs fetching")
    )
    code, repaired, _ = _run_json(capsys, cache, "--from", url)
    assert code == 0 and (repaired["cached"], repaired["fetched"]) == (5, 0)
    assert load_descriptor(repaired["root"])["views"][LIBRARY]["verilog"] == [
        str(Path(repaired["root"]) / models.model_relpath(m)) for m in pins
    ]


# --- failures name the file and publish nothing ------------------------------


def test_repair_that_cannot_succeed_names_the_file_and_returns_no_root(
    tmp_path, capsys, upstream
):
    url, _ = upstream
    cache = tmp_path / "cache"
    _, first, _ = _run_json(capsys, cache, "--from", url)
    tampered = b"module tampered; endmodule\n"
    invbuf = _verilog(first["root"]) / INVBUF
    invbuf.write_bytes(tampered)
    code, error, captured = _run_json(capsys, cache, "--from", UNREACHABLE)
    assert code == 1 and captured.out == ""
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": f"cannot fetch {INVBUF}: ECONNREFUSED",
        "code": "asap7_model_fetch_failed",
        "file": INVBUF,
        "reason": "ECONNREFUSED",
    }
    # The damaged root is left as found, never returned, never half-rewritten.
    assert invbuf.read_bytes() == tampered
    assert not list(cache.glob(".asap7sc7p5t_rvt-tt-*.replaced-*"))


def test_upstream_serving_other_bytes_is_rejected_without_publishing(
    tmp_path, capsys, upstream
):
    url, pins = upstream
    # A mirror whose INVBUF differs from the pin while the other four match.
    mirror = tmp_path / "mirror"
    shutil.copytree(url.removeprefix("file://"), mirror)
    other = b"module other; endmodule\n"
    (mirror / INVBUF).write_bytes(other)
    cache = tmp_path / "cache"
    code, error, captured = _run_json(capsys, cache, "--from", mirror.as_uri())
    assert code == 1 and captured.out == ""
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": (
            f"{INVBUF}: fetched bytes do not match the pinned SHA-256 "
            f"(expected {pins[1].sha256}, got {hashlib.sha256(other).hexdigest()})"
        ),
        "code": "asap7_model_digest_mismatch",
        "file": INVBUF,
        "expected": pins[1].sha256,
        "actual": hashlib.sha256(other).hexdigest(),
    }
    # Not even the models that matched before the failing one are published.
    assert not models.model_root(cache).exists()
    assert list((cache / "pdk-models").iterdir()) == []


def test_bad_initial_download_publishes_no_partial_root(tmp_path, capsys, upstream):
    url, _ = upstream
    (Path(url.removeprefix("file://")) / SEQ).unlink()
    cache = tmp_path / "cache"
    code, error, captured = _run_json(capsys, cache, "--from", url)
    assert code == 1 and captured.out == ""
    assert error["error"] == {
        "command": "pdk asap7-models",
        "message": f"cannot fetch {SEQ}: ENOENT",
        "code": "asap7_model_fetch_failed",
        "file": SEQ,
        "reason": "ENOENT",
    }
    assert not models.model_root(cache).exists()
    assert list((cache / "pdk-models").iterdir()) == []


def test_bad_source_is_a_usage_error(tmp_path, capsys):
    cache = tmp_path / "cache"
    code, error, captured = _run_json(capsys, cache, "--from", "ftp://example.invalid")
    assert code == 2 and captured.out == ""
    assert error["error"]["code"] == "asap7_models_bad_source"
    assert not cache.exists()


def test_fetch_failure_names_the_file_without_the_host_path(tmp_path, monkeypatch):
    def _fail(url: str, timeout: float) -> bytes:
        raise urllib.error.URLError(FileNotFoundError(2, "gone", url))

    monkeypatch.setattr(models, "_fetch_url", _fail)
    with pytest.raises(models.Asap7ModelsError) as exc_info:
        acquire_asap7_models(cache_dir=tmp_path / "cache")
    assert exc_info.value.code == "asap7_model_fetch_failed"
    assert exc_info.value.details == {
        "file": models.PINNED_MODELS[0].name,
        "reason": "ENOENT",
    }
    assert str(tmp_path) not in str(exc_info.value)
    assert models.DEFAULT_URL_BASE not in str(exc_info.value)


def test_oversized_download_is_refused(tmp_path, monkeypatch):
    oversized = b"\0" * (models.MAX_MODEL_BYTES + 1)
    monkeypatch.setattr(models, "_fetch_url", lambda url, timeout: oversized)
    with pytest.raises(models.Asap7ModelsError) as exc_info:
        acquire_asap7_models(cache_dir=tmp_path / "cache")
    assert exc_info.value.code == "asap7_model_fetch_failed"
    assert exc_info.value.details == {
        "file": models.PINNED_MODELS[0].name,
        "reason": "too_large",
    }
    assert not models.model_root(tmp_path / "cache").exists()


# --- the downstream interface, from a separate project ------------------------


def _write_project(project: Path, root: str, *, vectors: str = BENCH) -> Path:
    project.mkdir()
    (project / "nand2_gate.v").write_text(GATE_NETLIST)
    (project / "tb_nand2.v").write_text(vectors)
    subprocess.run(["git", "init", "-q", str(project)], check=True)
    request = project / "request.json"
    request.write_text(
        json.dumps(
            {
                "schema": "klt.functional_verification.request/1",
                "engine": "icarus",
                "sources": ["nand2_gate.v", "tb_nand2.v"],
                "hdl_toplevel": "nand2_gate",
                "testbench": {
                    "verilog_top": "tb_nand2",
                    "pass_marker": "PASS",
                    "fail_marker": "FAIL",
                },
                "pdk": {"variant": "asap7", "root": root, "cell_library": LIBRARY},
            }
        )
    )
    return request


def _acquire(tmp_path, capsys, upstream) -> tuple[list[PinnedModel], str]:
    url, pins = upstream
    code, acquired, _ = _run_json(capsys, tmp_path / "cache", "--from", url)
    assert code == 0
    return list(pins), acquired["root"]


@SKIP_NO_ICARUS
def test_gate_level_request_resolves_the_models_from_a_separate_project(
    tmp_path, capsys, upstream, monkeypatch
):
    pins, root = _acquire(tmp_path, capsys, upstream)
    _write_project(tmp_path / "chip-block", root)
    monkeypatch.chdir(tmp_path / "chip-block")

    code = main(["functional-verification", "request.json", "--format", "json"])
    report = json.loads(capsys.readouterr().out)

    assert code == 0 and report["status"] == "pass"
    assert (report["test_count"], report["passed_count"]) == (1, 1)
    assert report["tests"][0]["name"] == "tb_nand2"
    sources = report["environment"]["sources"]
    assert sources[:5] == [
        {"path": None, "scope": "external", "sha256": pin.sha256} for pin in pins
    ]
    assert [s["path"] for s in sources[5:]] == ["nand2_gate.v", "tb_nand2.v"]
    # Nothing from the shared root was copied into the project.
    assert not list((tmp_path / "chip-block").rglob("asap7sc7p5t_*.v"))


@SKIP_NO_ICARUS
def test_same_harness_fails_when_one_vector_expects_the_wrong_output(
    tmp_path, capsys, upstream, monkeypatch
):
    pins, root = _acquire(tmp_path, capsys, upstream)
    _write_project(
        tmp_path / "chip-block", root, vectors=BENCH.replace("check(1);", "check(0);")
    )
    monkeypatch.chdir(tmp_path / "chip-block")

    code = main(["functional-verification", "request.json", "--format", "json"])
    report = json.loads(capsys.readouterr().out)

    assert code == 3 and report["status"] == "fail"
    assert report["tests"][0]["error_type"] == "VerilogBenchFailure"
    assert "fail_marker" in report["tests"][0]["error_message"]
    assert [s["sha256"] for s in report["environment"]["sources"][:5]] == [
        pin.sha256 for pin in pins
    ]
