"""Linux probes.

The parsing is split into pure functions so the Linux logic can be tested on any
operating system: only the small probe wrappers touch /proc, /etc and PATH.
"""
from __future__ import annotations

import os
import platform
import re

from .base import read_file, run_system, run_trusted


def parse_os_release(text: str) -> dict:
    info: dict = {}
    for line in text.splitlines():
        if '=' not in line or line.lstrip().startswith('#'):
            continue
        key, value = line.split('=', 1)
        value = value.strip().strip('"')
        if key == 'PRETTY_NAME':
            info['distro'] = value
        elif key == 'VERSION_ID':
            info['distro_version'] = value
        elif key == 'ID':
            info['distro_id'] = value
    return info


def probe_os() -> dict:
    info = {
        'system': platform.system(), 'release': platform.release(), 'version': platform.version(),
        'machine': platform.machine(), 'processor': platform.processor(),
        'python_version': platform.python_version(), 'python_implementation': platform.python_implementation(),
        'python_compiler': platform.python_compiler(),
    }
    info.update(parse_os_release(read_file('/etc/os-release')))
    # WSL reports itself as Linux; naming it helps explain macOS-only toolchains.
    if 'microsoft' in (read_file('/proc/version') or '').lower():
        info['wsl'] = '是'
    return info


def parse_cpuinfo(text: str, fallback_cores: int = 0, fallback_model: str = '') -> dict:
    """Read x86 and arm64 `/proc/cpuinfo`.

    arm64 has no `model name`, `cpu cores` or `siblings` keys at all: it lists one
    `processor` block per CPU. Counting those blocks keeps the core count real
    instead of reporting 0 (x86 hosts still use the dedicated keys).
    """
    model, cores, siblings, processors = None, 0, 0, 0
    for line in text.splitlines():
        if ':' not in line:
            continue
        key, value = line.split(':', 1)
        key, value = key.strip(), value.strip()
        if key == 'processor':
            processors += 1
        elif key == 'model name' and value:
            model = value
        elif key in ('Hardware', 'Model') and value and value not in ('-', '0') and model is None:
            model = value
        elif key == 'cpu cores':
            cores = int(value or 0)
        elif key == 'siblings':
            siblings = int(value or 0)
    return {
        'model': model or fallback_model or '未知',
        'cores': cores or processors or fallback_cores,
        'threads': siblings or processors or fallback_cores,
    }


def probe_cpu() -> dict:
    info = {'model': '未知', 'cores': 0, 'threads': 0, 'arch': platform.machine()}
    # arm64 kernels publish no `model name` line; name the architecture instead
    # of reporting the CPU as unknown on exactly the machines that use it.
    info.update(parse_cpuinfo(read_file('/proc/cpuinfo'), os.cpu_count() or 0,
                              platform.processor() or platform.machine()))
    return info


def parse_meminfo(text: str) -> dict:
    total = available = 0
    for line in text.splitlines():
        if line.startswith('MemTotal:'):
            total = int(line.split()[1])
        elif line.startswith('MemAvailable:'):
            available = int(line.split()[1])
    return {
        'total_gb': round(total / 1024 / 1024, 2) if total else 0.0,
        'available_gb': round(available / 1024 / 1024, 2) if available else 0.0,
    }


def probe_memory() -> dict:
    info = {'total_gb': 0.0, 'available_gb': 0.0, 'used_gb': 0.0}
    values = parse_meminfo(read_file('/proc/meminfo'))
    info.update(values)
    info['used_gb'] = round(values['total_gb'] - values['available_gb'], 2)
    return info


def parse_nvidia_smi(text: str) -> list[dict]:
    gpus = []
    for line in (text or '').splitlines():
        parts = [p.strip() for p in line.split(',')]
        if len(parts) >= 4:
            gpus.append({
                'vendor': 'NVIDIA', 'model': parts[0],
                'memory_total_mb': int(parts[1]) if parts[1].isdigit() else 0,
                'memory_free_mb': int(parts[2]) if parts[2].isdigit() else 0,
                'driver_version': parts[3],
            })
    return gpus


def probe_gpu() -> list[dict]:
    smi = run_trusted(['nvidia-smi', '--query-gpu=name,memory.total,memory.free,driver_version',
                       '--format=csv,noheader,nounits'])
    gpus = parse_nvidia_smi(smi or '')
    if gpus:
        return gpus
    gpus = []
    for line in (run_system(['lspci', '-nn']) or '').splitlines():
        if 'VGA' in line or '3D' in line or 'Display' in line:
            gpus.append({'vendor': 'Unknown', 'model': line.strip(), 'memory_total_mb': 0,
                         'memory_free_mb': 0, 'driver_version': ''})
    return gpus


def parse_ldd(text: str) -> str:
    """`ldd --version` prints the glibc version in its first line.

    Ubuntu: ``ldd (Ubuntu GLIBC 2.35-0ubuntu3.1) 2.35``
    Alpine: ``musl libc (x86_64) Version 1.2.4`` → no glibc.
    """
    first = (text or '').strip().splitlines()[0] if (text or '').strip() else ''
    match = re.search(r'GLIBC[^)]*\)\s*(\d+\.\d+(?:\.\d+)?)', first)
    if match:
        return match.group(1)
    match = re.search(r'\b(\d+\.\d+(?:\.\d+)?)\s*$', first)
    return match.group(1) if match and 'musl' not in first.lower() else ''


def parse_nvcc(text: str) -> str:
    match = re.search(r'release\s+(\d+\.\d+)', text or '')
    return match.group(1) if match else ''


def probe_system_libs() -> dict:
    libs: dict = {}
    glibc = parse_ldd(run_system(['ldd', '--version']) or '')
    if glibc:
        libs['glibc'] = glibc
    cuda = parse_nvcc(run_trusted(['nvcc', '--version']) or '')
    if not cuda:
        cuda = parse_nvcc(read_file('/usr/local/cuda/version.txt'))
    if cuda:
        libs['cuda'] = cuda
    return libs
