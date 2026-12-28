"""Receive-only Meteor LRPT and ISS visibility using local SatDump orbital elements."""

import math
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import Literal

import ephem
import numpy as np
from PIL import Image

from .orbit_jobs import ROOT, job_status, run_job

TLES = Path.home() / ".config/satdump/satdump_tles.txt"
IDS = {"ISS": 25544, "M2-3": 57166, "M2-4": 59051}
RATE = 1000000


def elements(name, now):
    lines = TLES.read_text().splitlines()
    for a, b in pairwise(lines):
        if a.startswith(f"1 {IDS[name]}U") and b.startswith(f"2 {IDS[name]} "):
            body = ephem.readtle(name, a, b)
            if abs(float(ephem.Date(now)) - float(body._epoch)) > 14:
                raise ValueError("TLE stale: refresh SatDump orbital elements")
            return body
    raise ValueError("Update the SatDump TLE database")


def site(lat, lon):
    obs = ephem.Observer()
    obs.lat, obs.lon = str(lat), str(lon)
    obs.pressure = 0
    return obs


def shift(body, obs, when, hz):
    obs.date = when
    body.compute(obs)
    return -hz * body.range_velocity / 299792458


def predict(body, lat, lon, now, hours, minimum, hz):
    obs = site(lat, lon)
    obs.date = now
    end = obs.date + hours / 24
    passes = []
    for _ in range(64):
        rise, _, peak, alt, setting, _ = obs.next_pass(body)
        if rise > end:
            break
        if math.degrees(alt) >= minimum:
            times = [v.datetime().replace(tzinfo=UTC).isoformat(timespec="seconds") for v in (rise, peak, setting)]
            passes.append(
                dict(
                    rise=times[0],
                    peak=times[1],
                    set=times[2],
                    max_deg=round(math.degrees(alt), 1),
                    rise_shift_hz=round(shift(body, obs, rise, hz)),
                    set_shift_hz=round(shift(body, obs, setting, hz)),
                )
            )
        obs.date = setting + ephem.minute
    return passes


def rotate(iq, start, end, phase):
    # Integrate a linearly varying frequency; retain phase between blocks.
    t = np.arange(len(iq)) / RATE
    duration = len(iq) / RATE
    angles = phase + math.tau * t * (start + 0.5 * (end - start) * t / duration)
    return iq * np.exp(-1j * angles), (phase + math.pi * (start + end) * duration) % math.tau


def correct(raw, out, stop, body, obs, start, hz):
    phase = 0
    elapsed = 0
    with raw.open("rb") as inp, out.open("xb") as dest:
        f = shift(body, obs, start, hz)
        while not stop.is_set() and (data := inp.read(2 * RATE)):
            iq = (np.frombuffer(data, dtype="u1").astype("f4") - 127.5).view("c8")
            elapsed += len(iq) / RATE
            nxt = shift(body, obs, start + timedelta(seconds=elapsed), hz)
            output, phase = rotate(iq, f, nxt, phase)
            np.rint(output.view("f8") + 127.5).clip(0, 255).astype("u1").tofile(dest)
            f = nxt


def invoke(args, folder, stop, timeout):
    deadline = time.monotonic() + timeout
    with subprocess.Popen(
        args, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    ) as proc:
        try:
            while proc.poll() is None:
                if stop.wait(0.2):
                    return -1
                if time.monotonic() > deadline:
                    raise TimeoutError("Decoder or receiver timed out")
            return proc.returncode
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    proc.kill()


def decode(raw, folder, stop, hz):
    codes = {}
    images = []
    for suffix in ("", "_80k"):
        if stop.is_set():
            break
        output = folder / ("80k" if suffix else "72k")
        pipeline = "meteor_m2-x_lrpt" + suffix
        codes[pipeline] = invoke(
            [
                "satdump",
                pipeline,
                "baseband",
                str(raw),
                str(output),
                "--samplerate",
                str(RATE),
                "--baseband_format",
                "u8",
                "--frequency",
                str(hz),
            ],
            folder,
            stop,
            600,
        )
        for path in output.rglob("*.png"):
            try:
                with Image.open(path) as im:
                    if im.width < 128 or im.height < 16:
                        continue
                    im.verify()
                images.append(str(path))
            except (OSError, SyntaxError):
                continue
        if images:
            break
    return dict(
        success=bool(images),
        images=images[:50],
        decoder_exit=codes,
        message="Images produced" if images else "No verified images; check reception and decoder exit codes",
    )


