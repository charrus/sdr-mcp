import threading
from queue import Queue

import numpy as np
import pytest

from sdr_mcp.capture import SDRCapture
from sdr_mcp.recording import RecordingManager
from tests.test_recording import FakeSamplingSource, finished


@pytest.mark.asyncio
@pytest.mark.parametrize("overrun", [False, True])
async def test_raw_buffer_reuse_and_slow_writer(tmp_path, monkeypatch, overrun):
    radio = SDRCapture()
    radio.sdr = FakeSamplingSource()
    manager = RecordingManager(tmp_path)
    ready = threading.Event()
    writing = threading.Event()
    calls = []
    buffer = bytearray(131072)

    class ObservedQueue(Queue):
        def put_nowait(self, item):
            super().put_nowait(item)
            if item is None:
                ready.set()

    monkeypatch.setattr("sdr_mcp.recording.Queue", ObservedQueue)

    def read(size):
        assert size % 512 == 0
        if calls:
            assert writing.wait(1)
        calls.append(size)
        buffer[:] = bytes([len(calls), 255]) * 65536
        return memoryview(buffer)[:size]

    def slow_write(output, payload):
        writing.set()
        assert ready.wait(1)
        RecordingManager._write_samples(output, payload)

    monkeypatch.setattr(radio.sdr, "read_bytes", read, raising=False)
    monkeypatch.setattr(manager, "_write_samples", slow_write)
    manager.start(radio, 10 if overrun else 1, 250000)
    result = await finished(manager)
    assert result["settings_restored"]
    if overrun:
        assert result["state"] == "error" and "overrun" in result["error"]
        assert len(calls) == 10
    else:
        assert result["state"] == "completed"
        iq = np.fromfile(result["path"], dtype="<c8")
        assert iq.size == 250000
        np.testing.assert_allclose(iq.real, (np.arange(iq.size) // 65536 + 1 - 127.5) / 127.5)
        assert np.all(iq.imag == 1)
