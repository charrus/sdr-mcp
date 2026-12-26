import pytest

from sdr_mcp import recording


@pytest.mark.parametrize("value, expected", [(None, 2), ("10", 10), ("0", 2), ("-1", 2), ("abc", 2)])
def test_directory_quota(monkeypatch, value, expected):
    monkeypatch.delenv("SDR_MCP_RECORDING_QUOTA_GIB", raising=False)
    if value is not None:
        monkeypatch.setenv("SDR_MCP_RECORDING_QUOTA_GIB", value)
    assert recording.directory_quota_bytes() == expected * 1024**3
    assert recording.RecordingManager().status()["max_directory_bytes"] == recording.MAX_DIRECTORY_BYTES


@pytest.mark.parametrize("value, expected", [(None, 256), ("1024", 1024), ("0", 256), ("-1", 256), ("abc", 256)])
def test_file_limit(monkeypatch, value, expected):
    monkeypatch.delenv("SDR_MCP_RECORDING_FILE_MIB", raising=False)
    if value is not None:
        monkeypatch.setenv("SDR_MCP_RECORDING_FILE_MIB", value)
    assert recording.file_limit_bytes() == expected * 1024**2
    assert recording.RecordingManager().status()["max_file_bytes"] == recording.MAX_FILE_BYTES
