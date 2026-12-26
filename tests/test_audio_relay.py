"""Audio relay bind configuration and UDP delivery regressions."""

import socket
import threading
import time

import numpy as np
import pytest

from sdr_mcp import audio_stream


@pytest.fixture
def relay(monkeypatch):
    monkeypatch.setattr(audio_stream, "_relay", None)
    yield
    if audio_stream._relay is not None:
        audio_stream._relay.stop()


def test_relay_uses_configured_bind_address(monkeypatch, relay):
    monkeypatch.setenv("SDR_AUDIO_BIND_HOST", "127.0.0.2")
    assert audio_stream.get_audio_relay().host == "127.0.0.2"


def test_relay_defaults_to_loopback(monkeypatch, relay):
    monkeypatch.delenv("SDR_AUDIO_BIND_HOST", raising=False)
    assert audio_stream.get_audio_relay().host == "127.0.0.1"


def test_udp_audio_reaches_subscribers_on_configured_address(monkeypatch, relay):
    monkeypatch.setenv("SDR_AUDIO_BIND_HOST", "127.0.0.2")
    receiver = audio_stream.get_audio_relay()
    receiver.playback = False
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        probe.bind(("127.0.0.2", 0))
        receiver.port = probe.getsockname()[1]
    received = []
    ready = threading.Event()

    def on_audio(data):
        received.append(data)
        ready.set()

    receiver.subscribe(on_audio)
    receiver.start()
    payload = np.array([0.1, -0.2, 0.3], dtype=np.float32).tobytes()
    deadline = time.monotonic() + 2
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sender:
        while not ready.is_set() and time.monotonic() < deadline:
            sender.sendto(payload, ("127.0.0.2", receiver.port))
            ready.wait(0.02)
    assert ready.is_set(), "UDP audio did not reach the configured interface"
    assert received[0] == payload
