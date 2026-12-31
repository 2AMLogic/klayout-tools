"""`klt equiv`'s top-level ``pdk`` selector: resolution and request errors
(issue #10194).

A gate-level pair needs its cell library, but a request could name a liberty
only by path, so a committed request carried one host's install layout. The
request now accepts ``pdk: {"cell_library": ..., "corner": ...}``, resolved
through the same installed-PDK lookup ``klt synthesize`` uses, as the liberty
of either side that omits its own. An explicit side ``liberty`` keeps
precedence, and an unusable selector is a request error rather than the
engine's "is not part of the design" the issue reported.

Two groups, both on the fabricated local install of
``helpers/equiv_pdk_fixtures.py`` with a stubbed engine:

- **Request errors**: a malformed selector, an unsupported key, a missing
  library/corner and no PDK at all are ``EquivError`` naming ``request.pdk``,
  raised before any script runs.
- **What a run records** (both engines): the selected file on each side that
  omits one, precedence of an explicit path, the auxiliary input pin, and
  ``provenance.pdk``/``provenance.deck``.

Committed-evidence verification (``--check``/``--rerun``/``--resume``) and
the real-Yosys reproduction live in ``test_equiv_pdk_selector_check.py``.
"""

from __future__ import annotations

import pytest

from helpers.equiv_pdk_fixtures import (
    GATE_CELLS,
    GOLD_CELLS,
    LIB,
    NOMINAL_CORNER,
    OTHER_CORNER,
    SCRIPT_BY_ENGINE,
    VARIANT,
    commit,
    install_fake_yosys,
    install_pdk,
    pdk_liberty,
    write_local_liberty,
    write_request,
)
from helpers.pdk_install_fixtures import isolate_pdk_search_space
from klayout_tools._digest import content_hash, sha256_file
from klayout_tools._provenance import combined_content_hash
from klayout_tools.equiv import EquivError, check_equiv_report, run_equiv

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.fixture
def stubbed_yosys(monkeypatch):
    return install_fake_yosys(monkeypatch)


# --------------------------------------------------------------------------- #
# Request errors: an unusable selector never reaches the engine
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("pdk", "message"),
    [
        (VARIANT, "request.pdk must be a JSON object"),
        ([LIB], "request.pdk must be a JSON object"),
        ({}, "request.pdk.cell_library is required"),
        ({"corner": NOMINAL_CORNER}, "request.pdk.cell_library is required"),
        ({"cell_library": ""}, "request.pdk.cell_library is required"),
        ({"cell_library": 5}, "request.pdk.cell_library is required"),
        (
            {"cell_library": LIB, "corner": ""},
            "request.pdk.corner must be a non-empty string when given",
        ),
        (
            {"cell_library": LIB, "corner": 5},
            "request.pdk.corner must be a non-empty string when given",
        ),
        (
            {"cell_library": LIB, "variant": VARIANT},
            r"unknown field\(s\) in `klt equiv` request\.pdk: variant "
            r"-- known fields: cell_library, corner",
        ),
        ({"cell_library": "no_such_library"}, "request.pdk: liberty not found"),
        ({"cell_library": LIB, "corner": "ff_n40C_1v95"}, "request.pdk: liberty"),
    ],
)
def test_unusable_selector_is_a_request_error_before_yosys(
    tmp_path, monkeypatch, stubbed_yosys, pdk, message
):
    install_pdk(monkeypatch, tmp_path)

    with pytest.raises(EquivError, match=message):
        run_equiv(write_request(tmp_path, gate=GATE_CELLS, pdk=pdk))

    assert stubbed_yosys.scripts == []


def test_unavailable_library_and_corner_errors_name_the_selection(
    tmp_path, monkeypatch, stubbed_yosys
):
    install_pdk(monkeypatch, tmp_path, corners=(NOMINAL_CORNER, OTHER_CORNER))

    with pytest.raises(EquivError) as missing_library:
        run_equiv(write_request(tmp_path, pdk={"cell_library": "no_such_library"}))
    assert "request.pdk: liberty not found for deck" in str(missing_library.value)
    assert "'no_such_library'" in str(missing_library.value)
    assert f"'{VARIANT}'" in str(missing_library.value)

    with pytest.raises(EquivError) as missing_corner:
        run_equiv(write_request(tmp_path, pdk={"cell_library": LIB, "corner": "ff"}))
    text = str(missing_corner.value)
    assert text.startswith("request.pdk: liberty not found for deck: no 'ff' corner")
    assert f"'{LIB}'" in text
    assert (
        f"available corners: {', '.join(sorted((NOMINAL_CORNER, OTHER_CORNER)))}"
        in text
    )

    assert stubbed_yosys.scripts == []


