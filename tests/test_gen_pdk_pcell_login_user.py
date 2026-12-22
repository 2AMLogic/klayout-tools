"""Vendor PCell packages that read ``USER`` while they are imported (issue #10500).

open_pdks gf180mcu's ``klayout_api_cells`` imports ``draw_efuse``, whose
module-level ``USER = os.environ["USER"]`` raised in a service environment
that sets no ``USER`` and took the whole library with it. The fixture package
here has that shape. The toy-PDK builders live in ``test_gen_pdk_pcell``; this
module exists because that file is at its file-size ceiling.
"""

import getpass
import json
import os
import sys

import pytest

from helpers.pdk_install_fixtures import pdk_isolation as pdk_isolation
from klayout_tools.cli import main
from test_gen_pdk_pcell import (
    _TOY_PACKAGE,
    _make_install,
    _toy_pdk,
    _unique,
    _write_package,
)

pytestmark = pytest.mark.usefixtures("pdk_isolation")

_REMEDY = "set USER to the local service account name"
_SEEN = "KLT_TEST_SEEN_USER_10500"


def _user_reading_pdk(tmp_path, read='os.environ["USER"]', *, when="import"):
    """A toy install whose package evaluates ``read`` while klt loads it.

    ``when`` picks which loader path the failure takes: ``"import"`` evaluates
    it in an imported submodule, as the vendor does, and ``"construct"`` in the
    constructor of a library class klt has to construct itself.

    Returns ``(root, package, library)``.
    """
    root = tmp_path / "pdk_install"
    variant_dir = _make_install(root, "gf180mcuD")
    package = _unique("userlib")
    library = _unique("user_vendor_lib")
    libklass = _unique("ToyLibrary")
    body = _TOY_PACKAGE.format(
        klass=_unique("ToyBox"),
        libklass=libklass,
        library=library,
        cell="ToyBox",
        registration=f"{libklass}()" if when == "import" else "",
    )
    if when == "construct":
        register = "        self.layout().register_pcell"
        body = "import os\n" + body.replace(
            register, f"        USER = {read}\n{register}"
        )
        _write_package(variant_dir, package, body)
        return root, package, library
    package_dir = _write_package(
        variant_dir, package, "from .draw_efuse import USER\n" + body
    )
    (package_dir / "draw_efuse.py").write_text(f"import os\n\nUSER = {read}\n")
    return root, package, library


def _list(root, capsys):
    exit_code = main(
        ["gen", "--list-pdk-pcells", "--pdk", "gf180mcuD", "--pdk-root", str(root)]
        + ["--format", "json"]
    )
    return exit_code, json.loads(capsys.readouterr().out)


def _generate(root, library, output, capsys):
    exit_code = main(
        ["gen", "--pdk-pcell", f"{library}/ToyBox", "--pdk", "gf180mcuD"]
        + ["--pdk-root", str(root), "-o", str(output), "--format", "json"]
    )
    captured = capsys.readouterr()
    return exit_code, json.loads(captured.out if exit_code == 0 else captured.err)


@pytest.fixture(params=["unset", "caller-supplied"])
def seen_user(request, monkeypatch):
    """The ``USER`` the vendor package must see, with and without a caller value."""
    if request.param == "unset":
        monkeypatch.delenv("USER", raising=False)
        monkeypatch.setattr(getpass, "getuser", lambda: "svc-klt")
        return "svc-klt"
    monkeypatch.setenv("USER", "caller-svc")
    monkeypatch.setattr(
        getpass, "getuser", lambda: pytest.fail("looked up an account despite USER")
    )
    return "caller-svc"


@pytest.fixture(params=[KeyError, OSError])
def no_account(request, monkeypatch):
    """``USER`` unset and no account entry: Python 3.13 raises ``OSError``."""
    monkeypatch.delenv("USER", raising=False)

    def getuser():
        raise request.param("getpwuid(): uid not found: 12345")

    monkeypatch.setattr(getpass, "getuser", getuser)


@pytest.fixture(params=["import", "construct"])
def when(request):
    """The loader path a failure takes: a raised import or a returned constructor."""
    return request.param


@pytest.fixture
def own_mapping(monkeypatch):
    """Source that records the ``USER`` it was given, then fails on its own mapping."""
    monkeypatch.setenv(_SEEN, "")  # teardown then removes what the package records
    return f'os.environ.update({_SEEN}=os.environ["USER"]) or {{}}["USER"]'


