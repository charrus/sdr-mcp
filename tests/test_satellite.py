import time
from datetime import UTC, datetime

import numpy as np
import pytest

from sdr_mcp.hardware import hardware_lock
from sdr_mcp.tools import orbit_jobs as jobs
from sdr_mcp.tools import satellite as sat


def test_passes_and_shift(tmp_path, monkeypatch):
    path = tmp_path / "tle"
    path.write_text(
        "ISS\n1 25544U 98067A   26361.57230339  .00004973  00000+0  94996-4 0  9993\n2 25544  51.6325  62.9168 0006527 173.3983 186.7093 15.50017779601733\n"
    )
    monkeypatch.setattr(sat, "TLES", path)
    now = datetime(2026, 12, 28, tzinfo=UTC)
    body = sat.elements("ISS", now)
    passes = sat.predict(body, 51.5, -0.1, now, 24, 5, 145800000)
    assert passes and all(
        p["rise"] < p["peak"] < p["set"] and p["rise_shift_hz"] > 0 > p["set_shift_hz"] for p in passes
    )
    with pytest.raises(ValueError, match="stale"):
        sat.elements("ISS", datetime(2027, 2, 1, tzinfo=UTC))


def test_schedule_does_not_hold_radio(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(jobs, "ROOT", tmp_path)
    assert jobs.run_job("scheduled", lambda *_: pytest.fail("unexpected capture"), delay=60)["state"] == "waiting"
    try:
        assert not hardware_lock.locked()
        assert not jobs.run_job("scheduled", None)["success"]
    finally:
        jobs.job_status("scheduled", True)


def test_capture_cleanup_and_image(tmp_path, monkeypatch):
    import threading

    from PIL import Image

    monkeypatch.setenv("SDR_MCP_SERIAL", "test-radio")

    def invoke(args, folder, stop, timeout):
        if args[0] == "rtl_sdr":
            assert args[2] == "test-radio"
            (folder / "pass.cu8").write_bytes(bytes(2 * sat.RATE))
        elif args[1].endswith("_80k"):
            (folder / "80k").mkdir()
            Image.new("L", (256, 64)).save(folder / "80k/test.png")
        return 0

    monkeypatch.setattr(sat, "invoke", invoke)
    monkeypatch.setattr(sat, "shift", lambda *_: 0)
    result = sat.record(tmp_path, threading.Event(), 137900000, 40, 1, None, None)
    assert result["success"] and len(result["images"]) == 1 and not list(tmp_path.glob("*.cu8"))


def test_remove_doppler():
    t = np.arange(10000) / sat.RATE
    iq = np.exp(2j * np.pi * 2000 * t)
    out, phase = sat.rotate(iq, 2000, 2000, 0)
    assert np.max(abs(out - 1)) < 0.001 and abs(np.sin(phase)) < 0.001


def test_job(tmp_path, monkeypatch):
    monkeypatch.setattr(jobs, "_jobs", {})
    monkeypatch.setattr(jobs, "ROOT", tmp_path)

    def worker(folder, stop):
        assert folder.parent == tmp_path
        stop.wait(2)
        return {"success": True}

    assert jobs.run_job("satellite", worker, hardware=False)["success"]
    assert not jobs.run_job("satellite", worker, hardware=False)["success"]
    jobs.job_status("satellite", cancel=True)
    for _ in range(100):
        if jobs.job_status("satellite")["state"] == "cancelled":
            break
        time.sleep(0.01)
    assert jobs.job_status("satellite")["state"] == "cancelled"
    with hardware_lock:
        assert not jobs.run_job("satellite", worker)["success"]


@pytest.mark.asyncio
async def test_schema():
    from fastmcp import Client

    from sdr_mcp.server import mcp

    async with Client(mcp) as client:
        names = {t.name for t in await client.list_tools()}
        assert {"sdr_satellite", "sdr_sstv"} <= names
        for name in ("sdr_satellite", "sdr_sstv"):
            assert (await client.call_tool(name, {"operation": "status"})).data["state"] == "idle"
        for kw in [
            {"latitude": 95, "longitude": 1},
            {"latitude": 0, "longitude": 1, "satellite": "ISS", "operation": "capture"},
            {"operation": "decode", "recording": "../pass.cu8"},
        ]:
            result = await client.call_tool("sdr_satellite", kw)
            assert not result.data["success"]
