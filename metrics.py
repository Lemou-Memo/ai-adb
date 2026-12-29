"""Read-only, best-effort device metrics. Percentages describe the whole device."""

import re
import subprocess


# Keep the CPU interval free of dumpsys work. Only read known GPU interfaces
# whose units are percentages or explicit busy/total counters. Unreadable
# kernel files are common on production builds and do not require elevation.
_SHELL = r"""
{
    head -n 1 /proc/stat
    sleep 0.2 && head -n 1 /proc/stat
    grep -E '^(MemAvailable|MemTotal):' /proc/meminfo
    for f in /sys/module/ged/parameters/gpu_loading \
             /sys/kernel/ged/hal/gpu_utilization \
             /sys/kernel/gpu/gpu_load \
             /sys/class/kgsl/kgsl-3d0/gpu_busy_percentage \
             /sys/class/kgsl/kgsl-3d0/gpubusy
    do
        [ -r "$f" ] || continue
        value=''
        read -r value < "$f"
        [ -n "$value" ] && printf '%s %s\n' "${f##*/}" "$value"
    done
    dumpsys -t 1 thermalservice | grep -Ei '^[[:space:]]*(Thermal[[:space:]]*Status|HAL Ready|IsStatusOverride)[[:space:]]*[:=]' | head -n 3
    dumpsys -t 1 battery | grep -Ei '^[[:space:]]*(temperature:|present:|.*updates stopped)' | head -n 3
    :
} 2>/dev/null
"""

_FIELDS = ("cpu_pct", "gpu_pct", "mem_available_mib", "mem_total_mib",
           "thermal_status", "battery_c")


def _cpu(lines):
    # Guest ticks are already counted in user/nice. Treat iowait as idle.
    rows = [line.split()[1:9] for line in lines if line.split()[:1] == ["cpu"]]
    if len(rows) != 2 or len(rows[0]) < 4 or len(rows[0]) != len(rows[1]):
        return None
    if any(not re.fullmatch(r"[0-9]{1,20}", x) for row in rows for x in row):
        return None
    delta = [int(b) - int(a) for a, b in zip(*rows)]
    total = sum(delta)
    if min(delta) < 0 or not total:
        return None
    return round(100 * (total - sum(delta[3:5])) / total, 1)


def _gpu(lines):
    for line in lines:
        # MediaTek GED gpu_utilization reports loading, blocked and idle.
        ged = re.fullmatch(r"gpu_utilization\s+(\d{1,3})\s+(\d{1,3})\s+(\d{1,3})", line)
        if ged:
            values = list(map(int, ged.groups()))
            if max(values) <= 100 and sum(values) > 0:
                return values[0]
        pct = re.fullmatch(r"(?:gpu_loading|gpu_busy_percentage|gpu_load)\s+(\d{1,3}(?:\.\d+)?)\s*%?", line)
        if pct and float(pct[1]) <= 100:
            return float(pct[1])
        kgsl = re.fullmatch(r"gpubusy\s+(\d{1,20})\s+(\d{1,20})", line)
        if kgsl:
            busy, total = map(int, kgsl.groups())
            if total and busy <= total:
                return round(100 * busy / total, 1)
    return None


def sample(serial, adb) -> dict:
    """Return six JSON-ready numbers, with None for each unavailable reading.

    CPU covers ~200 ms. GPU is the driver's own sampling window. Battery is
    in degrees Celsius, thermal_status is Android's aggregate severity (0–6).
    An ADB failure/timeout leaves all fields unknown. Programming errors propagate.
    """
    result = dict.fromkeys(_FIELDS)
    try:
        raw = adb(serial, "shell", _SHELL, timeout=4)
    except (OSError, RuntimeError, subprocess.SubprocessError):
        return result
    lines = [line.strip() for line in raw.splitlines()]
    result["cpu_pct"] = _cpu(lines)
    result["gpu_pct"] = _gpu(lines)
    for line in lines:
        mem = re.fullmatch(r"Mem(Available|Total):\s*(\d{1,15})\s+kB", line)
        if mem:
            if mem[1] == "Available":
                result["mem_available_mib"] = round(int(mem[2]) / 1024, 2)
            elif int(mem[2]) > 0:
                result["mem_total_mib"] = round(int(mem[2]) / 1024, 2)
        status = re.fullmatch(r"Thermal\s*Status\s*[:=]\s*([0-6])", line, re.I)
        if status:
            result["thermal_status"] = int(status[1])
        temp = re.fullmatch(r"temperature:\s*(-?\d{1,4})", line, re.I)
        if temp and -1000 <= int(temp[1]) <= 1500:
            result["battery_c"] = int(temp[1]) / 10
    if re.search(r"(?:HAL Ready\s*[:=]\s*false|IsStatusOverride\s*[:=]\s*true)", raw, re.I):
        result["thermal_status"] = None
    if re.search(r"(?:present:\s*false|updates stopped)", raw, re.I):
        result["battery_c"] = None
    return result
