"""Tests for the parameters a runset's device class defines beyond the
built-in decks' (issue #11061): under ``klt extract --engine
klayout-runset`` every one of them is in ``devices[].params``.

Same faked-subprocess layer as ``tests/test_extract_runset.py`` (whose
``fake_klayout`` fixture, ``_run`` and ``_inputs`` this file reuses), in a
file of its own so neither carries file-size debt. The fake runset extracts
``NMOS`` devices, whose KLayout parameters are ``L W AS AD PS PD``.
"""

from __future__ import annotations

import klayout.db as kdb
import pytest

import test_extract_runset
from klayout_tools.extract_report import _describe_devices
from test_extract_runset import _run
from test_extract_runset import fake_klayout as fake_klayout
from test_extract_runset_params import _call_params, _cards


@pytest.fixture
def class_params(fake_klayout, monkeypatch):
    """A runset whose ``NMOS`` class defines parameters of its own beyond the
    extractor's: fill the returned dict before ``_run`` and every extracted
    device carries them, in the ``.lvsdb`` as a real runset's would be. A
    name the class lacks is added to it."""
    values: dict[str, float] = {}
    write_lvsdb = test_extract_runset._write_lvsdb

    def write_with_params(gds, schem, out, extract=True, extra_circuit=False):
        write_lvsdb(gds, schem, out, extract, extra_circuit)
        if not values:
            return
        lvsdb = kdb.LayoutVsSchematic()
        lvsdb.read(out)
        netlist = lvsdb.netlist()
        device_class = netlist.device_class_by_name("NMOS")
        for name, value in values.items():
            if not device_class.has_parameter(name):
                device_class.add_parameter(
                    kdb.DeviceParameterDefinition(name, name, 0.0)
                )
            for circuit in netlist.each_circuit():
                for device in circuit.each_device():
                    device.set_parameter(name, value)
        lvsdb.write(out)

    monkeypatch.setattr(test_extract_runset, "_write_lvsdb", write_with_params)
    return values


def test_a_class_parameter_is_reported_under_its_own_name(tmp_path, class_params):
    """The issue's finger count: no curated table has a key for ``NF``, so the
    report used to skip it although the runset's class defines it."""
    class_params["NF"] = 2.0
    report = _run(tmp_path)
    assert report["devices"][0]["params"]["nf"] == 2.0
    # Reported, but --device-param still decides what the card carries.
    assert report["params_not_carried"] == {
        "NMOS": ["AD", "AS", "L", "NF", "PD", "PS", "W"]
    }


def test_added_keys_leave_the_existing_ones_unchanged(tmp_path, class_params):
    plain = _run(tmp_path)["devices"][0]["params"]
    class_params["NF"] = 2.0
    added = _run(tmp_path)["devices"][0]["params"]
    assert set(added) == set(plain) | {"nf"}
    assert {key: added[key] for key in plain} == plain
    assert list(added)[: len(plain)] == list(plain)


def test_a_zero_class_parameter_is_reported_too(tmp_path, class_params):
    class_params["NF"] = 0.0
    assert _run(tmp_path)["devices"][0]["params"]["nf"] == 0.0


def test_an_added_name_never_overwrites_an_existing_key(tmp_path, class_params):
    """A class parameter whose lowercased name spells an existing key
    (``W_UM`` -> ``w_um``) does not replace the table's own value for ``W``.
    The class does carry it -- a declaration puts it on the card -- yet the
    report keeps ``w_um`` as measured."""
    class_params["W_UM"] = 99.0
    report = _run(tmp_path, device_params={"NMOS": {"W_UM": ("w_um", "")}})
    (card,) = _cards(report)
    assert _call_params(card)["w_um"] == "99"
    assert report["devices"][0]["params"]["w_um"] == 0.4


def test_an_added_value_is_neither_rounded_nor_rescaled(tmp_path, class_params):
    """No unit is inferred for a name no table knows, so the value is
    KLayout's own, whole: an SI-scale one does not round to zero."""
    class_params["CGC"] = 3e-14
    assert _run(tmp_path)["devices"][0]["params"]["cgc"] == 3e-14


