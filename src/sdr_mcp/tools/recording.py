"""Portmanteau raw-IQ recording tool."""

from typing import Annotated, Literal

from fastmcp import FastMCP
from pydantic import Field

from ..handlers.recording import handle_recording


async def sdr_recording(
    operation: Literal["start", "status", "stop"],
    recording_id: str | None = None,
    duration_seconds: Annotated[float, Field(strict=True, gt=0, le=120)] = 30.0,
    sample_rate_hz: Annotated[int, Field(strict=True, ge=250000, le=1024000)] = 1024000,
) -> dict:
    """Start/status/stop bounded real raw IQ recording (no mock fallback).

    start returns promptly with recording_id, path, metadata_path and state.
    Poll status until completed/stopped/error; stop requests cooperative shutdown.
    Files are little-endian complex64 (.c64) plus JSON under ~/rf-captures/sdr.
    Start uses the initialized device's current frequency and gain.
    """
    return await handle_recording(operation, recording_id, duration_seconds, sample_rate_hz)


def register(mcp: FastMCP) -> None:
    mcp.tool()(sdr_recording)
