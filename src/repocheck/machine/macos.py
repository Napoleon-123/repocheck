"""macOS probes (Apple hardware)."""
from __future__ import annotations

import json
import platform

from .base import run_system


def probe_os() -> dict:
    info = {
        'system': platform.system(), 'release': platform.release(), 'version': platform.version(),
        'machine': platform.machine(), 'processor': platform.processor(),
        'python_version': platform.python_version(), 'python_implementation': platform.python_implementation(),
        'python_compiler': platform.python_compiler(),
    }
    for line in (run_system(['sw_vers']) or '').splitlines():
        if ':' in line:
            key, value = line.split(':', 1)
            info[key.strip().lower().replace(' ', '_')] = value.strip()
    return info


def probe_cpu() -> dict:
    info = {'model': '未知', 'cores': 0, 'threads': 0, 'arch': platform.machine()}
    model = run_system(['sysctl', '-n', 'machdep.cpu.brand_string'])
    cores = run_system(['sysctl', '-n', 'hw.physicalcpu'])
    threads = run_system(['sysctl', '-n', 'hw.logicalcpu'])
    if model:
        info['model'] = model
    if cores and cores.isdigit():
        info['cores'] = int(cores)
    if threads and threads.isdigit():
        info['threads'] = int(threads)
    return info


def probe_memory() -> dict:
    info = {'total_gb': 0.0, 'available_gb': 0.0, 'used_gb': 0.0}
    total = run_system(['sysctl', '-n', 'hw.memsize'])
    if total and total.isdigit():
        info['total_gb'] = round(int(total) / 1024 / 1024 / 1024, 2)
    stat = run_system(['vm_stat']) or ''
    pages = {'Pages free': 0, 'Pages inactive': 0}
    page_size = 4096
    for line in stat.splitlines():
        if 'page size' in line.lower():
            try:
                page_size = int(line.split()[-1])
            except ValueError:
                pass
        for name in pages:
            if name in line:
                try:
                    pages[name] = int(line.split()[-1].rstrip('.'))
                except ValueError:
                    pass
    available = (pages['Pages free'] + pages['Pages inactive']) * page_size
    info['available_gb'] = round(available / 1024 / 1024 / 1024, 2)
    info['used_gb'] = round(info['total_gb'] - info['available_gb'], 2)
    return info


def probe_gpu() -> list[dict]:
    """Apple GPUs share unified memory; there is no dedicated VRAM to report."""
    gpus = []
    profiler = run_system(['system_profiler', 'SPDisplaysDataType', '-json'], timeout=8.0)
    try:
        data = json.loads(profiler) if profiler else {}
        for card in data.get('SPDisplaysDataType', []):
            gpus.append({
                'vendor': card.get('sppci_vendor', 'Apple'),
                'model': card.get('sppci_model', card.get('spdisplays_chipset_model', 'Unknown')),
                # Unified memory is reported by the memory probe, not as dedicated VRAM.
                'memory_total_mb': 0, 'memory_free_mb': 0,
                'driver_version': card.get('spdisplays_driver_version', card.get('sppci_driver_version', '')),
            })
    except (json.JSONDecodeError, AttributeError):
        pass
    return gpus


def probe_system_libs() -> dict:
    # Detailed system-library probing (FR-45) is scheduled for P2.
    return {}

