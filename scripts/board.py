"""Run the compatibility board with one freshly built artifact.

Usage:
    python3 scripts/board.py --root <fixtures-root> [--root ...]
                             [--live owner/repo,...] --out <dir> [--allow-dirty]

Every immediate subdirectory of a --root is one fixture project besides the
`--live` repository names. The zipapp is rebuilt first; every exported report
must carry the same build fingerprint as the zipapp, otherwise the run aborts
instead of mixing builds from different checkouts. index.html is rewritten with
the fingerprint in its footer. The script never publishes anything.
"""
import argparse
import html
import json
import re
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BUILD = REPO / 'scripts' / 'build.py'
FINGERPRINT = re.compile(
    r'^repocheck (\S+?)\+([0-9a-f]+)\.(\d{8}T\d{6}Z)(\.dirty)?$')


def run(cmd: list, **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, capture_output=True, text=True, **kwargs)


def build_and_fingerprint(out: Path) -> dict:
    dist = out / 'dist'
    done = run([sys.executable, str(BUILD), str(dist)])
    if done.returncode != 0:
        raise SystemExit(f'构建失败：\n{done.stdout}\n{done.stderr}')
    zipapp = dist / 'repocheck'
    shown = run([sys.executable, str(zipapp), '--version'])
    match = FINGERPRINT.match(shown.stdout.strip())
    if not match:
        raise SystemExit(
            f'构建产物没有指纹（{shown.stdout.strip()!r}）：请用 build.py 构建，'
            '而不是直接运行源码。')
    return {
        'version': match.group(1),
        'commit': match.group(2),
        'built_at': match.group(3),
        'dirty': bool(match.group(4)),
        'zipapp': zipapp,
    }


def collect(root: list, live: list, exclude: set) -> list:
    projects = []
    for base in root:
        for sub in sorted(Path(base).iterdir()):
            if sub.is_dir() and sub.name not in exclude:
                projects.append((sub.name, ['--fixture', str(sub)]))
    for name in live:
        if name.replace('/', '-') not in exclude:
            projects.append((name.replace('/', '-'), [name]))
    return projects


def export_one(zipapp: Path, name: str, args: list, out: Path) -> dict:
    html_path = out / 'reports' / f'{name}.html'
    json_path = out / 'reports' / f'{name}.json'
    for path in (html_path, json_path):
        if path.exists():
            raise SystemExit(f'输出已存在：{path}；请换一个新的 --out（不覆盖历史报告）。')
    done = run([sys.executable, str(zipapp), *args,
                '--html', str(html_path), '--export-json', str(json_path)],
               timeout=300)
    if not json_path.exists():
        return {'name': name, 'error': (done.stderr or done.stdout or '无输出')[-400:]}
    data = json.loads(json_path.read_text(encoding='utf-8'))
    return {'name': name, 'data': data}


def gate(results: list, fingerprint: dict) -> list:
    problems = []
    for result in results:
        if 'error' in result:
            problems.append(f"{result['name']}: {result['error']}")
            continue
        generator = result['data'].get('generator') or {}
        for key in ('commit', 'built_at'):
            if generator.get(key) != fingerprint[key]:
                problems.append(
                    f"{result['name']}: generator.{key}={generator.get(key)!r} "
                    f"≠ 构建 {fingerprint[key]!r}")
        if generator.get('version') != fingerprint['version']:
            problems.append(f"{result['name']}: generator.version 与构建不一致")
    return problems


