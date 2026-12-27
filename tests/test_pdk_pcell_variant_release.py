"""A previous draw can release its layout before or during the next draw."""

import gc

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import pdk_pcell_env
from klayout_tools.pdk_pcell import list_pdk_pcells
from test_gen_pdk_pcell import _write_package
from test_pdk_pcell_variant_env import _Toy
from test_pdk_pcell_variant_env import held as held
from test_pdk_pcell_variant_env import unset_option as unset_option

pytestmark = pytest.mark.usefixtures("pdk_isolation", "unset_option")


def test_reuse_when_caller_releases_previous_layout(tmp_path, held, monkeypatch):
    toy = _Toy(tmp_path, "gf180mcuD")
    toy.draw()
    check_variant = pdk_pcell_env.check_pcell_variant

    def release_then_check(*args, **kwargs):
        # add_pcell_variant has reused the source. Drop the caller's last
        # reference before klt verifies which option drew it.
        assert len(held) == 1
        held.clear()
        return check_variant(*args, **kwargs)

    monkeypatch.setattr(pdk_pcell_env, "check_pcell_variant", release_then_check)
    assert toy.draw()["warnings"] == []
    assert toy.seen == ["D"]
    assert len(toy.written) == 2


def test_constructor_diagnostic_releases_layout_without_gc(tmp_path, monkeypatch):
    toy = _Toy(tmp_path, "gf180mcuD")
    broken = f"{toy.package}_broken"
    _write_package(
        toy.root / toy.variant,
        broken,
        "import pya\n\n"
        "class BrokenLibrary(pya.Library):\n"
        "    def __init__(self):\n"
        "        try:\n"
        "            import missing_constructor_dependency\n"
        "        except ImportError as exc:\n"
        "            raise RuntimeError('vendor constructor failed') from exc\n",
    )
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        monkeypatch.setenv("GF_PDK_OPTION", "C")
        toy.draw()
        monkeypatch.delenv("GF_PDK_OPTION")
        assert toy.draw()["warnings"] == []
    finally:
        if was_enabled:
            gc.enable()

    assert toy.seen == ["C", "D"]
    assert len(toy.written) == 2
    unavailable = list_pdk_pcells(toy.variant, str(toy.root))["unavailable"]
    assert [(u["package"], u["reason"]) for u in unavailable] == [
        (broken, "RuntimeError: vendor constructor failed")
    ]
