# -*- coding: utf-8 -*-
"""RepoCheck - Compare GitHub project requirements with local environment."""

import sys

# The zipapp is launched through `env python3`, which on some hosts is older than
# the interpreter this project needs. Explain that instead of failing inside a
# `tomllib` import with a traceback the user cannot act on.
if sys.version_info < (3, 11):
    sys.stderr.write(
        f'repocheck 需要 Python 3.11 或更高版本，当前为 {sys.version.split()[0]}。\n'
        '请改用 python3.11+ 运行，或安装后重新执行。\n')
    raise SystemExit(2)

import argparse
from dataclasses import dataclass
from pathlib import Path
import re
import unicodedata
import json
import csv
import io
import os
from typing import TYPE_CHECKING

from .engine import build_assessment_report
from .machine import collect_local_machine, profile_to_environment
from .network import fetch_external_workflows, fetch_repo
from .contracts import AssessmentReport, Status, RepoSnapshot, RepositoryInfo
from .redact import redact_tree

if TYPE_CHECKING:
    from .contracts import LocalEnvironment

from . import BUILT_AT, COMMIT, DIRTY, __version__, version_text


def repo_name(value):
    match = re.fullmatch(r'(?:https://github\.com/)?([A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)/([\w.-]+)/?', value, flags=re.ASCII)
    if match:
        owner, name = match.groups()
        name = name.removesuffix('.git')
        if name and name not in ('.', '..') and len(owner) <= 39 and len(name) <= 100:
            return f'{owner}/{name}'
    raise argparse.ArgumentTypeError('请输入 owner/repo 或 https://github.com/owner/repo，不带凭证、参数或子路径。')


def text(value):
    # Report data includes untrusted manifest and repository text, even in a terminal.
    return ''.join(c if not unicodedata.category(c).startswith('C') else ' ' for c in str(value))


@dataclass
class Section:
    title: str
    labels: tuple
    rows: list


# ANSI color codes
RESET = '\033[0m'
BOLD = '\033[1m'
DIM = '\033[2m'
RED = '\033[91m'
GREEN = '\033[92m'
YELLOW = '\033[93m'
BLUE = '\033[94m'
CYAN = '\033[96m'
WHITE = '\033[97m'

# Status colors
STATUS_COLOR = {
    '已满足': GREEN,
    '不满足': RED,
    '无法判断': YELLOW,
}

STATUS_ICON = {
    '已满足': '✓',
    '不满足': '✗',
    '无法判断': '?',
}


def _use_color() -> bool:
    """Colour only when a real terminal is attached.

    The desktop app captures stdout into a file, so unchecked codes would be
    rendered literally (ESC[1m…) instead of styling anything.
    """
    if os.environ.get('NO_COLOR') is not None:
        return False
    if os.environ.get('FORCE_COLOR') is not None:
        return True
    try:
        return sys.stdout.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def _colorize(text, color):
    if not _use_color():
        return str(text)
    return f'{color}{text}\033[0m'


def _truncate(text, width):
    if len(text) <= width:
        return text
    return text[:width - 1] + '…'


def _calc_col_widths(rows, labels, min_width=12, max_width=50):
    if not rows:
        return [min(len(label), max_width) for label in labels]
    col_count = len(labels)
    widths = [len(label) for label in labels]
    for row in rows:
        for i, cell in enumerate(row):
            if i < col_count:
                widths[i] = max(widths[i], min(len(str(cell)), max_width))
    return widths


def _format_row(row, widths, colors=None):
    parts = []
    for i, (cell, width) in enumerate(zip(row, widths)):
        cell_str = str(cell)
        if colors and i < len(colors) and colors[i]:
            cell_str = _colorize(cell_str, colors[i])
        parts.append(cell_str.ljust(width))
    return ' │ '.join(parts)


def _separator_line(widths):
    return '─┼─'.join('─' * w for w in widths)


