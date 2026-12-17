"""Tests for RepoCheck public/private export sanitization."""

import json
from repocheck.contracts import (
    AssessmentReport, LocalEnvironment, RepositoryInfo, Summary, Status
)
from repocheck.__main__ import to_public


def test_public_export_removes_username():
    """Public export should not contain username in OS info."""
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[],
        os={
            'system': 'Darwin', 'release': '24.0', 'version': '15.0', 'machine': 'arm64',
            'processor': 'arm', 'python_version': '3.12.0', 'python_implementation': 'CPython',
            'python_compiler': 'Clang', 'username': 'realuser'
        },
        tools={}, python_packages={}, collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    json_str = json.dumps(public, default=str)
    assert 'realuser' not in json_str


def test_public_export_removes_absolute_paths():
    """Public export should not contain absolute paths with usernames."""
    local = LocalEnvironment(
        cpu={}, memory={},
        disk={'total_gb': 500, 'free_gb': 200, 'used_gb': 300, 'path': '/Users/realuser/project'},
        gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    json_str = json.dumps(public, default=str)
    assert '/Users/realuser' not in json_str
    assert 'realuser' not in json_str


def test_public_export_removes_private_registries():
    """Public export should filter out private package names."""
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={'pip': '24.0'},
        python_packages={
            'my-private-pkg': '1.0.0',
            'company-internal-lib': '2.0.0',
            'requests': '2.31.0'
        },
        collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    json_str = json.dumps(public, default=str)
    assert 'my-private-pkg' not in json_str
    assert 'company-internal-lib' not in json_str
    # Public packages should remain
    assert 'requests' in json_str


def test_public_export_keeps_cpu_info():
    """Public export should keep CPU hardware info."""
    local = LocalEnvironment(
        cpu={'model': 'Apple M3', 'cores': 8, 'threads': 8, 'arch': 'arm64'},
        memory={}, disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    assert public.local_environment.cpu.get('model') == 'Apple M3'
    assert public.local_environment.cpu.get('cores') == 8


def test_public_export_keeps_memory_info():
    """Public export should keep memory info."""
    local = LocalEnvironment(
        cpu={},
        memory={'total_gb': 16.0, 'available_gb': 10.0, 'used_gb': 6.0},
        disk={}, gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    assert public.local_environment.memory.get('total_gb') == 16.0


def test_public_export_removes_disk_path():
    """Public export should remove disk path but keep sizes."""
    local = LocalEnvironment(
        cpu={}, memory={},
        disk={'total_gb': 500.0, 'free_gb': 200.0, 'used_gb': 300.0, 'path': '/home/user'},
        gpu=[], os={}, tools={}, python_packages={}, collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    assert public.local_environment.disk.get('total_gb') == 500.0
    assert 'path' not in public.local_environment.disk


def test_public_export_keeps_gpu_info():
    """Public export should keep GPU info."""
    local = LocalEnvironment(
        cpu={}, memory={}, disk={},
        gpu=[{'vendor': 'NVIDIA', 'model': 'RTX 3080', 'memory_total_mb': 10240, 'memory_free_mb': 8192, 'driver_version': '535'}],
        os={}, tools={}, python_packages={}, collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    assert len(public.local_environment.gpu) == 1
    assert public.local_environment.gpu[0]['vendor'] == 'NVIDIA'


def test_public_export_keeps_os_info():
    """Public export should keep OS info but remove username."""
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[],
        os={
            'system': 'Darwin', 'release': '24.0', 'version': '15.0', 'machine': 'arm64',
            'processor': 'arm', 'python_version': '3.12.0', 'python_implementation': 'CPython',
            'python_compiler': 'Clang', 'username': 'realuser'
        },
        tools={}, python_packages={}, collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    assert public.local_environment.os.get('system') == 'Darwin'
    assert public.local_environment.os.get('python_version') == '3.12.0'
    assert 'username' not in public.local_environment.os


def test_public_export_keeps_tools():
    """Public export should keep tool versions."""
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={},
        tools={'python': '3.12.0', 'pip': '24.0', 'node': '20.0.0', 'git': '2.44.0'},
        python_packages={}, collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    assert public.local_environment.tools.get('python') == '3.12.0'
    assert public.local_environment.tools.get('node') == '20.0.0'


def test_public_export_filters_private_package_patterns():
    """Public export should filter various private package name patterns."""
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={}, tools={},
        python_packages={
            '_private': '1.0',
            'private-pkg': '1.0',
            'internal-tool': '1.0',
            'corp-lib': '1.0',
            'company-utils': '1.0',
            'public-package': '1.0'
        },
        collected_at=''
    )
    report = AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a'*40, source='github', completeness=True),
        local_environment=local, requirements=[], comparisons=[],
        summary=Summary(pass_count=0, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=0)
    )
    public = to_public(report)
    packages = public.local_environment.python_packages
    assert '_private' not in packages
    assert 'private-pkg' not in packages
    assert 'internal-tool' not in packages
    assert 'corp-lib' not in packages
    assert 'company-utils' not in packages
    assert 'public-package' in packages
