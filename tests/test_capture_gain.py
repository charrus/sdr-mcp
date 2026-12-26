"""Regression coverage for gain conversion at the RTL-SDR boundary."""

import pytest

from sdr_mcp.capture import SDRCapture


class GainDriver:
    """Hardware-free driver enforcing pyrtlsdr's gain contract."""

    def __init__(self):
        self._gain = "auto"

    @property
    def gain(self):
        return self._gain

    @gain.setter
    def gain(self, value):
        if value != "auto":
            # Like pyrtlsdr, numeric strings must not reach this arithmetic.
            abs(10 * value - 400)
        self._gain = value


@pytest.mark.asyncio
@pytest.mark.parametrize("requested", ["40", "40.2", 40, 40.2])
async def test_numeric_gain_reaches_driver_as_number(requested):
    capture = SDRCapture()
    capture.sdr = GainDriver()

    assert await capture.set_gain(requested)
    assert capture.sdr.gain == float(requested)
    assert capture.gain == float(requested)


@pytest.mark.asyncio
async def test_auto_gain_remains_supported():
    capture = SDRCapture()
    capture.sdr = GainDriver()

    assert await capture.set_gain("auto")
    assert capture.sdr.gain == "auto"
    assert capture.gain == "auto"


@pytest.mark.asyncio
async def test_invalid_gain_does_not_change_driver_or_cached_gain():
    capture = SDRCapture()
    capture.sdr = GainDriver()

    assert not await capture.set_gain("invalid")
    assert capture.sdr.gain == "auto"
    assert capture.gain == "auto"
