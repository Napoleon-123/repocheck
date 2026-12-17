"""Probe layer: trusted execution only, and a profile that can be built without probing."""
import os

import pytest

from repocheck.contracts import MachineProfile
from repocheck.machine import collect_local_machine, probe_disk, profile_to_environment
from repocheck.machine import base


def test_tool_outside_trusted_dirs_is_not_executed(tmp_path, monkeypatch):
    fake = tmp_path / 'node'
    fake.write_text('#!/bin/sh\necho hacked\n')
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path))
    profile = collect_local_machine()
    assert 'node' not in profile.tools
    assert 'node' in profile.unverified
    assert '不在可信目录' in profile.unverified['node']


def test_run_trusted_refuses_untrusted_and_accepts_trusted(tmp_path, monkeypatch):
    fake = tmp_path / 'tool'
    fake.write_text('#!/bin/sh\necho ran\n')
    fake.chmod(0o755)
    monkeypatch.setenv('PATH', str(tmp_path))
    assert base.run_trusted(['tool']) is None
    # Busybox/Alpine keeps `true` in /bin, not /usr/bin: resolve it, don't hardcode.
    import shutil
    true_path = shutil.which('true', path='/usr/bin:/bin') or '/bin/true'
    monkeypatch.setattr(base, 'locate', lambda binary: (true_path, ''))
    assert base.run_trusted(['true']) == ''


def test_run_trusted_returns_none_on_failure_or_timeout(monkeypatch):
    monkeypatch.setattr(base, 'locate', lambda binary: ('/usr/bin/tool', ''))
    monkeypatch.setattr(base.subprocess, 'run', lambda *a, **k: (_ for _ in ()).throw(OSError('no')))
    assert base.run_trusted(['tool']) is None


def test_locate_falls_back_to_trusted_dirs_when_path_is_minimal(tmp_path, monkeypatch):
    """A GUI app inherits a PATH without Homebrew; the tool must still be found."""
    trusted = tmp_path / 'trusted'
    trusted.mkdir()
    tool = trusted / 'mytool'
    tool.write_text('#!/bin/sh\necho 1.2.3\n')
    tool.chmod(0o755)
    monkeypatch.setattr(base, 'TRUSTED_DIRS', (str(trusted),))
    monkeypatch.setenv('PATH', '/usr/bin:/bin')
    assert base.locate('mytool') == (str(tool), '')


def test_locate_prefers_shell_result_over_trusted_fallback(tmp_path, monkeypatch):
    trusted = tmp_path / 'trusted'
    trusted.mkdir()
    (trusted / 'mytool').write_text('#!/bin/sh\necho fallback\n')
    (trusted / 'mytool').chmod(0o755)
    first = tmp_path / 'first'
    first.mkdir()
    (first / 'mytool').write_text('#!/bin/sh\necho first\n')
    (first / 'mytool').chmod(0o755)
    monkeypatch.setattr(base, 'TRUSTED_DIRS', (str(trusted),))
    monkeypatch.setenv('PATH', str(first))
    # PATH winner is outside the trusted set: refuse, never swap in another binary.
    assert base.locate('mytool') == (None, 'untrusted')


def test_profile_can_be_constructed_without_probing():
    profile = MachineProfile(id='t', label='t', source='file', schema_version='2.0',
                             os={'python_version': '3.12.0'}, cpu={}, memory={}, disk={},
                             gpu=[], tools={'node': '18.0.0'}, unverified={}, system_libs={},
                             packages={}, collected_at='')
    assert profile.tools['node'] == '18.0.0'
    env = profile_to_environment(profile)
    assert env['tools'] == {'node': '18.0.0'} and env['python_packages'] == {}


def test_disk_path_selects_the_volume(tmp_path, monkeypatch):
    def usage(path):
        gb = 1024 ** 3
        return (100 * gb, 40 * gb, 60 * gb) if path == str(tmp_path) else (10 * gb, 9 * gb, 1 * gb)
    monkeypatch.setattr('repocheck.machine.shutil.disk_usage', usage)
    assert probe_disk(None)['free_gb'] == 1.0
    assert probe_disk(str(tmp_path))['free_gb'] == 60.0
    assert probe_disk(str(tmp_path))['path'] == str(tmp_path)


def test_disk_path_option_reaches_the_report(tmp_path, monkeypatch):
    seen = []

    def fake_machine(disk_path=None):
        seen.append(disk_path)
        return MachineProfile(disk={'free_gb': 5.0, 'path': str(disk_path)})
    from repocheck import __main__ as cli
    monkeypatch.setattr(cli, 'collect_local_machine', fake_machine)
    fixture = tmp_path / 'repo'
    fixture.mkdir()
    (fixture / 'pyproject.toml').write_text('[project]\nname="x"\nversion="1"\n', encoding='utf-8')
    out = tmp_path / 'out.json'
    cli.main(['--fixture', str(fixture), '--disk-path', str(tmp_path), '--export-json', str(out)])
    assert seen == [str(tmp_path)]
    import json
    assert json.loads(out.read_text(encoding='utf-8'))['local_environment']['disk']['free_gb'] == 5.0


def test_local_probe_reports_this_machine():
    profile = collect_local_machine()
    assert profile.source == 'local_probe' and profile.collected_at
    assert 'python' in profile.tools
    assert 'pip' in profile.packages
    assert profile.disk['path'] == os.path.abspath(os.path.expanduser('~'))
    assert profile.gpu, 'even without a GPU the profile must say so explicitly'


@pytest.mark.parametrize('args', [['../etc/passwd'], ['relative/tool']])
def test_run_system_never_uses_relative_paths(args):
    assert base.run_system(args) is None


