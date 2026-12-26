import asyncio

from fastmcp import Client

from sdr_mcp.hardware import hardware_lock
from sdr_mcp.server import mcp


def test_dab_tool():
    async def run():
        async with Client(mcp) as client:
            assert "sdr_dab" in [x.name for x in await client.list_tools()]

            async def call(op, **kw):
                return (await client.call_tool("sdr_dab", dict(operation=op, **kw))).data

            assert (await call("status"))["state"] == "idle"
            assert (await call("channels"))["channels_khz"]["12B"] == 225648
            assert not (await call("scan", channel="99X"))["success"]
            with hardware_lock:
                assert (await call("start", station="BBC World Service"))["status"] == "busy"
                assert (await call("stop"))["success"]
                assert hardware_lock.locked()

    asyncio.run(run())


def test_stream_lease(monkeypatch):
    from contextlib import contextmanager

    from sdr_mcp.handlers import dab

    @contextmanager
    def fake_receiver(job):
        assert hardware_lock.locked()
        yield
        assert hardware_lock.locked()

    monkeypatch.setattr(dab, "receiver", fake_receiver, raising=False)
    monkeypatch.setattr(
        dab, "snapshot", lambda: dict(snr_db=14, services={"0xc238": "BBC WorldService"}), raising=False
    )
    monkeypatch.setattr(dab, "HOST", "127.0.0.1", raising=False)

    async def run():
        async def call(op, station=""):
            return await dab.control(op, "12B", station, 49.6)

        assert (await call("scan")).get("services") == {"0xc238": "BBC WorldService"}
        assert not hardware_lock.locked()
        assert not (await call("start", "missing"))["success"]
        try:
            result = await call("start", "BBC World Service")
            assert result["success"] and result["url"].endswith(".mp3")
            assert (await call("status"))["service_id"] == "0xc238"
            assert (await call("scan"))["status"] == "busy"
        finally:
            assert (await call("stop"))["success"]
        assert not hardware_lock.locked()

    asyncio.run(run())


def test_fic(monkeypatch):
    import json

    from sdr_mcp.handlers import dab

    mux = dict(demodulator=dict(snr=14, fic=dict(numcrcerrors=3)), ensemble=dict(label=dict(label="BBC")), services=[])
    monkeypatch.setattr(dab, "fetch", lambda path: json.dumps(mux) if path.endswith("json") else "")
    assert dab.snapshot()["fic_errors"] == 3
