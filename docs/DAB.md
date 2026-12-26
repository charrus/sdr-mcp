# Over-air DAB on Linux

Use `sdr_dab` with `operation`:
- `channels`: Band III frequency table (kHz), not a reception measurement.
- `scan`: one block (`channel` defaults to `12B`, omit `gain_db` for the configured block gain, otherwise pass a numeric override). Returns received audio IDs and labels, signal-to-noise ratio and decoder counters.
- `start`: same options plus `station`, e.g. `BBC World Service` or `0xc238`. Open the returned private HTTP MP3 URL once in mpv within 120 seconds. No audio is played by the server itself.
- `status`: check state, bytes sent and current metrics. `stop`: end the session. Disconnect also ends it. Wait for idle before reusing the tuner.

For scan and start, a supplied `gain_db` takes priority over `SDR_MCP_DAB_GAIN_<BLOCK>` (e.g. `SDR_MCP_DAB_GAIN_12B=40.2`), then 49.6 dB if unset. Use a supported tuner gain above 0 and at most 49.6 dB. Restart the idle service after changing environment settings. This is a fixed profile, not continuous automatic gain control.

Set `SDR_MCP_SERIAL` to the intended receiver serial. Requires an exact match, /usr/bin/rtl_sdr and the existing ~/.local/share/dab-radio installation (usr/bin/welle-cli, usr/lib/x86_64-linux-gnu, loopback.so to restrict the decoder). Only use on a trusted network. DAB_HOST and DAB_CLIENT default to loopback. Restrict any non-loopback relay to a trusted client. The relay uses a temporary port. No IQ files are created. Hardware access is exclusive and an open capture is reinitialised afterwards.
