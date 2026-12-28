"""``klt gen --pdk-pcell`` supplies the PDK-variant environment variable a
family's vendor PCells read, from the variant ``--pdk`` resolved (issue #10492).

gf180mcu's ``cap_mim`` and ``metal_resistor`` read ``os.environ["GF_PDK_OPTION"]``
inside ``produce_impl``. The PDK's own autoload macro sets it; klt imports the
packages without that macro, so the draw failed unless the caller exported the
variable by hand. The toy vendor PCell below reads it the same way and records
what it saw, in the fabricated ``tmp_path`` style of ``test_pdk_pcell_raises.py``
(unique package/library/class names; CI downloads no PDK).
"""

import itertools
import json
import os
import sys

import klayout.db as kdb
import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools import pdk_pcell
from klayout_tools.cli import main
from klayout_tools.pdk_pcell import (
    PdkPCellError,
    generate_pdk_pcell,
    list_pdk_pcells,
)
from klayout_tools.pdk_pcell_env import variant_env_value

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_COUNTER = itertools.count()

#: Every draw asks for these, so two draws of one install are the identical
#: request KLayout answers from a live variant when one exists.
_PARAMS = {"w_um": 2.0}

#: ``produce_impl`` reads the variable as gf180mcu's ``cap_mim`` does, appends
#: what it saw to the module's ``SEEN``, and refuses option ``A`` with the
#: vendor's own ``TypeError`` so a failed draw is reachable too. The box is
#: one um taller per option letter, so the geometry says which option drew it.
_OPTION_PACKAGE = '''\
import os

import pya

SEEN = []


class {klass}(pya.PCellDeclarationHelper):
    """Toy vendor PCell that reads its PDK option from the environment."""

    def __init__(self):
        super().__init__()
        self.param("w_um", self.TypeDouble, "Box width (um)", default=2.0)

    def display_text_impl(self):
        return "ToyCap"

    def produce_impl(self):
        option = os.environ{read}
        SEEN.append(option)
        if option == "A":
            raise TypeError(f"Current stack ({{option}}) doesn't allow this option")
        layer = self.cell.layout().layer(pya.LayerInfo(1, 0))
        # D and E have the same layers, shape counts and bounding box.
        height = 4.0 if option == "E" else 1.0 + "ABCD".find(option or "A")
        if option in ("D", "E"):
            x = 100 if option == "E" else 0
            self.cell.shapes(self.layout.layer(2, 0)).insert(pya.Box(x, 0, x + 50, 50))
        self.cell.shapes(layer).insert(pya.DBox(0.0, 0.0, self.w_um, height))


class {libklass}(pya.Library):
    def __init__(self):
        super().__init__()
        self.description = "toy option-reading vendor PCell library"
        self.layout().register_pcell("ToyCap", {klass}())
        self.register("{library}")


{libklass}()
'''


class _Toy:
    """One fabricated install whose vendor PCell reads ``GF_PDK_OPTION``."""

    def __init__(self, tmp_path, variant, *, read='["GF_PDK_OPTION"]'):
        index = next(_COUNTER)
        self.variant = variant
        self.root = tmp_path / f"pdk_install_{index}"
        self.package = f"optionlib_env_{index}"
        self.library = f"option_vendor_lib_env_{index}"
        self.outputs = tmp_path
        self._draws = itertools.count()
        package_dir = (
            make_install(self.root, variant, assets=("klayout",))
            / "libs.tech"
            / "klayout"
            / "python"
            / self.package
        )
        package_dir.mkdir(parents=True)
        (package_dir / "__init__.py").write_text(
            _OPTION_PACKAGE.format(
                klass=f"ToyCapEnv{index}",
                libklass=f"ToyLibraryEnv{index}",
                library=self.library,
                read=read,
            )
        )

    @property
    def seen(self):
        """What the vendor PCell read, one entry per ``produce_impl`` run."""
        return sys.modules[self.package].SEEN

    @property
    def written(self):
        """The GDS files this install's draws have written so far."""
        return sorted(self.outputs.glob(f"{self.package}_*.gds"))

    def draw(self):
        """One ``--pdk-pcell`` request, with the same parameters every time:
        only the output path differs between two draws."""
        draw = next(self._draws)
        return generate_pdk_pcell(
            {
                "pdk_pcell": f"{self.library}/ToyCap",
                "pdk": {"variant": self.variant, "root": str(self.root)},
                "params": _PARAMS,
                "options": {"output": str(self.outputs / f"{self.package}_{draw}.gds")},
            }
        )

    def refused(self):
        """Draw, expecting the reuse refusal; returns its message. The
        exception is dropped here: its traceback would keep the refused
        request's frames alive past the assertion it is needed for."""
        with pytest.raises(PdkPCellError, match="was not drawn") as excinfo:
            self.draw()
        message = str(excinfo.value)
        del excinfo
        return message


