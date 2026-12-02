"""Fake DHM service for dry runs and tests (T84).

``FakeDhmServiceClient`` has the interface of ``dhmconnect.client.DhmServiceClient``
that ``ServiceDhmAdapter`` uses, but no network and no ``dhmconnect``: every job
finishes when it is created, and ``result`` returns a ``ProductSet`` 1.0 header
(``{"product_set": ...}``) with synthetic little-endian buffers. Job ids are
counted, the phase comes from a seeded generator, so a run is reproducible.

``dhmconnect.testing.InProcessService`` is the full service on simulated
hardware; it needs Python >= 3.12 and pyzmq >= 26 and is used instead when a
test passes its client (``ServiceDhmAdapter(service.client(), ...)``).
"""
from __future__ import annotations

import copy
import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional

import numpy as np

__all__ = ["FakeDhmServiceClient", "FakeJob"]

FAKE_VERSION = "fake-1"


def _utc() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


class FakeJob:
    """ Job of the fake service (finished at creation). """

    def __init__(self, client: FakeDhmServiceClient, job_id: str, kind: str, summary: dict,
                 state: str = "DONE", error: Optional[dict] = None):
        self.client = client
        self.job_id = job_id
        self.kind = kind
        self.summary = dict(summary)
        self.state = state
        self.error = error

    def status(self, timeout: Optional[float] = None) -> dict:
        """ ``job_status`` of the job. """
        return self.client.job_status(self.job_id)

    def __repr__(self) -> str:
        return f"FakeJob({self.job_id!r}, {self.kind!r}, {self.state})"


