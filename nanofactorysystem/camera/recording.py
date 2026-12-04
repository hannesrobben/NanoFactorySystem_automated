""" Recording of the print process from the camera feed (T94, design ``docs/design/CAMERA_LIVE.md``).

A :class:`Recorder` subscribes to the live feed of the camera service (T93 / T95) and writes every frame it
receives into one file next to the experiment file, on its own thread:

* ``mp4`` (default): ``cv2.VideoWriter`` with the codec ``mp4v``; ``avc1`` (H.264, QuickSync on the Work-PC)
  is tried when asked for and replaced by ``mp4v`` with a warning when OpenCV cannot open it. Frames are
  written as 8-bit grey (16-bit frames are divided by 256). No AVI / MJPG (decision C2).
* ``h5`` (lossless, opt-in): every frame unchanged in a growing, compressed dataset.

Limits (design §5, decision C4): the recording ends early, with ``end_reason`` ``size_limit`` or
``disk_space``, when the file grows beyond ``max_size_mb`` (default none) or the free space of its disk drops
below ``min_free_mb`` (default 1024); the print goes on. The file only exists once a frame was written.

:meth:`Recorder.stop` ends the subscription, closes the file and returns a :class:`RecordingResult` with the
time of every frame. :func:`assign_layers` maps those times to structures and layers with the start and end
times of the layer progress records of the experiment file, so the print loops need no hook.
"""
from __future__ import annotations

import logging
import shutil
import threading
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Optional

import numpy as np

__all__ = ["CONTAINERS", "END_REASONS", "Recorder", "RecordingResult", "RecordingSettings", "assign_layers",
           "segments"]

CONTAINERS = ("mp4", "h5")
_CODECS = ("mp4v", "avc1")
#: Why a recording ended (design §5).
END_REASONS = ("finished", "aborted", "size_limit", "disk_space", "error")
#: Frames between two checks of the size and disk limits.
_LIMIT_CHECK_FRAMES = 25


@dataclass(frozen=True)
class RecordingSettings:
    """ How to record a print (T94).

    Parameters
    ----------
    scope : {"structure", "experiment"}
        One file per structure (default) or one for the whole print.
    container : {"mp4", "h5"}
        ``mp4`` (default) or the lossless ``h5``.
    codec : {"mp4v", "avc1"}
        Codec of ``mp4``; ``avc1`` falls back to ``mp4v`` when OpenCV cannot write it.
    max_fps : float, optional
        Rate limit of the recording (default: every feed frame).
    queue_size : int
        Frames that may wait for the writer; older ones are dropped and counted.
    max_size_mb : float, optional
        End the recording when its file is larger (default: no limit, C4).
    min_free_mb : float
        End the recording when less space is free on its disk (default 1024, C4).
    """

    scope: str = "structure"
    container: str = "mp4"
    codec: str = "mp4v"
    max_fps: Optional[float] = None
    queue_size: int = 64
    max_size_mb: Optional[float] = None
    min_free_mb: float = 1024.0

    def __post_init__(self):
        if self.scope not in ("structure", "experiment"):
            raise ValueError(f"RecordingSettings.scope must be 'structure' or 'experiment', not {self.scope!r}")
        if self.container not in CONTAINERS:
            raise ValueError(f"RecordingSettings.container must be one of {CONTAINERS} (no AVI / MJPG, C2), "
                             f"not {self.container!r}")
        if self.codec not in _CODECS:
            raise ValueError(f"RecordingSettings.codec must be one of {_CODECS}, not {self.codec!r}")
        if self.max_fps is not None and not self.max_fps > 0:
            raise ValueError("RecordingSettings.max_fps must be positive.")
        if int(self.queue_size) < 1:
            raise ValueError("RecordingSettings.queue_size must be >= 1.")
        if self.max_size_mb is not None and not self.max_size_mb > 0:
            raise ValueError("RecordingSettings.max_size_mb must be positive.")
        if not self.min_free_mb >= 0:
            raise ValueError("RecordingSettings.min_free_mb must be >= 0.")

    @property
    def suffix(self) -> str:
        """ File suffix of the container. """
        return ".mp4" if self.container == "mp4" else ".h5"


@dataclass
class RecordingResult:
    """ Outcome of one recording.

    Attributes
    ----------
    path : Path
    container, codec : str
        ``codec`` is the one actually used (``mp4v`` after an ``avc1`` fallback; ``none`` for ``h5``).
    n_frames : int
    dropped : int
        Feed frames the recording did not get (rate limit or full queue).
    frame_index, monotonic_s : numpy.ndarray
        Camera-service index and monotonic time of every written frame.
    time_utc : list of str
    started, stopped : str
    end_reason : str
        One of :data:`END_REASONS`.
    fps_requested, fps_actual : float
        Rate asked for and frames / recording time.
    width, height : int
        Frame size (0 without a frame).
    exposure_us : float or None
        Exposure of the first frame.
    warnings : list of str
    """

    path: Path
    container: str
    codec: str
    n_frames: int
    dropped: int
    frame_index: np.ndarray
    monotonic_s: np.ndarray
    time_utc: list
    started: str
    stopped: str
    end_reason: str = "finished"
    fps_requested: float = 0.0
    fps_actual: float = 0.0
    width: int = 0
    height: int = 0
    exposure_us: Optional[float] = None
    warnings: list = field(default_factory=list)