def _box(layout):
    """The drawn box of the one vendor variant in a layout klt produced."""
    return str(layout.top_cell().dbbox())


def _set_option(monkeypatch, value):
    """Export ``GF_PDK_OPTION=value``; ``None`` leaves it unset for klt to supply."""
    if value is None:
        monkeypatch.delenv("GF_PDK_OPTION", raising=False)
    else:
        monkeypatch.setenv("GF_PDK_OPTION", value)


@pytest.fixture
def unset_option(monkeypatch):
    monkeypatch.delenv("GF_PDK_OPTION", raising=False)


@pytest.fixture
def held(monkeypatch):
    """Keep every layout klt draws alive, as a caller composing several
    devices in one process does. KLayout keeps a library variant for as long
    as a layout uses it, so this is what makes a second identical request a
    reuse. A test empties the list to let the variants go."""
    layouts = []
    produce = pdk_pcell.produce_pdk_pcell

    def produce_and_keep(*args, **kwargs):
        result = produce(*args, **kwargs)
        layouts.append(result[0])
        return result

    monkeypatch.setattr(pdk_pcell, "produce_pdk_pcell", produce_and_keep)
    return layouts


@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        ("gf180mcuA", ("GF_PDK_OPTION", "A")),
        ("gf180mcuD", ("GF_PDK_OPTION", "D")),
        # No option letter to read, or more than one: nothing is guessed.
        ("gf180mcu", None),
        ("gf180mcuD_custom", None),
        ("gf180mcu7", None),
        # Families whose vendor PCells read no variant variable.
        ("sky130A", None),
        ("ihp-sg13g2", None),
    ],
)
def test_variant_env_value(variant, expected):
    assert variant_env_value(variant) == expected


@pytest.mark.parametrize(
    ("variant", "option"), [("gf180mcuD", "D"), ("gf180mcuC", "C")]
)
def test_unset_variable_is_supplied_from_the_resolved_variant(
    tmp_path, unset_option, variant, option
):
    toy = _Toy(tmp_path, variant)

    report = toy.draw()

    assert toy.seen == [option]
    assert report["warnings"] == []
    # Scoped to the draw: nothing is left behind for the rest of the process.
    assert "GF_PDK_OPTION" not in os.environ


def test_cli_draws_with_the_variable_unset(tmp_path, unset_option, capsys):
    """The issue's command shape: ``--pdk`` names the variant, nothing exported."""
    toy = _Toy(tmp_path, "gf180mcuD")
    output = tmp_path / "c.gds"

    exit_code = main(
        [
            "gen",
            "--pdk",
            "gf180mcuD",
            "--pdk-root",
            str(toy.root),
            "--pdk-pcell",
            f"{toy.library}/ToyCap",
            "--cell-name",
            "c",
            "-o",
            str(output),
            "--format",
            "json",
        ]
    )

    assert exit_code == 0
    assert output.is_file()
    assert json.loads(capsys.readouterr().out)["warnings"] == []
    assert toy.seen == ["D"]


def test_inferred_value_does_not_leak_into_the_next_draw(tmp_path, unset_option):
    """A value klt inferred for one variant is gone before the next draw, so
    another variant in the same process gets its own -- not the first one's
    mistaken for a caller's."""
    first = _Toy(tmp_path, "gf180mcuD")
    second = _Toy(tmp_path, "gf180mcuC")

    first.draw()
    second.draw()
    first.draw()

    assert first.seen == ["D", "D"]
    assert second.seen == ["C"]
    assert "GF_PDK_OPTION" not in os.environ


