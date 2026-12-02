"""E-mail notification of the operator on error and on completion (T206).

A long unattended print should tell its operator when it stops with an error and when it has finished. This module
sends one plain-text mail per run to the ``email`` of the operator's user section in ``nanofactory.json``.

Configuration (``nanofactory.json``)::

    "notify": {
        "enabled": true,               # global switch; without this section nothing is sent
        "host": "smtp.example.org",
        "port": 587,
        "security": "starttls",        # "starttls" | "ssl" | "none"
        "sender": "nanofactory@example.org",
        "username": "nanofactory",     # optional; no login without it
        "passwordEnv": "NANOFACTORY_SMTP_PASSWORD",
        "timeout": 20.0
    },
    "user:Hannes": {..., "email": "...", "notify": false}   # per-user switch (default true)

The password never comes from the repository or the configuration file: it is read from the environment variable
named by ``passwordEnv`` or, if the optional package ``keyring`` is installed, from the Windows credential store
(service ``nanofactory-smtp``, the user name of the section).

Sending never blocks or breaks a print: :meth:`Notifier.send` returns at once and sends in a background thread with
the configured timeout; a failure is only logged. The thread is not a daemon, so a mail started at the end of a script
is still delivered (at most ``timeout`` seconds later).
"""
from __future__ import annotations

import logging
import os
import smtplib
import socket
import ssl
import threading
import time
import traceback
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.message import EmailMessage
from pathlib import Path
from typing import Any, Iterator, Optional

__all__ = ["MailSettings", "Notifier", "RunReport", "error_text", "completion_text", "notify_run", "resolve_notifier",
           "notifier_for_user"]

DEFAULT_PASSWORD_ENV = "NANOFACTORY_SMTP_PASSWORD"
KEYRING_SERVICE = "nanofactory-smtp"
LOG_TAIL_LINES = 40


@dataclass
class MailSettings:
    """ Mail server settings of the ``notify`` section.

    Parameters
    ----------
    enabled : bool
        Global switch. False (or a missing section) sends nothing.
    host : str
    port : int
    security : {"starttls", "ssl", "none"}
    sender : str
        ``From`` address.
    username : str, optional
        Login name; no login without it.
    password_env : str
        Name of the environment variable that holds the password.
    timeout_s : float
        Timeout of the connection and of every SMTP command.
    """

    enabled: bool = False
    host: str = ""
    port: int = 587
    security: str = "starttls"
    sender: str = ""
    username: Optional[str] = None
    password_env: str = DEFAULT_PASSWORD_ENV
    timeout_s: float = 20.0

    @classmethod
    def from_section(cls, section: Optional[dict[str, Any]]) -> "MailSettings":
        """ Build the settings from the ``notify`` section of the configuration (missing section: disabled). """

        section = dict(section or {})
        security = str(section.get("security", "starttls")).lower()
        if security not in ("starttls", "ssl", "none"):
            raise ValueError(f"notify.security must be 'starttls', 'ssl' or 'none', not {security!r}")
        return cls(enabled=bool(section.get("enabled", False)), host=str(section.get("host", "")),
                   port=int(section.get("port", 587)), security=security, sender=str(section.get("sender", "")),
                   username=section.get("username"),
                   password_env=str(section.get("passwordEnv", DEFAULT_PASSWORD_ENV)),
                   timeout_s=float(section.get("timeout", 20.0)))

    @property
    def usable(self) -> bool:
        """ True if mails can be sent at all (enabled, host and sender set). """

        return self.enabled and bool(self.host) and bool(self.sender)

    def password(self) -> Optional[str]:
        """ The login password from the environment or the credential store; None without a user name. """

        if not self.username:
            return None
        value = os.environ.get(self.password_env)
        if value:
            return value
        try:
            import keyring  # optional; Windows credential store
        except ImportError:
            return None
        try:
            return keyring.get_password(KEYRING_SERVICE, self.username)
        except Exception:  # noqa: BLE001 - a broken backend must not stop a print
            return None


