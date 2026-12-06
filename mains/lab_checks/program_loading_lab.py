"""Lab tests for loading layer programs through the A3200 C library within a memory budget (T129).

Procedure and background: ``docs/guides/PROGRAM_LOADING_LAB_TESTS.md``; work order: ``docs/design/PROGRAM_LOADING.md``.

Known from ``library_load_check.py`` (2026-11-24): the ASCII interface (``A3200AsciiInterface.exe``, 32 bit)
cannot compile large programs; ``A3200ProgramLoad`` from 64-bit Python loads the full DOE layer 68
(1.25 M lines) in 129 s with a 19.3 GB peak in the loading process. The planned loader compiles in a
short-lived worker process, runs every part on task 1 and compiles the next part without a task while
the current one runs (add-ahead, T132; lab sessions 1 and 2 alternated tasks 1 and 2), and keeps the PC below a memory budget (32 GB RAM, at most 20-25 GB used). These steps measure what
that design needs:

``system``     RAM, A3200 processes (bitness, memory, command line, parent), services, task states, added programs.
``ladder``     load-only: the first N lines of a real layer program for several N, each in a fresh worker
               process: load time, peak memory per line, memory after disconnect, whether the program stays
               loaded after the worker exits, whether removing it works.
``precision``  load-only: the same synthetic program with 10 decimals, 5 decimals and trimmed numbers.
``ogm``        load-only: Motion Composer's compiled ``.ogm`` through the library (precompiling possible?).
``cycle``      dry run (laser gate forced off, galvo axes A/B only, no stage axes): synthetic parts printed
               alternately on tasks 1 and 2, the next part loaded while the current one runs; gaps between
               parts, last line of every part, memory timeline.
``sticky``     ASCII only, run LAST: after one refused LOAD, is only that program name blocked or every load?
               Restart the A3200 software afterwards.
``watch``      memory log (system and A3200/python processes) every few seconds until Ctrl+C.

Added for lab session 2 (T134, ``docs/guides/PROGRAM_LOADING_LAB_TESTS.md`` section "Session 2"):

``api``             copies the A3200 headers, lists reset/added-program/associate/compiler functions, the
                    ``A3200AddedProgram`` struct, the public .NET API of ``A3200\\DotNet`` and the controller
                    configuration files (parameter files, ``AerParam.pgm``) into ``<session>/api``.
``ogm-clean``       compile a part through the library (writes the ``.OGM``), remove it, load the ``.OGM`` of a
                    never-loaded name, and a renamed copy; which name removes each program.
``add-associate``   ``A3200ProgramAdd`` (compile without a task) and ``A3200ProgramAssociate`` (bind to a task).
``hold``            two programs (e.g. two full-layer ``.ogm``) loaded on tasks 1 and 2 at the same time; the
                    operator notes the INtime memory before, during and after.
``taskspeed``       dry run: the same synthetic program on task 1 and task 2, with the bare header and with the
                    header of a real layer (T132).
``runner``          dry run of the package's library loader (T129: ``LibraryLoader`` + ``ProgramRunner``) with
                    synthetic galvo parts; since T132 on task 1 with add-ahead (lab session 2 ran it alternating).
``recover-ascii``   recovery level R1: terminate ``A3200AsciiInterface.exe``; is it started again, and does LOAD
                    over ASCII work afterwards?
``reset``           recovery level R2: ``~RESETCONTROLLER`` over ASCII (or ``A3200Reset``; confirmation); which states
                    survive (axis enable, home, position, task states, added programs)?
``restart-service`` recovery level R3: ``Restart-Service A3200CommService`` (administrator); time until the
                    ASCII interface and the library are usable again, states before/after.

Added for lab session 3 (T153, ``docs/guides/PROGRAM_LOADING_LAB_TESTS.md`` section "Session 3"):

``ascii-names``     T152 on the real controller: the package's ``run_program_as_task`` loads a tiny program twice
                    (two fresh names), then an invalid one (refused), then the tiny one again (must load); the
                    names of the added programs before and after every attempt. No motion.
``recover-blocked`` R1 on a blocked name: block a program name with a refused LOAD, terminate the ASCII interface
                    (confirmation), and load valid content under the blocked name again.
``dotnet-build``    compile a layer (or its first ``--lines``) with ``Aerotech.AeroBasic.Builder.Build`` of the
                    .NET API in a 64-bit PowerShell; time and peak memory (stopped if the PC exceeds the budget),
                    then load the resulting ``.ogm`` through the library and remove it. No motion.
``layer-dry``       P5: a real layer program made dry (laser gate off, ``$AO`` 0, no Z move, stage XY shifted to the
                    current position), split at the budget part size and run through the package's
                    ``ProgramRunner`` on task 1 with add-ahead (T132): gaps, last lines, memory.

Added for lab session 3b (todo review 2026-11-26):

``states``          T101: task modes, ramp settings and the galvo rotation (A-only probe move of 0.05 mm) before and
                    after the mode lines of an IFOV layer program, after a program that sets nothing (task 1 and 2)
                    and after DefaultSetup: which states persist into the next program? Laser gate off.
``camera``          T102: grab time and mean grey value at several ``ExposureTime`` values: is the unit µs?
``path-limit``      T154: the tiny program loaded over ASCII at path lengths of 160 to 259 characters: where is
                    the limit of ``PROGRAM LOAD``? No motion.

Added for T215 (feasibility of task 2 with the task-1 parameters, maintainer 2026-12-06):

``task2-loaded``    dry: a layer program (``--file``) stays loaded on task 1 while task 2 runs the synthetic
                    ``taskspeed`` program with the real layer header (the use pattern of T165); ms per line and the
                    operator's INtime / A3200 status notes before, with both loaded, and after.

Since lab session 3 the ``system`` step lists the names of the added programs, and the INtime prompts of
``hold`` take a pasted block (end with an empty line).

Since lab session 3b every motion step (``cycle``, ``taskspeed``, ``runner``, ``layer-dry``) stops unless all
axes are enabled and homed, and ``ascii-names`` writes its execution copies to ``~/nfs_lab`` (short path).

Every step writes into one session folder (``--session``, default ``program_loading_lab_<date>`` in the
current directory); send that folder back. Standard library only; the script never switches the laser on.
"""
from __future__ import annotations

import argparse
import csv
import ctypes
import datetime
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import time
from ctypes import wintypes
from pathlib import Path
from typing import Optional

ASCII_HOST, ASCII_PORT = "127.0.0.1", 8000
DLL_DEFAULT = r"C:\Program Files (x86)\Aerotech\A3200\CLibrary\Bin64\A3200C64.dll"
TASK_STATES = {0: "unavailable", 1: "inactive", 2: "idle", 3: "program_ready", 4: "program_running",
               5: "programfeed_held", 6: "program_paused", 7: "program_complete", 8: "error", 9: "queue"}
PROCESS_PATTERN = r"(?i)a3200|aerotech|composer|intime|python"
GB = 1024 ** 3
DEFAULT_KB_PER_LINE = 19.7  # lab session 1 (2026-11-24): 19.6 kB per line, linear from 50k to 400k lines
SEARCH_ROOTS = [r"C:\Program Files (x86)\Aerotech", r"C:\Program Files\Aerotech"]
CONFIG_ROOTS = [r"C:\ProgramData\Aerotech", r"C:\Users\Public\Documents\Aerotech",
                str(Path.home() / "Documents" / "Aerotech"), str(Path.home() / "Documents" / "A3200")]
ASCII_REPLY_TIMEOUT = 60.0  # an ASCII LOAD got no reply within 600 s in lab session 1
STALE_MINUTES = 60  # A3200 processes older than this were not restarted for the session
AXES = ("X", "Y", "Z", "A", "B")
TINY_PROGRAM = ["' tiny valid program, program_loading_lab.py", "DWELL 0.01", "END PROGRAM"]
# Mode lines of a generated layer program (test/golden/binary_grating_ifov_63x.txt, "Basic configuration")
REAL_HEADER = ["LOOKAHEAD FAST", "CRITICAL START", "METRIC", "SECONDS", "ABSOLUTE", "VELOCITY ON", "WAIT MODE AUTO"]
RESET_SIGNATURE = r"\bA3200Reset\s*\(\s*A3200Handle\s+\w+\s*\)"


# ============================================================================================ memory

class _MemoryStatusEx(ctypes.Structure):
    _fields_ = [("dwLength", wintypes.DWORD), ("dwMemoryLoad", wintypes.DWORD),
                ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]


class _ProcessMemoryCounters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
                ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
                ("PrivateUsage", ctypes.c_size_t)]


def system_memory() -> dict:
    """ Physical memory of the PC in GB (total, available, used) and the commit limit (RAM + page file). """

    status = _MemoryStatusEx()
    status.dwLength = ctypes.sizeof(status)
    ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status))
    total, available = status.ullTotalPhys / GB, status.ullAvailPhys / GB
    return {"total_gb": round(total, 2), "available_gb": round(available, 2), "used_gb": round(total - available, 2),
            "commit_limit_gb": round(status.ullTotalPageFile / GB, 2),
            "commit_available_gb": round(status.ullAvailPageFile / GB, 2)}


def process_memory(pid: Optional[int] = None) -> Optional[dict]:
    """ Working set and private bytes (current and peak) of a process in GB; None if not accessible. """

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.K32GetProcessMemoryInfo.argtypes = [ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD]
    if pid is None or pid == os.getpid():
        handle, close = ctypes.c_void_p(-1), False  # pseudo handle of the current process
    else:
        raw = kernel32.OpenProcess(0x1000 | 0x0010, False, pid)  # QUERY_LIMITED_INFORMATION | VM_READ
        if not raw:
            return None
        handle, close = ctypes.c_void_p(raw), True
    try:
        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        if not kernel32.K32GetProcessMemoryInfo(handle, ctypes.byref(counters), counters.cb):
            return None
        return {"working_set_gb": round(counters.WorkingSetSize / GB, 3),
                "peak_working_set_gb": round(counters.PeakWorkingSetSize / GB, 3),
                "private_gb": round(counters.PrivateUsage / GB, 3),
                "peak_private_gb": round(counters.PeakPagefileUsage / GB, 3)}
    finally:
        if close:
            kernel32.CloseHandle(handle)


def process_bitness(pid: int) -> str:
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    raw = kernel32.OpenProcess(0x1000, False, pid)
    if not raw:
        return "unknown (access denied)"
    try:
        wow64 = ctypes.c_int(0)
        kernel32.IsWow64Process(ctypes.c_void_p(raw), ctypes.byref(wow64))
        return "32 bit" if wow64.value else "64 bit"
    finally:
        kernel32.CloseHandle(ctypes.c_void_p(raw))


def processes(pattern: str = PROCESS_PATTERN) -> list[dict]:
    """ Matching processes with name, PID, parent, command line and start time (PowerShell CIM query). """

    script = ("Get-CimInstance Win32_Process | Select-Object Name,ProcessId,ParentProcessId,CommandLine,"
              "@{n='Created';e={if ($_.CreationDate) { $_.CreationDate.ToString('s') } else { $null }}} "
              "| ConvertTo-Json -Compress")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True)
    try:
        rows = json.loads(out.stdout.decode("utf-8", errors="replace") or "[]")
    except json.JSONDecodeError:
        return []
    rows = rows if isinstance(rows, list) else [rows]
    return [{"name": r["Name"], "pid": r["ProcessId"], "parent": r["ParentProcessId"],
             "command_line": r.get("CommandLine"), "created": r.get("Created"),
             "age_min": process_age_minutes(r.get("Created"))}
            for r in rows if re.search(pattern, r.get("Name") or "")]


def process_age_minutes(created: Optional[str], now: Optional[datetime.datetime] = None) -> Optional[float]:
    """ Minutes since a process start time in ISO format (``None`` if unknown). """

    if not created:
        return None
    try:
        start = datetime.datetime.fromisoformat(created)
    except ValueError:
        return None
    return round(((now or datetime.datetime.now()) - start).total_seconds() / 60, 1)


def stale_a3200_processes(rows: list[dict], limit_minutes: float = STALE_MINUTES) -> list[str]:
    """ A3200 processes started more than ``limit_minutes`` ago: the software was not restarted for the session. """

    return [f"{r['name']} (PID {r['pid']}, started {r['created']})" for r in rows
            if (r.get("name") or "").lower().startswith("a3200") and (r.get("age_min") or 0) > limit_minutes]


def pid_of(name: str) -> Optional[int]:
    return next((r["pid"] for r in processes() if r["name"].lower() == name.lower()), None)


def services() -> list[dict]:
    script = ("Get-CimInstance Win32_Service | Where-Object { $_.PathName -match 'Aerotech|A3200|INtime' } "
              "| Select-Object Name,DisplayName,State,StartMode,PathName | ConvertTo-Json -Compress")
    out = subprocess.run(["powershell", "-NoProfile", "-Command", script], capture_output=True)
    try:
        rows = json.loads(out.stdout.decode("utf-8", errors="replace") or "[]")
    except json.JSONDecodeError:
        return []
    return rows if isinstance(rows, list) else [rows]


# ============================================================================================ programs

def count_lines(path: Path) -> int:
    with open(path, "rb") as f:
        return sum(chunk.count(b"\n") for chunk in iter(lambda: f.read(1 << 20), b""))


def read_lines(path: Path) -> list[str]:
    return path.read_text(errors="replace").splitlines()


_MOTION = re.compile(r"^\s*(RAPID|LINEAR|G0|G1)\b", re.IGNORECASE)


def truncated_program(lines: list[str], n_lines: int) -> list[str]:
    """ The first lines of a program plus its footer (the lines after its last move), ``n_lines`` in total.

    For load (compile) tests only: the program is a valid AeroBasic program of the requested length, but
    it does not print the layer.
    """

    last_move = max(i for i, line in enumerate(lines) if _MOTION.match(line))
    footer = lines[last_move + 1:]
    if n_lines >= len(lines):
        return list(lines)
    return lines[:max(n_lines - len(footer), 1)] + footer


