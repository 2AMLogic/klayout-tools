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

import pytest

from helpers.pdk_install_fixtures import make_install
from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from klayout_tools.pdk_pcell import PdkPCellError, generate_pdk_pcell
from klayout_tools.pdk_pcell_env import variant_env_value

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_COUNTER = itertools.count()

#: ``produce_impl`` reads the variable as gf180mcu's ``cap_mim`` does, appends
#: what it saw to the module's ``SEEN``, and refuses option ``A`` with the
#: vendor's own ``TypeError`` so a failed draw is reachable too.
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
        self.cell.shapes(layer).insert(pya.DBox(0.0, 0.0, self.w_um, 1.0))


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

    def draw(self):
        """One ``--pdk-pcell`` request. Each asks for a new width, so KLayout
        produces a fresh variant instead of reusing one the library cached."""
        draw = next(self._draws)
        return generate_pdk_pcell(
            {
                "pdk_pcell": f"{self.library}/ToyCap",
                "pdk": {"variant": self.variant, "root": str(self.root)},
                "params": {"w_um": 2.0 + draw},
                "options": {"output": str(self.outputs / f"{self.package}_{draw}.gds")},
            }
        )


@pytest.fixture
def unset_option(monkeypatch):
    monkeypatch.delenv("GF_PDK_OPTION", raising=False)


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
