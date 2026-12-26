"""Lightweight FM mono demodulation from IQ samples (for WebSocket audio)."""

from __future__ import annotations

import numpy as np
from scipy import signal


class StreamingFM:
    """Continuous UK broadcast FM, centred on the tuned frequency."""

    def __init__(self, rate: float):
        self.step = max(1, int(rate // 256000))
        self.rate = rate / self.step
        self.rf = signal.butter(8, min(93000, rate * 0.44), fs=rate, output="sos")
        self.rf_state = np.zeros((len(self.rf), 2), complex)
        self.af = signal.butter(8, [45, 14000], "bandpass", fs=self.rate, output="sos")
        self.af_state = np.zeros((len(self.af), 2))
        self.pole = np.exp(-1 / (50e-6 * self.rate))
        self.de_state = np.zeros(1)
        self.offset = 0
        self.previous = 0j
        self.tick = 0.0
        self.last = 0.0

    def process(self, iq: np.ndarray) -> np.ndarray:
        # Isolate the station before the nonlinear FM discriminator.
        filtered, self.rf_state = signal.sosfilt(self.rf, iq, zi=self.rf_state)
        channel = filtered[self.offset :: self.step]
        self.offset = (self.offset - len(iq)) % self.step
        if not channel.size:
            return np.empty(0, dtype="<f4")
        phase = np.angle(channel * np.conj(np.r_[self.previous, channel[:-1]]))
        self.previous = channel[-1]
        audio, self.af_state = signal.sosfilt(self.af, phase * (self.rate / (2 * np.pi * 75000)), zi=self.af_state)
        audio, self.de_state = signal.lfilter([1 - self.pole], [1, -self.pole], audio, zi=self.de_state)
        # Carry fractional output timing and the interpolation boundary across reads.
        span = len(audio) * 48000
        ticks = np.arange(self.tick, span, self.rate)
        self.tick += len(ticks) * self.rate - span
        pcm = np.interp(ticks / 48000, np.arange(len(audio) + 1), np.r_[self.last, audio])
        self.last = audio[-1]
        return np.clip(pcm, -1, 1).astype("<f4")


def demod_fm_mono(
    iq: np.ndarray,
    sample_rate: float,
    audio_rate: float = 48_000.0,
    deviation_hz: float = 75_000.0,
) -> np.ndarray:
    """Return mono float32 PCM in [-1, 1] from complex IQ."""
    if iq is None or len(iq) < 8:
        return np.array([], dtype=np.float32)

    samples = np.asarray(iq, dtype=np.complex64)
    phase = np.angle(samples[1:] * np.conj(samples[:-1]))
    quad_gain = sample_rate / (2.0 * np.pi * deviation_hz)
    demod = (phase * quad_gain).astype(np.float64)

    cutoff = min(15_000.0, audio_rate * 0.45)
    sos = signal.butter(4, cutoff, btype="low", fs=sample_rate, output="sos")
    filtered = signal.sosfilt(sos, demod)

    target_len = max(1, int(len(filtered) * audio_rate / sample_rate))
    audio = signal.resample(filtered, target_len).astype(np.float32)
    peak = float(np.max(np.abs(audio))) or 1.0
    return np.clip(audio / peak * 0.85, -1.0, 1.0)