def synthetic_program(n_lines: int, *, decimals: int = 10, trim: bool = False, segment_um: float = 2.0,
                      feed: float = 5.0, title: str = "synthetic", header_style: str = "bare") -> list[str]:
    """ Dry galvo program: laser gate forced off, axes A and B only, no stage axes, exactly ``n_lines`` lines.

    The galvo sweeps in ``segment_um`` steps between -0.05 and +0.05 mm and moves 1 µm in B per sweep.
    ``header_style="real"`` adds the mode lines of a generated layer program (``REAL_HEADER``: lookahead,
    critical section, metric, seconds, ...) and closes the critical section in the footer.
    """

    first = f"' {title}: dry galvo program (laser gate off, axes A/B only), program_loading_lab.py"
    if header_style == "bare":
        header = [first, "ABSOLUTE", "VELOCITY ON", "GALVO LASEROVERRIDE A OFF", f"F{feed:g}", "RAPID A0 B0"]
        footer = ["GALVO LASEROVERRIDE A OFF", "END PROGRAM"]
    elif header_style == "real":
        header = [first, *REAL_HEADER, "GALVO LASEROVERRIDE A OFF", f"F{feed:g}", "RAPID A0 B0"]
        footer = ["CRITICAL END", "GALVO LASEROVERRIDE A OFF", "END PROGRAM"]
    else:
        raise ValueError(f"Unknown header style {header_style!r}")
    n_body = n_lines - len(header) - len(footer)
    if n_body < 1:
        raise ValueError(f"A synthetic program needs at least {len(header) + len(footer) + 1} lines")
    step, steps = segment_um / 1000, int(round(0.1 / (segment_um / 1000)))

    def number(value: float) -> str:
        text = f"{value:.{decimals}f}"
        return (text.rstrip("0").rstrip(".") or "0") if trim else text

    body = []
    for i in range(n_body):
        sweep, k = divmod(i, steps)
        a = -0.05 + (k if sweep % 2 == 0 else steps - k) * step
        b = -0.05 + (sweep % 100) * 0.001
        body.append(f"{'RAPID' if i % 2 == 0 else 'LINEAR'} A{number(a)} B{number(b)}")
    return header + body + footer


