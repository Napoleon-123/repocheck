"""Manifest detectors.

The public :func:`analyze` is pure: it reads repository text and emits
``Requirement`` objects. It never probes the machine, never computes a verdict
and never executes a command from the repository.

The ``legacy_analyze`` path and its helpers are kept here temporarily so the
old report engine can keep behaving exactly as before until task 7 switches it
to the new stream.
"""
from __future__ import annotations

import json
import platform
import re
import tomllib
from functools import cache
from importlib import metadata
from pathlib import PurePosixPath
from typing import Any, Dict, Iterable, List, Optional, Tuple

from packaging.markers import UndefinedComparison, UndefinedEnvironmentName, default_environment
from packaging.requirements import InvalidRequirement, Requirement as PkgRequirement
from packaging.specifiers import SpecifierSet
from packaging.version import Version

from ..contracts import (
    Evidence, HARD, INFO, Origin, RECOMMENDED, Requirement, Status, ValueType,
)
from .profile import find_roots


# ---------------------------------------------------------------------------
# Shared constants
# ---------------------------------------------------------------------------

YES, NO, MAYBE = '已满足', '不满足', '无法判断'
NO_INSTALL = '仅有远程声明，无本机安装证据'
NUM = r'(?:0|[1-9][0-9]{0,8})'
RELEASE = rf'{NUM}\.{NUM}(?:\.{NUM})?'

CATEGORY_BY_DIMENSION = {
    'runtime': 'runtime', 'os': 'hardware', 'cpu': 'hardware',
    'memory': 'hardware', 'disk': 'hardware', 'gpu': 'hardware',
    'package': 'package', 'system_lib': 'system_lib', 'coverage': 'coverage',
}


def _probe(key: str) -> Tuple[str, str]:
    """Legacy probe wrapper. The new detector never calls this function."""
    from ..machine.base import probe_tool
    return probe_tool(key)


# ---------------------------------------------------------------------------
# New detector: Requirement stream
# ---------------------------------------------------------------------------

def _line_of(text: str, hints: Iterable[Any]) -> Tuple[Optional[int], str]:
    lines = text.splitlines()
    for hint in hints:
        if hint is None:
            continue
        needle = str(hint).strip()
        if not needle:
            continue
        for number, line in enumerate(lines, 1):
            if needle in line:
                return number, line.strip()[:240]
    return None, ''


class Sink:
    """Collects ``Requirement`` objects and attaches line-level evidence."""

    def __init__(self, path: str, text: str, out: List[Requirement],
                 inherited: Optional[Dict[str, Any]] = None,
                 inherited_from: str = ''):
        self.path = path
        self.text = text or ''
        self.out = out
        # Workspace-level package fields a member manifest may inherit from
        # (`edition.workspace = true`). Empty when the file stands alone.
        self.inherited = inherited or {}
        self.inherited_from = inherited_from

    def add(self, name: str, want: Any = None, *, dimension: str = 'runtime',
            key: Optional[str] = None, value_type: str = 'semver',
            hardness: str = HARD, scope: str = 'run', required: bool = True,
            note: str = '', ecosystem: str = '', source: Optional[str] = None,
            origin: Origin = Origin.DECLARED, grade: str = 'A',
            hints: Iterable[Any] = (), confidence: float = 1.0,
            req_id: Optional[str] = None, preset_status: Optional[Status] = None,
            preset_actual: str = '') -> Requirement:
        key = key or name
        minimum = '' if want is None else str(want)
        line, quote = _line_of(self.text, hints)
        evidence = Evidence(source='manifest', grade=grade, path=self.path,
                            line=line, quote=quote or note)
        safe_key = re.sub(r'[^A-Za-z0-9_.-]+', '-', key).strip('-') or 'item'
        requirement = Requirement(
            id=req_id or f'{scope}.{dimension}.{safe_key}',
            category=CATEGORY_BY_DIMENSION.get(dimension, dimension),
            key=key,
            minimum=minimum,
            recommended=None,
            value_type=ValueType(value_type),
            unit=None,
            origin=origin,
            source=source or f'{self.path}::{key}',
            dimension=dimension,
            hardness=hardness,
            scope=scope,
            confidence=confidence,
            evidence=evidence,
            preset_status=preset_status,
            preset_actual=preset_actual,
            ecosystem=ecosystem,
            required=required,
        )
        self.out.append(requirement)
        return requirement

    def unresolved(self, name: str, want: Any, reason: str, *, required: bool = True,
                   dimension: str = 'runtime', key: Optional[str] = None,
                   value_type: str = 'enum', scope: str = 'run',
                   grade: str = 'A', **kwargs: Any) -> Requirement:
        extra_hints = tuple(kwargs.pop('hints', ()))
        return self.add(
            name, want, dimension=dimension, key=key or name, value_type=value_type,
            hardness=HARD if grade != 'D' else INFO, scope=scope, required=required,
            note=reason, grade=grade, preset_status=Status.UNKNOWN,
            preset_actual=reason, hints=(name, want, *extra_hints), **kwargs,
        )

    def info(self, name: str, reason: str, *, dimension: str = 'coverage') -> Requirement:
        return self.add(name, '', dimension=dimension, key=name, value_type='enum',
                        hardness=INFO, required=False, note=reason, grade='D',
                        preset_status=Status.UNKNOWN, preset_actual=reason, hints=())

    def tool(self, key: str, want: Any = None, *, scope: str = 'run') -> Requirement:
        return self.add(key, want, dimension='runtime', key=key, value_type='semver',
                        scope=scope, hints=(key, want))


def _parse_python_dep(spec: Any) -> Optional[Tuple[str, str, bool, bool]]:
    """Return (name, specifier, active, direct_url)."""
    if not isinstance(spec, str):
        return None
    try:
        requirement = PkgRequirement(spec.strip())
    except (InvalidRequirement, ValueError):
        return None
    active = True
    if requirement.marker is not None:
        try:
            active = requirement.marker.evaluate(dict(default_environment()))  # type: ignore[arg-type]
        except (UndefinedComparison, UndefinedEnvironmentName):
            active = False
    return requirement.name, str(requirement.specifier), active, bool(requirement.url)