class Notifier:
    """ Sends plain-text mails in the background; never raises from :meth:`send`.

    Parameters
    ----------
    settings : MailSettings
    recipient : str, optional
        Address of the operator. Without it (or with disabled settings) nothing is sent.
    logger : logging.Logger, optional
    """

    def __init__(self, settings: MailSettings, recipient: Optional[str], logger: Optional[logging.Logger] = None):
        self.settings = settings
        self.recipient = recipient or None
        self.log = logger or logging.getLogger("nanofactorysystem")
        self.threads: list[threading.Thread] = []
        self.sent: list[str] = []      # subjects that reached the server
        self.failed: list[str] = []    # "subject: error"

    @property
    def active(self) -> bool:
        return self.settings.usable and self.recipient is not None

    def send(self, subject: str, body: str) -> Optional[threading.Thread]:
        """ Start sending one mail; return the sending thread (None if nothing is sent). """

        if not self.active:
            self.log.debug(f"Mail not sent (notification off or no recipient): {subject}")
            return None
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = self.settings.sender
        message["To"] = self.recipient
        message.set_content(body)
        thread = threading.Thread(target=self._deliver, args=(message,), name="nanofactory-mail", daemon=False)
        self.threads.append(thread)
        thread.start()
        return thread

    def wait(self, timeout_s: Optional[float] = None) -> None:
        """ Wait for the mails started so far (tests, end of a script). """

        limit = self.settings.timeout_s * 3 if timeout_s is None else timeout_s
        end = time.monotonic() + limit
        for thread in self.threads:
            thread.join(max(0.0, end - time.monotonic()))

    def _deliver(self, message: EmailMessage) -> None:
        s = self.settings
        try:
            if s.security == "ssl":
                client = smtplib.SMTP_SSL(s.host, s.port, timeout=s.timeout_s,
                                          context=ssl.create_default_context())
            else:
                client = smtplib.SMTP(s.host, s.port, timeout=s.timeout_s)
            with client:
                if s.security == "starttls":
                    client.starttls(context=ssl.create_default_context())
                password = s.password()
                if s.username and password is not None:
                    client.login(s.username, password)
                elif s.username:
                    self.log.warning(f"No SMTP password in ${s.password_env} or the credential store; "
                                     f"sending without login")
                client.send_message(message)
            self.sent.append(message["Subject"])
            self.log.info(f"Mail sent to {self.recipient}: {message['Subject']}")
        except (OSError, smtplib.SMTPException, socket.timeout, ssl.SSLError) as error:
            self.failed.append(f"{message['Subject']}: {error}")
            self.log.error(f"Mail to {self.recipient} not sent ({type(error).__name__}: {error}): "
                           f"{message['Subject']}")
        except Exception as error:  # noqa: BLE001 - never let a mail problem surface in the print
            self.failed.append(f"{message['Subject']}: {error}")
            self.log.error(f"Mail to {self.recipient} not sent (unexpected {type(error).__name__}: {error})")


def notifier_for_user(user: str, logger: Optional[logging.Logger] = None, config=None) -> Notifier:
    """ Notifier for the operator ``user`` from the configuration (global and per-user switch). """

    if config is None:
        from nanofactorysystem.config import sysConfig as config
    log = logger or logging.getLogger("nanofactorysystem")
    try:
        settings = MailSettings.from_section(config.section("notify"))
    except (ValueError, TypeError) as error:
        log.error(f"Mail notification off: invalid notify section ({error})")
        settings = MailSettings()
    try:
        section = config.user(user)
    except RuntimeError:
        section = {}
    recipient = section.get("email") if section.get("notify", True) else None
    return Notifier(settings, recipient, log)


@dataclass
class RunReport:
    """ What a run tells its operator; filled while the run goes on.

    Parameters
    ----------
    kind : str
        ``"experiment"``, ``"substrate"``, ``"restart"`` or a chain name.
    name : str
        Experiment or substrate name.
    folders : list of Path
        Experiment folders of the run (the last one is the current one).
    context : dict
        Free fields for the error mail (``substrate``, ``structure``, ``layer``, …).
    """

    kind: str
    name: str
    folders: list[Path] = field(default_factory=list)
    context: dict[str, Any] = field(default_factory=dict)
    started: float = field(default_factory=time.time)

    def add_folder(self, folder: Optional[Path]) -> None:
        if folder is not None and Path(folder) not in self.folders:
            self.folders.append(Path(folder))


def _experiment_summary(folder: Path) -> Optional[dict[str, Any]]:
    try:
        from nanofactorysystem.storage import ExperimentStore
        from nanofactorysystem.storage.summary import summary
        return summary(ExperimentStore.open(Path(folder)).read(include_captures=False))
    except Exception:  # noqa: BLE001 - the mail is written with what is known
        return None


def _log_tail(folder: Optional[Path], lines: int = LOG_TAIL_LINES) -> str:
    if folder is None:
        return "(no experiment folder)"
    log = Path(folder) / "console.log"
    try:
        text = log.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return f"(no log at {log})"
    return "\n".join(text[-lines:])


def _duration(seconds: Optional[float]) -> str:
    if seconds is None:
        return "unknown"
    seconds = int(round(seconds))
    return f"{seconds // 3600:d} h {seconds % 3600 // 60:02d} min {seconds % 60:02d} s"


def _error_fields(error: BaseException) -> dict[str, Any]:
    """ Code-like details of an exception: part / line / layer stop of program errors, the A3200 message. """

    fields: dict[str, Any] = {"type": type(error).__name__}
    for name in ("key", "part", "line", "layer_stop"):
        value = getattr(error, name, None)
        if value is not None:
            fields["layer" if name == "key" else name] = value
    cause = error.__cause__ or error.__context__
    if cause is not None:
        fields["cause"] = f"{type(cause).__name__}: {cause}"
    return fields


