"""``options.keep_extracted`` under ``engine: "klayout-runset"`` (issue #11103).

The runset engine reports a device's parameters only when it fails to pair,
so a geometry-extraction fix (a meander resistor, a spiral) could not be
read back for the devices that did. The option now retains the layout-side
netlist the runset left in its ``.lvsdb`` at the ``klayout`` engine's own
location, with a comment above every card listing its class and every
parameter -- the stock card of a built-in class carries its primary
parameters alone (for the fixture's resistor, ``R``).

The fake runset is the shared one (``helpers/lvs_runset_fixtures.py``): it
writes a real ``.lvsdb``, so these tests cover the database round trip the
retained file is read from. The devices it adds are set up in
``helpers/lvs_runset_retention.py``; what the write refuses to destroy is in
``test_lvs_runset_keep_extracted_guards.py``.
"""

from __future__ import annotations

import json
import os
import pathlib

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from helpers.lvs_runset_retention import (
    NMOS_COMMENT,
    RESISTOR_COMMENT,
    SPIRAL_COMMENT,
    install_fake_klayout,
    retained_path,
    write_request,
)
from klayout_tools import lvs_runset_netlist
from klayout_tools.cli import main
from klayout_tools.env_provenance import find_absolute_path_fields
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs

tmp_path = lvs_tmp_repo.tmp_path  # the runset layout echo is repo-relative


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    return install_fake_klayout(monkeypatch, tmp_path)


def _read_spice(path: str):
    netlist = kdb.Netlist()
    netlist.read(path, kdb.NetlistSpiceReader())
    return netlist


@pytest.mark.parametrize(
    "spiral_in_reference", [True, False], ids=["match", "mismatch"]
)
def test_keep_extracted_writes_the_layout_netlist(
    tmp_path, fake_klayout, spiral_in_reference
):
    fake_klayout["reference_has_spiral"] = spiral_in_reference
    report = run_lvs(write_request(tmp_path, keep_extracted=True))

    expected = "match" if spiral_in_reference else "mismatch"
    assert report["status"] == expected
    assert report["environment"]["extracted_netlist"] == str(retained_path(tmp_path))
    text = retained_path(tmp_path).read_text()
    # Readable as SPICE, and every parameter of every device -- the unnamed,
    # paired NMOS included, and the spiral the mismatch leaves unpaired.
    netlist = _read_spice(str(retained_path(tmp_path)))
    top = netlist.circuit_by_name("TOP")
    assert sorted(device.name for device in top.each_device()) == ["$1", "R1"]
    lines = text.splitlines()
    for comment, card_prefix in (
        (NMOS_COMMENT, "M$1 "),
        (RESISTOR_COMMENT, "RR1 "),
        (SPIRAL_COMMENT, "XD_L1 "),
    ):
        assert lines.count(comment) == 1, text
        assert lines[lines.index(comment) + 1].startswith(card_prefix), text
    # The stock resistor card carries R alone, so neither the card nor a
    # reader of it keeps L/W/A/P; the comment above it does.
    assert lines[lines.index(RESISTOR_COMMENT) + 1] == "RR1 ra rb 10 RES"
    r1 = top.device_by_name("R1")
    assert (r1.parameter("R"), r1.parameter("W")) == (10.0, 0.0)
    assert text.startswith(
        "* extracted by klt lvs (klayout-runset deck pdk.lvs): the layout-side "
        "netlist as the runset left it in its .lvsdb; a 'klt layout device' "
        "comment above each card lists its class and every parameter\n"
    )
    assert str(tmp_path) not in text  # no host path is written


