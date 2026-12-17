"""Probe layer: turns this computer into a :class:`MachineProfile`.

Nothing outside this package runs system commands. The platform module is
chosen once, here; each platform module exposes the same five probe functions.
"""
from __future__ import annotations

import platform
import shutil
from datetime import datetime
from pathlib import Path

from ..contracts import MachineProfile
from .base import probe_tools, python_packages, read_file

_MODULES = {'Darwin': 'macos', 'Linux': 'linux'}


def platform_module():
    name = _MODULES.get(platform.system())
    if name is None:
        raise RuntimeError(f'暂不支持探测此操作系统：{platform.system()}')
    module = __import__(f'{__name__}.{name}', fromlist=[name])
    return module


def probe_disk(path: str | None = None) -> dict:
    """Disk usage of the volume holding `path` (default: the user's home directory)."""
    target = str(Path(path or Path.home()).resolve())
    info = {'total_gb': 0.0, 'free_gb': 0.0, 'used_gb': 0.0, 'path': target}
    try:
        total, used, free = shutil.disk_usage(target)
        info['total_gb'] = round(total / 1024 / 1024 / 1024, 2)
        info['free_gb'] = round(free / 1024 / 1024 / 1024, 2)
        info['used_gb'] = round(used / 1024 / 1024 / 1024, 2)
    except OSError:
        pass
    return info


def collect_local_machine(disk_path: str | None = None) -> MachineProfile:
    """Describe this computer. Never raises for a missing tool; unknown values stay empty."""
    mod = platform_module()
    tools, unverified = probe_tools()
    gpus = mod.probe_gpu()
    if not gpus:
        gpus = [{'vendor': '未检测到', 'model': '无独立 GPU 或无法识别', 'memory_total_mb': 0,
                 'memory_free_mb': 0, 'driver_version': ''}]
    return MachineProfile(
        id='local', label='本机探测', source='local_probe', schema_version='2.0',
        os=mod.probe_os(), cpu=mod.probe_cpu(), memory=mod.probe_memory(), disk=probe_disk(disk_path),
        gpu=gpus, tools=tools, system_libs=mod.probe_system_libs(),
        packages={'pip': python_packages()},
        collected_at=datetime.now().astimezone().isoformat(timespec='seconds'),
        unverified=unverified,
    )


def profile_to_environment(profile: MachineProfile) -> dict:
    """Old flat dictionary shape, kept for existing exports and scripts.

    `system_libs` is carried too: the CLI rebuilds a profile from this dict, and
    dropping it made glibc/CUDA probes invisible on Linux (empty `system_libs`
    even after `ldd --version` succeeded). `unverified` is carried for display:
    it explains why a command was not run without changing the comparison.
    """
    return {
        'cpu': dict(profile.cpu), 'memory': dict(profile.memory), 'disk': dict(profile.disk),
        'gpu': list(profile.gpu), 'os': dict(profile.os), 'tools': dict(profile.tools),
        'system_libs': dict(profile.system_libs), 'unverified': dict(profile.unverified),
        'python_packages': dict(profile.packages.get('pip', {})),
        'collected_at': profile.collected_at,
    }


__all__ = ['collect_local_machine', 'probe_disk', 'profile_to_environment', 'platform_module',
           'MachineProfile', 'read_file']
