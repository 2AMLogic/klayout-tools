"""The batch client stamps the install its ``models.lib`` resolved under (#10163).

``$PDK_ROOT`` is the PDK search order's first candidate, not a pin: discovery
skips a flat root whose name is not the requested variant and resolves the
model library from a later install. The client stamp used to be read from that
skipped root anyway, so ``pdk_stamp_comparison`` could grade one open_pdks
revision while the client had looked at another's models.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from klayout_tools import pdk, pdk_store, sim
from klayout_tools import sim_batch as sb
from klayout_tools.cli import main

_VARIANT = "sky130A"
_LIB = "libs.tech/ngspice/corner.lib"


def _variant_tree(directory: Path, revision: str) -> Path:
    """An open_pdks-shaped variant tree: its own ``SOURCES`` revision and the
    model library every tree here ships at the same relative path."""
    lib = directory / _LIB
    lib.parent.mkdir(parents=True)
    lib.write_text(".lib tt\n.endl tt\n.lib ss\n.endl ss\n", encoding="utf-8")
    (directory / "SOURCES").write_text(f"open_pdks {revision}\n", encoding="utf-8")
    return directory


def _sources_stamp(install: Path) -> dict:
    text = (install / "SOURCES").read_text(encoding="utf-8").strip()
    return {
        "variant": _VARIANT,
        "stamp_scheme": "sources-sha256",
        "stamp_sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
    }


@pytest.fixture
def search_install(tmp_path, monkeypatch):
    """A searchable ``sky130A`` install, and nothing the host has installed."""
    for name in ("PDK_ROOT", "PDK", sim.BACKEND_ENV, sb.PROVISION_SCRIPT_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(tmp_path / "search")])
    monkeypatch.setattr(pdk, "SHARED_ROOTS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])
    return _variant_tree(tmp_path / "search" / _VARIANT, "search")


def _request(tmp_path: Path) -> tuple[Path, dict]:
    (tmp_path / "body.spice").write_text(
        ".param vdd=1.0\nVdd vdd 0 DC {vdd}\nR1 vdd out 1k\nC1 out 0 1n\n"
    )
    request = {
        "netlist": "body.spice",
        "analysis": {"kind": "tran", "args": "1n 1u"},
        "corners": {"process": ["tt", "ss"]},
        "models": {"pdk": _VARIANT, "lib": _LIB},
    }
    path = tmp_path / "request.json"
    path.write_text(json.dumps(request))
    return path, request


def _dry_run(tmp_path: Path, capsys) -> tuple[dict, dict, str]:
    """``klt sim --dry-run --backend batch``: the report, the request it read
    and the stderr it printed."""
    path, request = _request(tmp_path)
    args = ["sim", str(path), "--dry-run", "--backend", "batch", "--format", "json"]
    assert main(args) == 0
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert report["status"] == "valid"
    assert report["backend"] == "batch"
    return report, request, captured.err


def _supplying_install(report: dict) -> Path:
    """The variant tree the reported ``models_lib`` sits in."""
    lib = Path(report["models_lib"])
    assert lib.is_file()
    return lib.parents[len(Path(_LIB).parts) - 1]


#: ``$PDK_ROOT`` (relative to ``tmp_path``, ``None`` = unset), the variant tree
#: it holds, and the install both client reads must select.
_LAYOUTS = [
    pytest.param("rev-A", "rev-A", "search/sky130A", id="flat-other-name"),
    pytest.param("named/sky130A", "named/sky130A", "named/sky130A", id="flat-named"),
    pytest.param("pinned", "pinned/sky130A", "pinned/sky130A", id="nested"),
    pytest.param(None, None, "search/sky130A", id="unset"),
]


@pytest.mark.parametrize("env_root, tree, selected", _LAYOUTS)
def test_client_stamp_is_read_from_the_install_that_supplied_models_lib(
    search_install, tmp_path, monkeypatch, capsys, env_root, tree, selected
):
    """A descriptorless flat ``$PDK_ROOT`` named ``rev-A`` is not ``sky130A``
    to discovery, so the model library comes from the searchable install --
    and the stamp must describe that install, not ``rev-A`` (#10163). A flat
    root named for the variant, and a nested pin, supply both reads even with
    the competing install present."""
    if tree is not None:
        _variant_tree(tmp_path / tree, "pinned")
        monkeypatch.setenv("PDK_ROOT", str(tmp_path / env_root))

    report, request, _err = _dry_run(tmp_path, capsys)
    client = sb._client_pdk_stamp(request)

    supplying = _supplying_install(report)
    assert supplying == tmp_path / selected
    assert client == _sources_stamp(supplying)
    if tree is not None and tmp_path / tree != supplying:
        # The skipped root holds another revision: its stamp must not be used.
        assert client != _sources_stamp(tmp_path / tree)


def test_nested_pin_is_selected_over_the_competing_install(
    search_install, tmp_path, monkeypatch, capsys
):
    """The control: with ``$PDK_ROOT=<root>`` and ``<root>/sky130A`` present,
    both reads select that install, and the skipped one is reported as the
    ambiguity it is."""
    pinned = _variant_tree(tmp_path / "pinned" / _VARIANT, "pinned")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "pinned"))

    report, request, err = _dry_run(tmp_path, capsys)

    assert _supplying_install(report) == pinned
    assert sb._client_pdk_stamp(request) == _sources_stamp(pinned)
    assert sb._client_pdk_stamp(request) != _sources_stamp(search_install)
    assert f"2 installs provide PDK variant '{_VARIANT}'" in err


def test_skipped_flat_root_does_not_stamp_an_unstampable_selected_install(
    search_install, tmp_path, monkeypatch
):
    """The selected install decides even when it has no stamp source: the
    comparison is then ``client_stamp_unavailable``, never the stamp of the
    root discovery skipped."""
    (search_install / "SOURCES").unlink()
    _variant_tree(tmp_path / "rev-A", "flat")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "rev-A"))

    assert pdk.variant_dir_of(pdk.find_pdk(variant=_VARIANT)) == str(search_install)
    assert sb._client_pdk_stamp({"models": {"pdk": _VARIANT}}) is None


def test_pdk_root_is_still_read_directly_when_discovery_selects_nothing(
    tmp_path, monkeypatch
):
    """With no install of the variant discoverable anywhere, no model library
    can resolve from another install, so ``$PDK_ROOT`` keeps its direct read:
    the #5318 bundle link, whose ``<root>/<variant>`` is not a variant tree."""
    for name in ("PDK", sim.BACKEND_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "SHARED_ROOTS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])
    bundle = tmp_path / "bundle"
    (bundle / _VARIANT).mkdir(parents=True)
    (bundle / ".pdk-store.json").write_text(json.dumps({"version": "2026.08.03"}))
    root = tmp_path / "pdk"
    root.mkdir()
    (root / _VARIANT).symlink_to(bundle / _VARIANT)
    monkeypatch.setenv("PDK_ROOT", str(root))

    with pytest.raises(pdk.PdkNotFoundError):
        pdk.find_pdk(variant=_VARIANT)
    assert sb._client_pdk_stamp({"models": {"pdk": _VARIANT}}) == {
        "variant": _VARIANT,
        "stamp_scheme": "store-version-sha256",
        "stamp_sha256": hashlib.sha256(b"2026.08.03").hexdigest(),
    }
    # The direct read is the fallback only: without one, nothing is stamped.
    assert pdk_store.client_pdk_stamp(_VARIANT) is None
