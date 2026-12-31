"""Supply domains of ``klt chip ring`` (issue #11568; design note
``docs/design/chip-assembly.md`` section 3.3): where breakers go, which net
each rail segment takes, and the findings for a domain that cannot be built.
Runs on the fabricated I/O library of ``helpers/chip_ring_fixtures.py``.
"""

from __future__ import annotations

from helpers.chip_ring_fixtures import codes, die, request
from helpers.chip_ring_fixtures import ring as ring
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation


def test_breakers_appear_only_at_the_domain_boundaries(ring):
    report, _ = ring()
    # The domain is W01..W03; the ring walks the west side downwards.
    assert report["stage_result"]["breaks"] == [
        {"after_slot": "CNW", "cell": "mini__brk"},
        {"after_slot": "W01", "cell": "mini__brk"},
    ]
    segments = {
        (s["rail"], s["net"]): (s["from_slot"], s["to_slot"], s["domain"])
        for s in report["stage_result"]["rail_segments"]
    }
    assert segments == {
        ("DVDD", "core_DVDD"): ("W03", "W01", "core"),
        ("DVDD", "FLOAT_DVDD__1"): ("S01", "N01", None),
        ("DVSS", "core_DVSS"): ("W03", "W01", "core"),
        ("DVSS", "FLOAT_DVSS__1"): ("S01", "N01", None),
        ("VDD", "core_DVDD"): ("W03", "W01", "core"),
        ("VDD", "FLOAT_VDD__1"): ("S01", "N01", None),
        ("VSS", "core_DVSS"): ("S01", "W01", "core"),
    }


def _two_domains(root: str) -> dict:
    doc = request(root)
    doc["power_domains"].append(
        {
            "name": "aux",
            "supplies": [{"rail": "DVSS", "net": "vss"}],
            "pads": [
                {"slot": "E01", "cell": "mini__pwr", "rail": "DVDD"},
                {"slot": "E02", "cell": "mini__gnd", "rail": "DVSS"},
            ],
        }
    )
    doc["blocks"].append(
        {"id": "other", "slot": "C", "domain": "aux", "supplies": {"vdd": "vdd"}}
    )
    return doc


def test_two_domains_share_the_kept_ground_and_nothing_else(ring):
    report, out = ring(request_doc=_two_domains(ring.root))
    assert report["status"] == "pass", report["findings"]
    assert len(report["stage_result"]["breaks"]) == 4
    nets = {}
    for segment in report["stage_result"]["rail_segments"]:
        nets.setdefault(segment["rail"], []).append(segment["net"])
    assert sorted(nets["DVDD"]) == [
        "FLOAT_DVDD__1",
        "FLOAT_DVDD__2",
        "aux_DVDD",
        "core_DVDD",
    ]
    # VSS is kept across the breakers and each ground pad joins it to its DVSS,
    # so it takes the request's ground net.
    assert nets["VSS"] == ["vss"]
    assert sorted(nets["DVSS"]) == ["FLOAT_DVSS__1", "FLOAT_DVSS__2", "vss", "vss"]
    assert "vss" in (out / "mini_chip_padring.spice").read_text()


def test_domains_that_name_the_common_ground_differently_fail(ring):
    doc = _two_domains(ring.root)
    doc["power_domains"][1]["supplies"][0]["net"] = "agnd"
    report, _ = ring(request_doc=doc)
    assert codes(report) == ["chip.supply_net_conflict"]


def test_a_second_supply_pad_of_a_role_breaks_the_domain_before_it(ring):
    doc = request(ring.root)
    doc["power_domains"][0]["pads"] += [
        {"slot": "S01", "cell": "mini__pwr", "rail": "DVDD"},
        {"slot": "S02", "cell": "mini__gnd", "rail": "DVSS"},
    ]
    report, _ = ring(request_doc=doc)
    assert report["status"] == "pass", report["findings"]
    # The domain runs W03 -> S02 around the south-west corner; the second power
    # pad in ring order starts a second group.
    assert [b["after_slot"] for b in report["stage_result"]["breaks"]] == [
        "CSW",
        "S02",
        "CNW",
    ]
    nets = {
        s["net"] for s in report["stage_result"]["rail_segments"] if s["rail"] == "DVDD"
    }
    assert nets == {"core_DVDD", "core_DVDD__2", "FLOAT_DVDD__1"}


def test_an_unmatched_second_supply_pad_fails_naming_the_group(ring):
    doc = request(ring.root)
    doc["power_domains"][0]["pads"].append(
        {"slot": "S01", "cell": "mini__pwr", "rail": "DVDD"}
    )
    report, _ = ring(request_doc=doc)
    assert codes(report) == ["chip.domain_missing_ground"]


def test_a_domain_without_a_ground_pad_fails(ring):
    doc = request(ring.root)
    del doc["power_domains"][0]["pads"][1]
    report, _ = ring(request_doc=doc)
    assert codes(report) == ["chip.domain_missing_ground"]


def test_interleaved_domains_fail(ring):
    doc = _two_domains(ring.root)
    # in ring order: aux (E01, E02), core (N03), aux (N01), core (W03..W01)
    for slot, block in (("N03", "dut"), ("N01", "other")):
        doc["pads"].append(
            {
                "slot": slot,
                "io_type": "signal_bidir",
                "connects": {"block": block, "pin": slot},
            }
        )
    report, _ = ring(request_doc=doc)
    assert codes(report) == ["chip.domain_not_contiguous"] * 2


def test_a_domain_covering_every_slot_needs_no_breaker(ring):
    doc = request(ring.root)
    taken = {"W01", "W02", "W03"}
    doc["pads"] += [
        {
            "slot": slot["name"],
            "io_type": "signal_bidir",
            "connects": {"block": "dut", "pin": slot["name"]},
        }
        for slot in die()["pad_slots"]
        if slot["name"] not in taken
    ]
    report, _ = ring(request_doc=doc)
    assert report["status"] == "pass", report["findings"]
    assert report["stage_result"]["breaks"] == []
    assert {s["net"] for s in report["stage_result"]["rail_segments"]} == {
        "core_DVDD",
        "core_DVSS",
    }
