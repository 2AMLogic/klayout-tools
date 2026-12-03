"""Shared loader and manifest fixtures for ingest-canary tests."""

import importlib.util
import json
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).parent.parent / "scripts"


def _load_ingest_canary():
    spec = importlib.util.spec_from_file_location(
        "ingest_canary", SCRIPTS_DIR / "ingest-canary.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules["ingest_canary"] = module
    spec.loader.exec_module(module)
    return module


ic = _load_ingest_canary()


def _write_manifest(tmp_path, entries):
    path = tmp_path / "canaries.json"
    path.write_text(json.dumps(entries))
    return path


def _entry(name, ref=None):
    return {"repo": f"2AMLogic/{name}", "slug": name, "pdk": "sky130", "ref": ref}
