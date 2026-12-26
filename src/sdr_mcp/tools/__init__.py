"""Portmanteau MCP tool registration for sdr-mcp."""

from __future__ import annotations

from fastmcp import FastMCP

from . import agentic, dab, device, gnuradio, online, recording, sensors, spectrum, stations


def register_tools(mcp: FastMCP) -> None:
    """Attach all portmanteau tools to the FastMCP instance."""
    dab.register(mcp)
    sensors.register(mcp)
    device.register(mcp)
    spectrum.register(mcp)
    recording.register(mcp)
    stations.register(mcp)
    online.register(mcp)
    gnuradio.register(mcp)
    agentic.register(mcp)
