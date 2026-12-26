"""Failure/bounds tests use the real manager and a labelled fake sampling driver."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sdr_mcp.capture import SDRCapture
from tests.test_recording import FakeSamplingSource, finished


def source():
    capture = SDRCapture()
    capture.sdr = FakeSamplingSource()
    return capture


@pytest.mark.asyncio
async def test_read_error_restores_rate_and_finalizes_metadata(tmp_path):
    from sdr_mcp.recording import RecordingManager

    capture = source()
    capture.sdr.fail = True
    manager = RecordingManager(tmp_path)
    assert manager.start(capture, 1, 250000)["success"]
    result = await finished(manager)
    assert result["state"] == "error"
    assert "fake USB" in result["error"]
    assert result["settings_restored"] is True
    assert capture.sdr.sample_rate == 2048000
    assert json.loads(Path(result["metadata_path"]).read_text())["state"] == "error"
    # Lease must be available after errors.
    capture.sdr.fail = False
    assert manager.start(capture, 0.001, 250000)["success"]
    assert (await finished(manager))["state"] == "completed"


@pytest.mark.asyncio
async def test_size_cap_and_private_files(tmp_path, monkeypatch):
    import sdr_mcp.recording as recording

    monkeypatch.setattr(recording, "MAX_FILE_BYTES", 4096, raising=False)
    manager = recording.RecordingManager(tmp_path)
    assert manager.start(source(), 1, 250000)["success"]
    result = await finished(manager)
    assert result["bytes_written"] == 4096
    assert Path(result["path"]).stat().st_size == 4096
    assert result["stop_reason"] == "size_limit"
    for field in ("path", "metadata_path"):
        assert Path(result[field]).stat().st_mode & 0o777 == 0o600


@pytest.mark.asyncio
async def test_disk_space_preflight_does_not_change_rate(tmp_path, monkeypatch):
    import sdr_mcp.recording as recording

    monkeypatch.setattr(recording, "disk_usage", lambda _: SimpleNamespace(free=1), raising=False)
    capture = source()
    manager = recording.RecordingManager(tmp_path)
    manager.start(capture, 1, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert "disk" in result["error"].lower()
    assert capture.sdr.sample_rate == 2048000
    assert not Path(result["path"]).exists()


@pytest.mark.asyncio
async def test_directory_quota(tmp_path, monkeypatch):
    import sdr_mcp.recording as recording

    (tmp_path / "old.c64").write_bytes(b"12345678")
    monkeypatch.setattr(recording, "MAX_DIRECTORY_BYTES", 8, raising=False)
    manager = recording.RecordingManager(tmp_path)
    manager.start(source(), 1, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert "quota" in result["error"].lower()


@pytest.mark.asyncio
async def test_partial_file_write_truncates_to_whole_samples(tmp_path, monkeypatch):
    import sdr_mcp.recording as recording

    capture = source()
    manager = recording.RecordingManager(tmp_path)

    def broken_write(output, payload):
        output.write(payload[:19])
        output.flush()
        raise OSError("fake disk full after partial write")

    monkeypatch.setattr(manager, "_write_samples", broken_write, raising=False)
    manager.start(capture, 1, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert result["bytes_written"] == 16
    assert result["sample_count"] == 2
    assert Path(result["path"]).stat().st_size == 16
    assert result["settings_restored"] is True


@pytest.mark.asyncio
async def test_metadata_failure_and_restore_failure_release_lease(tmp_path, monkeypatch):
    from sdr_mcp.hardware import hardware_lock
    from sdr_mcp.recording import RecordingManager

    manager = RecordingManager(tmp_path)

    def broken_metadata(*_):
        raise OSError("fake metadata failure")

    monkeypatch.setattr(manager, "_write_metadata", broken_metadata, raising=False)
    manager.start(source(), 0.001, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert "metadata" in result["error"]
    assert not hardware_lock.locked()


@pytest.mark.asyncio
async def test_empty_read_fails_instead_of_spinning(tmp_path):
    import numpy as np

    from sdr_mcp.recording import RecordingManager

    capture = source()
    capture.sdr.read_samples = lambda _: np.array([], dtype=complex)
    manager = RecordingManager(tmp_path)
    manager.start(capture, 1, 250000)
    result = await finished(manager)
    assert result["state"] == "error"
    assert "samples" in result["error"].lower()
