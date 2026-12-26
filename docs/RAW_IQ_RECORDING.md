# Real raw-IQ recordings

`sdr_recording` records the **already initialized, real** `SDRCapture` in a background
worker. It never detects devices, initializes a replacement, enables mock mode, or
falls back to synthetic samples. Mock/uninitialized captures are rejected.
This is receive-only; it does not transmit or decode a protocol.

## Tool schema

| Parameter | Type / default | Meaning |
|---|---|---|
| `operation` | enum `start`, `status`, `stop` (required) | Recording lifecycle |
| `recording_id` | string or null; null | Exact current ID for status/stop; null selects latest |
| `duration_seconds` | finite number, `0 < value <= 120`; `30.0` | Requested duration for start |
| `sample_rate_hz` | integer; `1024000` | `250000–300000` or `900001–1024000` Hz |

RTL-SDR does not support the intervening sample-rate range. Prefer `250000` for
narrow OOK signals, or `1024000` for wider bandwidth. Actual driver readback is
stored in metadata; use it, not the requested rate, for timing calculations.
Readback differing from the request by more than 0.1% is rejected.
No filename, output-directory, or arbitrary driver-setting parameter is accepted.
IDs are generated UUID hex strings, never interpreted as paths. Only the latest
job is addressable in memory; old files remain on disk.

Example MCP tool calls (initialize/tune separately before starting):

```python
sdr_recording(operation="start", duration_seconds=20, sample_rate_hz=250000)
sdr_recording(operation="status", recording_id="<returned recording_id>")
sdr_recording(operation="stop", recording_id="<returned recording_id>")
```

Start returns immediately after scheduling the worker, without waiting for USB,
large sample buffers, or filesystem creation. Its `state` is initially `starting`;
the paths are reserved names and need not exist yet. Poll status to see
`recording`, then `completed`, `stopped`, or `error`. `stop` is idempotent and returns
promptly with `stopping` while an active read finishes; **it is not a completion
acknowledgement**. Poll until a terminal state before using the final file or
retuning. A terminal state is published only after IQ finalization and attempted
sample-rate restoration/metadata finalization.

Responses have `success`, `message`, and job fields. `success: true` for status
means the job was found, **not** that recording succeeded: inspect `state`,
`error`, and `settings_restored`. Duplicate starts and competing hardware
operations return `success: false`, `status: "busy"`; invalid parameters and
unknown IDs return `success: false`. Background failures appear in status.

## Files and format

Files are local to the server account, under `~/rf-captures/sdr/`:

- `<recording_id>.c64`: **headerless, little-endian complex float32**, format label
  `cf32_le`. Each sample is 8 bytes: IEEE-754 float32 I followed by float32 Q.
  Sample order is chronological. No FFT, decimation, envelope thresholding,
  resampling or compression is applied. Each unsigned I/Q component is scaled as
  `(byte - 127.5) / 127.5` using the same conversion as contiguous RDS capture.
  `capture_method: buffered_raw_iq` reads back-to-back USB blocks on a dedicated
  thread. Up to eight blocks of 65,536 IQ pairs (1 MiB raw in the queue) await
  conversion and disk writes. An overrun or short read fails the job rather than
  silently skipping a block. The driver cannot report every hardware gap.
- `<recording_id>.json`: metadata schema version 1. Written by atomic replacement
  initially, approximately once per second, and on finalization. A `.json.tmp`
  can survive abrupt process death; live metadata is a checkpoint, not a journal.

New directories use mode 0700 and files mode 0600 (subject to OS semantics).
Existing directory permissions are not changed. Symlinked output directories
are rejected; generated files use exclusive creation and no-follow where the OS
supports it. A partial write is truncated to complete 8-byte samples on handled
failure and the final byte/sample counts reflect the actual file.

```python
import json
import numpy as np

with open("<metadata_path>") as file:
    metadata = json.load(file)
iq = np.fromfile(metadata["path"], dtype="<c8")
assert iq.size == metadata["sample_count"]
envelope = np.abs(iq)  # starting point for an offline ASK/OOK decoder
sample_period_seconds = 1 / metadata["sample_rate_hz"]
```

Metadata/status includes:

- `schema_version`, `recording_id`, `state`, `source: "rtl_sdr"`, `format`, paths;
- `center_frequency_hz`, `gain` (numeric driver readback),
  `gain_setting` (cached requested setting; **not** a measured AGC-mode readback),
  `frequency_correction_ppm`;
