"""Hygiene tests: the public repository must stay free of local-machine traces.

Two guards:
1. Content scan over the git-tracked tree — no real home paths, no private
   document names that were deliberately archived out of the repository.
2. The `--public` export must redact the current user's home directory from
   every string in the report (notes, evidence, error messages included).
"""
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from repocheck.contracts import (
    AssessmentReport, ComparisonItem, Evidence, LocalEnvironment, Origin,
    Requirement, RepositoryInfo, Status, Summary, ValueType,
)
from repocheck.__main__ import to_public
from repocheck.redact import redact_home, redact_tree

REPO_ROOT = Path(__file__).resolve().parent.parent

# Files that define the guards themselves; they legitimately spell the
# banned patterns out and are skipped by the content scan.
GUARD_FILES = {'tests/test_hygiene.py', 'scripts/release_check.py',
               'docs/RELEASE_CHECKLIST.md'}
# Placeholders used by synthetic test data and docstrings; a real username
# segment would not match these.
PATH_PATTERNS = [
    re.compile(r'/Users/(?!user\b|example\b|realuser\b|shared\b)[A-Za-z0-9_.-]+'),
    re.compile(r'/home/(?!user\b|example\b)[A-Za-z0-9_.-]+'),
    re.compile(r'/opt/anaconda'),
]
PLAIN_PATTERNS = ['superpowers', '求职']


def tracked_files():
    proc = subprocess.run(['git', 'ls-files'], cwd=REPO_ROOT,
                          capture_output=True, text=True)
    if proc.returncode != 0:
        pytest.skip('git ls-files unavailable; run from a git checkout')
    return [REPO_ROOT / line for line in proc.stdout.splitlines() if line]


def test_tracked_tree_has_no_local_machine_traces():
    offenders = []
    for path in tracked_files():
        rel = path.relative_to(REPO_ROOT).as_posix()
        if not path.is_file() or rel in GUARD_FILES:
            continue
        text = path.read_bytes().decode('utf-8', 'replace')
        for pattern in PATH_PATTERNS:
            for match in pattern.finditer(text):
                offenders.append(f'{rel}: {match.group(0)!r}')
        for pattern in PLAIN_PATTERNS:
            if pattern in text:
                offenders.append(f'{rel}: {pattern}')
    assert not offenders, 'local/private traces found in tracked files:\n' + '\n'.join(offenders)


def test_tracked_tree_excludes_private_directories():
    banned_prefixes = ('desktop/', 'docs/superpowers/', 'docs/research/', 'dist/', 'build/')
    offenders = [str(p.relative_to(REPO_ROOT)) for p in tracked_files()
                 if str(p.relative_to(REPO_ROOT)).startswith(banned_prefixes)]
    assert not offenders, 'private/build paths must not be tracked:\n' + '\n'.join(offenders)


def _report_with_home_traces(home: str) -> AssessmentReport:
    local = LocalEnvironment(
        cpu={}, memory={}, disk={}, gpu=[], os={}, tools={}, python_packages={},
        collected_at='',
    )
    requirement = Requirement(
        id='python-1', category='runtime', key='python', minimum='3.11',
        recommended=None, value_type=ValueType.SEMVER, unit=None, origin=Origin.DECLARED,
        source='pyproject.toml:project.requires-python',
        evidence=Evidence(source='manifest', path=f'{home}/pyproject.toml', line=1,
                          quote=f'requires-python near {home}/cache'),
    )
    comparison = ComparisonItem(
        requirement=requirement, actual='3.12.0',
        minimum_result=Status.PASS, recommended_result=Status.PASS,
        status=Status.PASS, difference='',
        reason=f'最低要求满足（缓存 {home}/Library/Caches/repocheck）',
    )
    return AssessmentReport(
        repository=RepositoryInfo(name='test/repo', ref='main', sha='a' * 40,
                                  source='github', completeness=True),
        local_environment=local, requirements=[requirement], comparisons=[comparison],
        summary=Summary(pass_count=1, warn_count=0, fail_count=0, unknown_count=0,
                        not_applicable_count=0, overall_status=Status.PASS, total_declared=1),
        empty_reason=f'读取失败：{home}/fixtures/missing',
    )


def test_redact_home_replaces_both_slash_forms():
    home = '/Users/tester'
    assert redact_home(f'{home}/rest/of/path', home) == '~/rest/of/path'
    assert redact_home(home, home) == '~'
    assert redact_home('/opt/other/path', home) == '/opt/other/path'
    assert redact_home(f'{home}/rest/of/path') == f'{home}/rest/of/path'


def test_to_public_redacts_home_from_every_string():
    home = str(Path.home())
    if home in ('/', ''):
        pytest.skip('no meaningful home directory on this machine')
    report = _report_with_home_traces(home)
    public = to_public(report)
    dumped = json.dumps(public, default=str, ensure_ascii=False)
    assert home not in dumped
    assert '~/' in dumped


def test_redact_tree_keeps_enum_identity():
    assert redact_tree(Status.PASS) is Status.PASS
    seq = redact_tree([Status.PASS, {'k': Status.WARN}])
    assert seq[0] is Status.PASS and seq[1]['k'] is Status.WARN


def test_redact_tree_handles_tuples_and_nested_structures():
    home = str(Path.home())
    node = {'paths': (f'{home}/a', [f'{home}/b']), 'plain': 42}
    result = redact_tree(node)
    assert result['paths'] == ('~/a', ['~/b'])
    assert isinstance(result['paths'], tuple)
    assert result['plain'] == 42


def test_sys_executable_not_required_in_package_strings():
    """The package must not bake the running interpreter path into defaults."""
    src_root = REPO_ROOT / 'src'
    hits = []
    for path in src_root.rglob('*.py'):
        text = path.read_text(encoding='utf-8', errors='replace')
        if sys.executable in text:
            hits.append(str(path.relative_to(REPO_ROOT)))
    assert not hits, 'interpreter path hardcoded in sources:\n' + '\n'.join(hits)
