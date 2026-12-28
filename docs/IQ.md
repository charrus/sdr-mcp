# Offline IQ — `sdr_iq`

Call `{"operation":"list"}` and copy a `recording` ID. Searches the top level and one child directory of `~/rf-captures/sdr`, `~/AetherLink/recordings` and `~/.local/share/sdr-mcp-images` (200 entries max). Only expose to trusted users. Never opens a tuner. Use finished files, not active recordings.

- `{"operation":"analyze","recording":"sdr/example.c64","sample_rate_hz":1024000,"center_hz":93500000}`. Headerless little-endian float32 I/Q (`.c64`, `.cf32`) or unsigned interleaved `.cu8`. Zero/omitted rates and centres use matching recorder JSON or pass.cu8 capture.txt. Without a centre, frequencies are offsets.
- `{"operation":"wfm","recording":"sdr/example.c64","offset_hz":-300000,"seconds":5}` selects 93.2 MHz from a 93.5 MHz capture with metadata. Also `am`, `nfm` for narrow channels. Mono PCM, no stereo or broadcast de-emphasis. Audio does not imply a signal was identified.
- `sstv` tries PD120 on narrow FM audio; `meteor` runs SatDump 72k/80k on centred 1 MS/s CU8 at 137–138 MHz, without new Doppler correction. A missing image is reported as failure, with analysis retained when the decoder returns normally.
- `start_s` and `seconds` select a segment (zero duration = remainder); 2048 samples minimum, 2 GiB maximum, audio up to 600 seconds. One background job; poll `status`, or `cancel`. Outputs are in private `iq-*` folders in the image root, subject to its storage limits. Archive as needed.

Waterfall time runs down. The overview samples at most 512 windows of up to eight 2048-point Hann FFTs. `examined` counts sampled IQ pairs, `rail_fraction` counts pairs reaching full scale on either axis. Peaks are local maxima ≥8 dB above the median of the averaged power spectrum, not protocol IDs. Short bursts can be missed; zoom with a shorter segment. Values are relative to digital full scale, not dBm.
