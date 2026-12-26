"""``klt pdk find --portable-paths`` (issue #11261): the PDK resolver's
report with its host paths made committable. Hermetic tmp trees."""

from __future__ import annotations

import json
import os

import pytest

from klayout_tools import pdk
from klayout_tools.cli import main
from klayout_tools.env_provenance import find_absolute_path_fields
from klayout_tools.pdk_root_token import (
    expand_pdk_root_token,
    pdk_root_relative,
    portable_pdk_report,
    tokenise_pdk_path,
)

SHA = "f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7"
OTHER = "c6d73a35f524070e85faff4a6a9eef49553ebc2b"

#: The fields ``--portable-paths`` rewrites; every other field is carried.
REWRITTEN = frozenset(
    {"root", "assets", "broken_symlinks", "ambiguous_roots", "resolved_via"}
) | {"portable_paths"}


def _variant(directory, *assets):
    """A ``sky130A`` tree at ``directory`` shipping ``libs.tech/<asset>``
    for each of ``assets`` (``ngspice`` and ``xschem`` by default) and
    ``libs.ref``; every other asset key stays unshipped."""
    for asset in assets or ("ngspice", "xschem"):
        (directory / "libs.tech" / asset).mkdir(parents=True)
    (directory / "libs.ref").mkdir(parents=True)
    return directory


def _install(root, *assets):
    """A nested install: ``root/sky130A``."""
    return _variant(root / "sky130A", *assets)


@pytest.fixture(autouse=True)
def _isolate(monkeypatch, tmp_path):
    monkeypatch.delenv("PDK_ROOT", raising=False)
    monkeypatch.delenv("PDK", raising=False)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setattr(pdk, "STORE_DIRS", [])
    monkeypatch.setattr(pdk, "SHARED_ROOTS", [])
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [])


def _find(capsys, *extra, fmt="json"):
    code = main(["pdk", "find", "--pdk", "sky130A", "--format", fmt, *extra])
    out, err = capsys.readouterr()
    return code, (json.loads(out) if fmt == "json" else out), err


def _lint(capsys, envelope):
    code = main(["env-provenance", "lint-envelope", str(envelope), "--format", "json"])
    out, _ = capsys.readouterr()
    return code, json.loads(out)


def _pair(capsys, *selection):
    """The same tree's default and ``--portable-paths`` reports."""
    code, default, _ = _find(capsys, *selection)
    assert code == 0
    code, portable, _ = _find(capsys, *selection, "--portable-paths")
    assert code == 0
    return default, portable


# --------------------------------------------------------------------------- #
# A plain nested install: the default report is unchanged, the portable one
# is the same report under ``$PDK_ROOT``
# --------------------------------------------------------------------------- #


def test_default_report_is_unchanged(capsys, tmp_path):
    root = tmp_path / "store"
    _install(root)
    code, report, err = _find(capsys, "--pdk-root", str(root))

    assert code == 0 and err == ""
    assert "portable_paths" not in report
    assert report["schema_version"] == 1
    assert report["root"] == str(root)
    assert report["assets"]["ngspice"] == str(root / "sky130A/libs.tech/ngspice")
    assert {f["field"] for f in find_absolute_path_fields(report)} == {
        "root",
        "assets.ngspice",
        "assets.xschem",
        "assets.libs_ref",
    }


def test_portable_report_tokens_root_and_shipped_assets(capsys, tmp_path):
    root = tmp_path / "store"
    _install(root)
    default, portable = _pair(capsys, "--pdk-root", str(root))

    assert portable["portable_paths"] is True
    assert portable["root"] == "$PDK_ROOT"
    assert portable["assets"] == {
        "ngspice": "$PDK_ROOT/sky130A/libs.tech/ngspice",
        "xschem": "$PDK_ROOT/sky130A/libs.tech/xschem",
        "klayout": None,
        "magic": None,
        "netgen": None,
        "libs_ref": "$PDK_ROOT/sky130A/libs.ref",
    }
    assert {k: v for k, v in portable.items() if k not in REWRITTEN} == {
        k: v for k, v in default.items() if k not in REWRITTEN
    }
    assert find_absolute_path_fields(portable) == []
    assert str(root) not in json.dumps(portable)


