"""Recovery of DHM results that were never acknowledged (T106, decision SI4).

A crash between ``result`` and ``acknowledge`` (or before ``result``) leaves the
product on the DHM-PC. On ``restart_experiment`` or on the next connection,
:func:`recover_dhm_orphans` asks the service for the unacknowledged jobs of the
experiment and

* stores a measurement whose capture is known (``add_dhm_result`` with
  ``recovered``: reason, original session) and acknowledges it; a result that
  was already stored (crash after the store) is only acknowledged;
* records a failed job of a known capture as ``failed``;
* records everything else (unknown capture, group products before T86) as a
  reference under ``/dhm_orphans`` and does **not** acknowledge it: nothing is
  deleted on the DHM-PC.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Optional

__all__ = ["RecoveryReport", "recover_dhm_orphans"]


@dataclass
class RecoveryReport:
    """ What :func:`recover_dhm_orphans` did, by job id. """

    stored: list = field(default_factory=list)
    acknowledged_only: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    referenced: list = field(default_factory=list)
    pending: list = field(default_factory=list)

    @property
    def count(self) -> int:
        """ Jobs handled in any way. """
        return sum(len(v) for v in (self.stored, self.acknowledged_only, self.failed, self.referenced, self.pending))


def _captures_by_job(jobs: dict) -> dict[str, tuple[str, dict]]:
    """ ``job_id -> (capture_id, capture job)`` of the captures of ``store.capture_jobs()``. """
    by_job = {}
    for capture_id, job in jobs.items():
        if job.get("job_id"):
            by_job[job["job_id"]] = (capture_id, job)
    return by_job


def recover_dhm_orphans(store, dhm, experiment_uuid: str, *, reason: str = "restart",
                        logger: Optional[logging.Logger] = None) -> RecoveryReport:
    """ Fetch, store and acknowledge the unacknowledged DHM results of an experiment.

    Parameters
    ----------
    store : ExperimentStore
        Store of the experiment (this process writes it).
    dhm : ServiceDhmAdapter
        Connected adapter; its experiment context is opened if needed.
    experiment_uuid : str
    reason : str
        Stored with every recovered result (``"restart"``, ``"reconnect"``).
    logger : logging.Logger, optional

    Returns
    -------
    RecoveryReport
    """
    log = logger or logging.getLogger(__name__)
    report = RecoveryReport()
    entries: dict[str, dict] = {}
    for entry in dhm.orphans(experiment_uuid):
        entries[entry["job_id"]] = {**entry, "state": entry.get("state", "DELIVERED")}
    for status in dhm.sync(experiment_uuid):
        entries.setdefault(status["job_id"], {}).update(status)
    if not entries:
        return report
    jobs = store.capture_jobs()
    known = _captures_by_job(jobs)
    for job_id, entry in sorted(entries.items()):
        state = entry.get("state", "")
        kind = entry.get("kind", "measure")
        capture_id = entry.get("capture_id") or ""
        match = known.get(job_id)
        if match is None and capture_id in jobs and not jobs[capture_id]["job_id"]:
            match = (capture_id, jobs[capture_id])  # crash after measure, before the job id was written
        if state in ("QUEUED", "ACQUIRING", "PROCESSING"):
            report.pending.append(job_id)  # still running; handled by the normal flow or the next recovery
            continue
        if kind != "measure" or match is None:
            store.add_dhm_orphan(job_id, {
                "result_id": job_id, "message_type": "LayerProduct" if kind == "group" else "ProductSet",
                "structure": "", "layer_id": -1, "time": entry.get("created_utc", ""),
                "host": dhm.config.get("host", ""), "path": str(entry.get("path", "")),
                "sha256": "", "size_bytes": int(entry.get("nbytes", 0) or 0),
                "reason": "group product (stored by T86)" if kind == "group" else "unknown capture"})
            report.referenced.append(job_id)
            continue
        capture_id, job = match
        if state in ("FAILED", "ABORTED"):
            store.update_capture_job(capture_id, job_state="failed", job_id=job_id,
                                     error=str(entry.get("error") or state))
            report.failed.append(job_id)
            continue
        if job.get("job_state") in ("stored", "acknowledged"):
            dhm.acknowledge(job_id)
            store.update_capture_job(capture_id, job_state="acknowledged")
            report.acknowledged_only.append(job_id)
            continue
        context = store.read_capture_job(capture_id).get("context", {})
        header, buffers = dhm.fetch_result(job_id)
        store.add_dhm_result(capture_id, header, buffers,
                             recovered={"reason": reason, "original_session": str(context.get("session_id", ""))})
        dhm.acknowledge(job_id)
        store.update_capture_job(capture_id, job_state="acknowledged")
        report.stored.append(job_id)
    log.info(f"DHM recovery ({reason}): {len(report.stored)} stored, {len(report.acknowledged_only)} "
             f"acknowledged, {len(report.failed)} failed, {len(report.referenced)} referenced, "
             f"{len(report.pending)} still running")
    return report