def write_program(path: Path, lines: list[str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path


def source_line_count(path: Path) -> Optional[int]:
    """ Lines of the AeroBasic source: the file itself, or for a compiled ``.ogm`` the ``.pgm`` next to it.

    Lab session 1 counted line breaks in the binary ``.ogm`` and reported a wrong memory per line.
    """

    if path.suffix.lower() == ".ogm":
        source = path.with_suffix(".pgm")
        return count_lines(source) if source.is_file() else None
    return count_lines(path)


def compiled_file(source: Path) -> Optional[Path]:
    """ The ``.ogm`` that a library load wrote next to ``source`` (any case of the name), if present. """

    stem = source.stem.lower()
    return next((p for p in source.parent.iterdir() if p.stem.lower() == stem and p.suffix.lower() == ".ogm"), None)


def program_name_candidates(path: Path) -> list[str]:
    """ Names under which the controller may list a loaded program, most likely first. """

    names = [path.name, path.stem + ".pgm", path.stem + ".ogm", path.stem]
    names += [name.upper() for name in names]
    return list(dict.fromkeys(names))


def parse_axis_states(data: str, axes: tuple[str, ...] = AXES) -> dict:
    """ Reply of ``~STATUS (<axis>, DriveStatus) (<axis>, AxisStatus) (<axis>, PositionFeedback) ...``.

    Bit 0 of DriveStatus is "enabled", bit 0 of AxisStatus is "homed"
    (``nanofactorysystem.aerobasic.constants.axes``).
    """

    values = data.replace(",", ".").split()
    states = {}
    for i, axis in enumerate(axes):
        drive, status, position = values[3 * i:3 * i + 3]
        states[axis] = {"enabled": bool(int(float(drive)) & 1), "homed": bool(int(float(status)) & 1),
                        "position": float(position)}
    return states


def prototype(header_text: str, name: str) -> Optional[str]:
    """ The declaration of function ``name`` in C header text, whitespace normalised. """

    match = re.search(rf"[\w\s\*]*\b{name}\s*\([^;{{}}]*\)\s*;", header_text)
    return " ".join(match.group(0).split()) if match else None


# ============================================================================================ controller

class _AddedProgram(ctypes.Structure):
    """ ``A3200AddedProgram`` of ``A3200Program.h``: name, mask of the associated tasks, reserved words. """

    _fields_ = [("name", ctypes.c_char * 128), ("associatedTasks", ctypes.c_uint32), ("spare", wintypes.DWORD * 8)]


class Library:
    """ The A3200 C library functions used here (prototypes checked by ``library_load_check.py inspect``). """

    def __init__(self, dll: str = DLL_DEFAULT):
        self._dll_directory = os.add_dll_directory(str(Path(dll).parent))
        self.lib = lib = ctypes.WinDLL(dll)
        handle, task, text, dword = ctypes.c_void_p, ctypes.c_int, ctypes.c_char_p, wintypes.DWORD
        signatures = {
            "A3200Connect": [ctypes.POINTER(ctypes.c_void_p)], "A3200Disconnect": [handle],
            "A3200ProgramLoad": [handle, task, text], "A3200ProgramStart": [handle, task],
            "A3200ProgramStop": [handle, task], "A3200ProgramStopAndWait": [handle, task, dword],
            "A3200ProgramRemove": [handle, text], "A3200ProgramGetTaskState": [handle, task, ctypes.POINTER(ctypes.c_int)],
            "A3200ProgramGetAddedProgramCount": [handle, ctypes.POINTER(dword)],
            "A3200GetLastErrorString": [ctypes.c_char_p, dword],
            "A3200ProgramAdd": [handle, text], "A3200ProgramAssociate": [handle, task, text],
            "A3200ProgramGetAddedPrograms": [handle, ctypes.POINTER(_AddedProgram), dword],
        }
        for name, argtypes in signatures.items():
            getattr(lib, name).argtypes = argtypes
            getattr(lib, name).restype = ctypes.c_int
        self.handle = ctypes.c_void_p()
        self._check(lib.A3200Connect(ctypes.byref(self.handle)), "A3200Connect")

    def exported(self, name: str) -> bool:
        try:
            getattr(self.lib, name)
            return True
        except AttributeError:
            return False

    def add(self, path: Path) -> tuple[bool, str]:
        """ ``A3200ProgramAdd``: compile and add a program without associating it with a task. """

        ok = self.lib.A3200ProgramAdd(self.handle, str(path.resolve()).encode("mbcs"))
        return bool(ok), "" if ok else self.error()

    def associate(self, task_id: int, name: str) -> tuple[bool, str]:
        ok = self.lib.A3200ProgramAssociate(self.handle, task_id, name.encode("mbcs"))
        return bool(ok), "" if ok else self.error()

    def reset(self) -> tuple[bool, str]:
        """ ``A3200Reset(handle)``; the caller has checked the prototype in the installed headers. """

        function = self.lib.A3200Reset
        function.argtypes, function.restype = [ctypes.c_void_p], ctypes.c_int
        ok = function(self.handle)
        return bool(ok), "" if ok else self.error()

    def remove_verified(self, path: Path) -> tuple[Optional[str], list[dict]]:
        """ Remove a program by trying the candidate names until the added-program count drops.

        Returns the name that removed it (``None`` if none did) and every attempt with its result.
        """

        attempts, before = [], self.added_programs()
        for name in program_name_candidates(path):
            ok, error = self.remove(name)
            after = self.added_programs()
            attempts.append({"name": name, "ok": ok, "error": error, "count": after})
            if before is not None and after is not None and after < before:
                return name, attempts
        return None, attempts

    def error(self) -> str:
        buffer = ctypes.create_string_buffer(2048)
        self.lib.A3200GetLastErrorString(buffer, 2048)
        return buffer.value.decode(errors="replace")

    def _check(self, ok: int, what: str) -> None:
        if not ok:
            raise RuntimeError(f"{what} failed: {self.error()}")

    def load(self, task_id: int, path: Path) -> tuple[bool, str]:
        ok = self.lib.A3200ProgramLoad(self.handle, task_id, str(path.resolve()).encode("mbcs"))
        return bool(ok), "" if ok else self.error()

    def start(self, task_id: int) -> None:
        self._check(self.lib.A3200ProgramStart(self.handle, task_id), f"A3200ProgramStart({task_id})")

    def stop_and_wait(self, task_id: int, timeout_ms: int = 10000) -> bool:
        return bool(self.lib.A3200ProgramStopAndWait(self.handle, task_id, timeout_ms))

    def remove(self, name: str) -> tuple[bool, str]:
        ok = self.lib.A3200ProgramRemove(self.handle, name.encode("mbcs"))
        return bool(ok), "" if ok else self.error()

    def state(self, task_id: int) -> str:
        value = ctypes.c_int(-1)
        if not self.lib.A3200ProgramGetTaskState(self.handle, task_id, ctypes.byref(value)):
            return f"query failed: {self.error()}"
        return TASK_STATES.get(value.value, str(value.value))

    def added_programs(self) -> Optional[int]:
        count = wintypes.DWORD(0)
        return count.value if self.lib.A3200ProgramGetAddedProgramCount(self.handle, ctypes.byref(count)) else None

    def added_program_list(self) -> Optional[list[dict]]:
        """ Name and associated tasks of every added program (``A3200ProgramGetAddedPrograms``), None on failure. """

        count = self.added_programs()
        if count is None:
            return None
        if count == 0:
            return []
        array = (_AddedProgram * count)()
        if not self.lib.A3200ProgramGetAddedPrograms(self.handle, array, count):
            return None
        return [{"name": p.name.decode(errors="replace"),
                 "tasks": [t for t in range(32) if p.associatedTasks >> t & 1]} for p in array]

    def close(self) -> None:
        if self.handle:
            self.lib.A3200Disconnect(self.handle)
            self.handle = ctypes.c_void_p()


class Ascii:
    """ Minimal ASCII command interface client (reply: return character + data + newline). """

    def __init__(self, timeout: float = ASCII_REPLY_TIMEOUT):
        self.sock = socket.create_connection((ASCII_HOST, ASCII_PORT), timeout=10)
        self.sock.settimeout(timeout)
        self.timeout = timeout

    def send(self, command: str) -> tuple[str, str, float]:
        start = time.time()
        self.sock.sendall((command + "\n").encode("ascii"))
        reply = b""
        while not reply.endswith(b"\n"):
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("ASCII interface closed the connection")
            reply += chunk
        text = reply.decode("ascii", errors="replace").strip()
        return text[:1], text[1:], time.time() - start

    def line(self, task_id: int) -> Optional[int]:
        code, data, _ = self.send(f"~STATUS ({task_id}, ProgramLineNumber)")
        return int(float(data.split()[0])) if code == "%" and data else None

    def last_error(self) -> str:
        return self.send("~LASTERROR")[1]

    def close(self) -> None:
        self.sock.close()


def try_ascii(timeout: float = ASCII_REPLY_TIMEOUT) -> Optional[Ascii]:
    try:
        return Ascii(timeout)
    except OSError:
        return None


def axes_not_ready(axes: dict, required: tuple[str, ...] = AXES) -> list[str]:
    """ Axes of ``required`` that are not enabled and homed, as text (``axes`` as from :func:`axis_states`). """

    missing = []
    for axis in required:
        state = axes.get(axis, {})
        if not (state.get("enabled") and state.get("homed")):
            missing.append(f"{axis} (enabled={state.get('enabled')}, homed={state.get('homed')})")
    return missing


def require_axes_ready(session: "Session", args, required: tuple[str, ...] = AXES) -> None:
    """ Stop a motion step unless every axis is enabled and homed.

    Lab session 3 ran its motion steps with disabled, unhomed axes (after the R2 reset and after PC restarts);
    every program then ended in a task error at its first motion line.
    """

    client = try_ascii(args.reply_timeout)
    if client is None:
        session.log("ASCII interface not reachable. Stopped.")
        sys.exit(1)
    try:
        axes = axis_states(client)
    finally:
        client.close()
    missing = axes_not_ready(axes, required)
    if missing:
        session.record("axes_not_ready", {"axes": axes, "missing": missing})
        session.log(f"Axes not ready: {', '.join(missing)}. Enable and home all axes (as after starting the Femtika "
                    f"software or in Motion Composer), check with 'system', then repeat. Stopped.")
        sys.exit(1)


def ascii_task_state(client: Ascii, task_id: int) -> str:
    code, data, _ = client.send(f"~STATUS ({task_id}, TaskState)")
    return TASK_STATES.get(int(float(data)), data) if code == "%" and data else f"{code}{data}"


def ascii_load_probe(folder: Path, task_id: int, timeout: float = ASCII_REPLY_TIMEOUT) -> dict:
    """ Load, stop and remove a tiny valid program over ASCII: does LOAD over the ASCII interface work?

    Runs only on an idle task. A refusal or a missing reply means the interface is in the blocked state
    of 2026-11-21/24 (restart needed).
    """

    path = write_program(folder / "probe_tiny.pgm", TINY_PROGRAM)
    client = try_ascii(timeout)
    if client is None:
        return {"reachable": False, "ok": False, "error": "ASCII interface not reachable"}
    try:
        state = ascii_task_state(client, task_id)
        if state != "idle":
            return {"reachable": True, "ok": None, "error": f"task {task_id} is {state}, probe skipped"}
        code, data, seconds = client.send(f'PROGRAM {task_id} LOAD "{path.resolve()}"')
        error = client.last_error() if code != "%" else ""
        client.send(f"PROGRAM {task_id} STOP")
        client.send(f'REMOVEPROGRAM "{path.name}"')
        return {"reachable": True, "ok": code == "%", "reply": code + data, "seconds": round(seconds, 2),
                "error": error}
    except (TimeoutError, OSError) as error:
        return {"reachable": True, "ok": False, "error": f"no reply within {timeout} s ({error})"}
    finally:
        client.close()


def axis_states(client: Ascii) -> dict:
    query = " ".join(f"({a}, DriveStatus) ({a}, AxisStatus) ({a}, PositionFeedback)" for a in AXES)
    code, data, _ = client.send(f"~STATUS {query}")
    if code != "%":
        return {"error": f"{code}{data}"}
    try:
        return parse_axis_states(data)
    except (ValueError, IndexError):
        return {"error": f"unexpected reply {data!r}"}


def controller_snapshot(dll: str, timeout: float = ASCII_REPLY_TIMEOUT) -> dict:
    """ Task states and added programs (library), axis states (ASCII) and the A3200 processes. """

    snapshot: dict = {"time": datetime.datetime.now().isoformat(timespec="seconds")}
    try:
        lib = Library(dll)
        snapshot["tasks"] = {t: lib.state(t) for t in (1, 2)}
        snapshot["added_programs"] = lib.added_programs()
        snapshot["added_names"] = lib.added_program_list()
        lib.close()
    except (OSError, RuntimeError) as error:
        snapshot["library"] = f"not usable: {error}"
    client = try_ascii(timeout)
    if client:
        try:
            snapshot["axes"] = axis_states(client)
        except (TimeoutError, OSError) as error:
            snapshot["axes"] = {"error": str(error)}
        client.close()
    else:
        snapshot["axes"] = {"error": "ASCII interface not reachable"}
    snapshot["processes"] = [{k: r[k] for k in ("name", "pid", "created")} for r in processes()
                             if r["name"].lower().startswith("a3200")]
    return snapshot


# ============================================================================================ session

class Session:
    """ One folder for all steps of a lab session; every step appends to ``results.jsonl`` and ``log.txt``. """

    def __init__(self, folder: Path):
        self.folder = folder
        self.folder.mkdir(parents=True, exist_ok=True)
        self.programs = folder / "programs"

    def log(self, text: str = "") -> None:
        print(text)
        with open(self.folder / "log.txt", "a", encoding="utf-8") as f:
            f.write(f"{datetime.datetime.now():%H:%M:%S}  {text}\n")

    def record(self, step: str, data: dict) -> None:
        entry = {"time": datetime.datetime.now().isoformat(timespec="seconds"), "step": step, **data}
        with open(self.folder / "results.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps(entry, default=str) + "\n")


def kb_per_line_estimate(session: Session) -> float:
    """ Largest peak memory per line measured so far in this session (default 16 kB). """

    values = [DEFAULT_KB_PER_LINE]
    path = session.folder / "results.jsonl"
    if path.is_file():
        for line in path.read_text(encoding="utf-8").splitlines():
            entry = json.loads(line)
            if entry.get("ok") and entry.get("kb_per_line"):
                values.append(entry["kb_per_line"])
    return max(values[1:] or values)


def fits_budget(session: Session, n_lines: int, budget_gb: float) -> tuple[bool, str]:
    need = n_lines * kb_per_line_estimate(session) * 1024 / GB * 1.2
    memory = system_memory()
    text = (f"estimated peak {need:.1f} GB, PC uses {memory['used_gb']:.1f} of {memory['total_gb']:.1f} GB, "
            f"budget {budget_gb:.0f} GB")
    return memory["used_gb"] + need <= budget_gb, text


def run_worker(path: Path, task_id: int, dll: str, keep: bool, *, source_lines: Optional[int] = None,
               mode: str = "load") -> subprocess.Popen:
    cmd = [sys.executable, __file__, "_worker", "--file", str(path), "--task", str(task_id), "--dll", dll,
           "--mode", mode]
    if keep:
        cmd.append("--keep")
    if source_lines is not None:
        cmd += ["--source-lines", str(source_lines)]
    return subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def worker_result(proc: subprocess.Popen, timeout: float = 1800) -> dict:
    out, err = proc.communicate(timeout=timeout)
    lines = [line for line in out.splitlines() if line.startswith("{")]
    if not lines:
        return {"ok": False, "error": f"worker gave no result (exit {proc.returncode}): {err.strip()[-500:]}"}
    return json.loads(lines[-1])


def worker(args) -> None:
    """ Hidden step: load one program in this process, report memory, optionally remove it again. """

    path, task_id = Path(args.file), args.task
    lib = Library(args.dll)
    lines = args.source_lines if args.source_lines is not None else source_line_count(path)
    result = {"file": str(path), "task": task_id, "mode": args.mode, "lines": lines,
              "mb": round(path.stat().st_size / 1e6, 1), "state_before": lib.state(task_id),
              "added_before": lib.added_programs(), "memory_before": process_memory()}
    start = time.time()
    if args.mode == "add":
        # Compile and add without a task, then bind the added program to the task by name
        ok, error = lib.add(path)
        result.update(add_s=round(time.time() - start, 1), added_after_add=lib.added_programs(),
                      state_after_add=lib.state(task_id), associations=[])
        if ok:
            associate_start = time.time()
            for name in program_name_candidates(path):
                done, why = lib.associate(task_id, name)
                result["associations"].append({"name": name, "ok": done, "error": why,
                                               "state": lib.state(task_id)})
                if done:
                    break
            result["associate_s"] = round(time.time() - associate_start, 2)
            ok = lib.state(task_id) == "program_ready"
            error = "" if ok else "no candidate name made the task program_ready"
    else:
        ok, error = lib.load(task_id, path)
    result.update(ok=ok, error=error, load_s=round(time.time() - start, 1), memory_after_load=process_memory(),
                  state_after=lib.state(task_id), added_after=lib.added_programs())
    peak = result["memory_after_load"]["peak_private_gb"] - result["memory_before"]["private_gb"]
    result["kb_per_line"] = round(peak * GB / 1024 / lines, 2) if ok and lines else None
    if not args.keep:
        result["stopped"] = lib.stop_and_wait(task_id)
        name, attempts = lib.remove_verified(path)
        result["removed"], result["removed_as"], result["remove_attempts"] = name is not None, name, attempts
        result["remove_error"] = "" if name else "no candidate name lowered the added-program count"
        result["added_after_remove"] = lib.added_programs()
        result["state_after_remove"] = lib.state(task_id)
    lib.close()
    result["memory_after_disconnect"] = process_memory()
    print(json.dumps(result))


def require_idle(lib: Library, task_id: int, session: Session) -> None:
    state = lib.state(task_id)
    if state != "idle":
        session.log(f"Task {task_id} is {state}, not idle (tasks 1 and 2 are usable, 3 is inactive). Stopped.")
        sys.exit(1)


# ============================================================================================ steps

def step_system(session: Session, args) -> None:
    memory = system_memory()
    session.log(f"RAM: {memory}")
    rows = []
    for proc in processes():
        mem = process_memory(proc["pid"]) or {}
        rows.append({**proc, "bitness": process_bitness(proc["pid"]), **mem})
        session.log(f"  {proc['name']:<32} PID {proc['pid']:>6} parent {proc['parent']:>6} {rows[-1]['bitness']:<22} "
                    f"WS {mem.get('working_set_gb', '?')} GB  private {mem.get('private_gb', '?')} GB  "
                    f"started {proc.get('created')}")
    stale = stale_a3200_processes(rows)
    if stale:
        session.log(f"WARNING: A3200 processes older than {STALE_MINUTES} min: {', '.join(stale)}. If you restarted "
                    f"the A3200 software for this session, it did not take effect. Restart it and repeat 'system'.")
    svc = services()
    session.log("Services: " + "; ".join(f"{s.get('Name')} ({s.get('State')}, {s.get('StartMode')})" for s in svc))
    tasks, added, names = {}, None, None
    try:
        lib = Library(args.dll)
        tasks = {t: lib.state(t) for t in range(1, 5)}
        added = lib.added_programs()
        names = lib.added_program_list()
        lib.close()
    except (OSError, RuntimeError) as error:
        session.log(f"Library not usable: {error}")
    session.log(f"Task states: {tasks}; programs added on the controller: {added}"
                + ("  (expected 0 after a restart)" if added else ""))
    if names:
        session.log("Added programs (name, associated tasks): "
                    + "; ".join(f"{n['name']} {n['tasks']}" for n in names))
    ascii_client = try_ascii(args.reply_timeout)
    ascii_state, axes = "not reachable", {}
    if ascii_client:
        code, data, _ = ascii_client.send("~STATUS (1, TaskState)")
        ascii_state = f"reply {code}{data}"
        axes = axis_states(ascii_client)
        ascii_client.close()
    session.log(f"ASCII interface: {ascii_state}; axes: {axes}")
    probe = ascii_load_probe(session.programs, args.task, args.reply_timeout) if not args.no_probe else None
    if probe is not None:
        session.log(f"ASCII LOAD probe (tiny program on task {args.task}): {probe}")
        if probe.get("reachable") and probe.get("ok") is False:
            session.log("The ASCII interface refuses LOAD: restart the A3200 software before the other steps.")
    session.record("system", {"memory": memory, "processes": rows, "services": svc, "tasks": tasks,
                              "added_programs": added, "added_names": names, "ascii": ascii_state, "axes": axes,
                              "ascii_load_probe": probe,
                              "stale_a3200_processes": stale})


def step_ladder(session: Session, args) -> None:
    source = Path(args.file)
    lines = read_lines(source)
    session.log(f"Ladder from {source.name} ({len(lines)} lines), sizes {args.sizes}, task {args.task}")
    lib = Library(args.dll)
    require_idle(lib, args.task, session)
    lib.close()
    for n in args.sizes:
        ok, text = fits_budget(session, n, args.budget_gb)
        if not ok:
            session.log(f"{n:>9} lines: skipped, {text}")
            session.record("ladder", {"lines": n, "skipped": text})
            continue
        path = write_program(session.programs / f"ladder_{n}.pgm", truncated_program(lines, n))
        session.log(f"{n:>9} lines: loading in a worker ({text}) ...")
        result = worker_result(run_worker(path, args.task, args.dll, keep=True))
        # After the worker has exited: is the program still loaded? Then remove it from here.
        lib = Library(args.dll)
        result["state_after_worker_exit"] = lib.state(args.task)
        result["stopped"] = lib.stop_and_wait(args.task)
        result["removed"], result["remove_error"] = lib.remove(path.name)
        result["added_after_remove"] = lib.added_programs()
        result["state_after_remove"] = lib.state(args.task)
        lib.close()
        session.record("ladder", result)
        session.log(f"           ok={result.get('ok')} {result.get('load_s')} s, "
                    f"peak {result.get('memory_after_load', {}).get('peak_private_gb')} GB "
                    f"({result.get('kb_per_line')} kB/line), after disconnect "
                    f"{result.get('memory_after_disconnect', {}).get('private_gb')} GB, after worker exit: "
                    f"{result['state_after_worker_exit']}, removed={result['removed']}, added programs "
                    f"{result.get('added_before')} -> {result.get('added_after')} -> {result['added_after_remove']} "
                    f"{result.get('error', '')}")
        path.unlink(missing_ok=True)


def step_precision(session: Session, args) -> None:
    variants = {"10_decimals": dict(decimals=10), "5_decimals": dict(decimals=5),
                "5_decimals_trimmed": dict(decimals=5, trim=True)}
    lib = Library(args.dll)
    require_idle(lib, args.task, session)
    lib.close()
    for name, options in variants.items():
        ok, text = fits_budget(session, args.lines, args.budget_gb)
        if not ok:
            session.log(f"{name}: skipped, {text}")
            continue
        path = write_program(session.programs / f"precision_{name}.pgm",
                             synthetic_program(args.lines, title=name, **options))
        result = worker_result(run_worker(path, args.task, args.dll, keep=False))
        result["variant"] = name
        session.record("precision", result)
        session.log(f"{name:<20} {result.get('mb')} MB: ok={result.get('ok')} {result.get('load_s')} s, "
                    f"{result.get('kb_per_line')} kB/line, removed={result.get('removed')} {result.get('error', '')}")
        path.unlink(missing_ok=True)


def step_ogm(session: Session, args) -> None:
    path = Path(args.file)
    lib = Library(args.dll)
    require_idle(lib, args.task, session)
    lib.close()
    before = {p: p.stat().st_mtime for p in path.parent.glob("*.ogm")}
    result = worker_result(run_worker(path, args.task, args.dll, keep=False))
    result["new_ogm_files"] = [str(p) for p in path.parent.glob("*.ogm") if before.get(p) != p.stat().st_mtime]
    session.record("ogm", result)
    session.log(f"Library load of {path.name}: ok={result.get('ok')} {result.get('load_s')} s, "
                f"{result.get('kb_per_line')} kB/line, state {result.get('state_after')}, "
                f"removed={result.get('removed')} {result.get('error', '')}")


def step_cycle(session: Session, args) -> None:
    if not args.axes_safe:
        session.log("The cycle moves the galvo axes A/B (laser gate forced off). Close the shutter, make sure "
                    "the galvo may move, then repeat with --axes-safe.")
        sys.exit(1)
    require_axes_ready(session, args)
    ok, text = fits_budget(session, 2 * args.lines, args.budget_gb)  # two parts are loaded at the same time
    session.log(f"Cycle: {args.parts} parts of {args.lines} lines, tasks 1/2 alternating; {text}")
    if not ok:
        session.log("Over budget; choose fewer --lines. Stopped.")
        sys.exit(1)
    parts = [write_program(session.programs / f"cycle_part{k + 1}of{args.parts}.pgm",
                           synthetic_program(args.lines, segment_um=args.segment_um, title=f"part {k + 1}"))
             for k in range(args.parts)]
    lib = Library(args.dll)
    for task_id in (1, 2):
        require_idle(lib, task_id, session)
    ascii_client = try_ascii()
    timeline = open(session.folder / "cycle_memory.csv", "w", newline="")
    writer = csv.writer(timeline)
    writer.writerow(["t_s", "pc_used_gb", "pc_available_gb", "event"])
    t0 = time.time()

    def sample(event: str = "") -> None:
        memory = system_memory()
        writer.writerow([round(time.time() - t0, 1), memory["used_gb"], memory["available_gb"], event])

    task_of = lambda k: 1 if k % 2 == 0 else 2  # noqa: E731
    sample("load part 1")
    first = worker_result(run_worker(parts[0], task_of(0), args.dll, keep=True))
    session.record("cycle_load", first)
    if not first.get("ok"):
        session.log(f"Part 1 could not be loaded: {first.get('error')}")
        sys.exit(1)
    rows, prefetch = [], None
    for k, part in enumerate(parts):
        task_id = task_of(k)
        if k > 0:
            wait_start = time.time()
            result = worker_result(prefetch)
            session.record("cycle_load", result)
            rows[-1]["waited_for_load_s"] = round(time.time() - wait_start, 1)
            if not result.get("ok"):
                session.log(f"Part {k + 1} could not be loaded: {result.get('error')}")
                break
        ready = lib.state(task_id)
        if ready != "program_ready":
            session.log(f"Part {k + 1} is not ready on task {task_id} ({ready}); a program loaded by a worker "
                        f"may not survive the end of the worker. The cycle stops.")
            break
        lib.start(task_id)
        started = time.time()
        if k > 0:
            rows[-1]["gap_to_next_start_s"] = round(started - rows[-1]["end_t"], 2)
        sample(f"start part {k + 1} on task {task_id}")
        if k + 1 < len(parts):
            prefetch = run_worker(parts[k + 1], task_of(k + 1), args.dll, keep=True)
            sample(f"prefetch part {k + 2} on task {task_of(k + 1)}")
        last_line, state = None, lib.state(task_id)
        while state in ("program_running", "program_ready"):
            if state == "program_ready" and time.time() - started > 30:
                break  # START had no effect
            time.sleep(0.5)
            state = lib.state(task_id)
            if ascii_client:
                last_line = ascii_client.line(task_id) or last_line
            sample()
        end = time.time()
        if ascii_client:
            last_line = ascii_client.line(task_id)
        expected = count_lines(part)
        row = {"part": k + 1, "task": task_id, "state": state, "last_line": last_line, "file_lines": expected,
               "ended_at_last_line": last_line == expected if last_line is not None else None,
               "run_s": round(end - started, 1), "end_t": end}
        rows.append(row)
        sample(f"end part {k + 1}: {state} line {last_line}")
        session.log(f"Part {k + 1} on task {task_id}: {state}, line {last_line} of {expected}, {row['run_s']} s")
        lib.stop_and_wait(task_id)
        removed, error = lib.remove(part.name)
        row["removed"], row["added_programs"] = removed, lib.added_programs()
        if state != "program_complete":
            session.log("A part did not complete; the cycle stops.")
            break
    if prefetch and prefetch.poll() is None:
        prefetch.kill()
    lib.close()
    timeline.close()
    if ascii_client:
        ascii_client.close()
    for row in rows:
        session.record("cycle_part", row)
    gaps = [r.get("gap_to_next_start_s") for r in rows if r.get("gap_to_next_start_s") is not None]
    session.log(f"Gaps between parts (s): {gaps}; every part at its last line: "
                f"{all(r['ended_at_last_line'] for r in rows if r['ended_at_last_line'] is not None)}")
    for part in parts:
        part.unlink(missing_ok=True)


def step_sticky(session: Session, args) -> None:
    folder = session.programs
    ok_a = write_program(folder / "sticky_ok_a.pgm", ["' small valid program A", "DWELL 0.01", "END PROGRAM"])
    ok_b = write_program(folder / "sticky_ok_b.pgm", ["' small valid program B", "DWELL 0.01", "END PROGRAM"])
    bad = write_program(folder / "sticky_bad.pgm", ["' deliberately invalid", "THIS IS NOT AEROBASIC 123",
                                                     "END PROGRAM"])
    ascii_client = try_ascii(args.reply_timeout)
    if ascii_client is None:
        session.log("ASCII interface not reachable. Stopped.")
        sys.exit(1)
    task_id = args.task

    def attempt(label: str, path: Path) -> None:
        nonlocal ascii_client
        start = time.time()
        try:
            code, data, seconds = ascii_client.send(f'PROGRAM {task_id} LOAD "{path.resolve()}"')
            error = ascii_client.last_error() if code != "%" else ""
            ascii_client.send(f"PROGRAM {task_id} STOP")
            removed = ascii_client.send(f'REMOVEPROGRAM "{path.name}"')[0]
        except (TimeoutError, OSError) as exc:
            # No reply: the connection is out of step, open a new one for the next attempt
            code, data, seconds = "-", "", time.time() - start
            error, removed = f"no reply within {args.reply_timeout} s ({exc})", ""
            ascii_client.close()
            ascii_client = try_ascii(args.reply_timeout)
            if ascii_client is None:
                session.log("ASCII interface no longer reachable. Stopped.")
                sys.exit(1)
        session.record("sticky", {"attempt": label, "file": path.name, "reply": code + data,
                                  "seconds": round(seconds, 2), "error": error, "remove_reply": removed})
        session.log(f"{label:<45} reply '{code}{data}' after {seconds:.2f} s {error}")

    probe = ascii_load_probe(session.programs, task_id, args.reply_timeout)
    session.record("sticky", {"attempt": "0 probe before the test", **probe})
    if not probe.get("ok"):
        session.log(f"The ASCII interface already refuses LOAD before the test ({probe}). Restart the A3200 "
                    f"software, then run 'sticky' again. Stopped.")
        sys.exit(1)

    attempt("1 valid program A (baseline)", ok_a)
    attempt("2 invalid program (provokes the refusal)", bad)
    attempt("3 valid program B (other name)", ok_b)
    write_program(bad, ["' now valid under the name of the failed program", "DWELL 0.01", "END PROGRAM"])
    attempt("4 valid content under the failed name", bad)
    attempt("5 valid program A again", ok_a)
    ascii_client.close()
    try:
        lib = Library(args.dll)
        ok, error = lib.load(task_id, ok_b)
        lib.stop_and_wait(task_id)
        lib.remove(ok_b.name)
        lib.close()
        session.record("sticky", {"attempt": "6 library load while ASCII refuses", "ok": ok, "error": error})
        session.log(f"{'6 library load of program B':<45} ok={ok} {error}")
    except (OSError, RuntimeError) as error:
        session.log(f"6 library not usable: {error}")
    session.log("Restart the A3200 software before printing over the ASCII interface again.")


# ------------------------------------------------------------------------------------- lab session 2 (T134)

def find_files(roots: list[str], patterns: list[str]) -> list[Path]:
    found: list[Path] = []
    for root in map(Path, roots):
        if root.is_dir():
            for pattern in patterns:
                found += root.rglob(pattern)
    return sorted(set(found))


DOTNET_SCRIPT = r"""
$ErrorActionPreference = 'Continue'
foreach ($p in Get-ChildItem -Path '{folder}' -Filter 'Aerotech*.dll') {{
  try {{ $a = [Reflection.Assembly]::LoadFrom($p.FullName) }} catch {{ "LOADFAIL $($p.Name): $($_.Exception.Message)"; continue }}
  try {{ $types = $a.GetTypes() }} catch [Reflection.ReflectionTypeLoadException] {{ $types = $_.Exception.Types | Where-Object {{ $_ }} }}
  "ASSEMBLY $($p.Name) $($a.GetName().Version)"
  foreach ($t in $types) {{
    if (-not $t.IsPublic) {{ continue }}
    "TYPE $($t.FullName)"
    foreach ($m in $t.GetMethods([Reflection.BindingFlags]'Public,Instance,Static,DeclaredOnly')) {{
      if ($m.Name -match 'Compil|Load|Program|Reset|Associate|Remove|Add|Run|Build') {{
        "  $($m.ReturnType.Name) $($m.Name)(" + (($m.GetParameters() | ForEach-Object {{ "$($_.ParameterType.Name) $($_.Name)" }}) -join ', ') + ")"
      }}
    }}
  }}
}}
"""


def step_api(session: Session, args) -> None:
    """ Copy headers, list the functions T129/T131/T133 need, dump the .NET API and the configuration files. """

    target = session.folder / "api"
    (target / "include").mkdir(parents=True, exist_ok=True)
    headers = find_files(SEARCH_ROOTS, ["A3200*.h"])
    for header in headers:
        shutil.copy2(header, target / "include" / header.name)
    text = "\n".join(h.read_text(errors="replace") for h in headers)
    names = sorted(set(re.findall(
        r"\b(A3200\w*(?:Reset|Added|Associate|Compil|Acknowledge|Fault|ParameterGet|ParameterSet|Initialize)\w*)\s*\(",
        text)))
    session.log(f"{len(headers)} headers copied to {target / 'include'}; functions of interest:")
    found = {}
    for name in names:
        found[name] = prototype(text, name)
        session.log(f"  {found[name] or name + ': prototype not parsed'}")
    struct = re.search(r"typedef\s+struct\s*\w*\s*\{[^}]*\}\s*A3200AddedProgram\s*;", text, re.S)
    session.log("A3200AddedProgram: " + (" ".join(struct.group(0).split()) if struct else "not found"))
    reset_ok = bool(re.search(RESET_SIGNATURE, text))
    exported = None
    try:
        lib = Library(args.dll)
        exported = lib.exported("A3200Reset")
        lib.close()
    except (OSError, RuntimeError) as error:
        session.log(f"Library not usable: {error}")
    session.log(f"A3200Reset: prototype as expected = {reset_ok}, exported by the DLL = {exported}")

    # Controller configuration and compiler files (parameter files, AerParam.pgm of the compiler error)
    config_files = find_files(SEARCH_ROOTS + CONFIG_ROOTS, ["AerParam*", "*.prm*"])
    (target / "config").mkdir(exist_ok=True)
    copied = []
    for i, path in enumerate(config_files):
        if path.is_file() and path.stat().st_size < 20e6:
            destination = target / "config" / f"{i:03d}_{path.name}"
            shutil.copy2(path, destination)
            copied.append({"source": str(path), "copy": destination.name, "bytes": path.stat().st_size})
    listing = [f"{p.stat().st_size:>12}  {p}" for root in CONFIG_ROOTS if Path(root).is_dir()
               for p in list(Path(root).rglob("*"))[:3000] if p.is_file()]
    (target / "config_files.txt").write_text("\n".join(listing), encoding="utf-8")
    session.log(f"{len(copied)} configuration files copied, {len(listing)} files listed in config_files.txt")

    # .NET API (Motion Composer is a .NET program; its compile path needs a third of the C library's memory)
    assemblies = [p for p in find_files(SEARCH_ROOTS, ["Aerotech.A3200.dll"])]
    dotnet = {}
    if assemblies:
        script = DOTNET_SCRIPT.format(folder=str(assemblies[0].parent))
        shells = {"64": "powershell",
                  "32": str(Path(os.environ.get("WINDIR", r"C:\Windows")) /
                            r"SysWOW64\WindowsPowerShell\v1.0\powershell.exe")}
        for bits, shell in shells.items():
            out = subprocess.run([shell, "-NoProfile", "-Command", script], capture_output=True)
            dump = out.stdout.decode("utf-8", errors="replace")
            (target / f"dotnet_{bits}bit.txt").write_text(dump + out.stderr.decode("utf-8", errors="replace"),
                                                         encoding="utf-8")
            dotnet[bits] = {"lines": len(dump.splitlines()), "compile_methods": [
                line.strip() for line in dump.splitlines() if re.search(r"(?i)compil|\bbuild", line)][:50]}
            session.log(f".NET dump ({bits} bit): {dotnet[bits]['lines']} lines; compile methods: "
                        f"{dotnet[bits]['compile_methods'][:10]}")
    else:
        session.log("Aerotech.A3200.dll not found")
    session.record("api", {"headers": [str(h) for h in headers], "functions": found,
                           "added_program_struct": struct.group(0) if struct else None,
                           "reset_prototype_ok": reset_ok, "reset_exported": exported,
                           "config_files": copied, "dotnet": dotnet})


def load_part(session: Session, args, path: Path, task_id: int, *, source_lines: Optional[int] = None,
              mode: str = "load") -> dict:
    result = worker_result(run_worker(path, task_id, args.dll, keep=True, source_lines=source_lines, mode=mode))
    session.log(f"  {mode} {path.name} on task {task_id}: ok={result.get('ok')} {result.get('load_s')} s, "
                f"peak {result.get('memory_after_load', {}).get('peak_private_gb')} GB, {result.get('kb_per_line')} "
                f"kB/line, added {result.get('added_before')} -> {result.get('added_after')} {result.get('error', '')}")
    return result


def unload_part(session: Session, lib: Library, path: Path, task_id: int) -> dict:
    stopped = lib.stop_and_wait(task_id)
    name, attempts = lib.remove_verified(path)
    session.log(f"  removed {path.name}: as {name!r} (attempts {[a['name'] for a in attempts]}), "
                f"added programs now {lib.added_programs()}")
    return {"stopped": stopped, "removed_as": name, "remove_attempts": attempts, "state": lib.state(task_id)}


def step_ogm_clean(session: Session, args) -> None:
    """ Compile a part through the library, then load its ``.OGM`` and a renamed copy under never-used names. """

    stamp = datetime.datetime.now().strftime("%H%M%S")
    folder = session.programs / f"ogm_clean_{stamp}"
    lines = (truncated_program(read_lines(Path(args.file)), args.lines) if args.file
             else synthetic_program(args.lines, title="ogm clean"))
    pgm = write_program(folder / f"ogmclean_{stamp}.pgm", lines)
    lib = Library(args.dll)
    require_idle(lib, args.task, session)
    ok, text = fits_budget(session, len(lines), args.budget_gb)
    if not ok:
        session.log(f"Over budget ({text}); choose fewer --lines. Stopped.")
        sys.exit(1)
    session.log(f"ogm-clean with {pgm.name} ({len(lines)} lines) on task {args.task}")
    record: dict = {"source": str(pgm), "lines": len(lines), "added_at_start": lib.added_programs()}
    record["compile"] = load_part(session, args, pgm, args.task)
    record["compile"].update(unload_part(session, lib, pgm, args.task))
    ogm = compiled_file(pgm)
    record["ogm"] = str(ogm) if ogm else None
    if ogm is None:
        session.log(f"No .OGM next to {pgm.name}; files: {[p.name for p in folder.iterdir()]}. Stopped.")
        session.record("ogm_clean", record)
        return
    record["ogm_mb"] = round(ogm.stat().st_size / 1e6, 1)
    record["load_ogm"] = load_part(session, args, ogm, args.task, source_lines=len(lines))
    record["load_ogm"].update(unload_part(session, lib, ogm, args.task))
    copy = folder / f"ogmcopy_{stamp}.ogm"
    shutil.copy2(ogm, copy)
    record["load_copy"] = load_part(session, args, copy, args.task, source_lines=len(lines))
    record["load_copy"].update(unload_part(session, lib, copy, args.task))
    record["added_at_end"] = lib.added_programs()
    lib.close()
    session.record("ogm_clean", record)
    session.log(f"Compile {record['compile'].get('load_s')} s vs. .ogm {record['load_ogm'].get('load_s')} s; "
                f"names that removed them: {record['compile']['removed_as']!r}, {record['load_ogm']['removed_as']!r}, "
                f"{record['load_copy']['removed_as']!r}")
    for path in folder.iterdir():
        path.unlink(missing_ok=True)


def step_add_associate(session: Session, args) -> None:
    """ ``A3200ProgramAdd`` without a task, then ``A3200ProgramAssociate`` to the task (prefetch without a free task). """

    stamp = datetime.datetime.now().strftime("%H%M%S")
    pgm = write_program(session.programs / f"addassoc_{stamp}.pgm", synthetic_program(args.lines, title="add"))
    lib = Library(args.dll)
    require_idle(lib, args.task, session)
    ok, text = fits_budget(session, args.lines, args.budget_gb)
    if not ok:
        session.log(f"Over budget ({text}); choose fewer --lines. Stopped.")
        sys.exit(1)
    session.log(f"add-associate with {pgm.name} ({args.lines} lines) on task {args.task}")
    result = load_part(session, args, pgm, args.task, mode="add")
    session.log(f"  add {result.get('add_s')} s (added {result.get('added_before')} -> "
                f"{result.get('added_after_add')}, task {result.get('state_after_add')}), associate "
                f"{result.get('associate_s')} s: {result.get('associations')}")
    result.update(unload_part(session, lib, pgm, args.task))
    lib.close()
    session.record("add_associate", result)
    for path in session.programs.glob(f"addassoc_{stamp}.*"):
        path.unlink(missing_ok=True)


def step_hold(session: Session, args) -> None:
    """ Two programs loaded on tasks 1 and 2 at once; the operator reads the INtime memory. """

    files = [Path(args.file), Path(args.file2)]
    lib = Library(args.dll)
    for task_id in (1, 2):
        require_idle(lib, task_id, session)
    notes = {"before": read_block("INtime memory before loading (as shown by the INtime tool, free/used)")}
    results = []
    for task_id, path in zip((1, 2), files):
        lines = source_line_count(path)
        if path.suffix.lower() != ".ogm":
            ok, text = fits_budget(session, lines or 0, args.budget_gb)
            if not ok:
                session.log(f"{path.name} over budget ({text}). Stopped.")
                break
        results.append(load_part(session, args, path, task_id, source_lines=lines))
    notes["loaded"] = read_block("INtime memory with both programs loaded")
    for task_id, path in zip((1, 2), files[:len(results)]):
        results[task_id - 1].update(unload_part(session, lib, path, task_id))
    notes["after"] = read_block("INtime memory after removing both")
    lib.close()
    session.record("hold", {"files": [str(f) for f in files], "results": results, "intime_memory": notes})


def run_and_wait(lib: Library, ascii_client: Optional[Ascii], task_id: int) -> tuple[str, Optional[int], float]:
    lib.start(task_id)
    started = time.time()
    state, last_line = lib.state(task_id), None
    while state in ("program_running", "program_ready"):
        if state == "program_ready" and time.time() - started > 30:
            break  # START had no effect
        time.sleep(0.5)
        state = lib.state(task_id)
    if ascii_client:
        last_line = ascii_client.line(task_id)
    return state, last_line, round(time.time() - started, 1)


def step_taskspeed(session: Session, args) -> None:
    """ Dry: the same synthetic program on task 1 and task 2, bare header and real layer header (T132). """

    if not args.axes_safe:
        session.log("taskspeed moves the galvo axes A/B (laser gate forced off). Close the shutter, make sure the "
                    "galvo may move, then repeat with --axes-safe.")
        sys.exit(1)
    require_axes_ready(session, args)
    lib = Library(args.dll)
    for task_id in (1, 2):
        require_idle(lib, task_id, session)
    ascii_client = try_ascii(args.reply_timeout)
    rows = []
    for style in ("bare", "real"):
        path = write_program(session.programs / f"taskspeed_{style}.pgm",
                             synthetic_program(args.speed_lines, header_style=style, title=f"taskspeed {style}"))
        expected = count_lines(path)
        for task_id in (1, 2):
            loaded = load_part(session, args, path, task_id)
            if not loaded.get("ok"):
                session.log("Load failed; the step stops.")
                break
            state, last_line, run_s = run_and_wait(lib, ascii_client, task_id)
            row = {"header": style, "task": task_id, "state": state, "last_line": last_line, "file_lines": expected,
                   "run_s": run_s, "ms_per_line": round(1000 * run_s / expected, 3)}
            row.update(unload_part(session, lib, path, task_id))
            rows.append(row)
            session.record("taskspeed", row)
            session.log(f"{style:<5} header, task {task_id}: {state}, line {last_line} of {expected}, {run_s} s "
                        f"({row['ms_per_line']} ms per line)")
        path.unlink(missing_ok=True)
    if ascii_client:
        ascii_client.close()
    lib.close()
    for style in ("bare", "real"):
        times = {r["task"]: r["run_s"] for r in rows if r["header"] == style}
        if 1 in times and 2 in times:
            session.log(f"{style} header: task 2 / task 1 = {times[2] / times[1]:.2f}")


def step_task2_loaded(session: Session, args) -> None:
    """ Dry (T215): task 2 runs the taskspeed program while a layer program stays loaded on task 1. """

    if not args.axes_safe:
        session.log("task2-loaded moves the galvo axes A/B (laser gate forced off). Close the shutter, make sure the "
                    "galvo may move, then repeat with --axes-safe.")
        sys.exit(1)
    if not args.file:
        session.log("task2-loaded needs --file: the layer program (or .ogm) that stays loaded on task 1.")
        sys.exit(1)
    require_axes_ready(session, args)
    lib = Library(args.dll)
    for task_id in (1, 2):
        require_idle(lib, task_id, session)
    held_path = Path(args.file)
    lines = source_line_count(held_path)
    if held_path.suffix.lower() != ".ogm":
        ok, text = fits_budget(session, lines or 0, args.budget_gb)
        if not ok:
            session.log(f"{held_path.name} over budget ({text}). Stopped.")
            lib.close()
            return
    notes = {"before": read_block("INtime memory and A3200 status before loading")}
    held = load_part(session, args, held_path, 1, source_lines=lines)
    row = {"held_file": str(held_path), "held": held}
    if held.get("ok"):
        path = write_program(session.programs / "task2_loaded.pgm",
                             synthetic_program(args.speed_lines, header_style="real", title="task2 under load"))
        expected = count_lines(path)
        loaded = load_part(session, args, path, 2)
        if loaded.get("ok"):
            notes["loaded"] = read_block("INtime memory and A3200 status with both programs loaded")
            ascii_client = try_ascii(args.reply_timeout)
            state, last_line, run_s = run_and_wait(lib, ascii_client, 2)
            if ascii_client:
                ascii_client.close()
            row.update(task=2, state=state, last_line=last_line, file_lines=expected, run_s=run_s,
                       ms_per_line=round(1000 * run_s / expected, 3))
            session.log(f"task 2 with task 1 loaded: {state}, line {last_line} of {expected}, {run_s} s "
                        f"({row['ms_per_line']} ms per line; task 1: 1.399 ms per line in lab session 2, PROGRAM_LOADING.md §6.2)")
            notes["faults"] = read_block("Faults, task errors or overruns seen during the run (empty if none)")
            row.update(unload_part(session, lib, path, 2))
        path.unlink(missing_ok=True)
        row["held_unload"] = unload_part(session, lib, held_path, 1)
    notes["after"] = read_block("INtime memory and A3200 status after removing both")
    row["notes"] = notes
    lib.close()
    session.record("task2-loaded", row)


def step_runner(session: Session, args) -> None:
    """ Dry: the package's LibraryLoader + ProgramRunner (T129) with synthetic galvo parts on task 1 (add-ahead, T132). """

    if not args.axes_safe:
        session.log("runner moves the galvo axes A/B (laser gate forced off). Close the shutter, make sure the galvo "
                    "may move, then repeat with --axes-safe.")
        sys.exit(1)
    require_axes_ready(session, args)
    import logging
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from nanofactorysystem.aerobasic.ascii import AerotechAsciiInterface
    from nanofactorysystem.devices.aerotech.loader import LibraryLoader, MemoryBudget, ProgramRunner

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    folder = session.programs / "runner"
    parts = [write_program(folder / f"runner_part{k + 1}of{args.parts}.pgm",
                           synthetic_program(args.lines, segment_um=args.segment_um, title=f"runner part {k + 1}"))
             for k in range(args.parts)]
    api = AerotechAsciiInterface(load_timeout=args.reply_timeout)
    try:
        api.connect()
        loader = LibraryLoader(args.dll)
    except (OSError, RuntimeError) as exc:
        session.log(f"Controller not usable ({type(exc).__name__}: {exc}). Stopped.")
        sys.exit(1)
    runner = ProgramRunner(loader, api, MemoryBudget(budget_gb=args.budget_gb), exec_dir=folder / "exec",
                           logger=logging.getLogger("runner"))
    session.log(f"runner: {args.parts} parts of {args.lines} lines through the package loader")
    error = ""
    try:
        runner.run([(k, [part]) for k, part in enumerate(parts)])
    except Exception as exc:  # record every failure of the integrated path
        error = f"{type(exc).__name__}: {exc}"
        session.log(f"runner failed: {error}")
    finally:
        loader.close()
        api.close()
    for record in runner.records:
        session.record("runner_part", {k: v for k, v in vars(record).items()})
        session.log(f"  part {record.part} task {record.task}: load {record.load_s} s, waited "
                    f"{record.waited_for_load_s} s, run {record.run_s} s, gap {record.gap_s} s, last line "
                    f"{record.last_line}, PC {record.used_gb} GB")
    session.record("runner", {"parts": args.parts, "lines": args.lines, "completed": len(runner.records),
                              "error": error})
    for part in parts:
        part.unlink(missing_ok=True)


def confirmed(phrase: str, text: str) -> bool:
    print(text)
    return input(f"Type {phrase} to continue: ").strip() == phrase


def wait_until(check, timeout_s: float, interval_s: float = 2.0) -> Optional[float]:
    """ Seconds until ``check()`` is true, ``None`` after ``timeout_s``. """

    start = time.time()
    while time.time() - start < timeout_s:
        if check():
            return round(time.time() - start, 1)
        time.sleep(interval_s)
    return None


def ascii_reachable() -> bool:
    client = try_ascii(5)
    if client is None:
        return False
    client.close()
    return True


def library_usable(dll: str) -> bool:
    try:
        Library(dll).close()
        return True
    except (OSError, RuntimeError):
        return False


def terminate_ascii_interface(session: Session, wait_s: float) -> dict:
    """ R1: terminate ``A3200AsciiInterface.exe`` and wait until the service has started it and it answers. """

    old = pid_of("A3200AsciiInterface.exe")
    out = subprocess.run(["taskkill", "/PID", str(old), "/F"], capture_output=True) if old else None
    result = {"taskkill": out.stdout.decode(errors="replace") + out.stderr.decode(errors="replace") if out else "no PID"}
    session.log(f"R1: terminated PID {old}: {result['taskkill'].strip()}")
    result["respawn_s"] = wait_until(lambda: (pid_of("A3200AsciiInterface.exe") or old) != old, wait_s)
    result["ascii_reachable_s"] = wait_until(lambda: ascii_reachable(), 60) if result["respawn_s"] is not None else None
    return result


def step_recover_ascii(session: Session, args) -> None:
    """ Recovery level R1: terminate the ASCII interface process; is it started again and does LOAD work? """

    if not args.confirm or not confirmed("R1", "R1 terminates A3200AsciiInterface.exe (no motion; every "
                                                      "ASCII client loses its connection)."):
        session.log("R1 needs --confirm and the typed confirmation. Stopped.")
        sys.exit(1)
    record = {"before": controller_snapshot(args.dll, args.reply_timeout),
              "probe_before": ascii_load_probe(session.programs, args.task, args.reply_timeout)}
    record.update(terminate_ascii_interface(session, args.wait_s))
    record["probe_after"] = ascii_load_probe(session.programs, args.task, args.reply_timeout)
    record["after"] = controller_snapshot(args.dll, args.reply_timeout)
    session.record("recover_ascii", record)
    session.log(f"R1: started again after {record['respawn_s']} s, ASCII reachable after "
                f"{record['ascii_reachable_s']} s, LOAD probe before {record['probe_before'].get('ok')} after "
                f"{record['probe_after'].get('ok')}")
    if record["respawn_s"] is None:
        session.log("The ASCII interface was not started again: run 'restart-service --confirm' as administrator "
                    "or restart the A3200 software.")


def step_reset(session: Session, args) -> None:
    """ Recovery level R2: controller reset (``~RESETCONTROLLER`` over ASCII or ``A3200Reset``), states before/after.

    ``~RESETCONTROLLER`` is the documented ASCII command with the function of "Reset Controller" in Motion
    Composer; the interface answers when the reset is complete. The library path is used only if the
    installed headers declare ``A3200Reset(A3200Handle)``.
    """

    if args.reset_via == "library":
        headers = "\n".join(h.read_text(errors="replace") for h in find_files(SEARCH_ROOTS, ["A3200*.h"]))
        if not re.search(RESET_SIGNATURE, headers):
            session.log(f"A3200Reset(A3200Handle) not found in the installed headers "
                        f"({prototype(headers, 'A3200Reset')}). Not called; use --reset-via ascii.")
            sys.exit(1)
    warning = ("R2 resets the controller like 'Reset Controller' in Motion Composer. Axes may be disabled and lose "
               "their home; a Z axis without brake may move when disabled. Move the objective to a safe Z first, "
               "close the shutter.")
    if not args.confirm or not confirmed("RESET", warning):
        session.log("R2 needs --confirm and the typed confirmation. Stopped.")
        sys.exit(1)
    lib = Library(args.dll)
    for task_id in (1, 2):
        if lib.state(task_id) == "program_running":
            session.log(f"Task {task_id} is running. Stopped.")
            sys.exit(1)
    lib.close()
    record = {"before": controller_snapshot(args.dll, args.reply_timeout), "via": args.reset_via}
    start = time.time()
    if args.reset_via == "library":
        lib = Library(args.dll)
        ok, error = lib.reset()
        lib.close()
    else:
        client = try_ascii(args.wait_s)
        if client is None:
            session.log("ASCII interface not reachable; use --reset-via library. Stopped.")
            sys.exit(1)
        try:
            code, data, _ = client.send("~RESETCONTROLLER")
            ok = code == "%"
            error = "" if ok else f"{code}{data} {client.last_error()}"
        except (TimeoutError, OSError) as exc:
            ok, error = False, f"no reply within {args.wait_s} s ({exc})"
        client.close()
    record.update(reset_ok=ok, reset_error=error, reset_call_s=round(time.time() - start, 1))
    record["library_usable_s"] = wait_until(lambda: library_usable(args.dll), args.wait_s)
    record["ascii_reachable_s"] = wait_until(lambda: ascii_reachable(), args.wait_s)
    record["after"] = controller_snapshot(args.dll, args.reply_timeout)
    record["probe_after"] = ascii_load_probe(session.programs, args.task, args.reply_timeout)
    session.record("reset", record)
    session.log(f"R2: ok={ok} {error} in {record['reset_call_s']} s; library after {record['library_usable_s']} s, "
                f"ASCII after {record['ascii_reachable_s']} s")
    session.log(f"  axes before {record['before'].get('axes')}")
    session.log(f"  axes after  {record['after'].get('axes')}")
    session.log(f"  added programs {record['before'].get('added_programs')} -> {record['after'].get('added_programs')}"
                f", LOAD probe after: {record['probe_after'].get('ok')}")


def step_restart_service(session: Session, args) -> None:
    """ Recovery level R3: restart the A3200 service (administrator), states before and after. """

    warning = ("R3 restarts the Windows service A3200CommService (needs an administrator PowerShell). All A3200 "
               "connections are lost; Motion Composer must be closed. Axes may be disabled afterwards.")
    if not args.confirm or not confirmed("RESTART", warning):
        session.log("R3 needs --confirm and the typed confirmation. Stopped.")
        sys.exit(1)
    record = {"before": controller_snapshot(args.dll, args.reply_timeout)}
    start = time.time()
    out = subprocess.run(["powershell", "-NoProfile", "-Command", "Restart-Service -Name A3200CommService -Force"],
                         capture_output=True)
    record.update(restart_s=round(time.time() - start, 1), returncode=out.returncode,
                  output=(out.stdout + out.stderr).decode(errors="replace").strip())
    session.log(f"R3: Restart-Service returned {out.returncode} after {record['restart_s']} s {record['output']}")
    record["ascii_reachable_s"] = wait_until(lambda: ascii_reachable(), args.wait_s)
    record["library_usable_s"] = wait_until(lambda: library_usable(args.dll), args.wait_s)
    record["after"] = controller_snapshot(args.dll, args.reply_timeout)
    record["probe_after"] = ascii_load_probe(session.programs, args.task, args.reply_timeout)
    session.record("restart_service", record)
    session.log(f"R3: ASCII after {record['ascii_reachable_s']} s, library after {record['library_usable_s']} s, "
                f"LOAD probe after: {record['probe_after'].get('ok')}")
    session.log(f"  axes before {record['before'].get('axes')}")
    session.log(f"  axes after  {record['after'].get('axes')}")


def step_watch(session: Session, args) -> None:
    path = session.folder / f"watch_{datetime.datetime.now():%H%M%S}.csv"
    session.log(f"Memory log every {args.interval} s into {path.name}; stop with Ctrl+C")
    with open(path, "w", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["time", "pc_used_gb", "pc_available_gb", "process", "pid", "working_set_gb", "private_gb"])
        try:
            while True:
                now = datetime.datetime.now().isoformat(timespec="seconds")
                memory = system_memory()
                writer.writerow([now, memory["used_gb"], memory["available_gb"], "PC", "", "", ""])
                for proc in processes():
                    mem = process_memory(proc["pid"]) or {}
                    writer.writerow([now, "", "", proc["name"], proc["pid"], mem.get("working_set_gb"),
                                     mem.get("private_gb")])
                f.flush()
                time.sleep(args.interval)
        except KeyboardInterrupt:
            session.log("Memory log stopped.")

# ------------------------------------------------------------------------------------- lab session 3 (T153)

def read_block(prompt: str, reader=input) -> str:
    """ Read a pasted multi-line block (or one typed line) until an empty line; lab session 2 took one line only. """

    print(f"{prompt}. Paste or type it, then press Enter on an empty line:")
    lines = []
    while True:
        try:
            line = reader("")
        except EOFError:
            break
        if not line.strip():
            if lines:
                break
            continue
        lines.append(line.rstrip())
    return "\n".join(lines)


INVALID_PROGRAM = ["' deliberately invalid, program_loading_lab.py", "THIS IS NOT AEROBASIC 123", "END PROGRAM"]


def step_ascii_names(session: Session, args) -> None:
    """ T152 on the real controller: fresh program names per ASCII load, and a refused load does not block the next. """

    from nanofactorysystem.aerobasic.ascii import AerotechError
    from nanofactorysystem.devices.aerotech import Aerotech3200

    task_id = 1  # the task of the ASCII print path of Experiment
    # Short path like the print path (copies in the home folder): in lab session 3 the ASCII interface could not
    # open the copies at 191 characters, while 162-166 characters worked
    folder = Path.home() / "nfs_lab"
    valid = write_program(folder / "names_valid.pgm", TINY_PROGRAM)
    invalid = write_program(folder / "names_invalid.pgm", INVALID_PROGRAM)
    lib = Library(args.dll)
    require_idle(lib, task_id, session)
    session.log(f"ascii-names: execution copies in {folder} (path length {len(str(folder)) + 40} characters)")
    a3200 = Aerotech3200(program_dir=folder)
    a3200.api.load_timeout = args.reply_timeout
    a3200.connect()
    session.log(f"ascii-names: package run_program_as_task on task {task_id}, session token {a3200.exec_session}")
    rows = []

    def attempt(label: str, path: Path, expect_ok: bool) -> None:
        row = {"attempt": label, "file": path.name, "expected_ok": expect_ok, "added_before": lib.added_program_list()}
        start = time.time()
        try:
            task = a3200.run_program_as_task(path, task_id=task_id)
            row["name"] = task.program_name
            task.wait_to_finish(update_interval=0.1, stall_timeout=60)
            task.finish()
            row["ok"], row["error"] = True, ""
        except AerotechError as error:
            row["ok"], row["error"] = False, str(error)
        row["seconds"] = round(time.time() - start, 2)
        row["added_after"] = lib.added_program_list()
        row["registered"] = sorted(a3200.exec_programs)
        row["copies_left"] = sorted(p.name for p in folder.glob("nfs_*"))
        row["as_expected"] = row["ok"] == expect_ok
        rows.append(row)
        session.record("ascii_names", row)
        session.log(f"  {label:<38} ok={row['ok']} (expected {expect_ok}) {row.get('name', '')} {row['error'][:120]}")
        session.log(f"    added before {[n['name'] for n in row['added_before'] or []]} after "
                    f"{[n['name'] for n in row['added_after'] or []]}; copies left {row['copies_left']}")

    attempt("1 valid program", valid, True)
    attempt("2 the same program again (new name)", valid, True)
    attempt("3 invalid program (refused)", invalid, False)
    attempt("4 valid program after the refusal", valid, True)
    a3200.save_log(session.folder)
    a3200.close()
    lib.close()
    for path in (valid, invalid):
        path.unlink(missing_ok=True)
    names = [r.get("name") for r in rows if r.get("name")]
    passed = all(r["as_expected"] for r in rows) and len(set(names)) == len(names) and len(names) >= 3
    session.log(f"ascii-names: {'PASSED' if passed else 'NOT as expected'}: every attempt as expected and "
                f"{len(set(names))} distinct names for {len(names)} loads")
    session.record("ascii_names_summary", {"passed": passed, "names": names})


def step_recover_blocked(session: Session, args) -> None:
    """ R1 on a blocked name: does restarting the ASCII interface clear the block of a refused program name? """

    if not args.confirm or not confirmed("R1", "This step blocks a program name with a refused LOAD and then "
                                                "terminates A3200AsciiInterface.exe (R1; no motion)."):
        session.log("recover-blocked needs --confirm and the typed confirmation. Stopped.")
        sys.exit(1)
    task_id = args.task
    path = write_program(session.programs / f"blocked_{datetime.datetime.now():%H%M%S}.pgm", INVALID_PROGRAM)
    record: dict = {"file": path.name, "task": task_id}

    def load(label: str) -> str:
        client = try_ascii(args.reply_timeout)
        if client is None:
            record[label] = "ASCII not reachable"
            return "-"
        try:
            code, data, seconds = client.send(f'PROGRAM {task_id} LOAD "{path.resolve()}"')
            error = client.last_error() if code != "%" else ""
            client.send(f"PROGRAM {task_id} STOP")
            client.send(f'REMOVEPROGRAM "{path.name}"')
        finally:
            client.close()
        record[label] = {"reply": code + data, "seconds": round(seconds, 2), "error": error}
        session.log(f"  {label:<34} reply '{code}{data}' {error}")
        return code

    load("1 invalid (blocks the name)")
    write_program(path, ["' now valid under the blocked name", "DWELL 0.01", "END PROGRAM"])
    blocked = load("2 valid under the name, before R1") != "%"
    record.update(terminate_ascii_interface(session, args.wait_s))
    cleared = load("3 valid under the name, after R1") == "%"
    record.update({"blocked_before": blocked, "cleared_by_r1": cleared})
    session.record("recover_blocked", record)
    session.log(f"recover-blocked: name blocked before R1 = {blocked}, R1 cleared it = {cleared} "
                f"(ASCII interface back after {record.get('ascii_reachable_s')} s)")


DOTNET_BUILD_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$r = @{ ok = $false }
try {
  $asm = [Reflection.Assembly]::LoadFrom('@DLL@')
  $controller = $asm.GetType('Aerotech.A3200.Controller')
  if ($controller) {
    $connect = $controller.GetMethod('Connect', [Type[]]@())
    if ($connect -and $connect.IsStatic) {
      try { [void]$connect.Invoke($null, @()); $r.connected = $true } catch { $r.connect_error = "$($_.Exception.InnerException)" }
    }
  }
  $t = $asm.GetType('Aerotech.AeroBasic.Builder')
  $m = $t.GetMethod('Build', [Type[]]@([string]))
  $r.static = $m.IsStatic
  $target = $null
  if (-not $m.IsStatic) {
    $r.constructors = @($t.GetConstructors() | ForEach-Object { $_.ToString() })
    $target = [Activator]::CreateInstance($t)
  }
  $sw = [Diagnostics.Stopwatch]::StartNew()
  $res = $m.Invoke($target, @('@FILE@'))
  $r.seconds = $sw.Elapsed.TotalSeconds
  $r.errors = @($res.CompilerErrors | Select-Object -First 20 | ForEach-Object { $_.ToString() })
  $r.properties = @{}
  foreach ($p in $res.GetType().GetProperties()) { try { $r.properties[$p.Name] = "$($p.GetValue($res, $null))" } catch {} }
  $r.ok = ($r.errors.Count -eq 0)
} catch {
  $text = $_.Exception.ToString()
  $r.exception = $text.Substring(0, [Math]::Min(3000, $text.Length))
}
$proc = [Diagnostics.Process]::GetCurrentProcess()
$r.peak_working_set_gb = $proc.PeakWorkingSet64 / 1GB
$r.peak_paged_gb = $proc.PeakPagedMemorySize64 / 1GB
'RESULT ' + ($r | ConvertTo-Json -Compress -Depth 4)
"""


def step_dotnet_build(session: Session, args) -> None:
    """ Compile a layer with the .NET ``Aerotech.AeroBasic.Builder`` (Motion Composer's path?), then load the ``.ogm``. """

    assemblies = find_files(SEARCH_ROOTS, ["Aerotech.A3200.dll"])
    if not assemblies:
        session.log("Aerotech.A3200.dll not found. Stopped.")
        sys.exit(1)
    source = Path(args.file)
    stamp = datetime.datetime.now().strftime("%H%M%S")
    folder = session.programs / f"dotnet_{stamp}"
    lines = read_lines(source)
    if args.lines and args.lines < len(lines):
        program = write_program(folder / f"dotnet_{stamp}.pgm", truncated_program(lines, args.lines))
    else:
        program = folder / f"dotnet_{stamp}.pgm"
        folder.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, program)
    n_lines = count_lines(program)
    session.log(f"dotnet-build: {program.name} ({n_lines} lines from {source.name}) with "
                f"{assemblies[0]}; stopped if the PC uses more than {args.budget_gb} GB")
    script = DOTNET_BUILD_SCRIPT.replace("@DLL@", str(assemblies[0])).replace("@FILE@", str(program.resolve()))
    start = time.time()
    proc = subprocess.Popen(["powershell", "-NoProfile", "-Command", script], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)
    peak_private, peak_pc, aborted = 0.0, 0.0, False
    while proc.poll() is None:
        mem = process_memory(proc.pid) or {}
        peak_private = max(peak_private, mem.get("private_gb") or 0.0)
        used = system_memory().get("used_gb") or 0.0
        peak_pc = max(peak_pc, used)
        if used > args.budget_gb:
            proc.kill()
            aborted = True
            session.log(f"  stopped: the PC uses {used:.1f} GB (budget {args.budget_gb} GB)")
            break
        time.sleep(0.5)
    out, err = proc.communicate()
    wall_s = round(time.time() - start, 1)
    rows = [line[7:] for line in out.splitlines() if line.startswith("RESULT ")]
    result = json.loads(rows[-1]) if rows else {"ok": False, "exception": (err or out)[-3000:]}
    record = {"file": str(source), "lines": n_lines, "wall_s": wall_s, "peak_private_gb_sampled": round(peak_private, 3),
              "peak_pc_gb": round(peak_pc, 2), "aborted_over_budget": aborted, "result": result}
    if peak_private:
        record["kb_per_line"] = round(peak_private * 1024 ** 2 / n_lines, 2)
    session.log(f"  build ok={result.get('ok')} in {result.get('seconds')} s (wall {wall_s} s), peak private "
                f"{peak_private:.2f} GB ({record.get('kb_per_line')} kB/line; C library 19.6, Motion Composer 5.6), "
                f"static={result.get('static')}, connected={result.get('connected')}")
    if result.get("exception"):
        session.log(f"  exception: {result['exception'][:600]}")
    if result.get("errors"):
        session.log(f"  compiler errors: {result['errors'][:5]}")
    ogm = compiled_file(program)
    record["ogm"] = str(ogm) if ogm else None
    if ogm and ogm.stat().st_mtime >= start - 1:
        lib = Library(args.dll)
        require_idle(lib, args.task, session)
        load_start = time.time()
        ok, error = lib.load(args.task, ogm)
        record["ogm_load"] = {"ok": ok, "error": error, "seconds": round(time.time() - load_start, 1),
                              "state": lib.state(args.task)}
        lib.stop_and_wait(args.task)
        record["ogm_removed_as"], record["ogm_remove_attempts"] = lib.remove_verified(ogm)
        lib.close()
        session.log(f"  library load of {ogm.name} on task {args.task}: {record['ogm_load']}, removed as "
                    f"{record['ogm_removed_as']!r}")
    else:
        session.log("  no new .ogm next to the program (see the BuildResults properties in results.jsonl)")
    session.record("dotnet_build", record)
    if not args.keep:
        shutil.rmtree(folder, ignore_errors=True)


_MOTION = re.compile(r"^\s*(RAPID|LINEAR|G0|G1|G2|G3|CW|CCW)\b", re.IGNORECASE)
_STAGE_WORD = re.compile(r"(?<![A-Za-z$_])([XYZ])(-?\d+(?:\.\d*)?|-?\.\d+|\$\S+|\s+\S+)", re.IGNORECASE)
_LASER_GATE = re.compile(r"^(\s*GALVO\s+LASEROVERRIDE\s+\w+\s+)(ON|AUTO)\b", re.IGNORECASE)
_ANALOG_OUT = re.compile(r"^(\s*\$AO\[\d+\]\.\w+)\s*=.*$", re.IGNORECASE)
_REFUSED = re.compile(r"^\s*(INCREMENTAL|G91|PSO\w*|\$DO\b|MOVEINC|MOVEABS)", re.IGNORECASE)


def _code(line: str) -> str:
    return line.split("'")[0].split("//")[0]


def dry_layer_lines(lines: list[str], x_mm: float, y_mm: float) -> tuple[list[str], dict]:
    """ Make a generated layer program dry for P5: laser off, Z never moves, stage XY around the current position.

    - ``GALVO LASEROVERRIDE <axis> ON|AUTO`` becomes ``OFF`` (the laser gate stays closed);
    - every ``$AO[..]`` assignment (laser power) becomes ``= 0``;
    - motion lines lose their Z word (a line with only Z becomes a comment);
    - X and Y keep their pattern but are shifted so that the first X and Y of the program are the current
      stage position ``x_mm``, ``y_mm``.

    Raises
    ------
    ValueError
        For anything that cannot be made dry safely: ``INCREMENTAL``/``G91``, PSO or digital outputs, stage
        words with variables or separated values.
    """

    out = [f"' dry copy for lab session 3 (P5): laser off, $AO 0, no Z move, XY shifted to X{x_mm:.6f} Y{y_mm:.6f}"]
    info = {"laser_gate_lines": 0, "analog_out_lines": 0, "z_words_removed": 0, "stage_lines": 0,
            "x_range_mm": None, "y_range_mm": None}
    origin: dict[str, float] = {}
    target = {"X": x_mm, "Y": y_mm}
    xs, ys = [], []
    for number, line in enumerate(lines, start=1):
        code = _code(line)
        if _REFUSED.match(code):
            raise ValueError(f"line {number}: {line.strip()!r} cannot be made dry safely")
        if _LASER_GATE.match(code):
            out.append(_LASER_GATE.sub(lambda m: m.group(1) + "OFF", code).rstrip())
            info["laser_gate_lines"] += 1
            continue
        if _ANALOG_OUT.match(code):
            out.append(_ANALOG_OUT.sub(lambda m: m.group(1) + "=0", code).rstrip())
            info["analog_out_lines"] += 1
            continue
        if _MOTION.match(code) and _STAGE_WORD.search(code):
            words = _STAGE_WORD.findall(code)
            for axis, value in words:
                if not re.fullmatch(r"-?\d+(?:\.\d*)?|-?\.\d+", value):
                    raise ValueError(f"line {number}: stage word {axis}{value.strip()} is not a plain number")

            def replace(match: re.Match) -> str:
                axis, value = match.group(1).upper(), float(match.group(2))
                if axis == "Z":
                    info["z_words_removed"] += 1
                    return ""
                origin.setdefault(axis, value)
                shifted = value - origin[axis] + target[axis]
                (xs if axis == "X" else ys).append(shifted)
                return f"{axis}{shifted:.6f}"

            new = re.sub(r"\s+", " ", _STAGE_WORD.sub(replace, code)).strip()
            info["stage_lines"] += 1
            if not re.search(r"(?<![A-Za-z$_])[A-Z]-?[\d.]", new.split(None, 1)[1] if " " in new else ""):
                out.append(f"' dry: removed {line.strip()}")
            else:
                out.append(new)
            continue
        out.append(line.rstrip("\n"))
    if xs:
        info["x_range_mm"] = (round(min(xs), 4), round(max(xs), 4))
    if ys:
        info["y_range_mm"] = (round(min(ys), 4), round(max(ys), 4))
    return out, info


def dry_problems(lines: list[str]) -> list[str]:
    """ Lines that would switch the laser on or move Z (empty for a program made by :func:`dry_layer_lines`). """

    problems = []
    for number, line in enumerate(lines, start=1):
        code = _code(line)
        if _LASER_GATE.match(code):
            problems.append(f"{number}: laser gate {line.strip()}")
        m = _ANALOG_OUT.match(code)
        if m and not re.match(r"^\s*\$AO\[\d+\]\.\w+\s*=\s*0(\.0*)?\s*$", code, re.IGNORECASE):
            problems.append(f"{number}: laser power {line.strip()}")
        if _MOTION.match(code) and any(axis.upper() == "Z" for axis, _ in _STAGE_WORD.findall(code)):
            problems.append(f"{number}: Z move {line.strip()}")
        if _REFUSED.match(code):
            problems.append(f"{number}: {line.strip()}")
    return problems


def step_layer_dry(session: Session, args) -> None:
    """ P5: a real layer, made dry, split at the budget part size and run with the package loader on task 1. """

    import logging

    from nanofactorysystem.aerobasic.ascii import AerotechAsciiInterface
    from nanofactorysystem.aerobasic.programs.split import split_lines
    from nanofactorysystem.devices.aerotech.loader import LibraryLoader, MemoryBudget, ProgramRunner, max_part_lines

    if not args.axes_safe:
        session.log("layer-dry moves the stage in X/Y (around the current position) and the galvo, with the laser "
                    "forced off; Z never moves. Move the objective to a safe Z, close the shutter, then repeat with "
                    "--axes-safe.")
        sys.exit(1)
    require_axes_ready(session, args)
    source = Path(args.file)
    client = try_ascii(args.reply_timeout)
    if client is None:
        session.log("ASCII interface not reachable. Stopped.")
        sys.exit(1)
    axes = axis_states(client)
    client.close()
    x_mm, y_mm = axes.get("X", {}).get("position"), axes.get("Y", {}).get("position")
    if x_mm is None or y_mm is None:
        session.log(f"Stage position not readable ({axes}). Stopped.")
        sys.exit(1)
    try:
        dry, info = dry_layer_lines(read_lines(source), float(x_mm), float(y_mm))
    except ValueError as error:
        session.log(f"{source.name} cannot be made dry: {error}. Stopped.")
        sys.exit(1)
    problems = dry_problems(dry)
    if problems:
        session.log(f"The dry copy still has {len(problems)} unsafe lines, e.g. {problems[:3]}. Stopped.")
        sys.exit(1)
    session.log(f"layer-dry: {source.name} ({len(dry)} lines): {info['laser_gate_lines']} gate lines set OFF, "
                f"{info['analog_out_lines']} $AO set 0, {info['z_words_removed']} Z words removed; stage X "
                f"{info['x_range_mm']} mm, Y {info['y_range_mm']} mm (now X {float(x_mm):.4f}, Y {float(y_mm):.4f})")
    text = (f"The stage moves in X within {info['x_range_mm']} mm and in Y within {info['y_range_mm']} mm, the galvo "
            f"moves, the laser gate is forced off and the power set to 0; Z does not move. The objective must be at "
            f"a safe Z and the shutter closed.")
    if not confirmed("DRY", text):
        session.log("Not confirmed. Stopped.")
        sys.exit(1)
    budget = MemoryBudget(budget_gb=args.budget_gb)
    part_lines = args.part_lines or max_part_lines(budget)
    parts = split_lines(dry, part_lines, source=source.name)
    total = len(parts)
    if args.max_parts:
        parts = parts[:args.max_parts]
    folder = session.programs / "layer_dry"
    files = [write_program(folder / f"{source.stem}_dry.part{k + 1:03d}of{total:03d}.pgm", part)
             for k, part in enumerate(parts)]
    session.log(f"  {total} parts of at most {part_lines} lines; running {len(files)} on task 1 with add-ahead")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    api = AerotechAsciiInterface(load_timeout=args.reply_timeout)
    try:
        api.connect()
        loader = LibraryLoader(args.dll)
    except (OSError, RuntimeError) as exc:
        session.log(f"Controller not usable ({type(exc).__name__}: {exc}). Stopped.")
        sys.exit(1)
    runner = ProgramRunner(loader, api, budget, exec_dir=folder / "exec", logger=logging.getLogger("layer-dry"))
    error = ""
    try:
        runner.run([(k, [path]) for k, path in enumerate(files)])
    except Exception as exc:  # record every failure of the integrated path
        error = f"{type(exc).__name__}: {exc}"
        session.log(f"layer-dry failed: {error}")
    finally:
        loader.close()
        api.close()
    for record in runner.records:
        session.record("layer_dry_part", dict(vars(record)))
        session.log(f"  part {record.part} task {record.task}: compile {record.load_s} s, waited "
                    f"{record.waited_for_load_s} s, run {record.run_s} s, gap {record.gap_s} s, last line "
                    f"{record.last_line}, PC {record.used_gb} GB")
    gaps = [r.gap_s for r in runner.records if r.gap_s is not None]
    session.record("layer_dry", {"file": str(source), "lines": len(dry), "parts_total": total, "parts_run": len(files),
                                 "part_lines": part_lines, "completed": len(runner.records), "max_gap_s": max(gaps,
                                 default=None), "error": error, **info})
    session.log(f"layer-dry: {len(runner.records)} of {len(files)} parts completed, largest gap {max(gaps, default=None)} s")
    if not args.keep:
        shutil.rmtree(folder, ignore_errors=True)


# ============================================================================================ states (T101)

# Bits of the task status items (A3200CommonStructures.h, TASKMODE_* and TASKSTATUS2BITS_*)
TASK_MODE_BITS = {"secondary_units": 0, "absolute": 1, "accel_type_linear": 2, "ramp_mode_rate": 3,
                  "velocity_on": 5, "accel_type_scurve": 10, "minutes": 28, "wait_auto": 30}
TASK_STATUS2_BITS = {"rotation_active": 0, "scaling_active": 3, "motion_continuous_active": 9}
STATE_TASK_ITEMS = ("TaskMode", "TaskStatus2", "CoordinatedAccelerationRate")
STATE_AXIS_ITEMS = ("AccelerationRate", "AccelerationMode", "AccelerationType")
STATE_AXES = ("A", "B", "X", "Y", "Z")
# The mode lines of a generated IFOV layer program and of SetupIFOV (test/golden/binary_grating_ifov_63x.txt,
# setup_ifov_63x.txt) without motion; the laser gate is written OFF instead of AUTO (gate closed).
STATE_SETTER = ["' T101 setter: modes of an IFOV layer program and of SetupIFOV, no motion, laser gate off",
                "LOOKAHEAD FAST", "METRIC", "SECONDS", "ABSOLUTE", "VELOCITY ON", "WAIT MODE AUTO",
                "GALVO LASEROVERRIDE A OFF", "RAMP MODE RATE", "RAMP RATE 0", "RAMP RATE A 0", "RAMP RATE B 0",
                "GALVO ROTATION A -0.6", "DWELL 0.1", "END PROGRAM"]
STATE_NEUTRAL = ["' T101 neutral program: sets no mode", "DWELL 0.1", "END PROGRAM"]
# DefaultSetup (test/golden/setup_default.txt)
STATE_DEFAULT_SETUP = ["' T101 DefaultSetup", "PRIMARY", "SECONDS", "ABSOLUTE", "VELOCITY ON", "IFOV OFF", "END PROGRAM"]


def decode_bits(raw: str, bits: dict[str, int]) -> dict[str, bool]:
    """ Named flags of an integer status value (``raw`` as the ASCII interface returns it, e.g. ``"1073741866"``). """

    value = int(float(raw))
    return {name: bool(value >> bit & 1) for name, bit in bits.items()}


def state_entry(item: str, raw: str) -> dict:
    """ One status value as stored by the ``states`` step: bit fields decoded, other items as float. """

    if item == "TaskMode":
        return {"TaskMode": int(float(raw)), "mode": decode_bits(raw, TASK_MODE_BITS)}
    if item == "TaskStatus2":
        return {"TaskStatus2": int(float(raw)), "status2": decode_bits(raw, TASK_STATUS2_BITS)}
    return {item: float(raw)}


def rotation_angle_deg(delta_a_mm: float, delta_b_mm: float) -> Optional[float]:
    """ Angle of the commanded galvo motion against the A axis for an A-only move (None without motion). """

    if abs(delta_a_mm) < 1e-9 and abs(delta_b_mm) < 1e-9:
        return None
    return round(math.degrees(math.atan2(delta_b_mm, delta_a_mm)), 4)


def controller_states(client: Ascii, tasks: tuple[int, ...] = (1, 2)) -> dict:
    """ Modes of the tasks and ramp settings of the axes, one ASCII query per item (an unknown item stays local). """

    result: dict = {}
    queries = [(t, f"task{t}", item) for t in tasks for item in STATE_TASK_ITEMS]
    queries += [(a, a, item) for a in STATE_AXES for item in STATE_AXIS_ITEMS]
    for owner, key, item in queries:
        code, data, _ = client.send(f"~STATUS ({owner}, {item})")
        entry = result.setdefault(key, {})
        if code == "%" and data:
            try:
                entry.update(state_entry(item, data.split()[0]))
                continue
            except ValueError:
                pass
        entry[item] = f"error {code}{data}"
    return result


def galvo_position(client: Ascii) -> dict:
    code, data, _ = client.send("~STATUS (A, PositionCommand) (B, PositionCommand) (A, PositionFeedback) "
                                "(B, PositionFeedback)")
    if code != "%":
        return {"error": f"{code}{data}"}
    a_cmd, b_cmd, a_fb, b_fb = (float(v) for v in data.split()[:4])
    return {"A_cmd": a_cmd, "B_cmd": b_cmd, "A_fb": a_fb, "B_fb": b_fb}


def rotation_probe(client: Ascii, distance_mm: float = 0.05, speed: float = 1.0) -> dict:
    """ Move the galvo A axis by ``distance_mm`` (immediate ``MOVEINC``, independent of the task modes) and back:
    does the B command change, i.e. is ``GALVO ROTATION`` applied? Laser gate stays as it is (OFF by the setter). """

    before = galvo_position(client)
    replies = [client.send(f"MOVEINC A {distance_mm:g} {speed:g}")[:2]]
    time.sleep(distance_mm / speed + 0.5)
    after = galvo_position(client)
    replies.append(client.send(f"MOVEINC A {-distance_mm:g} {speed:g}")[:2])
    time.sleep(distance_mm / speed + 0.5)
    back = galvo_position(client)
    result = {"before": before, "after": after, "back": back, "replies": ["".join(r) for r in replies]}
    if "error" not in before and "error" not in after:
        d_a, d_b = after["A_cmd"] - before["A_cmd"], after["B_cmd"] - before["B_cmd"]
        result.update(dA_mm=round(d_a, 7), dB_mm=round(d_b, 7), angle_deg=rotation_angle_deg(d_a, d_b))
    return result


def step_states(session: Session, args) -> None:
    """ T101: which controller states persist after a program ends, into the next program and on the other task?

    Phases: ``before`` (as found), ``after_setter`` (task 1 ran the mode lines of an IFOV layer program and of
    SetupIFOV), ``after_neutral_task1`` / ``after_neutral_task2`` (a program that sets nothing ran on task 1 / 2),
    ``after_default_setup`` (DefaultSetup ran on task 1). Every phase reads the task modes (TaskMode, TaskStatus2,
    coordinated ramp rate) of tasks 1 and 2 and the ramp settings of the axes, and probes the galvo rotation with an
    A-only move of 0.05 mm. Moves only the galvo A axis; the laser gate is set OFF, no laser command.
    ``LOOKAHEAD FAST`` and ``GALVO LASEROVERRIDE`` cannot be read back (no status item); they are answered from the
    manual (``LOOKAHEAD FAST`` has no function since A3200 6.01).
    """

    if not args.axes_safe:
        session.log("states moves the galvo axis A by 0.05 mm (laser gate off). Close the shutter, make sure the galvo "
                    "may move, then repeat with --axes-safe.")
        sys.exit(1)
    require_axes_ready(session, args, ("A", "B"))
    lib = Library(args.dll)
    for task_id in (1, 2):
        require_idle(lib, task_id, session)
    client = try_ascii(args.reply_timeout)
    if client is None:
        session.log("ASCII interface not reachable. Stopped.")
        sys.exit(1)
    programs = {"setter": STATE_SETTER, "neutral": STATE_NEUTRAL, "default_setup": STATE_DEFAULT_SETUP}
    paths = {name: write_program(session.programs / f"states_{name}.pgm", lines) for name, lines in programs.items()}
    plan = [("before", None, None), ("after_setter", "setter", 1), ("after_neutral_task1", "neutral", 1),
            ("after_neutral_task2", "neutral", 2), ("after_default_setup", "default_setup", 1)]
    phases = {}
    try:
        for phase, program, task_id in plan:
            run = {}
            if program:
                loaded = load_part(session, args, paths[program], task_id)
                if not loaded.get("ok"):
                    session.log(f"{phase}: load of {program} on task {task_id} failed; the step stops.")
                    break
                state, last_line, run_s = run_and_wait(lib, client, task_id)
                run = {"program": program, "task": task_id, "state": state, "last_line": last_line, "run_s": run_s}
                run.update(unload_part(session, lib, paths[program], task_id))
            states = controller_states(client)
            probe = rotation_probe(client)
            phases[phase] = {"run": run, "states": states, "rotation": probe}
            session.record("states", {"phase": phase, **phases[phase]})
            t1, t2 = states.get("task1", {}), states.get("task2", {})
            session.log(f"{phase:<22} task1 mode {t1.get('mode')} | task2 mode {t2.get('mode')}")
            session.log(f"{'':<22} A ramp rate {states.get('A', {}).get('AccelerationRate')}, X ramp rate "
                        f"{states.get('X', {}).get('AccelerationRate')}, task1 coord. ramp "
                        f"{t1.get('CoordinatedAccelerationRate')}, rotation probe {probe.get('angle_deg')} deg "
                        f"(dB {probe.get('dB_mm')} mm)")
    finally:
        client.close()
        lib.close()
    session.log("Compare the phases: a value set by the setter that is still there after 'after_neutral_task1' "
                "persists into the next program; one that also shows on task 2 is not task-local; "
                "'after_default_setup' shows what DefaultSetup resets. Restart the A3200 software after the session.")


# ============================================================================================ camera (T102)

def step_camera(session: Session, args) -> None:
    """ T102: unit of the camera ``ExposureTime``: grab time and mean grey value at several exposure values.

    If ``ExposureTime`` is in µs, the grab time grows by about ``ExposureTime / 1e6`` s and the mean grey value in
    proportion to it. Uses the package's ``CameraDevice`` (mvIMPACT); no motion, no laser. Close the Femtika
    software's camera view first.
    """

    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    from nanofactorysystem.camera.camera import CameraDevice

    try:
        device = CameraDevice()
    except Exception as exc:  # mvIMPACT missing or no camera
        session.log(f"Camera not usable ({type(exc).__name__}: {exc}). Stopped.")
        sys.exit(1)
    if not device.opened:
        session.log("Camera could not be opened (in use by another program?). Stopped.")
        sys.exit(1)
    prop = device.property("ExposureTime")
    info = {"ExposureTime_initial": device["ExposureTime"], "min": prop.minValue, "max": prop.maxValue}
    session.log(f"ExposureTime {info['ExposureTime_initial']} (range {info['min']} ... {info['max']})")
    device["ExposureMode"] = "Timed"
    device["ExposureAuto"] = 0
    rows = []
    try:
        for value in args.exposures:
            device["ExposureTime"] = value
            device.getimage()  # first frame after a change may still use the old value
            start = time.perf_counter()
            image = device.getimage()
            grab_s = time.perf_counter() - start
            row = {"set": value, "read_back": device["ExposureTime"], "grab_s": round(grab_s, 4),
                   "mean": round(float(image.mean()), 2), "max_value": int(image.max())}
            rows.append(row)
            session.log(f"  ExposureTime {value:>8}: grab {row['grab_s']:.4f} s, mean {row['mean']}")
    finally:
        device["ExposureTime"] = info["ExposureTime_initial"]
        device.close()
    if len(rows) >= 2:
        first, last = rows[0], rows[-1]
        slope = (last["grab_s"] - first["grab_s"]) / (last["set"] - first["set"])
        info["grab_s_per_unit"] = slope
        info["unit_guess"] = "us" if 0.5e-6 < slope < 2e-6 else ("ms" if 0.5e-3 < slope < 2e-3 else "unclear")
        session.log(f"grab time per ExposureTime unit {slope:.3g} s -> unit {info['unit_guess']}")
    session.record("camera", {**info, "rows": rows})


# ============================================================================================ path-limit (T154)

PATH_LIMIT_LENGTHS = (160, 166, 170, 175, 180, 185, 191, 200, 220, 259)


def padded_program_path(root: Path, length: int, stem: str = "plim") -> Path:
    """ A program path of exactly ``length`` characters below ``root`` (folders of at most 40 characters).

    Raises
    ------
    ValueError
        If ``root`` is already too long for ``length``.
    """

    name = f"{stem}_{length}.pgm"
    base = len(str(root)) + 1 + len(name)
    if base > length:
        raise ValueError(f"{root} is too long for a path of {length} characters")
    folders, remaining = [], length - base
    while remaining > 0:
        size = min(40, remaining - 1) if remaining > 1 else 0
        if size <= 0:                                        # one character left: lengthen a folder or the name
            if folders:
                folders[-1] += "x"
            else:
                name = f"{stem}x_{length}.pgm"
            remaining -= 1
            continue
        folders.append("p" * size)
        remaining -= size + 1
    path = root.joinpath(*folders, name)
    assert len(str(path)) == length, (len(str(path)), length)
    return path


def step_path_limit(session: Session, args) -> None:
    """ T154: up to which path length does ``PROGRAM LOAD`` over ASCII open a program file?

    Loads the tiny valid program at the lengths ``PATH_LIMIT_LENGTHS`` (each under its own name, below
    ``~/nfs_lab``) on an idle task, then stops the task and removes the program. In lab session 3 a copy at 191
    characters was refused ("The program file could not be opened"), copies at 162-166 loaded. No motion.
    """

    root = Path.home() / "nfs_lab"
    client = try_ascii(args.reply_timeout)
    if client is None:
        session.log("ASCII interface not reachable. Stopped.")
        sys.exit(1)
    rows = []
    try:
        state = ascii_task_state(client, args.task)
        if state != "idle":
            session.log(f"Task {args.task} is {state}; path-limit needs an idle task. Stopped.")
            sys.exit(1)
        for length in PATH_LIMIT_LENGTHS:
            try:
                path = write_program(padded_program_path(root, length), TINY_PROGRAM)
            except (ValueError, OSError) as error:                 # Windows MAX_PATH or a long home folder
                rows.append({"length": length, "ok": None, "error": f"not written: {error}"})
                session.log(f"  {length:>3} characters: not written ({error})")
                continue
            code, data, seconds = client.send(f'PROGRAM {args.task} LOAD "{path}"')
            error = client.last_error() if code != "%" else ""
            client.send(f"PROGRAM {args.task} STOP")
            client.send(f'REMOVEPROGRAM "{path.name}"')
            rows.append({"length": length, "ok": code == "%", "reply": code + data, "seconds": round(seconds, 2),
                         "error": error})
            session.log(f"  {length:>3} characters: {'loaded' if code == '%' else 'REFUSED'} {error}")
    finally:
        client.close()
        shutil.rmtree(root / ("p" * 40), ignore_errors=True)
    loaded = [r["length"] for r in rows if r["ok"]]
    refused = [r["length"] for r in rows if r["ok"] is False]
    session.record("path_limit", {"rows": rows, "longest_loaded": max(loaded, default=None),
                                  "shortest_refused": min(refused, default=None)})
    session.log(f"path-limit: longest loaded {max(loaded, default=None)}, shortest refused {min(refused, default=None)}")


STEPS = {"system": step_system, "ladder": step_ladder, "precision": step_precision, "ogm": step_ogm,
         "cycle": step_cycle, "sticky": step_sticky, "watch": step_watch,
         "api": step_api, "ogm-clean": step_ogm_clean, "add-associate": step_add_associate, "hold": step_hold,
         "taskspeed": step_taskspeed, "runner": step_runner, "recover-ascii": step_recover_ascii, "reset": step_reset,
         "restart-service": step_restart_service, "ascii-names": step_ascii_names,
         "recover-blocked": step_recover_blocked, "dotnet-build": step_dotnet_build, "layer-dry": step_layer_dry,
         "states": step_states, "camera": step_camera, "path-limit": step_path_limit,
         "task2-loaded": step_task2_loaded}


def main(argv: Optional[list[str]] = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("step", choices=[*STEPS, "_worker"])
    parser.add_argument("--file", help="layer program (ladder, ogm-clean), .ogm (ogm), first program (hold), "
                             "program kept on task 1 (task2-loaded)")
    parser.add_argument("--file2", help="second program (hold)")
    parser.add_argument("--speed-lines", type=int, default=100_000, help="lines per program (taskspeed)")
    parser.add_argument("--reply-timeout", type=float, default=ASCII_REPLY_TIMEOUT,
                        help="seconds to wait for an ASCII reply (default 60)")
    parser.add_argument("--no-probe", action="store_true", help="system: skip the ASCII LOAD probe")
    parser.add_argument("--confirm", action="store_true", help="recover-ascii, recover-blocked, reset, restart-service")
    parser.add_argument("--wait-s", type=float, default=180.0, help="seconds to wait for a recovery (default 180)")
    parser.add_argument("--reset-via", choices=["ascii", "library"], default="ascii",
                        help="reset: ~RESETCONTROLLER over ASCII (default) or A3200Reset through the library")
    parser.add_argument("--mode", choices=["load", "add"], default="load", help=argparse.SUPPRESS)
    parser.add_argument("--source-lines", type=int, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--task", type=int, default=2, help="task for load-only steps (default 2)")
    parser.add_argument("--sizes", type=lambda s: [int(x) for x in s.split(",")],
                        default=[50_000, 100_000, 200_000, 400_000, 800_000], help="ladder sizes in lines")
    parser.add_argument("--lines", type=int, default=200_000,
                        help="lines per synthetic program (precision, cycle); dotnet-build: first N lines (0 = all)")
    parser.add_argument("--parts", type=int, default=4, help="parts in the cycle")
    parser.add_argument("--segment-um", type=float, default=2.0, help="galvo step of the synthetic programs")
    parser.add_argument("--budget-gb", type=float, default=22.0, help="memory budget of the whole PC")
    parser.add_argument("--axes-safe", action="store_true",
                        help="confirm that the galvo (cycle, taskspeed, runner, states) or the stage XY (layer-dry) may move")
    parser.add_argument("--part-lines", type=int, default=None,
                        help="layer-dry: lines per part (default: from the memory budget)")
    parser.add_argument("--max-parts", type=int, default=None, help="layer-dry: run only the first N parts")
    parser.add_argument("--interval", type=float, default=5.0, help="seconds between samples (watch)")
    parser.add_argument("--exposures", type=lambda s: [float(x) for x in s.split(",")],
                        default=[10_000.0, 50_000.0, 200_000.0], help="camera: ExposureTime values to test")
    parser.add_argument("--dll", default=DLL_DEFAULT)
    parser.add_argument("--keep", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--session", type=Path, default=None, help="session folder (default: one per day)")
    args = parser.parse_args(argv)

    if args.step == "_worker":
        worker(args)
        return
    if args.step in ("ladder", "ogm", "hold", "dotnet-build", "layer-dry") and (not args.file or
                                                                              not Path(args.file).is_file()):
        parser.error("--file must name an existing program file")
    if args.step == "hold" and (not args.file2 or not Path(args.file2).is_file()):
        parser.error("--file2 must name an existing program file")
    if args.step == "ogm-clean" and args.file and not Path(args.file).is_file():
        parser.error("--file must name an existing program file")
    session = Session(args.session or Path.cwd() / f"program_loading_lab_{datetime.date.today():%Y%m%d}")
    session.log(f"=== step {args.step} {' '.join(sys.argv[2:])}")
    STEPS[args.step](session, args)
    print(f"\nResults in {session.folder}")


if __name__ == "__main__":
    main()
