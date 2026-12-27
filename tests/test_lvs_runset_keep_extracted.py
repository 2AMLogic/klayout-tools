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
retained file is read from. ``configure_netlists`` adds, on both sides, a
``DeviceClassResistor`` carrying ``L``/``W``/``A``/``P`` beside its ``R`` and
a custom ``SPIRAL`` class; the fixture's own NMOS device stays unnamed.
"""

from __future__ import annotations

import gzip
import json
import os
import pathlib

import klayout.db as kdb
import pytest

import lvs_tmp_repo
from helpers import lvs_runset_fixtures as fx
from klayout_tools import lvs_runset_netlist
from klayout_tools.cli import main
from klayout_tools.env_provenance import find_absolute_path_fields
from klayout_tools.lvs import LvsError, rerun_lvs_report, run_lvs

tmp_path = lvs_tmp_repo.tmp_path  # the runset layout echo is repo-relative

_RESISTOR = {"R": 10.0, "L": 2.0, "W": 0.5, "A": 1.25, "P": 9.5}
_SPIRAL = {"w": 5.0, "s": 2.0, "nturns": 3.0}

_RESISTOR_COMMENT = "* klt layout device R1 class RES: R=10.0 L=2.0 W=0.5 A=1.25 P=9.5"
_SPIRAL_COMMENT = "* klt layout device L1 class SPIRAL: w=5.0 s=2.0 nturns=3.0"
_NMOS_COMMENT = (
    "* klt layout device $1 class NMOS: L=0.2 W=0.4 AS=0.16 AD=0.16 PS=1.6 PD=1.6"
)


def _spiral_class():
    device_class = kdb.DeviceClass()
    device_class.name = "SPIRAL"
    for name, primary in (("w", True), ("s", False), ("nturns", False)):
        device_class.add_parameter(
            kdb.DeviceParameterDefinition(name, name, 0.0, primary)
        )
    device_class.add_terminal(kdb.DeviceTerminalDefinition("A", "Terminal A"))
    device_class.add_terminal(kdb.DeviceTerminalDefinition("B", "Terminal B"))
    return device_class


def _add_devices(netlist, *, spiral: bool) -> None:
    """A named resistor and (unless ``spiral`` is off) a named spiral, each
    between two nets of their own in ``TOP``."""
    resistor = kdb.DeviceClassResistor()
    resistor.name = "RES"
    netlist.add(resistor)
    top = netlist.circuit_by_name("TOP")
    ra, rb, la, lb = (top.create_net(name) for name in ("ra", "rb", "la", "lb"))
    r1 = top.create_device(resistor, "R1")
    r1.connect_terminal("A", ra)
    r1.connect_terminal("B", rb)
    for name, value in _RESISTOR.items():
        r1.set_parameter(name, value)
    if spiral:
        spiral_class = _spiral_class()
        netlist.add(spiral_class)
        l1 = top.create_device(spiral_class, "L1")
        l1.connect_terminal("A", la)
        l1.connect_terminal("B", lb)
        for name, value in _SPIRAL.items():
            l1.set_parameter(name, value)


@pytest.fixture
def fake_klayout(monkeypatch, tmp_path):
    state = fx.install_fake_klayout(monkeypatch, tmp_path)
    state["netlist_options"]["configure_netlists"] = lambda layout, reference: (
        _add_devices(layout, spiral=True),
        _add_devices(reference, spiral=state["reference_has_spiral"]),
    )
    state["reference_has_spiral"] = True
    return state


def _request(tmp_path, *, portable_paths=False, **options) -> str:
    """A request *file* in ``tmp_path``, so ``<request-dir>`` is ``tmp_path``."""
    path = tmp_path / "request.json"
    path.write_text(
        fx.request(tmp_path, 1, options=options, portable_paths=portable_paths)
    )
    return str(path)


def _retained(tmp_path, top="TOP"):
    return tmp_path / ".klt" / "lvs" / f"{top}.spice"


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
    report = run_lvs(_request(tmp_path, keep_extracted=True))

    expected = "match" if spiral_in_reference else "mismatch"
    assert report["status"] == expected
    assert report["environment"]["extracted_netlist"] == str(_retained(tmp_path))
    text = _retained(tmp_path).read_text()
    # Readable as SPICE, and every parameter of every device -- the unnamed,
    # paired NMOS included, and the spiral the mismatch leaves unpaired.
    netlist = _read_spice(str(_retained(tmp_path)))
    top = netlist.circuit_by_name("TOP")
    assert sorted(device.name for device in top.each_device()) == ["$1", "R1"]
    lines = text.splitlines()
    for comment, card_prefix in (
        (_NMOS_COMMENT, "M$1 "),
        (_RESISTOR_COMMENT, "RR1 "),
        (_SPIRAL_COMMENT, "XD_L1 "),
    ):
        assert lines.count(comment) == 1, text
        assert lines[lines.index(comment) + 1].startswith(card_prefix), text
    # The stock resistor card carries R alone, so neither the card nor a
    # reader of it keeps L/W/A/P; the comment above it does.
    assert lines[lines.index(_RESISTOR_COMMENT) + 1] == "RR1 ra rb 10 RES"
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
    assert report["environment"]["extracted_netlist"] == str(_retained(tmp_path))
    assert _RESISTOR_COMMENT in _retained(tmp_path).read_text()


@pytest.mark.parametrize(
    "options", [{}, {"keep_extracted": False}], ids=["omitted", "false"]
)
def test_off_writes_nothing_and_leaves_the_report_unchanged(
    tmp_path, fake_klayout, options
):
    path = pathlib.Path(_request(tmp_path, **options))
    report = run_lvs(str(path))

    assert report["status"] == "match"
    assert report["environment"]["extracted_netlist"] is None
    assert not (tmp_path / ".klt").exists()
    assert report["options"] == {}
    assert "keep_extracted" not in json.dumps(report)
    # The baseline reads the same layout bytes: a GDS header carries a write
    # time, so a second ``_request`` could change the layout's content hash.
    baseline = json.loads(path.read_text())
    baseline["options"] = {}
    path.write_text(json.dumps(baseline))
    assert report == run_lvs(str(path))


def test_option_is_not_echoed_so_a_rerun_writes_nothing_and_reports_no_drift(
    tmp_path, fake_klayout
):
    report = run_lvs(_request(tmp_path, keep_extracted=True))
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
    report = run_lvs(_request(tmp_path, keep_extracted=True, portable_paths=True))

    assert find_absolute_path_fields(report) == []
    assert report["environment"]["extracted_netlist"] == {
        "path": ".klt/lvs/TOP.spice",
        "scope": "repo",
    }
    assert _RESISTOR_COMMENT in _retained(tmp_path).read_text()


def test_unnamed_top_keeps_the_netlist_under_a_fixed_name(tmp_path, fake_klayout):
    """A runset that extracted no circuit at all (report ``top: null``)."""
    fake_klayout["extract"] = False
    fake_klayout["compare"] = False
    fake_klayout["netlist_options"]["configure_netlists"] = lambda layout, reference: [
        layout.remove(circuit) for circuit in list(layout.each_circuit())
    ]
    report = run_lvs(_request(tmp_path, keep_extracted=True))

    assert report["top"] is None
    assert report["environment"]["extracted_netlist"] == str(_retained(tmp_path, "top"))
    assert _retained(tmp_path, "top").read_text().startswith("* extracted by klt lvs")


def test_unwritable_location_is_an_lvs_error(tmp_path, fake_klayout, capsys):
    (tmp_path / ".klt").write_text("in the way\n")  # not a directory
    path = _request(tmp_path, keep_extracted=True)

    assert main(["lvs", path, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert message.startswith(
        f"could not write extracted netlist '{_retained(tmp_path)}'"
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
        run_lvs(_request(tmp_path, keep_extracted=value))
    assert "cmd" not in fake_klayout
    assert not (tmp_path / ".klt").exists()


# --------------------------------------------------------------------------- #
# The write never destroys an input or a good artifact, and stays confined
# --------------------------------------------------------------------------- #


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
    destination = _retained(tmp_path)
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
    destination = _retained(tmp_path)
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
    path = _request(tmp_path, keep_extracted=True)
    run_lvs(path)
    before = _retained(tmp_path).read_bytes()

    def vanished(first, second):
        raise FileNotFoundError(2, "No such file or directory", str(second))

    monkeypatch.setattr(lvs_runset_netlist.os.path, "samefile", vanished)

    assert main(["lvs", path, "--format", "json"]) == 1

    captured = capsys.readouterr()
    assert captured.out == ""
    message = json.loads(captured.err)["error"]["message"]
    assert message.startswith(
        f"could not write extracted netlist '{_retained(tmp_path)}'"
    )
    assert "No such file or directory" in message
    assert _retained(tmp_path).read_bytes() == before


def test_a_retained_netlist_that_is_not_an_input_is_replaced(tmp_path, fake_klayout):
    destination = _retained(tmp_path)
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

    assert _RESISTOR_COMMENT in destination.read_text()
    assert os.listdir(destination.parent) == [destination.name]


@pytest.mark.parametrize("previous_run", [True, False], ids=["rewrite", "first"])
def test_a_failed_write_leaves_no_partial_netlist(
    tmp_path, fake_klayout, monkeypatch, previous_run
):
    path = _request(tmp_path, keep_extracted=True)
    destination = _retained(tmp_path)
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
    assert path == str(_retained(tmp_path, stem))
    assert os.path.dirname(os.path.normpath(path)) == str(tmp_path / ".klt" / "lvs")


def test_a_database_top_with_a_separator_is_retained_inside_the_directory(
    tmp_path, fake_klayout
):
    def rename(layout, reference):
        _add_devices(layout, spiral=True)
        _add_devices(reference, spiral=True)
        for netlist in (layout, reference):
            netlist.circuit_by_name("TOP").name = "RF/BIAS"

    fake_klayout["netlist_options"]["configure_netlists"] = rename

    report = run_lvs(_request(tmp_path, keep_extracted=True))

    assert report["top"] == "RF/BIAS"
    retained = _retained(tmp_path, "RF%2FBIAS")
    assert report["environment"]["extracted_netlist"] == str(retained)
    assert _RESISTOR_COMMENT in retained.read_text()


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