def record(folder, stop, hz, gain, seconds, body, obs):
    raw = folder / "pass.cu8"
    corrected = folder / "corrected.cu8"
    start = datetime.now(UTC)
    try:
        rc = invoke(
            [
                "rtl_sdr",
                "-d",
                os.environ["SDR_MCP_SERIAL"],
                "-f",
                str(hz),
                "-s",
                str(RATE),
                "-g",
                str(gain),
                "-n",
                str(seconds * RATE),
                str(raw),
            ],
            folder,
            stop,
            seconds + 15,
        )
        if rc or not raw.exists() or raw.stat().st_size != seconds * 2 * RATE:
            raise RuntimeError(f"Incomplete RTL capture (exit {rc})")
        correct(raw, corrected, stop, body, obs, start, hz)
        raw.unlink()
        return dict(
            start=start.isoformat(), seconds=seconds, doppler_corrected=True, **decode(corrected, folder, stop, hz)
        )
    finally:
        raw.unlink(missing_ok=True)
        corrected.unlink(missing_ok=True)


def sdr_satellite(
    operation: Literal["passes", "capture", "schedule", "decode", "status", "stop"] = "passes",
    satellite: Literal["ISS", "M2-3", "M2-4"] = "M2-4",
    latitude: float | None = None,
    longitude: float | None = None,
    hours: int = 24,
    min_elevation: float = 10,
    frequency_hz: Literal[137100000, 137900000, 137912500] = 137900000,
    gain_db: float = 40.2,
    seconds: int = 300,
    recording: str = "",
) -> dict:
    """Predict UTC passes with decimal degrees, or explicitly capture Meteor LRPT now / schedule the next qualifying pass (in memory until restart). Local SatDump TLEs; verify transmitter frequency. ISS visibility only, not an SSTV transmission forecast. Decode a local 1 MS/s unsigned IQ .cu8 basename in ~/.local/share/sdr-mcp-images without Doppler correction. Poll status for image paths; stop cancels. Live raw IQ is temporary."""
    kind = "satellite"
    if operation in ("status", "stop"):
        return dict(
            job_status(kind, operation == "stop"),
            satdump=bool(shutil.which("satdump")),
            rtl_sdr=bool(shutil.which("rtl_sdr")),
            tle_available=TLES.is_file(),
        )
    try:
        hz = 145800000 if satellite == "ISS" else frequency_hz
        if operation != "passes" and (satellite == "ISS" or not shutil.which("satdump")):
            raise ValueError("Meteor LRPT requires SatDump; for ISS use sdr_sstv")
        if operation == "decode":
            raw = ROOT / recording
            if (
                Path(recording).name != recording
                or not recording.endswith(".cu8")
                or ROOT.is_symlink()
                or raw.is_symlink()
                or not raw.is_file()
                or not 0 < raw.stat().st_size <= 2**31
                or raw.stat().st_size % 2
            ):
                raise ValueError("Expected local 1 MS/s .cu8 file up to 2 GiB")
            return run_job(kind, lambda folder, stop: decode(raw, folder, stop, hz), hardware=False)
        if latitude is None or longitude is None or not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
            raise ValueError("Provide latitude and longitude in degrees")
        if not 1 <= hours <= 72 or not 0 <= min_elevation <= 90:
            raise ValueError("Use 1-72 hours and 0-90 degrees")
        now = datetime.now(UTC)
        body = elements(satellite, now)
        delay = 0
        start = now
        if operation in ("passes", "schedule"):
            passes = predict(body, latitude, longitude, now, hours, min_elevation, hz)
            if operation == "passes":
                return dict(
                    success=True,
                    satellite=satellite,
                    frequency_hz=hz,
                    epoch_utc=body._epoch.datetime().isoformat() + "Z",
                    passes=passes,
                )
            if not passes:
                raise ValueError("No qualifying pass in window")
            start = max(now, datetime.fromisoformat(passes[0]["rise"]) - timedelta(seconds=5))
            delay = (start - now).total_seconds()
            seconds = min(1060, math.ceil((datetime.fromisoformat(passes[0]["set"]) - start).total_seconds()) + 5)
        if (
            operation not in ("schedule", "capture")
            or not 2 <= seconds <= 1060
            or not 0 < gain_db <= 49.6
            or not shutil.which("rtl_sdr")
        ):
            raise ValueError("Requires rtl_sdr, 2-1060 seconds and gain >0 to 49.6 dB")
        result = run_job(
            kind,
            lambda folder, stop: record(folder, stop, hz, gain_db, seconds, body, site(latitude, longitude)),
            delay,
        )
        return dict(result, start_utc=start.isoformat(), seconds=seconds, satellite=satellite, frequency_hz=hz)
    except (ValueError, OSError, RuntimeError) as exc:
        return dict(success=False, message=str(exc))


def register(mcp):
    mcp.tool()(sdr_satellite)
