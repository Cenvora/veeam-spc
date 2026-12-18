"""Run old vs new SDK benchmarks against the mock and print a markdown table.

Usage: python run.py OLD_PY NEW_PY NEW_PYTHONPATH OLD_PKG_DIR NEW_PKG_DIR [RUNS]
"""

import json
import os
import socket
import statistics
import subprocess
import sys
import time
from pathlib import Path

OLD_PY, NEW_PY, NEW_PATH, OLD_PKG, NEW_PKG = sys.argv[1:6]
RUNS = int(sys.argv[6]) if len(sys.argv) > 6 else 5
HERE = Path(__file__).parent


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def tree(p):
    files = [f for f in Path(p).rglob("*") if f.is_file()]
    return sum(f.stat().st_size for f in files) / 2**20, len(files)


def dist_deps_size(py):
    """Size and file count of the old SDK's whole install (package + its dependencies)."""
    code = (
        "import importlib.metadata as m,pathlib,re\n"
        "seen=set();todo=['veeam-spc'];size=0;n=0\n"
        "while todo:\n"
        " name=todo.pop()\n"
        " k=re.sub(r'[-_.]+','-',name).lower()\n"
        " if k in seen: continue\n"
        " seen.add(k)\n"
        " try: d=m.distribution(name)\n"
        " except m.PackageNotFoundError: continue\n"
        " for f in d.files or []:\n"
        "  p=pathlib.Path(d.locate_file(f))\n"
        "  if p.is_file(): size+=p.stat().st_size;n+=1\n"
        " for r in d.requires or []:\n"
        "  if 'extra ==' in r: continue\n"
        "  todo.append(re.split(r'[ ;<>=!~\\[(]',r,maxsplit=1)[0])\n"
        "print(size/2**20,n,len(seen))\n"
    )
    s, n, k = subprocess.check_output([py, "-c", code], text=True).split()
    return float(s), int(n), int(k)


def run(py, env, sdk, base, mode):
    t = time.perf_counter()
    r = subprocess.run([py, str(HERE / "workload.py"), sdk, base, mode], env=env, capture_output=True, text=True)
    wall = time.perf_counter() - t
    if r.returncode:
        sys.exit(f"{sdk} {mode} failed:\n{r.stderr[-3000:]}")
    d = json.loads(r.stdout.strip().splitlines()[-1])
    d["process_wall_s"] = wall
    return d


port = free_port()
mock = subprocess.Popen([sys.executable, str(HERE / "mock_vspc.py"), str(port)])
try:
    time.sleep(1.0)
    base = f"http://127.0.0.1:{port}"
    env_old = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    env_new = dict(env_old, PYTHONPATH=NEW_PATH)
    res = {"old": {"startup": [], "full": []}, "new": {"startup": [], "full": []}}
    for _ in range(RUNS):
        for sdk, py, env in (("old", OLD_PY, env_old), ("new", NEW_PY, env_new)):
            res[sdk]["startup"].append(run(py, env, sdk, base, "startup"))
            res[sdk]["full"].append(run(py, env, sdk, base, "full"))
finally:
    mock.terminate()


def med(sdk, mode, key):
    return statistics.median(r[key] for r in res[sdk][mode])


old_size, old_files, old_dists = dist_deps_size(OLD_PY)
new_size, new_files = tree(NEW_PKG)
rows = [
    ("Install size, package + deps (MB)", old_size, new_size, "{:.1f}"),
    ("Installed files", old_files, new_files, "{:,.0f}"),
    ("Import time (ms)", med("old", "startup", "import_s") * 1e3, med("new", "startup", "import_s") * 1e3, "{:.0f}"),
    (
        "Process start to first result (ms)",
        med("old", "startup", "time_to_first_result_s") * 1e3,
        med("new", "startup", "time_to_first_result_s") * 1e3,
        "{:.0f}",
    ),
    ("RSS after import (MB)", med("old", "startup", "rss_import_mb"), med("new", "startup", "rss_import_mb"), "{:.1f}"),
    (
        "RSS after first call (MB)",
        med("old", "startup", "rss_first_call_mb"),
        med("new", "startup", "rss_first_call_mb"),
        "{:.1f}",
    ),
    ("RSS after 400 calls (MB)", med("old", "full", "rss_end_mb"), med("new", "full", "rss_end_mb"), "{:.1f}"),
    ("Peak memory (MB)", med("old", "full", "peak_mb"), med("new", "full", "peak_mb"), "{:.1f}"),
    ("Latency p50, 200 companies (ms)", med("old", "full", "seq_p50_ms"), med("new", "full", "seq_p50_ms"), "{:.2f}"),
    ("Latency p95 (ms)", med("old", "full", "seq_p95_ms"), med("new", "full", "seq_p95_ms"), "{:.2f}"),
    ("Sequential calls/s", med("old", "full", "seq_calls_per_s"), med("new", "full", "seq_calls_per_s"), "{:.0f}"),
    (
        "Concurrent calls/s (20 tasks)",
        med("old", "full", "conc_calls_per_s"),
        med("new", "full", "conc_calls_per_s"),
        "{:.0f}",
    ),
    ("CPU per call (ms)", med("old", "full", "cpu_ms_per_call"), med("new", "full", "cpu_ms_per_call"), "{:.2f}"),
]
print(f"Median of {RUNS} fresh-process runs each; old dependency closure = {old_dists} distributions.\n")
print("| Metric | veeam-spc 0.5.0 | veeam-spc 1.0 (Rust core) | Change |")
print("|---|---:|---:|---:|")
higher_better = ("calls/s",)
for name, o, n, fmt in rows:
    if any(h in name for h in higher_better):
        ch = f"{n / o:.1f}x faster" if n >= o else f"{o / n:.1f}x slower"
    else:
        ch = f"{o / n:.1f}x smaller" if n and o >= n else f"{n / o:.1f}x larger"
        if "ms" in name and "MB" not in name:
            ch = ch.replace("smaller", "faster").replace("larger", "slower")
    print(f"| {name} | {fmt.format(o)} | {fmt.format(n)} | {ch} |")
(HERE / "results.json").write_text(json.dumps(res, indent=1))
