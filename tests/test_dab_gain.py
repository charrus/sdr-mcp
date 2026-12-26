import asyncio
from contextlib import nullcontext

from sdr_mcp.handlers import dab
from sdr_mcp.tools.dab import sdr_dab


def test_block_gain(monkeypatch):
    monkeypatch.setenv("SDR_MCP_DAB_GAIN_12B", "40.2")
    monkeypatch.delenv("SDR_MCP_DAB_GAIN_6A", raising=False)
    monkeypatch.setattr(dab, "receiver", lambda job: nullcontext())
    monkeypatch.setattr(dab, "snapshot", lambda: {"services": {"0xc238": "BBC WorldService"}})
    assert asyncio.run(sdr_dab("scan", " 12b "))["gain_db"] == 40.2
    assert asyncio.run(sdr_dab("scan", "6A"))["gain_db"] == 49.6
    assert asyncio.run(sdr_dab("scan", "12B", gain_db=32.8))["gain_db"] == 32.8


def test_invalid_profile(monkeypatch):
    for value in ("bad", "nan", "0", "50"):
        monkeypatch.setenv("SDR_MCP_DAB_GAIN_12B", value)
        assert not asyncio.run(sdr_dab("start", station="BBC World Service"))["success"]
        assert asyncio.run(sdr_dab("status"))["state"] == "idle"
