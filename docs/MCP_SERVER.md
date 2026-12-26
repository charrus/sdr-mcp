# MCP Server Tools

Five portmanteau tools replace the original 17 individual tools. Each uses an `operation` parameter.

---

## `sdr_device`

| Operation | Params | Description |
|-----------|--------|-------------|
| `list` | — | List RTL-SDR devices |
| `initialize` | `device_index` | Open hardware |
| `status` | — | Current config |
| `health` | — | RTL-SDR + GNU Radio sidecar aggregate |
| `set_frequency` | `frequency_mhz` | Tune (24–1766 MHz) |
| `set_gain` | `gain` | Auto or 0–49.6 dB |
| `tune_preset` | `preset_name` | Longwave presets |
| `scan` | `start_freq`, `end_freq`, `step_size` (MHz) | Channel-power sweep, peaks >= 10 dB above the median floor (max 2000 channels; FM band at 0.1 MHz takes ~5 s) |
| `rds` | `frequency_mhz`, `duration_s` (2-60, default 10) | Decode RDS of an FM station: PI, PS name (+ `ps_dynamic`), PTY, RadioText |
| `fm_directory` | Optional `start_freq`, `end_freq` (default 87.5–108 MHz), `gain` (auto), `duration_s` (2–10, default 10 per peak) | Sweep in 100 kHz steps and decode RDS under one receiver lock. Allow several minutes. Only complete PS names count as identified. `snr_db` is power above the sweep median, not calibrated SNR. Check `mock_mode` and `restored`. |
| `mock_mode` | `mock_enabled` (bool, omit=query) | Synthetic IQ when no dongle |

## `sdr_spectrum`

| Operation | Params | Description |
|-----------|--------|-------------|
| `spectrum` | — | FFT power spectrum (uses mock automatically if no RTL-SDR) |
| `waterfall` | — | Waterfall history |
| `start_websocket` | `host`, `port` | Live stream server (falls back to mock) |
| `stop_websocket` | — | Stop stream server |

See [MOCK_SDR.md](MOCK_SDR.md) for mock mode, PyPI research, and env vars (`SDR_MCP_MOCK`).

## `sdr_recording`

| Operation | Params | Description |
|-----------|--------|-------------|
| `start` | `duration_seconds=30`, `sample_rate_hz=1024000` | Schedule bounded real raw-IQ capture; returns ID/paths/state promptly |
| `status` | `recording_id` (optional, latest by default) | Poll progress and terminal/error state |
| `stop` | `recording_id` (optional) | Request cooperative stop; poll until finalized |

Requires an already initialized real device; no mock fallback. Saves little-endian
complex64 `.c64` plus JSON under `~/rf-captures/sdr/`. Limits: 120 s, 256 MiB/file,
2 GiB directory budget, 64 MiB free-disk reserve. Supported rates: 250–300 kHz or
900001–1024000 Hz. Recording exclusively owns the dongle; stop WebSocket/native-FM
streaming first. Frequency/gain are preserved; altered sample rate is restored.
See [RAW_IQ_RECORDING.md](RAW_IQ_RECORDING.md) for schema, decoding, and recovery.

## `sdr_stations`

| Operation | Params | Description |
|-----------|--------|-------------|
| `search` | `query`, `band`, `country` | Search local DB |
| `by_band` | `band` | LW/MW/SW/VHF/UHF |
| `by_country` | `country` | Filter by country |
| `schedule` | `station_callsign`, `day` | Program schedule |
| `stats` | — | Database statistics |

## `sdr_online`

| Operation | Params | Description |
|-----------|--------|-------------|
| `search` | `query`, `country`, `language`, `tag`, `limit` | radio-browser.info |
| `signal_id` | `query` | SigID Wiki lookup |

## `sdr_gnuradio`

| Operation | Params | Description |
|-----------|--------|-------------|
| `health` | — | Sidecar reachable? |
| `status` | — | Demod process state |
| `start` | `frequency_mhz`, `mode`, `source`, `gain` | Start demod |
| `stop` | — | Stop demod |
| `list_devices` | — | Local RTL-SDR + Soapy scan |

**Modes:** `fm`, `am`, `usb`, `lsb`  
**Sources:** `rtl_tcp` (Windows host), `hackrf` (Linux/USB)

### Docker audio relay binding

The host audio relay defaults to `127.0.0.1:7355`. If the GNU Radio container
sends PCM to `host.docker.internal`, set `SDR_AUDIO_BIND_HOST` in the **SDR-MCP
host process** to the host-gateway IP that hostname resolves to inside Docker.
For example, `SDR_AUDIO_BIND_HOST=172.17.0.1` receives the container's packets
without exposing the UDP listener on every host interface. Restart SDR-MCP after
changing it. Keep the container's `SDR_AUDIO_HOST=host.docker.internal` setting;
that controls the sender's destination, not the receiver's bind address.

---

## Web API Bridge (port 10892)

For the dashboard and chat UI:

| Endpoint | Method | Body |
|----------|--------|------|
| `/api/health` | GET | — |
| `/api/status` | GET | Live hardware + sidecar snapshot |
| `/api/chat` | POST | `{ "message": "list devices" }` |
| `/api/invoke` | POST | `{ "tool": "sdr_device", "params": { "operation": "list" } }` |

Started automatically with `just dev` or `sdr-mcp serve --http`.

---

## `sdr_agentic_assist` / `sdr_sampling_hint`

SEP-1577 sampling tools — require MCP host with `ctx.sample` support (Cursor, Claude Desktop with sampling enabled).

| Tool | Params | Description |
|------|--------|-------------|
| `sdr_agentic_assist` | `goal` | Multi-step workflow plan naming portmanteau tools |
| `sdr_sampling_hint` | `topic` | Frequency/band/tool suggestions |

Returns `success: false` with `recovery_options` when sampling is unavailable.

---

## FastMCP 3.4 status

| Feature | Integrated? |
|---------|-------------|
| Portmanteau tools | Yes |
| `ctx.sample` (SEP-1577) | Yes — agentic tools |
| `ToolResult(is_error=True)` | Not yet — dict errors for now |
| `@mcp.probe` | **No** — not in FastMCP 3.4.2 API; use `sdr_device(operation='health')` |
| Prefab UI cards | Partial — `prefab-ui` dep present, not wired to list tools |
| CodeMode | No — only 7 tools, not needed |
| `fastmcp-remote` | Documented in fleet docs; use for stdio→HTTP bridge |

---

- `list devices`
- `tune 101.5 mhz`
- `spectrum`
- `tune bbc longwave`
- `gnuradio health`
- `demod 101.5 fm`
