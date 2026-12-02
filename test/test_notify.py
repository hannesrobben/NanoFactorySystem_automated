"""Tests of the operator mail on error and completion (T206) against a local fake SMTP server (no real mail)."""
import email
import email.policy
import logging
import socket
import socketserver
import threading

import pytest

from nanofactorysystem.notify import (MailSettings, Notifier, RunReport, completion_text, error_text,
                                      notifier_for_user, notify_run, resolve_notifier)


class _SMTPHandler(socketserver.StreamRequestHandler):
    """Minimal SMTP dialogue (EHLO, MAIL, RCPT, DATA, QUIT); stores every message on the server."""

    def handle(self):
        def say(text):
            self.wfile.write((text + "\r\n").encode())

        say("220 fake ESMTP")
        envelope = {"to": [], "data": None}
        while True:
            line = self.rfile.readline()
            if not line:
                return
            command = line.decode(errors="replace").strip()
            upper = command.upper()
            if upper.startswith(("EHLO", "HELO")):
                say("250 fake")
            elif upper.startswith("MAIL FROM"):
                envelope["from"] = command[10:].strip()
                say("250 OK")
            elif upper.startswith("RCPT TO"):
                envelope["to"].append(command[8:].strip())
                say("250 OK")
            elif upper == "DATA":
                say("354 go ahead")
                data = []
                while True:
                    chunk = self.rfile.readline().decode(errors="replace")
                    if chunk in (".\r\n", ".\n", ""):
                        break
                    data.append(chunk)
                raw = "".join(data)
                envelope["raw"] = raw
                envelope["data"] = email.message_from_string(raw, policy=email.policy.default).get_content()
                envelope["subject"] = email.message_from_string(raw, policy=email.policy.default)["Subject"]
                self.server.messages.append(dict(envelope))
                say("250 queued")
            elif upper == "QUIT":
                say("221 bye")
                return
            else:
                say("250 OK")


@pytest.fixture
def smtp_server():
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _SMTPHandler)
    server.daemon_threads = True
    server.messages = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def settings_for(server, **kwargs):
    return MailSettings(enabled=True, host="127.0.0.1", port=server.server_address[1], security="none",
                        sender="nanofactory@test.invalid", timeout_s=5.0, **kwargs)


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_settings_from_section():
    assert not MailSettings.from_section(None).usable
    settings = MailSettings.from_section({"enabled": True, "host": "smtp.x", "port": 465, "security": "SSL",
                                          "sender": "a@b", "username": "u", "passwordEnv": "PW", "timeout": 3})
    assert settings.usable and settings.security == "ssl" and settings.port == 465 and settings.timeout_s == 3.0
    with pytest.raises(ValueError, match="security"):
        MailSettings.from_section({"security": "tls13"})


def test_password_from_environment_never_from_the_section(monkeypatch):
    settings = MailSettings.from_section({"username": "u", "passwordEnv": "NF_TEST_PW", "password": "leak"})
    monkeypatch.setenv("NF_TEST_PW", "secret")
    assert settings.password() == "secret"
    assert "leak" not in repr(settings)


def test_mail_reaches_the_server(smtp_server):
    notifier = Notifier(settings_for(smtp_server), "operator@test.invalid")
    assert notifier.send("subject 1", "body text") is not None
    notifier.wait()
    message, = smtp_server.messages
    assert "operator@test.invalid" in message["to"][0]
    assert message["subject"] == "subject 1" and "body text" in message["data"]
    assert notifier.sent == ["subject 1"] and notifier.failed == []


def test_disabled_or_without_recipient_sends_nothing(smtp_server):
    assert Notifier(settings_for(smtp_server), None).send("s", "b") is None
    off = settings_for(smtp_server)
    off.enabled = False
    assert Notifier(off, "operator@test.invalid").send("s", "b") is None
    assert smtp_server.messages == []


def test_unreachable_server_is_only_logged(caplog):
    settings = MailSettings(enabled=True, host="127.0.0.1", port=free_port(), security="none", sender="a@b",
                            timeout_s=2.0)
    notifier = Notifier(settings, "operator@test.invalid", logging.getLogger("test_notify"))
    with caplog.at_level(logging.ERROR, logger="test_notify"):
        notifier.send("lost", "body")  # returns at once, never raises
        notifier.wait()
    assert notifier.failed and notifier.failed[0].startswith("lost:")
    assert "not sent" in caplog.text


