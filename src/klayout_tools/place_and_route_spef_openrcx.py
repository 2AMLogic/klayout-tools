"""``request.post_route_spef_engine: "openrcx"`` (issue #12654): the
``post_route_spef`` extraction through OpenROAD's OpenRCX instead of ``klt
extract --parasitics``.

OpenRCX reads the routed DEF and the PDK's own rules file, so this pass needs
neither the merged GDS nor a ``klt extract`` deck. The extraction itself is
``klt extract``'s ``"engine": "openrcx"``
(:mod:`klayout_tools.extract_openrcx`); what follows it -- the ``read_spef``
session, the correlation counts, the SDF -- is the one
:func:`~klayout_tools.place_and_route_sta._post_route_spef_metrics` runs for
either engine.

The rules file is ``request.post_route_spef_rules``, or the PDK's own for the
run's ``pdk.interconnect_corner``. Every refusal about it comes before the
first stage runs, and none falls back to the other engine.
"""

from __future__ import annotations

import glob
import os
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from ._sta_spef_net_names import _spef_net_names
from .extract_base import ExtractError
from .extract_openrcx import OPENRCX_ENGINE, OpenRcxRequest, run_resolved_openrcx
from .pdk import variant_dir_of
from .pdk_root_token import canonical_pdk_root_token, expand_pdk_root_token
from .place_and_route_base import PlaceAndRouteError
from .place_and_route_post_route import post_route_step
from .post_route_sta_errors import PostRouteStaError

#: ``request.post_route_spef_engine`` values; the first is the default.
SPEF_ENGINES = ("klt", OPENRCX_ENGINE)

#: The flavours of ``rules.openrcx.<variant>.<corner>`` tried, in order. They
#: are the ones the PDKs' own LibreLane ``config.tcl`` selects: gf180mcu's
#: unsuffixed file, and sky130's ``.calibre`` where it is shipped, else
#: ``.spef_extractor``. Any other flavour has to be named in the request.
RULES_FLAVOURS = ("", ".calibre", ".spef_extractor")

_RULES_FIELD = "request.post_route_spef_rules"


def _readable(path: str, where: str) -> str:
    """The file ``path`` names, fully resolved so that the one checked here is
    the one extracted with and reported; or a request error naming it."""
    # Tested as written: resolution would fold `missing/..` away.
    if not os.path.isfile(path):
        raise PlaceAndRouteError(f"{where}: OpenRCX rules file not found: '{path}'")
    # The filesystem's reading: `abspath` would fold `..` after a symlink.
    path = os.path.realpath(path)
    try:
        with open(path, "rb") as handle:
            handle.read(1)
    except OSError as exc:
        raise PlaceAndRouteError(
            f"{where}: could not read OpenRCX rules file '{path}': {exc}"
        ) from exc
    return path


def _pdk_rules_file(pdk_info: dict[str, Any], corner: str) -> str:
    """The resolved PDK variant's own rules file for ``corner``."""
    variant = pdk_info["variant"]
    directory = os.path.join(variant_dir_of(pdk_info) or "", "libs.tech", "librelane")
    stem = os.path.join(directory, f"rules.openrcx.{variant}.{corner}")
    for flavour in RULES_FLAVOURS:
        # `lexists`: a dangling link is the PDK's answer, reported as such.
        if os.path.lexists(stem + flavour):
            return _readable(stem + flavour, f"{_RULES_FIELD} (from the PDK)")
    others = sorted(map(os.path.basename, glob.glob(glob.escape(stem) + ".*")))
    raise PlaceAndRouteError(
        "request.post_route_spef_engine 'openrcx': PDK variant "
        f"'{variant}' has no OpenRCX rules file for interconnect corner "
        f"'{corner}': looked for '{stem}' with suffix "
        + ", ".join(repr(flavour) for flavour in RULES_FLAVOURS)
        + (f" (found only {', '.join(others)})" if others else "")
        + f"; name a file in {_RULES_FIELD}"
    )


