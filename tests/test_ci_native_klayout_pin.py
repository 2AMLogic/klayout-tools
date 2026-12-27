"""Static guards for the `native-extraction-cross-check` job's KLayout binary
(issue #9466).

The job's oracle is the standalone `klayout` binary. Under Ubuntu 24.04's apt
package (0.28.16) the unsalicided-resistor test could not see the bulk net of
`npolyf_u` / `nplus_u`: KLayout only places a device terminal on an empty layer
from 0.30.9 (upstream issue #2345). The job therefore installs a pinned
klayout.org .deb instead, and the test asserts `SUB` / `VDD` unconditionally.
That only stays true while the install is what the issue's acceptance criteria
say it is, so these tests pin the parts of it a later edit could quietly weaken
(a floating version, an unchecked download, an apt fallback, a cache key shared
with the 0.28.16 closure) the way `test_ci_pdk_provisioning.py` pins the PDK
store. They read the parsed workflow, never the network.

Issue #10714 adds the other half: the fetch step's own `run:` script, run
offline against a stub `curl`, because a step that re-downloads a .deb its
cache already holds puts klayout.org on every run's path.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

CI_WORKFLOW = Path(__file__).parent.parent / ".github" / "workflows" / "ci.yml"
CROSS_CHECK_JOB = "native-extraction-cross-check"
APT_KLAYOUT_JOB = "asap7-drc-deck"
RESTORE_STEP = "klayout-debs"
FETCH_STEP = "klayout-fetch"
INSTALL_STEP = "Install the klayout binary"

#: KLayout 0.30.9 is the first release that places device terminals on empty
#: layers (upstream issue #2345); the job's binary may never be older.
FIXED_IN = (0, 30, 9)

#: What a cached or downloaded `.deb` holds in the offline runs of the fetch
#: step. The pin the step verifies against is the hash of `PINNED_PAYLOAD`.
PINNED_PAYLOAD = b"the pinned klayout .deb\n"
OTHER_PAYLOAD = b"a .deb that is not the pin\n"


def _jobs() -> dict:
    return yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]


def _job() -> dict:
    return _jobs()[CROSS_CHECK_JOB]


def _env() -> dict:
    return _job()["env"]


def _install_step() -> dict:
    (step,) = (s for s in _job()["steps"] if s.get("name") == INSTALL_STEP)
    return step


def _install_run() -> str:
    return _install_step()["run"]


def _fetch_step() -> dict:
    (step,) = (s for s in _job()["steps"] if s.get("id") == FETCH_STEP)
    return step


def _restore_step() -> dict:
    (step,) = (s for s in _job()["steps"] if s.get("id") == RESTORE_STEP)
    return step


def _restore_key(job: dict) -> str:
    (step,) = (s for s in job["steps"] if s.get("id") == RESTORE_STEP)
    return step["with"]["key"]


def _executable(path: Path, body: str) -> None:
    path.write_text(body)
    path.chmod(0o755)


def test_pinned_klayout_is_at_or_above_the_empty_layer_terminal_fix() -> None:
    version = _env()["KLAYOUT_VERSION"]
    assert re.fullmatch(r"\d+\.\d+\.\d+", version), f"not an exact version: {version!r}"
    assert tuple(int(p) for p in version.split(".")) >= FIXED_IN, (
        f"KLAYOUT_VERSION {version} predates {'.'.join(map(str, FIXED_IN))}: the "
        "unsalicided-resistor `W` net would be `NC_*`, not `SUB`, and its test "
        "asserts `SUB` unconditionally"
    )


def test_pin_names_one_fixed_file_with_a_sha256() -> None:
    """Version, file name, URL and hash are one pin: all must agree, the URL
    must be https and fixed (no `latest`), and the hash a full sha256."""
    env = _env()
    deb, url = env["KLAYOUT_DEB"], env["KLAYOUT_DEB_URL"]
    assert deb == f"klayout_{env['KLAYOUT_VERSION']}-1_amd64.deb"
    assert url.startswith("https://") and url.endswith(f"/{deb}"), url
    assert re.fullmatch(r"[0-9a-f]{64}", env["KLAYOUT_DEB_SHA256"])


def test_fetch_step_hashes_the_download_and_fails_closed() -> None:
    """The download is hashed against the pin before the install step can see
    it and a mismatch stops the job; a cached copy is re-hashed too, so the
    cache is not a trust root. https only, and the fetch step comes first."""
    steps = _job()["steps"]
    assert steps.index(_fetch_step()) < steps.index(_install_step())
    run = _fetch_step()["run"]
    assert "printf '%s  %s\\n' \"$KLAYOUT_DEB_SHA256\"" in run
    assert "sha256sum --check --strict" in run
    assert "--proto '=https'" in run and "--proto-redir '=https'" in run
    downloaded = '--output "$FETCH/$KLAYOUT_DEB"'
    assert downloaded in run, "the fetch step no longer downloads the pinned .deb"
    cached, rest = run.split(downloaded, 1)
    assert 'verify "$HOME/.cache/klayout-debs/$KLAYOUT_DEB"' in cached, (
        "a cached .deb is used without being re-hashed"
    )
    assert cached.index("verify") < cached.index("cp "), "cache copied before hashing"
    verified = rest.split('echo "fetched=true"', 1)[0]
    assert 'verify "$FETCH/$KLAYOUT_DEB"' in verified, "download is not hashed"
    assert re.search(r"\bexit 1\b", verified), "a hash mismatch does not stop the step"
    assert 'echo "fetched=true"' in rest, "a verified download is not reported"


def test_fetch_step_reads_the_cached_file_not_the_cache_hit() -> None:
    """Issue #10714. `cache-hit` is true only for an exact key match, and the
    key rolls with the runner image and the install scripts. Gating the cached
    .deb on it made every run re-download a file the cache held, which is
    how a klayout.org connect timeout reached this job."""
    run = _fetch_step()["run"]
    assert "steps.klayout-debs.outputs.cache-hit" not in run, (
        "the fetch step gates the cached .deb on an exact cache-key hit again: "
        "a `restore-keys` partial match would re-download a .deb the cache holds"
    )


def test_restore_keys_fallback_names_the_pin() -> None:
    """Issue #10714. The restore falls back to a prefix, so a key rolled by
    the runner digest or the install scripts' hash still reaches the entry
    saved under the old one. Every prefix carries the whole pin -- version
    and sha256 -- so a bump of either rolls the fallback too, and none can
    reach the apt 0.28.16 closure `asap7-drc-deck` keeps."""
    step = _restore_step()
    fallback = step["with"].get("restore-keys", "")
    prefixes = [p for p in fallback.splitlines() if p.strip()]
    assert prefixes, "the restore step carries no restore-keys prefix"
    apt_key = _restore_key(_jobs()[APT_KLAYOUT_JOB])
    env = _env()
    for prefix in prefixes:
        assert "${{ env.KLAYOUT_VERSION }}" in prefix, prefix
        assert "${{ env.KLAYOUT_DEB_SHA256 }}" in prefix, prefix
        resolved = prefix
        for name in ("KLAYOUT_VERSION", "KLAYOUT_DEB_SHA256"):
            resolved = resolved.replace("${{ env." + name + " }}", env[name])
        assert not apt_key.startswith(resolved), "the fallback reaches the apt closure"


def test_offline_closure_install_still_needs_an_exact_cache_hit() -> None:
    """Issue #10714. A `restore-keys` partial match restores the directory but
    reports `cache-hit` false; from that state only the fetch step may reuse
    the cached .deb. The offline install keeps its exact-hit gate, so a
    closure saved under a rolled key (another runner image, other install
    scripts) is rebuilt through apt rather than installed as is."""
    (offline, _) = _install_run().split("exit 0", 1)
    gate = '[ "$HIT" = "true" ] && [ "$FETCHED" != "true" ]'
    assert gate in offline, "the offline install no longer requires an exact hit"
    assert offline.index(gate) < offline.index("ci-apt-install-cached.sh")


def test_install_rehashes_what_it_installs_and_fails_closed() -> None:
    """The install step trusts nothing it did not just hash: the cached .deb
    before the offline install, the fetched one before the apt install."""
    run = _install_run()
    assert "sha256sum --check --strict" in run
    installed = 'scripts/ci-apt-install.sh "$FETCH/$KLAYOUT_DEB"'
    assert installed in run, "the install step no longer installs the fetched .deb"
    before, _ = run.split(installed, 1)
    offline, apt_path = before.split("exit 0", 1)
    assert 'verify "$DEBS/$KLAYOUT_DEB"' in offline, "cached .deb is not re-hashed"
    assert offline.index('verify "$DEBS/$KLAYOUT_DEB"') < offline.index(
        "ci-apt-install-cached.sh"
    ), "cached .debs installed before the klayout .deb is hashed"
    assert 'verify "$FETCH/$KLAYOUT_DEB"' in apt_path, "fetched .deb is not re-hashed"
    assert re.search(r"\bexit 1\b", apt_path), "a hash mismatch does not stop the step"


def test_install_requires_the_pinned_version_and_never_the_apt_package() -> None:
    run = _install_run()
    assert '[ "$(klayout -v)" = "KLayout $KLAYOUT_VERSION" ]' in run
    for step in _job()["steps"]:
        text = str(step.get("run", ""))
        assert not re.search(r"ci-apt-install\.sh\s+klayout\b", text), (
            f"step {step.get('name')!r} installs the apt klayout package, which "
            "Ubuntu 24.04 carries only at 0.28.x"
        )
        assert not re.search(r"apt(-get)?\s+install\b[^\n]*\bklayout\b", text)


def test_cache_key_names_the_pin_and_is_not_the_apt_closure_key() -> None:
    """The restored directory holds a different payload than `asap7-drc-deck`'s
    apt 0.28.16 closure, so the keys must differ by construction (the #5658
    rule) and this one must roll whenever the pin does."""
    key = _restore_key(_job())
    assert "${{ env.KLAYOUT_VERSION }}" in key
    assert "${{ env.KLAYOUT_DEB_SHA256 }}" in key
    assert "0.28" not in key
    asap7_key = _restore_key(_jobs()[APT_KLAYOUT_JOB])
    assert key.split("-ubuntu24.04-", 1)[0] != asap7_key.split("-ubuntu24.04-", 1)[0]


@pytest.fixture
def run_fetch(tmp_path: Path) -> SimpleNamespace:
    """Run the fetch step's own `run:` script the way Actions does (`bash -eo
    pipefail`), offline. `curl` is a stub that records its call and returns
    `download`, or fails without writing anything when it is `None`. The pin
    is the hash of `PINNED_PAYLOAD` and `$HOME/.cache/klayout-debs` holds
    `cached`. Nothing else of the job is simulated."""
    real_sha = shutil.which("sha256sum")
    if real_sha is None:
        pytest.skip("host has no sha256sum")
    script = _fetch_step()["run"]
    assert "${{" not in script, (
        "the fetch step's run: carries a workflow expression; resolve it here "
        "so the test runs what CI runs"
    )
    tools = tmp_path / "tools"
    tools.mkdir()
    sha_dir = str(Path(real_sha).parent)
    system_path = os.pathsep.join((sha_dir, os.defpath.lstrip(os.pathsep)))
    events = tmp_path / "events"
    _executable(
        tools / "curl",
        "#!/bin/sh\n"
        'echo "curl $*" >> "$EVENTS"\n'
        '[ "$CURL_STATUS" = ok ] || exit 22\n'
        'while [ "$#" -gt 0 ]; do\n'
        '  [ "$1" = --output ] && out=$2\n'
        "  shift\n"
        "done\n"
        'printf "%s" "$CURL_BODY" > "$out"\n',
    )
    home = tmp_path / "home"
    runner_temp = tmp_path / "runner-temp"
    runner_temp.mkdir()
    output = tmp_path / "github-output"
    deb, url = _env()["KLAYOUT_DEB"], _env()["KLAYOUT_DEB_URL"]
    fetched = runner_temp / "klayout-fetch" / deb

    def run(
        cached: bytes | None, download: bytes | None
    ) -> subprocess.CompletedProcess:
        shutil.rmtree(home, ignore_errors=True)
        if cached is not None:
            debs = home / ".cache" / "klayout-debs"
            debs.mkdir(parents=True)
            (debs / deb).write_bytes(cached)
        events.write_text("")
        output.write_text("")
        return subprocess.run(
            ["bash", "-eo", "pipefail", "-c", script],
            env={
                "PATH": os.pathsep.join((str(tools), system_path)),
                "HOME": str(home),
                "RUNNER_TEMP": str(runner_temp),
                "GITHUB_OUTPUT": str(output),
                "KLAYOUT_DEB": deb,
                "KLAYOUT_DEB_URL": url,
                "KLAYOUT_DEB_SHA256": hashlib.sha256(PINNED_PAYLOAD).hexdigest(),
                "CURL_BODY": (download or b"").decode(),
                "CURL_STATUS": "ok" if download is not None else "22",
                "EVENTS": str(events),
                "LC_ALL": "C",
            },
            capture_output=True,
            text=True,
        )

    return SimpleNamespace(
        run=run, events=events, output=output, fetched=fetched, url=url
    )


def test_fetch_step_reuses_a_cached_deb_that_hashes_to_the_pin(run_fetch) -> None:
    """Issue #10714, the state its `restore-keys` fallback creates on every
    run until `main` saves the rolled key: `cache-hit` is false, yet the
    restored directory holds the pinned .deb. The step takes it and makes no
    download."""
    result = run_fetch.run(cached=PINNED_PAYLOAD, download=PINNED_PAYLOAD)

    assert result.returncode == 0, result.stderr
    assert run_fetch.events.read_text() == "", "the pinned .deb was downloaded anyway"
    assert run_fetch.output.read_text().splitlines() == ["fetched=false"]
    assert "no download" in result.stdout
    assert run_fetch.fetched.read_bytes() == PINNED_PAYLOAD


@pytest.mark.parametrize(
    "cached", [None, OTHER_PAYLOAD], ids=["no-cache", "stale-cache"]
)
def test_fetch_step_downloads_unless_a_cached_deb_hashes_to_the_pin(
    run_fetch, cached: bytes | None
) -> None:
    """No cached file, or one that no longer matches the pin: the step
    downloads over the pinned URL and leaves the verified file behind."""
    result = run_fetch.run(cached=cached, download=PINNED_PAYLOAD)

    assert result.returncode == 0, result.stderr
    (call,) = run_fetch.events.read_text().splitlines()
    assert call.startswith("curl ")
    assert call.endswith(f" --output {run_fetch.fetched} {run_fetch.url}")
    assert run_fetch.output.read_text().splitlines() == ["fetched=true"]
    assert run_fetch.fetched.read_bytes() == PINNED_PAYLOAD


@pytest.mark.parametrize(
    "cached", [None, OTHER_PAYLOAD], ids=["no-cache", "stale-cache"]
)
@pytest.mark.parametrize(
    "download", [OTHER_PAYLOAD, None], ids=["hash-mismatch", "failed-download"]
)
def test_fetch_step_fails_closed_when_the_download_is_not_the_pin(
    run_fetch, cached: bytes | None, download: bytes | None
) -> None:
    """A download that does not hash to the pin, or that fails, stops the
    step: nothing is reported fetched for the install step to take, a stale
    cached file included."""
    result = run_fetch.run(cached=cached, download=download)

    assert result.returncode != 0
    assert run_fetch.output.read_text() == ""
    if download is None:
        assert not run_fetch.fetched.exists()
    else:
        assert (
            "::error::" in result.stderr and "refusing to install it" in result.stderr
        )
