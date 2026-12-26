"""
RTL-SDR Signal Capture Module

Handles RTL-SDR hardware interaction and raw IQ sample acquisition.
"""

import asyncio
import logging
import os

import numpy as np

logger = logging.getLogger(__name__)


def raw_iq_to_complex(data: bytes) -> np.ndarray:
    """Scale interleaved unsigned RTL bytes to complex64 IQ."""
    raw = np.frombuffer(data, dtype=np.uint8).astype(np.float32)
    return ((raw[0::2] - 127.5) + 1j * (raw[1::2] - 127.5)) / 127.5


def read_ppm(driver):
    # pyrtlsdr closes the handle on negative getter results, but ppm is signed.
    if hasattr(type(driver), "dev_p") or "dev_p" in getattr(driver, "__dict__", {}):
        from rtlsdr.rtlsdr import librtlsdr

        if not driver.dev_p or not getattr(driver, "device_opened", True):
            raise RuntimeError("Closed SDR handle")
        return librtlsdr.rtlsdr_get_freq_correction(driver.dev_p)
    return getattr(driver, "freq_correction", None)


def default_ppm() -> int:
    try:
        ppm = int(os.getenv("SDR_MCP_PPM", "0"))
        if -200 <= ppm <= 200:
            return ppm
    except ValueError:
        pass
    logger.warning("Invalid SDR_MCP_PPM; expected -200 to 200, using 0")
    return 0


