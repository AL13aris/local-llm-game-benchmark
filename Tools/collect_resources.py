"""Sample Windows process working sets and NVIDIA device memory. Missing data stays null.

python Tools/collect_resources.py --pid 1234 --pid 5678 --seconds 60 --output resources.jsonl
This samples whole-device GPU memory, NOT per-process VRAM or continuous peaks.
"""
import argparse
import ctypes
from ctypes import wintypes
import json
import math
import pathlib
import shutil
import subprocess
import time
from datetime import datetime, timezone


class MemoryCounters(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("page_fault_count", wintypes.DWORD)] + [
        (name, ctypes.c_size_t) for name in ("peak_working_set", "working_set", "quota_peak_paged_pool", "quota_paged_pool", "quota_peak_nonpaged_pool", "quota_nonpaged_pool", "pagefile_usage", "peak_pagefile_usage")]


def working_set(pid):
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.K32GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD]
    kernel.K32GetProcessMemoryInfo.restype = wintypes.BOOL
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return {"pid": pid, "working_set_bytes": None, "error": "ProcessUnavailableOrAccessDenied"}
    try:
        data = MemoryCounters()
        data.cb = ctypes.sizeof(data)
        if not kernel.K32GetProcessMemoryInfo(handle, ctypes.byref(data), data.cb):
            return {"pid": pid, "working_set_bytes": None, "error": "MemoryQueryFailed"}
        return {"pid": pid, "working_set_bytes": data.working_set, "error": None}
    finally:
        kernel.CloseHandle(handle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pid", type=int, action="append", default=[])
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--interval", type=float, default=.5)
    parser.add_argument("--output", type=pathlib.Path, required=True)
    parser.add_argument("--stop-file", type=pathlib.Path)
    args = parser.parse_args()
    if not math.isfinite(args.interval) or not math.isfinite(args.seconds) or args.interval <= 0 or args.seconds <= 0:
        parser.error("seconds and interval must be positive")
    smi = shutil.which("nvidia-smi")
    started = time.perf_counter()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    with args.output.open("x", encoding="utf-8") as output:
        while time.perf_counter() - started < args.seconds:
            if args.stop_file and args.stop_file.exists():
                break
            at = time.perf_counter()
            entry = {"utc": datetime.now(timezone.utc).isoformat(), "monotonic_s": at, "requested_interval_s": args.interval,
                     "processes": [working_set(pid) for pid in args.pid], "gpu_scope": "whole_device", "gpu_devices": None, "gpu_error": None}
            if smi:
                try:
                    result = subprocess.run([smi, "--query-gpu=uuid,memory.used,memory.total,utilization.gpu", "--format=csv,noheader,nounits"], capture_output=True, text=True, timeout=3,
                                            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), check=True)
                    entry["gpu_devices"] = []
                    for line in result.stdout.splitlines():
                        fields = [part.strip() for part in line.split(",")]
                        entry["gpu_devices"].append({"uuid": fields[0], "used_mib": float(fields[1]), "total_mib": float(fields[2]), "utilization_pct": float(fields[3])})
                except (OSError, ValueError, IndexError, subprocess.SubprocessError) as error:
                    entry["gpu_error"] = str(error)
            else:
                entry["gpu_error"] = "NvidiaSmiUnavailable; other vendors not implemented"
            entry["collection_duration_s"] = time.perf_counter() - at
            output.write(json.dumps(entry) + "\n")
            output.flush()
            time.sleep(max(0, args.interval - (time.perf_counter() - at)))


if __name__ == "__main__":
    main()
