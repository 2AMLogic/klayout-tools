"""``provenance.pdk`` on a gate-level functional-verification report (#9591).

A ``request.pdk`` block (or ``--pdk``/``--pdk-root``) resolves the install the
behavioural cell models come from (issue #5782). The report names that install
in the shared ``provenance.pdk`` ``{name, source, version}`` block ``klt drc``
and ``klt sta`` emit, built from the *same* ``find_pdk`` resolution the models
came from -- never a second lookup that could land on a different install.
With no pdk input nothing was resolved and the field stays ``null``.

No simulator needed: the cocotb runner and the Verilog-bench runner are
stubbed, the convention ``tests/test_functional_verification.py`` uses. The
resolver-unit and composition cases live in
``tests/test_functional_verification_pdk.py`` (kept under the file-size
ratchet, hence this sibling file).
"""

from __future__ import annotations

import hashlib
import json

import pytest

from helpers.pdk_install_fixtures import make_install as _make_install
from helpers.pdk_install_fixtures import (
    pdk_isolation_with_home as pdk_isolation_with_home,
)
from klayout_tools import functional_verification as fv
from klayout_tools import pdk, pdk_cell_models
from klayout_tools._provenance import build_provenance
from klayout_tools.pdk_compat import OPEN_PDKS_PIN
from test_functional_verification import (
    _RESULTS_XML_WITH_SKIP,
    _base_request,
    _FakeRunner,
    _setup_inputs,
    _stub_runner,
    _write_request,
)
from test_functional_verification_pdk import _make_verilog_view

pytestmark = pytest.mark.usefixtures("pdk_isolation_with_home")

CELL_LIBRARY = "sky130_fd_sc_hd"
#: The declared open_pdks pin, so the shared formatter reads the install as
#: compatible and emits no ``compatibility`` key (``test_stale_install_...``
#: covers the other case).
SOURCES_STAMP = f"open_pdks {OPEN_PDKS_PIN}"
NETLIST = b"module gcd(input a, output y); assign y = a; endmodule\n"


@pytest.fixture
def work(tmp_path, monkeypatch):
    """A request directory beside a stamped one-variant install that ships the
    gate models, with a stubbed cocotb runner that lets a run finish."""
    variant_dir = _make_install(
        tmp_path / "install", "sky130A", sources=SOURCES_STAMP, assets=("libs_ref",)
    )
    _make_verilog_view(variant_dir, CELL_LIBRARY)
    _setup_inputs(tmp_path)
    _stub_runner(monkeypatch, _FakeRunner(_RESULTS_XML_WITH_SKIP))
    return tmp_path


def _pdk_block(work, **members):
    return {
        "variant": "sky130A",
        "root": str(work / "install"),
        "cell_library": CELL_LIBRARY,
        **members,
    }


def _assert_names_the_install(report, work):
    """``provenance.pdk`` is the block ``klt drc`` emits for this install --
    the shared formatter's whole output, additive fields included -- and its
    ``{name, source, version}`` core is what a pin-checking consumer reads."""
    block = report["provenance"]["pdk"]
    install = pdk.find_pdk(variant="sky130A", root=str(work / "install"))
    assert block == build_provenance(pdk=install)["pdk"]
    assert {key: block[key] for key in ("name", "source", "version")} == {
        "name": "sky130A",
        "source": "--pdk-root flag",
        "version": SOURCES_STAMP,
    }


def _run(work, doc, **kwargs):
    request = _write_request(work / "request.json", doc)
    return fv.run_functional_verification(request, **kwargs)


# every path that resolves a pdk block


def test_rtl_run_names_the_install(work):
    report = _run(work, _base_request(pdk=_pdk_block(work)))

    _assert_names_the_install(report, work)
    # The verb still resolves no deck, and only the PDK is newly named.
    assert report["provenance"]["deck"] is None


def test_verilog_top_run_names_the_install(work, monkeypatch):
    (work / "tb.v").write_text("module tb; endmodule\n")
    monkeypatch.setattr(fv, "_run_verilog_top", lambda *a, **kw: {"environment": {}})
    doc = {
        "engine": "icarus",
        "hdl_toplevel": "gcd",
        "sources": ["gcd.v", "tb.v"],
        "testbench": {"verilog_top": "tb"},
        "pdk": _pdk_block(work),
    }

    report = _run(work, doc)

    _assert_names_the_install(report, work)


