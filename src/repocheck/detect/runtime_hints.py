"""Small runtime hints: .nvmrc, .python-version, rust-toolchain and shebangs."""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Dict, List

from ..contracts import (
    Evidence, HARD, Origin, RECOMMENDED, Requirement, ValueType,
)

_VERSION = re.compile(r'^v?(\d+(?:\.\d+){0,3})')
_SHEBANG = {'python3': 'python', 'python': 'python', 'node': 'node'}

# asdf / mise plugin names mapped to the probe keys used by the machine profile.
_ASDF_KEYS = {
    'python': 'python', 'nodejs': 'node', 'node': 'node', 'ruby': 'ruby',
    'rust': 'rustc', 'golang': 'go', 'go': 'go', 'java': 'java', 'php': 'php',
    'swift': 'swift', 'julia': 'julia', 'zig': 'zig', 'crystal': 'crystal',
    'nim': 'nim', 'ocaml': 'ocaml', 'perl': 'perl', 'dart': 'dart',
    'elixir': 'elixir', 'dotnet': 'dotnet',
}


def _add(out: List[Requirement], path: str, line: int, text: str, key: str,
         minimum: str, *, value_type: ValueType = ValueType.SEMVER,
         scope: str = 'run', hardness: str = HARD) -> None:
    out.append(Requirement(
        id=f'hint.{scope}.{key}',
        category='runtime',
        key=key,
        minimum=minimum,
        recommended=None,
        value_type=value_type,
        unit=None,
        origin=Origin.DECLARED,
        source=f'{path}:runtime-hint',
        dimension='runtime',
        hardness=hardness,
        scope=scope,
        evidence=Evidence(source='runtime_hint', grade='B', path=path, line=line,
                          quote=text.strip()[:200]),
    ))


def _version(text: str) -> str:
    match = _VERSION.match(text.strip())
    return match.group(1) if match else ''


def _tool_versions(name: str, text: str) -> List[tuple]:
    """Read `.tool-versions` / `mise.toml` into (probe key, version, line, quote).

    These files pin a developer toolchain. They are a recommendation for someone
    building the project, so they are reported in the build column rather than as
    a hard requirement of the code itself.
    """
    found: List[tuple] = []
    if name.endswith('.toml'):
        try:
            import tomllib
            data = tomllib.loads(text)
        except (ValueError, TypeError, ImportError):
            return found
        tools = data.get('tools')
        if not isinstance(tools, dict):
            tools = {}
        for plugin, value in tools.items():
            key = _ASDF_KEYS.get(str(plugin).lower())
            raw = value[0] if isinstance(value, list) and value else value
            version = _version(str(raw)) if isinstance(raw, (str, int, float)) else ''
            if key and version:
                number, quote = 0, f'{plugin} = "{raw}"'
                found.append((key, version, number, quote))
        return found
    for number, line in enumerate(text.splitlines(), 1):
        fields = line.split()
        if not fields or fields[0].startswith('#'):
            continue
        key = _ASDF_KEYS.get(fields[0].lower())
        version = _version(fields[1]) if len(fields) > 1 else ''
        if key and version:
            found.append((key, version, number, line))
    return found


_TOX_ENV = re.compile(r'\bpy(\d)\.?(\d{1,2})\b')


def _version_key(text: str) -> tuple:
    return tuple(int(part) for part in text.split('.') if part.isdigit())


def _tox_versions(text: str) -> List[str]:
    """`envlist = py311,py312` names every interpreter the suite is run under."""
    found = []
    for match in _TOX_ENV.finditer(text):
        found.append(f'{match.group(1)}.{match.group(2)}')
    return found


def detect_runtime_hints(files: Dict[str, str], paths: List[str]) -> List[Requirement]:
    """Derive requirements from explicit runtime hint files. Never executes a script."""
    out: List[Requirement] = []
    for path in sorted(set(paths).union(files)):
        name = PurePosixPath(path).name
        text = files.get(path)
        if text is None:
            continue
        if name in ('.nvmrc', '.node-version'):
            version = _version(text)
            if version:
                _add(out, path, 1, text, 'node', version)
        elif name in ('.ruby-version', '.rbenv-version'):
            match = re.search(r'\d+(?:\.\d+){1,3}', text)
            version = match.group(0) if match else ''
            if version:
                _add(out, path, 1, text.strip(), 'ruby', version)
        elif name == 'tox.ini':
            versions = _tox_versions(text)
            if versions:
                _add(out, path, 1, 'envlist: ' + '、'.join(versions),
                     'python', '>=' + min(versions, key=_version_key),
                     value_type=ValueType.PYTHON_VERSION, hardness=RECOMMENDED)
        elif name == '.python-version':
            version = _version(text)
            if version:
                _add(out, path, 1, text, 'python', '==' + version,
                     value_type=ValueType.PYTHON_VERSION)
        elif name in ('.tool-versions', 'mise.toml', '.mise.toml'):
            for key, version, number, quote in _tool_versions(name, text):
                _add(out, path, number, quote, key, '>=' + version,
                     value_type=ValueType.PYTHON_VERSION if key == 'python' else ValueType.SEMVER,
                     scope='build', hardness=RECOMMENDED)
        elif name in ('rust-toolchain', 'rust-toolchain.toml'):
            match = re.search(r'^\s*channel\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
            raw = match.group(1) if match else text.strip().splitlines()[0] if text.strip() else ''
            version = _version(raw)
            if version:
                _add(out, path, match.start(1) if match else 1, raw, 'rustc', version,
                     scope='build')
        elif PurePosixPath(path).suffix.lower() in {'.py', '.js', '.cjs', '.mjs', '.ts', '.sh', '.bash'}:
            first = text.splitlines()[0] if text.splitlines() else ''
            if not first.startswith('#!'):
                continue
            tokens = first.split()
            uses_env = any(token == 'env' or token.endswith('/env') for token in tokens)
            candidate = tokens[-1] if uses_env else (
                tokens[0].rsplit('/', 1)[-1] if tokens else '')
            key = _SHEBANG.get(candidate.lower())
            if key:
                _add(out, path, 1, first, key, '')
    return out
