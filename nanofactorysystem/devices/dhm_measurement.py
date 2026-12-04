##########################################################################
# Measurement role of the DHM (T82, T84).
##########################################################################
"""Adapters for the ``DhmMeasurement`` role (``docs/design/DHM_SERVICE_INTEGRATION.md`` §3, §4).

``LegacyDhmAdapter`` (T82) wraps ``devices.Dhm`` (``DhmServ``, protocol v6): it
measures synchronously, so ``measure`` returns a finished handle and ``result``
the ``HoloContainer``. The command sequence on the DHM and the stored data are
the ones of the time before the role existed.

``ServiceDhmAdapter`` (T84) speaks protocol v1 to the DHM service through a
client with the interface of ``dhmconnect.client.DhmServiceClient`` (the real
client, or the fake of the dummy backend). ``measure`` returns at once; the
handle's ``frames_acquired`` tells when the stage may move again. Groups
(``open_group`` → ``measure`` per position → ``close_group``) and ``reconnect``
follow T86.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from ..dhm.optimage import optImageMedian

__all__ = [
    "DHM_SERVICE_DEFAULTS",
    "DhmServiceLostError",
    "DhmUnavailableError",
    "LegacyDhmAdapter",
    "LegacyDhmJob",
    "MeasurementHandle",
    "ServiceDhmAdapter",
    "is_connection_error",
]

#: Defaults of the configuration section ``dhm_service`` (design §4).
DHM_SERVICE_DEFAULTS: dict[str, Any] = {
    "usage": False,
    "host": "192.168.22.2",
    "port": 27183,
    "clientIdFile": "dhm_client_id.json",
    "connectTimeout": 10.0,  # s, hello and configure
    "requestTimeout": 5.0,  # s, every other request
    "resultTimeout": 120.0,  # s, waiting for one result
    "maxPending": 1,  # open jobs before measure() waits (design §7: 1 until measured on the DHM-PC)
    "pollInterval": 0.02,  # s, job_status polling while waiting
    "reconnectAttempts": 3,  # SI1: tries at a layer boundary after the service was lost (T86)
    "reconnectBackoff": [1.0, 2.0, 4.0],  # s, wait before each try
    "wavelengthNm": None,  # DHM wavelength of the material snapshot in the CaptureContext; no default (G7)
    "poseToleranceUm": 1.5,  # stage pose tolerance sent with every capture (CaptureContext, D11)
    "publicationTarget": None,  # D7 publication (T105): raw-data folder; None = <experiment>/dhm_raw
    "publicationTiles": False,  # also copy the tile products of the groups
    "transferTimeout": None,  # s, give up the raw-data transfer after this time; None = never
}


class DhmUnavailableError(RuntimeError):
    """ The DHM-PC (service) could not be reached or stopped answering. """


class DhmServiceLostError(DhmUnavailableError):
    """ The DHM service stayed unreachable after the reconnect tries (SI1, T86).

    Printing stops; ``Experiment.restart_experiment()`` continues once the
    DHM-PC answers again (unacknowledged results are recovered, T106).
    """


#: Exception class names of ``dhmconnect.client`` that mean "connection lost" (no import of dhmconnect here).
_CONNECTION_ERROR_NAMES = {"DhmUnavailable", "DhmProtocolError"}


def is_connection_error(error: BaseException) -> bool:
    """ True if ``error`` means that the DHM service is not reachable (not a failed job).

    Covers :class:`DhmUnavailableError`, socket and timeout errors and the
    ``dhmconnect`` client errors ``DhmUnavailable`` / ``DhmProtocolError``. An
    error answer of the service (``DhmRemoteError``) is not a lost connection.
    """
    if isinstance(error, (DhmUnavailableError, ConnectionError, TimeoutError, OSError)):
        return True
    return any(cls.__name__ in _CONNECTION_ERROR_NAMES for cls in type(error).__mro__)


# ---------------------------------------------------------------------- legacy


@dataclass
class LegacyDhmJob:
    """ Finished measurement of the legacy path (``measure`` is synchronous). """

    capture: dict[str, Any]
    recipe: dict[str, Any]
    container: Any = field(repr=False)
    job_id: str = ""
    state: str = "DONE"


class LegacyDhmAdapter:
    """ ``DhmMeasurement`` for the legacy DHM (``devices.Dhm``).

    Parameters
    ----------
    dhm : devices.Dhm
        Opened legacy DHM facade.
    logger : logging.Logger, optional
    """

    mode = "legacy_raw"

    def __init__(self, dhm, logger: Optional[logging.Logger] = None):
        self.dhm = dhm
        self.log = logger or getattr(dhm, "log", None) or logging.getLogger(__name__)
        self._background_warned = False

    def configure(self, **settings: Any) -> dict[str, Any]:
        """ Apply settings; the legacy path knows ``opl_motor_um`` (OPL motor position).

        The Koala configuration is loaded when ``devices.Dhm`` opens; other
        keys are ignored.
        """
        applied = {}
        if settings.get("opl_motor_um") is not None:
            self.dhm.device.MotorPos = settings["opl_motor_um"]
            applied["opl_motor_um"] = settings["opl_motor_um"]
        return applied

    def calibrate(self, kind: str, **params: Any) -> dict[str, Any]:
        """ Run a calibration with the legacy algorithms.

        ``kind = "exposure"`` (``vmedian``, default 127): ``optImageMedian``;
        ``kind = "opl_scan"`` (optional start ``m0``): ``Dhm.motorscan``, result
        ``opl_motor_um`` (best position) and ``motor_pos_um`` (read back).
        """
        if kind == "exposure":
            image, count = optImageMedian(dhm=self.dhm, vmedian=params.get("vmedian", 127), logger=self.log)
            return {"kind": kind, "image_count": count}
        if kind == "opl_scan":
            m0 = self.dhm.motorscan(params.get("m0"))
            return {"kind": kind, "opl_motor_um": m0, "motor_pos_um": self.dhm.device.MotorPos}
        raise ValueError(f"legacy DHM: unknown calibration kind {kind!r} (exposure, opl_scan)")

    def acquire_background(self, n_frames: Optional[int] = None, **params: Any) -> None:
        """ Not supported in the legacy path (the reconstruction runs offline): returns None, warns once. """
        if not self._background_warned:
            self.log.warning("The legacy DHM path records no background; use the DHM service for products.")
            self._background_warned = True
        return None

    def measure(self, capture: dict[str, Any], recipe: dict[str, Any]) -> LegacyDhmJob:
        """ Record ``recipe["n_frames"]`` holograms at ``capture["position"]``.

        ``recipe["optimize_exposure"]`` (default False) switches the exposure
        optimisation of ``Dhm.container`` on.
        """
        container = self.dhm.container(
            opt=bool(recipe.get("optimize_exposure", False)),
            loc=capture.get("position"),
            image_count=recipe.get("n_frames", 0),
        )
        return LegacyDhmJob(dict(capture), dict(recipe), container)

    def result(self, handle: LegacyDhmJob, timeout_s: Optional[float] = None) -> Any:
        """ The ``HoloContainer`` of a measurement. """
        return handle.container

    def acknowledge(self, job_id: str) -> None:
        """ Nothing to acknowledge in the legacy path. """

    def sync(self, experiment_uuid: str) -> list:
        """ Nothing is kept on the DHM-PC in the legacy path. """
        return []

    def parameters(self) -> dict[str, Any]:
        """ Parameters of the legacy DHM (for ``data/dhm.json``). """
        return self.dhm.parameters()

    def close(self) -> None:
        """ Close the legacy DHM connection. """
        self.dhm.close()


# ---------------------------------------------------------------------- service


@dataclass
class MeasurementHandle:
    """ A measurement sent to the DHM service (design §3).

    ``frames_acquired`` is set when the camera has taken all frames (the stage
    may move); ``done`` when the job ended (result ready or failed).
    """

    job_id: str
    capture_id: str
    job: Any = field(repr=False)
    state: str = "QUEUED"
    kind: str = "measure"
    group_id: Optional[str] = None
    frames_acquired: threading.Event = field(default_factory=threading.Event, repr=False)
    done: threading.Event = field(default_factory=threading.Event, repr=False)
    error: Optional[dict] = None


_ACQUIRED_STATES = {"PROCESSING", "DONE", "DELIVERED", "ACKED"}
_FINAL_STATES = {"DONE", "DELIVERED", "ACKED", "FAILED", "ABORTED"}


class ServiceDhmAdapter:
    """ ``DhmMeasurement`` on the DHM service (protocol v1, T84).

    Parameters
    ----------
    client
        Object with the interface of ``dhmconnect.client.DhmServiceClient``
        (connect, configure, open_context, calibrate, acquire_background,
        measure, result, ack, sync, close; jobs with ``job_id`` and ``status()``).
    config : dict
        Section ``dhm_service`` (see :data:`DHM_SERVICE_DEFAULTS`).
    logger : logging.Logger, optional
    adapter_name : str
        ``"service"`` or ``"fake"`` (stored with every capture).
    """

    mode = "products"

    def __init__(self, client, config: Optional[dict] = None, logger: Optional[logging.Logger] = None,
                 adapter_name: str = "service"):
        self.client = client
        self.config = {**DHM_SERVICE_DEFAULTS, **(config or {})}
        self.log = logger or logging.getLogger(__name__)
        self.adapter_name = adapter_name
        self.context_id: Optional[str] = None
        self.info: dict[str, Any] = {}
        self.pending: dict[str, MeasurementHandle] = {}
        self.connected = False
        self._experiment: Optional[tuple[str, str, dict]] = None

    @classmethod
    def connect(cls, config: Optional[dict] = None, logger: Optional[logging.Logger] = None,
                client_factory=None, adapter_name: str = "service", lazy: bool = False) -> ServiceDhmAdapter:
        """ Build the adapter and say hello to the service.

        ``client_factory(config)`` builds the client; default: a
        ``dhmconnect.client.DhmServiceClient`` for the section ``dhm_service``.
        ``adapter_name`` is ``"fake"`` for the fake service of the dummy backend.
        With ``lazy`` the hello is sent on first use (:meth:`ensure_connected`),
        so an experiment whose recipes are all ``off`` never connects (T86).

        Raises
        ------
        DhmUnavailableError
            ``dhmconnect`` is not installed or the service does not answer.
        """
        config = {**DHM_SERVICE_DEFAULTS, **(config or {})}
        client = (client_factory or _dhmconnect_client)(config)
        adapter = cls(client, config, logger, adapter_name=adapter_name)
        if not lazy:
            adapter.ensure_connected()
        return adapter

    def ensure_connected(self) -> None:
        """ Say hello to the service unless that was done already.

        Raises
        ------
        DhmUnavailableError
            The service does not answer.
        """
        if self.connected:
            return
        try:
            self.info = dict(self.client.connect())
        except Exception as exc:  # noqa: BLE001 - every connection failure means "unavailable"
            raise DhmUnavailableError(f"DHM service at {self.config['host']}:{self.config['port']} "
                                      f"not reachable: {exc}") from exc
        self.connected = True

    # session
    def open_experiment(self, experiment_uuid: str, label: str = "", info: Optional[dict] = None) -> str:
        """ Open (or reopen) the service context of an experiment; returns ``context_id``. """
        self.ensure_connected()
        self.context_id = self.client.open_context(experiment_uuid, label, info or {})["context_id"]
        self._experiment = (experiment_uuid, label, dict(info or {}))
        return self.context_id

    def close_experiment(self) -> Optional[dict[str, Any]]:
        """ Close the service context of the experiment (closing never deletes its products).

        Returns the service's answer (``unacknowledged`` products), or None without an open context.
        """
        if self.context_id is None:
            return None
        self.ensure_connected()
        return dict(self.client.close_context(self.context_id))

    def download_experiment(self, dest, *, include_tiles: bool = False, progress=None) -> dict[str, Any]:
        """ Copy the raw data of the (closed) experiment from the DHM-PC to ``dest`` (D7 publication, T105).

        Resumable and SHA-256 checked by the client (DHMConnect DL-B12); waits while the service measures.

        Returns
        -------
        dict
            ``transfer_id``, ``files`` (``path``, ``bytes``, ``sha256``), ``downloaded``, ``skipped``, ``bytes``.

        Raises
        ------
        RuntimeError
            No experiment context was opened on this adapter.
        """
        if self._experiment is None:
            raise RuntimeError("no experiment context: open_experiment first")
        self.ensure_connected()
        return dict(self.client.download_experiment(
            self._experiment[0], dest, include_tiles=include_tiles, progress=progress,
            timeout_s=self.config.get("transferTimeout")))

    def reconnect(self) -> dict[str, Any]:
        """ Close the connection, say hello again and reopen the experiment context (SI1, T86).

        The service keeps the jobs of a context across connections; handles
        of this side stay valid (their state is read again).

        Raises
        ------
        DhmUnavailableError
            The service does not answer.
        """
        try:
            self.client.close()
        except Exception:  # noqa: BLE001 - the old connection may already be gone
            pass
        self.connected = False
        try:
            self.info = dict(self.client.connect())
            self.connected = True
            if self._experiment is not None:
                self.context_id = self.client.open_context(*self._experiment)["context_id"]
        except Exception as exc:  # noqa: BLE001 - every failure here means "still unavailable"
            raise DhmUnavailableError(f"DHM service at {self.config['host']}:{self.config['port']} "
                                      f"not reachable: {exc}") from exc
        return self.info

    def configure(self, **settings: Any) -> dict[str, Any]:
        """ Load ``optical_config`` and ``parameter_set`` on the DHM-PC (camera settings as keywords).

        ``opl_motor_um`` is ignored: the service keeps the OPL position of its
        own scan.
        """
        settings = dict(settings)
        settings.pop("opl_motor_um", None)
        if "optical_config" not in settings:
            return {}
        optical_config = settings.pop("optical_config")
        parameter_set = settings.pop("parameter_set")
        return self.client.configure(optical_config, parameter_set, **settings)

    def calibrate(self, kind: str, **params: Any) -> dict[str, Any]:
        """ Run a calibration job on the DHM-PC and wait for it.

        ``opl_scan`` always reports ``opl_motor_um`` and ``motor_pos_um`` (NaN
        when the service does not name them), like the legacy adapter.
        """
        self.ensure_connected()
        job = self.client.calibrate(kind, **params)
        status = self._wait(job, self.config["resultTimeout"])
        summary = {"kind": kind, "job_id": job.job_id, **(status.get("summary") or {})}
        if kind == "opl_scan":
            summary.setdefault("opl_motor_um", float("nan"))
            summary.setdefault("motor_pos_um", summary["opl_motor_um"])
        return summary

    def acquire_background(self, n_frames: Optional[int] = None, **params: Any) -> dict[str, Any]:
        """ Record a background on the DHM-PC; returns ``background_id`` and the job summary. """
        self.ensure_connected()
        job = self.client.acquire_background(n_frames, **params)
        status = self._wait(job, self.config["resultTimeout"])
        return {"job_id": job.job_id, **(status.get("summary") or {})}

    # measurements
    def measure(self, capture: dict[str, Any], recipe: dict[str, Any]) -> MeasurementHandle:
        """ Send one measurement (``CaptureContext``, ``MeasurementRecipe``); returns at once.

        Waits first while ``maxPending`` jobs are open.
        """
        if self.context_id is None:
            raise RuntimeError("open_experiment() first")
        self._make_room()
        job = self.client.measure(self.context_id, capture, recipe)
        handle = MeasurementHandle(job.job_id, capture.get("capture_id", ""), job,
                                   group_id=capture.get("group_id"))
        self.pending[handle.job_id] = handle
        return handle

    def open_group(self, group_spec: dict[str, Any]) -> str:
        """ Open a group (``GroupSpec`` 1.0) in the experiment context; returns ``group_id`` (T86). """
        if self.context_id is None:
            raise RuntimeError("open_experiment() first")
        return self.client.open_group(self.context_id, group_spec)

    def close_group(self, group_id: str) -> MeasurementHandle:
        """ Close a group; the ``LayerProduct`` comes as the result of the returned handle (T86). """
        job = self.client.close_group(group_id)
        handle = MeasurementHandle(job.job_id, group_id, job, kind="group", group_id=group_id)
        self.pending[handle.job_id] = handle
        return handle

    def release(self, job_id: str) -> None:
        """ Forget a job without acknowledging it (group members: their products stay on the DHM-PC). """
        self.pending.pop(job_id, None)

    def wait_frames_acquired(self, handle: MeasurementHandle, timeout_s: Optional[float] = None) -> bool:
        """ Wait until the frames of ``handle`` are taken (the stage may move); False on timeout. """
        timeout_s = self.config["resultTimeout"] if timeout_s is None else timeout_s
        return self._poll(handle, timeout_s, lambda: handle.frames_acquired.is_set())

    def wait_done(self, handle: MeasurementHandle, timeout_s: Optional[float] = None) -> bool:
        """ Wait until the job of ``handle`` ended; False on timeout. """
        timeout_s = self.config["resultTimeout"] if timeout_s is None else timeout_s
        return self._poll(handle, timeout_s, lambda: handle.done.is_set())

    def result(self, handle: MeasurementHandle, timeout_s: Optional[float] = None):
        """ The product of ``handle`` as ``(ProductSet header, [(name, array), ...])``.

        Returns None on timeout.

        Raises
        ------
        RuntimeError
            The job failed or was aborted (its error).
        """
        if not self.wait_done(handle, timeout_s):
            return None
        if handle.state in ("FAILED", "ABORTED"):
            self.pending.pop(handle.job_id, None)
            raise RuntimeError(f"DHM job {handle.job_id} {handle.state}: {handle.error}")
        return self.fetch_result(handle.job_id)

    def acknowledge(self, job_id: str) -> None:
        """ Tell the DHM-PC that the result is stored here. """
        self.client.ack([job_id])
        self.pending.pop(job_id, None)

    def sync(self, experiment_uuid: str) -> list[dict]:
        """ Jobs of the experiment's context that are not acknowledged (restart, design §7). """
        if self.context_id is None:
            self.open_experiment(experiment_uuid)
        return self.client.sync(self.context_id)

    def orphans(self, experiment_uuid: str) -> list[dict]:
        """ Products of the experiment that were delivered but never acknowledged (SI4, T106).

        Read from the service's result store, so they survive a restart of
        the service; nothing is deleted.
        """
        return list(self.client.orphans(experiment_uuid).get(experiment_uuid, []))

    def fetch_result(self, job_id: str):
        """ ``(ProductSet header, [(name, array), ...])`` of a job by id (recovery, T106). """
        header, buffers = self.client.result(job_id)
        product = header.get("product_set") or header.get("layer_product") or header
        descriptors = (product.get("reconstruction") or {}).get("buffers") or product.get("buffers") or []
        order = [d["name"] for d in descriptors] or list(buffers)
        return product, [(name, buffers[name]) for name in order if name in buffers]

    def parameters(self) -> dict[str, Any]:
        """ Connection and service information (for ``data/dhm.json``). """
        return {"adapter": self.adapter_name, "host": self.config["host"], "port": self.config["port"],
                "service": self.info}

    def close(self) -> None:
        """ Close the connection; open jobs stay on the DHM-PC (fetched with ``sync``). """
        if self.connected:
            self.client.close()
        self.connected = False

    # helpers
    def _make_room(self) -> None:
        """ Wait while ``maxPending`` jobs are open; finished group members are released (T86). """
        while len(self.pending) >= int(self.config["maxPending"]):
            oldest = next(iter(self.pending.values()))
            if not self.wait_done(oldest, self.config["resultTimeout"]):
                raise DhmUnavailableError(f"DHM job {oldest.job_id} not finished after "
                                          f"{self.config['resultTimeout']} s")
            if oldest.kind == "measure" and oldest.group_id:
                self.release(oldest.job_id)
            else:
                break  # finished; the experiment collects and acknowledges it

    def _update(self, handle: MeasurementHandle) -> None:
        status = handle.job.status()
        handle.state = status.get("state", handle.state)
        if handle.state in _ACQUIRED_STATES:
            handle.frames_acquired.set()
        if handle.state in _FINAL_STATES:
            handle.error = status.get("error")
            handle.frames_acquired.set()
            handle.done.set()

    def _poll(self, handle: MeasurementHandle, timeout_s: float, ready) -> bool:
        end = time.monotonic() + float(timeout_s)
        while True:
            self._update(handle)
            if ready():
                return True
            if time.monotonic() >= end:
                return False
            time.sleep(self.config["pollInterval"])

    def _wait(self, job, timeout_s: float) -> dict:
        end = time.monotonic() + float(timeout_s)
        while True:
            status = job.status()
            if status.get("state") in _FINAL_STATES:
                break
            if time.monotonic() >= end:
                raise DhmUnavailableError(f"DHM job {job.job_id} not finished after {timeout_s} s")
            time.sleep(self.config["pollInterval"])
        if status["state"] in ("FAILED", "ABORTED"):
            raise RuntimeError(f"DHM job {job.job_id} {status['state']}: {status.get('error')}")
        return status


def _dhmconnect_client(config: dict):
    """ ``DhmServiceClient`` for the section ``dhm_service`` (imports ``dhmconnect`` lazily). """
    try:
        from dhmconnect.client import ClientConfig, DhmServiceClient, load_client_id
    except ImportError as exc:
        raise DhmUnavailableError(
            "dhmconnect is not installed (needs Python >= 3.12 and the 'client' extra)") from exc
    client_id = load_client_id(config["clientIdFile"], prefix="nanofactory")
    return DhmServiceClient(ClientConfig(
        host=config["host"], client_id=client_id, command_port=int(config["port"]), role="controller",
        client_name="nanofactorysystem", timeout_s=float(config["requestTimeout"])))
