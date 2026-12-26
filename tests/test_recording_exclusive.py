"""Exclusivity tests with labelled fake sampling source; no USB access."""

import asyncio

import pytest

from sdr_mcp.capture import SDRCapture
from tests.test_recording import FakeSamplingSource, finished


@pytest.mark.asyncio
async def test_recording_excludes_other_consumers_and_duplicate_start(tmp_path, monkeypatch):
    from sdr_mcp.handlers import device, recording, spectrum, state
    from sdr_mcp.recording import RecordingManager
    from sdr_mcp.server import sdr_recording
    from sdr_mcp.websocket_server import SDRWebSocketServer

    capture = SDRCapture()
    driver = FakeSamplingSource()
    capture.sdr = driver
    driver.release_read.clear()
    manager = RecordingManager(tmp_path)
    monkeypatch.setattr(recording, "manager", manager)
    monkeypatch.setattr(state, "_sdr_capture", capture)
    monkeypatch.setattr(state, "_mock_mode", False)
    result = await sdr_recording("start", duration_seconds=30, sample_rate_hz=250000)
    first_thread = manager._thread
    try:
        assert await asyncio.to_thread(driver.read_started.wait, 1)
        duplicate = await sdr_recording("start")
        assert not duplicate["success"]
        assert manager.status()["recording_id"] == result["recording_id"]
        for call in (
            lambda: device.initialize(),
            lambda: device.set_frequency(100),
            lambda: device.set_gain("20"),
            lambda: device.tune_preset("BBC LW"),
            lambda: device.configure_mock_mode(True),
            lambda: device.scan_frequencies(100, 101),
            lambda: spectrum.get_spectrum(),
            lambda: spectrum.start_websocket_server(),
            lambda: spectrum.stop_websocket_server(),
        ):
            busy = await call()
            assert busy["success"] is False
            assert "busy" in busy["message"].lower()
        ws = SDRWebSocketServer()
        assert not await ws.initialize_sdr()
        # A stale WebSocket object must not close/tune/read the recorder's dongle.
        assert not (await ws.stop())["success"]
        messages = []

        class FakeWebSocket:
            async def send(self, message):
                messages.append(message)

        await ws._handle_command({"command": "set_frequency", "params": {"frequency": 100000000}}, FakeWebSocket())
        assert driver.center_freq == 433920000
        assert "busy" in messages[0].lower()
        assert driver.sample_rate == 250000
        assert not (await sdr_recording("stop", recording_id="../bad"))["success"]
        assert manager.status()["state"] == "recording"
        stopped = await sdr_recording("stop", recording_id=result["recording_id"])
        assert stopped["state"] == "stopping"
        assert not (await device.set_frequency(100))["success"]
    finally:
        manager.stop()
        driver.release_read.set()
        await asyncio.to_thread(first_thread.join, 2)
        await finished(manager)
    assert driver.sample_rate == 2048000
    assert (await sdr_recording("stop"))["state"] == "stopped"


@pytest.mark.asyncio
async def test_cancelled_handler_keeps_lease_until_pending_read_finishes(tmp_path, monkeypatch):
    from sdr_mcp.handlers import spectrum
    from sdr_mcp.hardware import hardware_lock
    from sdr_mcp.recording import RecordingManager

    capture = SDRCapture()
    driver = FakeSamplingSource()
    driver.release_read.clear()
    capture.sdr = driver
    monkeypatch.setattr(spectrum, "get_sdr_capture", lambda: capture)
    monkeypatch.setattr(spectrum, "should_use_mock", lambda: False)
    task = asyncio.create_task(spectrum.get_spectrum())
    try:
        assert await asyncio.to_thread(driver.read_started.wait, 1)
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done()
        assert not RecordingManager(tmp_path).start(capture, 1, 250000)["success"]
    finally:
        driver.release_read.set()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not hardware_lock.locked()


@pytest.mark.asyncio
async def test_cancelled_capture_read_waits_for_driver():
    capture = SDRCapture()
    driver = FakeSamplingSource()
    driver.release_read.clear()
    capture.sdr = driver
    task = asyncio.create_task(capture.read_samples(256))
    try:
        assert await asyncio.to_thread(driver.read_started.wait, 1)
        task.cancel()
        await asyncio.sleep(0.01)
        assert not task.done(), "cancellation must not abandon a USB read before WebSocket closes the dongle"
    finally:
        driver.release_read.set()
        with pytest.raises(asyncio.CancelledError):
            await task


@pytest.mark.asyncio
async def test_cancelled_failed_read_remains_cancelled():
    capture = SDRCapture()
    driver = FakeSamplingSource()
    driver.fail = True
    driver.release_read.clear()
    capture.sdr = driver
    task = asyncio.create_task(capture.read_samples(256))
    assert await asyncio.to_thread(driver.read_started.wait, 1)
    task.cancel()
    await asyncio.sleep(0.01)
    driver.release_read.set()
    with pytest.raises(asyncio.CancelledError):
        await task