def _add_python_dep(sink: Sink, spec: Any, *, scope: str, required: bool,
                    hardness: str, source: str, origin: Origin = Origin.DECLARED) -> None:
    parsed = _parse_python_dep(spec)
    if parsed is None:
        sink.unresolved('依赖声明', spec, '无法解析 PEP 508 声明', dimension='package',
                        scope=scope, source=source, required=required, hints=(spec,))
        return
    name, version, active, direct = parsed
    if not active:
        return
    if direct:
        sink.unresolved(name, spec, '未核验直接引用的来源', dimension='package',
                        scope=scope, source=source, required=required, hints=(spec, name))
        return
    sink.add(name, version, dimension='package', key=name, value_type='semver',
             scope=scope, required=required, hardness=hardness, ecosystem='pip',
             source=source, origin=origin, hints=(spec, name))


def _python_requirements(sink: Sink, text: str, *, scope: str = 'run',
                         required: bool = True, source: Optional[str] = None) -> None:
    pending: List[str] = []
    for line in text.splitlines():
        if not pending and line.lstrip().startswith('#'):
            continue
        if line.endswith('\\'):
            pending.append(line[:-1])
            continue
        spec = re.split(r'(?<!\S)#', ''.join([*pending, line]), maxsplit=1)[0].strip()
        pending.clear()
        if spec:
            _add_python_dep(sink, spec, scope=scope, required=required,
                            hardness=HARD if required else RECOMMENDED,
                            source=source or f'{sink.path}::dependencies')
    if pending:
        sink.unresolved('运行依赖', ''.join(pending), '续行未结束', dimension='package',
                        scope=scope, source=source or f'{sink.path}::dependencies')


def _python_req(sink: Sink, text: str) -> None:
    if sink.path.endswith('requirements.txt'):
        # A requirements file lists packages; it cannot state an interpreter
        # floor (`requires-python` lives in pyproject). Reporting that as an
        # unknown requirement made every plain requirements.txt look unjudgeable.
        sink.info('Python 版本', 'requirements.txt 不声明解释器版本')
        _python_requirements(sink, text, source=f'{sink.path}::dependencies')
        return
    try:
        data = tomllib.loads(text)
    except (ValueError, TypeError) as exc:
        sink.unresolved('项目声明', '[project]', f'{type(exc).__name__}：{exc}')
        return
    project = data.get('project') if isinstance(data.get('project'), dict) else {}
    if 'project' not in data:
        sink.unresolved('项目声明', '[project]', '缺少静态项目元数据')
    want = project.get('requires-python')
    if isinstance(want, str) and want.strip():
        sink.add('Python', want, dimension='runtime', key='python',
                 value_type='python_version', hints=(want, 'requires-python'),
                 source=f'{sink.path}::project.requires-python')
    else:
        sink.unresolved('Python', '', '未声明 requires-python', dimension='runtime',
                        key='python', value_type='python_version',
                        source=f'{sink.path}::project.requires-python')
    for field in project.get('dynamic', []) if isinstance(project.get('dynamic'), list) else []:
        field = str(field)
        if field in ('dependencies', 'optional-dependencies', 'requires-python'):
            # The build backend computes these at build time; without running it the
            # dependency set (or the Python floor) genuinely cannot be read.
            sink.unresolved(f'动态声明 · {field}', field, '未执行构建后端',
                            dimension='package' if 'depend' in field else 'runtime',
                            required=field != 'optional-dependencies', hints=(field,))
        else:
            # `version`, `readme`, `classifiers` … are packaging metadata. They say
            # nothing about what this machine needs, so they must not become an
            # "unverifiable requirement" that drags the verdict to 无法判断.
            sink.info(f'动态声明 · {field}', '由构建后端生成的元数据，不影响本机能力判断',
                      dimension='runtime')
    for spec in project.get('dependencies', []) if isinstance(project.get('dependencies'), list) else []:
        _add_python_dep(sink, spec, scope='run', required=True, hardness=HARD,
                        source=f'{sink.path}::project.dependencies')
    build = data.get('build-system') if isinstance(data.get('build-system'), dict) else {}
    if 'build-system' in data and 'requires' not in build:
        sink.unresolved('构建依赖', 'build-system.requires', '缺少必需字段',
                        dimension='package', scope='build', required=False)
    for spec in build.get('requires', []) if isinstance(build.get('requires'), list) else []:
        _add_python_dep(sink, spec, scope='build', required=False, hardness=RECOMMENDED,
                        source=f'{sink.path}::build-system.requires')
    groups = [
        ('可选依赖', project.get('optional-dependencies', {}), 'run'),
        ('开发依赖', data.get('dependency-groups', {}), 'run'),
    ]
    for label, mapping, scope in groups:
        if not isinstance(mapping, dict):
            sink.unresolved(label, label, '无法解析分组', dimension='package',
                            scope=scope, required=False)
            continue
        for group, specs in mapping.items():
            if not isinstance(specs, list):
                sink.unresolved(f'{label} · {group}', specs, '无法解析分组',
                                dimension='package', scope=scope, required=False)
                continue
            for spec in specs:
                _add_python_dep(sink, spec, scope=scope, required=False,
                                hardness=RECOMMENDED,
                                source=f'{sink.path}::{label}.{group}',
                                origin=Origin.INFERRED)
    tool = data.get('tool') if isinstance(data.get('tool'), dict) else {}
    for manager, keys in [('poetry', ('dependencies', 'source')),
                          ('uv', ('sources', 'workspace', 'constraint-dependencies'))]:
        section = tool.get(manager) if isinstance(tool.get(manager), dict) else {}
        if any(k in section for k in keys):
            sink.unresolved(manager, '额外依赖配置', '未核验工具专用的依赖或来源',
                            dimension='package', source=f'{sink.path}::tool.{manager}')


