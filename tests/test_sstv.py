"""Offline PD120 waveform and receiver lifecycle checks; no tuner access."""

import threading
import wave

import numpy as np
import pytest
from PIL import Image


@pytest.mark.parametrize("rate,vis_stop", [(12000, False), (24000, True)])
def test_decode_pd120(tmp_path, rate, vis_stop):
    from sdr_mcp.tools import sstv

    # Continuous-phase PD120, two different luma rows, Cr then Cb.
    wav = tmp_path / "bars.wav"
    rng = np.random.default_rng(17)
    with wave.open(str(wav), "wb") as out:
        out.setparams((1, 2, rate, 0, "NONE", ""))
        out.writeframes(bytes(3142))
        if vis_stop:
            # The VIS stop tone runs directly into the first sync pulse.
            tone = 15000 * np.sin(np.arange(round(0.030 * rate)) * 2 * np.pi * 1200 / rate)
            out.writeframes(tone.astype("<i2").tobytes())
        for line in range(248):
            t = np.arange(round(line * 0.50848 * rate), round((line + 1) * 0.50848 * rate)) / rate - line * 0.50848
            values = [1200, 1500, 1700, 2100, 1900, 1700, 1900]
            hz = np.select([t < end for end in (0.020, 0.02208, 0.08288, 0.14368, 0.26528, 0.38688, 0.50848)], values)
            pcm = 15000 * np.sin(np.cumsum(hz) * 2 * np.pi / rate) + rng.normal(0, 250, len(t))
            out.writeframes(pcm.astype("<i2").tobytes())
    png = tmp_path / "out.png"
    assert sstv.decode_pd120(wav, png, threading.Event())
    with Image.open(png) as image:
        assert image.size == (640, 496)
        rgb = np.asarray(image)
        for y in (0, 240, 494):
            np.testing.assert_allclose(rgb[y, 100], [64, 86, 0], atol=14)
            np.testing.assert_allclose(rgb[y, 510], [191, 213, 78], atol=14)
            np.testing.assert_allclose(rgb[y + 1, 510], [128, 150, 15], atol=14)


def test_offline_job(tmp_path, monkeypatch):
    import time

    from sdr_mcp.tools import orbit_jobs, sstv

    monkeypatch.setattr(orbit_jobs, "ROOT", tmp_path)
    monkeypatch.setattr(orbit_jobs, "_jobs", {})
    monkeypatch.setattr(orbit_jobs, "storage", lambda: None)
    monkeypatch.setattr(orbit_jobs, "check_radio", lambda: pytest.fail("offline opened radio"))
    job = tmp_path / "sstv-test"
    job.mkdir()
    with wave.open(str(job / "quiet.wav"), "wb") as out:
        out.setparams((1, 2, 8000, 0, "NONE", ""))
        out.writeframes(bytes(8000 * 2 * 127))
    (tmp_path / "alias").symlink_to(job)
    for bad in ["../quiet.wav", str(job / "quiet.wav"), "alias/quiet.wav", "a/b/c.wav", "missing.wav"]:
        assert not sstv.sdr_sstv("decode", wav=bad)["success"]
    assert sstv.sdr_sstv("decode", wav="sstv-test/quiet.wav")["success"]
    for _ in range(200):
        result = sstv.sdr_sstv("status")
        if result["state"] != "running":
            break
        time.sleep(0.02)
    assert result["state"] == "complete" and result["decoded"] is False
    assert result["image"] is None


@pytest.mark.parametrize("cancel", [False, True])
def test_live_pipe(tmp_path, monkeypatch, cancel):
    import subprocess
    import sys

    from sdr_mcp.tools import orbit_jobs, sstv

    monkeypatch.setenv("SDR_MCP_SERIAL", "1000")
    monkeypatch.setattr(orbit_jobs, "ROOT", tmp_path)
    folder = tmp_path / "sstv-capture"
    folder.mkdir()
    stop = threading.Event()

    def launch(kind, worker):
        assert kind == "sstv"
        return worker(folder, stop)

    monkeypatch.setattr(orbit_jobs, "run_job", launch)
    procs = []
    real_popen = subprocess.Popen

    def fake(cmd, **kwargs):
        assert cmd[0] == "rtl_fm" and cmd[cmd.index("-d") + 1] == "1000"
        assert cmd[cmd.index("-f") + 1] == "145800000"
        rate = int(cmd[cmd.index("-s") + 1])
        script = f"import sys,time;sys.stdout.buffer.write(bytes({rate}*2*131));time.sleep(10)"
        procs.append(real_popen([sys.executable, "-I", "-c", script], **kwargs))
        if cancel:
            stop.set()
        return procs[-1]

    monkeypatch.setattr(subprocess, "Popen", fake)
    assert not sstv.sdr_sstv("receive", seconds=601)["success"]
    assert not procs
    result = sstv.sdr_sstv("receive", seconds=130)
    assert len(procs) == 1 and procs[0].poll() is not None
    if not cancel:
        assert result["decoded"] is False
        with wave.open(str(tmp_path / result["wav"]), "rb") as audio:
            assert audio.getnframes() == audio.getframerate() * 130
