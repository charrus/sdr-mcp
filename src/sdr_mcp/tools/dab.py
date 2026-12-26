from typing import Literal

from fastmcp import FastMCP

from ..handlers.dab import control


async def sdr_dab(
    operation: Literal["channels", "scan", "start", "status", "stop"],
    channel: str = "12B",
    station: str = "",
    gain_db: float = 49.6,
) -> dict:
    """Real DAB radio. channels lists Band III blocks; scan lists received stations on one block. start takes an exact station label (spacing ignored) or hex service ID and returns a single-listener MP3 URL. Use status for signal/errors and stop to release the tuner. Example: 12B, BBC World Service."""
    return await control(operation, channel.strip().upper(), station.strip(), gain_db)


def register(mcp: FastMCP) -> None:
    mcp.tool()(sdr_dab)