def terminal(sections):
    color = _use_color()

    def paint(value, code):
        return f'{code}{value}\033[0m' if color else str(value)

    title = 'RepoCheck · 本机兼容性报告'
    if color:
        header = [f'\033[1m\033[96m╔{"═" * 40}╗\033[0m',
                  f'\033[1m\033[96m║\033[0m \033[1m\033[97m{title}\033[0m \033[1m\033[96m║\033[0m',
                  f'\033[1m\033[96m╚{"═" * 40}╝\033[0m']
    else:
        header = [title, '=' * 46]
    lines = [*header, '']

    for s in sections:
        # Section header
        lines.append(paint(f'▶ {s.title}', '\033[1m\033[94m'))

        if not s.rows:
            lines.append(paint('  暂无数据', '\033[2m'))
            lines.append('')
            continue

        # Calculate column widths
        labels = list(s.labels)
        rows = [list(map(text, row)) for row in s.rows]
        widths = _calc_col_widths(rows, list(s.labels))

        # Header row
        header_cells = []
        for i, (label, width) in enumerate(zip(labels, widths)):
            label_str = str(label).ljust(width)
            header_cells.append(paint(label_str, '\033[1m\033[96m'))
        lines.append(' │ '.join(header_cells))

        # Separator
        lines.append(paint('─┼─'.join('─' * w for w in widths), '\033[2m'))

        # Data rows with status coloring
        status_colors = {'已满足': '\033[92m', '不满足': '\033[91m', '无法判断': '\033[93m'}
        status_icons = {'已满足': '✓ ', '不满足': '✗ ', '无法判断': '? '}
        for row in rows:
            cells = [str(c) for c in row]
            padded = [cell.ljust(width) for cell, width in zip(cells, widths)]
            if len(cells) > 3 and cells[3] in status_icons:
                padded[3] = status_icons[cells[3]] + padded[3].lstrip()
            if color:
                for i in range(len(padded)):
                    if i == 3 and cells[3] in status_colors:
                        padded[i] = paint(padded[i], status_colors[cells[3]])
                    elif i == 0:
                        padded[i] = paint(padded[i], '\033[2m')
            lines.append(' │ '.join(padded))

        lines.append('')

    # Legend with colors
    lines.append('')
    lines.append(paint('图例：', '\033[1m\033[97m'))
    lines.append('  ✓ 已满足 ＝ 本机观测值符合声明')
    lines.append('  ✗ 不满足 ＝ 必需工具/包/版本与声明冲突')
    lines.append('  ? 无法判断 ＝ 缺少数据/动态声明/无法可靠比较')
    lines.append('  依据末尾的「安装建议：...」可直接复制执行')

    return '\n'.join(lines)


# ===== Unified Export Functions (Phase 0) =====

def load_template() -> str:
    """Load the report template from the installed package.

    Handles three layouts: a plain source tree / wheel directory, a zipimport
    archive (the ``~/.local/bin/repocheck`` zipapp, where package resources are
    bytes inside a zip), and any older importlib.resources arrangement.
    """
    import importlib

    # 1) Plain filesystem package (source checkout, installed wheel).
    module = importlib.import_module('repocheck.templates')
    module_file = getattr(module, '__file__', None)
    if module_file:
        from pathlib import Path
        candidate = Path(module_file).parent / 'report.html'
        if candidate.is_file():
            return candidate.read_text(encoding='utf-8')

    # 2) Zip archive / loader that exposes a resource reader.
    reader = getattr(getattr(module, '__loader__', None), 'get_resource_reader', None)
    if reader:
        try:
            data = reader(module.__name__).open_resource('report.html').read()
            if isinstance(data, bytes):
                return data.decode('utf-8')
            return str(data)
        except (FileNotFoundError, AttributeError, OSError):
            pass

    # 3) importlib.resources for layouts that provide a traversable file.
    try:
        from importlib.resources import files
        resource = files('repocheck.templates').joinpath('report.html')
        if resource.is_file():
            return resource.read_text(encoding='utf-8')
    except (ImportError, TypeError, AttributeError, OSError):
        pass

    raise RuntimeError('找不到报告模板 repocheck/templates/report.html')


