"""Fixtures for the ``klt release`` tests (issue #12407).

``build_block_repo(root)`` makes a small block repo: a copy of
``examples/signoff`` -- a real sky130 sketch with the real ``klt drc`` and
``klt lvs`` envelopes for it and a manifest citing them as T1 items 3 and 4
-- plus ``extract.json``, a ``klt extract`` report tying the pre-extracted
``layout.spice`` that LVS report compared back to ``block.gds``. ``commit``
commits it with a fixed identity and date, so two copies get one commit id.

The manifest grades 2 of 11 T1 items, so a package built from it is a
pre-release. ``grade_at_t1`` patches the grader ``klt release pack`` calls to
return the same report with every T1 row met, item 2 citing a layout
attestation for ``block.gds`` and item 11 citing the LVS report: the
release-status plumbing is under test here, not ``klt signoff``'s grading.

``build_fill_layout(path)`` draws functional geometry in the four corners of
a 100 um square and dummy fill at its centre, once as a ``FILL_tile`` cell
and once as datatype 4, so a render can be sampled where it is functional,
fill or empty whichever way the image is oriented.

``install_fake_gh`` puts a ``gh`` on ``PATH`` that models one repository's
release, its assets and its tags over a directory (``FakeForge``).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import klayout.db as kdb

from klayout_tools import release_pack_evidence
from klayout_tools._layout import write_layout
from klayout_tools.release_pack import PackOptions, run_pack
from klayout_tools.release_package import CHECKSUMS, format_checksums

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
EXAMPLE = Path("examples") / "signoff"
BLOCK = "example-current-mirror"
TOP = "current_mirror"
SIZE = 200

_GIT_ENV = {
    "GIT_AUTHOR_NAME": "Block Author",
    "GIT_AUTHOR_EMAIL": "author@example.com",
    "GIT_AUTHOR_DATE": "2026-12-30T00:00:00+00:00",
    "GIT_COMMITTER_NAME": "Block Author",
    "GIT_COMMITTER_EMAIL": "author@example.com",
    "GIT_COMMITTER_DATE": "2026-12-30T00:00:00+00:00",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_SYSTEM": os.devnull,
}


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def git(root: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", "-C", str(root), *args],
        env={**os.environ, **_GIT_ENV},
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def commit(root: Path, message: str = "block") -> str:
    """Commit everything under ``root`` and return the commit id."""
    if not (root / ".git").exists():
        git(root, "init", "-q", "-b", "main")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)
    return git(root, "rev-parse", "HEAD")


def build_block_repo(root: Path, *, committed: bool = True) -> Path:
    """The example block under ``root`` (see the module docstring)."""
    target = root / EXAMPLE
    shutil.copytree(REPO_ROOT / EXAMPLE, target)
    extract = {
        "schema_version": 1,
        "status": "extracted",
        "netlist_sha256": sha256(target / "layout.spice"),
        "provenance": {
            "input": {
                "content_hash": "sha256:" + sha256(target / "block.gds"),
                "role": "layout",
            }
        },
    }
    (target / "extract.json").write_text(json.dumps(extract, indent=2) + "\n")
    if committed:
        commit(root)
    return root


def options(out: Path, **overrides) -> PackOptions:
    """Pack options for the example block, run from the repo root."""
    settings = {
        "manifest": str(EXAMPLE / "manifest.json"),
        "layout": str(EXAMPLE / "block.gds"),
        "output_dir": str(out),
        "extract_reports": (str(EXAMPLE / "extract.json"),),
        "width": SIZE,
        "height": SIZE,
    }
    settings.update(overrides)
    return PackOptions(**settings)


def pack(root: Path, out: Path, monkeypatch, **overrides) -> dict:
    """Pack the block repo at ``root`` into ``out`` from its root, as
    ``klt signoff --manifest`` is run."""
    monkeypatch.chdir(root)
    return run_pack(options(out, **overrides))


def rewrite_checksums(package: Path) -> None:
    """Recompute ``SHA256SUMS`` for what ``package`` now holds -- what a
    careless or hostile editor of a package does after changing a file."""
    digests = {
        path.name: sha256(path) for path in package.iterdir() if path.name != CHECKSUMS
    }
    (package / CHECKSUMS).write_bytes(format_checksums(digests))


def edit_json(path: Path, change) -> None:
    """Apply ``change(document)`` to the JSON file at ``path``."""
    document = json.loads(path.read_text())
    change(document)
    path.write_text(json.dumps(document, indent=2) + "\n")


def drop_files(package: Path, *names: str) -> None:
    """Take files out of ``package`` and out of every list that names them --
    what is left to find is what the signoff report says about them."""
    for name in names:
        (package / name).unlink()

    def change(provenance):
        for key in ("evidence", "files"):
            provenance[key] = [e for e in provenance[key] if e["file"] not in names]
        if (provenance["netlist"] or {}).get("file") in names:
            provenance["netlist"] = None

    edit_json(package / "provenance.json", change)
    rewrite_checksums(package)


def cite(root: Path, item: int, *names: str) -> None:
    """Make the example manifest cite the named example files for ``item``:
    one as a path, several as a list. Commits the block."""
    paths = [str(EXAMPLE / name) for name in names]
    edit_json(
        root / EXAMPLE / "manifest.json",
        lambda m: m["evidence"].update(
            {str(item): paths[0] if len(paths) == 1 else paths}
        ),
    )
    commit(root, f"cite {', '.join(names)}")


def grade_at_t1(monkeypatch, root: Path, *, item6_not_applicable: bool = False) -> None:
    """Grade at T1 with a layout attestation and optionally a digital item 6."""
    attestation = EXAMPLE / "item-2.json"
    digest = "sha256:" + sha256(root / EXAMPLE / "block.gds")
    envelope = {
        "schema_version": 1,
        "kind": "generic",
        "status": "pass",
        "provenance": {"input": {"content_hash": digest, "role": "layout"}},
    }
    (root / attestation).write_text(json.dumps(envelope, indent=2) + "\n")
    commit(root, "attest item 2")
    real = release_pack_evidence.build_tier_report

    def graded(manifest, **kwargs):
        report = real(manifest, **kwargs)
        report["tier"] = "T1"
        report["t1_met_count"] = report["t1_item_count"]
        for row in report["items"]:
            if row["tier"] != "T1":
                continue
            row["status"], row["reason"] = "met", None
            if row["id"] == 6 and item6_not_applicable:
                row.update(status="not_applicable", partition="digital")
                report["t1_met_count"] -= 1
                report["t1_not_applicable_count"] = 1
            if row["id"] == 2:
                row["citation"] = {
                    "file": str(attestation),
                    "kind": "generic",
                    "check_status": "pass",
                    "content_hash": digest,
                }
            if row["id"] == 11:
                lvs = report["items"][3]["citation"]
                row["citation"] = {"parts": [lvs] if lvs else []}
        return report

    monkeypatch.setattr(release_pack_evidence, "build_tier_report", graded)


class _LayoutError(Exception):
    pass


def build_fill_layout(path: Path) -> Path:
    """Corner boxes on 68/20, a ``FILL_tile`` placed at the centre holding a
    box on 69/20, and a datatype-4 box on 70/4 left of the centre."""
    layout = kdb.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("BLOCK")
    metal = layout.layer(68, 20)
    for x, y in ((0, 0), (80, 0), (0, 80), (80, 80)):
        top.shapes(metal).insert(
            kdb.Box(x * 1000, y * 1000, (x + 20) * 1000, (y + 20) * 1000)
        )
    tile = layout.create_cell("FILL_tile")
    tile.shapes(layout.layer(69, 20)).insert(kdb.Box(0, 0, 10000, 10000))
    top.insert(kdb.CellInstArray(tile.cell_index(), kdb.Trans(45000, 45000)))
    top.shapes(layout.layer(70, 4)).insert(kdb.Box(25000, 45000, 35000, 55000))
    write_layout(layout, str(path), _LayoutError)
    return path


#: Windows ``(x0, y0, x1, y1)`` of a ``SIZE`` x ``SIZE`` render of
#: :func:`build_fill_layout` (2 px per um): a corner box, the fill cell, the
#: fill datatype and a place nothing is drawn. Each holds whichever way the
#: image rows run. A window, not a point: KLayout's default styles draw a
#: shape as an outline over a sparse stipple.
WINDOW_FUNCTIONAL = (2, 2, 38, 38)
WINDOW_FILL_CELL = (86, 86, 114, 114)
WINDOW_FILL_DATATYPE = (46, 86, 74, 114)
WINDOW_EMPTY = (90, 10, 110, 30)


def ink(png: Path, window: tuple[int, int, int, int]) -> int:
    """How many pixels of ``window`` are not the canvas colour."""
    import klayout.lay as lay

    image = lay.PixelBuffer.read_png(str(png))
    canvas = image.pixel(100, 20)
    x0, y0, x1, y1 = window
    return sum(
        image.pixel(x, y) != canvas for x in range(x0, x1) for y in range(y0, y1)
    )


_FAKE_GH = r"""
import json, os, shutil, sys
from pathlib import Path

