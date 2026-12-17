"""只读发布门禁：在推送/发布前逐项检查开源仓库的整形不变量。

用法：
    python3 scripts/release_check.py [dist目录]

全部通过 exit 0 并打印 OK 清单；任何一项失败 exit 1 并列出问题。
本脚本不修改任何文件。检查项：
  1. git 跟踪文件白名单（无私有目录、无构建产物、无 >1MB 大文件）
  2. zipapp 首行为可移植 shebang，且不含构建机解释器路径
  3. zipapp 内 vendored packaging（含 dist-info 许可署名），打印其版本
  4. wheel 不含 tests/ 与 docs/
  5. pyproject 必填元数据（name/version/license/urls/python requires）
"""
import re
import subprocess
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
BANNED_PREFIXES = ('desktop/', 'docs/superpowers/', 'docs/research/',
                   'dist/', 'build/', '.tmp/', 'repocheck-private-archive/')
MAX_TRACKED_BYTES = 1024 * 1024
ZIPAPP_FIRST_LINE = '#!/usr/bin/env python3 -I'


def tracked_files():
    proc = subprocess.run(['git', 'ls-files'], cwd=REPO, capture_output=True, text=True)
    if proc.returncode != 0:
        raise SystemExit(f'git ls-files 失败：{proc.stderr.strip()}')
    return [line for line in proc.stdout.splitlines() if line]


def check_tracked(problems):
    files = tracked_files()
    if not files:
        problems.append('git 未跟踪任何文件：请在仓库根目录运行，或先 git add')
        return
    for name in files:
        if name.startswith(BANNED_PREFIXES):
            problems.append(f'跟踪了禁止路径：{name}')
        path = REPO / name
        if path.is_file() and path.stat().st_size > MAX_TRACKED_BYTES:
            problems.append(f'跟踪文件超过 1MB：{name}（{path.stat().st_size} 字节）')


def check_zipapp(dist: Path, problems):
    target = dist / 'repocheck'
    if not target.is_file():
        problems.append(f'缺少 zipapp：{target}（先跑 python3 scripts/build.py dist）')
        return None
    blob = target.read_bytes()
    first = blob.split(b'\n', 1)[0].decode('utf-8', 'replace')
    if first != ZIPAPP_FIRST_LINE:
        problems.append(f'zipapp 首行应为 {ZIPAPP_FIRST_LINE!r}，实际 {first!r}')
    exe = sys.executable.encode()
    if exe in blob:
        problems.append(f'zipapp 泄漏构建机解释器路径：{sys.executable}')
    home = str(Path.home())
    if home and len(home) > 1 and home.encode() in blob:
        problems.append(f'zipapp 泄漏构建机家目录：{home}')
    placeholders = {b'/Users/user', b'/home/user', b'/Users/example', b'/home/example'}
    leaked = sorted({
        match.group(0) for match in re.finditer(rb'/(?:Users|home)/[A-Za-z0-9_.-]+', blob)
        if match.group(0) not in placeholders})
    if leaked:
        problems.append('zipapp 含机器相关路径：'
                        + '、'.join(item.decode('utf-8', 'replace') for item in leaked[:5]))
    names = zipfile.ZipFile(target).namelist()
    if not any(n.startswith('packaging/') for n in names):
        problems.append('zipapp 未 vendored packaging/，目标机将 ImportError')
    dist_infos = sorted(n for n in names
                        if n.startswith('packaging-') and n.endswith('.dist-info/'))
    if not dist_infos:
        problems.append('zipapp 缺少 packaging-*.dist-info（许可署名丢失）')
    return target, names, dist_infos


def check_wheel(dist: Path, problems):
    wheels = sorted(dist.glob('repocheck-*.whl'))
    if not wheels:
        problems.append(f'{dist} 下没有 repocheck-*.whl')
        return
    for wheel in wheels:
        names = zipfile.ZipFile(wheel).namelist()
        leaked = [n for n in names if n.startswith(('tests/', 'docs/'))]
        if leaked:
            problems.append(f'{wheel.name} 打入了非发布内容：{leaked[:5]}')


def check_pyproject(problems):
    text = (REPO / 'pyproject.toml').read_text(encoding='utf-8')
    required = [r'^name\s*=', r'^version\s*=', r'^license\s*=',
                r'^\[project\.urls\]', r'Homepage', r'^requires-python\s*=']
    missing = [pattern for pattern in required if not re.search(pattern, text, re.M)]
    if missing:
        problems.append(f'pyproject.toml 缺少必填元数据：{missing}')


def packaging_version(target: Path, names, dist_infos):
    """从 vendored dist-info 的 METADATA 里读 packaging 版本并打印。"""
    if not dist_infos:
        return
    metadatas = [n for n in names
                 if n.startswith(dist_infos[0]) and n.endswith('METADATA')]
    if not metadatas:
        return
    with zipfile.ZipFile(target) as archive:
        head = archive.read(metadatas[0]).decode('utf-8', 'replace').splitlines()
    version = next((line.split(':', 1)[1].strip() for line in head
                    if line.startswith('Version:')), '?')
    print(f'  vendored packaging 版本：{version}')


def main() -> int:
    dist = Path(sys.argv[1]) if len(sys.argv) > 1 else REPO / 'dist'
    if not dist.is_absolute():
        dist = REPO / dist
    problems: list[str] = []
    check_tracked(problems)
    result = check_zipapp(dist, problems)
    check_wheel(dist, problems)
    check_pyproject(problems)
    print('release_check：')
    if result is not None:
        packaging_version(*result)
    if problems:
        for problem in problems:
            print(f'  FAIL {problem}')
        print(f'共 {len(problems)} 项未通过')
        return 1
    print('  OK tracked 白名单 / zipapp 可移植 / wheel 干净 / pyproject 元数据')
    return 0


if __name__ == '__main__':
    sys.exit(main())
