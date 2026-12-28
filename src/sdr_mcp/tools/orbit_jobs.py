"""Bounded local image jobs. A waiting pass never ties up the tuner."""

import os
import shutil
import tempfile
import threading
from pathlib import Path

from ..handlers import state
from ..hardware import busy_response, hardware_lock

ROOT = Path.home() / ".local/share/sdr-mcp-images"
_guard = threading.Lock()
_jobs = {}
_active = {"waiting", "running", "stopping"}


def job_status(kind, cancel=False):
    with _guard:
        if kind not in _jobs:
            return dict(success=True, state="idle")
        info, stop = _jobs[kind]
        if cancel and info["state"] in _active:
            stop.set()
            info["state"] = "stopping"
        return info.copy()


def check_radio():
    serial = os.getenv("SDR_MCP_SERIAL", "")
    if (
        not serial
        or serial != state.default_serial()
        or state.should_use_mock()
        or (serial.isdecimal() and int(serial) < 256)
    ):
        raise RuntimeError("Configure an unambiguous real SDR_MCP_SERIAL")
    cap = state.get_sdr_capture()
    if cap.serial_number != serial or cap.sdr is not None:
        raise RuntimeError("Release the selected receiver first")
    cap.resolve_serial(serial)


def storage():
    ROOT.mkdir(parents=True, mode=0o700, exist_ok=True)
    if ROOT.is_symlink() or not ROOT.is_dir():
        raise RuntimeError("Unsafe output directory")
    gib = 1024**3
    used = sum(f.stat().st_size for f in ROOT.rglob("*") if not f.is_symlink() and f.is_file())
    if used > 6 * gib or shutil.disk_usage(ROOT).free < 9 * gib:
        raise RuntimeError("Image storage budget exhausted; archive old jobs")


def run_job(kind, worker, delay=0, hardware=True):
    stop = threading.Event()
    info = dict(success=True, state="waiting" if delay else "running")

    def execute(locked):
        result = {}
        try:
            if stop.wait(delay):
                return
            if hardware:
                if not locked:
                    locked = hardware_lock.acquire(False)
                    if not locked:
                        raise RuntimeError("Receiver busy at pass start")
                check_radio()
            storage()
            folder = Path(tempfile.mkdtemp(prefix=kind + "-", dir=ROOT))
            with _guard:
                info.update(state="running", folder=str(folder))
            result = worker(folder, stop)
        except Exception as exc:
            result = dict(success=False, message=str(exc)[:400])
        finally:
            if locked:
                hardware_lock.release()
            with _guard:
                info.update(result)
                info["state"] = "cancelled" if stop.is_set() else ("complete" if info["success"] else "failed")
                if stop.is_set():
                    info.update(success=False, message="Cancelled")

    with _guard:
        if kind in _jobs and _jobs[kind][0]["state"] in _active:
            return busy_response()
        locked = hardware and not delay
        if locked and not hardware_lock.acquire(False):
            return busy_response()
        _jobs[kind] = (info, stop)
        try:
            threading.Thread(target=execute, args=(locked,), daemon=True).start()
        except RuntimeError:
            del _jobs[kind]
            if locked:
                hardware_lock.release()
            raise
        return info.copy()
