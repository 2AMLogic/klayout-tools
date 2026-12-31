"""Where an I/O library description's views come from (issue #11567): the
``pdk_library`` and ``stream`` sources, the view errors that stop the load,
and the PDK conductor model behind ``feeds``/``joins``. On the fabricated
``gf180mcuD`` install of ``tests/helpers/io_library_fixtures.py``.
"""

from __future__ import annotations

import pytest

from helpers.io_library_fixtures import description, mini_library, one
from helpers.io_library_fixtures import mini as mini
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import io_library
from klayout_tools.io_library import IoLibraryError


def test_pdk_that_does_not_resolve_is_an_error(mini):
    _, _, desc = mini
    desc["pdk"] = {"variant": "gf180mcuZ", "root": desc["pdk"]["root"]}
    with pytest.raises(IoLibraryError, match="gf180mcuZ"):
        io_library.load_io_library(desc)


def test_library_the_install_lacks_is_an_error(mini):
    _, _, desc = mini
    desc["source"]["library"] = "mini_noio"
    with pytest.raises(IoLibraryError, match="carries no libs.ref/mini_noio"):
        io_library.load_io_library(desc)


def test_cli_pdk_flags_beat_the_description(mini):
    _, _, desc = mini
    desc["pdk"] = {"variant": "gf180mcuZ", "root": "nowhere"}
    assert (
        io_library.load_io_library(desc, pdk_variant="gf180mcuD", pdk_root=mini[0])[
            "findings"
        ]
        == []
    )


def test_missing_views_are_errors(tmp_path):
    root, parts = mini_library(tmp_path / "a")
    desc = description(root)
    for f in (parts["lib"] / "lef").iterdir():
        f.unlink()
    with pytest.raises(IoLibraryError, match="no LEF files"):
        io_library.load_io_library(desc)
    root, parts = mini_library(tmp_path / "b")
    desc = description(root)
    gds = parts["lib"] / "gds"
    (gds / "mini_io.gds").rename(gds / "renamed.gds")
    assert io_library.load_io_library(desc)["findings"] == []  # one GDS: unambiguous
    (gds / "renamed.gds").rename(gds / "renamed2.gds")
    (gds / "renamed.gds").write_bytes(b"")
    with pytest.raises(IoLibraryError, match="no gds/mini_io.gds and 2 GDS files"):
        io_library.load_io_library(desc)
    root, parts = mini_library(tmp_path / "c")
    desc = description(root)
    for f in (parts["lib"] / "lib").iterdir():
        f.unlink()
    with pytest.raises(IoLibraryError, match="carries no Liberty files"):
        io_library.load_io_library(desc)
    root, parts = mini_library(tmp_path / "d")
    desc = description(root)
    (parts["lib"] / "lib" / "mini_io__tt_025C_3v30.lib").write_text("{not liberty")
    with pytest.raises(IoLibraryError):
        io_library.load_io_library(desc)


def test_duplicate_lef_macro_across_files_is_an_error(mini):
    _, parts, desc = mini
    lef = parts["lib"] / "lef"
    (lef / "mini__pad_copy.lef").write_text((lef / "mini__pad.lef").read_text())
    with pytest.raises(IoLibraryError, match="mini__pad.lef.*mini__pad_copy.lef"):
        io_library.load_io_library(desc)


