"""Portmanteau MCP tool registration for sdr-mcp."""

from __future__ import annotations

from fastmcp import FastMCP

from . import agentic, dab, device, gnuradio, iq, online, recording, satellite, sensors, spectrum, sstv, stations


def register_tools(mcp: FastMCP) -> None:
    """Attach all portmanteau tools to the FastMCP instance."""
    dab.register(mcp)
    sensors.register(mcp)
    satellite.register(mcp)
    sstv.register_sstv(mcp)
    device.register(mcp)
    spectrum.register(mcp)
    recording.register(mcp)
    iq.register(mcp)
    stations.register(mcp)
    online.register(mcp)
    gnuradio.register(mcp)
    agentic.register(mcp)
