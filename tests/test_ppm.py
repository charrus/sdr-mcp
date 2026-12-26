import asyncio
from types import SimpleNamespace

import pytest

from sdr_mcp.capture import SDRCapture
from sdr_mcp.mock_capture import MockSDRCapture
from sdr_mcp.handlers import state
from sdr_mcp.tools.device import sdr_device


@pytest.mark.parametrize('cls', [SDRCapture, MockSDRCapture])
def test_default(monkeypatch, cls):
    monkeypatch.delenv('SDR_MCP_PPM', raising=False)
    assert cls().get_info()['freq_correction'] == 0
    monkeypatch.setenv('SDR_MCP_PPM', '-3')
    assert cls().freq_correction == -3


def test_adjust(monkeypatch):
    cap = SDRCapture()
    cap.sdr = SimpleNamespace(freq_correction=0)
    monkeypatch.setattr(state, '_sdr_capture', cap)
    for value in (-3, -3, 0):
        result = asyncio.run(sdr_device('set_ppm', ppm=value))
        assert result['success']
        assert cap.sdr.freq_correction == cap.get_info()['freq_correction'] == value
    for bad in (None, 201, -201, 0.5, True):
        assert not asyncio.run(sdr_device('set_ppm', ppm=bad))['success']
    assert cap.sdr.freq_correction == 0


def test_dab_ppm(monkeypatch):
    from sdr_mcp.handlers import dab
    from unittest.mock import Mock
    cap = SDRCapture()
    cap.serial_number = 'RADIO-A'
    cap.freq_correction = -4
    monkeypatch.setattr(state, '_sdr_capture', cap)
    monkeypatch.setattr(state, 'should_use_mock', lambda: False)
    monkeypatch.setattr(state, 'default_serial', lambda: 'RADIO-A')
    monkeypatch.setattr(cap, 'resolve_serial', lambda serial: 1)
    monkeypatch.setattr(dab.Path, 'is_file', lambda path: True)
    popen = Mock(side_effect=OSError('test stop'))
    monkeypatch.setattr(dab.subprocess, 'Popen', popen)
    with pytest.raises(OSError, match='test stop'):
        with dab.receiver(SimpleNamespace(channel='12B', gain=43.9)):
            pass
    args = popen.call_args.args[0]
    assert args[args.index('-p') + 1] == '-4'


def test_signed_readback(monkeypatch):
    import sys
    native = SimpleNamespace(rtlsdr_get_freq_correction=lambda handle: -1)
    monkeypatch.setitem(sys.modules, 'rtlsdr.rtlsdr', SimpleNamespace(librtlsdr=native))
    class Driver:
        dev_p = 1
        @property
        def freq_correction(self):
            raise AssertionError('unsafe signed getter')
    cap = SDRCapture()
    cap.sdr = Driver()
    cap.apply_ppm(-1)
    assert cap.freq_correction == -1
