"""Detect RAM/VRAM, full machine specs, and pick a scale profile."""

from __future__ import annotations

import os
import platform
import re
import shutil
import socket
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

ProfileName = Literal["tiny", "medium", "large"]


@dataclass(frozen=True)
class Hardware:
    ram_gb: float
    vram_gb: float
    gpu_name: str
    profile: ProfileName

    def as_dict(self) -> dict:
        return {
            "ram_gb": round(self.ram_gb, 1),
            "vram_gb": round(self.vram_gb, 1),
            "gpu_name": self.gpu_name,
            "profile": self.profile,
        }


def ram_gb() -> float:
    try:
        with open("/proc/meminfo", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1024 / 1024
    except OSError:
        pass
    return 0.0


def _nvidia_vram() -> tuple[float, str]:
    smi = shutil.which("nvidia-smi")
    if not smi:
        return 0.0, ""
    try:
        out = subprocess.check_output(
            [
                smi,
                "--query-gpu=memory.total,name",
                "--format=csv,noheader,nounits",
            ],
            text=True,
            timeout=3,
            stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.SubprocessError):
        return 0.0, ""
    total = 0.0
    names: list[str] = []
    for raw in out.strip().splitlines():
        parts = [p.strip() for p in raw.split(",", 1)]
        if not parts:
            continue
        try:
            total += float(parts[0]) / 1024.0
        except ValueError:
            continue
        if len(parts) > 1 and parts[1]:
            names.append(parts[1])
    return total, ", ".join(names)


def _to_gb(value: float, unit: str = "") -> float:
    """Convert a ROCm memory reading to GiB. Default unit is bytes for large values."""
    u = (unit or "").strip().upper().strip("()")
    if u in {"B", "BYTE", "BYTES"}:
        return value / 1024**3
    if u in {"KB", "KIB"}:
        return value / 1024**2
    if u in {"MB", "MIB"}:
        return value / 1024.0
    if u in {"GB", "GIB"}:
        return value
    if value >= 20_000_000:  # 512 MiB iGPU and up, reported in bytes
        return value / 1024**3
    if value > 256:  # typical MiB reading
        return value / 1024.0
    return value


def _header_unit(header: str) -> str:
    match = re.search(r"\(([A-Za-z]+)\)", header or "")
    return match.group(1) if match else ""


def parse_rocm_vram_csv(text: str) -> list[tuple[str, float]]:
    """Parse `rocm-smi --showmeminfo vram --csv` into (device, vram_gb) rows.

    Current ROCm prints bytes, e.g. `card0,34208743424,27701358592`.
    Older builds used MiB. We pick the largest card (discrete over iGPU).
    """
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return []
    rows: list[tuple[str, float]] = []
    header_cells = [c.strip() for c in lines[0].split(",")]
    total_idx = None
    unit = ""
    for i, cell in enumerate(header_cells):
        low = cell.lower()
        if "total" in low and "used" not in low:
            total_idx = i
            unit = _header_unit(cell)
            break
    body = lines[1:] if total_idx is not None else lines
    for line in body:
        cells = [c.strip() for c in line.split(",")]
        if not cells:
            continue
        device = cells[0] if cells[0] and not cells[0].replace(".", "", 1).isdigit() else f"gpu{len(rows)}"
        raw = None
        if total_idx is not None and total_idx < len(cells):
            try:
                raw = float(cells[total_idx])
            except ValueError:
                raw = None
        if raw is None:
            nums = []
            for cell in cells[1:] or cells:
                try:
                    nums.append(float(cell))
                except ValueError:
                    continue
            if not nums:
                continue
            raw = max(nums)
        gb = _to_gb(raw, unit)
        if gb > 0:
            rows.append((device, gb))
    return rows


def parse_rocm_device_names(text: str) -> dict[int, str]:
    """Parse `rocm-smi -i` GPU index → product name.

    ROCm prints either `GPU[0]: Device Name: Foo` or
    `GPU[0]\\t\\t: Device Name: \\t\\tFoo`.
    """
    names: dict[int, str] = {}
    for line in (text or "").splitlines():
        match = re.search(
            r"GPU\[(\d+)\]\s*:?\s*Device Name:\s*(.+)$",
            line.strip(),
        )
        if match:
            names[int(match.group(1))] = match.group(2).strip()
    return names


def _device_index(device: str) -> int | None:
    match = re.search(r"(\d+)$", device or "")
    return int(match.group(1)) if match else None


def _sysfs_amd_vram() -> tuple[float, str]:
    drm = Path("/sys/class/drm")
    if not drm.is_dir():
        return 0.0, ""
    best = 0.0
    for total in drm.glob("card*/device/mem_info_vram_total"):
        try:
            n = int(total.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            continue
        gb = n / 1024**3
        if gb > best:
            best = gb
    if best >= 0.25:
        return best, "AMD GPU"
    return 0.0, ""


def _rocm_vram() -> tuple[float, str]:
    smi = shutil.which("rocm-smi")
    csv_text = ""
    id_text = ""
    if smi:
        try:
            csv_text = subprocess.check_output(
                [smi, "--showmeminfo", "vram", "--csv"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            csv_text = ""
        try:
            id_text = subprocess.check_output(
                [smi, "-i"],
                text=True,
                timeout=3,
                stderr=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError):
            id_text = ""
    rows = parse_rocm_vram_csv(csv_text) if csv_text else []
    names = parse_rocm_device_names(id_text) if id_text else {}
    if rows:
        device, gb = max(rows, key=lambda row: row[1])
        idx = _device_index(device)
        name = names.get(idx or 0, "") if idx is not None else ""
        if not name and names:
            # Prefer the name that isn't the tiny iGPU when we know VRAM.
            name = names.get(max(names), names[next(iter(names))])
        if gb >= 0.25:
            return gb, name or "AMD GPU"
    return _sysfs_amd_vram()


def classify(ram: float, vram: float) -> ProfileName:
    override = os.environ.get("HARNESS_PROFILE", "").strip().lower()
    if override in {"tiny", "medium", "large"}:
        return override  # type: ignore[return-value]
    # 32 GB VRAM / 64 GB RAM machine lands on large.
    if vram >= 24 or ram >= 48:
        return "large"
    if vram >= 8 or ram >= 16:
        return "medium"
    return "tiny"


def detect() -> Hardware:
    nvidia_gb, nvidia_name = _nvidia_vram()
    if nvidia_gb > 0:
        vram, name = nvidia_gb, nvidia_name
    else:
        vram, name = _rocm_vram()
        if not name or name == "AMD GPU":
            name = _pci_gpu() or name or "none"
    ram = ram_gb()
    return Hardware(ram_gb=ram, vram_gb=vram, gpu_name=name, profile=classify(ram, vram))


def _kv(path: str) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return out
    for line in text.splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip()
    return out


def _os_name() -> str:
    data = {}
    try:
        for line in Path("/etc/os-release").read_text(encoding="utf-8").splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                data[k] = v.strip().strip('"')
    except OSError:
        pass
    return data.get("PRETTY_NAME") or platform.platform()


def _cpu() -> dict[str, Any]:
    info = _kv("/proc/cpuinfo")
    name = info.get("model name") or platform.processor() or "unknown"
    physical: set[str] = set()
    logical = 0
    try:
        raw = Path("/proc/cpuinfo").read_text(encoding="utf-8", errors="replace")
    except OSError:
        raw = ""
    for block in raw.split("\n\n"):
        if "processor" in block:
            logical += 1
        for line in block.splitlines():
            if line.startswith("core id"):
                physical.add(line.split(":", 1)[1].strip())
    cores = len(physical) or logical or os.cpu_count() or 0
    threads = logical or os.cpu_count() or 0
    mhz = 0.0
    try:
        mhz = float(info.get("cpu MHz") or 0)
    except ValueError:
        pass
    max_mhz = 0.0
    try:
        p = Path("/sys/devices/system/cpu/cpu0/cpufreq/cpuinfo_max_freq")
        if p.is_file():
            max_mhz = int(p.read_text().strip()) / 1000.0
    except (OSError, ValueError):
        pass
    return {
        "name": name,
        "cores": cores,
        "threads": threads,
        "mhz": round(max_mhz or mhz, 0),
    }


def _mem() -> dict[str, float]:
    info = _kv("/proc/meminfo")

    def gb(key: str) -> float:
        raw = info.get(key, "0").split()[0]
        try:
            return round(int(raw) / 1024 / 1024, 1)
        except ValueError:
            return 0.0

    return {
        "total_gb": gb("MemTotal"),
        "available_gb": gb("MemAvailable"),
        "used_gb": round(max(gb("MemTotal") - gb("MemAvailable"), 0.0), 1),
        "swap_total_gb": gb("SwapTotal"),
        "swap_used_gb": round(max(gb("SwapTotal") - gb("SwapFree"), 0.0), 1),
    }


def _pci_gpu() -> str:
    lspci = shutil.which("lspci")
    if not lspci:
        return ""
    try:
        out = subprocess.check_output([lspci], text=True, timeout=2, stderr=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    for line in out.splitlines():
        if "VGA compatible controller" in line or "3D controller" in line:
            name = line.split(":", 2)[-1].strip()
            name = name.replace("Intel Corporation ", "").replace("NVIDIA Corporation ", "")
            if " (rev " in name:
                name = name.split(" (rev ")[0]
            return name
    return ""


def _gpu() -> dict[str, Any]:
    nvidia_gb, nvidia_name = _nvidia_vram()
    if nvidia_name:
        return {"name": nvidia_name, "vram_gb": round(nvidia_gb, 1), "kind": "nvidia"}
    rocm_gb, rocm_name = _rocm_vram()
    if rocm_gb > 0:
        name = rocm_name if rocm_name and rocm_name != "AMD GPU" else (_pci_gpu() or rocm_name or "AMD GPU")
        return {"name": name, "vram_gb": round(rocm_gb, 1), "kind": "amd"}
    pci = _pci_gpu()
    return {"name": pci or "none", "vram_gb": 0.0, "kind": "igpu" if pci else "none"}


def _disk() -> dict[str, float]:
    try:
        usage = shutil.disk_usage("/")
    except OSError:
        return {"total_gb": 0.0, "free_gb": 0.0, "used_gb": 0.0}
    return {
        "total_gb": round(usage.total / 1024**3, 1),
        "free_gb": round(usage.free / 1024**3, 1),
        "used_gb": round((usage.total - usage.free) / 1024**3, 1),
    }


_SPECS_CACHE: dict[str, Any] = {"t": 0.0, "v": {}}


def specs() -> dict[str, Any]:
    now = time.time()
    cached = _SPECS_CACHE.get("v") or {}
    if cached and now - float(_SPECS_CACHE.get("t") or 0) < 5:
        return cached
    mem = _mem()
    gpu = _gpu()
    cpu = _cpu()
    disk = _disk()
    payload = {
        "host": socket.gethostname(),
        "os": _os_name(),
        "kernel": platform.release(),
        "arch": platform.machine(),
        "cpu": cpu["name"],
        "cores": cpu["cores"],
        "threads": cpu["threads"],
        "cpu_mhz": cpu["mhz"],
        "ram_gb": mem["total_gb"],
        "ram_used_gb": mem["used_gb"],
        "ram_available_gb": mem["available_gb"],
        "swap_gb": mem["swap_total_gb"],
        "swap_used_gb": mem["swap_used_gb"],
        "gpu": gpu["name"],
        "gpu_kind": gpu["kind"],
        "vram_gb": gpu["vram_gb"],
        "disk_gb": disk["total_gb"],
        "disk_used_gb": disk["used_gb"],
        "disk_free_gb": disk["free_gb"],
        "profile": classify(mem["total_gb"], gpu["vram_gb"]),
    }
    _SPECS_CACHE["t"] = now
    _SPECS_CACHE["v"] = payload
    return payload
