"""Streaming lifecycle integration using fake USB samples and a fake WebSocket listener."""

import asyncio

import pytest

from sdr_mcp.capture import SDRCapture
from tests.test_recording import FakeSamplingSource


@pytest.mark.asyncio
async def test_active_websocket_owns_hardware_through_cancelled_read(tmp_path, monkeypatch):
    from sdr_mcp.handlers import state
    from sdr_mcp.hardware import hardware_lock
    from sdr_mcp.recording import RecordingManager
    from sdr_mcp.websocket_server import SDRWebSocketServer

    capture = SDRCapture()
    driver = FakeSamplingSource()
    driver.release_read.clear()
    capture.sdr = driver
    monkeypatch.setattr(state, "_sdr_capture", capture)
    monkeypatch.setattr(state, "_mock_mode", False)
    ws = SDRWebSocketServer()

    async def fake_initialize():
        return True

    class FakeListener:
        async def wait_closed(self):
            await asyncio.Future()

    async def fake_serve(*args, **kwargs):
        return FakeListener()

    monkeypatch.setattr(ws, "initialize_sdr", fake_initialize)
    monkeypatch.setattr("sdr_mcp.websocket_server.websockets.serve", fake_serve)
    task = asyncio.create_task(ws.start())
    try:
        assert await asyncio.to_thread(driver.read_started.wait, 1)
        assert not RecordingManager(tmp_path).start(capture, 1, 250000)["success"]
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done()
        assert not getattr(driver, "closed", False)
        assert hardware_lock.locked()
    finally:
        driver.release_read.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert driver.closed
    assert not hardware_lock.locked()


@pytest.mark.asyncio
async def test_fastmcp_client_recording_roundtrip(tmp_path, monkeypatch):
    from fastmcp import Client

    from sdr_mcp.handlers import recording, state
    from sdr_mcp.recording import RecordingManager
    from sdr_mcp.server import mcp
    from tests.test_recording import finished

    capture = SDRCapture()
    capture.sdr = FakeSamplingSource()
    manager = RecordingManager(tmp_path)
    monkeypatch.setattr(recording, "manager", manager)
    monkeypatch.setattr(state, "_sdr_capture", capture)
    monkeypatch.setattr(state, "_mock_mode", False)
    async with Client(mcp) as client:
        result = await client.call_tool(
            "sdr_recording", {"operation": "start", "duration_seconds": 0.01, "sample_rate_hz": 250000}
        )
        assert result.data["success"]
        identifier = result.data["recording_id"]
        await finished(manager)
        status = await client.call_tool("sdr_recording", {"operation": "status", "recording_id": identifier})
        assert status.data["state"] == "completed"
        assert status.data["sample_count"] == 2500
