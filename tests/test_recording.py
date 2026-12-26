"""Recorder runtime tests: real SDRCapture with a labelled fake driver, no RF hardware."""

import asyncio
import json
import threading
import time
from pathlib import Path

import numpy as np
import pytest

from sdr_mcp.capture import SDRCapture


class FakeSamplingSource:
    """Synchronous pyrtlsdr-compatible fake; never accesses a USB device."""

    def __init__(self):
        self.sample_rate = 2048000.0
        self.center_freq = 433920000.0
        self.gain = 19.7
        self.freq_correction = 60
        self.read_started = threading.Event()
        self.release_read = threading.Event()
        self.release_read.set()
        self.fail = False

    def read_samples(self, count):
        self.read_started.set()
        assert self.release_read.wait(3), "fake source was not released"
        if self.fail:
            raise OSError("fake USB read failure")
        return np.full(count, 0.25 - 0.5j, dtype=np.complex128)

    def read_bytes(self, size):
        values = self.read_samples(size // 2)
        return bytes([159, 64]) * len(values)

    def close(self):
        self.closed = True


async def finished(manager):
    for _ in range(500):
        result = manager.status()
        if result["state"] in {"completed", "stopped", "error"}:
            return result
        await asyncio.sleep(0.01)
    pytest.fail("fake recording did not finish")


@pytest.mark.asyncio
async def test_background_raw_iq_roundtrip(tmp_path, monkeypatch):
    from sdr_mcp import server

    assert hasattr(server, "sdr_recording"), "raw-IQ recording tool is missing"
    from sdr_mcp.handlers import recording, state
    from sdr_mcp.recording import RecordingManager

    capture = SDRCapture()
    driver = FakeSamplingSource()
    capture.sdr = driver
    # Deliberately stale cached fields: recording must describe the actual driver.
    manager = RecordingManager(tmp_path)
    monkeypatch.setattr(recording, "manager", manager)
    monkeypatch.setattr(state, "_sdr_capture", capture)
    monkeypatch.setattr(state, "_mock_mode", False)
    driver.release_read.clear()
    start = time.monotonic()
    result = await server.sdr_recording("start", duration_seconds=0.02, sample_rate_hz=250000)
    assert time.monotonic() - start < 0.25
    assert result["success"]
    assert Path(result["path"]).parent == tmp_path
    try:
        assert await asyncio.to_thread(driver.read_started.wait, 1)
        assert (await server.sdr_recording("status", recording_id=result["recording_id"]))["state"] == "recording"
    finally:
        driver.release_read.set()
    result = await finished(manager)
    assert result["state"] == "completed"
    iq = np.fromfile(result["path"], dtype="<c8")
    assert iq.size == 5000
    np.testing.assert_allclose(iq, (31.5 - 63.5j) / 127.5)
    metadata = json.loads(Path(result["metadata_path"]).read_text())
    assert metadata["sample_count"] == iq.size
    assert metadata["bytes_written"] == iq.nbytes
    assert metadata["center_frequency_hz"] == 433920000
    assert metadata["gain"] == 19.7
    assert metadata["sample_rate_hz"] == 250000
    assert metadata["source"] == "rtl_sdr"
    assert driver.sample_rate == 2048000
    assert capture.sample_rate == driver.sample_rate
    assert driver.center_freq == 433920000
    assert driver.gain == 19.7


@pytest.mark.parametrize(
    "duration,rate",
    [
        (0, 250000),
        (-1, 250000),
        (121, 250000),
        (float("nan"), 250000),
        (float("inf"), 250000),
        (True, 250000),
        (1, 249999),
        (1, 1024001),
        (1, 500000),
        (1, True),
        (1, 250000.5),
    ],
)
def test_reject_invalid_bounds(tmp_path, duration, rate):
    from sdr_mcp.recording import RecordingManager

    capture = SDRCapture()
    capture.sdr = FakeSamplingSource()
    result = RecordingManager(tmp_path).start(capture, duration, rate)
    assert result["success"] is False
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_reject_mock_or_uninitialized_without_probe(tmp_path, monkeypatch):
    from sdr_mcp.handlers import recording, state
    from sdr_mcp.mock_capture import MockSDRCapture
    from sdr_mcp.recording import RecordingManager
    from sdr_mcp.server import sdr_recording

    monkeypatch.setattr(recording, "manager", RecordingManager(tmp_path))
    monkeypatch.setattr(state, "_sdr_capture", None)
    monkeypatch.setattr(state, "_mock_mode", None)

    def forbidden_probe():
        pytest.fail("recording must not discover or initialize hardware")

    monkeypatch.setattr(SDRCapture, "is_available", forbidden_probe)
    assert not (await sdr_recording("start"))["success"]
    for capture in (MockSDRCapture(), SDRCapture()):
        monkeypatch.setattr(state, "_sdr_capture", capture)
        assert not (await sdr_recording("start"))["success"]
    assert not list(tmp_path.iterdir())


@pytest.mark.asyncio
async def test_registered_tool_schema_and_unknown_operations():
    from sdr_mcp.server import mcp, sdr_recording

    tools = await mcp.list_tools()
    tool = next(tool for tool in tools if tool.name == "sdr_recording")
    assert tool.parameters["properties"]["operation"]["enum"] == ["start", "status", "stop"]
    assert set(tool.parameters["properties"]) == {"operation", "recording_id", "duration_seconds", "sample_rate_hz"}
    assert not (await sdr_recording("unknown"))["success"]
