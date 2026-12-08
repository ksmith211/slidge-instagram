"""Private process interface to the experimental mautrix-meta Instagram backend."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any


class MetaBackendError(RuntimeError):
    """The Instagram protocol backend rejected a request or stopped."""


class MetaBackend:
    def __init__(self, executable: str | Path) -> None:
        self.executable = str(executable)
        self._process: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._request_id = 0
        self._reader_task: asyncio.Task[None] | None = None
        self._pending: dict[int, asyncio.Future[dict[str, Any]]] = {}
        self.events: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=1024)

    async def start(self) -> None:
        if self._process is not None:
            raise MetaBackendError("Instagram backend already started")
        self._process = await asyncio.create_subprocess_exec(
            self.executable,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            # Avoid retaining or logging potentially sensitive upstream errors.
            stderr=asyncio.subprocess.DEVNULL,
            limit=16 * 1024 * 1024,
        )
        self._reader_task = asyncio.create_task(self._read_output(self._process))

    async def _read_output(self, process: asyncio.subprocess.Process) -> None:
        assert process.stdout is not None
        failure = MetaBackendError("Instagram backend stopped unexpectedly")
        try:
            while line := await process.stdout.readline():
                message = json.loads(line)
                if not isinstance(message, dict):
                    raise MetaBackendError("Instagram backend returned invalid JSON")
                if "event" in message:
                    try:
                        self.events.put_nowait(message)
                    except asyncio.QueueFull as exc:
                        raise MetaBackendError(
                            "Instagram event queue is full; reconnect required"
                        ) from exc
                else:
                    pending = self._pending.pop(message.get("id"), None)
                    if pending is None:
                        raise MetaBackendError("Instagram backend returned an unexpected response")
                    if not pending.done():
                        pending.set_result(message)
        except asyncio.CancelledError:
            raise
        except (OSError, ValueError, MetaBackendError) as exc:
            failure = MetaBackendError(str(exc))
        finally:
            for pending in self._pending.values():
                if not pending.done():
                    pending.set_exception(failure)
            self._pending.clear()
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass

    async def call(self, method: str, params: dict[str, Any] | None = None) -> Any:
        async with self._lock:
            process = self._process
            if process is None or process.returncode is not None:
                raise MetaBackendError("Instagram backend is not running")
            assert process.stdin is not None
            self._request_id += 1
            request_id = self._request_id
            payload = json.dumps({"id": request_id, "method": method, "params": params or {}})
            future = asyncio.get_running_loop().create_future()
            self._pending[request_id] = future
            try:
                process.stdin.write(payload.encode() + b"\n")
                await process.stdin.drain()
                response = await future
            except (asyncio.CancelledError, OSError, ValueError, MetaBackendError):
                # A cancelled or malformed exchange leaves framing uncertain.
                self._pending.pop(request_id, None)
                future.cancel()
                await self.close()
                raise
            if response.get("error"):
                raise MetaBackendError(response["error"])
            return response.get("result")

    async def next_event(self) -> dict[str, Any]:
        reader = self._reader_task
        if reader is None:
            raise MetaBackendError("Instagram backend is not running")
        if not self.events.empty():
            return self.events.get_nowait()
        receive = asyncio.create_task(self.events.get())
        try:
            done, _ = await asyncio.wait((receive, reader), return_when=asyncio.FIRST_COMPLETED)
            if receive in done:
                return receive.result()
            raise MetaBackendError("Instagram backend stopped while waiting for events")
        finally:
            if not receive.done():
                receive.cancel()
                await asyncio.gather(receive, return_exceptions=True)

    async def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.stdin is not None:
            process.stdin.close()
        if process.returncode is None:
            try:
                await asyncio.wait_for(process.wait(), timeout=2)
            except TimeoutError:
                process.kill()
                await process.wait()
        if self._reader_task is not None:
            await asyncio.gather(self._reader_task, return_exceptions=True)
            self._reader_task = None