def test_token_expands_back_to_the_default_report(capsys, tmp_path):
    root = tmp_path / "store"
    _install(root)
    default, portable = _pair(capsys, "--pdk-root", str(root))

    assert expand_pdk_root_token(portable["root"], str(root)) == default["root"]
    for key, absolute in default["assets"].items():
        if absolute is not None:
            expanded = expand_pdk_root_token(portable["assets"][key], str(root))
            assert expanded == absolute and os.path.isdir(expanded)


# --------------------------------------------------------------------------- #
# Symlinks
# --------------------------------------------------------------------------- #


def test_symlinked_variant_keeps_the_spelling_the_report_gives(capsys, tmp_path):
    """A ciel store: ``<root>/sky130A`` is a link into
    ``<root>/ciel/sky130/versions/<rev>/``. Both spellings name the same
    directory; the portable report uses the short one."""
    root = tmp_path / "store"
    target = root / "ciel/sky130/versions" / SHA / "sky130A"
    _variant(target)
    (root / "sky130A").symlink_to(
        os.path.relpath(target, root), target_is_directory=True
    )
    default, portable = _pair(capsys, "--pdk-root", str(root))

    long = tokenise_pdk_path(default["assets"]["ngspice"], str(root))
    assert long == f"$PDK_ROOT/ciel/sky130/versions/{SHA}/sky130A/libs.tech/ngspice"
    assert portable["assets"]["ngspice"] == "$PDK_ROOT/sky130A/libs.tech/ngspice"
    assert portable["assets"]["libs_ref"] == "$PDK_ROOT/sky130A/libs.ref"
    assert find_absolute_path_fields(portable) == []


@pytest.mark.parametrize(
    ("destination", "expected"),
    [("home/shared/xschem", "~/shared/xschem"), ("shared/xschem", None)],
)
def test_external_asset_uses_its_resolved_target(
    capsys, tmp_path, destination, expected
):
    root = tmp_path / "home/store"
    variant = _install(root, "ngspice")
    outside = tmp_path / destination
    outside.mkdir(parents=True)
    (outside / "dangling.sym").symlink_to("missing.sym")
    (variant / "libs.tech/xschem").symlink_to(outside, target_is_directory=True)
    default, portable = _pair(capsys, "--pdk-root", str(root))

    assert default["assets"]["xschem"] == str(variant / "libs.tech/xschem")
    assert portable["assets"]["xschem"] == expected
    assert portable["broken_symlinks"] == [
        {"asset": "xschem", "path": f"{expected}/dangling.sym" if expected else None}
    ]
    assert find_absolute_path_fields(portable) == []
    code, text, _ = _find(
        capsys, "--pdk-root", str(root), "--portable-paths", fmt="text"
    )
    assert code == 0 and f"  xschem: {expected or '-'}\n" in text


def test_dangling_symlink_is_tokenised_like_its_asset(capsys, tmp_path):
    root = tmp_path / "store"
    variant = _install(root)
    (variant / "libs.tech/ngspice/dangling.lib").symlink_to("/nonexistent/x")
    default, portable = _pair(capsys, "--pdk-root", str(root))

    assert default["broken_symlinks"] == [
        {"asset": "ngspice", "path": str(variant / "libs.tech/ngspice/dangling.lib")}
    ]
    assert portable["broken_symlinks"] == [
        {"asset": "ngspice", "path": "$PDK_ROOT/sky130A/libs.tech/ngspice/dangling.lib"}
    ]
    assert find_absolute_path_fields(portable) == []


# --------------------------------------------------------------------------- #
# A second root holding the same variant, and the search-order label
# --------------------------------------------------------------------------- #


def test_shadowed_install_under_home_is_home_relative(monkeypatch, capsys, tmp_path):
    ciel, volare = tmp_path / "home/.ciel", tmp_path / "home/.volare"
    _install(ciel)
    _install(volare)
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(ciel), str(volare)])
    default, portable = _pair(capsys)

    assert default["resolved_via"] == f"search root: {ciel}"
    assert default["ambiguous_roots"] == [
        {"root": str(volare), "resolved_via": f"search root: {volare}"}
    ]
    assert portable["resolved_via"] == "search root: ~/.ciel"
    assert portable["ambiguous_roots"] == [
        {"root": "~/.volare", "resolved_via": "search root: ~/.volare"}
    ]
    assert find_absolute_path_fields(portable) == []


