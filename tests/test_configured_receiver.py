from unittest.mock import Mock

import pytest

from sdr_mcp.handlers import dab, state
from sdr_mcp.tools import sensors


@pytest.mark.asyncio
async def test_use_configured_receiver(monkeypatch):
    cap = Mock(serial_number="RADIO-A")
    monkeypatch.setattr(state, "get_sdr_capture", lambda: cap)
    monkeypatch.setattr(state, "should_use_mock", lambda: False)
    monkeypatch.setenv("SDR_MCP_SERIAL", "RADIO-A")
    cap.resolve_serial.side_effect = ValueError("stop before hardware access")
    with pytest.raises(ValueError, match="stop before hardware access"), dab.receiver(None):
        pytest.fail("unexpected hardware access")
    cap.resolve_serial.assert_called_once_with("RADIO-A")
    monkeypatch.setattr(sensors, "sample", lambda *args: b"sample")
    monkeypatch.setattr(sensors, "analyse", lambda *args: {"success": True})
    assert (await sensors.measure(868300000, 1, None, None))["success"]
    monkeypatch.setenv("SDR_MCP_SERIAL", "RADIO-B")
    assert not (await sensors.measure(868300000, 1, None, None))["success"]
    with pytest.raises(RuntimeError, match="serial"), dab.receiver(None):
        pytest.fail("wrong receiver")
