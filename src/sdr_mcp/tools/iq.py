"""Read-only analysis of local interleaved complex baseband recordings."""

import json
import os
import stat
import wave
from pathlib import Path
from typing import Literal

import numpy as np
from PIL import Image, ImageDraw
from scipy import signal

from . import orbit_jobs, satellite, sstv

ROOTS = {
    "sdr": Path.home() / "rf-captures/sdr",
    "aether": Path.home() / "AetherLink/recordings",
    "images": Path.home() / ".local/share/sdr-mcp-images",
}
WIDTH = {".cu8": 2, ".c64": 8, ".cf32": 8}
N = 2048


def source(name):
    root, *parts = name.split("/")
    if root not in ROOTS or not 1 <= len(parts) <= 2 or any(x in ("", ".", "..") for x in parts):
        raise ValueError("Use an ID returned by list")
    fd = os.open(ROOTS[root], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if len(parts) == 2:
            sub = os.open(parts[0], os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = sub
        raw = os.open(parts[-1], os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=fd)
    finally:
        os.close(fd)
    if not stat.S_ISREG(os.fstat(raw).st_mode):
        os.close(raw)
        raise ValueError("Not a regular file")
    return os.fdopen(raw, "rb")


def read(src, width, count):
    data = src.read(count * width)
    if len(data) != count * width:
        raise ValueError("Short read")
    if width == 2:
        return ((np.frombuffer(data, "u1").astype("f4") - 127.5) / 127.5).view("c8")
    x = np.frombuffer(data, "<c8")
    if not np.isfinite(x).all() or abs(x).max() > 1e6:
        raise ValueError("Invalid float IQ")
    return x


def analyze(src, width, start, count, rate, center, folder, stop):
    blocks = count // N
    rows = min(512, blocks)
    size = min(8, blocks // rows) * N
    win = np.hanning(N)
    spectra = []
    clipped = 0
    for i in np.linspace(start, start + count - size, rows, dtype=np.int64):
        if stop.is_set():
            raise InterruptedError("Cancelled")
        src.seek(int(i) * width)
        x = read(src, width, size)
        clipped += int(np.count_nonzero((abs(x.real) >= 1) | (abs(x.imag) >= 1)))
        p = abs(np.fft.fft(x.reshape(-1, N) * win) / win.sum()) ** 2
        spectra.append(np.fft.fftshift(p.mean(axis=0)))
    db = 10 * np.log10(np.maximum(spectra, 1e-16))
    avg = 10 * np.log10(np.maximum(np.mean(spectra, axis=0), 1e-16))
    floor = float(np.median(avg))
    idx = signal.find_peaks(avg, height=floor + 8, distance=6)[0]
    peaks = [
        dict(hz=center + (int(k) - N // 2) * rate / N, dbfs=round(float(avg[k]), 2))
        for k in sorted(idx, key=avg.__getitem__, reverse=True)[:10]
    ]
    span = max(14, float(np.percentile(db, 99.95)) - floor + 7)
    pixels = np.clip((db - floor + 6) * 255 / span, 0, 255).astype("u1")
    image = Image.new("RGB", (1160, 570), "#101923")
    image.paste(Image.fromarray(pixels).resize((1024, 512)), (64, 24))
    draw = ImageDraw.Draw(image)
    for j in range(5):
        draw.text((62, 24 + j * 128), f"{(start + count * j / 4) / rate:.2f}s", anchor="rm")
        draw.text((64 + j * 256, 545), f"{(center + rate * (j / 4 - 0.5)) / 1e6:.5f} MHz", anchor="mt")
    draw.text((64, 4), f"IQ waterfall | time down | black {floor - 6:.1f} to white {floor - 6 + span:.1f} dBFS/bin")
    path = folder / "waterfall.png"
    image.save(path)
    return dict(
        success=True,
        samples=count,
        examined=rows * size,
        bin_hz=rate / N,
        median_dbfs=round(floor, 2),
        rail_fraction=clipped / (rows * size),
        peaks=peaks,
        waterfall=str(path),
    )


def process(folder, stop, name, rate, center, mode, start_s, seconds, offset):
    width = WIDTH.get(Path(name).suffix.lower())
    if (
        not width
        or not 24000 <= rate <= 10000000
        or not 0 <= center <= 10000000000
        or not 0 <= start_s <= 86400
        or not 0 <= seconds <= 86400
    ):
        raise ValueError("Invalid IQ parameters")
    with source(name) as src:
        before = os.fstat(src.fileno())
        start = int(start_s * rate)
        count = before.st_size // width - start
        if seconds:
            count = min(count, int(rate * seconds))
        if before.st_size % width or count < N or count * width > 2**31:
            raise ValueError("Select a complete IQ segment of 2048 samples to 2 GiB")
        result = analyze(src, width, start, count, rate, center, folder, stop)
        if mode != "analyze":
            src.seek(start * width)
            result.update(decode(src, width, count, rate, center, offset, mode, folder, stop))
        if before.st_mtime_ns != os.fstat(src.fileno()).st_mtime_ns:
            raise ValueError("Recording changed during processing")
        return dict(
            result, recording=name, sample_rate_hz=rate, center_hz=center, start_s=start / rate, duration_s=count / rate
        )


def decode(src, width, count, rate, center, offset, mode, folder, stop):
    if mode == "meteor":
        if width != 2 or rate != satellite.RATE or offset or not 137000000 <= center <= 138000000:
            raise ValueError("Meteor requires centred CU8, 1 MS/s, 137-138 MHz")
        raw = folder / "input.cu8"
        try:
            with raw.open("xb") as out:
                for i in range(0, count, 524288):
                    if stop.is_set():
                        raise InterruptedError("Cancelled")
                    n = min(count - i, 524288) * 2
                    b = src.read(n)
                    if len(b) != n:
                        raise ValueError("Short IQ read")
                    out.write(b)
            return satellite.decode(raw, folder, stop, center)
        finally:
            raw.unlink(missing_ok=True)
    wide = mode == "wfm"
    cutoff = 95000 if wide else 8000
    if abs(offset) + cutoff >= rate / 2 or count > 600 * rate:
        raise ValueError("Keep channel within capture and audio within 600 seconds")
    step = max(1, rate // (256000 if wide else 32000))
    fs = rate / step
    ch = signal.butter(8, cutoff, fs=rate, output="sos")
    audio = signal.butter(5, [40, 15000 if wide else 4500], fs=fs, btype="bandpass", output="sos")
    z = np.zeros((len(ch), 2), complex)
    za = np.zeros((len(audio), 2))
    prev = 0j
    dest = 48000 if wide else 12000
    path = folder / "audio.wav"
    written = 0
    last_pos = last_y = 0
    with wave.open(str(path), "wb") as out:
        out.setparams((1, 2, dest, 0, "NONE", ""))
        for i in range(0, count, 262144):
            if stop.is_set():
                raise InterruptedError("Cancelled")
            x = read(src, width, min(count - i, 262144))
            if offset:
                x = x * np.exp((-2j * np.pi * offset / rate) * np.arange(i, i + len(x)))
            x, z = signal.sosfilt(ch, x, zi=z)
            x = x[(-i) % step :: step]
            if not len(x):
                continue
            y = (
                abs(x)
                if mode == "am"
                else np.angle(x * np.conj(np.r_[prev, x[:-1]])) * fs / (2 * np.pi * (75000 if wide else 5000))
            )
            prev = x[-1]
            y, za = signal.sosfilt(audio, y, zi=za)
            times = np.arange(written, int(np.ceil((i + len(x) * step + (-i) % step) * dest / rate))) * (rate / dest)
            pos = i + (-i) % step + np.arange(len(y)) * step
            times = times[times <= pos[-1]]
            if written:
                pos = np.r_[last_pos, pos]
                y = np.r_[last_y, y]

            last_pos, last_y = pos[-1], y[-1]
            samples = np.interp(times, pos, y)
            out.writeframesraw(np.clip(samples * 20000, -32768, 32767).astype("<i2").tobytes())
            written += len(times)
    result = dict(wav=str(path), audio_rate_hz=dest, audio_samples=written)
    if mode == "sstv":
        png = folder / "pd120.png"
        ok = sstv.decode_pd120(path, png, stop)
        result.update(
            success=ok,
            decoded=ok,
            image=str(png) if ok else None,
            message="PD120 decoded" if ok else "No complete PD120 frame",
        )
    return result


def describe(name):
    width = WIDTH.get(Path(name).suffix.lower())
    if not width:
        raise ValueError("Use .c64, .cf32 or .cu8")
    with source(name) as src:
        length = os.fstat(src.fileno()).st_size
    if length % width or length < N * width:
        raise ValueError("Incomplete IQ pairs or short file")
    rate = center = 0
    try:
        if name.endswith("/pass.cu8"):
            with source(str(Path(name).with_name("capture.txt"))) as meta:
                fields = dict(x.split("=", 1) for x in meta.read(4096).decode().split() if "=" in x)
            rate, center = int(fields["sample_rate"]), int(fields["hz"])
        else:
            with source(str(Path(name).with_suffix(".json"))) as meta:
                data = json.loads(meta.read(65536))
            rate, center = int(data["sample_rate_hz"]), int(data["center_frequency_hz"])
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError):
        rate = center = 0
    if not (0 <= rate <= 10000000 and 0 <= center <= 10000000000):
        rate = center = 0
    return dict(
        recording=name,
        samples=length // width,
        sample_rate_hz=rate,
        center_hz=center,
        duration_s=length // width / rate if rate else None,
    )


def catalog():
    rows = []
    for label, base in ROOTS.items():
        if not base.is_dir() or base.is_symlink():
            continue
        for path in base.iterdir():
            if path.is_symlink():
                continue
            for p in path.iterdir() if path.is_dir() else [path]:
                if p.suffix.lower() not in WIDTH or p.is_symlink():
                    continue
                try:
                    rows.append(describe(label + "/" + str(p.relative_to(base))))
                except (ValueError, OSError):
                    continue
                if len(rows) >= 200:
                    return dict(success=True, recordings=rows, limit_reached=True)
    return dict(success=True, recordings=rows, limit_reached=False)


def sdr_iq(
    operation: Literal["list", "analyze", "am", "nfm", "wfm", "meteor", "sstv", "status", "cancel"],
    recording: str = "",
    sample_rate_hz: int = 0,
    center_hz: int = 0,
    start_s: float = 0,
    seconds: float = 0,
    offset_hz: int = 0,
) -> dict:
    """Offline only. List CU8 or complex float recordings, then use recording ID.
    Zero rate/center use metadata. Zero seconds means remainder. Offset is channel minus centre.
    Analyze samples spaced windows for peaks and waterfall. AM/NFM/WFM export mono WAV;
    SSTV tries PD120 and Meteor tries centred 1 MS/s CU8 LRPT. Poll status for output paths.
    """
    if operation in ("status", "cancel"):
        return orbit_jobs.job_status("iq", operation == "cancel")
    try:
        if operation == "list":
            return catalog()
        info = describe(recording)
        rate = sample_rate_hz or info["sample_rate_hz"]
        center = center_hz or info["center_hz"]
        if not 24000 <= rate <= 10000000:
            raise ValueError("Provide sample_rate_hz (24000 to 10000000)")
        if not 0 <= start_s <= 86400 or not 0 <= seconds <= 86400 or not 0 <= center <= 10000000000:
            raise ValueError("Invalid range")
        if operation in ("analyze", "meteor") and offset_hz:
            raise ValueError("Offset applies only to audio and SSTV")
        return orbit_jobs.run_job(
            "iq",
            lambda folder, stop: process(folder, stop, recording, rate, center, operation, start_s, seconds, offset_hz),
            hardware=False,
        )
    except (ValueError, OSError) as exc:
        return dict(success=False, message=str(exc))


def register(mcp):
    mcp.tool()(sdr_iq)