def test_linux_os_release_and_glibc_parsing():
    from repocheck.machine.linux import parse_ldd, parse_os_release
    info = parse_os_release(
        'NAME="Ubuntu"\nPRETTY_NAME="Ubuntu 22.04.4 LTS"\nVERSION_ID="22.04"\nID=ubuntu\n')
    assert info == {'distro': 'Ubuntu 22.04.4 LTS', 'distro_version': '22.04',
                    'distro_id': 'ubuntu'}
    ubuntu = parse_ldd('ldd (Ubuntu GLIBC 2.35-0ubuntu3.1) 2.35\nCopyright ...\n')
    assert ubuntu == '2.35'
    assert parse_ldd('musl libc (x86_64)\nVersion 1.2.4') == ''
    assert parse_ldd('') == ''


def test_linux_proc_and_smi_parsing():
    from repocheck.machine.linux import parse_cpuinfo, parse_meminfo, parse_nvidia_smi
    cpu = parse_cpuinfo('model name\t: Intel(R) Xeon(R) Gold 6248\ncpu cores\t: 20\n'
                        'siblings\t: 40\n', 8)
    assert cpu == {'model': 'Intel(R) Xeon(R) Gold 6248', 'cores': 20, 'threads': 40}
    mem = parse_meminfo('MemTotal:       65865344 kB\nMemAvailable:   41234567 kB\n')
    assert (mem['total_gb'], mem['available_gb']) == (62.81, 39.32)
    gpus = parse_nvidia_smi('NVIDIA A100-SXM4-80GB, 81920, 81000, 535.129.03\n')
    assert gpus[0]['model'] == 'NVIDIA A100-SXM4-80GB'
    assert (gpus[0]['memory_total_mb'], gpus[0]['driver_version']) == (81920, '535.129.03')
    assert parse_nvidia_smi('') == []


def test_linux_nvcc_parsing():
    from repocheck.machine.linux import parse_nvcc
    text = ('nvcc: NVIDIA (R) Cuda compiler driver\n'
            'Cuda compilation tools, release 12.4, V12.4.131\n')
    assert parse_nvcc(text) == '12.4'
    assert parse_nvcc('') == ''


def test_linux_probes_against_a_real_ubuntu_arm64_capture():
    """Regression fixture: real /etc/os-release, /proc/* and ldd output from a VM.

    It is the only Linux evidence available on this machine; the arm64 CPU layout
    (no `model name` / `cpu cores`) is exactly what the parser has to survive.
    """
    from pathlib import Path
    from repocheck.machine.linux import (
        parse_cpuinfo, parse_ldd, parse_meminfo, parse_nvidia_smi, parse_os_release,
    )

    base = Path(__file__).parent / 'fixtures' / 'linux' / 'ubuntu-24.04.5-aarch64'
    os_info = parse_os_release((base / 'os-release.txt').read_text(encoding='utf-8'))
    assert os_info == {'distro': 'Ubuntu 24.04.5 LTS', 'distro_version': '24.04',
                       'distro_id': 'ubuntu'}

    cpu = parse_cpuinfo((base / 'cpuinfo.txt').read_text(encoding='utf-8'))
    assert cpu['cores'] == 4 and cpu['threads'] == 4
    assert cpu['model'] == '未知'  # arm64 genuinely has no model name; do not invent one

    mem = parse_meminfo((base / 'meminfo.txt').read_text(encoding='utf-8'))
    assert 7.0 <= mem['total_gb'] <= 9.0 and mem['available_gb'] > 0

    assert parse_ldd((base / 'ldd-version.txt').read_text(encoding='utf-8')) == '2.39'
    assert parse_nvidia_smi((base / 'nvidia-smi.txt').read_text(encoding='utf-8')) == []


def test_cli_report_keeps_system_libs_and_unverified(tmp_path, monkeypatch, capsys):
    """The CLI flattens and rebuilds the profile; glibc must survive that trip."""
    import json
    from repocheck import __main__ as cli
    from repocheck.contracts import MachineProfile

    profile = MachineProfile(
        os={'system': 'Linux', 'python_version': '3.12.3'},
        cpu={'cores': 4, 'threads': 4, 'arch': 'aarch64'}, memory={}, disk={}, gpu=[],
        tools={'python': '3.12.3'}, system_libs={'glibc': '2.39'},
        unverified={'nvidia-smi': '本机 PATH 未找到 nvidia-smi'},
        packages={'pip': {}}, collected_at='2026-12-13T00:00:00+00:00')
    monkeypatch.setattr(cli, 'collect_local_machine', lambda *a, **k: profile)
    fixture = tmp_path / 'repo'
    fixture.mkdir()
    (fixture / 'pyproject.toml').write_text(
        '[project]\nname="x"\nversion="1"\nrequires-python=">=3.11"\n', encoding='utf-8')

    cli.main(['--fixture', str(fixture), '--json'])
    out = json.loads(capsys.readouterr().out)
    machine = out['machines'][0]
    assert machine['system_libs'] == {'glibc': '2.39'}
    assert 'nvidia-smi' in machine['unverified']


def test_arm64_cpuinfo_falls_back_to_the_architecture():
    from repocheck.machine.linux import parse_cpuinfo
    single = 'processor\t: 0\nBogoMIPS\t: 48.00\nFeatures\t: fp asimd\n'
    info = parse_cpuinfo(single, 8, 'aarch64')
    assert (info['model'], info['cores']) == ('aarch64', 1)
    four = ''.join(f'processor\t: {i}\n' for i in range(4))
    info = parse_cpuinfo(four, 8, 'aarch64')
    assert (info['model'], info['cores'], info['threads']) == ('aarch64', 4, 4)
