"""One receiver lease for an FM survey and its station identifications."""

from datetime import UTC, datetime
from typing import Any

from ..hardware import exclusive
from .device import _scan_frequencies
from .rds import _decode_station_rds
from .state import get_sdr_capture, should_use_mock


@exclusive
async def fm_directory(start: float | None, end: float | None, gain: str, duration: float) -> dict[str, Any]:
    start = 87.5 if start is None else start
    end = 108.0 if end is None else end
    if not (64 <= start < end <= 108 and 2 <= duration <= 10):
        return {"success": False, "message": "Use 64-108 MHz and 2-10 seconds per peak"}
    radio = get_sdr_capture()
    if radio.sdr is None and not await radio.initialize():
        return {"success": False, "message": "Receiver unavailable"}
    freq, previous_gain = radio.center_freq, radio.gain
    rows = []
    result = {
        "success": False,
        "mock_mode": should_use_mock(),
        "stations": rows,
        "started_utc": datetime.now(UTC).isoformat(),
    }
    try:
        if not await radio.set_gain(gain):
            raise ValueError("Could not set scan gain")
        scan = await _scan_frequencies(start, end, 0.1)
        if scan.get("status") != "scan_complete" or not scan.get("scan_results"):
            raise RuntimeError(scan.get("error", "No FM measurements"))
        result.update(scan=scan["scan_parameters"], gain=radio.gain)
        for peak in scan["signal_analysis"]["detected_signals"]:
            mhz = peak["frequency"]
            data = await _decode_station_rds(mhz, duration)
            ps = (data.get("ps") or "").strip()
            name = ps if ps and "?" not in ps and data.get("rds_found") else None
            status = "identified" if name else "partial" if data.get("rds_found") else "no_rds"
            row = {
                "frequency_mhz": mhz,
                "name": name,
                "status": status,
                "power_db": peak["power"],
                "snr_db": peak["snr_db"],
                "strength": peak["strength"],
                "observed_utc": datetime.now(UTC).isoformat(),
            }
            for key in ("pi", "ps", "pty", "groups", "radiotext", "radiotext_complete", "ps_dynamic"):
                row[key] = data.get(key)
            if not data.get("success"):
                row.update(status="error", error=data.get("message"))
            rows.append(row)
        count = sum(bool(r["name"]) for r in rows)
        result.update(
            success=not any(r["status"] == "error" for r in rows),
            identified=count,
            message=f"Identified {count} of {len(rows)} FM peaks by RDS",
        )
    except Exception as exc:
        result.update(success=False, message=str(exc))
    finally:
        restored = await radio.set_frequency(freq)
        gain_ok = await radio.set_gain(previous_gain)
        result["restored"] = restored and gain_ok
        if not result["restored"]:
            result.update(success=False, message="Receiver settings not fully restored")
    return result
