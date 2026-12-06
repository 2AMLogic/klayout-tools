"""``gen_pcells._common_params.DynamicPCellAttrs`` stays a typing-only mixin
(issue #8418).

Every ``klt gen`` PCell class lists ``DynamicPCellAttrs`` ahead of
``kdb.PCellDeclarationHelper`` so ``mypy`` resolves the params KLayout
installs at runtime. That is only free of runtime effect while the mixin
compiles to an empty class: a ``__getattr__`` that escapes its
``if TYPE_CHECKING:`` block would silently turn every misspelled attribute
on all 15 PCell classes into ``None`` instead of an ``AttributeError``, and a
module-scope ``klayout.db`` import would break the package's lazy-import
discipline.

The mixin must also not weaken type-checking: it declares only the ``Type*``
constants, never a blanket ``__getattr__ -> Any``, so a misspelled attribute
(``self.layotu`` for ``self.layout``) is still an ``attr-defined`` error.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).parent.parent

_MIXIN_CONTRACT = """
import sys

import klayout.db as kdb

from klayout_tools.gen import _build_pcell_classes
from klayout_tools.gen_pcells._common_params import DynamicPCellAttrs

# The mixin itself: no runtime attributes of its own, so it can never
# shadow PCellDeclarationHelper's methods or intercept attribute misses.
own = {k: v for k, v in vars(DynamicPCellAttrs).items() if not k.startswith("__")}
assert own == {}, own
assert "__getattr__" not in vars(DynamicPCellAttrs)
assert "__init__" not in vars(DynamicPCellAttrs)

classes = _build_pcell_classes()
assert len(classes) >= 15, sorted(classes)
for name, pcell_class in classes.items():
    mro = pcell_class.__mro__
    assert DynamicPCellAttrs in mro, name
    assert kdb.PCellDeclarationHelper in mro, name
    assert mro.index(DynamicPCellAttrs) < mro.index(kdb.PCellDeclarationHelper), (
        name,
        [c.__name__ for c in mro],
    )
    # A misspelled param must still fail loudly at runtime.
    try:
        pcell_class().no_such_pcell_parameter
    except AttributeError:
        pass
    else:
        raise AssertionError(f"{name}: attribute miss did not raise AttributeError")
"""

_LAZY_IMPORT = """
import sys

import klayout_tools.gen_pcells._common_params

loaded = sorted(m for m in sys.modules if m == "klayout" or m.startswith("klayout."))
assert not loaded, loaded
"""


def test_mixin_is_typing_only_and_precedes_the_klayout_base():
    """Every PCell keeps the real KLayout base, with the empty mixin first."""
    result = subprocess.run(
        [sys.executable, "-c", _MIXIN_CONTRACT],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_common_params_does_not_load_klayout_db():
    """Importing the module that hosts the mixin never loads ``klayout.db``."""
    result = subprocess.run(
        [sys.executable, "-c", _LAZY_IMPORT],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def _mypy_gen_pcells(tmp_path: Path, edits: dict[str, tuple[str, str]]) -> str:
    """mypy a scratch copy of the package with ``edits`` applied; return stdout."""
    pkg = tmp_path / "klayout_tools"
    shutil.copytree(
        REPO_ROOT / "src" / "klayout_tools",
        pkg,
        ignore=shutil.ignore_patterns("__pycache__"),
    )
    for name, (old, new) in edits.items():
        target = pkg / "gen_pcells" / name
        text = target.read_text()
        assert old in text, (name, old)
        target.write_text(text.replace(old, new))
    result = subprocess.run(
        [
            sys.executable, "-m", "mypy",
            "--config-file", str(REPO_ROOT / "pyproject.toml"),
            "--follow-imports=silent",
            "--cache-dir", str(tmp_path / "cache"),
            str(pkg / "gen_pcells"),
        ],
        capture_output=True,
        text=True,
        check=False,
    )  # fmt: skip
    return result.stdout


def test_misspelled_attribute_is_still_an_attr_defined_error(tmp_path):
    """``self.layotu`` (a typo of KLayout's ``self.layout``) must fail mypy.

    Pins the coverage the mixin must not give up: the clean scratch copy
    passes, the same copy with one misspelled attribute reports it.
    """
    pytest.importorskip("mypy")
    clean = _mypy_gen_pcells(tmp_path / "clean", {})
    assert "Success: no issues found" in clean, clean

    typo = _mypy_gen_pcells(
        tmp_path / "typo", {"guard_ring.py": ("self.layout.dbu", "self.layotu.dbu")}
    )
    assert 'has no attribute "layotu"' in typo and "[attr-defined]" in typo, typo


def test_misspelled_dynamic_param_is_still_an_attr_defined_error(tmp_path):
    """A typo of a ``self.param`` name is caught; the spelled one is typed."""
    pytest.importorskip("mypy")
    typo = _mypy_gen_pcells(
        tmp_path / "typo",
        {
            "mos_array.py": ("self.fingers", "self.fingerz"),
            "res_array.py": ("pcell.spacing_um", "pcell.spcaing_um"),
            "_mos_array_shapes.py": (
                "pcell.sd_implant_present",
                "pcell.sd_implant_presnt",
            ),
        },
    )
    assert 'has no attribute "fingerz"' in typo and "[attr-defined]" in typo, typo
    assert 'has no attribute "spcaing_um"' in typo, typo
    # The shape-insertion helpers moved out of ``mos_array.py`` keep typing
    # their PCell argument as ``_MosArrayAttrs``: a misspelled param read
    # inside one is still reported, as an ``attr-defined`` error.
    moved = [line for line in typo.splitlines() if "sd_implant_presnt" in line]
    assert moved and "[attr-defined]" in moved[0], typo