root = Path(os.environ["GH_FAKE_DIR"])
state = root / "release.json"
assets = root / "assets"
tags = root / "tags.json"
args = sys.argv[1:]
with open(root / "log", "a") as handle:
    handle.write(" ".join(args) + "\n")

def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)

def load(path, default):
    return json.loads(path.read_text()) if path.exists() else default

def option(name, default=None):
    for index, value in enumerate(args):
        if value == name:
            return args[index + 1]
        if value.startswith(name + "="):
            return value.split("=", 1)[1]
    return default

def files():
    return [Path(value) for value in args[3:] if os.path.isfile(value)]

def save(release):
    release["assets"] = [{"name": p.name} for p in sorted(assets.iterdir())]
    state.write_text(json.dumps(release))

def ensure_tag(target):
    table = load(tags, {"refs": {}, "tags": {}})
    table["refs"].setdefault(tag, {"type": "commit", "sha": target})
    tags.write_text(json.dumps(table))

if args == ["--version"]:
    print(os.environ.get("GH_FAKE_VERSION", "gh version 2.99.0 (2026-12-01)"))
    sys.exit(0)
command = " ".join(args[:2])
# GH_FAKE_FAIL is the start of a command line, or that plus one later option.
broken, _, flag = os.environ.get("GH_FAKE_FAIL", "").partition(" --")
if broken == command and (not flag or "--" + flag in args):
    fail("HTTP 403: Resource not accessible by integration")