def test_selector_without_any_pdk_install_is_a_request_error(
    tmp_path, monkeypatch, stubbed_yosys
):
    isolate_pdk_search_space(monkeypatch, tmp_path)

    with pytest.raises(
        EquivError, match="request.pdk: no supported-layout PDK install"
    ):
        run_equiv(write_request(tmp_path, pdk={"cell_library": LIB}))

    assert stubbed_yosys.scripts == []


def test_selector_is_validated_even_when_both_sides_name_their_own_liberty(
    tmp_path, monkeypatch, stubbed_yosys
):
    """A selector that supplies no side is still no silent no-op: an unusable
    one is refused before Yosys exactly as when a side needed it."""
    install_pdk(monkeypatch, tmp_path)
    write_local_liberty(tmp_path)
    request = write_request(
        tmp_path,
        gold_liberty="local.lib",
        gate_liberty="local.lib",
        pdk={"cell_library": "no_such_library"},
    )

    with pytest.raises(EquivError, match="request.pdk: liberty not found for deck"):
        run_equiv(request)

    assert stubbed_yosys.scripts == []


def test_check_refuses_an_unusable_selector_the_same_way(
    tmp_path, monkeypatch, stubbed_yosys
):
    """Cheap ``--check`` shares the resolution, so the same selector is the
    same request error there -- and no more a silent no-op than a run."""
    install_pdk(monkeypatch, tmp_path)
    request = write_request(tmp_path, pdk={"cell_library": LIB, "deck": "x"})
    committed = commit(tmp_path, {"status": "equivalent"})

    with pytest.raises(EquivError, match=r"request\.pdk: deck -- known fields"):
        check_equiv_report(committed, request)

    assert stubbed_yosys.scripts == []


# --------------------------------------------------------------------------- #
# What a run records (stubbed engine, both engines)
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("engine", sorted(SCRIPT_BY_ENGINE))
def test_selector_supplies_the_liberty_on_both_sides(
    tmp_path, monkeypatch, stubbed_yosys, engine
):
    """The issue's reproduction through the selector: both netlists
    instantiate library cells, neither names a liberty, and the default
    corner's file is what each side is elaborated against."""
    root = install_pdk(monkeypatch, tmp_path, corners=(NOMINAL_CORNER, OTHER_CORNER))
    liberty = str(pdk_liberty(root))

    report = run_equiv(
        write_request(
            tmp_path,
            gold=GOLD_CELLS,
            gate=GATE_CELLS,
            engine=engine,
            pdk={"cell_library": LIB},
        )
    )

    assert report["status"] == "equivalent"
    assert report["gold"]["liberty"] == report["gate"]["liberty"] == liberty
    [script] = stubbed_yosys.scripts
    assert script.name == SCRIPT_BY_ENGINE[engine]
    assert (
        script.read_text(encoding="utf-8").count(
            f"read_liberty -ignore_miss_func {liberty}"
        )
        == 2
    )
    # One file named by both sides is pinned twice, as a source on both is.
    assert report["provenance"]["input"] == {
        "content_hash": combined_content_hash(
            [str(tmp_path / "gold.v"), str(tmp_path / "gate.v")]
        ),
        "role": "source",
        "source_hashes": {
            "gold": [
                {
                    "path": str(tmp_path / "gold.v"),
                    "sha256": sha256_file(str(tmp_path / "gold.v")),
                }
            ],
            "gate": [
                {
                    "path": str(tmp_path / "gate.v"),
                    "sha256": sha256_file(str(tmp_path / "gate.v")),
                }
            ],
        },
        "aux_content_hash": combined_content_hash([liberty, liberty]),
        "aux_hashes": {
            "gold": [
                {"role": "liberty", "path": liberty, "sha256": sha256_file(liberty)}
            ],
            "gate": [
                {"role": "liberty", "path": liberty, "sha256": sha256_file(liberty)}
            ],
            "request": [],
        },
    }
    # `install`/`store_layout` (issue #8007) ride along as `find_pdk` reports
    # them; the identity of the install is what this test pins.
    pdk_block = report["provenance"]["pdk"]
    assert {key: pdk_block[key] for key in ("name", "source", "version")} == {
        "name": VARIANT,
        "source": "PDK_ROOT environment variable",
        "version": None,
    }
    assert report["provenance"]["deck"] == {
        "name": f"{LIB}__{NOMINAL_CORNER}",
        "content_hash": content_hash(liberty),
        "released": False,
    }


