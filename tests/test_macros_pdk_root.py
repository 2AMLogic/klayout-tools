"""Tests for ``$PDK_ROOT`` expansion and unset-``$VAR`` errors in ``request.macros``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import macros as macro_spec
from klayout_tools import pdk as pdk_module
from klayout_tools.cli import main
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from klayout_tools.synthesize import SynthesizeError, run_synthesize
from test_macros import _write_macro_lef, _write_macro_lib
from test_post_route_sta import _base_request as _sta_base_request
from test_post_route_sta import _make_pdk_install as _sta_make_pdk
from test_post_route_sta import _stub_openroad_multi_corner as _sta_stub_multi
from test_post_route_sta import _stub_openroad_success as _sta_stub_openroad
from test_synthesize import _GCD_RTL, _MACRO_MODULE_STATS
from test_synthesize import _base_request as _synth_base_request
from test_synthesize import _make_pdk_install as _synth_make_pdk
from test_synthesize import _stub_yosys_success as _synth_stub_yosys

pytestmark = pytest.mark.usefixtures("real_build_identity_git")

_MACRO_DIR = "sky130A/libs.ref/sram_macros"
_CORNER_TT = "tt_025C_1v80"
_CORNER_SS = "ss_100C_1v60"
_BB_TEXT = "(* blackbox *)\nmodule sram_8x8 (D, Q);\ninput D;\noutput Q;\nendmodule\n"


class _Err(Exception):
    pass


def _populate_pdk_macros(
    root: Path,
    *,
    cell: str = "sram_8x8",
    subdir: str = _MACRO_DIR,
    corners: tuple[str, ...] = (_CORNER_TT,),
) -> dict[str, Path]:
    base = root / subdir
    for sub in ("lef", "lib", "gds", "verilog"):
        (base / sub).mkdir(parents=True, exist_ok=True)
    lef = _write_macro_lef(base / "lef" / f"{cell}.lef", cell)
    libs = {
        c: _write_macro_lib(base / "lib" / f"{cell}_{c}.lib", cell) for c in corners
    }
    gds = base / "gds" / f"{cell}.gds"
    gds.write_bytes(b"\x00\x06\x00\x02\x02\x58")
    bb = base / "verilog" / f"{cell}_bb.v"
    bb.write_text(
        f"(* blackbox *)\nmodule {cell} (D, Q);\ninput D;\noutput Q;\nendmodule\n",
        encoding="utf-8",
    )
    return {
        "lef": lef,
        "gds": gds,
        "bb": bb,
        **{f"lib:{k}": v for k, v in libs.items()},
    }


def _token_entry(
    *,
    prefix: str = "$PDK_ROOT",
    lib_key: str = "lib",
    corners: tuple[str, ...] = (_CORNER_TT,),
    include_bb: bool = True,
    include_lib: bool = True,
    extra: dict | None = None,
) -> dict:
    entry: dict = {
        "cell": "sram_8x8",
        "lef": f"{prefix}/{_MACRO_DIR}/lef/sram_8x8.lef",
        "gds": f"{prefix}/{_MACRO_DIR}/gds/sram_8x8.gds",
    }
    if include_lib:
        entry[lib_key] = {
            c: f"{prefix}/{_MACRO_DIR}/lib/sram_8x8_{c}.lib" for c in corners
        }
    if include_bb:
        entry["verilog_blackbox"] = f"{prefix}/{_MACRO_DIR}/verilog/sram_8x8_bb.v"
    if extra:
        entry.update(extra)
    return entry


def _write_json(path: Path, payload: dict) -> str:
    path.write_text(json.dumps(payload), encoding="utf-8")
    return str(path)


def _wire_pdk_mode(tmp_path: Path, monkeypatch, pdk_root: Path, make_pdk, mode: str):
    if mode == "find_pdk_fallback":
        empty = tmp_path / "empty_store"
        (empty / "aaa_empty" / "libs.tech").mkdir(parents=True)
        monkeypatch.setattr(pdk_module, "STORE_DIRS", [str(empty), str(pdk_root)])
    elif mode == "conflict":
        wrong = tmp_path / "wrong_pdk"
        make_pdk(wrong, "sky130A")
        _populate_pdk_macros(wrong, cell="wrong_macro")
        monkeypatch.setenv("PDK_ROOT", str(wrong))


@pytest.mark.parametrize("prefix", ["$PDK_ROOT", "${PDK_ROOT}"])
@pytest.mark.parametrize("lib_key", ["lib", "liberty"])
def test_validate_macros_expands_pdk_root_tokens_with_env_unset(
    tmp_path, monkeypatch, prefix, lib_key
):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    pdk_root = tmp_path / "pdk"
    files = _populate_pdk_macros(pdk_root)

    (macro,) = macro_spec.validate_macros(
        [_token_entry(prefix=prefix, lib_key=lib_key)],
        str(tmp_path),
        error_cls=_Err,
        pdk_root=str(pdk_root),
    )

    assert macro["lef"] == str(files["lef"])
    assert macro["lib"] == {_CORNER_TT: str(files[f"lib:{_CORNER_TT}"])}
    assert macro["gds"] == str(files["gds"])
    assert macro["verilog_blackbox"] == str(files["bb"])


@pytest.mark.parametrize("prefix", ["$PDK_ROOT", "$PDK_ROOT/", "${PDK_ROOT}//"])
@pytest.mark.parametrize("install_name", ["pdk", "workspace$RUN/pdk"])
def test_macro_token_keeps_literal_install_root(
    tmp_path, monkeypatch, prefix, install_name
):
    monkeypatch.delenv("RUN", raising=False)
    monkeypatch.setenv("VARIANT", "/sky130A")
    root = tmp_path / install_name
    files = _populate_pdk_macros(root)
    entry = _token_entry(prefix=prefix)
    entry["lef"] = entry["lef"].replace("sky130A", "${VARIANT}")
    (macro,) = macro_spec.validate_macros(
        [entry], str(tmp_path), error_cls=_Err, pdk_root=str(root)
    )
    assert macro["lef"] == str(files["lef"])
    assert macro["verilog_blackbox"] == str(files["bb"])
    assert macro["gds"] == str(files["gds"])
    assert macro["lib"] == {_CORNER_TT: str(files[f"lib:{_CORNER_TT}"])}

    monkeypatch.delenv("VARIANT")
    with pytest.raises(
        _Err, match=r"macros\[0\]\.lef.*unset environment variable \$VARIANT"
    ):
        macro_spec.validate_macros(
            [entry], str(tmp_path), error_cls=_Err, pdk_root=str(root)
        )


def test_validate_macros_selected_pdk_root_beats_conflicting_env(tmp_path, monkeypatch):
    env_pdk = tmp_path / "env_pdk"
    selected_pdk = tmp_path / "selected_pdk"
    _populate_pdk_macros(env_pdk, cell="wrong_macro")
    files = _populate_pdk_macros(selected_pdk, cell="sram_8x8")
    monkeypatch.setenv("PDK_ROOT", str(env_pdk))

    (macro,) = macro_spec.validate_macros(
        [_token_entry()], str(tmp_path), error_cls=_Err, pdk_root=str(selected_pdk)
    )

    assert macro["lef"] == str(files["lef"])
    assert macro["gds"] == str(files["gds"])
    assert macro["verilog_blackbox"] == str(files["bb"])


@pytest.mark.parametrize(
    ("entry_factory", "expected_field", "expected_var"),
    [
        (
            lambda p: {"lef": "$MISSING_LEF/sram.lef"},
            r"request\.macros\[0\]\.lef",
            r"\$MISSING_LEF",
        ),
        (
            lambda p: {"lef": "${MISSING_BRACED}/sram.lef"},
            r"request\.macros\[0\]\.lef",
            r"\$MISSING_BRACED",
        ),
        (
            lambda p: {"lef": "$PDK_ROOT_EXTRA/sram.lef"},
            r"request\.macros\[0\]\.lef",
            r"\$PDK_ROOT_EXTRA",
        ),
        (
            lambda p: {"lef": str(p), "lib": {_CORNER_TT: "$MISSING_LIB/sram.lib"}},
            r"request\.macros\[0\]\.lib\['tt_025C_1v80'\]",
            r"\$MISSING_LIB",
        ),
        (
            lambda p: {
                "lef": str(p),
                "liberty": {"default": "${MISSING_LIBERTY}/sram.lib"},
            },
            r"request\.macros\[0\]\.liberty\['default'\]",
            r"\$MISSING_LIBERTY",
        ),
        (
            lambda p: {"lef": str(p), "gds": "${MISSING_GDS}/sram.gds"},
            r"request\.macros\[0\]\.gds",
            r"\$MISSING_GDS",
        ),
        (
            lambda p: {"lef": str(p), "verilog_blackbox": "$MISSING_BB/sram_bb.v"},
            r"request\.macros\[0\]\.verilog_blackbox",
            r"\$MISSING_BB",
        ),
    ],
)
def test_validate_macros_unset_vars_name_indexed_field_and_var(
    tmp_path, monkeypatch, entry_factory, expected_field, expected_var
):
    for var in (
        "MISSING_LEF",
        "MISSING_BRACED",
        "PDK_ROOT_EXTRA",
        "MISSING_LIB",
        "MISSING_LIBERTY",
        "MISSING_GDS",
        "MISSING_BB",
    ):
        monkeypatch.delenv(var, raising=False)
    lef = _write_macro_lef(tmp_path / "m.lef")

    with pytest.raises(
        _Err,
        match=f"{expected_field}.*unset environment variable {expected_var}",
    ):
        macro_spec.validate_macros(
            [entry_factory(lef)],
            str(tmp_path),
            error_cls=_Err,
            pdk_root=str(tmp_path / "pdk"),
        )


def test_validate_macros_without_pdk_root_reports_unset_pdk_root(tmp_path, monkeypatch):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    with pytest.raises(
        _Err,
        match=r"request\.macros\[0\]\.lef.*unset environment variable \$PDK_ROOT",
    ):
        macro_spec.validate_macros(
            [{"lef": "$PDK_ROOT/sky130A/sram.lef"}], str(tmp_path), error_cls=_Err
        )


def test_validate_macros_preserves_abs_relative_and_exported_vars(
    tmp_path, monkeypatch
):
    rel_dir, abs_dir, exp_dir = (tmp_path / n for n in ("rel", "abs", "exported"))
    for d in (rel_dir, abs_dir, exp_dir):
        d.mkdir()
    lef = _write_macro_lef(rel_dir / "m.lef")
    lib = _write_macro_lib(abs_dir / "m.lib")
    gds = exp_dir / "m.gds"
    gds.write_bytes(b"\x00")
    bb = exp_dir / "m_bb.v"
    bb.write_text(_BB_TEXT, encoding="utf-8")
    monkeypatch.setenv("KLT_TEST_MACRO_DIR", str(exp_dir))

    (macro,) = macro_spec.validate_macros(
        [
            {
                "lef": "rel/m.lef",
                "lib": {_CORNER_TT: str(lib)},
                "gds": "$KLT_TEST_MACRO_DIR/m.gds",
                "verilog_blackbox": "${KLT_TEST_MACRO_DIR}/m_bb.v",
            }
        ],
        str(tmp_path),
        error_cls=_Err,
    )

    assert (macro["lef"], macro["lib"], macro["gds"], macro["verilog_blackbox"]) == (
        str(lef),
        {_CORNER_TT: str(lib)},
        str(gds),
        str(bb),
    )


def _setup_synth_env(
    tmp_path: Path, monkeypatch, macros: list[dict], *, mode: str, pdk_name: str = "pdk"
):
    (tmp_path / ".git").mkdir(exist_ok=True)
    _isolate_pdk(monkeypatch, tmp_path)
    pdk_root = tmp_path / pdk_name
    _synth_make_pdk(pdk_root, "sky130A")
    files = _populate_pdk_macros(pdk_root)
    _wire_pdk_mode(tmp_path, monkeypatch, pdk_root, _synth_make_pdk, mode)
    (tmp_path / "gcd.v").write_text(_GCD_RTL, encoding="utf-8")
    req = _synth_base_request()
    req["macros"] = macros
    return _write_json(tmp_path / "request.json", req), pdk_root, files


@pytest.mark.parametrize("mode", ["explicit", "find_pdk_fallback", "conflict"])
@pytest.mark.parametrize("lib_key", ["lib", "liberty"])
def test_synthesize_resolves_pdk_root_macro_paths(tmp_path, monkeypatch, mode, lib_key):
    req_path, pdk_root, files = _setup_synth_env(
        tmp_path, monkeypatch, [_token_entry(lib_key=lib_key)], mode=mode
    )
    _synth_stub_yosys(monkeypatch, module_stats=_MACRO_MODULE_STATS)

    kwargs = {"pdk_root": str(pdk_root)} if mode in ("explicit", "conflict") else {}
    report = run_synthesize(req_path, **kwargs)

    m = report["macros"][0]
    assert m["cell"] == "sram_8x8"
    assert m["lef"]["path"] == str(files["lef"].relative_to(tmp_path))
    assert m["lib"][_CORNER_TT]["path"] == str(
        files[f"lib:{_CORNER_TT}"].relative_to(tmp_path)
    )
    assert m["gds"]["path"] == str(files["gds"].relative_to(tmp_path))
    assert m["verilog_blackbox"]["path"] == str(files["bb"].relative_to(tmp_path))


def test_synthesize_verilog_blackbox_only_and_unset_var_and_existing_forms(
    tmp_path, monkeypatch, capsys
):
    entry = _token_entry(include_lib=False)
    req_path, pdk_root, files = _setup_synth_env(
        tmp_path, monkeypatch, [entry], mode="explicit"
    )
    _synth_stub_yosys(monkeypatch, module_stats=_MACRO_MODULE_STATS)
    report = run_synthesize(req_path, pdk_root=str(pdk_root))
    assert report["macros"][0]["blackbox_source"] == "verilog_blackbox"
    assert report["macros"][0]["blackbox_path"]["path"] == str(
        files["bb"].relative_to(tmp_path)
    )

    monkeypatch.setenv("KLT_EXP_SYNTH", str(files["bb"].parent))
    mixed = json.loads(Path(req_path).read_text())
    mixed["macros"] = [
        {
            "lef": str(files["lef"]),
            "lib": {_CORNER_TT: str(files[f"lib:{_CORNER_TT}"].relative_to(tmp_path))},
            "verilog_blackbox": "$KLT_EXP_SYNTH/sram_8x8_bb.v",
        }
    ]
    _write_json(Path(req_path), mixed)
    mixed_report = run_synthesize(req_path, pdk_root=str(pdk_root))
    assert mixed_report["macros"][0]["cell"] == "sram_8x8"

    monkeypatch.delenv("UNSET_SYNTH_VAR", raising=False)
    bad = json.loads(Path(req_path).read_text())
    bad["macros"] = [{"lef": "${UNSET_SYNTH_VAR}/sram_8x8.lef"}]
    _write_json(Path(req_path), bad)
    with pytest.raises(
        SynthesizeError,
        match=r"request\.macros\[0\]\.lef.*unset environment variable \$UNSET_SYNTH",
    ):
        run_synthesize(req_path, pdk_root=str(pdk_root))
    assert (
        main(["synthesize", req_path, "--pdk-root", str(pdk_root), "--format", "json"])
        == 1
    )
    err = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "request.macros[0].lef" in err
    assert "unset environment variable $UNSET_SYNTH_VAR" in err


def _setup_sta_env(
    tmp_path: Path,
    monkeypatch,
    macros: list[dict],
    *,
    mode: str,
    corners: list[str] | None = None,
    use_verilog: bool = False,
):
    _isolate_pdk(monkeypatch, tmp_path)
    pdk_root = tmp_path / "pdk"
    for corner in corners or [_CORNER_TT]:
        _sta_make_pdk(pdk_root, "sky130A", corner=corner)
    files = _populate_pdk_macros(pdk_root, corners=tuple(corners or [_CORNER_TT]))
    _wire_pdk_mode(tmp_path, monkeypatch, pdk_root, _sta_make_pdk, mode)
    req = _sta_base_request(macros=macros)
    if use_verilog:
        (tmp_path / "top.v").write_text("module top(input clk); endmodule\n")
        req.pop("def")
        req.update({"verilog": "top.v", "hdl_toplevel": "top"})
    else:
        (tmp_path / "top.def").write_text("# fake routed def\n")
    if corners is not None:
        req["pdk"] = {"cell_library": "sky130_fd_sc_hd", "corners": corners}
    return _write_json(tmp_path / "request.json", req), pdk_root, files


@pytest.mark.parametrize("mode", ["explicit", "find_pdk_fallback", "conflict"])
@pytest.mark.parametrize("lib_key", ["lib", "liberty"])
def test_sta_resolves_pdk_root_macro_paths(tmp_path, monkeypatch, mode, lib_key):
    req_path, pdk_root, files = _setup_sta_env(
        tmp_path,
        monkeypatch,
        [_token_entry(lib_key=lib_key)],
        mode=mode,
        use_verilog=(mode == "explicit"),
    )
    _sta_stub_openroad(monkeypatch)

    kwargs = {"pdk_root": str(pdk_root)} if mode in ("explicit", "conflict") else {}
    report = run_sta(req_path, **kwargs)

    m = report["macros"][0]
    assert m["lef"] == str(files["lef"])
    assert m["lib"][_CORNER_TT] == str(files[f"lib:{_CORNER_TT}"])
    assert m["gds"] == str(files["gds"])
    assert m["verilog_blackbox"] == str(files["bb"])


def test_sta_multi_corner_existing_forms_and_unset_var_diagnostics(
    tmp_path, monkeypatch, capsys
):
    corners = [_CORNER_TT, _CORNER_SS]
    req_path, pdk_root, files = _setup_sta_env(
        tmp_path,
        monkeypatch,
        [_token_entry(corners=tuple(corners))],
        mode="explicit",
        corners=corners,
    )
    _sta_stub_multi(monkeypatch)

    report = run_sta(req_path, pdk_root=str(pdk_root))
    assert [c["corner"] for c in report["corners"]] == corners
    assert report["macros"][0]["lib"][_CORNER_SS] == str(files[f"lib:{_CORNER_SS}"])

    monkeypatch.setenv("KLT_EXP_STA", str(files["gds"].parent))
    mixed = json.loads(Path(req_path).read_text())
    mixed["macros"] = [
        {
            "lef": str(files["lef"].relative_to(tmp_path)),
            "lib": {"default": str(files[f"lib:{_CORNER_TT}"])},
            "gds": "$KLT_EXP_STA/sram_8x8.gds",
        }
    ]
    _write_json(Path(req_path), mixed)
    mixed_report = run_sta(req_path, pdk_root=str(pdk_root))
    assert mixed_report["macros"][0]["gds"] == str(files["gds"])

    monkeypatch.delenv("UNSET_STA_VAR", raising=False)
    bad = json.loads(Path(req_path).read_text())
    bad["macros"] = [{"lef": "$UNSET_STA_VAR/sram.lef"}]
    _write_json(Path(req_path), bad)
    with pytest.raises(
        PostRouteStaError,
        match=r"request\.macros\[0\]\.lef.*unset environment variable \$UNSET_STA_VAR",
    ):
        run_sta(req_path, pdk_root=str(pdk_root))
    assert main(["sta", req_path, "--pdk-root", str(pdk_root), "--format", "json"]) == 1
    err = json.loads(capsys.readouterr().err)["error"]["message"]
    assert "request.macros[0].lef" in err
    assert "unset environment variable $UNSET_STA_VAR" in err
