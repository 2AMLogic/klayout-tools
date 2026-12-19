"""Macro inputs on single-unit, rebuild-corners and async batch submissions."""

# ruff: noqa: F401, F811 (shared fake transport fixture)

from __future__ import annotations

import json
import shutil
import tarfile
from pathlib import Path

import pytest

from klayout_tools import pdk, place_and_route_batch
from klayout_tools._digest import content_hash
from klayout_tools.cli import main
from test_macros_pdk_root import _populate_pdk_macros, _token_entry
from test_place_and_route_batch import fake
from test_place_and_route_corners import CORNERS

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


def _prepare(fake, monkeypatch, lib_key, mode, install_name="install"):
    path = Path(fake.request_path)
    root = path.parent / install_name
    if install_name != "install":
        (path.parent / "install").rename(root)
    monkeypatch.delenv("PDK_ROOT")
    monkeypatch.delenv("RUN", raising=False)
    files = _populate_pdk_macros(root, corners=tuple(CORNERS))
    request = json.loads(path.read_text())
    if mode != "rebuild":
        request["pdk"].pop("rebuild_corners")
        request["pdk"]["corner"] = CORNERS[0]
    request["batch"] = {"poll_interval_s": 0}
    macro = _token_entry(
        lib_key=lib_key,
        include_bb=False,
        corners=tuple(CORNERS),
        extra={"instance": "u_sram", "x_um": 1, "y_um": 2},
    )
    request["macros"] = [macro]
    path.write_text(json.dumps(request))
    args = [
        "place-and-route",
        str(path),
        "--backend",
        "batch",
        "--pdk",
        "sky130A",
        "--pdk-root",
        str(root),
        "--format",
        "json",
    ]
    return args, files


@pytest.mark.parametrize("mode", ["single", "rebuild", "async"])
@pytest.mark.parametrize(
    "lib_key,install_name", [("lib", "install"), ("liberty", "install$RUN")]
)
def test_batch_ships_validated_macro_files(
    fake, monkeypatch, capsys, mode, lib_key, install_name
):
    args, files = _prepare(fake, monkeypatch, lib_key, mode, install_name)
    request_path = Path(fake.request_path)
    root = request_path.parent
    tree = place_and_route_batch.package_tree(
        json.loads(request_path.read_text()), str(root)
    )
    input_bytes = sum(Path(source).stat().st_size for source, _ in tree)
    monkeypatch.setattr(place_and_route_batch, "MAX_BATCH_TREE_BYTES", input_bytes)

    status = main(args + (["--submit-only"] if mode == "async" else []))
    captured = capsys.readouterr()
    assert status == 0, captured.err
    report = json.loads(captured.out)
    assert len(fake.launched) == (len(CORNERS) if mode == "rebuild" else 1)
    for job in fake.launched:
        macro = json.loads(fake.upload(job, "request.json").read_text())["macros"][0]
        names = {"lef": macro["lef"], "gds": macro["gds"]}
        names.update({f"lib:{corner}": macro[lib_key][corner] for corner in CORNERS})
        with tarfile.open(fake.upload(job, "tree.tar.gz")) as archive:
            assert sum(member.size for member in archive) == input_bytes
            for field, name in names.items():
                assert not Path(name).is_absolute() and "$" not in name
                assert archive.extractfile(name).read() == files[field].read_bytes()
                if "$" in install_name:
                    alias = archive.getmember(name)
                    assert alias.islnk()
                    assert alias.linkname == files[field].relative_to(root).as_posix()
    if mode == "async":
        assert main(args + ["--attach", report["manifest_path"]]) == 0
        assert len(fake.launched) == 1


@pytest.mark.parametrize("mode", ["single", "rebuild", "async", "legacy_attach"])
@pytest.mark.parametrize("worker_matches", [True, False])
def test_batch_collection_checks_the_selected_deck(
    fake, tmp_path, monkeypatch, capsys, mode, worker_matches
):
    args, _ = _prepare(fake, monkeypatch, "lib", mode)
    root_index = args.index("--pdk-root")
    selected = Path(args[root_index + 1])
    other = tmp_path / "other-pdk"
    shutil.copytree(selected, other)
    other_lib = other / "sky130A/libs.ref/sky130_fd_sc_hd/lib"
    for liberty in other_lib.glob("*.lib"):
        with liberty.open("a") as handle:
            handle.write("\n/* different install */\n")
    monkeypatch.setenv("PDK_ROOT", str(other))

    if not worker_matches:
        wrong_deck = other_lib / f"sky130_fd_sc_hd__{CORNERS[0]}.lib"
        fake.deck_hash[CORNERS[0]] = content_hash(str(wrong_deck))

    if mode in {"async", "legacy_attach"}:
        assert main(args + ["--submit-only"]) == 0
        manifest_path = Path(json.loads(capsys.readouterr().out)["manifest_path"])
        if mode == "legacy_attach":
            manifest = json.loads(manifest_path.read_text())
            manifest.pop("deck_content_hash", None)
            manifest_path.write_text(json.dumps(manifest))
        else:
            del args[root_index : root_index + 2]
            selected.rename(tmp_path / "moved-install")
        args += ["--attach", str(manifest_path)]

    status = main(args)
    captured = capsys.readouterr()
    if worker_matches:
        assert status == 0, captured
        assert json.loads(captured.out)["status"] == "ok"
    elif mode == "rebuild":
        assert status == 1
        report = json.loads(captured.out)
        assert report["failed_corners"] == [CORNERS[0]]
        assert report["corner_runs"][0]["error_code"] == "batch_deck_mismatch"
    else:
        assert status == 1
        error = json.loads(captured.err[captured.err.index("{") :])["error"]
        assert error["code"] == "batch_deck_mismatch"


@pytest.mark.parametrize("mode", ["single", "rebuild"])
@pytest.mark.parametrize("field", ["lef", "gds", "lib", "liberty"])
def test_batch_refuses_external_macro_before_upload(
    fake, tmp_path, monkeypatch, capsys, mode, field
):
    args, files = _prepare(
        fake, monkeypatch, "liberty" if field == "liberty" else "lib", mode
    )
    root_index = args.index("--pdk-root")
    monkeypatch.setattr(pdk, "STORE_DIRS", [args[root_index + 1]])
    del args[root_index : root_index + 2]
    source = files[field if field in ("lef", "gds") else f"lib:{CORNERS[-1]}"]
    external = tmp_path.parent / (tmp_path.name + source.suffix)
    source.rename(external)
    source.symlink_to(external)
    assert main(args) == 1
    error = json.loads(capsys.readouterr().err)["error"]
    assert error["code"] == "batch_input_outside_tree"
    assert fake.launched == []
    assert not list(fake.keep_dir.iterdir())
