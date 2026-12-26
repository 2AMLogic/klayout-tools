"""The ``$PDK_ROOT/<relative>`` token for PDK files a report echoes (issues
#1870, #5812, #8493).

A report committed as evidence must not move with the PDK's mount point, so a
path under the resolved PDK root is written as ``$PDK_ROOT/<relative>`` --
``klt place-and-route``'s ``portable_paths`` (#3820), ``klt lvs``'s
``provenance.pin_order_sources[].path`` (#5812) and the ``deck`` /
``deck_file`` leaves of ``klt drc --engine klayout`` and ``klt lvs --engine
klayout-runset`` (#8493). A path outside the root, a relative path and an
already-tokenised value are returned unchanged.

The ``--check``/``--rerun`` consumers expand the token again on the verifying
host (:func:`klayout_tools._report_verify.resolve_committed_path`), against the
roots the caller knows first and then the host's own: ``$PDK_ROOT`` when set,
then the install ``klayout_tools.pdk.find_pdk`` resolves for the variant the
token's path names (a store install reached without ``$PDK_ROOT``) -- the
first segment that names one, which on a version-manager store is not the
first of all. An *input* spelled with the token -- ``klt drc``'s ``--deck-file``
and its request ``deck_file`` (#11018) -- is placed by
:func:`place_pdk_root_token` instead, a pinned ``--pdk-root`` alone when given.
PDK resolution is the one shared concern ``docs/ARCHITECTURE.md``
carves out of verb self-containment, which is why this module sits in the
``pdk`` group rather than beside any one verb's report assembly.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Iterable
from typing import Any

PDK_ROOT_TOKEN = "$PDK_ROOT"
_PDK_ROOT_BRACED_TOKEN = "${PDK_ROOT}"
PdkRootSource = str | Callable[[], str | None] | None


def path_under_root(path: str, root: str) -> str | None:
    """``path`` relative to ``root`` (POSIX, ``"."`` for the root itself), or
    ``None`` when it is not inside it. Both sides are ``realpath``-resolved,
    so a symlinked PDK root tokenises the same as its target (issue #5812:
    ``klt lvs``'s report assembly reuses this for ``pin_order_sources``)."""
    resolved = os.path.realpath(path)
    base = os.path.realpath(root)
    if resolved == base:
        return "."
    if not resolved.startswith(base.rstrip(os.sep) + os.sep):
        return None
    return os.path.relpath(resolved, base).replace(os.sep, "/")


def is_pdk_root_token(value: Any) -> bool:
    """Whether ``value`` is ``$PDK_ROOT`` itself or a path under it."""
    return isinstance(value, str) and (
        value == PDK_ROOT_TOKEN or value.startswith(f"{PDK_ROOT_TOKEN}/")
    )


def tokenise_pdk_path(path: str | None, pdk_root: str | None) -> str | None:
    """``path`` as ``$PDK_ROOT/<relative>`` when it is an absolute path inside
    ``pdk_root``; any other value is returned unchanged (``None`` included)."""
    if not isinstance(path, str) or not os.path.isabs(path) or not pdk_root:
        return path
    relative = path_under_root(path, pdk_root)
    if relative is None:
        return path
    return PDK_ROOT_TOKEN if relative == "." else f"{PDK_ROOT_TOKEN}/{relative}"


def deck_token_root(pdk_info: dict[str, Any] | None, deck_file: str) -> str | None:
    """The install root a native deck's report paths tokenise against: the
    root ``find_pdk`` resolved for ``provenance.pdk``, else -- no ``--pdk``/
    ``--pdk-root`` selection -- the install ``deck_file`` itself sits in."""
    if pdk_info:
        return pdk_info.get("root")
    return install_root_of(deck_file)


def install_root_of(path: str) -> str | None:
    """Prefer the configured PDK root for a deck below it, including runsets
    shared by several variants. Otherwise discover the enclosing variant's
    install, if any."""
    from . import pdk

    configured = os.path.expanduser(os.environ.get("PDK_ROOT", ""))
    if configured and path_under_root(path, configured) is not None:
        return configured
    tree = pdk.tree_of(path)
    if tree is None:
        return None
    try:
        return pdk.find_pdk(variant=os.path.basename(tree))["root"]
    except pdk.PdkNotFoundError:
        return None


def expand_pdk_root_token(value: str, pdk_root: str) -> str:
    """``value`` with its leading ``$PDK_ROOT`` replaced by ``pdk_root``."""
    suffix = value.removeprefix(PDK_ROOT_TOKEN).removeprefix("/")
    return os.path.join(pdk_root, suffix) if suffix else pdk_root


def resolve_pdk_root_token(value: Any, pdk_roots: Iterable[str]) -> Any:
    """``value`` with a ``$PDK_ROOT/`` token expanded against ``pdk_roots``, in
    order: the first expansion naming an existing path; failing that, the
    first expansion (the path that was looked for); with no root at all, the
    token as given, so the caller's own not-found diagnostic names it. A
    value that is not a token is returned unchanged."""
    if not is_pdk_root_token(value):
        return value
    roots = [root for root in pdk_roots if root]
    if not roots:
        return value
    first = expand_pdk_root_token(value, roots[0])
    for root in roots:
        candidate = expand_pdk_root_token(value, root)
        if os.path.exists(candidate):
            return candidate
    return first


def host_pdk_roots(token: str) -> list[str]:
    """The install roots this host offers for ``token`` (a ``$PDK_ROOT/``
    path): ``$PDK_ROOT`` when set, then the root ``find_pdk`` resolves for the
    variant the token's path names. The segments before the variant's own
    ``libs.tech``/``libs.ref`` are tried in order and the first that resolves
    wins: ``sky130A`` in ``$PDK_ROOT/sky130A/libs.tech/...``, or the fifth of
    a version-manager store's ``$PDK_ROOT/ciel/sky130/versions/<rev>/sky130A/
    libs.ref/...`` (issue #9543), whose leading segments name the manager,
    the family and the revision. A flat install's ``$PDK_ROOT/libs.tech/...``
    names no variant, so only the environment can place it."""
    roots = []
    env_root = os.environ.get("PDK_ROOT")
    if env_root:
        roots.append(os.path.abspath(os.path.expanduser(env_root)))
    segments = token.removeprefix(PDK_ROOT_TOKEN).removeprefix("/").split("/")
    if len(segments) > 1:
        from . import pdk

        leading = []
        for segment in segments:
            if segment in ("libs.tech", "libs.ref"):
                break
            leading.append(segment)
        for variant in leading:
            try:
                roots.append(pdk.find_pdk(variant=variant)["root"])
            except pdk.PdkNotFoundError:
                continue
            break
    return roots


def canonical_pdk_root_token(value: Any) -> str | None:
    """``value`` as an unbraced ``$PDK_ROOT`` token -- the token itself or a
    path under it, ``${PDK_ROOT}`` accepted and respelled -- or ``None`` for
    anything else. A variable merely *named* like it (``$PDK_ROOT_FD``) is
    not a token."""
    if not isinstance(value, str):
        return None
    for spelling in (PDK_ROOT_TOKEN, _PDK_ROOT_BRACED_TOKEN):
        if value == spelling or value.startswith(f"{spelling}/"):
            return PDK_ROOT_TOKEN + value.removeprefix(spelling)
    return None


def place_pdk_root_token(value: str, pdk_root: str | None = None) -> str:
    """A ``$PDK_ROOT/`` token naming an *input* file, placed on this host;
    any other value is returned unchanged (issue #11018).

    ``pdk_root`` (``--pdk-root``) places the token, and only that root: the
    pin says the install *is* there, so a deck missing from it is the
    caller's not-found diagnostic naming the pinned path, never a reason to
    run another install's deck. Without one, the host's own order applies
    (:func:`host_pdk_roots`). The first placement that exists wins, else the
    first looked for; with no root at all the token itself comes back, so
    that diagnostic names the token.
    """
    token = canonical_pdk_root_token(value)
    if token is None:
        return value
    if pdk_root:
        pinned = os.path.abspath(os.path.expanduser(pdk_root))
        return expand_pdk_root_token(token, pinned)
    return resolve_pdk_root_token(token, host_pdk_roots(token))


def pdk_request_path_parts(
    value: str, request_dir: str, pdk_root: PdkRootSource
) -> tuple[str, str]:
    """Return the request text to expand and its literal base directory."""
    token, separator, suffix = value.partition("/")
    if token in (PDK_ROOT_TOKEN, _PDK_ROOT_BRACED_TOKEN):
        root = pdk_root() if callable(pdk_root) else pdk_root
        if root:
            # Keep the suffix relative, even if it begins with another slash,
            # a tilde, or a variable expanding to an absolute path.
            return "." + separator + suffix, os.path.join(request_dir, root)
    return value, request_dir


def lazy_pdk_root_for_cell_library(
    cell_library: str,
    error_cls: type[Exception],
    *,
    variant: str | None = None,
    root: str | None = None,
) -> Callable[[], str]:
    """Return a cached resolver for the PDK install root serving ``cell_library``.

    Applies the same ``find_pdk`` + ``default_variant_shipping`` selection as
    liberty resolution, deferred until invoked so requests without ``$PDK_ROOT``
    tokens do not trigger early PDK discovery.
    """
    resolved: str | None = None

    def _resolve() -> str:
        nonlocal resolved
        if resolved is None:
            from . import pdk, pdk_cells

            try:
                info = pdk.find_pdk(variant=variant, root=root)
            except pdk.PdkNotFoundError as exc:
                raise error_cls(str(exc)) from exc
            info = pdk_cells.default_variant_shipping(cell_library, info, variant, root)
            resolved = info["root"]
        return resolved

    return _resolve
