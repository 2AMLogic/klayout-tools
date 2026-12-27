"""The ``klayout-runset`` engine's retained netlist (``options.keep_extracted``,
issue #11103) never destroys an input or a good artifact, and stays confined
to ``<request-dir>/.klt/lvs/``.
"""

from __future__ import annotations

import gzip
import json
import os

import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from helpers.lvs_runset_retention import (
    RESISTOR_COMMENT,
    add_devices,
    install_fake_klayout,
    retained_path,
    write_request,
)
from klayout_tools import lvs_runset_netlist
from klayout_tools.cli import main
from klayout_tools.lvs import LvsError, run_lvs

tmp_path = lvs_tmp_repo.tmp_path  # the runset layout echo is repo-relative


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return install_fake_klayout(monkeypatch, tmp_path)


@pytest.mark.parametrize(
    "route",
    [
        "direct",
        "symlink",
        "include",
        "nested-include",
        "lib-section",
        "gzip-include",
        "dotdot-after-symlink",
        "deck_file",
    ],
)
def test_an_input_at_the_destination_is_refused_and_left_intact(
    tmp_path, fake_klayout, route
):
    destination = retained_path(tmp_path)
    destination.parent.mkdir(parents=True)
    content = "# runset\n" if route == "deck_file" else fx.SPICE_ONE
    destination.write_text(content)
    named = destination
    if route == "symlink":
        named = tmp_path / "linked.sp"
        named.symlink_to(destination)
    elif route == "include":
        named = tmp_path / "wrapper.sp"
        named.write_text(".include .klt/lvs/TOP.spice\n")
    elif route == "nested-include":
        (tmp_path / "sub dir").mkdir()
        (tmp_path / "sub dir" / "mid.sp").write_text(
            ".INC\n+ '../.klt/lvs/TOP.spice'\n"
        )
        named = tmp_path / "wrapper.sp"
        named.write_text('.include "sub dir/mid.sp"\n')
    elif route == "lib-section":
        (tmp_path / "corners.lib").write_text(
            ".lib tt\n.include .klt/lvs/TOP.spice\n.endl\n"
        )
        named = tmp_path / "wrapper.sp"
        named.write_text(".lib 'corners.lib' tt\n")
    elif route == "gzip-include":
        with gzip.open(tmp_path / "mid.sp.gz", "wt") as handle:
            handle.write(".include .klt/lvs/TOP.spice\n")
        named = tmp_path / "wrapper.sp"
        named.write_text(".include mid.sp.gz\n")
    elif route == "dotdot-after-symlink":
        # ``lnk/..`` is ``.klt``, not ``tmp_path``: the reader, and the OS,
        # resolve the link before the ``..``.
        (tmp_path / "lnk").symlink_to(destination.parent)
        named = tmp_path / "wrapper.sp"
        named.write_text(".include lnk/../lvs/TOP.spice\n")
    override = (
        {"deck_file": str(named)}
        if route == "deck_file"
        else {"reference": {"netlist": str(named)}}
    )
    path = tmp_path / "request.json"
    path.write_text(
        fx.request(tmp_path, 1, options={"keep_extracted": True}, **override)
    )

    with pytest.raises(LvsError, match="refusing to write extracted netlist"):
        run_lvs(str(path))

    assert destination.read_text() == content
    assert not list(destination.parent.glob(".retain-*"))


def test_a_converted_reference_protects_the_includes_the_runset_reads(
    tmp_path, fake_klayout
):
    """The staged copy of a symlinked reference resolves a relative include
    from the link's directory, the original from the target's."""
    destination = retained_path(tmp_path)
    destination.parent.mkdir(parents=True)
    content = ".subckt CELL a b\n.ends\n"
    destination.write_text(content)
    (tmp_path / "real").mkdir()
    target = tmp_path / "real" / "wrapper.sp"
    target.write_text(
        ".include .klt/lvs/TOP.spice\n" + fx.SPICE_ONE.replace("TOP", "OTHER")
    )
    reference = tmp_path / "wrapper.sp"
    reference.symlink_to(target)
    path = tmp_path / "request.json"
    path.write_text(
        fx.request(
            tmp_path,
            1,
            options={"keep_extracted": True},
            reference={"netlist": str(reference), "top": "OTHER"},
            layout={"file": str(tmp_path / "l.gds"), "top": "TOP"},
        )
    )

    with pytest.raises(LvsError, match="refusing to write extracted netlist"):
        run_lvs(str(path))

    assert destination.read_text() == content