- requested duration/rate, actual `sample_rate_hz`, `original_sample_rate_hz`;
- `sample_count`, `bytes_written`, `max_file_bytes`, `created_at`, `ended_at`,
  `elapsed_seconds`, `recorded_duration_seconds` (samples / actual rate);
- `stop_reason`: `duration_limit`, `size_limit`, `wall_time_limit`,
  `requested_stop`, or `error`; `settings_restored`; optional `error`.

Some fields are unavailable before setup succeeds. IQ and metadata files can
be absent after preflight/path/quota failures; in that
case the in-memory status is authoritative. Frequency, gain/AGC settings,
and PPM are **never modified** by recording. Only sample rate changes; the worker
snapshots the actual driver rate and restores it on completion, stop, or failure,
including partial setter failure. The capture cache is synchronized with rate
readback. A restoration error is explicit and must not be treated as success.

## Bounds and ownership

- Maximum requested wall time: **120 seconds**, checked between USB reads.
- Maximum IQ file: set `SDR_MCP_RECORDING_FILE_MIB` to a positive whole number
  of MiB and restart. Missing or invalid values default to **256 MiB**. Status
  reports `max_file_bytes`. A longer request can complete early with
  `stop_reason: "size_limit"`; inspect recorded duration/counts.
- Directory budget: set `SDR_MCP_RECORDING_QUOTA_GIB` to a positive whole number
  of GiB and restart the server. Missing or invalid values default to **2 GiB**.
  Status reports `max_directory_bytes`. Existing regular files count, with a 16 KiB
  metadata reservation per recording. Requests that cannot fit are rejected by
  the background worker before altering the sample rate. Old files are never
  deleted automatically; remove/archive them explicitly.
- Free-disk reserve: **64 MiB**. Worker checks projected space before setup and
  checks remaining free space before every chunk. Other processes can still
  consume space between checks; handled write failures retain partial results.
- One process-local, cross-event-loop hardware lease covers recorder lifetime,
  hardware initialization/tune/gain/preset/mock-mode/scan handlers, spectrum
  acquisition, and the entire WebSocket spectrum/native-FM streaming lifecycle.
  A recording cannot start during a stream/scan/read, and those operations cannot
  start or retune during a recording. Stop WebSocket streaming first; restart it
  explicitly afterward. Cached waterfall/status operations remain available.
- Cancellation does not release ownership while a synchronous USB read is still
  in flight. Cancelling a client call is not a recording stop: use `stop`.

## Limits and recovery

A synchronous pyrtlsdr/libusb call cannot safely be killed by Python. A hung
read can leave a job `stopping` and hardware busy beyond the requested duration;
ownership is retained rather than permitting overlapping USB access. Normal stop
latency includes an in-flight read, draining queued blocks and file/restore overhead.
The worker is a daemon thread: forced process termination cannot guarantee
restoration or complete metadata, and files are not fsynced for power-loss safety.

There is no cross-process USB lock, external `rtl_tcp`/GNU Radio lifecycle lock,
authentication/download endpoint, retention service, or hardware overflow counter.
Do not run another process against the same dongle. USB/device timing and sample
continuity are not physically verified by unit tests. This is sequential raw
sampling, not a lossless real-time guarantee; USB overruns and oscillator errors
can affect offline burst timing. `elapsed_seconds` includes setup/cleanup;
`recorded_duration_seconds` is the RF sample duration, not that wall time.

## Hardware-free verification

The runtime tests instantiate the real `SDRCapture`, manager, handlers, and
FastMCP in-memory client with an explicitly labelled `FakeSamplingSource` that
implements synchronous pyrtlsdr driver properties/read_bytes. No test recording
is evidence of receiving RF.

```sh
uv run --locked --extra dev pytest tests/test_recording*.py -q
# Existing tests include hardware discovery/open calls: disable that import for
# a fully hardware-free complete suite, without changing application behavior.
uv run --locked --extra dev python -c "import sys, pytest; sys.modules['rtlsdr'] = None; raise SystemExit(pytest.main(['tests', '-q']))"
uv run --locked --extra dev ruff check src/sdr_mcp tests
uv run --locked --extra dev ruff format --check src/sdr_mcp tests
```