def _unique_pairs(pairs: Iterable[Tuple[str, Any]]) -> Dict[str, Any]:
    data = dict(pairs)
    if len(data) != len(list(pairs)):
        raise ValueError('JSON 键重复')
    return data


def _node_req(sink: Sink, text: str) -> None:
    def reject_constant(value: str) -> None:
        raise ValueError(f'JSON 不允许 {value}')

    try:
        data = json.loads(text, object_pairs_hook=_unique_pairs, parse_constant=reject_constant)
    except (ValueError, TypeError) as exc:
        sink.unresolved('package.json', '有效 JSON', f'{type(exc).__name__}：{exc}')
        return
    if not isinstance(data, dict):
        sink.unresolved('package.json', 'JSON 对象', '顶层不是对象')
        return
    engines = data.get('engines') if isinstance(data.get('engines'), dict) else {}
    for name, want in engines.items():
        if name == 'node':
            sink.add('Node', want, dimension='runtime', key='node', value_type='semver',
                     hints=('"node"', want), source=f'{sink.path}::engines.node')
        else:
            sink.unresolved(f'engines.{name}', want, '不探测清单指定的命令',
                            dimension='runtime', key=f'engines.{name}',
                            hints=(f'"{name}"', want),
                            source=f'{sink.path}::engines.{name}')
    for json_key, dimension, key in [('os', 'os', 'node.os'), ('cpu', 'cpu', 'node.arch')]:
        if json_key in data:
            value = data[json_key]
            sink.add(json_key, json.dumps(value, ensure_ascii=False) if not isinstance(value, str) else value,
                     dimension=dimension, key=key, value_type='enum',
                     hints=(f'"{json_key}"',), source=f'{sink.path}::{json_key}')
    optional = data.get('optionalDependencies') if isinstance(data.get('optionalDependencies'), dict) else {}
    peers = data.get('peerDependenciesMeta') if isinstance(data.get('peerDependenciesMeta'), dict) else {}
    for category in ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies'):
        section = data.get(category) if isinstance(data.get(category), dict) else {}
        for name, want in section.items():
            if category == 'dependencies' and name in optional:
                continue
            peer_optional = isinstance(peers.get(name), dict) and peers[name].get('optional') is True
            required = category == 'dependencies' or (category == 'peerDependencies' and not peer_optional)
            sink.add(name, want, dimension='package', key=name, value_type='semver',
                     scope='run', required=required,
                     hardness=HARD if required else RECOMMENDED, ecosystem='npm',
                     source=f'{sink.path}::{category}.{name}',
                     hints=(f'"{name}"', want))
    for field in ('workspaces', 'libc', 'bundledDependencies', 'bundleDependencies',
                  'devEngines'):
        if field in data:
            sink.unresolved(field, data[field], '未核验此声明', dimension='coverage',
                            required=field != 'devEngines', hints=(f'"{field}"',),
                            source=f'{sink.path}::{field}')
    manager = data.get('packageManager')
    if isinstance(manager, str) and manager.strip():
        # `pnpm@11.19.0` names the package manager's own version. It is a tool
        # recommendation, not a hard requirement of the code, so a machine without
        # pnpm gets a suggestion instead of "无法判断".
        name, _, version = manager.strip().rpartition('@')
        version = version.split('+', 1)[0]
        if name and version:
            sink.add(name, version, dimension='runtime', key=name, value_type='semver',
                     scope='run', hardness=RECOMMENDED, hints=(manager,),
                     source=f'{sink.path}::packageManager')
        else:
            sink.info('packageManager', '无法解析包管理器版本声明', dimension='coverage')


_EDITION_FLOOR = {'2015': '1.0', '2018': '1.31', '2021': '1.56', '2024': '1.85'}


