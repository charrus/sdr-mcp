"""Raw IQ recording business logic (never enables or initializes mock capture)."""

from ..recording import RecordingManager
from . import state

manager = RecordingManager()


async def handle_recording(
    operation: str,
    recording_id: str | None = None,
    duration_seconds: float = 30.0,
    sample_rate_hz: int = 1024000,
) -> dict:
    """Dispatch recording operations."""
    if operation == "start":
        if state._mock_mode is True:
            return {"success": False, "message": "Mock mode must be disabled for recording"}
        return manager.start(state._sdr_capture, duration_seconds, sample_rate_hz)
    if operation == "status":
        return manager.status(recording_id)
    if operation == "stop":
        return manager.stop(recording_id)
    return {
        "success": False,
        "message": f"Unknown operation: {operation}",
        "valid_operations": ["start", "status", "stop"],
    }
