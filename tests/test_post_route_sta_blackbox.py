"""LEF-less ``request.macros`` entries: untimed black boxes (issue #5707).

The ``klt sta`` end-to-end tests for the black-box declaration live here,
plus the ``missing_lef_master_hint`` black-box-form test that used to sit
in ``tests/test_macros.py``. The tests import the shared request/stub
helpers from ``tests.test_post_route_sta`` unchanged, and live in their
own module so neither source test file grows past its per-file size
ceiling (the ratchet gating every PR). Validation-side unit tests for the
shared macros surface stay in ``tests/test_macros.py``; the black-box
validator's own unit tests (issue #6792) live here, because
``_macros_blackbox.py``'s surface is this module's and ``tests/test_macros.py``
is size-baselined.
"""

from __future__ import annotations

import pytest

from helpers.pdk_install_fixtures import isolate_pdk_search_space as _isolate_pdk
from klayout_tools import macros as macro_spec
from klayout_tools.post_route_sta import PostRouteStaError, run_sta
from test_post_route_sta import (
    _make_pdk_install,
    _setup_success_env,
    _setup_verilog_success_env,
    _sta_script_text,
    _stub_openroad_multi_corner,
    _stub_openroad_success,
    _verilog_base_request,
    _write,
    _write_macro_files,
    _write_request,
)

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def test_missing_lef_master_hint_names_blackbox_form_only_when_asked():
    text = "[ERROR ORD-2013] instance u_m LEF master mystery not found."
    assert '{"cell": "mystery"}' not in macro_spec.missing_lef_master_hint(text)
    hint = macro_spec.missing_lef_master_hint(text, blackbox_form=True)
    assert '{"cell": "mystery"}' in hint
    assert "excluded" in hint


def test_lefless_macro_links_as_blackbox_in_verilog_mode(tmp_path, monkeypatch):
    """`{"cell": ...}` alone gets a generated stub LEF read before
    `link_design`, and is listed in `blackboxed_cells`."""
    request_path = _setup_verilog_success_env(
        tmp_path, monkeypatch, macros=[{"cell": "mystery"}]
    )
    _stub_openroad_success(monkeypatch)

    report = run_sta(request_path)

    text = _sta_script_text(tmp_path)
    lines = text.splitlines()
    stub_index = next(
        i
        for i, line in enumerate(lines)
        if line.endswith(".lef") and "blackbox_" in line
    )
    link_index = next(
        i for i, line in enumerate(lines) if line.startswith("link_design ")
    )
    assert stub_index < link_index
    stub_path = lines[stub_index].split(" ", 1)[1]
    with open(stub_path, encoding="utf-8") as handle:
        stub = handle.read()
    assert "MACRO mystery" in stub and "END mystery" in stub
    assert report["blackboxed_cells"] == [{"cell": "mystery"}]
    assert report["macros"][0]["lef"] is None
    assert report["macros"][0]["lib"] is None


def test_blackboxed_cells_always_present_and_empty_without_macros(
    tmp_path, monkeypatch
):
    request_path = _setup_verilog_success_env(tmp_path, monkeypatch)
    _stub_openroad_success(monkeypatch)

    report = run_sta(request_path)

    assert report["blackboxed_cells"] == []
    lines = _sta_script_text(tmp_path).splitlines()
    assert len([line for line in lines if line.startswith("read_lef ")]) == 2


def test_lefless_macro_mixes_with_lef_entries(tmp_path, monkeypatch):
    _write_macro_files(tmp_path)
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        macros=[{"lef": "sram_8x8.lef"}, {"cell": "mystery"}],
    )
    _stub_openroad_success(monkeypatch)

    report = run_sta(request_path)

    assert report["blackboxed_cells"] == [{"cell": "mystery"}]
    assert [m["cell"] for m in report["macros"]] == ["sram_8x8", "mystery"]


def test_lefless_macro_rejected_in_def_mode(tmp_path, monkeypatch):
    request_path = _setup_success_env(
        tmp_path, monkeypatch, macros=[{"cell": "mystery"}]
    )
    with pytest.raises(
        PostRouteStaError, match=r"macros\[0\]\.lef is required in def mode"
    ):
        run_sta(request_path)


