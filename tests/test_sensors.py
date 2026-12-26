from unittest.mock import Mock

import pytest

from sdr_mcp.tools import sensors


def test_filter():
    data = b'{"id":4,"temperature_C":8}\n{"id":5,"temperature_C":10,"secret":1}'
    assert sensors.select(data, 5) == [{"temperature_C": 10}]


def test_restore_on_failure():
    radio = Mock(sample_rate=2048000, center_freq=227000000, gain="auto")
    radio.read_bytes.side_effect = OSError()
    with pytest.raises(OSError):
        sensors.sample(radio, 868300000, 1)
    assert (radio.sample_rate, radio.center_freq) == (2048000, 227000000)


@pytest.mark.asyncio
async def test_no_untargeted_decode():
    assert not (await sensors.sdr_sensors("read"))["success"]