def test_a_filesystem_error_in_the_input_check_is_a_structured_error(
    tmp_path, fake_klayout, monkeypatch, capsys
):
    """A file can vanish between the existence test and the comparison."""
    path = write_request(tmp_path, keep_extracted=True)
    run_lvs(path)
    before = retained_path(tmp_path).read_bytes()

    def vanished(first, second):
        raise FileNotFoundError(2, "No such file or directory", str(second))

    monkeypatch.setattr(lvs_runset_netlist.os.path, "samefile", vanished)

    assert main(["lvs", path, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert message.startswith(
        f"could not write extracted netlist '{retained_path(tmp_path)}'"
    )
    assert "No such file or directory" in message
    assert retained_path(tmp_path).read_bytes() == before


def test_a_retained_netlist_that_is_not_an_input_is_replaced(tmp_path, fake_klayout):
    destination = retained_path(tmp_path)
    destination.parent.mkdir(parents=True)
    destination.write_text("stale\n")
    (tmp_path / "other.sp").write_text("* unrelated include\n")
    reference = tmp_path / "wrapper.sp"
    reference.write_text(f".include other.sp\n{fx.SPICE_ONE}")
    path = tmp_path / "request.json"
    path.write_text(
        fx.request(
            tmp_path,
            1,
            options={"keep_extracted": True},
            reference={"netlist": str(reference)},
        )
    )

    run_lvs(str(path))

    assert RESISTOR_COMMENT in destination.read_text()
    assert os.listdir(destination.parent) == [destination.name]


@pytest.mark.parametrize("previous_run", [True, False], ids=["rewrite", "first"])
def test_a_failed_write_leaves_no_partial_netlist(
    tmp_path, fake_klayout, monkeypatch, previous_run
):
    path = write_request(tmp_path, keep_extracted=True)
    destination = retained_path(tmp_path)
    if previous_run:
        run_lvs(path)
    before = destination.read_bytes() if previous_run else None
    comment = lvs_runset_netlist._device_comment

    def fail_on_the_resistor(device):
        if device.expanded_name() == "R1":  # after the NMOS card is written
            raise RuntimeError("injected")
        return comment(device)

    monkeypatch.setattr(lvs_runset_netlist, "_device_comment", fail_on_the_resistor)

    with pytest.raises(LvsError, match="could not write extracted netlist"):
        run_lvs(path)

    if previous_run:
        assert destination.read_bytes() == before
    assert os.listdir(destination.parent) == (
        [destination.name] if previous_run else []
    )


@pytest.mark.parametrize(
    ("top", "stem"),
    [
        ("RF/BIAS", "RF%2FBIAS"),
        ("RF%2FBIAS", "RF%252FBIAS"),
        ("/abs/name", "%2Fabs%2Fname"),
        ("../../escape", "..%2F..%2Fescape"),
        ("..\\..\\escape", "..%5C..%5Cescape"),
        ("..", ".."),
        ("amp$1[0].x-y", "amp$1[0].x-y"),
    ],
)
def test_a_top_name_is_one_filename_in_the_artifact_directory(tmp_path, top, stem):
    path = lvs_runset_netlist.extracted_netlist_path(str(tmp_path), top)
    assert path == str(retained_path(tmp_path, stem))
    assert os.path.dirname(os.path.normpath(path)) == str(tmp_path / ".klt" / "lvs")


def test_a_database_top_with_a_separator_is_retained_inside_the_directory(
    tmp_path, fake_klayout
):
    def rename(layout, reference):
        add_devices(layout, spiral=True)
        add_devices(reference, spiral=True)
        for netlist in (layout, reference):
            netlist.circuit_by_name("TOP").name = "RF/BIAS"

    fake_klayout["netlist_options"]["configure_netlists"] = rename

    report = run_lvs(write_request(tmp_path, keep_extracted=True))

    assert report["top"] == "RF/BIAS"
    retained = retained_path(tmp_path, "RF%2FBIAS")
    assert report["environment"]["extracted_netlist"] == str(retained)
    assert RESISTOR_COMMENT in retained.read_text()