@pytest.mark.parametrize(
    ("corner", "expected"),
    [(None, NOMINAL_CORNER), (OTHER_CORNER, OTHER_CORNER)],
)
def test_selector_corner_defaults_to_the_nominal_corner(
    tmp_path, monkeypatch, stubbed_yosys, corner, expected
):
    root = install_pdk(monkeypatch, tmp_path, corners=(NOMINAL_CORNER, OTHER_CORNER))
    selector = {"cell_library": LIB}
    if corner is not None:
        selector["corner"] = corner

    report = run_equiv(write_request(tmp_path, pdk=selector))

    assert report["gate"]["liberty"] == str(pdk_liberty(root, expected))
    assert report["provenance"]["deck"]["name"] == f"{LIB}__{expected}"


@pytest.mark.parametrize("engine", sorted(SCRIPT_BY_ENGINE))
def test_explicit_side_liberty_takes_precedence_over_the_selector(
    tmp_path, monkeypatch, stubbed_yosys, engine
):
    """A mixed request: the gold side's own path keeps its request-relative
    semantics, the gate side takes the selected file, and the report's deck
    is the selected library -- the explicit file stays a plain input."""
    root = install_pdk(monkeypatch, tmp_path)
    local = write_local_liberty(tmp_path)
    selected = str(pdk_liberty(root))

    report = run_equiv(
        write_request(
            tmp_path,
            gold=GOLD_CELLS,
            gate=GATE_CELLS,
            engine=engine,
            gold_liberty="local.lib",
            pdk={"cell_library": LIB},
        )
    )

    assert report["status"] == "equivalent"
    assert report["gold"]["liberty"] == local
    assert report["gate"]["liberty"] == selected
    script = stubbed_yosys.scripts[0].read_text(encoding="utf-8")
    assert script.count(f"read_liberty -ignore_miss_func {local}") == 1
    assert script.count(f"read_liberty -ignore_miss_func {selected}") == 1
    assert report["provenance"]["input"]["aux_content_hash"] == combined_content_hash(
        [local, selected]
    )
    assert report["provenance"]["pdk"]["name"] == VARIANT
    assert report["provenance"]["deck"] == {
        "name": f"{LIB}__{NOMINAL_CORNER}",
        "content_hash": content_hash(selected),
        "released": False,
    }


def test_selector_supplying_no_side_records_no_pdk_or_deck(
    tmp_path, monkeypatch, stubbed_yosys
):
    """Both sides name their own liberty: the selector is validated, supplies
    nothing, and the deck it named was never read -- so it is recorded
    nowhere, exactly as for a request with no selector at all."""
    install_pdk(monkeypatch, tmp_path)
    write_local_liberty(tmp_path)

    report = run_equiv(
        write_request(
            tmp_path,
            gold_liberty="local.lib",
            gate_liberty="local.lib",
            pdk={"cell_library": LIB},
        )
    )

    assert report["gold"]["liberty"] == report["gate"]["liberty"]
    assert report["provenance"]["pdk"] is None
    assert report["provenance"]["deck"] is None
    assert report["provenance"]["input"]["aux_content_hash"] == combined_content_hash(
        [report["gate"]["liberty"]] * 2
    )


def test_explicit_only_request_records_no_pdk_or_deck(
    tmp_path, monkeypatch, stubbed_yosys
):
    """Explicit-only requests retain their report: the liberty stays a plain
    input and neither ``pdk`` nor ``deck`` is fabricated for it."""
    write_local_liberty(tmp_path)

    report = run_equiv(write_request(tmp_path, gate_liberty="local.lib"))

    assert report["gate"]["liberty"] == str(tmp_path / "local.lib")
    assert report["provenance"]["pdk"] is None
    assert report["provenance"]["deck"] is None


def test_null_selector_is_an_absent_selector(tmp_path, monkeypatch, stubbed_yosys):
    """``"pdk": null`` was accepted and ignored before; it stays accepted."""
    isolate_pdk_search_space(monkeypatch, tmp_path)

    report = run_equiv(write_request(tmp_path, pdk=None))

    assert report["status"] == "equivalent"
    assert report["gold"]["liberty"] is report["gate"]["liberty"] is None
    assert report["provenance"]["pdk"] is None
    assert report["provenance"]["deck"] is None
