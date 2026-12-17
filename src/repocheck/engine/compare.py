"""Pure comparison logic: Requirement + MachineProfile -> ComparisonItem."""
from __future__ import annotations

import json
import re
from typing import Any, List, Optional, Tuple

from packaging.specifiers import SpecifierSet
from packaging.version import Version

from ..contracts import (ComparisonItem, MachineProfile, RECOMMENDED, Requirement,
                         Status, ValueType)
from ..detect.manifests import _npm_match, _platform_matches

# Parse-level failures these comparators are allowed to absorb: anything else
# is a bug and must surface instead of silently turning into a verdict.
_PARSE_ERRORS = (ValueError, TypeError, AttributeError, RecursionError, re.error)

_PLAIN_VERSION = re.compile(r'^v?\d+(?:\.\d+){0,2}$')

OS_NAMES = {
    'darwin': 'darwin', 'macos': 'darwin', 'linux': 'linux',
    'windows': 'win32', 'win32': 'win32',
}
ARCH_NAMES = {
    'arm64': 'arm64', 'aarch64': 'arm64', 'x86_64': 'x64',
    'amd64': 'x64', 'x64': 'x64', 'i386': 'ia32', 'x86': 'ia32',
}


def _compare_python_version(requirement: str, actual: str, is_recommended: bool = False,
                            notes: Optional[List[str]] = None) -> Status:
    try:
        if not isinstance(requirement, str) or not actual or actual == '未安装':
            return Status.UNKNOWN
        spec = requirement.strip()
        if spec[:1].isdigit():
            # A bare version such as a CI matrix `python-version: 3.11` names the
            # version the maintainers test with, not an exact pin: read it as the
            # floor so a newer interpreter is not reported as a mismatch.
            spec = '>=' + spec
        if SpecifierSet(spec).contains(Version(actual)):
            return Status.PASS
        return Status.WARN if is_recommended else Status.FAIL
    except _PARSE_ERRORS:
        if notes is not None:
            notes.append(f'Python 版本范围写法不受支持（{requirement}），未做猜测')
        return Status.UNKNOWN


def _compare_python_package(requirement: str, actual: str, is_recommended: bool = False) -> Status:
    try:
        if not actual or actual == '未安装':
            return Status.WARN if is_recommended else Status.FAIL
        spec = (requirement or '').strip()
        if not spec:
            return Status.PASS
        if SpecifierSet(spec).contains(Version(actual), prereleases=True):
            return Status.PASS
        return Status.WARN if is_recommended else Status.FAIL
    except _PARSE_ERRORS:
        return Status.UNKNOWN


def _compare_semver(requirement: str, actual: str, is_recommended: bool = False,
                    notes: Optional[List[str]] = None) -> Status:
    """Compare one semver range against the observed value.

    `||`, `x`/`*` wildcards and partial versions all have defined npm semantics,
    so they are evaluated rather than refused: `^20.19.0 || ^22.12.0 || >=23`
    against 26.13.1 is a genuine pass, not an unknown. Only syntax this module
    cannot evaluate (for example the hyphen range `18 - 20`) stays unknown, and
    then the reason names the syntax instead of blaming missing machine data.
    """
    if not isinstance(requirement, str):
        return Status.UNKNOWN
    if not actual or actual in ('未安装', '未采集'):
        return Status.FAIL if actual == '未安装' else Status.UNKNOWN
    spec = (requirement or '').strip()
    if not spec:
        return Status.UNKNOWN
    try:
        if re.fullmatch(r'[\s.]*[xX*]+[\s.]*', spec):
            # A pure wildcard (`*`, `x`) names no constraint at all.
            return Status.PASS
        if not re.search(r'[xX*]', spec):
            # The CI reader captures `node-version: 12.x` as a bare `12` (with a
            # possible trailing dot): that names the floor the maintainers test
            # with, not an exact pin. Wildcard ranges (`12.x`) keep their strict
            # npm semantics instead of being flattened into a floor.
            spec = re.sub(r'[.\s]*$', '', spec)
            if _PLAIN_VERSION.match(spec):
                spec = '>=' + spec.lstrip('v')
        satisfied = _npm_match(actual, spec)
    except _PARSE_ERRORS:
        if notes is not None:
            notes.append(f'版本范围写法不受支持（{spec}），未做猜测')
        return Status.UNKNOWN
    return Status.PASS if satisfied else (Status.WARN if is_recommended else Status.FAIL)


def _compare_number(requirement: Any, actual: Any, is_recommended: bool = False) -> Status:
    try:
        want = float(requirement)
        have = float(actual) if actual else 0
        if have <= 0:
            return Status.UNKNOWN
        if have >= want:
            return Status.PASS
        return Status.WARN if is_recommended else Status.FAIL
    except _PARSE_ERRORS:
        return Status.UNKNOWN