def _cargo_req(sink: Sink, text: str) -> None:
    try:
        data = tomllib.loads(text)
    except (ValueError, TypeError) as exc:
        sink.unresolved('Cargo.toml', '有效 TOML', f'{type(exc).__name__}：{exc}')
        return
    package = data.get('package') if isinstance(data.get('package'), dict) else {}
    workspace = data.get('workspace') if isinstance(data.get('workspace'), dict) else {}
    ws_package = workspace.get('package') if isinstance(workspace.get('package'), dict) else {}
    rust_version = package.get('rust-version')
    inherited_rust = False
    if isinstance(rust_version, dict):
        if rust_version.get('workspace') is True:
            rust_version = sink.inherited.get('rust-version')
            inherited_rust = True
        else:
            rust_version = None
    if rust_version is None and not inherited_rust:
        rust_version = ws_package.get('rust-version')
    if isinstance(rust_version, str) and rust_version.strip():
        origin = f'（继承 {sink.inherited_from}）' if inherited_rust else ''
        sink.add('rustc', rust_version, dimension='runtime', key='rustc',
                 value_type='semver', scope='build', hints=('rust-version', rust_version),
                 note=f'rust-version {rust_version}{origin}',
                 source=f'{sink.path}::package.rust-version{origin}')
    edition = package.get('edition')
    inherited = False
    if isinstance(edition, dict):
        # `edition.workspace = true` is a pointer, not a version.
        if edition.get('workspace') is True:
            edition = sink.inherited.get('edition')
            inherited = True
        else:
            edition = None
    if edition is None and not inherited:
        edition = ws_package.get('edition')
    if edition is not None:
        floor = _EDITION_FLOOR.get(str(edition))
        if floor:
            origin = f'（继承 {sink.inherited_from}）' if inherited else ''
            sink.add('rustc', floor, dimension='runtime', key='rustc', value_type='semver',
                     scope='build', hints=('edition', str(edition)),
                     note=f'edition {edition}{origin}',
                     source=f'{sink.path}::package.edition{origin}')
        else:
            sink.unresolved('edition', edition, '未知的 Rust edition 取值',
                            dimension='runtime', scope='build', hints=('edition',))
    elif inherited:
        source = sink.inherited_from or '根 Cargo.toml'
        sink.unresolved('edition', 'workspace', f'{source} 未声明 workspace.package.edition',
                        dimension='runtime', scope='build', hints=('edition',))
    sink.tool('cargo', scope='build')

    default_features = data.get('features') if isinstance(data.get('features'), dict) else {}
    has_default = bool(default_features.get('default'))

    def add_deps(section: Dict[str, Any], prefix: str = '') -> None:
        for key in ('dependencies', 'build-dependencies', 'dev-dependencies'):
            group = section.get(key) if isinstance(section.get(key), dict) else {}
            for name, want in group.items():
                optional = isinstance(want, dict) and want.get('optional') is True
                required = key != 'dev-dependencies' and (not optional or has_default)
                spec = want.get('version', '') if isinstance(want, dict) else want
                sink.add(name, spec, dimension='package', key=name, value_type='semver',
                         scope='build', required=required,
                         hardness=HARD if required else RECOMMENDED,
                         ecosystem='cargo', source=f'{sink.path}::{prefix}{key}.{name}',
                         hints=(name, str(spec) if spec else ''))

    add_deps(data)
    targets = data.get('target') if isinstance(data.get('target'), dict) else {}
    for condition, section in targets.items():
        if isinstance(section, dict):
            add_deps(section, f'target {condition} ')
    for key in ('patch', 'replace', 'cargo-features'):
        if key in data:
            # These tables replace or re-point a dependency; they never state a
            # version this machine must satisfy, so they are a note, not an
            # "unverifiable requirement" that drags the verdict to 无法判断.
            sink.info(key, '源码替换或特性声明，不构成版本要求', dimension='coverage')


def _go_req(sink: Sink, text: str) -> None:
    module = ''
    minimum = ''
    toolchain = ''
    block = False
    parsed_any = False
    for line in text.splitlines():
        content = line.partition('//')[0].strip()
        if not content:
            continue
        fields = content.split()
        if content == ')' and block:
            block = False
        elif not block and fields == ['require', '(']:
            block = True
        elif not block and fields[0] == 'module' and len(fields) == 2 and not module:
            module = fields[1]
        elif not block and fields[0] == 'go' and len(fields) == 2 and not minimum:
            minimum = fields[1]
        elif not block and fields[0] == 'toolchain' and len(fields) == 2:
            toolchain = fields[1]
        elif (block and len(fields) == 2) or (not block and fields[0] == 'require' and len(fields) == 3):
            name, version = fields[-2:]
            sink.add(name, version, dimension='package', key=name, value_type='semver',
                     scope='build', ecosystem='go', source=f'{sink.path}::require.{name}',
                     hints=(name, version))
            parsed_any = True
        else:
            # `ignore`, `retract`, `exclude`, `replace` … change how modules are
            # resolved; they never state a version this machine must satisfy, so
            # they are a note rather than an unverifiable requirement.
            sink.info('go.mod 指令', content, dimension='coverage')
    if not module or block:
        sink.unresolved('go.mod', 'module / require', '缺少 module 或 require 块未闭合',
                        dimension='coverage', scope='build')
    if minimum:
        sink.add('go', '>=' + minimum, dimension='runtime', key='go', value_type='semver',
                 scope='build', hints=('go ' + minimum, minimum),
                 source=f'{sink.path}::go directive')
    else:
        sink.add('go', '>=1.16', dimension='runtime', key='go', value_type='semver',
                 scope='build', preset_status=Status.UNKNOWN,
                 preset_actual='未声明 go 指令，工具默认按 1.16 处理', hints=())
    if toolchain:
        version = toolchain[2:] if toolchain.startswith('go') else toolchain
        sink.add('go', '>=' + version, dimension='runtime', key='go', value_type='semver',
                 scope='build', hardness=RECOMMENDED,
                 hints=('toolchain ' + toolchain, version),
                 source=f'{sink.path}::toolchain directive')
    if not parsed_any and not module:
        sink.unresolved('go.mod', 'module', '未识别任何模块声明', dimension='coverage', scope='build')


def _uv_lock(sink: Sink, text: str) -> None:
    """`uv.lock` records the Python floor the resolver used (PEP 751 metadata)."""
    match = re.search(r'^requires-python\s*=\s*"([^"]+)"', text, re.MULTILINE)
    if not match:
        sink.info('uv.lock', '未找到 requires-python 记录', dimension='coverage')
        return
    sink.add('Python', match.group(1), dimension='runtime', key='python',
             value_type='python_version', hardness=RECOMMENDED, scope='run',
             grade='B', source=f'{sink.path}::requires-python',
             hints=('requires-python',))


PARSERS = {
    'pyproject.toml': _python_req,
    'requirements.txt': _python_req,
    'uv.lock': _uv_lock,
    'package.json': _node_req,
    'Cargo.toml': _cargo_req,
    'go.mod': _go_req,
}

LOCKS = {
    'package-lock.json', 'npm-shrinkwrap.json', 'yarn.lock', 'pnpm-lock.yaml',
    'bun.lock', 'bun.lockb', 'Cargo.lock', 'go.sum', 'poetry.lock', 'uv.lock',
}

OTHER_MANIFEST = set((
    'setup.py setup.cfg Pipfile Pipfile.lock environment.yml environment.yaml conda.yml '
    'go.work compose.yaml compose.yml docker-compose.yaml docker-compose.yml '
    'Dockerfile Makefile CMakeLists.txt meson.build pom.xml build.gradle build.gradle.kts gradlew '
    'Gemfile Gemfile.lock composer.json composer.lock mix.exs pubspec.yaml Package.swift deno.json '
    'deno.jsonc build.zig WORKSPACE BUILD MODULE.bazel rust-toolchain rust-toolchain.toml'
).split())

