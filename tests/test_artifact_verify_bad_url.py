"""URL validation and transport errors in both artifact verifiers (#12503)."""

from __future__ import annotations

import json
import socket
from urllib.parse import urlsplit

import pytest

from klayout_tools import artifact_verify
from klayout_tools.cli import main
from test_artifact_verify import PAYLOAD, _entry, _manifest, _run_vendored, _sha
from test_artifact_verify import broker as broker
from test_artifact_verify import no_url_leak as no_url_leak
from test_artifact_verify import vendor as vendor


def _both_verifiers(vendor, manifest, base, capsys, fmt="json"):
    args = [str(manifest), "--broker", base, "--format", fmt]
    code = main(["artifact", "verify", *args])
    return (code, *capsys.readouterr()), _run_vendored(vendor, manifest, base, fmt)


@pytest.mark.parametrize(
    "bad_base",
    [
        "http://127.0.0.1:notaport",
        "http://[::1",
        "http://bad host",
        "https://127.0.0.1:65536",
        "http://127.0.0.1:\t80",
        "http://127.0.0.1:1/\x85",
        "http://127..0.0.1:1",
        "http://127.0.0.1:1/café",
        "http://127.0.0.1:1/?tag=café",
    ],
)
@pytest.mark.parametrize("source", ["broker", "presigned"])
@pytest.mark.parametrize("fmt", ["json", "text"])
def test_verify_rejects_bad_url_without_disclosing_it(
    broker, tmp_path, vendor, capsys, caplog, monkeypatch, bad_base, source, fmt
):
    manifest = _manifest(tmp_path, [_entry(_sha(PAYLOAD), len(PAYLOAD))])
    base = broker.base if source == "presigned" else bad_base
    broker.base = bad_base  # The fake uses this only to build presigned GET URLs.
    connect = socket.create_connection

    def only_broker(address, *args, **kwargs):
        assert source == "presigned" and address == ("127.0.0.1", urlsplit(base).port)
        return connect(address, *args, **kwargs)

    monkeypatch.setattr(socket, "create_connection", only_broker)
    endpoints = ("127.0.0.1", "127..0.0.1", "notaport", "::1", "bad host", "65536")
    for code, out, err in _both_verifiers(vendor, manifest, base, capsys, fmt):
        assert code == 1 and out == "" and err.strip()
        for token in ("Traceback", "/s3/", "fake0secret", "caf", *endpoints):
            assert token not in out + err + caplog.text
        if fmt == "json":
            payload = json.loads(err)
            assert payload["schema_version"] == 1
            error = payload["error"]
            assert error["command"] == "artifact verify"
            assert error["code"] == "bad_url"
            assert error["message"].strip()


def test_broker_accepts_idna_host_and_escaped_path():
    artifact_verify.BrokerClient("https://bücher.example/caf%C3%A9")


@pytest.mark.parametrize(
    "url", ["http://user:pass@host", "http://host?query", "http://host#fragment"]
)
def test_broker_rejects_credentials_query_and_fragment(url):
    with pytest.raises(artifact_verify.ArtifactError) as caught:
        artifact_verify.BrokerClient(url)
    assert caught.value.code == "bad_url"


def test_verify_connection_refusal_codes(broker, tmp_path, vendor, capsys):
    manifest = _manifest(tmp_path, [_entry(_sha(PAYLOAD), len(PAYLOAD))])
    with socket.socket() as unused:  # Reserve a loopback port without listening.
        unused.bind(("127.0.0.1", 0))
        refused = f"http://127.0.0.1:{unused.getsockname()[1]}"
        base = broker.base
        broker.base = refused
        for url, expected in (
            (refused, "broker_unreachable"),
            (base, "transfer_failed"),
        ):
            for code, out, err in _both_verifiers(vendor, manifest, url, capsys):
                assert code == 1 and out == ""
                assert "fake0secret" not in err
                assert json.loads(err)["error"]["code"] == expected
