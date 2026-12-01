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
"""

from __future__ import annotations

import subprocess
import sys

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