class SDRCapture:
    """RTL-SDR signal capture and configuration."""

    def __init__(self, device_index: int = 0):
        self.device_index = device_index
        self.serial_number: str | None = None
        self.serial: str | None = None
        self.sdr = None
        self.is_running = False
        self.sample_rate = 2.048e6  # 2.048 MHz
        self.center_freq = 227e6  # 227 MHz (default)
        self.gain = "auto"
        self.freq_correction = default_ppm()

    def apply_ppm(self, ppm: int) -> None:
        if self.sdr is None:
            raise RuntimeError("Initialize the SDR first")
        # librtlsdr can reject reapplying the current correction, including zero.
        try:
            if read_ppm(self.sdr) != ppm:
                self.sdr.freq_correction = ppm
            if read_ppm(self.sdr) != ppm:
                raise RuntimeError("Frequency correction readback mismatch")
            self.freq_correction = ppm
        except Exception:
            driver, self.sdr = self.sdr, None
            if getattr(driver, "device_opened", False):
                driver.close()
            raise

    def resolve_serial(self, serial: str) -> int:
        matches = [d["index"] for d in self.list_devices() if d["serial"] == serial]
        if not serial or len(matches) != 1:
            raise ValueError(f"Expected one RTL-SDR with serial {serial!r}, found {len(matches)}")
        return matches[0]

    async def initialize(self) -> bool:
        """Initialize the RTL-SDR device."""
        try:
            from rtlsdr import RtlSdr

            if self.serial_number is not None:
                self.device_index = self.resolve_serial(self.serial_number)
                self.serial = self.serial_number
                self.sdr = RtlSdr(serial_number=self.serial_number)
            else:
                serials = RtlSdr.get_device_serial_addresses()
                self.serial = serials[self.device_index] if self.device_index < len(serials) else None
                self.sdr = RtlSdr(device_index=self.device_index)

            # Configure device
            self.sdr.sample_rate = self.sample_rate
            self.sdr.center_freq = self.center_freq
            self.sdr.gain = self.gain
            self.apply_ppm(self.freq_correction)

            logger.info(f"RTL-SDR initialized: {self.center_freq / 1e6:.1f} MHz, {self.sample_rate / 1e6:.1f} Msps")
            return True

        except ImportError:
            logger.warning("pyrtlsdr not installed - SDR functionality disabled")
            return False
        except Exception as e:
            await self.close()
            logger.error(f"Failed to initialize RTL-SDR: {e}", exc_info=True)
            return False

    async def set_frequency(self, frequency: float) -> bool:
        """Set the center frequency in Hz."""
        if self.sdr:
            try:
                await asyncio.to_thread(self._set_frequency_sync, frequency)
                logger.info(f"Frequency set to {frequency / 1e6:.1f} MHz")
                return True
            except Exception as e:
                logger.error(f"Failed to set frequency: {e}", exc_info=True)
        return False

    def _set_frequency_sync(self, frequency: float) -> None:
        self.sdr.center_freq = frequency
        self.center_freq = frequency

    async def set_gain(self, gain: str | float) -> bool:
        """Set the gain ('auto' or numeric value)."""
        if self.sdr:
            try:
                await asyncio.to_thread(self._set_gain_sync, gain)
                logger.info(f"Gain set to {gain}")
                return True
            except Exception as e:
                logger.error(f"Failed to set gain: {e}", exc_info=True)
        return False

    def _set_gain_sync(self, gain: str | float) -> None:
        # pyrtlsdr accepts "auto", but manual gain must be numeric.
        driver_gain = "auto" if gain == "auto" else float(gain)
        self.sdr.gain = driver_gain
        self.gain = driver_gain

    async def read_samples(self, num_samples: int = 1024 * 1024) -> np.ndarray | None:
        """Read IQ samples from the SDR without blocking the event loop."""
        if self.sdr:
            try:
                read = asyncio.create_task(asyncio.to_thread(self.sdr.read_samples, num_samples))
                try:
                    return await asyncio.shield(read)
                except asyncio.CancelledError:
                    # A worker thread cannot be cancelled: wait before a caller
                    # closes the dongle or releases its exclusive hardware lease.
                    while not read.done():
                        try:
                            await asyncio.shield(read)
                        except asyncio.CancelledError:
                            continue
                        except Exception:
                            # Cancellation remains the caller-visible result even
                            # if the outstanding USB read ultimately fails.
                            break
                    if not read.cancelled():
                        read.exception()
                    raise
            except Exception as e:
                logger.error(f"Failed to read samples: {e}", exc_info=True)
        return None

    async def read_samples_contiguous(self, num_samples: int, chunk_samples: int = 1 << 18) -> np.ndarray | None:
        """Read a gap-free block of IQ samples (rounded down to a multiple of 256).

        `read_samples` converts every chunk to complex128 before asking for the next one;
        at 2+ Msps that is slow enough for librtlsdr to drop USB data between calls, which
        breaks anything phase-coherent (RDS, digital modes). Here the raw bytes are read
        back to back and converted once at the end.
        """
        if self.sdr:
            try:
                return await asyncio.to_thread(self._read_contiguous_sync, num_samples, chunk_samples)
            except Exception as e:
                logger.error(f"Failed to read samples: {e}", exc_info=True)
        return None

    def _read_contiguous_sync(self, num_samples: int, chunk_samples: int) -> np.ndarray:
        remaining = num_samples // 256 * 2 * 256  # bytes; libusb wants 512-byte multiples
        chunk_bytes = max(chunk_samples // 256, 1) * 2 * 256
        parts = []
        while remaining > 0:
            size = min(remaining, chunk_bytes)
            parts.append(bytes(self.sdr.read_bytes(size)))  # copy: librtlsdr reuses the buffer
            remaining -= size
        return raw_iq_to_complex(b"".join(parts))

    async def close(self):
        """Close the SDR device."""
        if self.sdr:
            try:
                self.sdr.close()
                self.sdr = None
                logger.info("RTL-SDR closed")
            except Exception as e:
                logger.error(f"Error closing SDR: {e}", exc_info=True)

    def get_info(self) -> dict:
        """Get current SDR configuration."""
        return {
            "device_index": self.device_index,
            "serial_number": self.serial_number,
            "center_freq": self.center_freq,
            "sample_rate": self.sample_rate,
            "gain": self.gain,
            "freq_correction": self.freq_correction,
            "available": self.sdr is not None,
        }

    @staticmethod
    def list_devices() -> list[dict]:
        """List available RTL-SDR devices."""
        try:
            from rtlsdr import RtlSdr

            devices = RtlSdr.get_device_serial_addresses()
            return [{"index": idx, "serial": serial} for idx, serial in enumerate(devices)]
        except Exception:
            return []

    @staticmethod
    def is_available() -> bool:
        """Check if RTL-SDR is available."""
        try:
            from rtlsdr import RtlSdr

            devices = RtlSdr.get_device_serial_addresses()
            return len(devices) > 0
        except Exception:
            return False
