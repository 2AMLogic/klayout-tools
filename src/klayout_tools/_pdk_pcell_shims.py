"""PDK-bundled compat shims specific vendor PyCell packages need (issue #1630).

Data only, split out of :mod:`klayout_tools.pdk_pcell` (file-size ratchet),
which applies it: the ``sys.path`` hint, the ``tkinter`` workaround and the
missing-shim diagnosis. :data:`klayout_tools.pdk._PCELL_SHIM_ROOTS` holds the
shim directories ``klt pdk find`` checks.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

from .pdk import _PCELL_SHIM_ROOTS


@dataclass(frozen=True)
class _VendorCompatShim:
    """A PDK-bundled compat layer one specific vendor PyCell *package* needs
    (issue #1630) -- as opposed to a genuine third-party PyPI dependency klt
    has no relationship to (sky130A's ``gdsfactory``/``kfactory``).

    Keyed by *package name* in :data:`_VENDOR_COMPAT_SHIMS`, never applied
    PDK-wide: this must only ever affect the package(s) that actually need
    it (ihp-sg13g2's ``sg13g2_pycell_lib``), never sky130A's unrelated
    ``cells`` package or any other PDK's packages.
    """

    #: Path segments, relative to the PDK's PyCell ``lib_dir``, of the
    #: directory to add to ``sys.path`` before importing the package --
    #: ihp-sg13g2 nests its ``cni`` compat layer one level deeper
    #: (``pycell4klayout-api/source/python/cni``) than the packages
    #: :func:`_load_libraries` already knows how to reach.
    sys_path_hint: tuple[str, ...]

    #: Path segments, relative to ``lib_dir``, of the shim's own top-level
    #: vendored directory (``pycell4klayout-api``) -- checked for the
    #: uninitialized-git-submodule signature :func:`_find_empty_vendor_subdir`
    #: already detects, distinct from ``package``'s own directory.
    shim_root: tuple[str, ...]

    #: The top-level module name this shim provides (``"cni"``) -- used both
    #: to recognise "this *is* the shim's own module failing to import" (as
    #: opposed to some unrelated missing dependency of the same package) and
    #: to name it in diagnostic text.
    provides_module: str

    #: Whether a ``tkinter``-presence crash is known to occur inside this
    #: shim's PCell instantiation path (verified against ihp-sg13g2's
    #: ``pycell4klayout-api``, see :mod:`klayout_tools.pdk_pcell`) and must be worked
    #: around immediately before instantiating any PCell from the package.
    needs_tkinter_workaround: bool

    #: Where to obtain the shim when the install lacks it (issue #4236): named
    #: in the unavailable reason. Release tarballs omit git submodules, so the
    #: fix is to populate ``shim_root`` from the PDK's own pinned submodule.
    source_hint: str = ""


#: IHP's ``cni`` layer, shared by both of its processes.
_IHP_CNI_SHIM = _VendorCompatShim(
    sys_path_hint=("pycell4klayout-api", "source", "python"),
    shim_root=_PCELL_SHIM_ROOTS["sg13g2_pycell_lib"],
    provides_module="cni",
    needs_tkinter_workaround=True,
    source_hint=(
        "https://github.com/IHP-GmbH/pycell4klayout-api, at the revision "
        "the PDK release pins (clone IHP-Open-PDK at the same tag with "
        "`git clone --recurse-submodules`, or run `git submodule update "
        "--init` for that path)"
    ),
)

#: Packages (by name, as returned by :func:`klayout_tools.pdk._pcell_packages_in`)
#: known to need a PDK-bundled compat shim beyond what :func:`_load_libraries`
#: puts on ``sys.path`` by default. See :class:`_VendorCompatShim`.
_VENDOR_COMPAT_SHIMS: dict[str, _VendorCompatShim] = {
    "sg13g2_pycell_lib": _IHP_CNI_SHIM,
    # ihp-sg13cmos5l symlinks the shim into its sibling's submodule (#11790).
    "sg13cmos5l_pycell_lib": replace(
        _IHP_CNI_SHIM,
        source_hint=_IHP_CNI_SHIM.source_hint
        + "; ihp-sg13cmos5l's copy is a symlink into ihp-sg13g2's, so that "
        "sibling tree is needed too",
    ),
}
