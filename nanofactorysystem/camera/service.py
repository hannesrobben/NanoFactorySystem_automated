##########################################################################
# Copyright (c) 2026 Hannes Robben                                       #
# <hannes.robben@phoenixd.uni-hannover.de>                               #
# This program is free software under the terms of the MIT license.      #
##########################################################################
"""Camera service with one owner of the camera driver (T93, ``docs/design/CAMERA_LIVE.md`` §3).

:class:`CameraService` wraps a :class:`~nanofactorysystem.devices.camera.Camera` and has two modes:

**Direct** (default, no feed): no thread. Every call runs in the caller's thread and makes exactly the
device calls of before (``Camera.container`` / ``Camera.optexpose`` / ``Camera.getimage``), so command
sequences and images do not change.

**Threaded** (after :meth:`CameraService.start_feed`): one camera thread owns the driver. It grabs feed
frames at ``FeedSettings.fps`` and serves requests of other threads (snapshots, exposure optimisation,
settings) between two feed frames; a request is served after at most the current feed frame. Snapshots
always use the *measurement settings* (the exposure set by :meth:`optimise_exposure` / :meth:`apply`), the
feed never changes them (decision C5: the feed exposure follows the measurement exposure by default or is
fixed). The caller blocks until its frame is there, so ``measure()``, the overview and the tools keep their
synchronous semantics.

Subscribers (:meth:`subscribe`) get feed frames through a bounded drop-oldest queue; a slow subscriber
loses frames (``Subscription.dropped``) but never slows the camera thread. A failing driver stops the feed
with a logged error; later snapshots run directly again and raise as before. The camera thread never calls
the controller or the DHM.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from collections import deque
from concurrent.futures import Future
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional, Union

import numpy as np

__all__ = ["CameraService", "FeedSettings", "Frame", "Subscription"]

FEED = "feed"
SNAPSHOT = "snapshot"


@dataclass(frozen=True)
class Frame:
    """ One camera image with its metadata.

    Attributes
    ----------
    image : ndarray
    index : int
        Increasing per service (feed frames and snapshots share the counter).
    time_utc : str
        ISO 8601 time of the grab (UTC, ``Z``).
    monotonic_s : float
        ``time.monotonic()`` of the grab.
    exposure_us : float or None
        Exposure time used (None when not known in direct mode).
    gain : float or None
    kind : {"feed", "snapshot"}
    requested_by : str
        Who asked for a snapshot (``measure``, ``overview``, ``system``, …); empty for feed frames.
    """

    image: np.ndarray
    index: int
    time_utc: str
    monotonic_s: float
    exposure_us: Optional[float]
    gain: Optional[float]
    kind: str
    requested_by: str = ""


@dataclass(frozen=True)
class FeedSettings:
    """ Settings of the live feed (design §3, decisions C1, C3, C5).

    Parameters
    ----------
    fps : float
        Requested frame rate (default 5); the camera limits it by the exposure.
    exposure : "follow" or float
        ``"follow"`` uses the measurement exposure (default); a number is a fixed feed exposure in µs,
        e.g. when the laser light saturates the image during printing.
    downscale : int
        Keep every n-th pixel of feed frames for subscribers (1 = full AOI).
    """

    fps: float = 5.0
    exposure: Union[str, float] = "follow"
    downscale: int = 1

    def __post_init__(self):
        if not self.fps > 0:
            raise ValueError("FeedSettings.fps must be positive.")
        if self.exposure != "follow" and not float(self.exposure) > 0:
            raise ValueError("FeedSettings.exposure must be 'follow' or a positive time in µs.")
        if int(self.downscale) < 1:
            raise ValueError("FeedSettings.downscale must be >= 1.")


class Subscription:
    """ Feed frames for one consumer (bounded queue, drop-oldest, optional rate limit).

    Iterate over it, or call :meth:`get`; :meth:`close` ends it.
    """

    def __init__(self, service: "CameraService", max_fps: Optional[float], queue_size: int):
        self._service = service
        self._interval = 1.0 / max_fps if max_fps else 0.0
        self._frames: deque = deque(maxlen=max(int(queue_size), 1))
        self._condition = threading.Condition()
        self._last = -float("inf")
        self.dropped = 0
        self.closed = False

    def _offer(self, frame: Frame) -> None:
        with self._condition:
            if self.closed:
                return
            if frame.monotonic_s - self._last < self._interval:
                self.dropped += 1
                return
            if len(self._frames) == self._frames.maxlen:
                self.dropped += 1
            self._frames.append(frame)
            self._last = frame.monotonic_s
            self._condition.notify_all()

    def get(self, timeout: Optional[float] = None) -> Optional[Frame]:
        """ The oldest queued frame; None after ``timeout`` seconds or when closed. """

        with self._condition:
            if not self._frames and not self.closed:
                self._condition.wait(timeout)
            return self._frames.popleft() if self._frames else None

    def __iter__(self):
        while not self.closed:
            frame = self.get(timeout=0.5)
            if frame is not None:
                yield frame

    def close(self) -> None:
        """ End the subscription. """

        with self._condition:
            self.closed = True
            self._condition.notify_all()
        self._service._unsubscribe(self)


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, tz=timezone.utc).isoformat(timespec="microseconds").replace(
        "+00:00", "Z")


class CameraService:
    """ The single owner of the camera driver (T93).

    Parameters
    ----------
    camera : Camera
        Opened camera facade (``nanofactorysystem.devices.camera.Camera``).
    clock : callable, optional
        Returns the current time in seconds since the epoch for ``Frame.time_utc`` (default ``time.time``;
        a backend may pass its virtual clock).
    logger : logging.Logger, optional
    """

    def __init__(self, camera, *, clock: Optional[Callable[[], float]] = None,
                 logger: Optional[logging.Logger] = None):
        self.camera = camera
        self.clock = clock or time.time
        self.log = logger or logging.getLogger(__name__)
        self._index = 0
        self._index_lock = threading.Lock()
        self._latest: Optional[Frame] = None
        self._subscribers: list[Subscription] = []
        self._sub_lock = threading.Lock()
        self._requests: "queue.Queue[tuple[Callable[[], Any], Future]]" = queue.Queue()
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._feed: Optional[FeedSettings] = None
        self._measurement_exposure: Optional[float] = None
        self._device_exposure: Optional[float] = None
        self.feed_error: Optional[BaseException] = None

    # ------------------------------------------------------------------ state
    @property
    def mode(self) -> str:
        """ ``"direct"`` or ``"threaded"``. """

        return "threaded" if self._thread is not None and self._thread.is_alive() else "direct"

    @property
    def feed_settings(self) -> Optional[FeedSettings]:
        return self._feed if self.mode == "threaded" else None

    def latest(self) -> Optional[Frame]:
        """ The most recent frame (feed frame or snapshot), or None. """

        return self._latest

    def _next_index(self) -> int:
        with self._index_lock:
            self._index += 1
            return self._index

    def _frame(self, image, kind: str, requested_by: str, exposure: Optional[float]) -> Frame:
        frame = Frame(np.asarray(image), self._next_index(), _utc(self.clock()), time.monotonic(),
                      None if exposure is None else float(exposure), None, kind, requested_by)
        self._latest = frame
        return frame

    # --------------------------------------------------------------- dispatch
    def _call(self, function: Callable[[], Any]) -> Any:
        """ Run ``function`` on the driver: directly, or in the camera thread (blocking until done). """

        if self.mode == "direct" or threading.current_thread() is self._thread:
            return function()
        return self._wait(self._submit(function), None)

    def _submit(self, function: Callable[[], Any]) -> Future:
        future: Future = Future()
        future.function = function  # run here if the camera thread ends before serving it
        self._requests.put((function, future))
        return future

    def _wait(self, future: Future, timeout_s: Optional[float]) -> Any:
        """ Wait for a queued request; run it here if the camera thread ended before serving it. """

        deadline = None if timeout_s is None else time.monotonic() + timeout_s
        while True:
            try:
                return future.result(timeout=0.05)
            except TimeoutError:
                pass
            thread = self._thread
            if (thread is None or not thread.is_alive()) and future.set_running_or_notify_cancel():
                try:
                    future.set_result(future.function())
                except BaseException as error:
                    future.set_exception(error)
                return future.result()
            if deadline is not None and time.monotonic() > deadline:
                future.cancel()
                raise TimeoutError("The camera thread did not serve the request in time.")

    def _measurement(self) -> None:
        """ In the camera thread: set the measurement exposure before a request. """

        if self._measurement_exposure is not None and self._device_exposure != self._measurement_exposure:
            self.camera.device["ExposureTime"] = self._measurement_exposure
            self._device_exposure = self._measurement_exposure

    # ------------------------------------------------------- measurement path
    def container(self, loc=None, requested_by: str = ""):
        """ A camera image as ``ImageContainer`` with location ``loc`` (what ``System.getimage()`` returns).

        Direct mode: exactly ``Camera.container(loc=loc)``. Threaded mode: the image is grabbed by the camera
        thread with the measurement settings, the container is built in the caller's thread.
        """

        if self.mode == "direct":
            container = self.camera.container(loc=loc)
            self._frame(container.img if hasattr(container, "img") else container["meas/image.png"],
                        SNAPSHOT, requested_by, self._measurement_exposure)
            return container
        frame = self.snapshot(requested_by=requested_by)
        return self.camera.container(loc=loc, img=frame.image)

    def snapshot(self, settings: Optional[dict] = None, timeout_s: Optional[float] = None,
                 requested_by: str = "") -> Frame:
        """ One image with the measurement settings (``settings`` override them for this image only).

        Parameters
        ----------
        settings : dict, optional
            Device settings (e.g. ``{"ExposureTime": 5000}``) applied for this image and restored afterwards.
        timeout_s : float, optional
            Threaded mode: wait at most this long for the camera thread (``TimeoutError``).
        requested_by : str
        """

        def grab():
            previous = {}
            if self.mode == "threaded":
                self._measurement()
            for key, value in (settings or {}).items():
                previous[key] = self.camera.device[key]
                self.camera.device[key] = value
            try:
                image = self.camera.getimage()
                exposure = (settings or {}).get("ExposureTime", self._measurement_exposure)
            finally:
                for key, value in previous.items():
                    self.camera.device[key] = value
                if "ExposureTime" in previous:
                    self._device_exposure = previous["ExposureTime"]
            return self._frame(image, SNAPSHOT, requested_by, exposure)

        if self.mode == "direct" or threading.current_thread() is self._thread:
            return grab()
        return self._wait(self._submit(grab), timeout_s)

    def optimise_exposure(self, level: int = 127):
        """ Optimise and set the measurement exposure; returns ``(image, exposure_us)`` as ``Camera.optexpose``. """

        def run():
            image, exposure = self.camera.optexpose(level)
            self._measurement_exposure = float(exposure)
            self._device_exposure = float(exposure)
            return image, exposure

        return self._call(run)

    def apply(self, settings: dict) -> None:
        """ Set measurement settings on the device (exposure, AOI, gain, …). """

        def run():
            for key, value in settings.items():
                self.camera.device[key] = value
            if "ExposureTime" in settings:
                self._measurement_exposure = float(settings["ExposureTime"])
                self._device_exposure = self._measurement_exposure

        self._call(run)

    def get(self, key: str):
        """ Read one device property (through the camera thread when the feed runs). """

        return self._call(lambda: self.camera.device[key])

    # ------------------------------------------------------------------- feed
    def start_feed(self, settings: Optional[FeedSettings] = None) -> None:
        """ Start the camera thread with a live feed (threaded mode). """

        if self.mode == "threaded":
            raise RuntimeError("The camera feed is already running.")
        settings = settings or FeedSettings()
        if self._measurement_exposure is None:
            self._measurement_exposure = float(self.camera.device["ExposureTime"])
        self._device_exposure = self._measurement_exposure
        self._feed = settings
        self._stop.clear()
        self.feed_error = None
        self._thread = threading.Thread(target=self._run, name="camera-service", daemon=True)
        self._thread.start()
        self.log.info(f"Camera feed started ({settings.fps:g} fps, exposure {settings.exposure}).")

    def stop_feed(self, timeout_s: Optional[float] = None) -> None:
        """ Stop the feed and join the camera thread; afterwards the service runs directly again.

        ``timeout_s`` defaults to two frame periods plus twice the exposure plus 1 s.
        """

        thread = self._thread
        if thread is None:
            return
        self._stop.set()
        if timeout_s is None:
            exposure_s = (self._device_exposure or 0.0) * 1e-6
            timeout_s = 2.0 / self._feed.fps + 2.0 * exposure_s + 1.0
        thread.join(timeout_s)
        if thread.is_alive():
            self.log.error(f"Camera thread did not stop within {timeout_s:.1f} s.")
            return
        self._thread = None
        self.log.info("Camera feed stopped.")

    def subscribe(self, max_fps: Optional[float] = None, queue_size: int = 8) -> Subscription:
        """ Feed frames for one consumer; see :class:`Subscription`. """

        subscription = Subscription(self, max_fps, queue_size)
        with self._sub_lock:
            self._subscribers.append(subscription)
        return subscription

    def _unsubscribe(self, subscription: Subscription) -> None:
        with self._sub_lock:
            if subscription in self._subscribers:
                self._subscribers.remove(subscription)

    def _publish(self, frame: Frame) -> None:
        with self._sub_lock:
            subscribers = list(self._subscribers)
        for subscription in subscribers:
            subscription._offer(frame)

    def _serve_requests(self, timeout: float) -> None:
        """ Serve every pending request; wait up to ``timeout`` for the first one. """

        try:
            function, future = self._requests.get(timeout=max(timeout, 0.0))
        except queue.Empty:
            return
        while True:
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(function())
                except BaseException as error:  # the caller gets the error
                    future.set_exception(error)
            try:
                function, future = self._requests.get_nowait()
            except queue.Empty:
                return

    def _run(self) -> None:
        settings = self._feed
        period = 1.0 / settings.fps
        step = int(settings.downscale)
        next_time = time.monotonic()
        try:
            while not self._stop.is_set():
                self._serve_requests(next_time - time.monotonic())
                if self._stop.is_set():
                    break
                if time.monotonic() < next_time:
                    continue
                exposure = self._measurement_exposure if settings.exposure == "follow" else float(settings.exposure)
                if exposure is not None and exposure != self._device_exposure:
                    self.camera.device["ExposureTime"] = exposure
                    self._device_exposure = exposure
                image = self.camera.getimage()
                if step > 1:
                    image = np.asarray(image)[::step, ::step]
                self._publish(self._frame(image, FEED, "", exposure))
                next_time = max(next_time + period, time.monotonic())
        except BaseException as error:  # a failing driver stops the feed, not the print
            self.feed_error = error
            self.log.error(f"Camera feed stopped by an error: {error!r}")
        finally:
            self._finish()

    def _finish(self) -> None:
        """ In the camera thread before it ends: serve what is queued, restore the measurement exposure. """

        try:
            if self.feed_error is None:
                self._measurement()
        except BaseException as error:
            self.log.error(f"Could not restore the measurement exposure: {error!r}")
        while True:
            try:
                function, future = self._requests.get_nowait()
            except queue.Empty:
                break
            if future.set_running_or_notify_cancel():
                try:
                    future.set_result(function())
                except BaseException as error:
                    future.set_exception(error)
        with self._sub_lock:
            subscribers = list(self._subscribers)
        for subscription in subscribers:
            with subscription._condition:
                subscription._condition.notify_all()

    def close(self) -> None:
        """ Stop the feed (if any) and end all subscriptions; the camera itself is closed by its owner. """

        self.stop_feed()
        with self._sub_lock:
            subscribers = list(self._subscribers)
        for subscription in subscribers:
            subscription.close()
