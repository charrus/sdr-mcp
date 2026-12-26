import asyncio
import sys
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sdr_mcp.capture import SDRCapture
from sdr_mcp.handlers import state
from sdr_mcp.tools.device import sdr_device


@pytest.fixture
def radio(monkeypatch):
    driver = Mock()
    driver.get_device_serial_addresses.return_value = ["RADIO-B", "RADIO-A"]
    monkeypatch.setitem(sys.modules, "rtlsdr", SimpleNamespace(RtlSdr=driver))
    capture = SDRCapture()
    monkeypatch.setattr(state, "_sdr_capture", capture)
    return capture, driver


def test_select_second_radio(radio):
    capture, driver = radio
    result = asyncio.run(sdr_device("initialize", device_index=1))
    assert result["success"]
    driver.assert_called_once_with(device_index=1)
    assert result["device_info"]["device_index"] == capture.device_index == 1


def test_failed_switch_does_not_relabel_old_handle(radio):
    capture, driver = radio
    old = capture.sdr = Mock()
    driver.side_effect = OSError("busy")
    assert not asyncio.run(sdr_device("initialize", device_index=1))["success"]
    old.close.assert_called_once()
    assert not capture.get_info()["available"]
    driver.assert_called_once_with(device_index=1)


def test_reopen_default_releases_old_handle(radio):
    capture, driver = radio
    old = capture.sdr = Mock()
    assert asyncio.run(sdr_device("initialize"))["success"]
    old.close.assert_called_once()
    driver.assert_called_once_with(device_index=0)


def test_invalid_index_preserves_open_device(radio):
    capture, driver = radio
    old = capture.sdr = Mock()
    assert not asyncio.run(sdr_device("initialize", device_index=-1))["success"]
    driver.assert_not_called()
    assert capture.sdr is old and capture.device_index == 0


def test_serial_follows_reordered_usb(radio):
    capture, driver = radio
    for index, serials in enumerate((["RADIO-A", "RADIO-B"], ["RADIO-B", "RADIO-A"])):
        driver.get_device_serial_addresses.return_value = serials
        result = asyncio.run(sdr_device("initialize", serial_number="RADIO-A"))
        assert result["success"]
        driver.assert_called_with(serial_number="RADIO-A")
        assert capture.get_info()["device_index"] == index
        assert result["device_info"]["serial_number"] == "RADIO-A"


@pytest.mark.parametrize("serials", [["RADIO-B"], ["RADIO-A", "RADIO-A"], ["0RADIO-A"]])
def test_no_serial_fallback(radio, serials):
    capture, driver = radio
    old = capture.sdr = Mock()
    driver.get_device_serial_addresses.return_value = serials
    assert not asyncio.run(sdr_device("initialize", serial_number="RADIO-A"))["success"]
    driver.assert_not_called()
    old.close.assert_not_called()


def test_default_serial_and_explicit_index(radio, monkeypatch):
    _, driver = radio
    monkeypatch.setenv("SDR_MCP_SERIAL", "RADIO-A")
    state.reset_sdr_capture()
    assert asyncio.run(sdr_device("initialize"))["success"]
    driver.assert_called_with(serial_number="RADIO-A")
    assert asyncio.run(sdr_device("initialize", device_index=0))["success"]
    driver.assert_called_with(device_index=0)


def test_missing_default_never_selects_other_radio_or_mock(radio, monkeypatch):
    _, driver = radio
    monkeypatch.setenv("SDR_MCP_SERIAL", "RADIO-A")
    monkeypatch.setattr(state, "_mock_mode", None)
    for serials in (["RADIO-B"], []):
        driver.get_device_serial_addresses.return_value = serials
        state.reset_sdr_capture()
        assert not asyncio.run(sdr_device("initialize"))["success"]
        assert not state.should_use_mock()
        driver.assert_not_called()


def test_stream_missing_serial_never_uses_mock(radio, monkeypatch):
    from sdr_mcp.websocket_server import SDRWebSocketServer

    _, driver = radio
    monkeypatch.setenv("SDR_MCP_SERIAL", "RADIO-A")
    monkeypatch.setattr(state, "_mock_mode", None)
    state.reset_sdr_capture()
    driver.get_device_serial_addresses.return_value = ["RADIO-B"]
    driver.side_effect = OSError("busy")
    assert not asyncio.run(SDRWebSocketServer().initialize_sdr())
    driver.assert_not_called()
    assert not state.should_use_mock()


def test_conflicting_selectors(radio):
    _, driver = radio
    assert not asyncio.run(sdr_device("initialize", device_index=0, serial_number="RADIO-A"))["success"]
    driver.assert_not_called()