def _parse_want(value: str) -> Any:
    text = (value or '').strip()
    if text.startswith('['):
        try:
            return json.loads(text)
        except ValueError:
            return text
    return text


def _actual_for(req: Requirement, machine: MachineProfile) -> Tuple[Any, str]:
    """Return (comparable value, human-readable actual)."""
    if req.dimension == 'runtime':
        if req.key == 'python':
            version = machine.python_version
            return version, version or '未采集'
        found = machine.tools.get(req.key)
        if found:
            return found, found
        # A command that exists but was not executed is treated as unavailable.
        # The reason stays in `machines[].unverified`; it must not turn an
        # ordinary "not installed" row into a different status.
        return '未安装', '未安装'
    if req.dimension == 'os':
        system = str(machine.os.get('system') or machine.os.get('productname') or '')
        name = OS_NAMES.get(system.lower(), system.lower())
        return name, name or '未采集'
    if req.dimension == 'cpu':
        arch = str(machine.cpu.get('arch') or machine.os.get('machine') or '')
        name = ARCH_NAMES.get(arch.lower(), arch.lower())
        if req.key == 'node.arch':
            return name, name or '未采集'
        cores = machine.cpu.get('cores', 0)
        threads = machine.cpu.get('threads') or cores
        text = f'{cores}核 / {threads}线程' if cores else '未采集'
        return cores, text
    if req.dimension == 'memory':
        gb = machine.memory.get('available_gb') or machine.memory.get('total_gb') or 0
        return gb, f'{gb} GB（可用）' if gb else '未采集'
    if req.dimension == 'disk':
        gb = machine.disk.get('free_gb') or 0
        return gb, f'{gb} GB 可用' if gb else '未采集'
    if req.dimension == 'gpu':
        mb = max((g.get('memory_total_mb') or 0 for g in machine.gpu), default=0)
        return mb, f'{mb} MB' if mb else '未检测到独立 GPU'
    if req.dimension == 'system_lib':
        found = machine.system_libs.get(req.key)
        if found:
            return found, found
        return '未安装', '未安装'
    if req.dimension == 'package':
        return None, '待安装'
    return None, '未采集'


def _missing_data(req: Requirement, machine: MachineProfile,
                  actual: Optional[str] = None) -> List[str]:
    hints = {
        ('runtime', 'python'): '本机 Python 版本',
        ('memory', ''): '本机可用内存',
        ('disk', ''): '目标磁盘可用空间',
        ('gpu', ''): 'GPU 型号与显存',
        ('os', ''): '本机操作系统名称',
        ('cpu', 'node.arch'): '本机 CPU 架构',
    }
    result = []
    hint = hints.get((req.dimension, req.key)) or hints.get((req.dimension, ''))
    # Naming a value as "missing" after reading it is worse than saying nothing:
    # when the machine answered, the reason has to be the declaration itself.
    if hint and actual in (None, '', '未安装', '未采集', '未执行探测'):
        result.append(hint)
    if req.key in machine.unverified:
        result.append(machine.unverified[req.key])
    if req.preset_status is Status.UNKNOWN and req.preset_actual:
        result.append(req.preset_actual)
    return result or ['缺少判定所需的本机数据']