def test_shadowed_install_outside_home_is_null(monkeypatch, capsys, tmp_path):
    first, second = tmp_path / "first", tmp_path / "second"
    _install(first)
    _install(second)
    monkeypatch.setenv("PDK_ROOT", str(first))
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(second)])
    _, portable = _pair(capsys)

    assert portable["resolved_via"] == "PDK_ROOT environment variable"
    assert portable["ambiguous_roots"] == [
        {"root": None, "resolved_via": "search root"}
    ]
    assert find_absolute_path_fields(portable) == []


def test_absolute_search_root_in_resolved_via_keeps_the_step(
    monkeypatch, capsys, tmp_path
):
    root = tmp_path / "usr/share/pdk"
    _install(root)
    monkeypatch.setattr(pdk, "CONVENTIONAL_PREFIXES", [str(root)])
    default, portable = _pair(capsys)

    assert default["resolved_via"] == f"search root: {root}"
    assert portable["resolved_via"] == "search root"
    assert str(root) not in json.dumps(portable)


# --------------------------------------------------------------------------- #
# Text, the lint, and what the flag leaves alone
# --------------------------------------------------------------------------- #


def test_text_prints_the_portable_values(capsys, tmp_path):
    root = tmp_path / "store"
    _install(root)
    code, text, err = _find(
        capsys, "--pdk-root", str(root), "--portable-paths", fmt="text"
    )

    assert code == 0
    assert "root: $PDK_ROOT\n" in text
    assert "  ngspice: $PDK_ROOT/sky130A/libs.tech/ngspice\n" in text
    assert "  libs_ref: $PDK_ROOT/sky130A/libs.ref\n" in text
    assert "  klayout: -\n" in text
    assert str(root) not in text + err


def test_text_prints_a_dash_for_a_null_shadowed_root(monkeypatch, capsys, tmp_path):
    _install(tmp_path / "first")
    _install(tmp_path / "second")
    monkeypatch.setenv("PDK_ROOT", str(tmp_path / "first"))
    monkeypatch.setattr(pdk, "STORE_DIRS", [str(tmp_path / "second")])

    code, text, _ = _find(capsys, "--portable-paths", fmt="text")

    assert code == 0
    assert "warning: shadowed same-variant install: - (search root)\n" in text
    assert str(tmp_path / "first") not in text
    assert str(tmp_path / "second") not in text


def test_lint_envelope_passes_on_the_portable_report_only(capsys, tmp_path):
    root = tmp_path / "store"
    variant = _install(root)
    (variant / "libs.tech/xschem/dangling.sym").symlink_to("/nonexistent/x")
    default, portable = _pair(capsys, "--pdk-root", str(root))

    for name, report, expected in (("default", default, 3), ("portable", portable, 0)):
        envelope = tmp_path / f"{name}.json"
        envelope.write_text(json.dumps(report), encoding="utf-8")
        code, lint = _lint(capsys, envelope)
        assert code == expected
        assert lint["finding_count"] == (0 if report is portable else 5)


@pytest.mark.parametrize("portable", [(), ("--portable-paths",)])
def test_expect_version_is_unchanged(capsys, tmp_path, portable):
    root = tmp_path / "store"
    _install(root)
    (root / "sky130A/SOURCES").write_text(f"open_pdks {SHA}\n", encoding="utf-8")

    code, report, err = _find(
        capsys, "--pdk-root", str(root), "--expect-version", OTHER, *portable
    )
    assert code == 6 and OTHER in err
    assert report["version_expectation"] == {
        "status": "mismatch",
        "expected": OTHER,
        "installed": f"open_pdks {SHA}",
    }
    code, report, _ = _find(
        capsys, "--pdk-root", str(root), "--expect-version", SHA, *portable
    )
    assert code == 0
    assert report["version_expectation"]["status"] == "match"


def test_not_found_is_unchanged(capsys, tmp_path):
    selection = ("--pdk-root", str(tmp_path / "missing"), "--format", "json")
    outputs = []
    for extra in ((), ("--portable-paths",)):
        code = main(["pdk", "find", "--pdk", "sky130A", *selection, *extra])
        out, err = capsys.readouterr()
        outputs.append((code, out, err))

    assert outputs[0] == outputs[1]
    assert outputs[0][0] == 1 and '"command": "pdk find"' in outputs[0][2]


