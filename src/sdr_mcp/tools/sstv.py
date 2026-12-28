"""Receive ISS narrowband FM or decode a local PD120 SSTV recording."""

import math
import os
import select
import subprocess
import threading
import time
import wave
from pathlib import Path
from typing import BinaryIO, Literal

import numpy as np
from PIL import Image
from scipy import signal
from scipy.ndimage import uniform_filter1d

from . import orbit_jobs

RATE = 12000
PAIR = 0.50848 * RATE
PAIRS = 248


def _frequencies(path, stop):
    """Band-limit audio then differentiate analytic phase in bounded blocks."""
    sos = signal.butter(4, [850, 3100], fs=RATE, btype="bandpass", output="sos")
    with wave.open(str(path) if isinstance(path, Path) else path, "rb") as wav:
        fs, channels = wav.getframerate(), wav.getnchannels()
        if wav.getsampwidth() != 2 or channels not in (1, 2) or not 8000 <= fs <= 48000 or wav.getnframes() > 600 * fs:
            raise ValueError("Expected 16-bit PCM mono/stereo WAV, 8-48 kHz, up to 600 s")
        hz = np.empty(math.ceil(wav.getnframes() * RATE / fs), dtype=np.float32)
        pos = 0
        # Overlap blocks to suppress filter/FFT boundary transients.
        for start in range(0, wav.getnframes(), 5 * fs):
            if stop.is_set():
                return hz[:0]
            pad = fs // 20 if start else 0
            wav.setpos(start - pad)
            raw = wav.readframes(5 * fs + pad + fs // 20)
            audio = np.frombuffer(raw, "<i2").reshape(-1, channels).mean(axis=1)
            if not audio.size:
                break
            audio = signal.resample_poly(audio, RATE, fs)
            if len(audio) < 32:
                break
            z = signal.hilbert(signal.sosfiltfilt(sos, audio))
            freq = np.angle(z[1:] * z[:-1].conj()) * (RATE / (2 * np.pi))
            offset = round(pad * RATE / fs)
            chunk = freq[offset : offset + min(5 * RATE, len(hz) - pos)]
            hz[pos : pos + len(chunk)] = chunk
            pos += len(chunk)
        return hz[:pos]


def _frame(hz):
    """Fit the line clock from 20 ms sync tones; tolerate occasional dropouts."""
    tone = abs(uniform_filter1d(hz, 24) - 1200) < 95
    edges = np.flatnonzero(np.diff(tone, prepend=False, append=False)).reshape(-1, 2)
    lengths = edges[:, 1] - edges[:, 0]
    # A 30 ms VIS stop at 1200 Hz can extend the first pulse to 50 ms.
    normal = (lengths >= 190) & (lengths <= 280)
    extended = (lengths >= 550) & (lengths <= 640)
    starts = np.where(extended, edges[:, 1] - 0.020 * RATE, edges.mean(axis=1) - 0.010 * RATE)[normal | extended]
    if len(starts) < PAIRS * 0.85:
        return None
    indices = np.arange(PAIRS)
    for first in starts:
        if first + PAIRS * PAIR > len(hz) + 0.15 * RATE:
            break
        # Estimate drift from early pulses, then refine over the whole frame.
        clock, origin = PAIR, first
        for count in (24, PAIRS):
            x = indices[:count]
            predicted = origin + clock * x
            right = np.searchsorted(starts, predicted).clip(1, len(starts) - 1)
            actual = np.where(
                abs(starts[right] - predicted) < abs(starts[right - 1] - predicted), starts[right], starts[right - 1]
            )
            good = abs(actual - predicted) < 0.005 * RATE
            if good.sum() < count * 0.85 or (count == PAIRS and not good[-1]):
                break
            clock, origin = np.polyfit(x[good], actual[good], 1)
        else:
            if abs(clock - PAIR) < 0.001 * PAIR and origin + PAIRS * clock <= len(hz) + 24:
                return origin, clock
    return None


def decode_pd120(wav: Path | BinaryIO, png: Path, stop: threading.Event) -> bool:
    """Decode the first complete 640x496 frame, without requiring a VIS leader."""
    hz = _frequencies(wav, stop)
    if len(hz) < (PAIRS - 1) * PAIR or stop.is_set():
        return False
    frame = _frame(hz)
    if frame is None or stop.is_set():
        return False
    origin, clock = frame
    # Sync + porch, then Y-even, Cr, Cb, Y-odd at 190 microseconds/pixel.
    offsets = (0.02208 + (np.arange(2560) + 0.5) * 0.00019) * clock / 0.50848
    samples = origin + np.arange(PAIRS)[:, None] * clock + offsets
    pixels = uniform_filter1d(hz, 3)[np.rint(samples).astype(int).clip(0, len(hz) - 1)]
    even, cr, cb, odd = np.split(((pixels - 1500) * 255 / 800).clip(0, 255).astype(np.uint8), 4, axis=1)
    ycc = np.empty((496, 640, 3), dtype=np.uint8)
    ycc[::2, :, 0], ycc[1::2, :, 0] = even, odd
    ycc[:, :, 1], ycc[:, :, 2] = cb.repeat(2, axis=0), cr.repeat(2, axis=0)
    Image.frombytes("YCbCr", (640, 496), ycc.tobytes()).convert("RGB").save(png)
    return True


def _open_input(name):
    import stat

    parts = name.split("/")
    if len(parts) not in (1, 2) or any(p in ("", ".", "..") for p in parts) or not name.lower().endswith(".wav"):
        raise ValueError("Use filename.wav or job/filename.wav under sdr-mcp-images")
    flags = os.O_RDONLY | os.O_NOFOLLOW
    directory = os.open(orbit_jobs.ROOT, flags | os.O_DIRECTORY)
    try:
        if len(parts) == 2:
            child = os.open(parts[0], flags | os.O_DIRECTORY, dir_fd=directory)
            os.close(directory)
            directory = child
        fd = os.open(parts[-1], flags | os.O_NONBLOCK, dir_fd=directory)
    finally:
        os.close(directory)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise ValueError("Expected regular WAV file")
    return os.fdopen(fd, "rb")


def _decode(folder, name, stop):
    image = folder / "pd120.png"
    with _open_input(name) as source:
        decoded = decode_pd120(source, image, stop)
    return dict(
        success=True,
        mode="PD120",
        decoded=decoded,
        wav=name,
        image=str(image) if decoded else None,
        message="PD120 frame decoded" if decoded else "No complete PD120 frame detected",
    )


def _receive(folder, stop, seconds):
    serial = os.environ["SDR_MCP_SERIAL"]
    if not serial.strip():
        raise ValueError("SDR_MCP_SERIAL required")
    rate = 24000
    cmd = ["rtl_fm", "-d", serial, "-f", "145800000", "-M", "fm", "-s", str(rate), "-E", "dc", "-"]
    path = folder / "iss.wav"
    remaining = seconds * rate * 2
    deadline = time.monotonic() + seconds + 10
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, rate, 0, "NONE", ""))
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
            try:
                while remaining and not stop.is_set():
                    if time.monotonic() >= deadline:
                        raise TimeoutError("rtl_fm timed out; partial WAV retained")
                    if not select.select([proc.stdout], [], [], 0.2)[0]:
                        continue
                    chunk = os.read(proc.stdout.fileno(), min(65536, remaining))
                    if not chunk:
                        raise RuntimeError("rtl_fm ended before capture completed")
                    output.writeframesraw(chunk)
                    remaining -= len(chunk)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait()
    name = str(path.relative_to(orbit_jobs.ROOT))
    if stop.is_set():
        return dict(success=False, wav=name, decoded=False)
    return dict(_decode(folder, name, stop), frequency_hz=145800000, seconds=seconds)


def sdr_sstv(operation: Literal["receive", "decode", "status", "cancel"], wav: str = "", seconds: int = 300) -> dict:
    """Receive ISS SSTV on 145.800 MHz FM (130-600 seconds) or decode a 16-bit PCM WAV
    (filename.wav or job/filename.wav under ~/.local/share/sdr-mcp-images). Poll status
    for the first complete PD120 PNG; decoded=false means no complete frame was found.
    """
    if operation == "receive":
        if wav or not 130 <= seconds <= 600:
            return dict(success=False, message="Use 130-600 seconds and no WAV for receive")
        return orbit_jobs.run_job("sstv", lambda folder, stop: _receive(folder, stop, seconds))
    if operation in ("status", "cancel"):
        return orbit_jobs.job_status("sstv", cancel=operation == "cancel")
    if operation == "decode":
        try:
            _open_input(wav).close()
        except (ValueError, OSError) as exc:
            return dict(success=False, message=str(exc))
        return orbit_jobs.run_job("sstv", lambda folder, stop: _decode(folder, wav, stop), hardware=False)
    return dict(success=False, message="Unknown operation")


def register_sstv(mcp):
    mcp.tool()(sdr_sstv)