def test_list_loads_a_package_that_reads_user_on_import(tmp_path, capsys, seen_user):
    root, package, library = _user_reading_pdk(tmp_path)
    before = os.environ.get("USER")

    exit_code, report = _list(root, capsys)

    assert exit_code == 0
    assert report["unavailable"] == []
    assert [lib["library"] for lib in report["libraries"]] == [library]
    assert sys.modules[f"{package}.draw_efuse"].USER == seen_user
    # The caller's environment is as it was: nothing klt supplied outlives the load.
    assert os.environ.get("USER") == before


def test_generate_loads_a_package_that_reads_user_on_import(
    tmp_path, capsys, seen_user
):
    root, package, library = _user_reading_pdk(tmp_path)
    output = tmp_path / "toy.gds"
    before = os.environ.get("USER")

    exit_code, report = _generate(root, library, output, capsys)

    assert exit_code == 0
    assert report["pdk_pcell"] == {
        "library": library,
        "cell": "ToyBox",
        "package": package,
    }
    assert output.stat().st_size > 0
    assert sys.modules[f"{package}.draw_efuse"].USER == seen_user
    assert os.environ.get("USER") == before


def test_list_names_the_user_remedy_when_no_account_resolves(
    tmp_path, capsys, no_account, when
):
    root, package, _library = _user_reading_pdk(tmp_path, when=when)

    exit_code, report = _list(root, capsys)

    assert exit_code == 0
    assert report["libraries"] == []
    [entry] = report["unavailable"]
    assert entry["package"] == package
    assert entry["missing_dependency"] is None
    assert entry["reason"].startswith("KeyError: 'USER' -- ")
    assert _REMEDY in entry["reason"]


def test_generate_names_the_user_remedy_when_no_account_resolves(
    tmp_path, capsys, no_account, when
):
    root, package, library = _user_reading_pdk(tmp_path, when=when)
    output = tmp_path / "toy.gds"

    exit_code, report = _generate(root, library, output, capsys)

    assert exit_code == 1
    message = report["error"]["message"]
    assert package in message
    assert _REMEDY in message
    assert "Traceback" not in message
    assert not output.exists()


def test_list_keeps_the_vendor_error_when_user_was_in_place(
    tmp_path, capsys, seen_user, own_mapping, when
):
    """``KeyError('USER')`` from the vendor's own mapping is not a missing ``USER``.

    With the caller's ``USER`` or the one klt looked up in place, setting
    ``USER`` cannot help, so the remedy would send the caller round in a circle.
    """
    root, package, _library = _user_reading_pdk(tmp_path, own_mapping, when=when)
    before = os.environ.get("USER")

    exit_code, report = _list(root, capsys)

    assert exit_code == 0
    assert os.environ[_SEEN] == seen_user
    assert report["libraries"] == []
    assert report["unavailable"] == [
        {"package": package, "missing_dependency": None, "reason": "KeyError: 'USER'"}
    ]
    assert os.environ.get("USER") == before


def test_generate_keeps_the_vendor_error_when_user_was_in_place(
    tmp_path, capsys, seen_user, own_mapping, when
):
    root, package, library = _user_reading_pdk(tmp_path, own_mapping, when=when)
    output = tmp_path / "toy.gds"

    exit_code, report = _generate(root, library, output, capsys)

    assert exit_code == 1
    assert os.environ[_SEEN] == seen_user
    message = report["error"]["message"]
    assert f"{package} (KeyError: 'USER')" in message
    assert _REMEDY not in message
    assert not output.exists()


def test_package_that_ignores_user_loads_when_no_account_resolves(
    tmp_path, capsys, no_account
):
    """A failed account lookup costs nothing to a package that never reads it."""
    root, _package, library, _cell = _toy_pdk(tmp_path, variant="gf180mcuD")

    exit_code, report = _list(root, capsys)

    assert exit_code == 0
    assert report["unavailable"] == []
    assert [lib["library"] for lib in report["libraries"]] == [library]
    assert "USER" not in os.environ


def test_another_missing_variable_keeps_its_own_reason(tmp_path, capsys, no_account):
    """Only a ``USER`` read is diagnosed; the remedy is not attached to other keys."""
    root, package, _library = _user_reading_pdk(
        tmp_path, read='os.environ["KLT_TEST_UNSET_10500"]'
    )

    _exit_code, report = _list(root, capsys)

    assert report["unavailable"] == [
        {
            "package": package,
            "missing_dependency": None,
            "reason": "KeyError: 'KLT_TEST_UNSET_10500'",
        }
    ]
