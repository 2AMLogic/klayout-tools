"""Show a path under the user's home directory as ``~`` (issue #8975).

``klt sim``'s PDK-ambiguity and ``.spiceinit`` warnings name the paths they
are about on stderr -- a channel consumers save beside a run's report, where
the report's own path-privacy rule (``docs/json-contract.md``) is not
enforced: ``klt env-provenance lint-envelope`` reads JSON envelopes only,
and ``scan`` can only flag an expanded home path after it was written. An
expanded ``$HOME`` in such a line publishes the user name of whoever ran
it. :func:`home_relative` renders the path the way the shell spells it --
``~/.ciel`` rather than ``/home/<user>/.ciel`` -- which identifies the
install as well as the expanded path does, and which the search-order labels
printed beside it (``search root: ~/.ciel``) already use.
"""

from __future__ import annotations

import os


def home_relative(path: str) -> str:
    """``path`` with the current ``$HOME`` shown as ``~``: ``~`` for the home
    directory itself, ``~/rest`` for a path beneath it on a path-component
    boundary (``/home/u2`` is not under ``/home/u``). Any other path is
    returned unchanged, so ``/opt/pdk`` stays absolute.

    An unset, empty or root ``$HOME`` rewrites nothing.
    """
    home = (os.environ.get("HOME") or "").rstrip(os.sep)
    if not home:
        return path
    home = os.path.normpath(home)
    if path == home:
        return "~"
    if path.startswith(home + os.sep):
        return "~" + path[len(home) :]
    return path
