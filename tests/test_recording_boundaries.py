"""Additional lifecycle boundaries, all hardware-free with explicit fake sources."""

from pathlib import Path
from types import SimpleNamespace

import pytest

from sdr_mcp.capture import SDRCapture
from tests.test_recording import FakeSamplingSource, finished


@pytest.mark.asyncio
async def test_restore_failure_is_explicit_and_releases_ownership(tmp_path):
    from sdr_mcp.hardware import hardware_lock
    from sdr_mcp.recording import RecordingManager

    class RestoreFailureSource(FakeSamplingSource):
        @property
        def sample_rate(self):
            return self._rate

        @sample_rate.setter
        def sample_rate(self, value):
            if value == 2048000 and getattr(self, "fail_restore", False):
                raise OSError("fake restoration failure")
            self._rate = value

        def read_samples(self, count):
            self.fail_restore = True
            return super().read_samples(count)

    capture = SDRCapture()
    capture.sdr = RestoreFailureSource()
    manager = RecordingManager(tmp_path)
    manager.start(capture, 0.01, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert result["settings_restored"] is False
    assert "restoration failure" in result["error"]
    assert result["stop_reason"] == "error"
    assert not hardware_lock.locked()


@pytest.mark.asyncio
async def test_falling_disk_space_stops_before_next_read(tmp_path, monkeypatch):
    import sdr_mcp.recording as recording

    checks = []

    def space(_):
        checks.append(True)
        return SimpleNamespace(free=10**10 if len(checks) == 1 else 1)

    monkeypatch.setattr(recording, "disk_usage", space)
    capture = SDRCapture()
    capture.sdr = FakeSamplingSource()
    manager = recording.RecordingManager(tmp_path)
    manager.start(capture, 1, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert result["bytes_written"] == 0
    assert not capture.sdr.read_started.is_set()
    assert result["settings_restored"] is True


@pytest.mark.asyncio
async def test_symlink_output_is_rejected(tmp_path):
    from sdr_mcp.recording import RecordingManager

    target = tmp_path / "outside"
    target.mkdir()
    link = tmp_path / "link"
    link.symlink_to(target, target_is_directory=True)
    capture = SDRCapture()
    capture.sdr = FakeSamplingSource()
    manager = RecordingManager(link)
    manager.start(capture, 1, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert not Path(result["path"]).exists()
    assert capture.sdr.sample_rate == 2048000
    assert not list(target.iterdir()), "symlink rejection must not write metadata outside the allowed directory"


def test_thread_start_failure_releases_ownership(tmp_path, monkeypatch):
    from sdr_mcp.hardware import hardware_lock
    from sdr_mcp.recording import RecordingManager

    def fail_start(_):
        raise RuntimeError("fake thread startup failure")

    monkeypatch.setattr("sdr_mcp.recording.threading.Thread.start", fail_start)
    capture = SDRCapture()
    capture.sdr = FakeSamplingSource()
    result = RecordingManager(tmp_path).start(capture, 1, 250000)
    assert not result["success"]
    assert result["state"] == "error"
    assert not hardware_lock.locked()


@pytest.mark.asyncio
async def test_driver_ignoring_requested_rate_is_not_recorded(tmp_path):
    from sdr_mcp.recording import RecordingManager

    class IgnoredRateSource(FakeSamplingSource):
        @property
        def sample_rate(self):
            return self._rate

        @sample_rate.setter
        def sample_rate(self, value):
            self._rate = 1024000 if value == 250000 else value

    capture = SDRCapture()
    capture.sdr = IgnoredRateSource()
    manager = RecordingManager(tmp_path)
    manager.start(capture, 0.01, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert result["settings_restored"] is True
    assert not capture.sdr.read_started.is_set()
