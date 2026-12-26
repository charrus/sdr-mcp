import asyncio
import json
import socket
from unittest.mock import AsyncMock

import numpy as np
import pytest
import websockets

from sdr_mcp.capture import SDRCapture
from sdr_mcp.handlers import spectrum, state
from sdr_mcp.websocket_server import SDRWebSocketServer


@pytest.fixture
def tuned(monkeypatch):
    from sdr_mcp import audio_stream

    monkeypatch.setattr(audio_stream, "_relay", None)
    capture = SDRCapture()
    capture.serial_number = "RADIO-A"
    capture.sdr = object()
    capture.initialize = AsyncMock(return_value=False)
    capture.close = AsyncMock()
    monkeypatch.setattr(state, "_mock_mode", False)
    monkeypatch.setattr(state, "_sdr_capture", capture)
    return capture


@pytest.mark.asyncio
async def test_reuse_tuned_handle(tuned):
    assert await SDRWebSocketServer().initialize_sdr()
    tuned.initialize.assert_not_awaited()


@pytest.mark.asyncio
async def test_start_failure_is_reported(tuned):
    tuned.sdr = None
    try:
        result = await spectrum.start_websocket_server("127.0.0.1", 0)
        assert not result["success"]
    finally:
        await spectrum.stop_websocket_server()


@pytest.mark.asyncio
async def test_live_pcm_and_port_release(tuned):
    async def simulated_iq(n):
        await asyncio.sleep(n / tuned.sample_rate)
        t = np.arange(n) / tuned.sample_rate
        wanted = np.exp(25j * np.sin(2 * np.pi * 1000 * t))
        other = 2 * np.exp(2j * np.pi * 400000 * t + 15j * np.sin(2 * np.pi * 2000 * t))
        return wanted + other

    tuned.read_samples = simulated_iq
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    try:
        result = await spectrum.start_websocket_server("127.0.0.1", port)
        assert result["success"]
        await asyncio.sleep(0.05)
        async with websockets.connect(result["websocket_url"]) as client:
            config = json.loads(await client.recv())
            assert config["audio"]["sample_rate"] == 48000 and not config["mock_mode"]
            frames = []
            async with asyncio.timeout(2):
                while len(frames) < 4:
                    data = await client.recv()
                    if isinstance(data, bytes):
                        frames.append(np.frombuffer(data, "<f4"))
            pcm = np.concatenate(frames)
            assert np.isfinite(pcm).all() and pcm.std() > 0.01
            peak = np.argmax(abs(np.fft.rfft(pcm - pcm.mean()))) * 48000 / len(pcm)
            assert peak == pytest.approx(1000, abs=5)
            assert len(pcm) == 4 * 3072
    finally:
        await spectrum.stop_websocket_server()
    with socket.create_server(("127.0.0.1", port)):
        pass
    tuned.close.assert_awaited_once()


@pytest.mark.asyncio
async def test_continuous_usb_stops_before_release(tuned):
    import time
    from contextlib import aclosing

    class Driver:
        stopped = False
        finished = False

        def read_samples_async(self, callback, n):
            for _ in range(50):
                callback(np.ones(n, complex), self)
                if self.stopped:
                    self.finished = True
                    return
                time.sleep(0.005)

        def cancel_read_async(self):
            self.stopped = True

    tuned.sdr = Driver()
    server = SDRWebSocketServer()
    server.is_running = True
    async with aclosing(server._sample_blocks()) as blocks:
        assert len(await anext(blocks)) == 131072
    assert tuned.sdr.finished
