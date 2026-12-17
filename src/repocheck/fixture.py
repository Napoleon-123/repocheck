"""Offline fixture source: build a RepoSnapshot from a local directory.

This is the no-network counterpart of `network.fetch_repo`, used by
`repocheck --fixture DIR` so the whole pipeline can run in air-gapped CI.
"""

import re
from pathlib import Path

from .contracts import RepoSnapshot, RepositoryInfo
from .network import _LFS_PREFIX, parse_gitmodules

# Directories that never carry requirement manifests and are expensive to walk.
_SKIP_DIRS = {
    '.git', '.hg', '.svn', 'vendor', 'node_modules', 'bower_components', '__pycache__',
    '.venv', 'venv', '.tox', '.nox', '.mypy_cache', '.pytest_cache',
    'dist', 'build', 'target', '.next', '.yarn', '.pnpm-store', '.cache', 'site-packages',
    '.idea', '.vscode', '.tmp',
    'examples', 'example', 'samples', 'sample', 'docs', 'doc',
    'tests', 'test', 'benchmarks', 'benchmark', 'bench',
}

# Manifests are small; cap anything else so a stray dump cannot blow up memory.
_MAX_FILE_BYTES = 1024 * 1024


def _looks_binary(raw: bytes) -> bool:
    return b'\x00' in raw[:4096]


def snapshot_from_fixture(path) -> RepoSnapshot:
    """Read a local directory into a RepoSnapshot without touching the network."""
    root = Path(path)
    if not root.is_dir():
        raise ValueError(f'fixture 目录不存在或不是目录：{root}')

    files = {}
    paths = []
    for entry in sorted(root.rglob('*')):
        if not entry.is_file():
            continue
        rel = entry.relative_to(root)
        if any(part in _SKIP_DIRS for part in rel.parts):
            continue
        rel_posix = rel.as_posix()
        paths.append(rel_posix)
        try:
            if entry.stat().st_size > _MAX_FILE_BYTES:
                continue
            raw = entry.read_bytes()
        except OSError:
            continue
        if _looks_binary(raw):
            continue
        try:
            files[rel_posix] = raw.decode('utf-8')
        except UnicodeDecodeError:
            continue

    notes: list = []
    gitmodules = files.get('.gitmodules')
    if gitmodules is not None:
        # Submodule contents are not part of this snapshot; say so per submodule
        # instead of silently reporting "no manifests" for a repo that has them.
        for name, sub_path in parse_gitmodules(gitmodules):
            where = sub_path or name
            notes.append(f'submodule「{name}」（{where}）：内容未包含在本地快照中，'
                         f'其中的清单与文档要求（如 package.json、pyproject.toml、'
                         f'Cargo.toml 或 CUDA/驱动版本说明）未读取。')
    for rel_posix, text in files.items():
        if text.startswith(_LFS_PREFIX):
            match = re.search(r'^size\s+(\d+)\s*$', text, re.MULTILINE)
            size = match.group(1) if match else '?'
            notes.append(f'{rel_posix}：Git LFS 指针（实际内容约 {size} 字节未下载）；'
                         f'该模型/二进制资产的运行时要求（如内存、GPU、CUDA 版本说明）未读取。')

    return RepoSnapshot(
        repository=RepositoryInfo(
            name=root.resolve().name or 'fixture',
            ref='fixture',
            sha=None,
            source='fixture',
            completeness=True,
        ),
        files=files,
        paths=paths,
        languages={},
        network=[],
        notes=notes,
        complete=True,
    )