def test_inline_request_keeps_the_netlist_under_the_working_directory(
    tmp_path, fake_klayout, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    report = run_lvs(fx.request(tmp_path, 1, options={"keep_extracted": True}))
    assert report["environment"]["extracted_netlist"] == str(retained_path(tmp_path))
    assert RESISTOR_COMMENT in retained_path(tmp_path).read_text()


@pytest.mark.parametrize(
    "options", [{}, {"keep_extracted": False}], ids=["omitted", "false"]
)
def test_off_writes_nothing_and_leaves_the_report_unchanged(
    tmp_path, fake_klayout, options
):
    path = pathlib.Path(write_request(tmp_path, **options))
    report = run_lvs(str(path))

    assert report["status"] == "match"
    assert report["environment"]["extracted_netlist"] is None
    assert not (tmp_path / ".klt").exists()
    assert report["options"] == {}
    assert "keep_extracted" not in json.dumps(report)
    # The baseline reads the same layout bytes: a GDS header carries a write
    # time, so a second ``write_request`` could change the layout's content hash.
    baseline = json.loads(path.read_text())
    baseline["options"] = {}
    path.write_text(json.dumps(baseline))
    unset = run_lvs(str(path))
    report.pop("timing"), unset.pop("timing")
    assert report == unset


def test_option_is_not_echoed_so_a_rerun_writes_nothing_and_reports_no_drift(
    tmp_path, fake_klayout
):
    report = run_lvs(write_request(tmp_path, keep_extracted=True))
    assert report["options"] == {}
    path = tmp_path / "report.json"
    path.write_text(json.dumps(report))
    retained = report["environment"]["extracted_netlist"]
    os.remove(retained)

    assert rerun_lvs_report(str(path))["status"] == "match"
    assert not os.path.exists(retained)


def test_portable_paths_reports_the_retained_netlist_relative_to_the_request(
    tmp_path, fake_klayout
):
    report = run_lvs(write_request(tmp_path, keep_extracted=True, portable_paths=True))

    assert find_absolute_path_fields(report) == []
    assert report["environment"]["extracted_netlist"] == {
        "path": ".klt/lvs/TOP.spice",
        "scope": "repo",
    }
    assert RESISTOR_COMMENT in retained_path(tmp_path).read_text()


def test_unnamed_top_keeps_the_netlist_under_a_fixed_name(tmp_path, fake_klayout):
    """A runset that extracted no circuit at all (report ``top: null``)."""
    fake_klayout["extract"] = False
    fake_klayout["compare"] = False
    fake_klayout["netlist_options"]["configure_netlists"] = lambda layout, reference: [
        layout.remove(circuit) for circuit in list(layout.each_circuit())
    ]
    report = run_lvs(write_request(tmp_path, keep_extracted=True))

    assert report["top"] is None
    assert report["environment"]["extracted_netlist"] == str(
        retained_path(tmp_path, "top")
    )
    assert (
        retained_path(tmp_path, "top").read_text().startswith("* extracted by klt lvs")
    )


def test_unwritable_location_is_an_lvs_error(tmp_path, fake_klayout, capsys):
    (tmp_path / ".klt").write_text("in the way\n")  # not a directory
    path = write_request(tmp_path, keep_extracted=True)

    assert main(["lvs", path, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert message.startswith(
        f"could not write extracted netlist '{retained_path(tmp_path)}'"
    )


def test_unreadable_database_is_an_lvs_error(tmp_path):
    with pytest.raises(LvsError, match="could not read the runset's .lvsdb database"):
        lvs_runset_netlist.write_extracted_netlist(
            str(tmp_path / "missing.lvsdb"),
            str(tmp_path),
            "TOP",
            layout=str(tmp_path / "l.gds"),
            reference=str(tmp_path / "ref.sp"),
            staged_reference=str(tmp_path / "ref.sp"),
            deck_file=str(tmp_path / "pdk.lvs"),
        )
    assert not (tmp_path / ".klt").exists()


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_non_boolean_is_refused_before_the_runset_is_launched(
    tmp_path, fake_klayout, value
):
    with pytest.raises(LvsError, match="options.keep_extracted must be true or false"):
        run_lvs(write_request(tmp_path, keep_extracted=value))
    assert "cmd" not in fake_klayout
    assert not (tmp_path / ".klt").exists()


# --------------------------------------------------------------------------- #
# The module on its own
# --------------------------------------------------------------------------- #


def _netlist_with(device_name: str, parameters):
    """A netlist holding one device of a custom class, every declared
    parameter set to ``0.25``. The netlist is returned, not the device: a
    device is borrowed from the netlist that owns it."""
    netlist = kdb.Netlist()
    device_class = kdb.DeviceClass()
    device_class.name = "CUSTOM\nCLASS"
    for name in parameters:
        device_class.add_parameter(kdb.DeviceParameterDefinition(name, name, 0.0, True))
    device_class.add_terminal(kdb.DeviceTerminalDefinition("A", "Terminal A"))
    netlist.add(device_class)
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    device = circuit.create_device(device_class, device_name)
    for definition in device_class.parameter_definitions():
        device.set_parameter(definition.id(), 0.25)
    return netlist


def _only_device(netlist):
    return next(iter(netlist.circuit_by_name("TOP").each_device()))


def test_device_comment_names_an_unnamed_device_as_its_card_does():
    netlist = _netlist_with("", ("w", "s"))
    device = _only_device(netlist)
    assert lvs_runset_netlist._device_comment(device) == (
        f"klt layout device ${device.id()} class CUSTOM CLASS: w=0.25 s=0.25"
    )


def test_device_comment_folds_line_breaks_and_says_when_a_class_has_no_parameters():
    netlist = _netlist_with("L\n1", ())
    assert lvs_runset_netlist._device_comment(_only_device(netlist)) == (
        "klt layout device L 1 class CUSTOM CLASS: (no parameters)"
    )


def test_extracted_netlist_path_follows_the_klayout_engine():
    root = os.path.join(os.sep, "request", "dir")
    assert lvs_runset_netlist.extracted_netlist_path(root, "TOP") == os.path.join(
        root, ".klt", "lvs", "TOP.spice"
    )
    assert lvs_runset_netlist.extracted_netlist_path(root, None) == os.path.join(
        root, ".klt", "lvs", "top.spice"
    )


def test_the_option_must_be_a_boolean():
    assert lvs_runset_netlist.keep_extracted_requested({}) is False
    assert lvs_runset_netlist.keep_extracted_requested({"keep_extracted": True}) is True
    with pytest.raises(LvsError, match=r"must be true or false \(got str: 'yes'\)"):
        lvs_runset_netlist.keep_extracted_requested({"keep_extracted": "yes"})
