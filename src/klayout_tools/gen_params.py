"""Load generator parameters and retain the origin of a params file: the
directory for relative inputs and the identity of the file that was read."""

import json
import os
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from ._file_directory import FileDirectory, pin_file
from .gen_base import GenError


@dataclass(frozen=True)
class ParamsFile:
    """Where params read from a file came from."""

    directory: FileDirectory
    #: ``(st_dev, st_ino)`` of the descriptor they were read through.
    identity: tuple[int, int]


def load_params_arg(value: str | None) -> dict[str, Any]:
    """The ``params`` of :func:`load_params_source`."""
    with ExitStack() as files:
        return load_params_source(value, files)[0]


def load_params_source(
    value: str | None, files: ExitStack
) -> tuple[dict[str, Any], ParamsFile | None]:
    """A CLI ``--params`` value as ``(params, the file's origin or None)``.

    A path to a JSON file (existing files win first), inline JSON, or ``None``
    for ``{}``, per docs/cli/gen.md. Raises :class:`GenError` on anything else.
    """
    if value is None:
        return {}, None
    origin = None
    if os.path.isfile(value):
        try:
            parent, name = os.path.split(value)
            directory = FileDirectory.bind(files, Path(parent))
            with open(name, encoding="utf-8", opener=directory.opener) as handle:
                origin = ParamsFile(directory, pin_file(files, handle.fileno()))
                data = json.load(handle)
        except (OSError, UnicodeDecodeError) as exc:
            raise GenError(f"could not read params file '{value}': {exc}") from exc
        except (ValueError, RecursionError) as exc:  # long int #10421, deep JSON #10428
            raise GenError(f"params file '{value}' is not valid JSON: {exc}") from exc
    else:
        try:
            data = json.loads(value)
        except (ValueError, RecursionError) as exc:
            raise GenError(
                "--params must be a path to a JSON file or an inline JSON "
                f"object: {exc}"
            ) from exc

    if not isinstance(data, dict):
        raise GenError("--params must decode to a JSON object")
    return data, origin
