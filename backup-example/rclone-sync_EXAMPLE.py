#!/usr/bin/env python3
"""
rclone_watchdog.py
    Stall-aware restart loop for the restic-repo --> Proton sync.

Kills rclone when its stats block stops changing (the 0 B/s loop signature),
then resumes. Listing/delete phases are exempt because their counters move.

USAGE:
    uv run rclone_watchdog.py [FLAGS] OR python3 rclone_watchdog.py [FLAGS]
"""
import argparse, os, queue, re, shutil, signal, subprocess, threading, time
from pathlib import Path

RE_BYTES   = re.compile(r"^Transferred:\s+([\d.]+)\s*([KMGT]?i?B)\s*/")
RE_FILES   = re.compile(r"^Transferred:\s+(\d+)\s*/\s*(\d+)")
RE_CHECKS  = re.compile(r"^Checks:\s+(\d+)\s*/\s*(\d+)(?:.*?Listed\s+(\d+))?")
RE_DELETED = re.compile(r"^Deleted:\s+(\d+)")
RE_ELAPSED = re.compile(r"^Elapsed time:")
UNITS = {"B": 1, "KiB": 2**10, "MiB": 2**20, "GiB": 2**30, "TiB": 2**40}

def pump(stream, q):
    for line in iter(stream.readline, ""):
        q.put(line)
    q.put(None)                      # stderr closed

def stop(proc):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except ProcessLookupError:
            return
        try:
            proc.wait(timeout=15 if sig == signal.SIGTERM else 10)
            return
        except subprocess.TimeoutExpired:
            continue

def run_attempt(a, env, n):
    logpath = Path(a.log_dir) / f"rclone-try{n}-{time.strftime('%Y%m%d-%H%M%S')}.log"
    cmd = [shutil.which("rclone"), "sync", a.src, a.dst,
           "--size-only", "--fast-list",
           "--transfers", str(a.transfers), "--checkers", str(a.checkers),
           "--tpslimit", str(a.tpslimit),
           "--timeout", "2m", "--contimeout", "2m",
           "--retries", "5", "--low-level-retries", "3",
           "--protondrive-replace-existing-draft=true",
           "--stats", f"{a.stats_seconds}s", "--log-level", "INFO"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                            text=True, errors="replace", env=env, start_new_session=True)
    q = queue.Queue()
    threading.Thread(target=pump, args=(proc.stderr, q), daemon=True).start()
    cur, last_key = {}, None
    last_change = last_stats = time.monotonic()
    silence_limit = a.stats_seconds * 4 + 60
    reason = None
    with open(logpath, "a") as log:
        while True:
            try:
                line = q.get(timeout=1.0)
            except queue.Empty:
                line = ""
            if line is None:                       # rclone closed stderr
                break
            if line:
                log.write(line); log.flush()
            m = RE_BYTES.match(line)
            if m:
                cur["bytes"] = float(m.group(1)) * UNITS[m.group(2)]
            m = RE_FILES.match(line)
            if m:
                cur["files"] = int(m.group(1))
            m = RE_CHECKS.match(line)
            if m:
                cur["checks"] = int(m.group(1))
                cur["listed"] = int(m.group(3) or -1)
            m = RE_DELETED.match(line)
            if m:
                cur["deleted"] = int(m.group(1))
            if RE_ELAPSED.match(line):         # end of a stats block
                now = time.monotonic()
                last_stats = now
                key = tuple(cur.get(k, -1) for k in
                            ("bytes", "files", "checks", "listed", "deleted"))
                if key != last_key:
                    last_key, last_change = key, now
                stall = now - last_change
                msg = (f"[watchdog] {cur.get('bytes', 0)/2**30:7.2f} GiB | "
                       f"files {cur.get('files', 0)} | listed {cur.get('listed', -1)} | "
                       f"stall {stall:5.0f}s")
                print(msg, flush=True)
                log.write(msg + "\n"); log.flush()
                if stall >= a.stall_minutes * 60:
                    reason = f"stats frozen {stall/60:.0f}m at {cur.get('bytes',0)/2**30:.2f} GiB"
                    break
            now = time.monotonic()
            if now - last_stats > silence_limit:
                reason = "no stats output at all (silent hang)"
                break
            if proc.poll() is not None and q.empty():
                break
    if reason:
        stop(proc)
    rc = proc.poll()
    if rc is None:
        stop(proc); rc = proc.returncode
    return rc, reason, logpath

def main():
    p = argparse.ArgumentParser()
    p.add_argument("--src", default="/path/to/restic-repo")
    p.add_argument("--dst", default="proton:path/to/remote-repo")
    p.add_argument("--stall-minutes", type=float, default=10)
    p.add_argument("--stats-seconds", type=int, default=30)
    p.add_argument("--max-attempts", type=int, default=8)
    p.add_argument("--budget-hours", type=float, default=20)
    p.add_argument("--transfers", type=int, default=4)
    p.add_argument("--checkers", type=int, default=8)
    p.add_argument("--tpslimit", type=int, default=8)
    p.add_argument("--log-dir", default=str(Path.home() / "path/to/watchdog-logs"))
    a = p.parse_args()
    Path(a.log_dir).mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    env["PATH"] = "/usr/local/bin:/usr/bin:/bin:" + env.get("PATH", "")
    env["RCLONE_CONFIG_PASS"] = subprocess.check_output(
        ["pass", "show", "rclone/config-pass"], text=True).strip()
    budget_end = time.monotonic() + a.budget_hours * 3600
    for n in range(1, a.max_attempts + 1):
        if time.monotonic() > budget_end:
            print("[watchdog] global budget exhausted"); return 1
        print(f"[watchdog] === attempt {n}/{a.max_attempts} ===", flush=True)
        try:
            rc, reason, logpath = run_attempt(a, env, n)
        except KeyboardInterrupt:
            return 130
        if rc == 0 and reason is None:
            print(f"[watchdog] SYNC COMPLETE ({logpath})"); return 0
        print(f"[watchdog] attempt {n} ended rc={rc} reason={reason or 'rclone error'}; "
              f"resuming in 15s ({logpath})", flush=True)
        time.sleep(15)
    print("[watchdog] attempts exhausted"); return 1

if __name__ == "__main__":
    raise SystemExit(main())