release = load(state, None)
if args[0] == "api":
    rest = args[1].split("/git/", 1)[1]
    if rest == "refs" and option("--method") == "POST":
        ref = option("-f").removeprefix("ref=refs/klt-release-locks/")
        try:
            (root / ("lock-" + ref)).touch(exist_ok=False)
        except FileExistsError:
            fail("Reference already exists (HTTP 422)")
        sys.exit(0)
    if rest.startswith("refs/klt-release-locks/") and option("--method") == "DELETE":
        (root / ("lock-" + rest.split("/")[-1])).unlink()
        sys.exit(0)
    kind = "refs" if rest.startswith("ref/") else "tags"
    name = rest.split("tags/", 1)[1]
    table = load(tags, {}).get(kind, {})
    if name not in table:
        fail("gh: Not Found (HTTP 404)")
    print(json.dumps({"object": table[name]}))
    sys.exit(0)
tag = args[2]
if release is None or release["tagName"] != tag:
    if command != "release create":
        fail("release not found")
elif command == "release create":
    fail("a release with the same tag name already exists")
if command == "release view":
    release["body"] = release["notes"]
    print(os.environ.get("GH_FAKE_VIEW_OUTPUT") or json.dumps(release))
elif command == "release download":
    for path in assets.iterdir():
        shutil.copy(path, Path(option("--dir")) / path.name)
