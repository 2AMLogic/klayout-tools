"""An in-memory ``klt sim`` batch job store for the ``--find-completed``
tests (issue #12097): it keeps what a real submit uploads, so a lookup only
ever sees what the submit path wrote. No fleet call is made."""

from __future__ import annotations

import json
import re
from pathlib import Path

from helpers.subprocess_fakes import fake_completed
from test_sim_batch import _status

_MISSING = "An error occurred (404) when calling the HeadObject operation: Not Found"


def _key(uri: str) -> str:
    return uri.partition("//")[2].partition("/")[2]


class Store:
    """A bucket in a dict, plus a provisioner that launches nothing real."""

    def __init__(self) -> None:
        self.objects: dict[str, str] = {}
        self.metadata: dict[str, dict[str, str]] = {}
        self.calls: list[list[str]] = []
        #: A substring of the joined argv -> the failure it gets instead.
        self.failures: dict[str, object] = {}

    def __call__(self, argv: list[str], timeout_s: float) -> object:
        self.calls.append(list(argv))
        joined = " ".join(argv)
        for needle, failure in self.failures.items():
            if needle in joined:
                return failure
        if "list-objects-v2" in argv:
            return self._list(argv)
        if "head-object" in argv:
            return self._head(argv[argv.index("--key") + 1])
        if "cp" in argv:
            return self._copy(argv)
        return fake_completed()

    def _list(self, argv):
        prefix = argv[argv.index("--prefix") + 1]
        query = argv[argv.index("--query") + 1]
        suffix = re.search(r"ends_with\(Key, '(.*)'\)", query).group(1)
        under = [key for key in self.objects if key.startswith(prefix)]
        if not under:
            return fake_completed("null\n")
        return fake_completed(json.dumps([k for k in under if k.endswith(suffix)]))

    def _head(self, key):
        if key not in self.objects:
            return fake_completed(returncode=254, stderr=_MISSING)
        head = {
            "Metadata": self.metadata.get(key, {}),
            "LastModified": "2026-12-29T00:00:00+00:00",
        }
        return fake_completed(json.dumps(head))

    def _copy(self, argv):
        source, destination = argv[argv.index("cp") + 1 : argv.index("cp") + 3]
        if destination.startswith("s3://"):
            self._upload(argv, source, _key(destination))
        elif "--recursive" in argv:
            prefix = _key(source)
            for key, content in self.objects.items():
                if key.startswith(prefix):
                    path = Path(destination, key[len(prefix) :])
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(content)
        elif _key(source) not in self.objects:
            return fake_completed(returncode=1, stderr=_MISSING)
        elif destination == "-":
            return fake_completed(self.objects[_key(source)])
        return fake_completed()

    def _upload(self, argv, source, key):
        if "--recursive" in argv:
            for path in Path(source).rglob("*"):
                if path.is_file():
                    name = f"{key}/{path.relative_to(source)}"
                    self.objects[name] = path.read_text()
            return
        self.objects[key] = Path(source).read_text()
        if "--metadata" in argv:
            pairs = argv[argv.index("--metadata") + 1].split(",")
            self.metadata[key] = dict(pair.split("=", 1) for pair in pairs)

    def finish(self, job_id, points, *, state="done", exit_code="0", version="0.11.0"):
        """What the worker leaves behind for a job that ran ``points``."""
        prefix = f"jobs/{job_id}"
        self.objects[f"{prefix}/status.json"] = _status(state, exit_code=exit_code)
        self.objects[f"{prefix}/outputs/report.json"] = _report(points)
        if version is not None:
            self.objects[f"{prefix}/outputs/runner_identity.json"] = json.dumps(
                {"runner_klt_version": version}
            )

    def writes(self) -> list[list[str]]:
        """Every command that could change the store or the fleet."""
        return [
            argv
            for argv in self.calls
            if "launch" in argv
            or any(verb in argv for verb in ("put-object", "delete-object", "rm"))
            or ("cp" in argv and argv[argv.index("cp") + 2].startswith("s3://"))
        ]


def _report(points) -> str:
    corners = [
        {
            "corner_id": point.corner_id,
            "process": point.process,
            "supply_v": point.supply_v,
            "temperature_c": point.temperature_c,
            "status": "pass",
            "runtime_s": 1.0,
            "measurements": [],
            "diagnostics": [],
            "artifacts": {"log": None, "raw": None, "waveform": None, "deck": None},
            "monte_carlo": None,
        }
        for point in points
    ]
    return json.dumps(
        {
            "schema_version": 2,
            "status": "pass",
            "corner_count": len(corners),
            "passed": len(corners),
            "failed": 0,
            "errored": 0,
            "environment": {"engine": "ngspice", "engine_version": "46"},
            "measurements": [],
            "corners": corners,
        }
    )
