from __future__ import annotations

import logging
from collections.abc import Callable

from uvicorn.protocols.http.flow_control import FlowControl

# The file is streamed in bounded chunks rather than read into memory whole, so
# that memory use stays constant for arbitrarily large files.
PATH_SEND_CHUNK_SIZE = 64 * 1024


async def send_path(
    path: str,
    write: Callable[[bytes], None],
    flow: FlowControl,
    is_disconnected: Callable[[], bool],
    logger: logging.Logger,
) -> bool:
    """Stream the file at ``path`` to the client through ``write``.

    Writes are gated on the transport's write flow control, mirroring the
    backpressure applied to regular response bodies.  Returns ``False`` if the
    client went away before the whole file was written, ``True`` otherwise.
    The file is closed before returning in every case, including while waiting
    for a paused transport to become writable again.

    Any failure to read the file is logged and re-raised: the headers may
    already be on the wire, so the caller must end the connection rather than
    attempt a second response.
    """
    try:
        with open(path, "rb") as file:
            while True:
                if flow.write_paused:
                    await flow.drain()
                if is_disconnected():
                    return False
                chunk = file.read(PATH_SEND_CHUNK_SIZE)
                if not chunk:
                    return True
                write(chunk)
    except OSError as exc:
        logger.error("Failed to read file %r for pathsend response: %s", path, exc)
        raise