def test_lefless_macro_with_lib_rejected(tmp_path, monkeypatch):
    _write_macro_files(tmp_path)
    request_path = _setup_verilog_success_env(
        tmp_path,
        monkeypatch,
        macros=[{"cell": "mystery", "lib": {"default": "sram_8x8_tt.lib"}}],
    )
    with pytest.raises(
        PostRouteStaError, match=r"macros\[0\]\.lib is not allowed without"
    ):
        run_sta(request_path)


def test_macro_without_lef_or_cell_rejected_in_verilog_mode(tmp_path, monkeypatch):
    request_path = _setup_verilog_success_env(tmp_path, monkeypatch, macros=[{}])
    with pytest.raises(PostRouteStaError, match=r"macros\[0\]\.lef is required"):
        run_sta(request_path)


class _Err(Exception):
    """Stands in for each verb's own `*Error` class -- the validator is
    deliberately error-class-agnostic (issue #6792's whitespace check rides
    the same `validate_blackbox_entry` path the verb errors ride)."""


@pytest.mark.parametrize(
    "cell",
    ["my cell", "my\tcell", "mystery\n", "x\nMACRO evil\nEND evil", "   "],
)
def test_lefless_cell_with_whitespace_is_rejected(tmp_path, cell):
    """A LEF-less `cell` is written verbatim into the generated stub LEF
    (issue #6792): any whitespace character would break the `MACRO`
    statement, so the request is rejected at validation time with the
    indexed field named, not later as an OpenROAD parse error about a LEF
    `klt` itself generated."""
    with pytest.raises(_Err, match=r"request\.macros\[1\]\.cell"):
        macro_spec.validate_macros(
            [{"cell": "mystery"}, {"cell": cell}],
            str(tmp_path),
            error_cls=_Err,
            allow_blackbox=True,
        )


@pytest.mark.parametrize("cell", ["_ram$2", "a.b"])
def test_lefless_cell_non_simple_identifier_survives_verbatim(tmp_path, cell):
    """Only whitespace is rejected (issue #6792): `_ram$2` is a legitimate
    macro name, and `a.b` -- not a simple Verilog identifier -- still reads
    back from the stub LEF as a cell of that name and resolves through
    Verilog's escaped form (`test_escaped_identifier_blackbox_module_is_matched`)."""
    macros = macro_spec.validate_macros(
        [{"cell": cell}], str(tmp_path), error_cls=_Err, allow_blackbox=True
    )
    assert macros[0]["cell"] == cell


@pytest.mark.parametrize("entry", [{}, {"cell": ""}, {"cell": 7}])
def test_lefless_cell_missing_empty_or_non_string_keeps_lef_diagnostic(tmp_path, entry):
    with pytest.raises(_Err, match=r"request\.macros\[0\]\.lef is required"):
        macro_spec.validate_macros(
            [entry], str(tmp_path), error_cls=_Err, allow_blackbox=True
        )


def test_blackboxed_cells_hoisted_on_multi_corner_response(tmp_path, monkeypatch):
    corners = ("tt_025C_1v80", "ss_100C_1v60")
    _isolate_pdk(monkeypatch, tmp_path)
    install_root = tmp_path / "install"
    for corner in corners:
        _make_pdk_install(install_root, "sky130A", corner=corner)
    monkeypatch.setenv("PDK_ROOT", str(install_root))
    _write(tmp_path / "top.v", "module top(input clk); endmodule\n")
    request = _verilog_base_request(macros=[{"cell": "mystery"}])
    request["pdk"] = {"cell_library": "sky130_fd_sc_hd", "corners": list(corners)}
    request_path = _write_request(tmp_path / "request.json", request)
    _stub_openroad_multi_corner(monkeypatch)

    report = run_sta(request_path)

    assert report["blackboxed_cells"] == [{"cell": "mystery"}]
    assert all("blackboxed_cells" not in entry for entry in report["corners"])