elif command == "release create":
    assets.mkdir(exist_ok=True)
    for path in files():
        shutil.copy(path, assets / path.name)
    ensure_tag(option("--target"))
    save({
        "tagName": tag,
        "isDraft": os.environ.get("GH_FAKE_DRAFT") == "1",
        "isPrerelease": "--prerelease" in args
        and os.environ.get("GH_FAKE_DROP_PRERELEASE") != "1",
        "url": "https://github.example/" + option("--repo") + "/releases/tag/" + tag,
        "title": option("--title"),
        "notes": Path(option("--notes-file")).read_text(),
    })
elif command == "release upload":
    for path in files():
        shutil.copy(path, assets / path.name)
    save(release)
elif command == "release delete-asset":
    (assets / args[3]).unlink()
    save(release)
elif command == "release edit":
    release["title"] = option("--title", release["title"])
    if option("--notes-file"):
        release["notes"] = Path(option("--notes-file")).read_text()
    if os.environ.get("GH_FAKE_IGNORE_DRAFT") != "1":
        release["isDraft"] = option("--draft") == "true"
    release["isPrerelease"] = option("--prerelease") == "true"
    if not release["isDraft"]:
        ensure_tag(option("--target", release.get("targetCommitish")))
    save(release)
else:
    fail("unknown command: " + command)
"""


class FakeForge:
    """The directory the fake ``gh`` keeps one repository's release in."""

    def __init__(self, root: Path) -> None:
        self.root = root

    @property
    def release(self) -> dict | None:
        path = self.root / "release.json"
        return json.loads(path.read_text()) if path.exists() else None

    def update_release(self, **fields) -> None:
        release = self.release
        release.update(fields)
        (self.root / "release.json").write_text(json.dumps(release))

    @property
    def assets(self) -> dict[str, bytes]:
        directory = self.root / "assets"
        if not directory.is_dir():
            return {}
        return {path.name: path.read_bytes() for path in directory.iterdir()}

    @property
    def log(self) -> list[str]:
        path = self.root / "log"
        return path.read_text().splitlines() if path.exists() else []

    def set_tag(self, tag: str, commit: str, *, annotated: bool = False) -> None:
        """Point ``tag`` at ``commit``, through a tag object when annotated."""
        path = self.root / "tags.json"
        table = json.loads(path.read_text()) if path.exists() else {}
        table.setdefault("refs", {})
        table.setdefault("tags", {})
        if annotated:
            table["tags"]["a" * 40] = {"type": "commit", "sha": commit}
            table["refs"][tag] = {"type": "tag", "sha": "a" * 40}
        else:
            table["refs"][tag] = {"type": "commit", "sha": commit}
        path.write_text(json.dumps(table))

    def seed_release(
        self, tag: str, commit: str, files: dict[str, bytes], *, draft: bool = False
    ) -> None:
        """A release for ``tag``, or a draft whose tag has yet to be created."""
        (self.root / "assets").mkdir(exist_ok=True)
        for name, data in files.items():
            (self.root / "assets" / name).write_bytes(data)
        if not draft:
            self.set_tag(tag, commit)
        release = {
            "tagName": tag,
            "isDraft": draft,
            "targetCommitish": commit,
            "isPrerelease": False,
            "url": "https://github.example/existing",
            "title": "existing",
            "notes": "existing notes",
            "assets": [{"name": name} for name in sorted(files)],
        }
        (self.root / "release.json").write_text(json.dumps(release))


def install_fake_gh(tmp_path: Path, monkeypatch) -> FakeForge:
    """Put the fake ``gh`` first on ``PATH`` and return its forge."""
    bin_dir = tmp_path / "fake-gh-bin"
    forge_dir = tmp_path / "fake-gh-forge"
    bin_dir.mkdir()
    forge_dir.mkdir()
    script = bin_dir / "gh"
    script.write_text(f"#!{sys.executable}\n{_FAKE_GH}")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("GH_FAKE_DIR", str(forge_dir))
    return FakeForge(forge_dir)
