"""One heavy job at a time, and none while the machine is already drowning.

Several coding agents on an 8 or 16 GB laptop will happily start a build, a browser test and a video encode in
the same minute. Each is fine alone; together they push the machine into swap and everything stalls. raynsis-governor is
a machine-wide queue for those jobs:

    raynsis-governor run -- npm run build

waits until (1) no other raynsis-governor job is running and (2) the load average is under the limit, then runs the
command and releases the lock, whatever the exit code. Agents do not need to know about each other.

The lock is a single JSON file. A lock whose process is gone is taken over, so a crash never blocks the queue.
Standard library only; macOS and Linux.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

POLL_SECONDS = 5
DEFAULT_MAX_WAIT = 30 * 60


def home() -> Path:
    return Path(os.environ.get("RAYNSIS_GOVERNOR_HOME") or Path.home() / ".raynsis-governor")


def lock_path() -> Path:
    return home() / "lock.json"


def load_limit() -> float:
    """Jobs wait while the 1-minute load average is above this. Default: 2 x CPU count. Override: RAYNSIS_GOVERNOR_MAX_LOAD."""
    try:
        return float(os.environ["RAYNSIS_GOVERNOR_MAX_LOAD"])
    except (KeyError, ValueError):
        return 2.0 * (os.cpu_count() or 4)


def current_load() -> float:
    try:
        return os.getloadavg()[0]
    except (OSError, AttributeError):
        return 0.0


def alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        # On Windows os.kill(pid, 0) sends CTRL_C_EVENT instead of probing, so ask the kernel.
        import ctypes
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = k32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ctypes.get_last_error() == 5  # access denied: the process exists
        code = ctypes.c_ulong()
        ok = k32.GetExitCodeProcess(handle, ctypes.byref(code))
        k32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def holder():
    """The live lock holder, or None. A lock left by a dead process is ignored."""
    try:
        data = json.loads(lock_path().read_text(encoding="utf-8"))
        return data if alive(int(data.get("pid", 0))) else None
    except Exception:
        return None


def log(record: dict) -> None:
    try:
        home().mkdir(parents=True, exist_ok=True)
        with open(home() / "log.jsonl", "a", encoding="utf-8") as f:
            f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), **record}, ensure_ascii=False) + "\n")
    except Exception:
        pass


def try_acquire(label: str, pid: int = None) -> bool:
    """Take the lock if it is free. Creation is atomic (O_EXCL), so two jobs can never both win."""
    pid = pid or os.getpid()
    home().mkdir(parents=True, exist_ok=True)
    path = lock_path()
    if holder() is None and path.exists():
        try:
            path.unlink()                     # stale: its process is gone
        except OSError:
            pass
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"pid": pid, "label": label, "since": time.time()}, f)
    return True


def release(pid: int = None) -> bool:
    """Release the lock if this process holds it."""
    pid = pid or os.getpid()
    try:
        data = json.loads(lock_path().read_text(encoding="utf-8"))
        if int(data.get("pid", 0)) != pid:
            return False
        lock_path().unlink()
        return True
    except Exception:
        return False


def wait_and_acquire(label: str, max_wait: float = DEFAULT_MAX_WAIT, sleep=time.sleep, clock=time.time, load=None) -> tuple:
    """(acquired, seconds waited, last reason). Waits for the lock AND for the load to drop under the limit."""
    load = load or current_load
    start = clock()
    reason = ""
    while True:
        h = holder()
        now_load = load()
        if h is not None:
            reason = f'waiting for "{h.get("label", "?")}" (pid {h.get("pid")})'
        elif now_load > load_limit():
            reason = f"load {now_load:.1f} is above the limit {load_limit():.1f}"
        elif try_acquire(label):
            return True, clock() - start, reason
        if clock() - start >= max_wait:
            return False, clock() - start, reason
        sleep(POLL_SECONDS)


def run(command: list, label: str = None, max_wait: float = DEFAULT_MAX_WAIT) -> int:
    label = label or " ".join(command)[:80]
    ok, waited, reason = wait_and_acquire(label, max_wait)
    if not ok:
        log({"event": "gave_up", "label": label, "waited": round(waited), "reason": reason})
        sys.stderr.write(f"raynsis-governor: gave up after {waited:.0f}s: {reason}\n")
        return 75                              # EX_TEMPFAIL: try again later
    if waited >= POLL_SECONDS:
        sys.stderr.write(f"raynsis-governor: waited {waited:.0f}s ({reason})\n")
    started = time.time()
    code = 1
    try:
        code = subprocess.call(command)
    except FileNotFoundError:
        sys.stderr.write(f"raynsis-governor: command not found: {command[0]}\n")
        code = 127
    finally:
        release()
        log({"event": "ran", "label": label, "waited": round(waited), "seconds": round(time.time() - started), "exit": code})
    return code


def main(argv=None) -> int:
    for _s in (sys.stdout, sys.stderr):  # Windows pipes default to a legacy code page
        try:
            _s.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "run":
        rest = argv[1:]
        label, max_wait = None, DEFAULT_MAX_WAIT
        while rest and rest[0] != "--":
            if rest[0] == "--label" and len(rest) > 1:
                label, rest = rest[1], rest[2:]
            elif rest[0] == "--max-wait" and len(rest) > 1:
                max_wait, rest = float(rest[1]), rest[2:]
            else:
                break
        if rest and rest[0] == "--":
            rest = rest[1:]
        if rest:
            return run(rest, label, max_wait)
    elif argv and argv[0] == "status":
        h = holder()
        print(f'load {current_load():.1f} (limit {load_limit():.1f})')
        print(f'running: "{h["label"]}" (pid {h["pid"]}, {time.time() - h["since"]:.0f}s)' if h else "running: nothing")
        return 0
    print("usage: raynsis-governor run [--label NAME] [--max-wait SECONDS] -- COMMAND...\n       raynsis-governor status")
    return 2


if __name__ == "__main__":
    sys.exit(main())
