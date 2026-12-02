# Mail to the operator on error and completion (T206)

Long unattended prints mail their operator when they stop with an error and when they have finished.
Module: `nanofactorysystem/notify.py`. Status 2026-12-02: implemented and tested against a local fake SMTP server;
**the mail server and account of the lab are not decided yet** (decision T206-a), so nothing is sent until the
`notify` section below exists.

## Who gets which mail

| Run | Mails | Where |
|---|---|---|
| `run_experiment` (single experiment, `mains/main*.py` through the spec) | one error mail or one completion mail | `experiment_spec.run_experiment(notify=…)` |
| `run_substrate` (substrate main) | **one** mail for the whole substrate (error mail of the experiment that failed, or the completion mail listing every experiment); the experiments themselves do not mail | `substrate_plan.run_substrate(notify=…)` |
| `mains/restart_experiment.py` | one error or completion mail; `--no-mail` switches it off | `restart()` |

Recipient: the `email` of the operator's user section (`user:<key>` of the experiment / substrate). Dry runs
(`backend="dummy"`) never mail unless `notify=True` or a `Notifier` is passed.

An **error mail** names experiment label and UUID, substrate, objective / setup, the failed structure(s) with the
printed layers, the error type, layer, part and last program line (for program errors), the A3200 message (task error
code, axis faults since T174), the cause chain, the last traceback frames, the last 40 lines of `console.log` and the
experiment folder. A run stopped with Ctrl+C also sends an error mail (`KeyboardInterrupt`).

A **completion mail** lists every experiment of the run with status, printing time vs. estimate, folder and the
status of each structure.

## Configuration (`~/nanofactory.json`)

```json
"notify": {
    "enabled": true,
    "host": "smtp.example.org",
    "port": 587,
    "security": "starttls",
    "sender": "nanofactory@example.org",
    "username": "nanofactory",
    "passwordEnv": "NANOFACTORY_SMTP_PASSWORD",
    "timeout": 20
},
"user:Hannes": { "...": "...", "email": "…", "notify": true }
```

- `security`: `starttls` (port 587), `ssl` (port 465) or `none` (only for a local relay).
- The password is **never** in the file or the repository: set the environment variable named by `passwordEnv`
  (`setx NANOFACTORY_SMTP_PASSWORD "…"` in a new console) or, with the optional package `keyring`, store it in the
  Windows credential store: `python -c "import keyring; keyring.set_password('nanofactory-smtp', '<username>', '<password>')"`.
- Switch off for one user: `"notify": false` in the user section; for everybody: `"enabled": false`.

## Behaviour

Sending runs in a background thread with the timeout (default 20 s per SMTP step) and never raises into the print; a
failed send appears only in the log (`Mail to … not sent (…)`). The thread is not a daemon, so a mail started at the end
of a script still goes out (the script waits at most about the timeout).

## Lab check

`_system/LAB_PC_CHECKS.md` A9.3: after the decision on server and account, send a test mail from the lab PC and run one
short real experiment with a deliberate stop (Ctrl+C after the first layer) and one to the end.

Test mail from the lab PC:

```python
from nanofactorysystem.notify import notifier_for_user
n = notifier_for_user("Hannes")
print(n.active)
n.send("[Nanofactory] test mail", "Test of the operator mail (T206).")
n.wait(); print(n.sent, n.failed)
```
