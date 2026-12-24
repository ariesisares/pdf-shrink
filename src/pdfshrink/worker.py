"""Runs compression in a child process.

A separate process keeps the window responsive, lets a huge or malformed PDF
fail without taking the app down, and makes cancelling reliable.
"""

from __future__ import annotations

import multiprocessing as mp
import shutil
import time
from pathlib import Path

from .engine import Options

_ctx = mp.get_context("spawn")
GRACE_SECONDS = 4


class _Cancelled(Exception):
    pass


def _run(conn, cancel, source: str, out_dir: str | None, options: Options) -> None:
    from .engine import CompressError, PasswordNeeded, SignedDocument, compress

    last = 0.0

    def progress(fraction: float, label: str) -> None:
        nonlocal last
        if cancel.is_set():
            raise _Cancelled
        now = time.monotonic()
        if now - last > 0.05 or fraction >= 1:
            last = now
            conn.send(("progress", fraction, label))

    try:
        conn.send(("done", compress(source, out_dir, options, progress)))
    except _Cancelled:
        conn.send(("cancelled",))
    except PasswordNeeded as e:
        conn.send(("password", str(e)))
    except SignedDocument as e:
        conn.send(("signed", str(e)))
    except CompressError as e:
        conn.send(("error", str(e)))
    except MemoryError:
        conn.send(("error", "Not enough memory for this file"))
    except OSError as e:
        conn.send(("error", e.strerror or str(e)))
    except Exception as e:
        conn.send(("error", f"Unexpected problem: {type(e).__name__}: {e}"))
    finally:
        conn.close()


class Job:
    """One compression in progress. Call `poll` regularly from the UI thread."""

    def __init__(self, source: Path, out_dir: Path | None, options: Options):
        self._folder = Path(out_dir) if out_dir else source.parent
        self._conn, child = _ctx.Pipe(duplex=False)
        self._cancel = _ctx.Event()
        self._deadline: float | None = None
        self._proc = _ctx.Process(
            target=_run, daemon=True,
            args=(child, self._cancel, str(source), str(out_dir) if out_dir else None, options),
        )
        self._proc.start()
        child.close()

    def cancel(self) -> None:
        if self._deadline is None:
            self._cancel.set()
            self._deadline = time.monotonic() + GRACE_SECONDS

    def poll(self) -> list[tuple]:
        """Messages since the last call; the final one is never 'progress'."""
        messages: list[tuple] = []
        try:
            while self._conn.poll():
                messages.append(self._conn.recv())
        except (EOFError, OSError):
            if not messages or messages[-1][0] == "progress":
                self._cleanup()
                stopped = self._deadline is not None
                messages.append(
                    ("cancelled",) if stopped
                    else ("error", "Compression stopped unexpectedly. The file may be too large")
                )
        if self._deadline and time.monotonic() > self._deadline and self._proc.is_alive():
            self._proc.kill()
        return messages

    def stop_now(self) -> None:
        self.cancel()
        self._proc.join(GRACE_SECONDS)
        if self._proc.is_alive():
            self._proc.kill()
            self._proc.join(2)
        self._cleanup()

    def _cleanup(self) -> None:
        self._proc.join(2)
        for leftover in self._folder.glob(f".pdfshrink-{self._proc.pid}-*"):
            shutil.rmtree(leftover, ignore_errors=True)
