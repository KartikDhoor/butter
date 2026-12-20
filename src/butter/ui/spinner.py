"""Elapsed-time spinner for in-flight provider calls (Session 5.4)."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from rich.console import Console
from rich.status import Status


class ElapsedSpinner:
    """Background spinner showing elapsed seconds while waiting on the model."""

    def __init__(
        self,
        console: Console,
        label: str = "Thinking",
        interval: float = 0.1,
        enabled: bool | None = None,
        on_tick: Callable[[float], None] | None = None,
    ) -> None:
        self.console = console
        self.label = label
        self.interval = max(0.02, interval)
        self.enabled = console.is_terminal if enabled is None else enabled
        self.on_tick = on_tick
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._status: Status | None = None
        self._start_time: float = 0.0
        self.tick_count: int = 0

    @property
    def is_running(self) -> bool:
        """Return True while the spinner thread is active."""
        with self._lock:
            return self._thread is not None and self._thread.is_alive()

    def start(self, label: str | None = None) -> None:
        """Start the spinner thread if enabled and not already running."""
        if not self.enabled:
            return
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            if label is not None:
                self.label = label
            self._start_time = time.monotonic()
            self._stop_event.clear()
            status = Status(
                f"{self.label}... 0.0s",
                console=self.console,
                spinner="dots",
            )
            self._status = status
            status.start()
            thread = threading.Thread(
                target=self._run,
                name="butter-spinner",
                daemon=True,
            )
            self._thread = thread
            thread.start()

    def _run(self) -> None:
        """Update elapsed time every interval until stopped."""
        while not self._stop_event.wait(self.interval):
            elapsed = time.monotonic() - self._start_time
            with self._lock:
                status = self._status
                if status is None or self._stop_event.is_set():
                    break
                status.update(f"{self.label}... {elapsed:.1f}s")
                self.tick_count += 1
            if self.on_tick is not None:
                self.on_tick(elapsed)

    def stop(self) -> None:
        """Stop the spinner thread and clear the status line cleanly."""
        with self._lock:
            self._stop_event.set()
            thread = self._thread
            status = self._status
            self._thread = None
            self._status = None
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=1.0)
        if status is not None:
            status.stop()