def test_from_synthesize_run_names_the_install(work):
    (work / "gcd_synth.v").write_bytes(NETLIST)
    (work / "report.json").write_text(
        json.dumps(
            {
                "hdl_toplevel": "gcd",
                "netlist_path": str(work / "gcd_synth.v"),
                "netlist_sha256": hashlib.sha256(NETLIST).hexdigest(),
                "provenance": {"deck": {"name": f"{CELL_LIBRARY}__tt_025C_1v80"}},
            }
        )
    )
    doc = _base_request(
        options={"from_synthesize": {"report": "report.json"}},
        pdk=_pdk_block(work),
    )

    report = _run(work, doc)

    assert report["from_synthesize"]["hash_check"]["match"] is True
    assert report["provenance"]["input"] is None
    _assert_names_the_install(report, work)


def test_run_without_pdk_input_keeps_provenance_pdk_null(work):
    report = _run(work, _base_request())

    assert report["provenance"]["pdk"] is None


# which install, and how it was found


@pytest.mark.parametrize(
    ("how", "source"),
    [("flag", "--pdk-root flag"), ("env", "PDK_ROOT environment variable")],
)
def test_source_is_the_resolvers_own_label(work, monkeypatch, how, source):
    """No ``root`` in the block: the install is pinned by the CLI flag or found
    by the search order, and ``source`` says which -- the label ``find_pdk``
    reports, path-free."""
    doc = _base_request(pdk={"cell_library": CELL_LIBRARY})
    kwargs: dict[str, str] = {}
    if how == "flag":
        kwargs["pdk_root"] = str(work / "install")
    else:
        monkeypatch.setenv("PDK_ROOT", str(work / "install"))

    report = _run(work, doc, **kwargs)

    assert report["provenance"]["pdk"]["source"] == source
    assert report["provenance"]["pdk"]["name"] == "sky130A"


def test_provenance_pdk_leaks_no_install_root(work):
    report = _run(work, _base_request(pdk=_pdk_block(work)))

    assert str(work) not in json.dumps(report["provenance"])


def test_additive_fields_ride_along_as_klt_drc_emits_them(work):
    """The block is the shared formatter's, fed the resolver's own dict -- a
    ``.fetched-commit`` record surfaces ``commit`` exactly as it does for
    ``klt drc``, not a re-projected ``{name, source, version}``."""
    commit = "0123456789abcdef0123456789abcdef01234567"
    (work / "install" / "sky130A" / ".fetched-commit").write_text(commit + "\n")

    report = _run(work, _base_request(pdk=_pdk_block(work)))

    assert report["provenance"]["pdk"]["commit"] == commit


def test_stale_install_surfaces_the_compatibility_mismatch(work):
    """A consumer pinning a PDK revision reads the stamp off ``version`` and
    gets the formatter's ``compatibility`` verdict beside it when the install
    is not the declared open_pdks pin."""
    (work / "install" / "sky130A" / "SOURCES").write_text("open_pdks abc123\n")

    report = _run(work, _base_request(pdk=_pdk_block(work)))

    block = report["provenance"]["pdk"]
    assert block["version"] == "open_pdks abc123"
    assert block["compatibility"]["status"] == "mismatch"


def test_provenance_pdk_reuses_the_resolution_the_models_came_from(work, monkeypatch):
    """One ``find_pdk`` lookup per run: a second one in the report builder
    could land on a different install than the one whose models ran."""
    real = pdk.find_pdk
    calls: list[dict] = []

    def counting(**kwargs):
        calls.append(kwargs)
        return real(**kwargs)

    monkeypatch.setattr(pdk, "find_pdk", counting)
    monkeypatch.setattr(pdk_cell_models, "find_pdk", counting)

    report = _run(work, _base_request(pdk=_pdk_block(work)))

    assert len(calls) == 1
    assert report["provenance"]["pdk"]["version"] == SOURCES_STAMP