def test_user_switch_and_global_switch(test_config):
    test_config.config["notify"] = {"enabled": True, "host": "h", "sender": "s@x"}
    user = test_config.config["user:Test"]
    user["email"] = "test@test.invalid"
    assert notifier_for_user("Test").active
    user["notify"] = False
    assert not notifier_for_user("Test").active
    user["notify"] = True
    test_config.config["notify"]["enabled"] = False
    assert not notifier_for_user("Test").active


def test_dry_runs_do_not_mail_unless_asked(test_config):
    test_config.config["notify"] = {"enabled": True, "host": "h", "sender": "s@x"}
    test_config.config["user:Test"]["email"] = "test@test.invalid"
    assert resolve_notifier(None, "Test", backend="dummy") is None
    assert resolve_notifier(False, "Test") is None
    assert resolve_notifier(None, "Test").active
    assert resolve_notifier(True, "Test", backend="dummy").active


def test_notify_run_sends_error_mail_and_reraises(smtp_server, tmp_path):
    (tmp_path / "console.log").write_text("line a\nlast log line\n", encoding="utf-8")
    notifier = Notifier(settings_for(smtp_server), "operator@test.invalid")

    class FakeProgramError(RuntimeError):
        pass

    error = FakeProgramError("Program ended early: part 3 at line 68780 of 79991")
    error.key, error.part, error.line = 69, "program_x.069.part003.pgm", 68780
    with pytest.raises(FakeProgramError):
        with notify_run(notifier, "experiment", "doe", structure="surface") as report:
            report.add_folder(tmp_path)
            raise error
    notifier.wait()
    message, = smtp_server.messages
    body = message["data"]
    assert message["subject"] == "[Nanofactory] ERROR in experiment doe: FakeProgramError"
    for text in ("layer: 69", "part: program_x.069.part003.pgm", "line: 68780", "Structure: surface",
                 "last log line", str(tmp_path)):
        assert text in body


def test_notify_run_sends_completion_mail(smtp_server, tmp_path):
    notifier = Notifier(settings_for(smtp_server), "operator@test.invalid")
    with notify_run(notifier, "substrate", "S1") as report:
        report.add_folder(tmp_path / "missing")
    notifier.wait()
    message, = smtp_server.messages
    assert message["subject"] == "[Nanofactory] finished: substrate S1 (1 experiment(s))"
    assert "no summary readable" in message["data"]


def test_texts_without_server(tmp_path):
    report = RunReport("experiment", "e1")
    subject, body = error_text(report, KeyboardInterrupt())
    assert "KeyboardInterrupt" in subject and "(no experiment folder)" in body
    subject, body = completion_text(report)
    assert "No experiment folder was written." in body


def test_failing_dry_run_mails_the_operator(test_config, dummy_backend, no_sleep, tmp_path, smtp_server,
                                           monkeypatch):
    """A dry run that fails on purpose (early end) sends one error mail with the experiment and the cause."""
    import matplotlib
    matplotlib.use("Agg")
    from nanofactorysystem.aerobasic.programs.drawings.lines import Rectangle3D
    from nanofactorysystem.devices.coordinate_system import Point2D, Point3D
    from nanofactorysystem.experiment import PrintStoppedError
    from nanofactorysystem.experiment_spec import ExperimentSpec, StructureSpec, run_experiment

    spec = ExperimentSpec(
        name="mail_test", objective="Zeiss 20x", center=Point2D(1310, 19500), grid=(1, 1), skip_corner=True,
        structures=[StructureSpec("rect", Rectangle3D(Point3D(0, 0, -1), 20, 20, 2, hatch_size=2.0, slice_size=1.0,
                                                      velocity=1000, acceleration=500))])
    notifier = Notifier(settings_for(smtp_server), "operator@test.invalid")
    from nanofactorysystem.devices.aerotech import loader as loader_module
    monkeypatch.setattr(loader_module, "used_memory_gb", lambda: 4.0)
    original = dummy_backend.transport._program_start

    def start(task_id):  # every layer program ends in a task error (code 42), as in the T128 test
        dummy_backend.transport.program_error_next(error_code=42, running_polls=1)
        return original(task_id)

    dummy_backend.transport._program_start = start
    with pytest.raises(PrintStoppedError):
        run_experiment(spec, user="Test", resin_edges=[[5720, 22330], [-3333, 22420], [1660, 17212], [1200, 27190]],
                       path=tmp_path / "out", backend=dummy_backend, plane=dummy_backend.world.sample.plane(),
                       notify=notifier)
    notifier.wait()
    message, = smtp_server.messages
    body = message["data"]
    assert message["subject"].startswith("[Nanofactory] ERROR in experiment") and "PrintStoppedError" in body
    assert "ended in state error" in body and str(tmp_path / "out" / "mail_test") in body
    assert "UUID" in body
