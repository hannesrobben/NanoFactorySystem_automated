"""Recovery of DHM results that were never acknowledged (T106, decision SI4).

A crash between ``result`` and ``acknowledge`` (or before ``result``) leaves the
product on the DHM-PC. On ``restart_experiment`` or on the next connection,
:func:`recover_dhm_orphans` asks the service for the unacknowledged jobs of the
experiment and

* stores a measurement whose capture is known (``add_dhm_result`` with
  ``recovered``: reason, original session) and acknowledges it; a result that
  was already stored (crash after the store) is only acknowledged;
* stores the ``LayerProduct`` of a group reserved in the file
  (``reserve_dhm_group``, T86) with ``recovered`` and acknowledges it; a group
  that has its product already is only acknowledged;
* records a failed job of a known capture or group as ``failed``;
* leaves the jobs of group members alone: their products stay on the DHM-PC
  (decision N1) and are referenced by the group's ``LayerProduct``;
* records everything else (unknown capture or group) as a reference under
  ``/dhm_orphans`` and does **not** acknowledge it: nothing is deleted on the
  DHM-PC.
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
    members: list = field(default_factory=list)

    @property
    def count(self) -> int:
        """ Jobs handled in any way (group members left on the DHM-PC included). """
        return sum(len(v) for v in (self.stored, self.acknowledged_only, self.failed, self.referenced, self.pending,
                                    self.members))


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
    groups = {g["job_id"]: group_id for group_id, g in store.dhm_group_jobs().items() if g["job_id"]}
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
        if kind == "group" and job_id in groups:
            _recover_group(store, dhm, groups[job_id], job_id, entry, reason, report)
            continue
        if kind == "measure" and match is not None and match[1].get("group_id"):
            report.members.append(job_id)  # product stays on the DHM-PC, referenced by the group (N1)
            continue
        if kind != "measure" or match is None:
            store.add_dhm_orphan(job_id, {
                "result_id": job_id, "message_type": "LayerProduct" if kind == "group" else "ProductSet",
                "structure": "", "layer_id": -1, "time": entry.get("created_utc", ""),
                "host": dhm.config.get("host", ""), "path": str(entry.get("path", "")),
                "sha256": "", "size_bytes": int(entry.get("nbytes", 0) or 0),
                "reason": "unknown group" if kind == "group" else "unknown capture"})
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
             f"{len(report.pending)} still running, {len(report.members)} group members left on the DHM-PC")
    return report


def _recover_group(store, dhm, group_id: str, job_id: str, entry: dict, reason: str,
                   report: RecoveryReport) -> None:
    """ Store (or only acknowledge) the ``LayerProduct`` of a group reserved in the file (T86). """
    info = store.read_dhm_group(group_id)
    if entry.get("state") in ("FAILED", "ABORTED"):
        store.update_dhm_group(group_id, job_state="failed", error=str(entry.get("error") or entry.get("state")))
        report.failed.append(job_id)
        return
    if info["has_product"]:
        dhm.acknowledge(job_id)
        store.update_dhm_group(group_id, job_state="acknowledged")
        report.acknowledged_only.append(job_id)
        return
    members = info["members"]
    session = str(store.read_capture_job(members[0])["context"].get("session_id", "")) if members else ""
    header, buffers = dhm.fetch_result(job_id)
    store.add_layer_product(group_id, header, buffers, kind=info["kind"], structure=info["structure"],
                            phase=info["phase"], layer_id=int(info["layer_id"]), members=members,
                            job_id=job_id, job_state="stored", group_spec=info.get("group_spec"),
                            recipe=info.get("recipe"),
                            recovered={"reason": reason, "original_session": session})
    dhm.acknowledge(job_id)
    store.update_dhm_group(group_id, job_state="acknowledged")
    report.stored.append(job_id)