OTHER_SOURCE = set((
    'c h cc cpp cxx hpp cs java kt kts scala groovy rb php swift m mm dart lua pl pm sh bash '
    'zsh fish ps1 bat cmd r jl ex exs erl hs fs fsx f90 asm sol zig clj cljs ml v vb nim wasm '
    'exe jar sql'
).split())

SOURCE_EXT = set(('py pyw pyx ipynb js mjs cjs ts tsx jsx cts mts vue svelte html htm rs go').split())



def _workspace_packages(files: Dict[str, str]) -> Dict[str, Tuple[Dict[str, Any], str]]:
    """Directories whose Cargo.toml declares `[workspace.package]` fields."""
    found: Dict[str, Tuple[Dict[str, Any], str]] = {}
    for path, text in files.items():
        if PurePosixPath(path).name != 'Cargo.toml':
            continue
        try:
            data = tomllib.loads(text)
        except (ValueError, TypeError):
            continue
        workspace = data.get('workspace') if isinstance(data, dict) else None
        package = workspace.get('package') if isinstance(workspace, dict) else None
        if isinstance(package, dict) and package:
            found[str(PurePosixPath(path).parent)] = (package, path)
    return found


def _nearest_workspace(found: Dict[str, Tuple[Dict[str, Any], str]],
                       path: str) -> Tuple[Dict[str, Any], str]:
    """The innermost declaring workspace that contains `path`."""
    parent = PurePosixPath(path).parent
    best: Tuple[str, Dict[str, Any], str] = ('', {}, '')
    for directory, (package, source) in found.items():
        base = PurePosixPath(directory)
        contains = directory == '.' or parent == base or base in parent.parents
        if contains and len(directory) > len(best[0]):
            best = (directory, package, source)
    return best[1], best[2]


def analyze(files: Dict[str, str], paths: List[str], complete: bool,
            truncated: Optional[List[str]] = None) -> List[Requirement]:
    """Parse repository text into a single stream of requirements.

    No probe, no verdict, no network and no subprocess. When the repository has
    more than one runtime-manifest root, ids are prefixed with the root so two
    subprojects declaring the same tool stay distinguishable. ``truncated`` lists
    paths whose stored text is a head-cut of a larger file: rows derived from
    them are labeled 「内容不完整（已截断）」 so a parse failure is never read as
    「格式非法」 blamed on the repository.
    """
    out: List[Requirement] = []
    seen_source: set = set()
    truncated_files = set(truncated or ())
    workspace_packages = _workspace_packages(files)
    roots = find_roots(list(paths))
    multi_root = len(roots) > 1

    def consume(path: str) -> None:
        pure = PurePosixPath(path)
        name = pure.name
        cut = path in truncated_files
        parser = PARSERS.get(name)
        if parser is not None:
            if path not in files:
                if name in LOCKS:
                    # A lock is supplementary: the manifest states the floor.
                    Sink(path, '', out).info(name, '锁文件未读取内容')
                else:
                    Sink(path, '', out).unresolved('清单内容', '读取完整清单', '仅取得路径')
                return
            inherited, inherited_from = _nearest_workspace(workspace_packages, path)
            try:
                parser(Sink(path, files[path], out, inherited, inherited_from), files[path])
            except Exception as exc:
                # A parser bug must be diagnosable from the report, never a
                # silent pass: record the failure as an unresolved row.
                reason = f'{type(exc).__name__}：{exc}'
                if cut:
                    reason = f'内容不完整（已截断）：{reason}'
                Sink(path, files[path], out).unresolved(
                    '解析器异常', name, reason)
            if cut:
                Sink(path, files[path], out).info(
                    name, '内容不完整（已截断）：仅读取了文件开头，判定以已读内容为准')
            return
        ext = pure.suffix.lower().lstrip('.')
        if (name in LOCKS or name in OTHER_MANIFEST or
                name.startswith(('Dockerfile.', 'requirements-')) or
                ext in {'csproj', 'fsproj', 'sln', 'gemspec', 'cabal'}):
            key = (pure.parent, name)
            if key not in seen_source:
                Sink(path, '', out).info(
                    name, '内容不完整（已截断），未分析此清单' if cut else '未分析此清单')
                seen_source.add(key)
            return
        if ext in OTHER_SOURCE or ext in SOURCE_EXT:
            key = (pure.parent, ext)
            if key not in seen_source:
                Sink(path, files.get(path, ''), out).info(name, '未识别相应的项目要求')
                seen_source.add(key)

    for path in sorted(set(paths).union(files)):
        start = len(out)
        consume(path)
        if multi_root and len(out) > start:
            parent = str(PurePosixPath(path).parent)
            if parent != '.':
                for requirement in out[start:]:
                    requirement.id = f'{parent}/{requirement.id}'
    # A requirements.txt cannot state the Python floor by itself. When another file
    # in the repository does declare one, the gap is closed and the leftover row
    # must not resurface as an unverifiable requirement.
    if any(r.dimension == 'runtime' and r.key == 'python' and (r.minimum or '').strip()
           for r in out):
        out = [r for r in out
               if not (r.key == 'python' and not (r.minimum or '').strip()
                       and (r.preset_actual or '').startswith('requirements.txt'))]
    if not complete:
        Sink('仓库目录树', '', out).unresolved('覆盖范围', '完整目录树和清单',
                                          '仅取得部分证据', dimension='coverage')
    # A workspace root and its members can declare the same floor twice; the machine
    # value is identical, so the duplicate row adds noise without adding evidence.
    unique: Dict[Tuple[str, str, str, str, str], Requirement] = {}
    for requirement in out:
        # Root and members of one workspace (and identical floors across monorepo
        # subprojects) produce the same row; the machine answer is identical, so
        # keep one. Different minimums still stay separate.
        marker = (requirement.dimension, requirement.key, str(requirement.minimum),
                  requirement.scope, requirement.hardness)
        unique.setdefault(marker, requirement)
    return list(unique.values())