def error_text(report: RunReport, error: BaseException) -> tuple[str, str]:
    """ Subject and body of the error mail. """

    folder = report.folders[-1] if report.folders else None
    data = _experiment_summary(folder) if folder is not None else None
    lines = [f"The {report.kind} '{report.name}' stopped with an error.", ""]
    if data:
        lines += [f"Experiment: {data.get('experiment_label') or '?'} (UUID {data.get('experiment_uuid') or '?'})",
                  f"Substrate:  {data.get('substrate_label') or '?'}",
                  f"Objective:  {data.get('objective') or '?'}, setup {data.get('setup') or '?'}"]
    for key, value in report.context.items():
        lines.append(f"{key.capitalize()}: {value}")
    if data:
        failed = [row for row in data.get("structures", []) if row.get("status") not in (None, "", "ok", "done")]
        for row in failed:
            lines.append(f"Structure {row['name']}: {row.get('status')} after {row.get('printed_layers')} of "
                         f"{row.get('n_layers')} layers")
    lines += ["", "Error:"]
    for key, value in _error_fields(error).items():
        lines.append(f"  {key}: {value}")
    lines += [f"  message: {error}", "",
              f"Folder: {folder if folder is not None else '(none)'}",
              f"Running since: {_duration(time.time() - report.started)}", "",
              "Traceback (last frames):",
              "".join(traceback.format_exception(type(error), error, error.__traceback__, limit=-4)).rstrip(), "",
              f"Last {LOG_TAIL_LINES} log lines:", _log_tail(folder)]
    label = data.get("experiment_label") if data else None
    subject = f"[Nanofactory] ERROR in {report.kind} {label or report.name}: {type(error).__name__}"
    return subject, "\n".join(lines)


def completion_text(report: RunReport) -> tuple[str, str]:
    """ Subject and body of the completion mail. """

    lines = [f"The {report.kind} '{report.name}' has finished after {_duration(time.time() - report.started)}.", ""]
    statuses = []
    for folder in report.folders:
        data = _experiment_summary(folder)
        if not data:
            lines += [f"Experiment folder {folder}: no summary readable", ""]
            continue
        statuses.append(data.get("status"))
        lines += [f"Experiment {data.get('experiment_label') or '?'} (UUID {data.get('experiment_uuid') or '?'}), "
                  f"status {data.get('status') or '?'}",
                  f"  printing time {_duration(data.get('duration_s'))}, estimated "
                  f"{_duration(data.get('estimated_s'))}",
                  f"  folder {folder}"]
        for row in data.get("structures", []):
            lines.append(f"  - {row['name']}: {row.get('status') or '?'}, {row.get('printed_layers')} of "
                         f"{row.get('n_layers')} layers")
        lines.append("")
    if not report.folders:
        lines.append("No experiment folder was written.")
    subject = f"[Nanofactory] finished: {report.kind} {report.name} ({len(report.folders)} experiment(s))"
    return subject, "\n".join(lines)


@contextmanager
def notify_run(notifier: Optional[Notifier], kind: str, name: str, **context) -> Iterator[RunReport]:
    """ Wrap a run: an error mail if it raises, a completion mail if it ends normally.

    The exception is always re-raised; mail problems are only logged. ``KeyboardInterrupt`` counts as an error
    (the operator stopped the run, the mail says so).

    Parameters
    ----------
    notifier : Notifier or None
        None (or an inactive notifier) sends nothing.
    kind, name : str
        See :class:`RunReport`.
    **context
        Extra fields for the error mail.

    Yields
    ------
    RunReport
        Add the experiment folders with :meth:`RunReport.add_folder`.
    """

    report = RunReport(kind, name, context=dict(context))
    try:
        yield report
    except BaseException as error:
        if notifier is not None and notifier.active:
            try:
                notifier.send(*error_text(report, error))
            except Exception as mail_error:  # noqa: BLE001
                notifier.log.error(f"Error mail not prepared: {mail_error}")
        raise
    else:
        if notifier is not None and notifier.active:
            try:
                notifier.send(*completion_text(report))
            except Exception as mail_error:  # noqa: BLE001
                notifier.log.error(f"Completion mail not prepared: {mail_error}")


def resolve_notifier(notify, user: str, logger: Optional[logging.Logger] = None, backend=None) -> Optional[Notifier]:
    """ The notifier of a run from the ``notify`` argument of the run functions.

    Parameters
    ----------
    notify : None, bool or Notifier
        None: from the configuration, but only on the real hardware (``backend`` None or ``"real"``), so dry runs
        never mail; True: from the configuration also for other backends; False: off; a Notifier: used as is.
    user : str
        Operator (user key of the configuration).
    logger : logging.Logger, optional
    backend : optional
        Backend argument of the run.

    Returns
    -------
    Notifier or None
    """

    if isinstance(notify, Notifier):
        return notify
    if notify is False:
        return None
    if notify is None and backend not in (None, "real"):
        return None
    return notifier_for_user(user, logger)