class FakeDhmServiceClient:
    """ In-process stand-in for ``DhmServiceClient`` (protocol v1 calls only).

    Parameters
    ----------
    shape : (int, int)
        Shape of the product buffers.
    seed : int
    fail_captures : iterable of str
        ``capture_id`` values whose jobs end ``FAILED`` (for tests).
    """

    def __init__(self, shape: tuple[int, int] = (32, 32), seed: int = 0, fail_captures: Iterable[str] = ()):
        self.shape = tuple(int(n) for n in shape)
        self.rng = np.random.default_rng(seed)
        self.fail_captures = set(fail_captures)
        self.connected = False
        self.contexts: dict[str, dict] = {}
        self.jobs: dict[str, FakeJob] = {}
        self.products: dict[str, tuple[dict, dict[str, np.ndarray]]] = {}
        self.by_capture: dict[str, str] = {}
        self.parameter_set: Optional[dict] = None
        self.optical_config = ""
        self.background_id = ""
        self.calls: list[tuple[str, dict]] = []
        self._counter = 0

    # connection
    def connect(self) -> dict:
        """ ``hello``: service information. """
        self.connected = True
        self.calls.append(("hello", {}))
        return {"service": "fake", "protocol_version": "1.0", "service_version": FAKE_VERSION,
                "capabilities": ["measure", "background"]}

    def close(self) -> None:
        """ Close (nothing to release). """
        self.connected = False

    # session
    def open_context(self, experiment_uuid: str, label: str = "", info: Optional[Mapping] = None) -> dict:
        """ Open (or reopen) the context of an experiment. """
        self.calls.append(("open_context", {"experiment_uuid": experiment_uuid}))
        for context_id, context in self.contexts.items():
            if context["experiment_uuid"] == experiment_uuid:
                return {"context_id": context_id, "reopened": True}
        context_id = f"ctx-{len(self.contexts) + 1:04d}"
        self.contexts[context_id] = {"experiment_uuid": experiment_uuid, "label": label, "info": dict(info or {})}
        return {"context_id": context_id, "reopened": False}

    def configure(self, optical_config: str, parameter_set: Mapping, **camera: Any) -> dict:
        """ Keep the optical configuration and the parameter set. """
        self.calls.append(("configure", {"optical_config": optical_config, **camera}))
        self.optical_config = optical_config
        self.parameter_set = dict(parameter_set)
        return {"state": "READY", "config_hash": self.parameter_set.get("config_hash", "")}

    # jobs
    def _new_job(self, kind: str, summary: dict, state: str = "DONE", error: Optional[dict] = None) -> FakeJob:
        self._counter += 1
        job = FakeJob(self, f"job-{self._counter:06d}", kind, summary, state, error)
        self.jobs[job.job_id] = job
        return job

    def calibrate(self, kind: str, **params: Any) -> FakeJob:
        """ A calibration that ends at once (``opl_scan`` keeps ``m0``). """
        self.calls.append(("calibrate", {"kind": kind, **params}))
        summary: dict[str, Any] = {"kind": kind}
        if kind == "opl_scan":
            m0 = params.get("m0")
            summary["opl_motor_um"] = float(m0) if m0 is not None else 0.0
        return self._new_job("calibrate", summary)

    def acquire_background(self, n_frames: Optional[int] = None, **params: Any) -> FakeJob:
        """ A background that ends at once; its id is used by later products. """
        self.calls.append(("acquire_background", {"n_frames": n_frames, **params}))
        self.background_id = f"bg-{self._counter + 1:04d}"
        return self._new_job("background", {"background_id": self.background_id, "n_frames": n_frames})

    def measure(self, context_id: str, capture: Mapping, recipe: Mapping) -> FakeJob:
        """ Measure at once; idempotent by ``capture["capture_id"]`` like the service. """
        if context_id not in self.contexts:
            raise KeyError(f"unknown context {context_id!r}")
        capture_id = str(capture.get("capture_id", ""))
        if capture_id and capture_id in self.by_capture:
            return self.jobs[self.by_capture[capture_id]]
        self.calls.append(("measure", {"context_id": context_id, "capture_id": capture_id}))
        if capture_id in self.fail_captures:
            job = self._new_job("measure", {}, "FAILED",
                                {"name": "acquisition_failed", "reason": "fake failure", "code": 0})
        else:
            job = self._new_job("measure", {})
            self.products[job.job_id] = self._product(job.job_id, context_id, capture, recipe)
            job.summary["bytes"] = sum(b.nbytes for b in self.products[job.job_id][1].values())
        job.context_id, job.capture_id = context_id, capture_id
        if capture_id:
            self.by_capture[capture_id] = job.job_id
        return job

    def job_status(self, job_id: str, timeout: Optional[float] = None) -> dict:
        """ State, summary and error of a job. """
        job = self.jobs[job_id]
        return {"job_id": job_id, "kind": job.kind, "state": job.state, "summary": dict(job.summary),
                "error": job.error}

    def result(self, job_id: str, *, parts=None, timeout: Optional[float] = None,
               nbytes: Optional[int] = None) -> tuple[dict, dict]:
        """ ``(header, buffers)`` of a measurement; marks it delivered. """
        product, buffers = self.products[job_id]
        job = self.jobs[job_id]
        if job.state == "DONE":
            job.state = "DELIVERED"
        return {"product_set": copy.deepcopy(product), "job": self.job_status(job_id)}, \
            {name: data.copy() for name, data in buffers.items()}

    def ack(self, job_ids: Iterable[str]) -> dict:
        """ Acknowledge products. """
        acked = []
        for job_id in job_ids:
            if job_id in self.jobs:
                self.jobs[job_id].state = "ACKED"
                acked.append(job_id)
        return {"acked": acked}

    def orphans(self, experiment_uuid: Optional[str] = None) -> dict:
        """ Delivered, unacknowledged products per experiment (like the service's result store). """
        experiments: dict[str, list[dict]] = {}
        for job_id, (product, buffers) in self.products.items():
            job = self.jobs[job_id]
            if job.state != "DELIVERED":
                continue
            uuid = self.contexts[product["context_id"]]["experiment_uuid"]
            if experiment_uuid is None or uuid == experiment_uuid:
                experiments.setdefault(uuid, []).append({
                    "job_id": job_id, "kind": job.kind, "context_id": product["context_id"],
                    "experiment_uuid": uuid, "capture_id": product["capture"].get("capture_id", ""),
                    "group_id": None, "state": "DELIVERED", "created_utc": product["created_utc"],
                    "nbytes": sum(b.nbytes for b in buffers.values()), "path": f"fake/{job_id}"})
        return experiments

    def sync(self, context_id: str) -> list[dict]:
        """ Measurement jobs of a context that are not acknowledged. """
        return [self.job_status(job.job_id) | {"capture_id": job.capture_id}
                for job in self.jobs.values()
                if getattr(job, "context_id", None) == context_id and job.state != "ACKED"]

    # products
    def _product(self, job_id: str, context_id: str, capture: Mapping, recipe: Mapping):
        parameter_set = self.parameter_set or {}
        phase = self.rng.normal(0.0, 0.1, self.shape).astype("<f4")
        buffers = {"phase_rad": phase, "intensity_rel": np.ones(self.shape, "<f4")}
        n_frames = int(recipe.get("n_frames", 1) or 1)
        now = _utc()
        pixel = parameter_set.get("objective", {}).get("pixel_um", [float("nan"), float("nan")])
        reconstruction = {
            "message_type": "ReconstructionResult", "schema_version": "1.0", "created_utc": now,
            "pixel_um": list(pixel), "z_um": parameter_set.get("reconstruction", {}).get("z_um"),
            "propagation_index": parameter_set.get("reconstruction", {}).get("propagation_index"),
            "wavelength_um": parameter_set.get("wavelength_um"),
            "parameter_set_id": parameter_set.get("parameter_set_id", ""),
            "config_hash": parameter_set.get("config_hash", ""),
            "frames": [{"index": i, "used": True, "reject_reason": None,
                        "metrics": {"saturated_count": 0, "black_count": 0, "sideband_fraction": None,
                                    "piston_rad": 0.0, "phase_noise_rad": None},
                        "acquisition": {"frame_id": i, "exposure_us": None, "camera_time_s": None,
                                        "host_utc": now}} for i in range(n_frames)],
            "quality": {"n_obj": n_frames, "n_effective": float(n_frames), "selection_policy": "all",
                        "n_frames_total": n_frames, "n_frames_used": n_frames,
                        "reference_source": "fake", "reference_fraction": 1.0, "phase_noise_rad": 0.1,
                        "background_id": self.background_id},
            "timings_s": {}, "timings_profiled": False, "versions": {"fake": FAKE_VERSION}, "warnings": [],
            "buffers": [{"name": name, "dtype": str(data.dtype.name), "shape": list(data.shape),
                         "byte_order": "little"} for name, data in buffers.items()],
        }
        product = {
            "message_type": "ProductSet", "schema_version": "1.0", "product_id": f"ps-{job_id[4:]}",
            "context_id": context_id, "job_id": job_id, "reconstruction": reconstruction,
            "capture": dict(capture),
            "recipe_hash": hashlib.sha256(json.dumps(dict(recipe), sort_keys=True, default=str).encode()).hexdigest(),
            "background_id": self.background_id,
            "raw_ref": {"store": "fake", "job_id": job_id, "n_frames": n_frames},
            "parameter_set_id": parameter_set.get("parameter_set_id", ""),
            "config_hash": parameter_set.get("config_hash", ""),
            "service_versions": {"fake": FAKE_VERSION}, "created_utc": now,
        }
        return product, buffers