def _to_uint8(image: np.ndarray) -> np.ndarray:
    image = np.asarray(image)
    if image.dtype == np.uint8:
        return image
    if image.dtype == np.uint16:
        return (image >> 8).astype(np.uint8)
    return np.clip(image, 0, 255).astype(np.uint8)


class _Mp4Writer:
    def __init__(self, path: Path, fps: float, codec: str, log: logging.Logger):
        self.path, self.fps, self.codec, self.log = path, fps, codec, log
        self.writer = None
        self.warnings: list[str] = []

    def _open(self, shape) -> None:
        import cv2 as cv

        size = (int(shape[1]), int(shape[0]))
        for codec in dict.fromkeys([self.codec, "mp4v"]):
            writer = cv.VideoWriter(str(self.path), cv.VideoWriter_fourcc(*codec), self.fps, size, False)
            if writer.isOpened():
                if codec != self.codec:
                    text = f"codec {self.codec} not available in OpenCV, recorded with {codec}"
                    self.warnings.append(text)
                    self.log.warning(f"Recording: {text}")
                self.writer, self.codec = writer, codec
                return
            writer.release()
        raise RuntimeError(f"OpenCV cannot write {self.path} (codecs {self.codec}, mp4v)")

    def write(self, image: np.ndarray) -> None:
        frame = _to_uint8(image)
        if self.writer is None:
            self._open(frame.shape)
        self.writer.write(frame)

    def close(self) -> None:
        if self.writer is not None:
            self.writer.release()


class _H5Writer:
    codec = "none"

    def __init__(self, path: Path):
        import h5py

        self.file = h5py.File(path, "w")
        self.dataset = None
        self.warnings: list[str] = []

    def write(self, image: np.ndarray) -> None:
        image = np.asarray(image)
        if self.dataset is None:
            self.dataset = self.file.create_dataset(
                "frames", shape=(0, *image.shape), maxshape=(None, *image.shape), dtype=image.dtype,
                chunks=(1, *image.shape), compression="gzip", compression_opts=4, shuffle=True)
        n = self.dataset.shape[0]
        self.dataset.resize(n + 1, axis=0)
        self.dataset[n] = image

    def close(self) -> None:
        self.file.close()


