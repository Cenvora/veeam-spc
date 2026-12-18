# Benchmarks: veeam-spc 0.5.0 (pure Python) vs 1.0 (Rust core)

Both SDKs run against the same local mock VSPC server (`mock_vspc.py`) with the API version pinned to 3.7, so the numbers measure what the SDK itself costs: startup, memory, CPU and per-call overhead. A real VSPC server adds network and server time on top of both.

Each run is a fresh Python process. The workload logs in, then fetches one page of 200 companies (`GET /api/v3/organizations/companies?offset=0&limit=200`) 200 times in sequence and 200 more times across 20 concurrent tasks.

Results (2026-12-18; Ubuntu on WSL2, AMD Ryzen 7 7800X3D, Python 3.13, `_core` release wheel). The veeam-br and veeam-one comparisons ran on native Windows, so compare ratios across SDKs rather than raw numbers.

Median of 7 fresh-process runs each; old dependency closure = 11 distributions.

| Metric | veeam-spc 0.5.0 | veeam-spc 1.0 (Rust core) | Change |
|---|---:|---:|---:|
| Install size, package + deps (MB) | 77.9 | 4.5 | 17.3x smaller |
| Installed files | 15,925 | 16 | 995.3x smaller |
| Import time (ms) | 3 | 6 | 1.8x slower |
| Process start to first result (ms) | 1310 | 248 | 5.3x faster |
| RSS after import (MB) | 19.8 | 24.1 | 1.2x larger |
| RSS after first call (MB) | 97.6 | 26.9 | 3.6x smaller |
| RSS after 400 calls (MB) | 100.1 | 42.4 | 2.4x smaller |
| Peak memory (MB) | 100.1 | 42.4 | 2.4x smaller |
| Latency p50, 200 companies (ms) | 2.83 | 1.08 | 2.6x faster |
| Latency p95 (ms) | 3.28 | 1.27 | 2.6x faster |
| Sequential calls/s | 323 | 906 | 2.8x faster |
| Concurrent calls/s (20 tasks) | 368 | 1991 | 5.4x faster |
| CPU per call (ms) | 2.75 | 0.95 | 2.9x faster |

- *Install size* counts the old SDK's whole dependency closure (httpx, attrs, dateutil and others) against the new package's single native module. Most of 0.5.0's size is its generated code: one full client package per API version.
- *Import time* looks better for 0.5.0 only because it imports its generated API modules lazily, on `connect()` and the first `api()` call. *Process start to first result* includes that cost and is the fairer startup figure.
- *RSS after 400 calls* is the better guide to what a long-running integration holds.
- The new SDK returns plain `dict`/`list` values; 0.5.0 builds attrs model objects, which accounts for much of its CPU per call.

## Re-running

```sh
uv venv old && uv pip install -p old veeam-spc==0.5.0 psutil
uv venv new && uv pip install -p new veeam-spc psutil   # or a locally built wheel
python benchmarks/run.py old/bin/python new/bin/python "" \
    old/lib/python3.13/site-packages/veeam_spc new/lib/python3.13/site-packages/veeam_spc 7
```

On Windows use `old/Scripts/python.exe` and `old/Lib/site-packages/veeam_spc`.
