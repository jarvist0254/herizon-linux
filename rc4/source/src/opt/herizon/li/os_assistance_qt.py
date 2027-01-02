"""Bounded bridge for invoking UI-owned callbacks on the Qt application thread."""

from __future__ import annotations

import math
import threading
from typing import Callable

from PySide6.QtCore import QCoreApplication, QObject, Qt, QThread, Signal, Slot


class QtCallTimeout(TimeoutError):
    """A worker stopped waiting; the callback may or may not have started."""

    def __init__(self, *, callback_started: bool) -> None:
        self.callback_started = callback_started
        if callback_started:
            message = "Qt callback exceeded its deadline; outcome is uncertain"
        else:
            message = "Qt callback was not dispatched before its deadline"
        super().__init__(message)


class QtCallQueueFull(RuntimeError):
    """The bridge already has its maximum number of outstanding worker calls."""


class _Invocation:
    __slots__ = ("callback", "completed", "error", "result", "state")

    def __init__(self, callback: Callable[[], object]) -> None:
        self.callback = callback
        self.completed = threading.Event()
        self.error: BaseException | None = None
        self.result: object = None
        self.state = "queued"


class QtCallBridge(QObject):
    """Invoke callbacks on the constructing QCoreApplication thread.

    Calls made on that thread are direct. Worker calls are posted to the Qt
    event queue and synchronously wait for at most 15 seconds. A timeout while
    queued abandons the request so later event delivery cannot perform it.
    A timeout after callback entry reports ``callback_started=True``; the
    running callback cannot be cancelled and is never retried.
    """

    _dispatch = Signal(object)
    MAX_WAITING_INVOCATIONS = 8
    MAX_TIMEOUT_SECONDS = 15.0

    def __new__(cls):
        if QCoreApplication.instance() is None:
            raise RuntimeError("QtCallBridge requires a QCoreApplication")
        is_main_thread = getattr(QThread, "isMainThread", None)
        if not callable(is_main_thread):
            raise RuntimeError("QtCallBridge requires Qt with QThread.isMainThread support")
        if not is_main_thread():
            raise RuntimeError("QtCallBridge must be constructed on the application thread")
        return super().__new__(cls)

    def __init__(self) -> None:
        app = QCoreApplication.instance()
        if app is None:
            raise RuntimeError("QtCallBridge requires a QCoreApplication")
        super().__init__()
        self._app = app
        self._lock = threading.Lock()
        self._stopped = False
        self._next_id = 1
        self._requests: dict[int, _Invocation] = {}
        self._dispatch.connect(self._deliver, Qt.ConnectionType.QueuedConnection)

    def call(self, callback: Callable[[], object], *, timeout: float = 15.0) -> object:
        if not callable(callback):
            raise TypeError("callback must be callable")
        if type(timeout) not in {int, float}:
            raise ValueError("timeout must be positive and at most 15 seconds")
        if timeout <= 0 or timeout > self.MAX_TIMEOUT_SECONDS or not math.isfinite(timeout):
            raise ValueError("timeout must be positive and at most 15 seconds")

        if QThread.isMainThread():
            with self._lock:
                if self._stopped:
                    raise RuntimeError("QtCallBridge is stopped")
            return callback()

        invocation = _Invocation(callback)
        with self._lock:
            if self._stopped:
                raise RuntimeError("QtCallBridge is stopped")
            if len(self._requests) >= self.MAX_WAITING_INVOCATIONS:
                raise QtCallQueueFull("QtCallBridge waiting queue is full")
            request_id = self._next_id
            self._next_id += 1
            self._requests[request_id] = invocation

        try:
            self._dispatch.emit((request_id, invocation))
        except RuntimeError:
            with self._lock:
                self._requests.pop(request_id, None)
            raise RuntimeError("QtCallBridge could not queue the callback") from None

        if not invocation.completed.wait(float(timeout)):
            with self._lock:
                if invocation.state == "done":
                    pass
                elif invocation.state == "cancelled":
                    raise RuntimeError("QtCallBridge stopped before callback dispatch")
                elif invocation.state == "queued":
                    invocation.state = "abandoned"
                    raise QtCallTimeout(callback_started=False)
                elif invocation.state == "running":
                    raise QtCallTimeout(callback_started=True)

        with self._lock:
            if invocation.state == "cancelled":
                raise RuntimeError("QtCallBridge stopped before callback dispatch")
            if invocation.state != "done":
                raise RuntimeError("QtCallBridge invocation reached an invalid state")
            error = invocation.error
            result = invocation.result
        if error is not None:
            raise error
        return result

    def stop(self) -> None:
        """Reject future calls and cancel queued, not-yet-started invocations."""
        with self._lock:
            if self._stopped:
                return
            self._stopped = True
            for invocation in self._requests.values():
                if invocation.state == "queued":
                    invocation.state = "cancelled"
                    invocation.completed.set()

    @Slot(object)
    def _deliver(self, message: object) -> None:
        if type(message) is not tuple or len(message) != 2:
            return
        request_id, invocation = message
        if type(request_id) is not int or not isinstance(invocation, _Invocation):
            return
        with self._lock:
            current = self._requests.get(request_id)
            if current is not invocation:
                return
            if self._stopped or invocation.state in {"abandoned", "cancelled"}:
                invocation.state = "cancelled"
                self._requests.pop(request_id, None)
                invocation.completed.set()
                return
            if invocation.state != "queued":
                self._requests.pop(request_id, None)
                invocation.completed.set()
                return
            invocation.state = "running"

        try:
            result = invocation.callback()
        except BaseException as exc:
            error = exc
            result = None
        else:
            error = None

        with self._lock:
            invocation.result = result
            invocation.error = error
            invocation.state = "done"
            self._requests.pop(request_id, None)
            invocation.completed.set()
