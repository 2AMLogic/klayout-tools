"""Which files ``klt place-and-route`` reads, replaces and spares with
``post_route_spef_engine: "openrcx"`` (issue #12654), on a stubbed engine."""

from __future__ import annotations

import pytest

from helpers.openrcx_pnr_fakes import (
    ARTIFACTS,
    NETS,
    openrcx_env,
    pdk_rules,
    write_rules,
)
from klayout_tools import place_and_route_search
from klayout_tools.place_and_route import PlaceAndRouteError, run_place_and_route
from test_place_and_route_spef_openrcx import _refused, _sha

pytestmark = pytest.mark.usefixtures("real_build_identity_git")


@pytest.mark.parametrize("decoy", [True, False])
def test_dot_dot_after_a_symlinked_directory_follows_the_filesystem(
    tmp_path, monkeypatch, decoy
):
    """`current/..` is `actual/`, not the request directory, for the check
    before routing, the extraction and the report alike."""
    (tmp_path / "actual" / "cells").mkdir(parents=True)
    (tmp_path / "current").symlink_to(tmp_path / "actual" / "cells")
    intended = write_rules(tmp_path / "actual" / "rules.nom", 0.25)
    if decoy:
        write_rules(tmp_path / "rules.nom", 9.0)
    request_path, _ = openrcx_env(
        tmp_path, monkeypatch, post_route_spef_rules="current/../rules.nom"
    )

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert spef_sta["rules_path"] == str(intended)
    assert spef_sta["rules_content_hash"] == _sha(intended)
    assert spef_sta["worst_slack_ns"] == -0.25 * len(NETS)


def test_publishing_the_spef_leaves_every_other_file_alone(tmp_path, monkeypatch):
    request_path, _ = openrcx_env(tmp_path, monkeypatch)
    write_rules(pdk_rules(tmp_path, "nom"), 0.25)
    other, artifacts = tmp_path / "other", tmp_path / ARTIFACTS
    artifacts.mkdir(parents=True)
    # An older `gcd_route.spef` that links into a directory of someone else's.
    kept = [other / "block.spef", other / "block.nom.spef"]
    kept.append(artifacts / "gcd_route.nom.spef")
    for path in kept:
        write_rules(path, 9.0, note=path.name)
    before = {path: path.read_bytes() for path in kept}
    (artifacts / "gcd_route.spef").symlink_to(other / "block.spef")

    spef_sta = run_place_and_route(request_path)["spef_sta"]

    assert {path: path.read_bytes() for path in kept} == before
    assert sorted(other.iterdir()) == sorted(kept[:2])
    assert spef_sta["spef_path"] == str(artifacts / "gcd_route.spef")
    assert not (artifacts / "gcd_route.spef").is_symlink()
    assert spef_sta["worst_slack_ns"] == -0.25 * len(NETS)


def test_a_rules_file_where_the_spef_goes_is_not_overwritten(tmp_path, monkeypatch):
    rules = write_rules(tmp_path / ARTIFACTS / "gcd_route.spef", 0.25)
    before = rules.read_bytes()
    request_path, engine = openrcx_env(
        tmp_path, monkeypatch, post_route_spef_rules=str(ARTIFACTS / rules.name)
    )

    with pytest.raises(PlaceAndRouteError, match="would overwrite its own input"):
        run_place_and_route(request_path)

    assert rules.read_bytes() == before
    assert not any(name.startswith("openrcx_") for name in engine.scripts)


@pytest.mark.parametrize("linked", [False, True])
def test_a_search_keeps_a_rules_file_it_would_clear(tmp_path, monkeypatch, linked):
    """An earlier search's trial directory holds the rules file."""
    old = tmp_path / ARTIFACTS / "trials" / "old"
    rules = write_rules(old / "rules.nom", 0.25)
    report_name = place_and_route_search.outputs.REPORT_FILENAME
    report = write_rules(tmp_path / ARTIFACTS / report_name, 1.0)
    if linked:
        (tmp_path / "rules.nom").symlink_to(rules)
    request_path, engine = openrcx_env(
        tmp_path,
        monkeypatch,
        post_route_spef_rules="rules.nom" if linked else str(rules),
        utilization_search={"min_pct": 40, "max_pct": 50, "step_pct": 5},
    )

    message = _refused(request_path, engine, "artifact this search would overwrite")

    assert str(rules) in message
    assert rules.is_file() and report.is_file()
