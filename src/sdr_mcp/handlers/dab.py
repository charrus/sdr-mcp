"""Exclusive DAB receiver using the local welle.io installation."""

import asyncio
import json
import os
import re
import secrets
import socket
import subprocess
import threading
import time
from contextlib import ExitStack, closing, contextmanager
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from ..capture import read_ppm
from ..hardware import busy_response, hardware_lock
from . import state

HOST = os.getenv("DAB_HOST", "127.0.0.1")
CLIENT = os.getenv("DAB_CLIENT", "127.0.0.1")


BLOCKS = dict(
    zip(
        "5A 5B 5C 5D 6A 6B 6C 6D 7A 7B 7C 7D 8A 8B 8C 8D 9A 9B 9C 9D 10A 10B 10C 10D 11A 11B 11C 11D 12A 12B 12C 12D 13A 13B 13C 13D 13E 13F".split(),
        [
            174928,
            176640,
            178352,
            180064,
            181936,
            183648,
            185360,
            187072,
            188928,
            190640,
            192352,
            194064,
            195936,
            197648,
            199360,
            201072,
            202928,
            204640,
            206352,
            208064,
            209936,
            211648,
            213360,
            215072,
            216928,
            218640,
            220352,
            222064,
            223936,
            225648,
            227360,
            229072,
            230784,
            232496,
            234208,
            235776,
            237488,
            239200,
        ],
        strict=True,
    )
)
_guard = threading.Lock()
_current = None


async def control(op, channel, station, gain):
    global _current
    if op == "channels":
        return dict(success=True, message="Band III", channels_khz=BLOCKS)
    with _guard:
        if op in ("stop", "status"):
            job = _current
            if not job:
                return dict(success=True, state="idle", message="DAB idle")
            if op == "status" and not job.ready.is_set():
                return job.result
            if op == "stop":
                job.stop.set()
        else:
            if channel not in BLOCKS or (op == "start" and not station):
                return dict(success=False, message="Check channel and station")
            if gain is None:
                key = f"SDR_MCP_DAB_GAIN_{channel}"
                try:
                    gain = float(os.getenv(key, "49.6"))
                except ValueError:
                    return dict(success=False, message=f"Invalid gain in {key}")
            if not 0 < gain <= 49.6:
                return dict(success=False, message="Check channel, station and gain (0 < dB <= 49.6)")
            if not hardware_lock.acquire(False):
                return busy_response()
            try:
                job = _current = Job(channel, gain, station if op == "start" else "")
                threading.Thread(target=job.run, daemon=True).start()
            except Exception:
                _current = None
                hardware_lock.release()
                raise
    if op == "status":
        try:
            return {**job.result, **await asyncio.to_thread(snapshot)}
        except Exception as exc:
            return dict(job.result, metrics_error=str(exc))
    event = job.done if op == "stop" else job.ready
    try:
        if await asyncio.to_thread(event.wait, 30):
            return job.result
        job.stop.set()
        return dict(success=False, message="DAB timed out; stopping")
    except asyncio.CancelledError:
        job.stop.set()
        raise


class Job:
    def __init__(self, channel, gain, station):
        self.channel, self.gain, self.station = channel, gain, station
        self.stop, self.ready, self.done = threading.Event(), threading.Event(), threading.Event()
        self.result = dict(success=True, state="starting", message="Tuning", channel=channel, gain_db=gain)

    def run(self):
        global _current
        try:
            with receiver(self):
                info = snapshot()
                if not info["services"]:
                    raise RuntimeError("No DAB stations decoded")
                self.result = {**self.result, **info, "state": "scanned", "message": "Scan complete"}
                if self.station:

                    def norm(text):
                        return "".join(text.casefold().split())

                    ids = [k for k, v in info["services"].items() if norm(self.station) in (norm(k), norm(v))]
                    if len(ids) != 1:
                        raise ValueError("Station missing or ambiguous; use a listed service ID")
                    relay(self, ids[0])
                    self.result = dict(success=True, message="DAB stopped", state="idle")
        except Exception as exc:
            self.result = dict(success=False, message=str(exc), state="error", services=self.result.get("services", {}))
        finally:
            with _guard:
                hardware_lock.release()
                _current = None
                self.ready.set()
                self.done.set()


class Server(HTTPServer):
    def verify_request(self, request, addr):
        return addr[0] in (HOST, CLIENT)


