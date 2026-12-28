"""Issue #9049: `build_identity` owns neither a git-probe implementation nor a
checkout-root guard of its own.

Every probe it makes runs through `_version_scheme._git` -- under this
module's own 5s budget -- and the `uv.lock` lookup behind
`klayout_version_expected` resolves its checkout through `_checkout_root`.
Lives beside `tests/test_build_identity.py` rather than in it (that file is
at its size-ratchet ceiling), reusing its repo fixture.
"""

from __future__ import annotations

from klayout_tools import _version_scheme, build_identity
from test_build_identity import _make_repo

_UV_LOCK = '[[package]]\nname = "klayout"\nversion = "{}"\n'


def test_identity_probes_run_through_the_version_scheme_under_a_5s_budget(
    monkeypatch, tmp_path
):
    """No private subprocess wrapper: each probe is a `_version_scheme._git`
    call that passes `build_identity`'s 5s budget explicitly, so `klt
    --version` still cannot hang on a slow git."""
    repo = tmp_path / "repo"
    _make_repo(repo)
    budgets: list[float | None] = []
    real = _version_scheme._git

    def recording(root, *args, timeout=None):
        budgets.append(timeout)
        return real(
            root,
            *args,
            timeout=_version_scheme._GIT_TIMEOUT_S if timeout is None else timeout,
        )

    monkeypatch.setattr(_version_scheme, "_git", recording)

    ident = build_identity._checkout_identity(str(repo), package_version="1.2.3")
    assert ident["is_release"] is False
    assert build_identity._checkout_klayout_version_expected(str(repo)) is None
    assert budgets, "no probe reached _version_scheme._git"
    assert set(budgets) == {build_identity._GIT_TIMEOUT_S}


def test_checkout_klayout_version_expected_reads_the_root_checkout_root_names(
    monkeypatch, tmp_path
):
    """The `uv.lock` lookup goes through `_checkout_root` instead of repeating
    its guard, so it cannot disagree with `_checkout_identity` about which
    checkout an install belongs to."""
    repo = tmp_path / "repo"
    _make_repo(repo)
    (repo / "uv.lock").write_text(_UV_LOCK.format("0.30.10"))
    other = tmp_path / "other"
    other.mkdir()
    (other / "uv.lock").write_text(_UV_LOCK.format("0.30.11"))

    monkeypatch.setattr(
        build_identity, "_checkout_root", lambda directory=None: str(other)
    )

    assert build_identity._checkout_klayout_version_expected(str(repo)) == "0.30.11"
