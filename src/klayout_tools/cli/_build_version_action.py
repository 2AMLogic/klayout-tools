"""The ``klt --version`` argparse action (split out of ``parser.py``)."""

from __future__ import annotations

import argparse

from .._broken_pipe import ignore_closed_stdout


class BuildVersionAction(argparse.Action):
    """``--version``, printing the *build* identity (issue #1202).

    Replaces argparse's built-in ``action="version"`` for one reason: the
    string is computed when the flag is used, not when the parser is built.
    Resolving a source checkout's identity shells out to git, and every ``klt``
    invocation builds this parser -- an eagerly-formatted version string would
    put those subprocesses in front of every single command.
    """

    def __init__(self, option_strings, dest=argparse.SUPPRESS, help=None):
        super().__init__(
            option_strings=option_strings, dest=dest, default=argparse.SUPPRESS, nargs=0
        )
        self.help = help

    def __call__(self, parser, namespace, values, option_string=None):
        from ..build_identity import build_version

        with ignore_closed_stdout():
            print(f"klt {build_version()}", flush=True)
        parser.exit()