class Recorder:
    """ Writes the feed frames of a camera service into one file (see module doc).

    Parameters
    ----------
    service : CameraService
        With a running feed (``start_feed``).
    path : str or Path
        Target file; its folder is created. The suffix follows the container.
    settings : RecordingSettings, optional
    fps : float, optional
        Frame rate written into an MP4 (default: ``max_fps`` or the feed rate, else 5).
    logger : logging.Logger, optional
    """

    def __init__(self, service, path, settings: Optional[RecordingSettings] = None, *, fps: Optional[float] = None,
                 logger: Optional[logging.Logger] = None):
        self.service = service
        self.settings = settings or RecordingSettings()
        self.path = Path(path).with_suffix(self.settings.suffix)
        self.log = logger or logging.getLogger(__name__)
        feed = getattr(service, "feed_settings", None)
        self.fps = float(fps or self.settings.max_fps or (feed.fps if feed is not None else 5.0))
        self._subscription = None
        self._thread: Optional[threading.Thread] = None
        self._writer = None
        self._index: list[int] = []
        self._monotonic: list[float] = []
        self._utc: list[str] = []
        self._error: Optional[BaseException] = None
        self.started = ""
        self.end_reason: Optional[str] = None
        self._shape = (0, 0)
        self._exposure_us: Optional[float] = None

    def start(self) -> Recorder:
        """ Subscribe to the feed and start the writer thread.

        Raises
        ------
        RuntimeError
            The camera service has no running feed.
        """
        if getattr(self.service, "feed_settings", None) is None:
            raise RuntimeError("Recording needs the camera feed (Experiment(camera_feed=...)).")
        from ..storage.records import utc_timestamp

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._writer = (_Mp4Writer(self.path, self.fps, self.settings.codec, self.log)
                        if self.settings.container == "mp4" else _H5Writer(self.path))
        self._subscription = self.service.subscribe(max_fps=self.settings.max_fps,
                                                    queue_size=self.settings.queue_size)
        self.started = utc_timestamp()
        self._thread = threading.Thread(target=self._run, name="camera-recording", daemon=True)
        self._thread.start()
        self.log.info(f"Recording to {self.path.name} started")
        return self

    def _write(self, frame) -> None:
        self._writer.write(frame.image)
        if not self._index:
            self._shape = tuple(int(n) for n in np.shape(frame.image)[:2])
            self._exposure_us = frame.exposure_us
        self._index.append(int(frame.index))
        self._monotonic.append(float(frame.monotonic_s))
        self._utc.append(frame.time_utc)

    def _limit_reached(self) -> Optional[str]:
        """``size_limit`` / ``disk_space`` when a limit of the settings is reached (C4)."""
        if not self.path.exists():
            return None
        if self.settings.max_size_mb is not None and self.path.stat().st_size > self.settings.max_size_mb * 2**20:
            return "size_limit"
        if shutil.disk_usage(self.path.parent).free < self.settings.min_free_mb * 2**20:
            return "disk_space"
        return None

    def _run(self) -> None:
        try:
            for frame in self._subscription:
                self._write(frame)
                if len(self._index) % _LIMIT_CHECK_FRAMES == 1:
                    reason = self._limit_reached()
                    if reason is not None:
                        self.end_reason = reason
                        self.log.warning(f"Recording {self.path.name} ended: {reason}; the print goes on")
                        self._subscription.close()
                        return
        except BaseException as error:  # noqa: BLE001 - reported by stop()
            self._error = error
            self.end_reason = "error"

    def stop(self, timeout_s: float = 10.0, *, aborted: bool = False) -> RecordingResult:
        """ End the recording, close the file and return what was written (also after an abort).

        ``aborted`` marks the end reason ``aborted`` (the print raised) unless a limit ended it before.

        Raises
        ------
        RuntimeError
            The writer failed (the file is closed anyway).
        """
        from ..storage.records import utc_timestamp

        subscription = self._subscription
        if subscription is not None and not subscription.closed:
            subscription.close()
        if self._thread is not None:
            self._thread.join(timeout_s)
        # frames still queued when the subscription closed (not after a limit or an error)
        if subscription is not None and self.end_reason is None:
            while (frame := subscription.get(timeout=0)) is not None:
                self._write(frame)
        if self.end_reason is None:
            self.end_reason = "aborted" if aborted else "finished"
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.close()
        result = RecordingResult(
            path=self.path, container=self.settings.container,
            codec=getattr(writer, "codec", self.settings.codec) if writer is not None else self.settings.codec,
            n_frames=len(self._index), dropped=int(getattr(subscription, "dropped", 0)),
            frame_index=np.asarray(self._index, dtype=np.int64),
            monotonic_s=np.asarray(self._monotonic, dtype=float), time_utc=list(self._utc),
            started=self.started, stopped=utc_timestamp(), end_reason=self.end_reason,
            fps_requested=self.fps, fps_actual=_rate(self._monotonic),
            width=self._shape[1] if len(self._shape) > 1 else 0, height=self._shape[0],
            exposure_us=self._exposure_us, warnings=list(getattr(writer, "warnings", [])))
        self.log.info(f"Recording {self.path.name}: {result.n_frames} frames, {result.dropped} dropped")
        if self._error is not None:
            raise RuntimeError(f"Recording to {self.path} failed: {self._error}") from self._error
        return result


def _rate(monotonic_s) -> float:
    if len(monotonic_s) < 2 or monotonic_s[-1] <= monotonic_s[0]:
        return 0.0
    return (len(monotonic_s) - 1) / (monotonic_s[-1] - monotonic_s[0])


def segments(structures, layer_ids) -> list[dict]:
    """ Consecutive frames of one structure and layer: ``structure``, ``layer_id``, ``first_frame``,
    ``last_frame`` (0-based frame numbers of the recording; frames between layers are left out). """
    found = []
    for i, (structure, layer) in enumerate(zip(structures, layer_ids)):
        if not structure:
            continue
        if found and found[-1]["structure"] == structure and found[-1]["layer_id"] == int(layer) \
                and found[-1]["last_frame"] == i - 1:
            found[-1]["last_frame"] = i
        else:
            found.append({"structure": structure, "layer_id": int(layer), "first_frame": i, "last_frame": i})
    return found


def _time(text: str) -> Optional[datetime]:
    if not text:
        return None
    return datetime.fromisoformat(str(text).replace("Z", "+00:00"))


def assign_layers(time_utc, progress: dict) -> tuple[list[str], np.ndarray]:
    """ Structure and layer id of every frame time from the layer progress records.

    Parameters
    ----------
    time_utc : sequence of str
        Frame times (UTC ISO 8601).
    progress : dict
        ``ExperimentRecord.progress``: structure → list of records with ``layer_id``, ``started``, ``ended``.

    Returns
    -------
    structures : list of str
        Structure printed at the frame time ("" between layers: captures, moves).
    layer_ids : numpy.ndarray
        Its layer id, -1 between layers.
    """
    intervals = []
    for structure, events in progress.items():
        for event in events:
            start, end = _time(event.get("started", "")), _time(event.get("ended", ""))
            if start is not None and end is not None:
                intervals.append((start, end, structure, int(event.get("layer_id", -1))))
    structures, layers = [], []
    for text in time_utc:
        moment = _time(text)
        hit = next(((s, l) for start, end, s, l in intervals if start <= moment <= end), ("", -1))
        structures.append(hit[0])
        layers.append(hit[1])
    return structures, np.asarray(layers, dtype=np.int32)