def test_env_keeps_absolute_paths(capsys, tmp_path):
    root = tmp_path / "store"
    _install(root)

    code = main(["pdk", "env", "--pdk-root", str(root), "--format", "json"])
    out, _ = capsys.readouterr()
    report = json.loads(out)

    assert code == 0
    assert report["root"] == str(root)
    assert report["assets"]["ngspice"] == str(root / "sky130A/libs.tech/ngspice")
    assert "portable_paths" not in report


@pytest.mark.parametrize("verb", ["env", "list", "check"])
def test_only_find_takes_the_flag(verb):
    with pytest.raises(SystemExit) as exc:
        main(["pdk", verb, "--portable-paths"])
    assert exc.value.code == 2


# --------------------------------------------------------------------------- #
# The rewrite itself, on reports ``find_pdk`` does not produce here
# --------------------------------------------------------------------------- #


def test_path_outside_the_root_is_home_relative_or_null(monkeypatch):
    monkeypatch.setenv("HOME", "/home/u")
    report = {
        "schema_version": 1,
        "root": "/opt/store",
        "variant": "sky130A",
        "resolved_via": "--pdk-root flag",
        "assets": {
            "ngspice": "/opt/store/sky130A/libs.tech/ngspice",
            "xschem": "/home/u/shared/xschem",
            "magic": "/srv/shared/magic",
            "netgen": None,
        },
        "broken_symlinks": [
            {"asset": "ngspice", "path": "/opt/store/sky130A/libs.tech/ngspice/a.lib"}
        ],
        "ambiguous_roots": [
            {"root": "/home/u/.volare", "resolved_via": "search root: /home/u/.volare"},
            {"root": "/usr/share/pdk", "resolved_via": "search root: /usr/share/pdk"},
        ],
    }

    rewritten = portable_pdk_report(report)

    assert rewritten["root"] == "$PDK_ROOT"
    assert rewritten["assets"] == {
        "ngspice": "$PDK_ROOT/sky130A/libs.tech/ngspice",
        "xschem": "~/shared/xschem",
        "magic": None,
        "netgen": None,
    }
    assert rewritten["broken_symlinks"] == [
        {"asset": "ngspice", "path": "$PDK_ROOT/sky130A/libs.tech/ngspice/a.lib"}
    ]
    assert rewritten["ambiguous_roots"] == [
        {"root": "~/.volare", "resolved_via": "search root: ~/.volare"},
        {"root": None, "resolved_via": "search root"},
    ]
    assert rewritten["resolved_via"] == "--pdk-root flag"
    assert rewritten["portable_paths"] is True
    assert rewritten["schema_version"] == 1 and rewritten["variant"] == "sky130A"
    assert "portable_paths" not in report
    assert report["root"] == "/opt/store"
    assert report["assets"]["xschem"] == "/home/u/shared/xschem"
    assert report["ambiguous_roots"][1]["root"] == "/usr/share/pdk"


def test_report_without_a_root_is_left_alone():
    report = {"root": None, "assets": {"ngspice": None}, "resolved_via": None}

    rewritten = portable_pdk_report(report)

    assert rewritten == {
        **report,
        "broken_symlinks": [],
        "ambiguous_roots": [],
        "portable_paths": True,
    }


def test_search_root_under_home_in_resolved_via(monkeypatch):
    monkeypatch.setenv("HOME", "/home/u")
    label = {"root": "/home/u/.ciel", "resolved_via": "search root: /home/u/.ciel"}

    assert portable_pdk_report(label)["resolved_via"] == "search root: ~/.ciel"


def test_pdk_root_relative_measures_the_given_spelling_first(tmp_path):
    real_root = tmp_path / "real"
    (real_root / "sky130A").mkdir(parents=True)
    link = tmp_path / "link"
    link.symlink_to(real_root, target_is_directory=True)

    assert pdk_root_relative(str(link), str(link)) == "."
    assert pdk_root_relative(f"{link}/sky130A/libs.tech", str(link)) == (
        "sky130A/libs.tech"
    )
    # Not inside as spelled: the symlink-resolved spelling is measured instead.
    assert pdk_root_relative(str(real_root / "sky130A"), str(link)) == "sky130A"
    assert pdk_root_relative(str(tmp_path / "elsewhere"), str(link)) is None