# ---------------------------------------------------------------------------
# Legacy path (kept until task 7 replaces the report engine)
# ---------------------------------------------------------------------------

def _state(ok: bool) -> str:
    return YES if ok else NO


def _mapping(value: Any) -> Dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError('应为键值表')
    return value


def _list(value: Any) -> List[Any]:
    if not isinstance(value, list):
        raise ValueError('应为列表')
    return value


class _Report:
    def __init__(self, path: str, rows: List[Dict[str, Any]], probe: Any, context: str = ''):
        self.path, self.rows, self.probe = path, rows, probe
        self.evidence = f'{path} · {context}' if context else path

    def add(self, name: str, want: Any, actual: Any, state: str,
            required: bool = True, note: str = '') -> None:
        evidence = self.evidence + (f' · {note}' if note else '')
        if state == NO:
            hint = _install_hint(str(self.path).split('/')[-2] if '/' in self.path else '', name, str(want))
            evidence += hint
        self.rows.append(dict(group=str(PurePosixPath(self.path).parent), name=name,
                              want=str(want) or '（空）', actual=str(actual) or '（空）',
                              state=state, required=required, evidence=evidence))

    def unknown(self, name: str, want: Any, reason: str, required: bool = True) -> None:
        evidence = self.evidence
        hint = _install_hint(str(self.path).split('/')[-2] if '/' in self.path else '', name, str(want))
        evidence += hint
        self.add(name, want, reason, MAYBE, required, note=' · ' + evidence)

    def tool(self, key: str, want: Any = None, compare: Any = None) -> None:
        state, actual = self.probe(key)
        if state == YES and compare is not None:
            try:
                state = _state(compare(actual, want))
            except (TypeError, ValueError):
                state = MAYBE
        if state == NO:
            hint = _install_hint(str(self.path).split('/')[-2] if '/' in self.path else '', key, str(want))
        else:
            hint = ''
        self.add(key, want if compare else '本机工具可用', actual, state,
                 note='可信本机命令' + hint)


def _python_dep(r: _Report, text: str, category: str, required: bool) -> None:
    name = category
    try:
        if not isinstance(text, str) or text.endswith(('.whl', '.tar.gz', '.zip')):
            raise ValueError
        req = PkgRequirement(text)
        name = f'{category} · {req.name}'
        if req.marker and not req.marker.evaluate():
            r.add(name, text, '当前环境的 marker 不适用', YES, False)
            return
        if req.url:
            r.unknown(name, text, '未核验直接引用的来源', required)
            return
        actual = metadata.version(req.name)
        ok = req.specifier.contains(Version(actual))
        state = MAYBE if ok and req.extras else _state(ok)
        r.add(name, text, actual, state, required,
              '本机分发元数据；未核验 extras' if req.extras else '本机分发元数据')
    except metadata.PackageNotFoundError:
        r.add(name, text, '当前解释器未安装', NO, required)
    except (ValueError, TypeError, OSError, UndefinedComparison, UndefinedEnvironmentName):
        r.unknown(category, text, '声明、marker 或本机版本无法核验', required)


def _requirements(r: _Report, text: str, category: str, required: bool) -> None:
    pending: List[str] = []
    for line in text.splitlines():
        if not pending and line.lstrip().startswith('#'):
            continue
        if line.endswith('\\'):
            pending.append(line[:-1])
            continue
        spec = re.split(r'(?<!\S)#', ''.join([*pending, line]), maxsplit=1)[0].strip()
        pending.clear()
        if spec:
            _python_dep(r, spec, category, required)
    if pending:
        r.unknown(category, ''.join(pending), '续行未结束', required)


def _python(r: _Report, text: str) -> None:
    actual = platform.python_version()
    if r.path.endswith('requirements.txt'):
        r.add('Python', '当前解释器', actual, YES)
        _requirements(r, text, '运行依赖', True)
        return
    data = tomllib.loads(text)
    project = _mapping(data.get('project', {}))
    if 'project' not in data:
        r.unknown('项目声明', '[project]', '缺少静态项目元数据')
    want = project.get('requires-python', '')
    try:
        state = _state(SpecifierSet(want).contains(Version(actual))) if isinstance(want, str) else MAYBE
    except ValueError:
        state = MAYBE
    r.add('Python', want or '当前解释器', actual, state)
    for field in _list(project.get('dynamic', [])):
        r.unknown('动态声明', field, '未执行构建后端', field != 'optional-dependencies')
    for spec in _list(project.get('dependencies', [])):
        _python_dep(r, spec, '运行依赖', True)
    build = _mapping(data.get('build-system', {}))
    if 'build-system' in data and 'requires' not in build:
        r.unknown('构建依赖', 'build-system.requires', '缺少必需字段')
    build_report = _Report(r.path, r.rows, r.probe, '仅对照当前解释器；源码构建的隔离环境需另行核验')
    for spec in _list(build.get('requires', [])):
        _python_dep(build_report, spec, '构建依赖', False)
    for key, groups in [('可选依赖', project.get('optional-dependencies', {})),
                        ('开发依赖', data.get('dependency-groups', {}))]:
        if not isinstance(groups, dict):
            r.unknown(key, key, '无法解析分组', False)
            continue
        for group, specs in groups.items():
            if not isinstance(specs, list):
                r.unknown(f'{key} · {group}', specs, '无法解析分组', False)
                continue
            for spec in specs:
                _python_dep(r, spec, f'{key} {group}', False)
    tool = _mapping(data.get('tool', {}))
    for manager, keys in [('poetry', ('dependencies', 'source')),
                          ('uv', ('sources', 'workspace', 'constraint-dependencies'))]:
        if any(k in _mapping(tool.get(manager, {})) for k in keys):
            r.unknown(manager, '额外依赖配置', '未核验工具专用的依赖或来源')


