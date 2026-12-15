from __future__ import annotations

import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import threading
import time

import pytest
from PySide6.QtCore import QThread
from PySide6.QtWidgets import QApplication

from li.os_assistance_qt import QtCallBridge, QtCallQueueFull, QtCallTimeout


APP = QApplication.instance() or QApplication([])


def _pump_until(predicate, timeout=1.0):
    deadline = time.monotonic() + timeout
    while not predicate() and time.monotonic() < deadline:
        APP.processEvents()
        time.sleep(0.001)
    APP.processEvents()
    assert predicate(), "Qt event did not complete before test deadline"


def test_main_thread_calls_execute_directly_and_return_value():
    bridge = QtCallBridge()
    main_thread = QThread.currentThread()
    result = bridge.call(lambda: (QThread.currentThread() == main_thread, 42))
    assert result == (True, 42)


def test_worker_callback_runs_once_on_qt_main_thread():
    bridge = QtCallBridge()
    main_thread = APP.thread()
    result = {}
    done = threading.Event()
    calls = []

    def worker():
        try:
            result["value"] = bridge.call(lambda: (calls.append(1), QThread.currentThread() == main_thread)[1])
        except BaseException as exc:
            result["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=worker)
    thread.start()
    _pump_until(done.is_set)
    thread.join()
    assert result == {"value": True}
    assert calls == [1]


def test_callback_errors_propagate_to_worker_without_logging_or_retry(caplog):
    bridge = QtCallBridge()
    result = {}
    done = threading.Event()
    calls = []

    def worker():
        def callback():
            calls.append(1)
            raise ValueError("fixture error")

        try:
            bridge.call(callback)
        except BaseException as exc:
            result["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=worker)
    thread.start()
    _pump_until(done.is_set)
    thread.join()
    assert isinstance(result.get("error"), ValueError)
    assert str(result["error"]) == "fixture error"
    assert calls == [1]
    assert caplog.records == []


def test_queued_timeout_abandons_callback_before_late_event_delivery():
    bridge = QtCallBridge()
    result = {}
    calls = []
    started = threading.Event()

    def worker():
        started.set()
        try:
            bridge.call(lambda: calls.append(1), timeout=0.03)
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=worker)
    thread.start()
    assert started.wait(0.5)
    thread.join(0.5)  # Deliberately do not pump Qt until the call has expired.
    assert not thread.is_alive()
    assert isinstance(result.get("error"), QtCallTimeout)
    assert result["error"].callback_started is False
    APP.processEvents()
    assert calls == []


def test_running_callback_timeout_is_uncertain_and_is_never_retried():
    bridge = QtCallBridge()
    result = {}
    calls = []
    entered = threading.Event()

    def callback():
        calls.append(1)
        entered.set()
        time.sleep(0.35)
        return "finished after caller deadline"

    def worker():
        try:
            result["value"] = bridge.call(callback, timeout=0.15)
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 1.0
    while not bridge._requests and time.monotonic() < deadline:
        time.sleep(0.001)
    assert bridge._requests
    APP.processEvents()
    assert entered.is_set()
    thread.join(1.0)
    assert not thread.is_alive()
    assert isinstance(result.get("error"), QtCallTimeout)
    assert result["error"].callback_started is True
    assert calls == [1]


def test_stop_rejects_queued_work_and_future_calls_without_running_callback():
    bridge = QtCallBridge()
    result = {}
    calls = []
    done = threading.Event()

    def worker():
        try:
            bridge.call(lambda: calls.append(1), timeout=5.0)
        except BaseException as exc:
            result["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=worker)
    thread.start()
    time.sleep(0.01)
    bridge.stop()
    assert done.wait(0.5)
    thread.join()
    APP.processEvents()
    assert calls == []
    assert isinstance(result.get("error"), RuntimeError)
    with pytest.raises(RuntimeError):
        bridge.call(lambda: None)


def test_bridge_rejects_construction_outside_application_thread():
    result = {}
    done = threading.Event()

    def construct():
        try:
            QtCallBridge()
        except BaseException as exc:
            result["error"] = exc
        finally:
            done.set()

    thread = threading.Thread(target=construct)
    thread.start()
    assert done.wait(0.5)
    thread.join()
    assert isinstance(result.get("error"), RuntimeError)
    assert str(result["error"]) == "QtCallBridge must be constructed on the application thread"


def test_waiting_queue_is_bounded_to_eight_invocations():
    bridge = QtCallBridge()
    ready = threading.Barrier(9)
    outcomes = []
    threads = []
    executed = []

    def worker(index):
        ready.wait()
        try:
            bridge.call(lambda: (executed.append(index), index)[1], timeout=5.0)
            outcomes.append((index, "returned"))
        except BaseException as exc:
            outcomes.append((index, exc))

    for index in range(9):
        thread = threading.Thread(target=worker, args=(index,))
        thread.start()
        threads.append(thread)
    deadline = time.monotonic() + 0.5
    while len(outcomes) < 1 and time.monotonic() < deadline:
        time.sleep(0.002)
    assert sum(isinstance(value, QtCallQueueFull) for _, value in outcomes) == 1
    bridge.stop()
    for thread in threads:
        thread.join(0.5)
    assert all(not thread.is_alive() for thread in threads)
    assert len(outcomes) == 9
    assert executed == []
    APP.processEvents()
    assert executed == []


@pytest.mark.parametrize("timeout", [0, -1, 16])
def test_timeout_must_be_positive_and_at_most_fifteen_seconds(timeout):
    bridge = QtCallBridge()
    with pytest.raises(ValueError):
        bridge.call(lambda: None, timeout=timeout)


def test_bridge_remains_usable_and_never_duplicates_after_running_timeout():
    bridge = QtCallBridge()
    calls = []

    def slow_callback():
        calls.append(1)
        time.sleep(0.12)
        return "slow"

    def fast_callback():
        calls.append("fast")
        return "fast"

    result = {}

    def slow_worker():
        try:
            result["value"] = bridge.call(slow_callback, timeout=0.045)
        except BaseException as exc:
            result["error"] = exc

    thread = threading.Thread(target=slow_worker)
    thread.start()
    deadline = time.monotonic() + 0.5
    while not bridge._requests and time.monotonic() < deadline:
        time.sleep(0.001)
    APP.processEvents()  # Callback runs for ~120ms on the main thread; caller times out meanwhile.
    thread.join(0.5)
    assert not thread.is_alive()
    assert isinstance(result.get("error"), QtCallTimeout)
    assert result["error"].callback_started is True

    # The same bridge must stay responsive for a later caller, and the timed-out
    # callback is never converted into a duplicate retry.
    assert bridge.call(fast_callback) == "fast"
    assert calls == [1, "fast"]