def relay(job, sid):
    path = "/" + secrets.token_urlsafe(24) + ".mp3"

    class Player(BaseHTTPRequestHandler):
        timeout = 4

        def log_message(self, *args):
            pass

        def do_GET(self):
            if self.path != path:
                return self.send_error(404)
            try:
                with closing(HTTPConnection("127.0.0.1", PORT, timeout=6)) as c:
                    c.request("GET", "/mp3/" + sid)
                    with c.getresponse() as src:
                        if src.status != 200:
                            return self.send_error(502)
                        chunk = src.read(4096)
                        if not chunk:
                            return self.send_error(502)
                        self.send_response(200)
                        self.send_header("Content-Type", "audio/mpeg")
                        self.end_headers()
                        count = 0
                        while chunk and not job.stop.is_set():
                            self.wfile.write(chunk)
                            count += len(chunk)
                            job.result = dict(job.result, state="streaming", message="Streaming", bytes_sent=count)
                            chunk = src.read(4096)
            except (OSError, HTTPException):
                pass
            finally:
                job.stop.set()

    with Server((HOST, 0), Player) as srv:
        srv.timeout = 0.25
        job.result = dict(
            job.result,
            state="ready",
            message="Connect within 120 seconds",
            url=f"http://{HOST}:{srv.server_port}{path}",
            service_id=sid,
            station=job.result["services"][sid],
        )
        job.ready.set()
        deadline = time.monotonic() + 120
        while not job.stop.is_set() and time.monotonic() < deadline:
            srv.handle_request()


PORT = 19876


def fetch(path):
    with closing(HTTPConnection("127.0.0.1", PORT, timeout=2)) as c:
        c.request("GET", path)
        with c.getresponse() as response:
            if response.status != 200:
                raise OSError("Decoder not ready")
            return response.read(1000000).decode()


def snapshot():
    mux = json.loads(fetch("/mux.json"))
    audio = set(re.findall(r"/mp3/(0x[0-9a-fA-F]+)", fetch("/mux.m3u")))
    services = {s["sid"]: s for s in mux["services"] if s["sid"] in audio}
    return dict(
        services={k: v["label"]["label"].strip() for k, v in services.items()},
        ensemble=mux["ensemble"]["label"]["label"].strip(),
        snr_db=mux["demodulator"]["snr"],
        fic_errors=mux["demodulator"].get("fic", {}).get("numcrcerrors"),
        errors={k: v.get("errorcounters", {}) for k, v in services.items()},
    )


def shutdown(p):
    p.terminate()
    try:
        p.wait(2)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()


@contextmanager
def receiver(job):
    global PORT
    serial = state.default_serial()
    if state.should_use_mock() or not serial:
        raise RuntimeError("Configure a real receiver serial with SDR_MCP_SERIAL")
    cap = state.get_sdr_capture()
    if cap.serial_number != serial:
        raise RuntimeError("Select the configured receiver serial first")
    index = cap.resolve_serial(serial)
    root = Path.home() / ".local/share/dab-radio"
    shim = root / "loopback.so"
    if not shim.is_file():
        raise RuntimeError("Missing DAB loopback adapter")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        PORT = sock.getsockname()[1]
    opened = cap.sdr is not None
    if opened:
        cap.sample_rate, cap.center_freq, cap.freq_correction = (
            cap.sdr.sample_rate,
            cap.sdr.center_freq,
            read_ppm(cap.sdr),
        )
        asyncio.run(cap.close())
    try:
        with ExitStack() as stack:
            rtl = subprocess.Popen(
                [
                    "/usr/bin/rtl_sdr",
                    "-d",
                    serial if not serial.isdecimal() or int(serial) >= 256 else str(index),
                    "-f",
                    str(BLOCKS[job.channel] * 1000),
                    "-s",
                    "2048000",
                    "-g",
                    str(job.gain),
                    *(["-p", str(cap.freq_correction)] if cap.freq_correction else []),
                    "-",
                ],
                stdout=subprocess.PIPE,
            )
            stack.callback(shutdown, rtl)
            with rtl.stdout:
                decoder = subprocess.Popen(
                    [root / "usr/bin/welle-cli", "-c", job.channel, "-f", "/dev/stdin", "-w", str(PORT), "-T", "-u"],
                    stdin=rtl.stdout,
                    stdout=subprocess.DEVNULL,
                    env=dict(os.environ, LD_PRELOAD=str(shim), LD_LIBRARY_PATH=str(root / "usr/lib/x86_64-linux-gnu")),
                )
                stack.callback(shutdown, decoder)
            end = time.monotonic() + 16
            job.stop.wait(6)
            while not job.stop.is_set():
                if rtl.poll() is not None or decoder.poll() is not None:
                    raise RuntimeError("DAB receiver exited")
                try:
                    if snapshot()["services"]:
                        break
                except (OSError, HTTPException, ValueError, KeyError, TypeError):
                    if time.monotonic() >= end:
                        raise
                if time.monotonic() >= end:
                    raise RuntimeError("No audio services decoded")
                job.stop.wait(0.75)
            if job.stop.is_set():
                raise RuntimeError("Cancelled")
            yield
    finally:
        if opened and not asyncio.run(cap.initialize()):
            raise RuntimeError("Failed to reopen receiver")