def test_stream_source_resolves_paths_beside_the_description(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    lib = parts["lib"]
    project = tmp_path / "project"
    (project / "views").mkdir(parents=True)
    import shutil

    for name in ("mini_io.gds",):
        shutil.copy(lib / "gds" / name, project / "views" / name)
    for name in ("mini__pad.lef", "mini__pwr.lef", "mini__fill.lef", "mini__brk.lef"):
        shutil.copy(lib / "lef" / name, project / "views" / name)
    shutil.copy(lib / "lib" / "mini_io__tt_025C_3v30.lib", project / "views" / "tt.lib")
    desc = description(root)
    del desc["source"]["library"]
    desc["source"] = {
        "kind": "stream",
        "gds_path": "views/mini_io.gds",
        "lef_paths": [
            f"views/{n}"
            for n in (
                "mini__pad.lef",
                "mini__pwr.lef",
                "mini__fill.lef",
                "mini__brk.lef",
            )
        ],
        "liberty_paths": ["views/tt.lib"],
    }
    # The Liberty file is found by its library() name, not its stem.
    result = io_library.load_io_library(desc, base_dir=str(project))
    assert result["findings"] == []
    assert result["io_library"]["source"] == {
        "kind": "stream",
        "gds_path": "views/mini_io.gds",
        "lef_paths": desc["source"]["lef_paths"],
        "liberty_paths": ["views/tt.lib"],
    }
    assert result["io_library"]["cells"][0]["pad_current"]["value_ma"] == 24.0

    desc["source"]["content_hash"] = "sha256:" + "0" * 64
    result = io_library.load_io_library(desc, base_dir=str(project))
    finding = one(result, "chip.input_hash_mismatch")
    assert "does not match the stream" in finding["message"]

    desc["source"]["gds_path"] = "views/missing.gds"
    with pytest.raises(
        IoLibraryError, match="gds_path: file not found: views/missing.gds"
    ):
        io_library.load_io_library(desc, base_dir=str(project))


def test_stream_source_without_a_pdk_cannot_verify_joins(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    desc = description(root)
    desc["source"] = {
        "kind": "stream",
        "gds_path": str(parts["lib"] / "gds" / "mini_io.gds"),
        "lef_paths": [str(p) for p in sorted((parts["lib"] / "lef").glob("*.lef"))],
        "liberty_paths": [str(parts["lib"] / "lib" / "mini_io__tt_025C_3v30.lib")],
    }
    del desc["pdk"]
    with pytest.raises(IoLibraryError, match="needs the PDK's conductor model.*--pdk"):
        io_library.load_io_library(desc)  # the supply pad's feeds needs the model
    desc["cells"][1].pop("feeds")
    with pytest.raises(IoLibraryError, match="conductor model"):
        io_library.load_io_library(desc)  # so would a joins claim
    desc["cells"][1].pop("joins")
    with pytest.raises(IoLibraryError, match="conductor model"):
        io_library.load_io_library(desc)  # and a breaker's keeps
    # No stream-verified claim on any cell: the conductor model is never needed.
    del desc["cells"][3]
    desc["cells"][1]["esd"]["structures"] = []
    desc["cells"][1]["role"] = "filler"
    del desc["cells"][1]["pad_terminal"]
    result = io_library.load_io_library(desc)
    assert result["pdk"] is None and result["findings"] == []
    assert result["io_library"]["cells"][1]["role"] == "filler"


def test_conductor_model(tmp_path):
    root, parts = mini_library(tmp_path / "pdk_install")
    from klayout_tools import pdk

    model = io_library.conductor_model(pdk.find_pdk(variant="gf180mcuD", root=root))
    assert [(c.lef_layer, c.drawing, c.label) for c in model.conductors] == [
        ("Metal1", (34, 0), (34, 10)),
        ("Metal2", (36, 0), (36, 10)),
        ("Metal3", (42, 0), (42, 10)),
        ("Metal4", (46, 0), (46, 10)),
        ("Metal5", (81, 0), (81, 10)),
    ]
    assert [(v.lef_layer, v.between) for v in model.vias] == [
        ("Via1", ("Metal1", "Metal2")),
        ("Via2", ("Metal2", "Metal3")),
        ("Via3", ("Metal3", "Metal4")),
        ("Via4", ("Metal4", "Metal5")),
    ]
    (
        parts["lib"].parents[1] / "libs.tech" / "klayout" / "tech" / "gf180mcu.map"
    ).unlink()
    model = io_library.conductor_model(pdk.find_pdk(variant="gf180mcuD", root=root))
    assert all(c.label is None for c in model.conductors)


def test_a_notracks_lef_variant_of_a_read_lef_is_skipped(mini):
    """IHP ships ``<name>_notracks.lef`` redefining every ``MACRO`` of
    ``<name>.lef`` (issue #12385); alone, a file of that name is read."""
    _, parts, desc = mini
    lef = parts["lib"] / "lef"
    (lef / "mini__pad_notracks.lef").write_text((lef / "mini__pad.lef").read_text())
    result = io_library.load_io_library(desc)
    assert result["findings"] == []
    names = [e["name"] for e in result["inputs"] if e["role"] == "lef"]
    assert "mini__pad.lef" in names and "mini__pad_notracks.lef" not in names

    (lef / "mini__pad.lef").unlink()
    result = io_library.load_io_library(desc)
    assert result["findings"] == []
    assert "mini__pad_notracks.lef" in [e["name"] for e in result["inputs"]]