def _npm_match(actual: str, expression: str) -> bool:
    """Stable SemVer subset used by both detectors."""
    version = tuple(map(int, actual.split('.')))

    def token_matches(token: str) -> bool:
        m = re.fullmatch(r'(>=|<=|>|<|=|\^|~)?v?([0-9xX*.]+)', token)
        if not m:
            raise ValueError
        op, parts = m[1], m[2].split('.')
        if len(parts) > 3:
            raise ValueError
        numbers: List[int] = []
        for part in parts:
            if part in ('*', 'x', 'X'):
                if any(p not in ('*', 'x', 'X') for p in parts[len(numbers):]):
                    raise ValueError
                break
            if not re.fullmatch(NUM, part):
                raise ValueError
            numbers.append(int(part))
        if not numbers:
            if op not in (None, '='):
                raise ValueError
            return True
        n = len(numbers)
        lower = tuple(numbers + [0] * (3 - n))
        bump = n - 1
        if op == '^':
            bump = next((i for i, number in enumerate(numbers) if number), bump)
        elif op == '~':
            bump = min(1, bump)
        upper = lower[:bump] + (lower[bump] + 1,) + (0,) * (2 - bump)
        if op in ('~', '^') or (op in (None, '=') and n < 3):
            return lower <= version < upper
        if op == '>' and n < 3:
            return version >= upper
        if op == '<=' and n < 3:
            return version < upper
        return {None: version == lower, '=': version == lower, '<': version < lower,
                '>': version > lower, '<=': version <= lower, '>=': version >= lower}[op]

    if not isinstance(expression, str):
        raise ValueError
    results = []
    for branch in expression.split('||'):
        tokens = re.sub(r'([<>=~^])\s+(?=[0-9v])', r'\1', branch.strip()).split()
        if not tokens:
            raise ValueError
        results.append(all([token_matches(token) for token in tokens]))
    return any(results)


def _platform_matches(actual: str, want: Any) -> bool:
    items = want if isinstance(want, list) else [want]
    if not items or any(not isinstance(v, str) or not re.fullmatch(r'!?[a-z0-9_]+', v) for v in items):
        raise ValueError
    if items == ['any']:
        return True
    if 'any' in items or '!any' in items:
        raise ValueError
    return f'!{actual}' not in items and (actual in items or all(v.startswith('!') for v in items))


def _unique(pairs: Iterable[Tuple[str, Any]]) -> Dict[str, Any]:
    data = dict(pairs)
    if len(data) != len(list(pairs)):
        raise ValueError('JSON 键重复')
    return data


def _install_hint(category: str, name: str, want: str) -> str:
    cat = category.lower()
    if 'cargo' in cat or 'rust' in cat:
        return f'；安装建议：cargo add {name}{"@" + want if want and want != "（空）" else ""} (需先安装 Rust: https://rustup.rs)'
    if 'go' in cat:
        return f'；安装建议：go get {name}{"@" + want if want and want != "（空）" else ""} (需先安装 Go: https://go.dev/dl/)'
    if 'npm' in cat or 'node' in cat or 'javascript' in cat or 'typescript' in cat:
        return f'；安装建议：npm install {name}{"@" + want if want and want != "（空）" else ""} (或 yarn/pnpm add)'
    if 'pip' in cat or 'python' in cat:
        return f'；安装建议：pip install {name}{"==" + want if want and want != "（空）" else ""} (或 pipx/uv/pipx install)'
    return ''


def _node(r: _Report, text: str) -> None:
    def reject_constant(value: str) -> None:
        raise ValueError(f'JSON 不允许 {value}')

    data = _mapping(json.loads(text, object_pairs_hook=_unique, parse_constant=reject_constant))
    engines = _mapping(data.get('engines', {}))
    r.tool('node', engines.get('node'), _npm_match if 'node' in engines else None)
    for name, want in engines.items():
        if name != 'node':
            r.unknown(f'engines.{name}', want, '不探测清单指定的命令')
    for i, key in enumerate(('os', 'cpu')):
        if key in data:
            state, actual = r.probe('node-platform')
            if state == YES:
                actual = actual.split()[i]
                try:
                    state = _state(_platform_matches(actual, data[key]))
                except ValueError:
                    state = MAYBE
            else:
                state = MAYBE
            r.add(key, data[key], actual, state, note='本机 Node 平台')
    optional = _mapping(data.get('optionalDependencies', {}))
    peers = _mapping(data.get('peerDependenciesMeta', {}))
    for category in ('dependencies', 'devDependencies', 'optionalDependencies', 'peerDependencies'):
        for name, want in _mapping(data.get(category, {})).items():
            if category == 'dependencies' and name in optional:
                continue
            required = category == 'dependencies' or (category == 'peerDependencies' and
                                                       _mapping(peers.get(name, {})).get('optional') is not True)
            r.unknown(f'{category} · {name}', want, NO_INSTALL, required)
    for field in ('workspaces', 'libc', 'bundledDependencies', 'bundleDependencies', 'packageManager', 'devEngines'):
        if field in data:
            r.unknown(field, data[field], '未核验此声明', field != 'devEngines')


def _at_least(actual: str, minimum: str) -> bool:
    if not isinstance(minimum, str) or not re.fullmatch(RELEASE, minimum):
        raise ValueError
    return Version(actual) >= Version(minimum)


