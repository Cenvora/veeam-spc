"""One benchmark run in a fresh process. Prints a JSON result line.

Usage: python workload.py {old|new} BASE_URL MODE   (MODE: startup | full)
"""

import time

T0 = time.perf_counter()

import asyncio  # noqa: E402
import json  # noqa: E402
import statistics  # noqa: E402
import sys  # noqa: E402

import psutil  # noqa: E402

SDK, BASE, MODE = sys.argv[1], sys.argv[2], sys.argv[3]
VER = "3.7"
SEQ, CONC_TASKS, CONC_EACH = 200, 20, 10
proc = psutil.Process()


def rss_mb():
    return proc.memory_info().rss / 2**20


rss_base = rss_mb()
t = time.perf_counter()
if SDK == "old":
    from veeam_spc.client import VeeamClient
else:
    from veeam_spc import VeeamClient
import_s = time.perf_counter() - t
rss_import = rss_mb()


async def make():
    if SDK == "old":
        vc = VeeamClient(host=BASE, username="u", password="p", api_version=VER, verify_ssl=False)
        await vc.connect()
        fn = vc.api("companies").get_companies

        async def companies():
            r = await vc.call(fn, limit=200, offset=0)
            return len(r.data)

        return vc, companies
    vc = VeeamClient(BASE, VER, verify_ssl=False, username="u", password="p")
    await vc.connect()

    async def companies():
        r = await vc.get_companies(limit=200, offset=0)  # models.GetCompaniesResponse200
        return len(r.data)

    return vc, companies


async def main():
    out = {"sdk": SDK, "mode": MODE, "import_s": import_s, "rss_base_mb": rss_base, "rss_import_mb": rss_import}
    t = time.perf_counter()
    vc, companies = await make()
    out["connect_s"] = time.perf_counter() - t
    t = time.perf_counter()
    n = await companies()
    out["first_call_s"] = time.perf_counter() - t
    assert n == 200, n
    out["time_to_first_result_s"] = time.perf_counter() - T0
    out["rss_first_call_mb"] = rss_mb()
    if MODE == "full":
        cpu0 = proc.cpu_times()
        lat = []
        t_all = time.perf_counter()
        for _ in range(SEQ):
            t = time.perf_counter()
            await companies()
            lat.append(time.perf_counter() - t)
        seq_wall = time.perf_counter() - t_all
        lat.sort()
        out["seq_p50_ms"] = statistics.median(lat) * 1e3
        out["seq_p95_ms"] = lat[int(len(lat) * 0.95)] * 1e3
        out["seq_calls_per_s"] = SEQ / seq_wall

        async def worker():
            for _ in range(CONC_EACH):
                await companies()

        t = time.perf_counter()
        await asyncio.gather(*(worker() for _ in range(CONC_TASKS)))
        conc_wall = time.perf_counter() - t
        out["conc_calls_per_s"] = CONC_TASKS * CONC_EACH / conc_wall
        cpu1 = proc.cpu_times()
        calls = SEQ + CONC_TASKS * CONC_EACH
        out["cpu_ms_per_call"] = ((cpu1.user - cpu0.user) + (cpu1.system - cpu0.system)) / calls * 1e3
        out["rss_end_mb"] = rss_mb()
        mi = proc.memory_info()
        out["peak_mb"] = getattr(mi, "peak_wset", mi.rss) / 2**20
    if SDK == "old":
        await vc.close()
    else:
        await vc.logout()
    print(json.dumps(out))


asyncio.run(main())
