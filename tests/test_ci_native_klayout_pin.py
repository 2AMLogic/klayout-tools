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
"""

from __future__ import annotations

import re
from pathlib import Path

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


def _restore_key(job: dict) -> str:
    (step,) = (s for s in job["steps"] if s.get("id") == RESTORE_STEP)
    return step["with"]["key"]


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
