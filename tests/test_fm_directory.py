import numpy as np
import pytest

from sdr_mcp.handlers import device, rds, state
from sdr_mcp.hardware import hardware_lock
from sdr_mcp.mock_capture import MockSDRCapture
from sdr_mcp.tools.device import sdr_device


@pytest.mark.asyncio
async def test_directory(monkeypatch):
    radio = MockSDRCapture()
    before = radio.center_freq, radio.gain
    monkeypatch.setattr(state, "_sdr_capture", radio)
    monkeypatch.setattr(state, "_mock_mode", True)

    async def sweep(capture, grid, step):
        assert hardware_lock.locked() and step == 100000
        powers = np.zeros(len(grid))
        powers[13], powers[35] = 24, 13
        return powers

    async def samples(n):
        return np.ones(256)

    def decode(*args):
        assert hardware_lock.locked()
        good = radio.center_freq == 89050000
        return dict(
            groups=40 if good else 1,
            ps="BBC R2  " if good else "BB??????",
            pi="C202",
            radiotext="Programme",
            radiotext_complete=True,
        )

    monkeypatch.setattr(device, "_sweep_channel_powers", sweep)
    monkeypatch.setattr(radio, "read_samples_contiguous", samples)
    monkeypatch.setattr(rds, "decode_rds", decode)
    result = await sdr_device("fm_directory", gain="43.9", duration_s=3)
    assert result["success"] and result["mock_mode"] and result["identified"] == 1
    a, b = result["stations"]
    assert (a["frequency_mhz"], a["name"], a["radiotext"], a["snr_db"]) == (88.8, "BBC R2", "Programme", 24)
    assert b["name"] is None and b["status"] == "partial"
    assert (radio.center_freq, radio.gain) == before
    with hardware_lock:
        assert (await sdr_device("fm_directory"))["status"] == "busy"


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["scan", "rds"])
async def test_failed_tune_never_uses_previous_station(monkeypatch, operation):
    radio = MockSDRCapture()
    monkeypatch.setattr(state, "_sdr_capture", radio)
    monkeypatch.setattr(state, "_mock_mode", True)
    reads = []

    async def reject(freq):
        return False

    async def read(n):
        reads.append(n)
        return None

    monkeypatch.setattr(radio, "set_frequency", reject)
    monkeypatch.setattr(radio, "read_samples", read)
    monkeypatch.setattr(radio, "read_samples_contiguous", read)
    result = await sdr_device(operation, start_freq=88, end_freq=90, frequency_mhz=89)
    assert not reads
    assert result.get("status") == "scan_error" or result.get("success") is False
