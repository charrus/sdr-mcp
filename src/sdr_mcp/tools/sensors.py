"""On-demand sensor checks using the MCP receiver, never rtl_433 device discovery."""

import asyncio
import json
import subprocess
from pathlib import Path
from typing import Literal

import numpy as np
from fastmcp import FastMCP

from ..handlers import state
from ..hardware import exclusive

RTL = Path.home() / ".local/share/rtl433/usr/bin/rtl_433"
RATE = 1024000
BANDS = {"868": 868300000, "433": 433920000}
PROTOCOLS = {
    18: "Fine Offset WH2/WH5",
    32: "WH1080/3080",
    52: "Bresser 3CH",
    78: "Fine Offset WH25/32/65B",
    119: "Bresser 5-in-1",
    142: "Ecowitt WH51",
    155: "WH1080/3080 FSK",
    172: "Bresser 6-in-1",
    173: "Bresser 7-in-1",
    213: "WS80",
    244: "WS90",
}
FIELDS = set(
    "temperature_C humidity battery_ok moisture rain_mm wind_avg_m_s wind_max_m_s wind_dir_deg pressure_hPa uv light_lux".split()
)


def select(data, sensor_id):
    readings = []
    for line in data.splitlines():
        row = json.loads(line)
        if row.get("id") == sensor_id:
            values = {k: v for k, v in row.items() if k in FIELDS}
            if values:
                readings.append(values)
    return readings[-20:]


def sample(radio, hz, seconds):
    rate, center = radio.sample_rate, radio.center_freq
    try:
        radio.sample_rate = RATE
        radio.center_freq = hz
        radio.read_bytes(262144)
        return b"".join(bytes(radio.read_bytes(204800)) for _ in range(seconds * 10))
    finally:
        radio.sample_rate = rate
        radio.center_freq = center
        radio.read_bytes(262144)


def analyse(raw, hz, protocol, sensor_id):
    result = dict(success=True, frequency_hz=hz, samples=len(raw) // 2)
    if protocol is None:
        x = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 2048).astype(np.float32) - 127.5
        power = np.mean(x * x, axis=1)
        result["peak_over_median_db"] = round(float(10 * np.log10(power.max() / np.median(power))), 1)
        result["ms_above_6db"] = int((power > np.median(power) * 10**0.6).sum())
    else:
        proc = subprocess.run(
            [
                str(RTL),
                "-c",
                "/dev/null",
                "-R",
                str(protocol),
                "-s",
                str(RATE),
                "-f",
                str(hz),
                "-F",
                "json",
                "-r",
                "cu8:-",
            ],
            input=raw,
            capture_output=True,
            timeout=10,
            check=True,
        )
        result["readings"] = select(proc.stdout, sensor_id)
    return result


@exclusive()
async def measure(hz, seconds, protocol, sensor_id):
    cap = state.get_sdr_capture()
    serial = state.default_serial()
    if state.should_use_mock() or not serial or cap.serial_number != serial:
        return dict(success=False, message="Select the real receiver configured by SDR_MCP_SERIAL")
    opened = cap.sdr is None
    if opened and not await cap.initialize():
        return dict(success=False, message="Receiver unavailable")
    try:
        raw = await asyncio.to_thread(sample, cap.sdr, hz, seconds)
        return await asyncio.to_thread(analyse, raw, hz, protocol, sensor_id)
    finally:
        if opened:
            await cap.close()


async def sdr_sensors(
    operation: Literal["status", "activity", "read"],
    band: Literal["868", "433"] = "868",
    seconds: int = 5,
    protocol: int | None = None,
    sensor_id: int | None = None,
) -> dict:
    """Check 868.3 or 433.92 MHz. Activity measures 1 ms power without decoding. Read only your own weather sensor by protocol and numeric ID (1-20 seconds). Status lists protocols. No recording or publication."""
    if operation == "status":
        return dict(success=True, decoder=RTL.is_file(), protocols={str(k): v for k, v in PROTOCOLS.items()})
    if not 1 <= seconds <= 20:
        return dict(success=False, message="Use 1-20 seconds")
    if operation == "read" and (protocol not in PROTOCOLS or sensor_id is None or sensor_id < 0):
        return dict(success=False, message="Supply supported protocol and own sensor ID")
    return await measure(BANDS[band], seconds, protocol if operation == "read" else None, sensor_id)


def register(mcp: FastMCP) -> None:
    mcp.tool()(sdr_sensors)