def report_to_dict(report: 'AssessmentReport') -> dict:
    """Convert AssessmentReport to a JSON-serializable dict (schema 2.0, 1.0 keys kept)."""
    return {
        'schema_version': report.schema_version,
        # Which build produced this report. Additive in schema 2.0: consumers
        # that ignore it are unaffected; board runs use it as a staleness gate.
        'generator': {
            'version': __version__,
            'commit': COMMIT,
            'dirty': DIRTY,
            'built_at': BUILT_AT,
        },
        'repository': {
            'name': report.repository.name,
            'ref': report.repository.ref,
            'sha': report.repository.sha,
            'source': report.repository.source,
            'completeness': report.repository.completeness
        } if report.repository else None,
        'local_environment': {
            'cpu': report.local_environment.cpu,
            'memory': report.local_environment.memory,
            'disk': report.local_environment.disk,
            'gpu': report.local_environment.gpu,
            'os': report.local_environment.os,
            'tools': report.local_environment.tools,
            'python_packages': report.local_environment.python_packages,
            'collected_at': report.local_environment.collected_at
        } if report.local_environment else None,
        'requirements': [
            {
                'id': r.id, 'category': r.category, 'key': r.key,
                'minimum': r.minimum, 'recommended': r.recommended,
                'value_type': r.value_type.value, 'unit': r.unit,
                'origin': r.origin.value, 'source': r.source,
                # schema 2.0
                'dimension': r.dimension, 'hardness': r.hardness, 'scope': r.scope,
                'confidence': r.confidence, 'evidence_text': r.evidence.text,
                'evidence': _evidence_to_dict(r.evidence), 'ecosystem': r.ecosystem,
            } for r in report.requirements
        ],
        'comparisons': [
            {
                'requirement_id': c.requirement.id,
                'requirement_category': c.requirement.category,
                'requirement_key': c.requirement.key,
                'minimum': c.requirement.minimum,
                'recommended': c.requirement.recommended,
                'actual': c.actual,
                'minimum_result': c.minimum_result.value,
                'recommended_result': c.recommended_result.value,
                'status': c.status.value,
                'difference': c.difference,
                'reason': c.reason,
                # schema 2.0
                'dimension': c.requirement.dimension, 'hardness': c.requirement.hardness,
                'scope': c.requirement.scope, 'evidence_text': c.requirement.evidence.text,
                'missing_data': list(c.missing_data), 'hard_gap': c.hard_gap,
            } for c in report.comparisons
        ],
        'summary': {
            'pass_count': report.summary.pass_count,
            'warn_count': report.summary.warn_count,
            'fail_count': report.summary.fail_count,
            'unknown_count': report.summary.unknown_count,
            'not_applicable_count': report.summary.not_applicable_count,
            'overall_status': report.summary.overall_status.value,
            'total_declared': report.summary.total_declared,
            'to_install_count': report.summary.to_install_count,
            'hard_gaps': report.summary.hard_gaps,
            'confidence': report.summary.confidence,
            'fail_missing': report.summary.fail_missing,
            'fail_outdated': report.summary.fail_outdated,
        } if report.summary else None,
        'diagnostics': {
            'network_errors': report.diagnostics.network_errors,
            'collection_warnings': report.diagnostics.collection_warnings,
            'parsing_errors': report.diagnostics.parsing_errors,
            'degraded': report.diagnostics.degraded,
            'external_refs': list(report.diagnostics.external_refs),
            'unread': list(report.diagnostics.unread),
        } if report.diagnostics else None,
        'network': report.network,
        'languages': report.languages,
        'migration': report.migration,
        'empty_reason': report.empty_reason,
        # schema 2.0
        'overall_label': report.overall_label,
        'machines': [machine_to_dict(m) for m in report.machines],
        'to_install': [dict(item) for item in report.to_install],
        'project_kind': report.project_kind,
    }


def _evidence_to_dict(evidence) -> dict:
    return {'source': evidence.source, 'grade': evidence.grade, 'path': evidence.path,
            'line': evidence.line, 'quote': evidence.quote}


def machine_to_dict(machine) -> dict:
    from dataclasses import asdict
    return asdict(machine)


def render_report(report: 'AssessmentReport', format: str) -> str:
    """Unified render entry point: format in ('html', 'json', 'csv', 'diff')."""
    if format == 'json':
        return json.dumps(report_to_dict(report), ensure_ascii=False, indent=2)
    elif format == 'html':
        return html_report_from_assessment(report)
    elif format == 'csv':
        return csv_report_from_assessment(report)
    elif format == 'diff':
        return diff_report_from_assessment(report)
    else:
        raise ValueError(f'Unknown format: {format}')


def fill_template(template: str, values: dict) -> str:
    """Replace all placeholders in one pass so replacements are never rescanned."""
    if not values:
        return template
    normalized = {key if key.startswith('{') else '{' + key + '}': value
                  for key, value in values.items()}
    pattern = re.compile('|'.join(re.escape(key) for key in sorted(normalized, key=len, reverse=True)))
    return pattern.sub(lambda match: normalized[match.group(0)], template)


def _json_for_script(value) -> str:
    """Serialize a value for safe embedding inside a <script> block."""
    payload = json.dumps(value, ensure_ascii=False)
    return (payload.replace('</script>', '<\\/script>')
                   .replace('<', '\\u003c')
                   .replace('>', '\\u003e'))


