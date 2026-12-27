"""Tests for `klt sim` deck-unit ``pre_osdi`` classification and runner-side
``$VAR``/``~`` expansion (issue #4881, ``src/klayout_tools/sim_deck_expand.py``).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from klayout_tools import sim
from klayout_tools import sim_deck_expand as sde
from klayout_tools import sim_decks as sd
from test_sim_decks import deck_request


class TestPreOsdiAndRunnerExpansion:
    def _deck(self, tmp_path: Path, body: str) -> dict:
        request = deck_request(tmp_path, decks=[{"id": "u0", "deck": "deck.spice"}])
        (tmp_path / "deck.spice").write_text(body, encoding="utf-8")
        return request

    def test_env_var_pre_osdi_left_to_the_executing_host(self, tmp_path, monkeypatch):
        monkeypatch.delenv("PDK_ROOT", raising=False)
        lib = "$PDK_ROOT/sky130A/libs.tech/ngspice/sky130.lib.spice"
        osdi = "${PDK_ROOT}/sky130A/osdi/bsim.osdi"
        request = self._deck(
            tmp_path,
            f'* deck\n.lib {lib} tt\n.control\npre_osdi {osdi}\npre_osdi "{osdi}"\n'
            ".endc\n",
        )
        unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
        assert unit["includes"] == []
        assert unit["host_resolved"] == [lib, osdi, osdi]

    def test_relative_pre_osdi_staged_not_scanned(self, tmp_path):
        (tmp_path / "bsim.osdi").write_bytes(b"\xff\x00.include nothing.spice\n")
        request = self._deck(tmp_path, "* deck\n.control\npre_osdi bsim.osdi\n.endc\n")
        unit = sd.plan_deck_units(request, request_dir=str(tmp_path))[0]
        assert unit["includes"] == [
            {"staged": str(tmp_path / "bsim.osdi"), "name": "bsim.osdi"}
        ]

    def test_absolute_pre_osdi_rejected_naming_pdk_root_spelling(self, tmp_path):
        request = self._deck(tmp_path, f"* deck\npre_osdi {tmp_path}/x.osdi\n")
        with pytest.raises(sim.SimError, match=r"`pre_osdi` target.*\$PDK_ROOT/<rel"):
            sd.plan_deck_units(request, request_dir=str(tmp_path))

    def test_unresolved_pre_osdi_rejected(self, tmp_path):
        request = self._deck(tmp_path, "* deck\npre_osdi missing.osdi\n")
        with pytest.raises(sim.SimError, match="does not resolve to a readable"):
            sd.plan_deck_units(request, request_dir=str(tmp_path))

    def test_runner_expands_env_without_touching_deck_bytes(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("PDK_ROOT", "/opt/pdk")
        deck = (
            "* deck\n.lib $PDK_ROOT/a.lib tt\n.include ${PDK_ROOT}/b.spice\n"
            "pre_osdi $PDK_ROOT/c.osdi\n.lib tt\n.endl tt\n"
        )
        unit_dir = tmp_path / "unit"
        unit_dir.mkdir()
        (unit_dir / "deck.spice").write_text(deck, encoding="utf-8")
        unit = {"deck": {"name": "deck.spice"}, "includes": []}
        run_name = sde.prepare_run_deck(unit, unit_dir=str(unit_dir))
        assert run_name == ".klt-expanded-deck.spice"
        assert (unit_dir / "deck.spice").read_text(encoding="utf-8") == deck
        assert (unit_dir / run_name).read_text(encoding="utf-8") == (
            "* deck\n.lib /opt/pdk/a.lib tt\n.include /opt/pdk/b.spice\n"
            "pre_osdi /opt/pdk/c.osdi\n.lib tt\n.endl tt\n"
        )

    def test_runner_leaves_plain_deck_alone(self, tmp_path):
        (tmp_path / "deck.spice").write_text("* deck\n.end\n", encoding="utf-8")
        unit = {"deck": {"name": "deck.spice"}, "includes": []}
        assert sde.prepare_run_deck(unit, unit_dir=str(tmp_path)) == "deck.spice"


class TestCommentedDirectives:
    """A trailing ``$``/``;`` comment is not part of the target, on the
    executing host as on the submitting one (#10305)."""

    @pytest.mark.parametrize("comment", [" $ c", " ; c"])
    @pytest.mark.parametrize(
        "line, found",
        [
            (".include x.inc@c%", ("`.include`", "x.inc")),
            (".inc ./x.inc@c%", ("`.include`", "./x.inc")),
            ('.include "x.inc"@c%', ("`.include`", "x.inc")),
            (".lib x.lib tt@c%", ("`.lib`", "x.lib")),
            ('.lib "x.lib" tt@c%', ("`.lib`", "x.lib")),
            ('.include "a $ b.inc"@c%', ("`.include`", "a $ b.inc")),
            ('.include "a ; b.inc" ; c', ("`.include`", "a ; b.inc")),
            (".include O'Brien.inc@c%", ("`.include`", "O'Brien.inc")),
            (".lib tt", None),
        ],
    )
    def test_scan_reads_the_target_without_the_comment(self, line, found, comment):
        read = sde.closure_directive_target(line.replace("@c%", comment), where="w")
        assert read == found

    @pytest.mark.parametrize("comment", [" $ c", " ; c"])
    @pytest.mark.parametrize("line", [".lib tt@c%", ".lib 'tt'@c%", ".LIB tt@c%"])
    def test_scan_still_refuses_a_commented_lib_section_definition(self, line, comment):
        with pytest.raises(
            sim.SimError, match="deck-list requests reject a trailing comment"
        ):
            sde.closure_directive_target(line.replace("@c%", comment), where="w")

    @pytest.mark.parametrize("comment", [" $ c", " ; c", " $", " ;"])
    @pytest.mark.parametrize(
        "line, found",
        [
            (".lib tt@c%", None),
            (".lib 'tt'@c%", None),
            (".LIB tt@c%", None),
            (".lib x.lib tt@c%", ("`.lib`", "x.lib")),
            (".include x.inc@c%", ("`.include`", "x.inc")),
        ],
    )
    def test_scan_reads_a_library_file_line_in_library_context(
        self, line, found, comment
    ):
        read = sde.closure_directive_target(
            line.replace("@c%", comment), where="w", library=True
        )
        assert read == found

    def test_scan_keeps_a_bare_lib_section_definition_a_definition_in_a_library(self):
        found = sde.closure_directive_target(".lib tt", where="w", library=True)
        assert found is None

    @pytest.mark.parametrize(
        "lines, found",
        [
            ([".lib tt // c"], None),
            ([".lib tt //c"], None),
            ([".lib tt $c"], None),
            ([".lib tt $c dd"], None),
            ([".lib 'tt' $c"], None),
            ([".LIB tt // c"], None),
            ([".lib", "+ tt"], None),
            ([".lib", "+ tt ; c"], None),
            ([".lib", "", "+ tt"], None),
            ([".lib ; c", "+ tt"], None),
            ([".lib tt //", "+ // c"], None),
            ([".lib tt $c", "+ xx"], ("`.lib`", "tt")),
            ([".lib y.lib $c"], None),
            ([".lib tt c//d"], ("`.lib`", "tt")),
            ([".lib tt /c"], ("`.lib`", "tt")),
            ([".lib tt xx"], ("`.lib`", "tt")),
            ([".lib x.lib tt // c"], ("`.lib`", "x.lib")),
            ([".lib x.lib tt $c"], ("`.lib`", "x.lib")),
            ([".lib x.lib tt", "+ xx"], ("`.lib`", "x.lib")),
            ([".lib", "+ x.lib tt"], ("`.lib`", "x.lib")),
            ([".lib ; c", "+ x.lib tt ; nested"], ("`.lib`", "x.lib")),
            ([".lib x.lib", "+ tt"], ("`.lib`", "x.lib")),
            (["  .lib", "+ tt", "+ xx"], ("`.lib`", "tt")),
            ([".lib $PDK_ROOT/x.lib tt"], ("`.lib`", "$PDK_ROOT/x.lib")),
            ([".lib", "+ $PDK_ROOT/x.lib tt"], ("`.lib`", "$PDK_ROOT/x.lib")),
            ([".lib $PDK_ROOT/x.lib tt $c"], ("`.lib`", "$PDK_ROOT/x.lib")),
            ([".include x.inc // c"], ("`.include`", "x.inc")),
            ([".include", "+ x.inc"], None),
        ],
    )
    def test_scan_reads_a_lib_card_inside_a_library_like_ngspice(self, lines, found):
        read = sde.closure_directive_target(
            lines[0], where="w", library=True, lines=lines, index=1
        )
        assert read == found

    @pytest.mark.parametrize(
        "lines, problem",
        [
            ([".lib"], "0 argument(s)"),
            ([".lib", "* c"], "0 argument(s)"),
            ([".lib", "+ ; c"], "0 argument(s)"),
            ([".lib tt xx yy"], "3 argument(s)"),
            ([".lib 'tt"], "No closing quotation"),
            ([".lib", "+ 'tt"], "No closing quotation"),
        ],
    )
    def test_scan_still_refuses_malformed_lib_cards_inside_a_library(
        self, lines, problem
    ):
        with pytest.raises(sim.SimError) as refused:
            sde.closure_directive_target(
                lines[0], where="w", library=True, lines=lines, index=1
            )
        assert f"unsupported `.lib` directive form ({problem})" in str(refused.value)

    @pytest.mark.parametrize(
        "lines, problem",
        [
            ([".lib tt // c"], "3 argument(s)"),
            ([".lib", "+ tt"], "0 argument(s)"),
            ([".lib ; c", "+ tt"], "0 argument(s)"),
            ([".lib", "+ x.lib tt"], "0 argument(s)"),
        ],
    )
    def test_scan_joins_no_continuation_outside_a_library(self, lines, problem):
        with pytest.raises(sim.SimError) as refused:
            sde.closure_directive_target(lines[0], where="w", lines=lines, index=1)
        assert f"unsupported `.lib` directive form ({problem})" in str(refused.value)

    def test_scan_without_the_following_lines_reads_the_physical_line_alone(self):
        with pytest.raises(sim.SimError, match="0 argument\\(s\\)"):
            sde.closure_directive_target(".lib", where="w", library=True)
        assert (
            sde.closure_directive_target(".lib tt // c", where="w", library=True)
            is None
        )
        assert sde.closure_directive_target(".lib tt $c", where="w") == ("`.lib`", "tt")

    @pytest.mark.parametrize(
        "header",
        [
            ".lib tt ; c\n",
            ".lib tt $ c\n",
            ".lib tt // c\n",
            ".lib tt $c\n",
            ".lib\n+ tt\n",
            ".lib ; c\n+ tt\n",
        ],
    )
    def test_runner_ships_each_header_form_as_written(
        self, tmp_path, monkeypatch, header
    ):
        monkeypatch.setenv("PDK_ROOT", "/opt/pdk")
        unit_dir = tmp_path / "unit"
        unit_dir.mkdir()
        (unit_dir / "deck.spice").write_text(
            "* deck\n.lib x.lib tt\n", encoding="utf-8"
        )
        (unit_dir / "x.lib").write_text(
            f"* lib\n{header}.include ${{PDK_ROOT}}/y.spice $ m\n.endl tt\n",
            encoding="utf-8",
        )
        unit = {"deck": {"name": "deck.spice"}, "includes": [{"name": "x.lib"}]}
        assert sde.prepare_run_deck(unit, unit_dir=str(unit_dir)) == "deck.spice"
        assert (unit_dir / "x.lib").read_text(encoding="utf-8") == (
            f"* lib\n{header}.include /opt/pdk/y.spice $ m\n.endl tt\n"
        )

    @pytest.mark.parametrize("line", [".lib tt ; c", ".lib x.inc tt ; c"])
    def test_runner_leaves_a_lib_line_it_cannot_expand_alone(self, line):
        assert sde.expand_directive_line(line + "\n") == line + "\n"

    def test_runner_expands_a_library_reference_and_keeps_its_commented_header(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("PDK_ROOT", "/opt/pdk")
        unit_dir = tmp_path / "unit"
        unit_dir.mkdir()
        (unit_dir / "deck.spice").write_text(
            "* deck\n.lib x.lib tt\n", encoding="utf-8"
        )
        (unit_dir / "x.lib").write_text(
            ".lib tt $ c\n.include ${PDK_ROOT}/y.spice $ m\n.endl tt\n",
            encoding="utf-8",
        )
        unit = {"deck": {"name": "deck.spice"}, "includes": [{"name": "x.lib"}]}
        assert sde.prepare_run_deck(unit, unit_dir=str(unit_dir)) == "deck.spice"
        assert (unit_dir / "x.lib").read_text(encoding="utf-8") == (
            ".lib tt $ c\n.include /opt/pdk/y.spice $ m\n.endl tt\n"
        )

    @pytest.mark.parametrize("comment", [" $ c", " ; c"])
    @pytest.mark.parametrize(
        "line, expected",
        [
            (".include $PDK_ROOT/a.spice@c%", ".include /opt/pdk/a.spice@c%"),
            (".inc ${PDK_ROOT}/a.spice@c%", ".inc /opt/pdk/a.spice@c%"),
            ('.include "$PDK_ROOT/a.spice"@c%', '.include "/opt/pdk/a.spice"@c%'),
            (".lib $PDK_ROOT/a.lib tt@c%", ".lib /opt/pdk/a.lib tt@c%"),
            (
                "  .INCLUDE $PDK_ROOT/a.spice@c%\r\n",
                "  .INCLUDE /opt/pdk/a.spice@c%\r\n",
            ),
        ],
    )
    def test_expansion_keeps_the_comment(
        self, tmp_path, monkeypatch, line, expected, comment
    ):
        monkeypatch.setenv("PDK_ROOT", "/opt/pdk")
        expanded = sde.expand_directive_line(line.replace("@c%", comment))
        assert expanded == expected.replace("@c%", comment)

    def test_expansion_keeps_the_comment_after_a_requoted_target(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("KLT_INC", "/opt/pdk models")
        line = '.include "${KLT_INC}/a.spice" $ models\n'
        assert sde.expand_directive_line(line) == (
            '.include "/opt/pdk models/a.spice" $ models\n'
        )

    @pytest.mark.parametrize(
        "line",
        [
            '.include "a $ b.inc" $ c\n',
            '.include "a ; b.inc"\n',
            ".include O'Brien.inc $ c\n",
        ],
    )
    def test_filename_keeps_its_own_comment_markers(self, tmp_path, line):
        assert sde.expand_directive_line(line) == line

    def test_unset_variable_with_comment_is_left_to_the_engine(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.delenv("KLT_INC", raising=False)
        line = ".include $KLT_INC/a.spice $ models\n"
        assert sde.expand_directive_line(line) == line

    def test_runner_expands_a_commented_deck_into_the_sidecar_only(
        self, tmp_path, monkeypatch
    ):
        monkeypatch.setenv("PDK_ROOT", "/opt/pdk")
        monkeypatch.setenv("KLT_INC", "/opt/pdk models")
        (tmp_path / "x.inc").write_text(
            ".include ${KLT_INC}/y.sp ; nested $ models\n", encoding="utf-8"
        )
        deck = (
            "* deck\n.lib $PDK_ROOT/a.lib tt $ corner\n"
            '.include "${KLT_INC}/b.spice" ; models\n'
            ".include x.inc $ nested\n"
            ".lib tt\n.endl tt\n"
        )
        unit_dir = tmp_path / "unit"
        unit_dir.mkdir()
        (unit_dir / "deck.spice").write_text(deck, encoding="utf-8")
        (unit_dir / "x.inc").write_bytes((tmp_path / "x.inc").read_bytes())
        unit = {
            "deck": {"name": "deck.spice"},
            "includes": [{"name": "x.inc"}],
        }
        run_name = sde.prepare_run_deck(unit, unit_dir=str(unit_dir))
        assert run_name == ".klt-expanded-deck.spice"
        assert (unit_dir / "deck.spice").read_text(encoding="utf-8") == deck
        assert (unit_dir / run_name).read_text(encoding="utf-8") == (
            "* deck\n.lib /opt/pdk/a.lib tt $ corner\n"
            '.include "/opt/pdk models/b.spice" ; models\n'
            ".include x.inc $ nested\n"
            ".lib tt\n.endl tt\n"
        )
        # A staged include is expanded in place, its comment kept too.
        assert (unit_dir / "x.inc").read_text(encoding="utf-8") == (
            '.include "/opt/pdk models/y.sp" ; nested $ models\n'
        )