def test_caller_value_reaches_the_pcell_unchanged(tmp_path, monkeypatch):
    monkeypatch.setenv("GF_PDK_OPTION", "D")
    toy = _Toy(tmp_path, "gf180mcuD")

    report = toy.draw()

    assert toy.seen == ["D"]
    assert report["warnings"] == []
    assert os.environ["GF_PDK_OPTION"] == "D"


def test_caller_value_that_disagrees_with_the_variant_is_kept_and_reported(
    tmp_path, monkeypatch
):
    """``--pdk gf180mcuD`` with a ``B`` already exported: klt does not override
    the caller, but the report says the PCell drew for another option."""
    monkeypatch.setenv("GF_PDK_OPTION", "B")
    toy = _Toy(tmp_path, "gf180mcuD")

    report = toy.draw()

    assert toy.seen == ["B"]
    assert os.environ["GF_PDK_OPTION"] == "B"
    (warning,) = report["warnings"]
    assert "GF_PDK_OPTION=B" in warning
    assert "GF_PDK_OPTION=D" in warning
    assert "gf180mcuD" in warning


def test_failed_draw_names_the_value_klt_supplied(tmp_path, unset_option):
    toy = _Toy(tmp_path, "gf180mcuA")

    with pytest.raises(PdkPCellError, match=f"{toy.library}/ToyCap") as excinfo:
        toy.draw()

    assert toy.seen == ["A"]
    message = str(excinfo.value)
    assert "klt set GF_PDK_OPTION=A" in message
    assert "gf180mcuA" in message
    # Restored after a failed draw too.
    assert "GF_PDK_OPTION" not in os.environ


def test_failed_draw_names_the_caller_value_and_the_resolved_one(tmp_path, monkeypatch):
    """A stale export is the likely cause, so the error gives both values."""
    monkeypatch.setenv("GF_PDK_OPTION", "A")
    toy = _Toy(tmp_path, "gf180mcuD")

    with pytest.raises(PdkPCellError) as excinfo:
        toy.draw()

    message = str(excinfo.value)
    assert "GF_PDK_OPTION=A" in message
    assert "GF_PDK_OPTION=D" in message
    assert "gf180mcuD" in message
    assert os.environ["GF_PDK_OPTION"] == "A"


def test_family_without_a_variant_variable_is_left_alone(tmp_path, unset_option):
    toy = _Toy(tmp_path, "sky130A", read='.get("GF_PDK_OPTION")')

    report = toy.draw()

    assert toy.seen == [None]
    assert report["warnings"] == []


@pytest.mark.parametrize(
    ("first", "second", "drawn", "wanted"),
    [
        # The caller's C is live; the variable is then unset and klt supplies D.
        ("C", None, "C", "D"),
        # klt's own D is live; the caller then exports B.
        (None, "B", "D", "B"),
    ],
)
def test_live_variant_drawn_under_another_option_is_not_reused(
    tmp_path, monkeypatch, held, first, second, drawn, wanted
):
    """KLayout answers a request from a live variant with the same parameters
    without running the vendor PCell again, so the variable klt holds is never
    read: before the fix the second request wrote the first option's geometry
    and reported the second option."""
    toy = _Toy(tmp_path, "gf180mcuD")
    _set_option(monkeypatch, first)
    toy.draw()
    (live,) = held
    box = _box(live)
    _set_option(monkeypatch, second)

    message = toy.refused()

    assert f"drawn under GF_PDK_OPTION={drawn}" in message
    assert f"GF_PDK_OPTION={wanted} draws" in message
    # Refused, not redrawn: the vendor ran once, the layout that holds the
    # variant is as it was, and the refused request wrote nothing.
    assert toy.seen == [drawn]
    assert _box(live) == box
    assert len(toy.written) == 1
    assert os.environ.get("GF_PDK_OPTION") == second

    # Once nothing holds the variant, the identical request is drawn afresh.
    del live
    held.clear()
    toy.draw()

    assert toy.seen == [drawn, wanted]
    assert _box(held[0]) != box


