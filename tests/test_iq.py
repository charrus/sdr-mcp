import threading

import numpy as np
import pytest
from PIL import Image


@pytest.mark.parametrize("ext", ["cu8", "c64"])
def test_tone(tmp_path, monkeypatch, ext):
    from sdr_mcp.tools import iq

    monkeypatch.setattr(iq, "ROOTS", {"sdr": tmp_path})
    x = 0.6 * np.exp(2j * np.pi * np.arange(16384) / 8)
    v = x.astype("<c8")
    if ext == "cu8":
        v = (127.5 + 127 * v.view("<f4")).round().astype("u1")
    v.tofile(tmp_path / ("tone." + ext))
    result = iq.process(tmp_path, threading.Event(), "sdr/tone." + ext, 256000, 100000000, "analyze", 0, 0, 0)
    assert result["peaks"][0]["hz"] == 100032000
    assert result["samples"] == 16384
    Image.open(result["waterfall"]).verify()


@pytest.mark.parametrize("mode", ["am", "nfm", "wfm"])
def test_audio(tmp_path, monkeypatch, mode):
    import wave

    from sdr_mcp.tools import iq

    monkeypatch.setattr(iq, "ROOTS", {"sdr": tmp_path})
    t = np.arange(256000) / 256000
    tone = np.sin(2 * np.pi * 1000 * t)
    x = (0.6 + 0.3 * tone if mode == "am" else np.exp(2j * tone)) * np.exp(2j * np.pi * 10000 * t)
    x.astype("<c8").tofile(tmp_path / "a.c64")
    out = iq.process(tmp_path, threading.Event(), "sdr/a.c64", 256000, 0, mode, 0, 0, 10000)
    with wave.open(out["wav"], "rb") as w:
        y = np.frombuffer(w.readframes(w.getnframes()), "<i2")
        assert abs(np.argmax(abs(np.fft.rfft(y))) * w.getframerate() / len(y) - 1000) < 2


def test_meteor(tmp_path, monkeypatch):
    from sdr_mcp.tools import iq, satellite

    monkeypatch.setattr(iq, "ROOTS", {"sdr": tmp_path})
    (tmp_path / "m.cu8").write_bytes(bytes(8192))

    def check(raw, folder, stop, hz):
        assert raw.read_bytes() == bytes(8192)
        return {"success": False, "images": []}

    monkeypatch.setattr(satellite, "decode", check)
    assert not iq.process(tmp_path, threading.Event(), "sdr/m.cu8", 1000000, 137900000, "meteor", 0, 0, 0)["success"]


def test_catalog(tmp_path, monkeypatch):
    from sdr_mcp.tools import iq

    monkeypatch.setattr(iq, "ROOTS", {"sdr": tmp_path})
    (tmp_path / "a.c64").write_bytes(bytes(32768))
    (tmp_path / "a.json").write_text('{"sample_rate_hz":256000,"center_frequency_hz":97000000}')
    (tmp_path / "b.c64").symlink_to(tmp_path / "a.c64")
    items = iq.sdr_iq("list")["recordings"]
    assert len(items) == 1 and items[0]["sample_rate_hz"] == 256000
    for name in ["sdr/b.c64", "sdr/../a.c64", "/etc/passwd", "sdr/a.json"]:
        assert not iq.sdr_iq("analyze", name, 256000)["success"]


@pytest.mark.asyncio
async def test_registered():
    from fastmcp import Client

    from sdr_mcp.server import mcp

    async with Client(mcp) as c:
        assert (await c.call_tool("sdr_iq", {"operation": "status"})).data["success"]


def test_sstv_silence(tmp_path, monkeypatch):
    from sdr_mcp.tools import iq

    monkeypatch.setattr(iq, "ROOTS", {"sdr": tmp_path})
    (tmp_path / "a.c64").write_bytes(bytes(32000 * 8))
    assert not iq.process(tmp_path, threading.Event(), "sdr/a.c64", 32000, 0, "sstv", 0, 0, 0)["decoded"]