def render_index(results: list, fingerprint: dict, out: Path) -> Path:
    rows = []
    for result in sorted(results, key=lambda r: r['name']):
        if 'error' in result:
            rows.append(f"<tr><td>{html.escape(result['name'])}</td>"
                        f"<td colspan=\"5\">采集失败</td></tr>")
            continue
        data = result['data']
        summary = data.get('summary') or {}
        overall = str(summary.get('overall_status', '')).split('.')[-1]
        rows.append(
            '<tr>'
            f'<td>{html.escape(result["name"])}</td>'
            f'<td class="s-{html.escape(overall)}">{html.escape(overall)}</td>'
            f'<td>{summary.get("fail_count", "")}</td>'
            f'<td>{summary.get("warn_count", "")}</td>'
            f'<td>{summary.get("pass_count", "")}</td>'
            f'<td><a href="reports/{html.escape(result["name"])}.html">HTML</a> · '
            f'<a href="reports/{html.escape(result["name"])}.json">JSON</a></td>'
            '</tr>')
    stamp = (f"构建 {fingerprint['version']}+{fingerprint['commit']}."
             f"{fingerprint['built_at']}" + ('（dirty 工作树）' if fingerprint['dirty'] else ''))
    page = (
        '<!doctype html><html lang="zh"><meta charset="utf-8">'
        '<title>RepoCheck 看板</title>'
        '<style>body{font:14px/1.6 -apple-system,sans-serif;margin:2rem}'
        'table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.3rem .8rem}'
        '.s-fail{color:#b00020}.s-warn{color:#9a6700}.s-pass{color:#1a7f37}'
        'footer{margin-top:2rem;color:#666;font-size:12px}</style>'
        '<h1>RepoCheck 看板</h1>'
        '<table><tr><th>项目</th><th>结论</th><th>fail</th><th>warn</th>'
        '<th>pass</th><th>报告</th></tr>' + ''.join(rows) + '</table>'
        f'<footer>{html.escape(stamp)} · 共 {len(results)} 个项目 · '
        '报告由 scripts/board.py 以单一构建产物生成</footer></html>')
    index = out / 'index.html'
    index.write_text(page, encoding='utf-8')
    return index


def main() -> int:
    parser = argparse.ArgumentParser(description='以单一构建产物跑看板并校验指纹')
    parser.add_argument('--root', action='append', default=[], help='夹具根目录（每个子目录一个项目）')
    parser.add_argument('--live', default='', help='逗号分隔的 owner/repo（走网络）')
    parser.add_argument('--exclude', default='', help='逗号分隔的目录/项目名（排除在板外）')
    parser.add_argument('--out', required=True, type=Path, help='输出目录（需为全新目录）')
    parser.add_argument('--allow-dirty', action='store_true',
                        help='允许用 dirty 工作树的构建跑（仅本地核查用）')
    args = parser.parse_args()
    if not args.root and not args.live:
        parser.error('至少提供 --root 或 --live')

    out = args.out.resolve()
    (out / 'reports').mkdir(parents=True, exist_ok=False)
    fingerprint = build_and_fingerprint(out)
    if fingerprint['dirty'] and not args.allow_dirty:
        raise SystemExit('构建来自 dirty 工作树；正式看板请先提交，或显式加 --allow-dirty。')

    live = [item.strip() for item in args.live.split(',') if item.strip()]
    exclude = {item.strip() for item in args.exclude.split(',') if item.strip()}
    results = []
    for name, run_args in collect(args.root, live, exclude):
        results.append(export_one(fingerprint['zipapp'], name, run_args, out))

    problems = gate(results, fingerprint)
    index = render_index(results, fingerprint, out)
    status: dict[str, int] = {}
    for result in results:
        if 'data' in result:
            overall = str(result['data']['summary'].get('overall_status')).split('.')[-1]
            status[overall] = status.get(overall, 0) + 1
    print(f"指纹 {fingerprint['version']}+{fingerprint['commit']}.{fingerprint['built_at']}"
          + ('（dirty）' if fingerprint['dirty'] else ''))
    print(f'项目 {len(results)}：' + ' '.join(f'{k}={v}' for k, v in sorted(status.items())))
    print(f'索引：{index}')
    if problems:
        print('构建指纹不一致，判定为失败：', file=sys.stderr)
        for problem in problems:
            print('  ' + problem, file=sys.stderr)
        return 3
    return 0


if __name__ == '__main__':
    sys.exit(main())
