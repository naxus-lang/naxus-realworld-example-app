"""macOS arm64 only. Collect separate service samples outside latency rounds."""
import ctypes as ct
import os
import resource
import subprocess as sp
import threading
import time

from services import call

lib = ct.CDLL(None)
clock = (ct.c_uint32 * 2)()
assert lib.mach_timebase_info(ct.byref(clock)) == 0
TICK_NS = clock[0] / clock[1]


def usage(pid):
    # sys/resource.h rusage_info_v2 has a UUID followed by 18 uint64_t fields.
    buf = (ct.c_uint64 * 20)()
    if lib.proc_pid_rusage(pid, 2, ct.byref(buf)):
        raise ProcessLookupError(pid)
    return (buf[2] + buf[3]) * TICK_NS / 1e6, buf[8]


def cpu(pids):
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return [time.process_time()*1000,
            sum(usage(pid)[0] for pid in pids),
            (children.ru_utime + children.ru_stime)*1000]


def service_sample(s, mode, repeats):
    # No DB tools, Chrome or build processes in this interval. Include all the
    # Python host's work (including the driver) and reaped renderer children.
    pids = [p.pid for p in s.procs]
    resident = []
    done = threading.Event()

    def rss():
        permanent = sum(usage(p)[1] for p in pids)
        python = usage(os.getpid())[1]
        render = 0
        if mode == "ssr":
            ids = (ct.c_int * 32)()
            n = lib.proc_listchildpids(os.getpid(), ct.byref(ids), ct.sizeof(ids))
            for pid in ids[:max(n, 0)]:
                if pid and all(pid != p.pid for p in s.all_procs):
                    try:
                        render += usage(pid)[1]
                    except ProcessLookupError:
                        pass
        resident.append((permanent, python, render))

    def monitor():
        while not done.wait(.004):
            rss()

    def run():
        if mode == "ssr":
            status, _, body = call(s.port, "GET", "/ja", {"Accept":"text/html"})
            assert status == 200 and b"Entry 8" in body, (s.name, mode, status)
        else:
            status, _, body = call(s.api, "GET", "/api/articles", s.guest.headers(True))
            assert status == 200 and b"Entry 8" in body, (s.name, mode, status)

    run()
    rss()
    observer = threading.Thread(target=monitor)
    observer.start()
    before = cpu(pids)
    try:
        for _ in range(repeats):
            run()
    finally:
        after = cpu(pids)
        done.set()
        observer.join()
    rss()
    delta = [(y-x)/repeats for x, y in zip(before, after)]
    peaks = [max(col)/1048576 for col in zip(*resident)]
    if mode == "ssr" and s.name == "naxus":
        assert peaks[2] > 0 and delta[2] > 0
    return dict(cpuMs=sum(delta), hostCpuMs=delta[0], serverCpuMs=delta[1], rendererCpuMs=delta[2],
                rssMiB=max(map(sum, resident))/1048576, serverMiB=peaks[0], hostMiB=peaks[1],
                rendererMiB=peaks[2], samples=len(resident), operations=repeats)


def node_startup():
    start = time.perf_counter_ns()
    sp.run(["node", "--max-old-space-size=128", "--input-type=module", "-e", ""], check=True,
           env={"PATH":os.environ["PATH"]}, capture_output=True)
    return (time.perf_counter_ns()-start)/1e6