def _cargo(r: _Report, text: str) -> None:
    data = tomllib.loads(text)
    package = _mapping(data.get('package', {}))
    if not package or 'workspace' in data:
        r.unknown('Cargo 项目', '独立静态 package', '缺少包声明或工作区继承尚未核验')
    r.tool('cargo')
    r.tool('rustc', package.get('rust-version'), _at_least if 'rust-version' in package else None)
    if 'edition' in package:
        floor = _EDITION_FLOOR.get(str(package['edition']))
        if floor:
            r.tool('rustc', floor, _at_least)
        else:
            r.unknown('edition', package['edition'], '未知或继承的 Rust edition')
    default_features = _mapping(data.get('features', {})).get('default')

    def deps(section: Dict[str, Any], prefix: str = '') -> None:
        for key in ('dependencies', 'build-dependencies', 'dev-dependencies'):
            for name, want in _mapping(section.get(key, {})).items():
                optional = isinstance(want, dict) and want.get('optional') is True
                required = key != 'dev-dependencies' and (not optional or bool(default_features))
                r.unknown(f'{prefix}{key} · {name}', want, NO_INSTALL, required)

    deps(data)
    for condition, section in _mapping(data.get('target', {})).items():
        deps(_mapping(section), f'target {condition} ')
    for key in ('patch', 'replace', 'cargo-features'):
        if key in data:
            r.unknown(key, data[key], '未核验 Cargo 扩展声明')


def _go(r: _Report, text: str) -> None:
    module = minimum = None
    block = False
    for line in text.splitlines():
        line = line.partition('//')[0].strip()
        if not line:
            continue
        fields = line.split()
        if line == ')' and block:
            block = False
        elif not block and fields == ['require', '(']:
            block = True
        elif not block and fields[0] == 'module' and len(fields) == 2 and not module and re.fullmatch(r'[\w./~+-]+', fields[1], re.ASCII):
            module = fields[1]
        elif not block and fields[0] == 'go' and len(fields) == 2 and minimum is None:
            minimum = fields[1]
        elif (block and len(fields) == 2) or (not block and fields[0] == 'require' and len(fields) == 3):
            name, version = fields[-2:]
            r.unknown('require · ' + name, version, NO_INSTALL)
        else:
            r.unknown('go.mod 指令', line, '未解析此指令')
    if not module or block:
        raise ValueError('缺少 module 或 require 块未闭合')
    r.tool('go', minimum if minimum is not None else '1.16', _at_least)


LEGACY_PARSERS = {'pyproject.toml': _python, 'requirements.txt': _python,
                  'package.json': _node, 'Cargo.toml': _cargo, 'go.mod': _go}
LEGACY_LOCKS = {'package-lock.json': _node, 'npm-shrinkwrap.json': _node, 'yarn.lock': _node,
               'pnpm-lock.yaml': _node, 'bun.lock': _node, 'bun.lockb': _node, 'Cargo.lock': _cargo,
               'go.sum': _go, 'poetry.lock': _python, 'uv.lock': _python}
LEGACY_SOURCES = {ext: parser for parser, exts in [
    (_python, 'py pyw pyx ipynb'),
    (_node, 'js mjs cjs ts tsx jsx cts mts vue svelte html htm'),
    (_cargo, 'rs'), (_go, 'go'),
] for ext in exts.split()}


def legacy_analyze(files: Dict[str, str], paths: List[str], complete: bool) -> Tuple[List[Dict[str, Any]], str]:
    """Old row-based analyzer. Kept only for the pre-task-7 report path."""
    rows: List[Dict[str, Any]] = []
    probe = cache(_probe)
    all_paths = sorted(set(paths).union(files))
    covered = {(PurePosixPath(p).parent, LEGACY_PARSERS[PurePosixPath(p).name]) for p in all_paths
               if PurePosixPath(p).name in LEGACY_PARSERS}
    unmatched = set()
    for path in all_paths:
        p = PurePosixPath(path)
        r = _Report(path, rows, probe)
        parser = LEGACY_PARSERS.get(p.name)
        if parser:
            if path not in files:
                r.unknown('清单内容', '读取完整清单', '仅取得路径')
                continue
            try:
                parser(r, files[path])
            except (ValueError, TypeError, RecursionError) as exc:
                r.unknown('清单解析', '有效且受支持的声明', type(exc).__name__ + '：' + str(exc)[:160])
            continue
        if p.name in LEGACY_LOCKS:
            r.add('锁文件', '仓库中记录锁文件', '存在，不证明已安装', YES, False)
            if (p.parent, LEGACY_LOCKS[p.name]) not in covered:
                r.unknown('锁文件配套清单', '同目录的项目清单', '未识别')
            continue
        ext = p.suffix.lower().lstrip('.')
        if p.name in {'requirements-dev.txt', 'requirements-test.txt', 'requirements-docs.txt'}:
            if path not in files:
                r.unknown('开发依赖', p.name, '仅取得路径', False)
            else:
                _requirements(r, files[path], '开发依赖', False)
            if not any((d, _python) in covered for d in p.parents):
                r.unknown('项目清单', '运行要求', '只识别出开发依赖')
        elif (p.name in OTHER_MANIFEST or p.name.startswith(('Dockerfile.', 'requirements-')) or
                ext in {'csproj', 'fsproj', 'sln', 'gemspec', 'cabal'}):
            r.unknown('其他项目清单', p.name, '未分析此清单')
        elif ext in OTHER_SOURCE or (ext in LEGACY_SOURCES and not any((d, LEGACY_SOURCES[ext]) in covered for d in p.parents)):
            key = (p.parent, LEGACY_SOURCES.get(ext, ext))
            if key not in unmatched:
                r.unknown('未覆盖源码', p.name, '未识别相应的项目要求')
                unmatched.add(key)
    if not complete:
        _Report('仓库目录树', rows, probe).unknown('覆盖范围', '完整目录树和清单', '仅取得部分证据')
    required = {r['state'] for r in rows if r['required']}
    if NO in required:
        return rows, '当前环境不满足'
    if MAYBE in required:
        return rows, '无法确认'
    return rows, '已声明要求满足，未实际启动' if covered else '未识别出可运行程序'
