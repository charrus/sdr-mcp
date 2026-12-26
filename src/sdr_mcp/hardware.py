"""Process-local, cross-event-loop hardware lease for tools and streaming."""

from __future__ import annotations

import asyncio
import threading
from functools import wraps

hardware_lock = threading.Lock()
recording_active = threading.Event()


def busy_response() -> dict:
    return {
        "success": False,
        "status": "busy",
        "message": "SDR busy: another recording, stream or hardware operation owns the device",
    }


def exclusive(function=None, *, cancel: bool = False):
    """Reject competing operations, retaining the lease until I/O has finished.

    Finite handler operations finish before cancellation releases their lease.
    Long-lived streaming instead receives cancellation and runs its cleanup.
    """

    def decorate(func):
        @wraps(func)
        async def guarded(*args, **kwargs):
            if not hardware_lock.acquire(blocking=False):
                return busy_response()
            task = asyncio.create_task(func(*args, **kwargs))
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError:
                if cancel:
                    task.cancel()
                # Repeated caller cancellation must not abandon an active USB read.
                while not task.done():
                    try:
                        await asyncio.shield(task)
                    except asyncio.CancelledError:
                        continue
                if not task.cancelled():
                    task.exception()
                raise
            finally:
                hardware_lock.release()

        return guarded

    return decorate(function) if function is not None else decorate