def compare(req: Requirement, machine: MachineProfile) -> ComparisonItem:
    """Compare one declared requirement against a machine profile.

    Packages and info-only rows never produce a hard failure here; the install
    planner handles them separately.
    """
    if req.hardness == 'info':
        return ComparisonItem(
            requirement=req, actual='仅提示', minimum_result=Status.NOT_APPLICABLE,
            recommended_result=Status.NOT_APPLICABLE, status=Status.NOT_APPLICABLE,
            difference='证据等级或来源为提示性，不参与判定',
            reason='依据有限，仅作提示', missing_data=[], hard_gap=False,
        )

    if req.preset_status is not None:
        status = req.preset_status
        actual = req.preset_actual or '无法确认'
        return ComparisonItem(
            requirement=req, actual=actual, minimum_result=status,
            recommended_result=status, status=status,
            difference=f'声明 {req.minimum or "未指定"}；{actual}',
            reason=actual,
            missing_data=(_missing_data(req, machine, actual)
                          if status is Status.UNKNOWN else []),
            hard_gap=status is Status.FAIL and req.hardness == 'hard' and req.scope == 'run',
        )

    if req.dimension == 'package':
        return ComparisonItem(
            requirement=req, actual='待安装', minimum_result=Status.NOT_APPLICABLE,
            recommended_result=Status.NOT_APPLICABLE, status=Status.NOT_APPLICABLE,
            difference=f'声明依赖 {req.minimum or "未指定版本"}',
            reason='第三方包统一列入待安装清单，不参与整体结论',
            missing_data=[], hard_gap=False,
        )

    actual, actual_text = _actual_for(req, machine)
    minimum_result = Status.UNKNOWN
    recommended_result = Status.PASS if not req.recommended else Status.UNKNOWN
    range_notes: List[str] = []

    if req.dimension in ('runtime', 'system_lib'):
        if not req.minimum and actual not in (None, '', '未安装', '未采集', '未执行探测'):
            minimum_result = Status.PASS
        elif req.value_type is ValueType.PYTHON_VERSION or req.key == 'python':
            minimum_result = _compare_python_version(req.minimum or '', actual_text,
                                                     notes=range_notes)
            if req.recommended:
                recommended_result = _compare_python_version(req.recommended, actual_text, True,
                                                             notes=range_notes)
        else:
            minimum_result = _compare_semver(req.minimum or '', actual_text, notes=range_notes)
            if req.recommended:
                recommended_result = _compare_semver(req.recommended, actual_text, True,
                                                     notes=range_notes)
    elif req.dimension in ('os', 'cpu'):
        if req.key == 'node.arch' or req.key == 'node.os':
            try:
                matched = _platform_matches(actual_text, _parse_want(req.minimum or ''))
                minimum_result = Status.PASS if matched else Status.FAIL
            except ValueError:
                minimum_result = Status.UNKNOWN
        else:
            minimum_result = _compare_number(req.minimum or '0', actual)
            if req.recommended:
                recommended_result = _compare_number(req.recommended, actual, True)
    elif req.dimension in ('memory', 'disk', 'gpu'):
        minimum_result = _compare_number(req.minimum or '0', actual)
        if req.recommended:
            recommended_result = _compare_number(req.recommended, actual, True)
    elif req.value_type is ValueType.NUMBER:
        minimum_result = _compare_number(req.minimum or '0', actual)
    elif req.value_type is ValueType.SEMVER:
        minimum_result = _compare_semver(req.minimum or '', actual_text)

    if minimum_result is Status.FAIL:
        status = Status.FAIL
    elif recommended_result is Status.WARN:
        status = Status.WARN
    elif minimum_result is Status.UNKNOWN or recommended_result is Status.UNKNOWN:
        status = Status.UNKNOWN
    else:
        status = Status.PASS

    if status is Status.FAIL and req.hardness != 'hard':
        status = Status.WARN
        minimum_result = Status.WARN
    if status is Status.FAIL and req.evidence.grade == 'D':
        status = Status.UNKNOWN
        minimum_result = Status.UNKNOWN

    missing = (_missing_data(req, machine, actual_text)
               if status is Status.UNKNOWN else [])
    if status is Status.UNKNOWN and range_notes:
        # The machine data is present; the limiter is the range syntax itself.
        missing = range_notes[:1]
    if (req.evidence.source == 'manifest' and req.hardness == RECOMMENDED
            and not (req.minimum or '').strip()):
        # The manifest names the toolchain but no version: presence is the only
        # question the data can answer, and saying so beats a stray "无法判断".
        if status is Status.PASS:
            return ComparisonItem(
                requirement=req, actual=actual_text,
                minimum_result=minimum_result, recommended_result=recommended_result,
                status=Status.PASS,
                difference=f'要求 未声明；本机 {actual_text}',
                reason=f'清单未声明最低版本；本机已安装 {actual_text}',
                missing_data=[], hard_gap=False,
            )
        elif status is Status.WARN:
            reason = '清单未声明最低版本；本机未检测到该工具链'
            return ComparisonItem(
                requirement=req, actual=actual_text,
                minimum_result=Status.WARN, recommended_result=Status.WARN,
                status=Status.WARN,
                difference=f'要求 未声明；本机 {actual_text}', reason=reason,
                missing_data=[], hard_gap=False,
            )
    if status is Status.WARN and actual_text == '未安装':
        reason = ('清单建议该工具链；本机未检测到（不影响判定）'
                  if req.hardness != 'hard' else '未检测到该工具链')
        return ComparisonItem(
            requirement=req, actual=actual_text,
            minimum_result=minimum_result, recommended_result=recommended_result,
            status=status,
            difference=f'要求 {req.minimum or "未声明"}；本机 未安装',
            reason=reason, missing_data=[], hard_gap=False,
        )
    reason = {
        Status.PASS: '最低要求满足',
        Status.WARN: '最低满足但推荐未达，或该要求仅为建议',
        Status.FAIL: (f'缺少工具链 {req.key}：本机未安装' if actual_text == '未安装'
                     else f'版本不满足：要求 {req.minimum or "未声明"}，本机 {actual_text}'),
        Status.UNKNOWN: '无法确认：' + (missing[0] if missing else '数据不足'),
        Status.NOT_APPLICABLE: '不适用',
    }[status]
    return ComparisonItem(
        requirement=req,
        actual=actual_text,
        minimum_result=minimum_result,
        recommended_result=recommended_result,
        status=status,
        difference=f'要求 {req.minimum or "未指定"}；本机 {actual_text}',
        reason=reason,
        missing_data=missing,
        hard_gap=status is Status.FAIL and req.hardness == 'hard' and req.scope == 'run',
    )
