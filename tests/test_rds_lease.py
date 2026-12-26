import pytest

from sdr_mcp.handlers import state
from sdr_mcp.hardware import hardware_lock
from sdr_mcp.mock_capture import MockSDRCapture
from sdr_mcp.tools.device import sdr_device


@pytest.mark.asyncio
async def test_rds_respects_existing_recording(monkeypatch):
    capture = MockSDRCapture()
    monkeypatch.setattr(state, "_sdr_capture", capture)
    before = capture.center_freq
    with hardware_lock:
        result = await sdr_device("rds", frequency_mhz=97.3, duration_s=2)
    assert result.get("status") == "busy"
    assert capture.center_freq == before
