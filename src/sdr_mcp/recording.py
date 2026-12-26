"""Bounded raw-IQ recorder. USB acquisition runs independently of conversion and disk I/O."""

from __future__ import annotations

import json
import math
import os
import threading
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from queue import Queue
from shutil import disk_usage
from typing import BinaryIO

from .capture import SDRCapture, raw_iq_to_complex, read_ppm
from .hardware import busy_response, hardware_lock, recording_active


def _positive_setting(name: str, default: int) -> int:
    try:
        value = int(os.getenv(name, str(default)))
    except ValueError:
        return default
    return value if value > 0 else default


def directory_quota_bytes() -> int:
    return _positive_setting("SDR_MCP_RECORDING_QUOTA_GIB", 2) * 1024**3


def file_limit_bytes() -> int:
    return _positive_setting("SDR_MCP_RECORDING_FILE_MIB", 256) * 1024**2


MAX_FILE_BYTES = file_limit_bytes()
MAX_DIRECTORY_BYTES = directory_quota_bytes()
DISK_RESERVE_BYTES = 64 * 1024 * 1024
METADATA_RESERVE_BYTES = 16384
ACTIVE_STATES = {"starting", "recording", "stopping"}


class RecordingManager:
    """One recording per process; never initializes hardware or generates mock IQ.

    The worker owns the hardware lease until its last read, close, and restoration
    finish. Stop is cooperative: a stalled synchronous USB driver cannot safely be
    killed by Python; keep the lease in that case rather than race another reader.
    """

    def __init__(self, root: Path | None = None):
        self.root = (root if root is not None else Path.home() / "rf-captures" / "sdr").absolute()
        self._lock = threading.RLock()
        self._result: dict = {"state": "idle"}
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def status(self, recording_id: str | None = None) -> dict:
        with self._lock:
            if recording_id is not None and recording_id != self._result.get("recording_id"):
                return {"success": False, "message": "Unknown recording id"}
            return {
                "success": True,
                "message": "Recording status",
                "max_directory_bytes": MAX_DIRECTORY_BYTES,
                "max_file_bytes": MAX_FILE_BYTES,
                **self._result,
            }

    def start(self, capture: SDRCapture | None, duration_seconds: float, sample_rate_hz: int) -> dict:
        if (
            isinstance(duration_seconds, bool)
            or not isinstance(duration_seconds, (int, float))
            or not math.isfinite(duration_seconds)
            or not 0 < duration_seconds <= 120
        ):
            return {"success": False, "message": "duration_seconds must be finite and > 0, <= 120"}
        if type(sample_rate_hz) is not int or not (
            250000 <= sample_rate_hz <= 300000 or 900001 <= sample_rate_hz <= 1024000
        ):
            return {
                "success": False,
                "message": "sample_rate_hz must be 250000-300000 or 900001-1024000 (RTL-SDR supported ranges)",
            }
        if type(capture) is not SDRCapture or capture.sdr is None:
            return {
                "success": False,
                "message": "An initialized real SDRCapture is required; mock recording is forbidden",
            }
        with self._lock:
            if not hardware_lock.acquire(blocking=False):
                return busy_response()
            recording_active.set()
            identifier = uuid.uuid4().hex
            self._stop = threading.Event()
            self._result = {
                "recording_id": identifier,
                "state": "starting",
                "path": str(self.root / f"{identifier}.c64"),
                "metadata_path": str(self.root / f"{identifier}.json"),
                "source": "rtl_sdr",
                "format": "cf32_le",
                "schema_version": 1,
                "sample_count": 0,
                "bytes_written": 0,
                "duration_seconds_requested": duration_seconds,
                "sample_rate_hz_requested": sample_rate_hz,
                "max_file_bytes": MAX_FILE_BYTES,
                "created_at": datetime.now(UTC).isoformat(),
                "settings_restored": False,
            }
            try:
                self._thread = threading.Thread(
                    target=self._run,
                    args=(capture, duration_seconds, sample_rate_hz),
                    name=f"sdr-recording-{identifier}",
                    daemon=True,
                )
                self._thread.start()
            except Exception as exc:
                self._result.update(state="error", error=str(exc))
                recording_active.clear()
                hardware_lock.release()
                return {**self.status(), "success": False}
            return self.status()

    def stop(self, recording_id: str | None = None) -> dict:
        with self._lock:
            result = self.status(recording_id)
            if result["success"] and self._result["state"] in ACTIVE_STATES:
                self._stop.set()
                self._result["state"] = "stopping"
            return self.status(recording_id)

    def _update(self, **fields) -> None:
        with self._lock:
            self._result.update(fields)

    @staticmethod
    def _write_samples(output: BinaryIO, payload: bytes) -> None:
        remaining = memoryview(payload)
        while remaining:
            written = output.write(remaining)
            if not written:
                raise OSError("IQ file write made no progress")
            remaining = remaining[written:]

    def _write_metadata(self, data: dict) -> None:
        path = Path(data["metadata_path"])
        temporary = path.with_suffix(".json.tmp")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        try:
            with os.fdopen(os.open(temporary, flags, 0o600), "w") as output:
                json.dump(data, output, indent=2, allow_nan=False)
                output.write("\n")
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)

    def _stream(self, driver, output, remaining, deadline):
        # Single producer: reserve one additional slot for the terminal marker.
        depth = 8
        blocks = Queue(maxsize=depth + 1)
        abort = threading.Event()
        errors = []

        def acquire():
            left = remaining
            try:
                while left and not self._stop.is_set() and not abort.is_set():
                    if time.monotonic() >= deadline:
                        self._update(stop_reason="wall_time_limit")
                        break
                    count = min(65536, left)
                    size = ((count + 255) // 256) * 512
                    # Copy before the next read reuses pyrtlsdr's USB buffer.
                    raw = bytes(driver.read_bytes(size))
                    if len(raw) != size:
                        raise OSError("Driver returned missing or short IQ samples")
                    if blocks.qsize() >= depth:
                        raise OSError("IQ buffer overrun: writer fell behind")
                    blocks.put_nowait(raw[: count * 2])
                    left -= count
            except Exception as exc:
                errors.append(exc)
            finally:
                blocks.put_nowait(None)

        if disk_usage(self.root).free < min(65536, remaining) * 8 + DISK_RESERVE_BYTES:
            raise OSError("Free disk space fell below reserve")
        self._update(capture_method="buffered_raw_iq", buffer_blocks=depth)
        reader = threading.Thread(target=acquire, name="sdr-usb-reader", daemon=True)
        checkpoint = time.monotonic()
        reader.start()
        try:
            while (raw := blocks.get()) is not None:
                samples = raw_iq_to_complex(raw).astype("<c8", copy=False)
                if disk_usage(self.root).free < samples.nbytes + DISK_RESERVE_BYTES:
                    raise OSError("Free disk space fell below reserve")
                self._write_samples(output, samples.tobytes())
                self._update(
                    sample_count=self._result["sample_count"] + samples.size,
                    bytes_written=self._result["bytes_written"] + samples.nbytes,
                )
                if time.monotonic() - checkpoint >= 1:
                    self._write_metadata(self.status())
                    checkpoint = time.monotonic()
        finally:
            abort.set()
            reader.join()
        if errors:
            raise errors[0]

    def _run(self, capture: SDRCapture, duration: float, rate: int) -> None:
        driver = capture.sdr
        original_rate = None
        rate_changed = False
        metadata_allowed = False
        output = None
        final_state = "error"
        started = time.monotonic()
        try:
            self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
            if self.root.resolve() != self.root:
                raise OSError("Recording directory must not contain symlinks")
            requested_bytes = min(int(duration * rate) * 8, MAX_FILE_BYTES)
            existing_bytes = sum(p.stat().st_size for p in self.root.iterdir() if p.is_file())
            if existing_bytes + requested_bytes + METADATA_RESERVE_BYTES > MAX_DIRECTORY_BYTES:
                raise OSError("Recording directory quota exceeded; remove old recordings")
            if disk_usage(self.root).free < requested_bytes + DISK_RESERVE_BYTES + METADATA_RESERVE_BYTES:
                raise OSError("Insufficient free disk space for recording and reserve")
            metadata_allowed = True
            original_rate = float(driver.sample_rate)
            self._update(
                original_sample_rate_hz=original_rate,
                center_frequency_hz=float(driver.center_freq),
                gain=float(driver.gain),
                gain_setting=capture.gain,
                frequency_correction_ppm=int(read_ppm(driver)),
            )
            rate_changed = True  # Even a failed setter may have partially altered hardware.
            driver.sample_rate = rate
            actual_rate = float(driver.sample_rate)
            if not math.isfinite(actual_rate) or not 250000 <= actual_rate <= 1024000:
                raise ValueError("Driver reported unsupported sample rate")
            if not math.isclose(actual_rate, rate, rel_tol=0.001):
                raise ValueError("Driver sample rate differs from request by more than 0.1%")
            capture.sample_rate = actual_rate
            with self._lock:
                self._result.update(
                    sample_rate_hz=actual_rate, state="stopping" if self._stop.is_set() else "recording"
                )
            requested_samples = int(duration * actual_rate)
            remaining = min(requested_samples, MAX_FILE_BYTES // 8)
            if existing_bytes + remaining * 8 + METADATA_RESERVE_BYTES > MAX_DIRECTORY_BYTES:
                raise OSError("Actual sample rate exceeds recording directory quota")
            size_limited = remaining < requested_samples
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
            output = os.fdopen(os.open(self._result["path"], flags, 0o600), "wb", buffering=0)
            self._write_metadata(self.status())
            self._stream(driver, output, remaining, started + duration)
            final_state = "stopped" if self._stop.is_set() else "completed"
            self._update(
                stop_reason="requested_stop"
                if self._stop.is_set()
                else self._result.get("stop_reason", "size_limit" if size_limited else "duration_limit")
            )
        except Exception as exc:
            self._update(error=str(exc), stop_reason="error")
        finally:
            # Do not publish a terminal state until the file and device are finalized.
            errors = []
            if output is not None:
                try:
                    size = os.fstat(output.fileno()).st_size
                    aligned = size // 8 * 8
                    output.truncate(aligned)
                    self._update(bytes_written=aligned, sample_count=aligned // 8)
                    output.close()
                except Exception as exc:
                    errors.append(f"IQ finalization failed: {exc}")
                    try:
                        output.close()
                    except OSError:
                        pass
            try:
                if rate_changed:
                    driver.sample_rate = original_rate
                    capture.sample_rate = float(driver.sample_rate)
                    if not math.isclose(capture.sample_rate, original_rate, rel_tol=1e-6):
                        raise OSError("Driver did not restore original sample rate")
                self._update(settings_restored=True)
            except Exception as exc:
                errors.append(f"Settings restoration failed: {exc}")
            self._update(ended_at=datetime.now(UTC).isoformat(), elapsed_seconds=time.monotonic() - started)
            with self._lock:
                if errors:
                    final_state = "error"
                    self._result["stop_reason"] = "error"
                    self._result["error"] = "; ".join([self._result.get("error", ""), *errors]).strip("; ")
                terminal = {**self.status(), "state": final_state}
                if "sample_rate_hz" in terminal:
                    terminal["recorded_duration_seconds"] = terminal["sample_count"] / terminal["sample_rate_hz"]
                try:
                    if metadata_allowed:
                        self._write_metadata(terminal)
                except Exception as exc:
                    terminal.update(
                        state="error",
                        stop_reason="error",
                        error=f"{terminal.get('error', '')}; Metadata write failed: {exc}".strip("; "),
                    )
                finally:
                    self._result = {k: v for k, v in terminal.items() if k not in {"success", "message"}}
                    recording_active.clear()
                    hardware_lock.release()