def test_junction_keys_on_a_fin_class_are_kept_when_measured(tmp_path, class_params):
    """A class that defines ``NFIN`` is a FinFET class to the junction rule
    (issue #2761), which omits the four keys rather than report fake zeros. A
    runset's class may still measure them, and a measured value is not lost:
    the four read exactly as on a planar class."""
    plain = _run(tmp_path)["devices"][0]["params"]
    class_params["NFIN"] = 3.0
    params = _run(tmp_path)["devices"][0]["params"]
    assert params["nfin"] == 3
    assert {key: params[key] for key in plain} == plain
    assert not {"as", "ad", "ps", "pd"} & set(params)


def test_junction_keys_on_a_fin_class_stay_omitted_at_zero(tmp_path, class_params):
    """An unmeasured junction is a zero on such a class: it is left out as
    before, and not repeated under its bare name either."""
    class_params.update({"NFIN": 3.0, "AS": 0.0, "AD": 0.0})
    params = _run(tmp_path)["devices"][0]["params"]
    assert "as_um2" not in params and "ad_um2" not in params
    assert (params["ps_um"], params["pd_um"]) == (1.6, 1.6)
    assert not {"as", "ad", "ps", "pd"} & set(params)


def test_a_class_parameter_rides_the_call_once_declared(tmp_path, class_params):
    """The report's new key is the number the card carries once ``--device-param``
    declares it, as for every declaration."""
    class_params["NF"] = 2.0
    report = _run(tmp_path, device_params={"NMOS": {"NF": ("nf", "")}})
    (card,) = _cards(report)
    assert report["devices"][0]["params"]["nf"] == 2.0
    assert _call_params(card)["nf"] == "2"
    assert report["params_not_carried"] == {"NMOS": ["AD", "AS", "L", "PD", "PS", "W"]}


def test_the_normalized_digest_follows_the_added_keys(tmp_path, class_params):
    """``netlist_normalized_sha256`` covers ``devices[].params``, so a runset
    report that gains a key has a new digest."""
    before = _run(tmp_path)["netlist_normalized_sha256"]
    class_params["NF"] = 2.0
    assert _run(tmp_path)["netlist_normalized_sha256"] != before


# --------------------------------------------------------------------------- #
# The curated engine keeps the tables alone
# --------------------------------------------------------------------------- #


def _finfet_circuit() -> tuple[kdb.Netlist, kdb.Circuit]:
    """The issue's invented class: a MOS4 ``NFET`` that also defines ``NFIN``
    and ``NF``, holding one device of L=0.03, NFIN=3, NF=2, AD=0.5. The
    netlist is returned alongside because it owns the circuit."""
    device_class = kdb.DeviceClassMOS4Transistor()
    device_class.name = "NFET"
    device_class.add_parameter(kdb.DeviceParameterDefinition("NFIN", "fins", 0.0))
    device_class.add_parameter(kdb.DeviceParameterDefinition("NF", "fingers", 0.0))
    netlist = kdb.Netlist()
    netlist.add(device_class)
    circuit = kdb.Circuit()
    circuit.name = "TOP"
    netlist.add(circuit)
    device = circuit.create_device(device_class)
    for name, value in {"L": 0.03, "NFIN": 3.0, "NF": 2.0, "AD": 0.5}.items():
        device.set_parameter(name, value)
    return netlist, circuit


def test_without_the_flag_the_report_is_the_curated_one():
    """``_describe_devices`` is shared with the curated engine, whose report
    keeps to its own tables: unset, ``NF`` has no key and the junction keys
    stay omitted on a class that defines ``NFIN``."""
    netlist, circuit = _finfet_circuit()
    (device,) = _describe_devices(circuit)[0]
    assert device["params"] == {"l_um": 0.03, "w_um": 0.0, "nfin": 3}


def test_with_the_flag_every_class_parameter_is_reported():
    netlist, circuit = _finfet_circuit()
    (device,) = _describe_devices(circuit, carry_class_params=True)[0]
    assert device["params"] == {
        "l_um": 0.03,
        "w_um": 0.0,
        "ad_um2": 0.5,
        "nfin": 3,
        "nf": 2.0,
    }
