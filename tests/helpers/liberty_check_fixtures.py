"""Plain fixtures shared by the `klt liberty check` test modules (issue #9384).

The convention of ``helpers/netlist_batch_fakes.py``: these are plain
helpers, not pytest fixtures, and each test module keeps its own thin
``offline`` wrapper around :func:`go_offline`, so a fixture name is never
shared between modules. ``HEADER`` / ``INV`` are hand-written Liberty text
in the grammar ``klt characterize`` emits -- no vendor or PDK file.
"""

from __future__ import annotations

import subprocess

from klayout_tools.cli import main

#: A library header: units as declared, ``nom_*``, one operating condition, a
#: bus type, a 2 x 2 lookup template ``tpl`` and a 1-D ``con``.
HEADER = """\
library ({name}) {{
  delay_model : table_lookup;
  time_unit : "1ns";
  voltage_unit : "1V";
  leakage_power_unit : "1nW";
  capacitive_load_unit (1, pf);
  nom_process : 1;
  nom_temperature : 25;
  nom_voltage : 1.8;
  operating_conditions (tt) {{
    process : 1;
    temperature : 25;
    voltage : 1.8;
  }}
  default_operating_conditions : tt;
  type (bus8) {{
    base_type : array;
    data_type : bit;
    bit_width : 8;
    bit_range : "[7:0]";
    downto : true;
  }}
  lu_table_template (tpl) {{
    variable_1 : input_net_transition;
    variable_2 : total_output_net_capacitance;
    index_1 ("0.01, 0.05");
    index_2 ("0.001, 0.01");
  }}
  lu_table_template (con) {{
    variable_1 : constrained_pin_transition;
    index_1 ("0.01, 0.05, 0.1");
  }}
"""

#: The ``inv`` cell: two input/output pins, an 8-bit bus and two supply pins,
#: with a clear arc on A, two conditional arcs on Y for the same pin pair,
#: and a bus setup constraint on D.
INV = """\
  cell (inv) {
    area : 1.0;
    pin (A) {
      direction : input;
      timing () {
        related_pin : "Y";
        timing_type : clear;
        when : "!A";
        cell_rise (scalar) { values (0.5); }
      }
    }
    pin (Y) {
      direction : output;
      function : "A'";
      timing () {
        related_pin : "A";
        timing_sense : negative_unate;
        timing_type : combinational;
        cell_rise (tpl) { values ("0.1, 0.2", "0.3, 0.4"); }
        cell_fall (tpl) {
          index_1 ("0.01, 0.05");
          index_2 ("0.001, 0.01");
          values ("0.1, 0.2", "0.3, 0.4");
        }
        rise_transition (scalar) { values (0.05); }
      }
      timing () {
        related_pin : "A";
        timing_sense : positive_unate;
        timing_type : combinational;
        when : "!A";
        cell_rise (tpl) { values ("0.1, 0.2", "0.3, 0.4"); }
      }
    }
    bus (D) {
      bus_type : bus8;
      direction : input;
      timing () {
        related_pin : "CLK";
        timing_type : setup_rising;
        rise_constraint (con) { values (0.1, 0.2, 0.3); }
      }
    }
    pg_pin (VPWR) { pg_type : primary_power; }
    pg_pin (VGND) { pg_type : primary_ground; }
  }
}
"""


def library(name: str, cells: str = INV) -> str:
    """A complete library ``name`` holding ``cells``."""
    return HEADER.format(name=name) + cells


def write(tmp_path, name: str, text: str):
    path = tmp_path / name
    path.write_text(text)
    return path


def check(capsys, *args: str) -> tuple[int, str, str]:
    """Run ``klt liberty check *args``; its exit code, stdout and stderr."""
    code = main(["liberty", "check", *args])
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def go_offline(monkeypatch, tmp_path) -> None:
    """No PDK root to resolve, and no process the command could launch: the
    check must be pure Python over the files it is given."""
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "no-pdk"))
    monkeypatch.delenv("PDK", raising=False)

    def explode(*args, **kwargs):
        raise AssertionError(f"klt liberty check launched a process: {args}")

    monkeypatch.setattr(subprocess, "run", explode)
    monkeypatch.setattr(subprocess, "Popen", explode)