def test_live_variant_klt_did_not_draw_is_not_reused(tmp_path, monkeypatch):
    """Another caller of the library drew the variant with ``D`` exported and
    still holds it. klt cannot tell what it was drawn under, and stack ``A``
    -- which refuses this cell -- must not be handed ``D``'s geometry."""
    toy = _Toy(tmp_path, "gf180mcuA")
    list_pdk_pcells("gf180mcuA", str(toy.root))
    monkeypatch.setenv("GF_PDK_OPTION", "D")
    other = kdb.Layout()
    other.create_cell("ToyCap", toy.library, _PARAMS)
    monkeypatch.delenv("GF_PDK_OPTION")

    message = toy.refused()

    assert "cannot verify" in message
    assert "klt set GF_PDK_OPTION=A" in message
    assert toy.seen == ["D"]
    assert toy.written == []
    assert "GF_PDK_OPTION" not in os.environ

    # With the other layout gone the vendor runs for A, and refuses as it
    # does in a process of its own.
    other._destroy()
    with pytest.raises(PdkPCellError, match="failed while producing geometry"):
        toy.draw()

    assert toy.seen == ["D", "A"]
    assert toy.written == []


def test_live_variant_drawn_under_the_same_option_is_reused(
    tmp_path, unset_option, held
):
    """Two identical devices for one option share the variant, as before: the
    refusal is for a variant that may be another option's geometry."""
    toy = _Toy(tmp_path, "gf180mcuD")

    toy.draw()
    report = toy.draw()

    assert toy.seen == ["D"]
    assert report["warnings"] == []
    assert len(toy.written) == 2
    assert _box(held[0]) == _box(held[1])
    del held[0]
    toy.draw()
    assert toy.seen == ["D"]


def test_refused_request_does_not_keep_the_variant_live(tmp_path, monkeypatch, held):
    """The refusal's advice is to release the layout holding the variant. That
    has to be enough while the refusal itself is still being handled, so the
    refused request must not hold the variant too."""
    toy = _Toy(tmp_path, "gf180mcuD")
    _set_option(monkeypatch, "C")
    toy.draw()
    _set_option(monkeypatch, None)

    with pytest.raises(PdkPCellError, match="was not drawn") as excinfo:
        toy.draw()
    held.clear()
    toy.draw()

    assert excinfo.value is not None
    assert toy.seen == ["C", "D"]


@pytest.mark.parametrize("refresh_option", ["A", "E"])
def test_refreshed_variant_cannot_supply_another_options_geometry(
    tmp_path, unset_option, monkeypatch, held, refresh_option
):
    toy = _Toy(tmp_path, "gf180mcuD")
    toy.draw()
    library = kdb.Library.library_by_name(toy.library)
    source = library.layout().top_cell()
    original_box = source.bbox()
    monkeypatch.setenv("GF_PDK_OPTION", refresh_option)
    library.layout().refresh()
    monkeypatch.delenv("GF_PDK_OPTION")

    assert toy.seen == ["D", refresh_option]
    if refresh_option == "E":
        assert source.bbox() == original_box
        assert source.bbox_per_layer(library.layout().layer(2, 0)) == kdb.Box(
            100, 0, 150, 50
        )
    toy.refused()
    assert len(toy.written) == 1
    assert "GF_PDK_OPTION" not in os.environ


def test_failed_draw_releases_variant_while_exception_is_held(tmp_path, monkeypatch):
    toy = _Toy(tmp_path, "gf180mcuD")
    monkeypatch.setenv("GF_PDK_OPTION", "A")
    with pytest.raises(PdkPCellError, match="failed while producing geometry") as error:
        toy.draw()

    assert toy.written == []
    monkeypatch.delenv("GF_PDK_OPTION")
    report = toy.draw()

    assert "GF_PDK_OPTION=A" in str(error.value)
    assert report["warnings"] == []
    assert toy.seen == ["A", "D"]
    assert len(toy.written) == 1


def test_refresh_cannot_make_a_failed_draw_eligible_for_reuse(
    tmp_path, unset_option, monkeypatch
):
    toy = _Toy(tmp_path, "gf180mcuA")
    with pytest.raises(PdkPCellError, match="failed while producing geometry") as first:
        toy.draw()

    monkeypatch.setenv("GF_PDK_OPTION", "D")
    kdb.Library.library_by_name(toy.library).layout().refresh()
    monkeypatch.delenv("GF_PDK_OPTION")
    with pytest.raises(PdkPCellError, match="failed while producing geometry"):
        toy.draw()

    assert "GF_PDK_OPTION=A" in str(first.value)
    assert toy.seen == ["A", "A"]
    assert toy.written == []
