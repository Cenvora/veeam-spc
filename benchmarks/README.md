# Benchmarks: veeam-spc 0.5.0 (pure Python) vs 1.1 (Rust core)

Both SDKs run against the same local mock VSPC server (`mock_vspc.py`) with the API version pinned to 3.7, so the numbers measure what the SDK itself costs: startup, memory, CPU and per-call overhead. A real VSPC server adds network and server time on top of both.

Each run is a fresh Python process. The workload logs in, then fetches one page of 200 companies (`GET /api/v3/organizations/companies?offset=0&limit=200`) 200 times in sequence and 200 more times across 20 concurrent tasks.

Results: 1.1 has not been measured yet. The table below is still to be filled in by a full run (see *Re-running*).

Median of 7 fresh-process runs each.

| Metric | veeam-spc 0.5.0 | veeam-spc 1.1 (Rust core) | Change |
|---|---:|---:|---:|
| Install size, package + deps (MB) | 77.9 | to be measured | |
| Installed files | 15,925 | to be measured | |

- *Install size* counts each SDK's whole dependency closure: httpx, attrs, dateutil and others for 0.5.0, most of it one generated client package per API version; Pydantic (most of it `pydantic-core`) and its dependencies for 1.1.
- 0.5.0 imports its generated API modules lazily, on `connect()` and the first `api()` call; 1.1 imports Pydantic up front. *Process start to first result* includes both costs and is the fairer startup figure.
- *RSS after 400 calls* is the better guide to what a long-running integration holds.
- Both SDKs return model objects: attrs classes in 0.5.0, Pydantic models (same names) built from the JSON the Rust core fetched in 1.1.

## Re-running

```sh
uv venv -p 3.13 old && uv pip install -p old veeam-spc==0.5.0 psutil
uv venv -p 3.13 new && uv pip install -p new veeam-spc psutil   # or a locally built wheel
python benchmarks/run.py old/bin/python new/bin/python "" \
    old/lib/python3.13/site-packages/veeam_spc new/lib/python3.13/site-packages/veeam_spc 7
```

On Windows use `old/Scripts/python.exe` and `old/Lib/site-packages/veeam_spc`.