@dataclass(frozen=True)
class OpenRcxPass:
    """One run's OpenRCX extraction: the inputs, resolved before routing."""

    #: Fully resolved, like the LEFs below.
    rules: str
    corner: str
    tech_lef: str
    #: Cell, I/O and macro LEFs, as the flow's own stages read them.
    lefs: tuple[str, ...]
    request_dir: str
    threads: int

    @post_route_step("spef_extraction")
    def extract(
        self,
        *,
        def_path: str,
        spef_path: str,
        engine_logs: list[dict[str, Any]] | None,
    ) -> tuple[list[str], dict[str, Any]]:
        """Write ``def_path``'s SPEF to ``spef_path``. Returns the nets it
        names and the fields it adds to ``spef_sta``."""
        # The directory only: a link at `spef_path` itself is replaced, never
        # followed to the file it names.
        directory, name = os.path.split(spef_path)
        output_dir = os.path.realpath(directory)
        request = OpenRcxRequest(
            def_path=os.path.realpath(def_path),
            def_stem=os.path.splitext(name)[0],
            lefs=self.lefs,
            corners={self.corner: {"rules": self.rules, "tech_lef": self.tech_lef}},
            output_dir=output_dir,
            # One name whichever engine wrote it, so that no SPEF of the other
            # engine is left where a reader looks for this run's.
            spefs={self.corner: os.path.join(output_dir, name)},
            merge_via_res=True,
            threads=self.threads,
        )
        try:
            report = run_resolved_openrcx(request, self.request_dir)
            net_names = _spef_net_names(spef_path)
        except (ExtractError, PostRouteStaError, OSError) as exc:
            raise PlaceAndRouteError(
                f"request.post_route_spef: OpenRCX extraction failed on the "
                f"routed DEF '{def_path}': {exc}"
            ) from exc
        extracted = report["corners"][self.corner]
        if engine_logs is not None:
            engine_logs.append(extracted["engine_log"])
        return net_names, {
            "engine": OPENRCX_ENGINE,
            "rules_path": self.rules,
            "rules_content_hash": extracted["rules"]["sha256"],
            "extraction_warnings": report["warnings"],
        }


@dataclass(frozen=True)
class SpefEngine:
    """The request's validated extraction engine."""

    #: Whether this run extracts with OpenRCX: selected, and SPEF enabled.
    openrcx: bool
    #: ``request.post_route_spef_rules`` as written.
    rules: str | None
    request_dir: str
    #: ``request.pdk.interconnect_corner``.
    corner: str
    #: ``request.threads``, resolved.
    threads: int

    def openrcx_pass(
        self, pdk_info: dict[str, Any], tech_lef: str, lefs: Sequence[str] = ()
    ) -> OpenRcxPass | None:
        """The run's OpenRCX pass with its one rules file resolved, or
        ``None`` when OpenRCX does not run."""
        if not self.openrcx:
            return None
        if self.rules is None:
            rules = _pdk_rules_file(pdk_info, self.corner)
        else:
            rules = _named_rules_file(self.rules, self.request_dir, pdk_info["root"])
        return OpenRcxPass(
            rules=rules,
            corner=self.corner,
            tech_lef=os.path.realpath(tech_lef),
            lefs=tuple(dict.fromkeys(os.path.realpath(lef) for lef in lefs)),
            request_dir=self.request_dir,
            threads=self.threads,
        )


def _named_rules_file(rules: str, request_dir: str, pdk_root: str) -> str:
    """The file the request names: absolute, relative to the request, or under
    ``$PDK_ROOT``, which is the root of the PDK the run resolved."""
    token = canonical_pdk_root_token(rules)
    if token is not None:
        return _readable(expand_pdk_root_token(token, pdk_root), _RULES_FIELD)
    return _readable(os.path.join(request_dir, rules), _RULES_FIELD)


def validate_spef_engine(
    request: dict[str, Any], request_dir: str, enabled: bool, corner: str, threads: int
) -> SpefEngine:
    """``request.post_route_spef_engine`` and ``.post_route_spef_rules``. When
    the pass is ``enabled`` a named rules file must be readable; one the PDK
    has to place waits for :meth:`SpefEngine.openrcx_pass`."""
    engine = request.get("post_route_spef_engine")
    if engine is None:
        engine = SPEF_ENGINES[0]
    if engine not in SPEF_ENGINES:
        raise PlaceAndRouteError(
            "request.post_route_spef_engine must be one of: "
            f"{', '.join(SPEF_ENGINES)} (got {engine!r})"
        )
    rules = request.get("post_route_spef_rules")
    if rules is not None and not (isinstance(rules, str) and rules):
        raise PlaceAndRouteError(f"{_RULES_FIELD} must be a non-empty string")
    if rules is not None and engine != OPENRCX_ENGINE:
        raise PlaceAndRouteError(
            f"{_RULES_FIELD} requires request.post_route_spef_engine: 'openrcx' -- "
            "'klt extract --parasitics' reads no OpenRCX rules file"
        )
    openrcx = enabled and engine == OPENRCX_ENGINE
    if openrcx and rules is not None and canonical_pdk_root_token(rules) is None:
        _named_rules_file(rules, request_dir, "")
    return SpefEngine(
        openrcx=openrcx,
        rules=rules,
        request_dir=request_dir,
        corner=corner,
        threads=threads,
    )