def html_report_from_assessment(report: 'AssessmentReport') -> str:
    """Generate HTML from AssessmentReport without rewriting inserted data."""
    template = load_template()
    local_env = report.local_environment
    values = {
        '{ASSESSMENT_JSON}': _json_for_script(report_to_dict(report)),
        '{SECTIONS_JSON}': _json_for_script(_build_sections_from_report(report)),
        '{LOCAL_ENV_JSON}': _json_for_script({
            'cpu': local_env.cpu,
            'memory': local_env.memory,
            'disk': local_env.disk,
            'gpu': local_env.gpu,
            'os': local_env.os,
            'tools': local_env.tools,
            'python_packages': local_env.python_packages,
            'collected_at': local_env.collected_at
        } if local_env else {}),
        '{DIFF_TEXT_JSON}': _json_for_script(diff_report_from_assessment(report)),
        '{BLOCKS}': '',
        '{VERSION}': __version__,
    }
    return fill_template(template, values)


def _build_sections_from_report(report: 'AssessmentReport') -> list:
    """Build legacy sections format from AssessmentReport for compat (returns list of dicts)."""
    sections_objs = assessment_report_to_sections(report)
    # Section is a dataclass, convert to dict manually
    return [{'title': s.title, 'labels': list(s.labels), 'rows': s.rows} for s in sections_objs]


def assessment_report_to_sections(report: 'AssessmentReport'):
    """Convert AssessmentReport to legacy Section objects for terminal output."""
    from dataclasses import dataclass

    @dataclass
    class Section:
        title: str
        labels: tuple
        rows: list

    status_text = {Status.PASS: '已满足', Status.WARN: '推荐未达',
                   Status.FAIL: '不满足', Status.UNKNOWN: '无法判断',
                   Status.NOT_APPLICABLE: '不适用'}

    sections = []

    # First screen: one sentence and the four counts that matter.
    if report.summary:
        machine_label = report.machines[0].label if report.machines else '本机探测'
        conclusion_rows = [
            ('总体结论', report.overall_label or status_text.get(
                report.summary.overall_status, '无法判断')),
            ('目标电脑', machine_label),
            ('硬性缺口', str(report.summary.hard_gaps)),
            ('待安装项', str(report.summary.to_install_count)),
            ('未知项', str(report.summary.unknown_count)),
            ('总检查项', str(report.summary.total_declared)),
            ('已满足', str(report.summary.pass_count)),
            ('推荐未达', str(report.summary.warn_count)),
            ('不适用', str(report.summary.not_applicable_count)),
        ]
        sections.append(Section('结论', ('项目', '数值'), conclusion_rows))

    # Network evidence: a connectivity claim needs the actual probes, not a vibe.
    if report.network:
        sections.append(Section('本次网络实测', ('目标', '时间', '耗时', 'HTTP', '结果', '说明'),
                                [(n.get('target', ''), n.get('at', ''), f"{n.get('ms', 0)} ms",
                                  str(n.get('status') or '—'), n.get('outcome', ''),
                                  n.get('detail', '')) for n in report.network]))

    if report.languages:
        total = sum(report.languages.values())
        sections.append(Section('语言分布 · 按文件扩展名估算', ('语言', '字节数', '占比'),
                                [(name, str(count), f'{count/total:.1%}' if total else '—')
                                 for name, count in sorted(report.languages.items(),
                                                           key=lambda kv: -kv[1])]))

    # A report with nothing to compare must say so; an empty table reads as pass.
    if not report.comparisons:
        sections.append(Section('逐项对照', ('说明',),
                                [(report.empty_reason or '未取得可对照的要求；这不是通过。',)]))

    # Comparison sections grouped by category
    by_category: dict = {}
    for c in report.comparisons:
        by_category.setdefault(c.requirement.category, []).append(c)

    for cat, items in sorted(by_category.items()):
        rows = []
        for c in items:
            reason = c.reason
            if c.status is Status.UNKNOWN and c.missing_data:
                reason += '；缺少：' + '、'.join(c.missing_data)
            rows.append((
                c.requirement.key,
                c.requirement.minimum or '—',
                c.actual,
                status_text.get(c.status, '无法判断'),
                '必需' if c.requirement.origin.value == 'declared' else '补充',
                reason,
                c.requirement.evidence.text,
            ))
        if rows:
            sections.append(Section(
                f'逐项对照 · {cat}',
                ('要求', '声明值', '本机值', '判定', '类别', '依据', '证据'), rows))

    if report.to_install:
        sections.append(Section('待安装 · 不影响整体结论', ('生态', '包名', '声明版本', '安装命令', '证据'),
                                [(item.get('ecosystem', ''), item.get('name', ''),
                                  item.get('spec', '') or '—', item.get('command', ''),
                                  item.get('evidence', '')) for item in report.to_install]))
    build_reqs = [r for r in report.requirements
                  if r.scope == 'build' and r.hardness != 'info']
    if build_reqs:
        by_key = {c.requirement.id: c for c in report.comparisons}
        build_rows: list = []
        for req in build_reqs:
            item = by_key.get(req.id)
            build_rows.append((req.key, req.minimum or '—', item.actual if item else '未对照',
                               status_text.get(item.status, '无法判断') if item else '无法判断',
                               req.evidence.text))
        sections.append(Section('构建要求（使用预编译包时可忽略）',
                                ('工具', '声明值', '本机值', '判定', '证据'), build_rows))

    if report.migration:
        sections.append(Section('迁移预评估 · 未运行目标项目', ('建议与依据',),
                                [(line,) for line in report.migration]))

    # Network evidence and collection warnings must stay visible in the primary
    # output; otherwise a 403/timeout is indistinguishable from "nothing found".
    if report.diagnostics:
        notes = [*report.diagnostics.network_errors,
                 *report.diagnostics.collection_warnings,
                 *report.diagnostics.parsing_errors,
                 *(_external_ref_note(ref) for ref in report.diagnostics.external_refs)]
        if notes:
            sections.append(Section('采集说明', ('说明',), [(n,) for n in notes]))

    return sections


