"""Issue #11383: how many ``INTERCONNECT`` entries an SDF carries, and how
many of them carry a delay.

``klt place-and-route``'s lumped SPEF puts every load pin at zero ohms, so
its ``write_sdf`` output can carry an ``INTERCONNECT`` population whose every
``min:typ:max`` triplet is zero -- timing-empty for a ``klt
functional-verification`` run that selects ``entries: "interconnect"``, while
both reports say the annotation applied. ``sdf_syntax.interconnect_delay_counts``
is the one count both verbs report; these tests pin its classification (any
member of any triplet, whatever corner a run selects) and its structural walk,
and the ``spef_sta.sdf_interconnect_delays`` field.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from klayout_tools import place_and_route_sta
from klayout_tools.place_and_route import run_place_and_route
from klayout_tools.sdf_syntax import delay_is_zero, interconnect_delay_counts

_FIXTURE = (
    Path(__file__).parent / "fixtures" / "sdf_time_unit" / "asap7_seq_opensta.sdf"
)

_SDF = """\
(DELAYFILE
  (SDFVERSION "3.0")
  (DIVIDER .)
  (TIMESCALE 1ns)
  (CELL (CELLTYPE "top") (INSTANCE)
    (DELAY (ABSOLUTE
      (INTERCONNECT b0.Z b1.A (0.000:0.000:0.000))
      (INTERCONNECT ui_in[3] u1.A (0.1:0.2:0.3) (0:0:0))
      (INTERCONNECT a[2] b[10] ())
      (INTERCONNECT (p) (q) ((1:2:3) (0:0:0)))
      (INTERCONNECT (p) (q) ((0:0:0) (0:0:0)))
      // (INTERCONNECT in_a_comment y (1:1:1))
      (INTERCONNECT /* (INTERCONNECT x y (1:1:1)) */ m n (0.0,0.0))
      (IOPATH a y (1:2:3))
      (INTERCONNECT min_only n2 (0.001:0:0))
    ))
    (DELAY (INCREMENT
      (INTERCONNECT c d (0:0:0))
    ))
  )
  (CELL (CELLTYPE "INTERCONNECT_not_an_entry") (INSTANCE u)
    (DELAY (ABSOLUTE (IOPATH a y (5:5:5))))
  )
)
"""


def test_counts_every_entry_and_the_non_zero_ones():
    assert interconnect_delay_counts(_SDF) == (8, 3)


def test_real_opensta_output_with_an_all_zero_population():
    """The committed ASAP7 ``write_sdf`` fixture: 23 net entries, every
    triplet zero -- the shape the issue reports, ``0 of 23``."""
    assert interconnect_delay_counts(_FIXTURE.read_text(encoding="utf-8")) == (23, 0)


def test_root_level_delay_and_empty_text():
    root = (
        "(DELAYFILE (TIMESCALE 1ns) (DELAY (ABSOLUTE"
        " (INTERCONNECT a b (0.5:0.5:0.5)))))"
    )
    assert interconnect_delay_counts(root) == (1, 1)
    assert interconnect_delay_counts("") == (0, 0)
    assert interconnect_delay_counts('(DELAYFILE (SDFVERSION "3.0")') == (0, 0)


@pytest.mark.parametrize(
    ("delay", "zero"),
    [
        ("(0.000:0.000:0.000)", True),
        ("(0.0,0.0)", True),
        ("()", True),
        ("  ", True),
        ("(0.1:0.2:0.3)", False),
        ("(0:0:0) (0:0:1)", False),
        ("(1e-3:0:0)", False),
        ("t_rise", False),
        ("`DLY", False),
    ],
)
def test_delay_is_zero_reads_every_member_and_no_identifier(delay, zero):
    assert delay_is_zero(delay) is zero


@pytest.mark.parametrize(
    "entry",
    [
        "(INTERCONNECT u0.y u_inv.a (0.000:0.000:0.000))",
        "(INTERCONNECT a[2] b[10] (0.1:0.2:0.3) (0:0:0))",
        "(INTERCONNECT const_drive_0.LO uio_oe[0] (0.5:0.5:0.5))",
    ],
)
def test_shared_zero_rule_with_the_interconnect_drop_passes(entry):
    """The counted-exemption passes and the count agree on what "zero" is."""
    from klayout_tools.functional_verification_sdf import (
        _sdf_interconnect_is_zero_delay,
    )

    head = re.match(r"\(INTERCONNECT\s+(\S+)\s+(\S+)", entry)
    assert head is not None
    assert _sdf_interconnect_is_zero_delay(entry) is delay_is_zero(entry[head.end() :])


# -- `klt place-and-route`: spef_sta.sdf_interconnect_delays ------------------


def test_par_reports_the_written_sdfs_interconnect_counts(tmp_path, monkeypatch):
    from test_sdf_time_unit import _par_env

    request_path = _par_env(tmp_path, monkeypatch, post_route_sdf=True)

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert spef_sta["sdf_interconnect_delays"] == {"total": 23, "non_zero": 0}


def test_par_sdf_interconnect_delays_follow_a_rewrite(tmp_path, monkeypatch):
    """Counted after the optional time-unit rewrite, from the delivered file."""
    from test_sdf_time_unit import _OPENSTA_SDF, _par_env

    request_path = _par_env(
        tmp_path, monkeypatch, post_route_sdf=True, post_route_sdf_time_unit="1ns"
    )
    rewritten = _OPENSTA_SDF.replace(
        "(INTERCONNECT clk f1.CLK (0.000:0.000:0.000))",
        "(INTERCONNECT clk f1.CLK (4.000:4.000:4.000))",
    )
    inner = place_and_route_sta.run_openroad

    def run(script_path, *args, **kwargs):
        result = inner(script_path, *args, **kwargs)
        for line in Path(script_path).read_text(encoding="utf-8").splitlines():
            if line.startswith("write_sdf "):
                Path(line.split()[-1]).write_text(rewritten, encoding="utf-8")
        return result

    monkeypatch.setattr(place_and_route_sta, "run_openroad", run)
    spef_sta = run_place_and_route(request_path)["spef_sta"]
    assert spef_sta["sdf_time_unit"] == "1ns"
    assert spef_sta["sdf_interconnect_delays"] == {"total": 23, "non_zero": 1}


def test_par_without_sdf_adds_no_field(tmp_path, monkeypatch):
    from test_place_and_route import (
        _setup_success_env,
        _stub_merge_def_to_gds,
        _stub_openroad_success_with_post_route_spef,
        _stub_run_extract_for_post_route_spef,
    )

    request_path = _setup_success_env(tmp_path, monkeypatch, post_route_spef=True)
    _stub_openroad_success_with_post_route_spef(monkeypatch, writes_sdf=None)
    _stub_merge_def_to_gds(monkeypatch)
    _stub_run_extract_for_post_route_spef(monkeypatch)

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert spef_sta["sdf_path"] is None
    assert "sdf_interconnect_delays" not in spef_sta


def test_sdf_interconnect_fields_unit(tmp_path):
    assert place_and_route_sta._sdf_interconnect_fields(None) == {}
    assert (
        place_and_route_sta._sdf_interconnect_fields(str(tmp_path / "nope.sdf")) == {}
    )
    sdf = tmp_path / "x.sdf"
    sdf.write_text(_SDF, encoding="utf-8")
    assert place_and_route_sta._sdf_interconnect_fields(str(sdf)) == {
        "sdf_interconnect_delays": {"total": 8, "non_zero": 3}
    }