def _external_ref_note(ref: dict) -> str:
    """One unresolved external reusable-workflow reference as a readable note."""
    url = ref.get('url') or ''
    target = f' {url}' if url else ''
    return f'{ref.get("path", "")} 引用外部复用工作流{target}：{ref.get("reason", "")}'


def _csv_cell(value):
    """Neutralise spreadsheet formula injection from untrusted manifest text."""
    s = text(value)
    return "'" + s if s[:1] in ('=', '+', '-', '@', '\t', '\r') else s


def csv_report_from_assessment(report: 'AssessmentReport') -> str:
    """Generate CSV string from AssessmentReport - 1 row per comparison for consistency."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Section', 'Requirement', 'Minimum', 'Recommended', 'Actual', 'Status', 'Difference', 'Reason'])

    # Comparisons - 1 row per comparison
    for c in report.comparisons:
        section_title = f'逐项对照 · {c.requirement.category}'
        writer.writerow([
            section_title,
            _csv_cell(c.requirement.key),
            _csv_cell(c.requirement.minimum or '—'),
            _csv_cell(c.requirement.recommended or '—'),
            _csv_cell(c.actual),
            c.status.value,
            _csv_cell(c.difference),
            _csv_cell(c.reason)
        ])

    # Local environment summary (single row)
    if report.local_environment:
        writer.writerow([])
        writer.writerow(['本机环境', '', '', '', '', '', '', ''])
        le = report.local_environment
        if le.cpu:
            writer.writerow(['本机环境', 'CPU', '', '', f"{le.cpu.get('cores', 0)}核/{le.cpu.get('threads', 0)}线程", '', '', ''])
        if le.memory:
            writer.writerow(['本机环境', '内存', '', '', f"{le.memory.get('total_gb', 0)}GB", '', '', ''])
        if le.disk:
            writer.writerow(['本机环境', '磁盘', '', '', f"{le.disk.get('free_gb', 0)}GB可用", '', '', ''])
        if le.os:
            writer.writerow(['本机环境', '操作系统', '', '', f"{le.os.get('system', '')} {le.os.get('release', '')}", '', '', ''])
        if le.tools:
            for tool, ver in le.tools.items():
                writer.writerow(['本机环境', f'工具:{tool}', '', '', ver, '', '', ''])

    return output.getvalue()


def diff_report_from_assessment(report: 'AssessmentReport') -> str:
    """Render the text diff report straight from the unified AssessmentReport.

    Every count and verdict comes from `report.summary` / `report.comparisons`;
    nothing is recomputed here, so the five statuses survive intact.
    """
    icons = {Status.PASS: '✓', Status.WARN: '!', Status.FAIL: '✗',
             Status.UNKNOWN: '?', Status.NOT_APPLICABLE: '—'}
    labels = {Status.PASS: '已满足', Status.WARN: '推荐未达', Status.FAIL: '不满足',
              Status.UNKNOWN: '无法判断', Status.NOT_APPLICABLE: '不适用'}

    s = report.summary
    lines = ['=' * 60, 'RepoCheck 差异报告', '=' * 60]
    if s:
        lines.append(f'\n总体结论: {labels.get(s.overall_status, "无法判断")}')
        lines.append(f'总计检查项: {s.total_declared}')
        lines.append(f'  ✓ 满足: {s.pass_count}')
        lines.append(f'  ! 推荐未达: {s.warn_count}')
        lines.append(f'  ✗ 不满足: {s.fail_count}')
        lines.append(f'  ? 无法判断: {s.unknown_count}')
        lines.append(f'  — 不适用: {s.not_applicable_count}')
        if s.fail_count:
            lines.append(f'  — 不满足拆分: 缺工具链 {s.fail_missing} / 版本不满足 {s.fail_outdated}')
        if getattr(s, 'confidence', 'full') != 'full' and report.diagnostics:
            lines.append(f'  — 数据完整性: 部分（{len(report.diagnostics.unread)} 处来源未读取）')
            for entry in report.diagnostics.unread[:5]:
                lines.append(f'      · {entry.get("source")}: {entry.get("detail")}')

    if report.repository:
        lines.extend(['', '-' * 60, '仓库', '-' * 60,
                      f'  名称: {report.repository.name}',
                      f'  提交: {report.repository.sha or "未获取"}',
                      f'  来源: {report.repository.source}'
                      f'{"（数据不完整）" if not report.repository.completeness else ""}'])

    by_category: dict = {}
    for c in report.comparisons:
        by_category.setdefault(c.requirement.category, []).append(c)

    titles = {'hardware': '硬件要求', 'runtime': '运行时要求',
              'tool': '工具链要求', 'package': '依赖包要求'}
    for category in sorted(by_category):
        lines.extend(['', '-' * 60, titles.get(category, category), '-' * 60])
        for c in by_category[category]:
            req = c.requirement
            icon = icons.get(c.status, '?')
            label = labels.get(c.status, '无法判断')
            declared = f'最低 {req.minimum}' if req.minimum else '未声明最低要求'
            if req.recommended:
                declared += f'，推荐 {req.recommended}'
            lines.append(f'{icon} {req.key}: {declared} → 实际 {c.actual or "未采集"} [{label}]')
            if c.reason:
                lines.append(f'    依据: {c.reason}')
            if c.difference:
                lines.append(f'    差异: {c.difference}')

    if report.diagnostics:
        notes = [*report.diagnostics.network_errors, *report.diagnostics.collection_warnings,
                 *report.diagnostics.parsing_errors]
        if notes:
            lines.extend(['', '-' * 60, '诊断', '-' * 60])
            lines.extend(f'  · {n}' for n in notes)

    lines.append('\n' + '=' * 60)
    return '\n'.join(lines)


def export_json_report(report: 'AssessmentReport', output_path):
    """Export AssessmentReport as JSON file."""
    path = Path(output_path) if isinstance(output_path, str) else output_path
    path.write_text(render_report(report, 'json'), encoding='utf-8')


def export_csv_report(report: 'AssessmentReport', output_path):
    """Export AssessmentReport as CSV file."""
    path = Path(output_path) if isinstance(output_path, str) else output_path
    path.write_text(render_report(report, 'csv'), encoding='utf-8')


def export_diff_report(report: 'AssessmentReport', output_path):
    """Export AssessmentReport as diff text file."""
    path = Path(output_path) if isinstance(output_path, str) else output_path
    path.write_text(render_report(report, 'diff'), encoding='utf-8')


# ===== Public/Private Export Sanitization =====

PUBLIC_WHITELIST = {
    'local_environment': {
        'cpu': ['model', 'cores', 'threads', 'arch'],
        'memory': ['total_gb', 'available_gb', 'used_gb'],
        'disk': ['total_gb', 'free_gb', 'used_gb'],  # Remove 'path'
        'gpu': ['vendor', 'model', 'memory_total_mb', 'memory_free_mb', 'driver_version'],
        'os': ['system', 'release', 'version', 'machine', 'processor', 'python_version',
               'python_implementation', 'python_compiler', 'distro', 'distro_version', 'distro_id'],
        'tools': None,  # Keep all tools
        'python_packages': None,  # Filter private packages separately
        'collected_at': True
    }
}

PRIVATE_PACKAGE_PATTERNS = [
    r'^_',           # Starts with underscore
    r'private',      # Contains 'private'
    r'internal',    # Contains 'internal'
    r'corp',         # Contains 'corp'
    r'company',      # Contains 'company'
]


def to_public(report: 'AssessmentReport') -> 'AssessmentReport':
    """Return sanitized AssessmentReport for public sharing."""
    import copy
    public = copy.deepcopy(report)

    le = public.local_environment
    if le is None:
        return public
    whitelist = PUBLIC_WHITELIST['local_environment']

    def _allowed(section: str) -> list:
        value = whitelist.get(section)
        return value if isinstance(value, list) else []

    # CPU - keep only whitelisted fields
    le.cpu = {k: v for k, v in le.cpu.items() if k in _allowed('cpu')}

    # Memory
    le.memory = {k: v for k, v in le.memory.items() if k in _allowed('memory')}

    # Disk - remove path
    le.disk = {k: v for k, v in le.disk.items() if k in _allowed('disk')}

    # GPU
    le.gpu = [{k: v for k, v in gpu.items() if k in _allowed('gpu')} for gpu in le.gpu]

    # OS - remove username and other sensitive fields
    le.os = {k: v for k, v in le.os.items() if k in _allowed('os')}

    # Tools - keep all (versions are not sensitive)
    # No filtering needed

    # Python packages - filter private package names
    if le.python_packages:
        filtered = {}
        for name, version in le.python_packages.items():
            if not any(re.search(p, name, re.IGNORECASE) for p in PRIVATE_PACKAGE_PATTERNS):
                filtered[name] = version
        le.python_packages = filtered

    # Local paths may still appear in notes, evidence, and error messages
    # (parser exceptions, cache OSErrors, machine probes). Strip the home
    # directory from every string in the report so a shared export never
    # leaks the username or machine layout.
    return redact_tree(public)


def collect_local_environment(disk_path=None) -> dict:
    """Compatibility wrapper: the local machine profile in the old flat dictionary shape."""
    return profile_to_environment(collect_local_machine(disk_path))


def _local_env_from_dict(local_env_dict) -> 'LocalEnvironment':
    from .contracts import LocalEnvironment
    return LocalEnvironment(
        cpu=local_env_dict.get('cpu', {}),
        memory=local_env_dict.get('memory', {}),
        disk=local_env_dict.get('disk', {}),
        gpu=local_env_dict.get('gpu', []),
        os=local_env_dict.get('os', {}),
        tools=local_env_dict.get('tools', {}),
        python_packages=local_env_dict.get('python_packages', {}),
        collected_at=local_env_dict.get('collected_at', '')
    )


def main(argv=None):
    parser = argparse.ArgumentParser(prog='repocheck', description='对照本机运行要求，实测 GitHub / 依赖源连通性，并评估迁移条件。')
    parser.add_argument('repo', nargs='?', type=repo_name, help='公开 GitHub 仓库链接或 owner/repo')
    parser.add_argument('--fixture', type=Path, help='离线模式：从本地目录读取仓库清单，不访问网络')
    parser.add_argument('--html', type=Path, help='另存为可离线打开的 HTML（路径不可已存在）')
    parser.add_argument('--json', action='store_true', help='输出机器可读的 JSON 报告到 stdout')
    parser.add_argument('--export-json', type=Path, help='导出完整报告为 JSON 文件')
    parser.add_argument('--export-csv', type=Path, help='导出报告为 CSV 文件')
    parser.add_argument('--export-diff', type=Path, help='导出差异报告为文本文件')
    parser.add_argument('--public', action='store_true', help='导出脱敏的公开版报告（移除用户名、路径、私有包名等）')
    parser.add_argument('--disk-path', type=Path, help='检查此路径所在卷的可用空间（默认：用户目录所在卷）')
    parser.add_argument('--fold-conflicts', type=int, default=4, metavar='N',
                        help='「已安装版本与声明冲突」达到 N 行时合并为一行（默认 4，0 = 不合并）')
    parser.add_argument('--merge-roots', action='store_true',
                        help='monorepo：把各子项目的同一工具合并为最严要求（默认分列判定）')
    parser.add_argument('--max-files', type=int, default=None, metavar='N',
                        help='源码包正文读取的文件数预算（默认 24）；预算外文件会在报告中逐项列出')
    parser.add_argument('--max-file-bytes', type=int, default=None, metavar='N',
                        help='源码包单个文件的最大读取字节数（默认 196608）')
    parser.add_argument('--no-cache', action='store_true',
                        help='禁用抓取缓存，强制重新访问 GitHub（默认缓存 24 小时，可用 REPOCHECK_CACHE_DIR 指定缓存目录）')
    parser.add_argument('--timeout', type=float, default=45.0, metavar='SECONDS',
                        help='整个采集流程的时间预算（秒，默认 45）')
    parser.add_argument('--strict', action='store_true', help='按结论返回退出码：0 已满足，1 不满足，3 无法判断（便于 CI 门禁）')
    parser.add_argument('--version', action='version', version=f'%(prog)s {version_text}')
    args = parser.parse_args(argv)

    if args.repo is None and args.fixture is None:
        parser.error('需要提供仓库名或 --fixture，除非使用 --version')
    if args.repo is not None and args.fixture is not None:
        parser.error('--fixture 与仓库名不能同时使用')
    if args.html and args.html.exists():
        parser.error('报告路径已存在。请改用新文件名，以保留之前的检测记录。')
    if args.timeout <= 0:
        parser.error('--timeout 必须为正数（秒）。')

    from .contracts import make_machine

    if args.fixture is not None:
        from .fixture import snapshot_from_fixture
        print(f'正在从本地 fixture 读取 {args.fixture} 的运行要求（不访问网络）……', file=sys.stderr, flush=True)
        try:
            snapshot = snapshot_from_fixture(args.fixture)
        except (OSError, ValueError) as exc:
            parser.error(f'无法读取 fixture：{exc}')
        machine = make_machine(**collect_local_environment(str(args.disk_path) if args.disk_path else None))
        external_workflows = None
    else:
        print(f'正在从本机检测 {args.repo} 的 GitHub 连接及运行要求……', file=sys.stderr, flush=True)
        data = fetch_repo(args.repo, max_files=args.max_files,
                          max_file_bytes=args.max_file_bytes, use_cache=not args.no_cache,
                          timeout=args.timeout)
        external_workflows = fetch_external_workflows(
            data.get('files', {}), data.setdefault('network', []),
            use_cache=not args.no_cache)
        machine = make_machine(**collect_local_environment(str(args.disk_path) if args.disk_path else None))
        snapshot = RepoSnapshot(
            repository=RepositoryInfo(name=data['repo'], ref=data.get('default_branch', 'main'),
                                     sha=data.get('sha'), source='github', completeness=data.get('complete', True)),
            files=data.get('files', {}),
            paths=data.get('paths', []),
            languages=data.get('languages', {}),
            network=data.get('network', []),
            notes=data.get('notes', []),
            complete=data.get('complete', True),
            truncated=data.get('truncated', []),
        )

    assessment_report = build_assessment_report(snapshot, machine,
                                                fold_conflicts=args.fold_conflicts,
                                                merge_roots=args.merge_roots,
                                                external_workflows=external_workflows)

    # Apply public sanitization if requested
    if args.public:
        assessment_report = to_public(assessment_report)

    if args.json:
        print(json.dumps(report_to_dict(assessment_report), ensure_ascii=False, indent=2))
    else:
        # Convert AssessmentReport to legacy sections format for terminal output
        terminal_sections = assessment_report_to_sections(assessment_report)
        print(terminal(terminal_sections))
        verdict = {Status.PASS: '已满足', Status.WARN: '推荐未达', Status.FAIL: '不满足',
                   Status.UNKNOWN: '无法判断', Status.NOT_APPLICABLE: '不适用'}.get(
                       assessment_report.summary.overall_status, '无法判断')
        # Stable one-line contract consumed by the macOS shell (desktop/main.swift).
        print(f'运行要求评估 | {verdict}')

    if args.html:
        try:
            with args.html.open('x', encoding='utf-8') as f:
                f.write(html_report_from_assessment(assessment_report))
        except OSError as exc:
            parser.error(f'未能保存 HTML：{exc}')
        print(f'\nHTML：{args.html.resolve()}', file=sys.stderr)

    # Exports never overwrite: a previous probe record is evidence, not scratch.
    for label, path in (('JSON', args.export_json), ('CSV', args.export_csv),
                        ('差异报告', args.export_diff)):
        if path is not None and path.exists():
            parser.error(f'{label} 导出路径已存在：{path}。请改用新文件名，以保留之前的检测记录。')

    # Export options (using unified AssessmentReport)
    if args.export_json:
        try:
            export_json_report(assessment_report, args.export_json)
            print(f'\nJSON 导出：{args.export_json.resolve()}', file=sys.stderr)
        except OSError as exc:
            parser.error(f'未能导出 JSON：{exc}')

    if args.export_csv:
        try:
            export_csv_report(assessment_report, args.export_csv)
            print(f'\nCSV 导出：{args.export_csv.resolve()}', file=sys.stderr)
        except OSError as exc:
            parser.error(f'未能导出 CSV：{exc}')

    if args.export_diff:
        try:
            export_diff_report(assessment_report, args.export_diff)
            print(f'\n差异报告：{args.export_diff.resolve()}', file=sys.stderr)
        except OSError as exc:
            parser.error(f'未能导出差异报告：{exc}')

    if args.strict:
        overall = assessment_report.summary.overall_status
        if overall == Status.FAIL:
            return 1
        if overall == Status.UNKNOWN:
            return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
