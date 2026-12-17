"""Dockerfile, CI matrix and build-tool requirements."""
from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Dict, List, Optional, Set, Tuple

from ..contracts import (
    Evidence, HARD, Origin, RECOMMENDED, Requirement, Status, ValueType,
)

_IMAGE_KEYS = {
    'python': 'python', 'node': 'node', 'rust': 'rustc',
    'golang': 'go', 'go': 'go',
}
_VERSION = re.compile(r'(\d+(?:\.\d+){0,2})')


def _add(out: List[Requirement], path: str, line: int, text: str, key: str,
         minimum: str, *, scope: str = 'run', hardness: str = HARD) -> None:
    out.append(Requirement(
        id=f'ci.{scope}.{key}',
        category='runtime',
        key=key,
        minimum=minimum,
        recommended=None,
        value_type=ValueType.SEMVER if key != 'python' else ValueType.PYTHON_VERSION,
        unit=None,
        origin=Origin.DECLARED,
        source=f'{path}:detected',
        dimension='runtime',
        hardness=hardness,
        scope=scope,
        evidence=Evidence(source='container_ci', grade='A', path=path, line=line,
                          quote=text.strip()[:200]),
    ))


def detect_other_manifests(files: Dict[str, str], paths: List[str], *,
                           external_refs: Optional[List[Dict[str, str]]] = None,
                           external_workflows: Optional[Dict[str, str]] = None
                           ) -> List[Requirement]:
    """Extract explicit versions from containers, CI matrices and build files.

    ``external_refs`` (when given) collects one record per unresolved reference
    to an external reusable workflow: ``{path, url, reason}``.  The scan writes
    into the caller's list, so it must be fresh per report.
    ``external_workflows`` maps an external reusable-workflow target
    (``owner/repo/.github/workflows/x.yml@ref``) to its already-fetched text;
    targets present there are read instead of reported as unread.
    """
    fetched = external_workflows if external_workflows is not None else {}
    out: List[Requirement] = []
    for path in sorted(set(paths).union(files)):
        text = files.get(path)
        if text is None:
            continue
        name = PurePosixPath(path).name
        normalized = str(path).replace('\\', '/')
        if name.startswith('Dockerfile') or name == 'docker-compose.yml':
            for number, line in enumerate(text.splitlines(), 1):
                match = re.match(r'\s*FROM\s+([^\s:]+):([^\s]+)', line, re.IGNORECASE)
                if not match:
                    continue
                key = _IMAGE_KEYS.get(match.group(1).lower())
                version = _VERSION.search(match.group(2))
                if key and version:
                    _add(out, path, number, line, key, version.group(1))
        elif normalized.startswith('.github/workflows/') and PurePosixPath(path).suffix.lower() in {'.yml', '.yaml'}:
            _ci_workflow(text, path, out, files, external_refs, fetched)
        elif name == 'CMakeLists.txt':
            for number, line in enumerate(text.splitlines(), 1):
                match = re.search(r'cmake_minimum_required\s*\(\s*VERSION\s+([\d.]+)', line, re.IGNORECASE)
                if match:
                    # A CMakeLists.txt is often a secondary build path (a Swift package
                    # ships one for distribution); missing CMake must not fail the project.
                    _add(out, path, number, line, 'cmake', match.group(1), scope='build',
                         hardness=RECOMMENDED)
        elif name == 'Package.swift':
            for number, line in enumerate(text.splitlines(), 1):
                match = re.search(r'swift-tools-version\s*:\s*([\d.]+)', line)
                if match:
                    _add(out, path, number, line, 'swift', match.group(1), scope='build')
        elif name == 'devcontainer.json':
            _devcontainer(text, path, out)
        elif name == 'global.json':
            _global_json(text, path, out)
        elif name == 'gradle-wrapper.properties':
            _gradle_wrapper(text, path, out)
        elif name in ('deno.json', 'deno.jsonc'):
            # A Deno project has its own runtime: nothing else can run its entry points.
            _add(out, path, 1, 'deno.json', 'deno', '')
        elif name.endswith('.rockspec'):
            _rockspec(text, path, out)
        elif name == 'stack.yaml':
            _add(out, path, 1, 'resolver: 见文件', 'stack', '', scope='build',
                 hardness=RECOMMENDED)
    return out


_DC_IMAGE = re.compile(r'/(?:devcontainers|vscode-dev-containers)/([a-z0-9-]+)(?::([0-9][\w.-]*))?$')
_DC_FEATURE = re.compile(r'/features/([a-z0-9-]+)(?::[^/]+)?$')
_DC_NAMES = {
    'python': 'python', 'javascript-node': 'node', 'typescript-node': 'node',
    'node': 'node', 'ruby': 'ruby', 'rust': 'rustc', 'go': 'go', 'java': 'java',
    'dotnet': 'dotnet', 'php': 'php',
}


def _version_key(text: str) -> tuple:
    return tuple(int(part) for part in text.split('.') if part.isdigit())


def _global_json(text: str, path: str, out: List[Requirement]) -> None:
    """`global.json` pins the .NET SDK a build expects."""
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return
    sdk = data.get('sdk') if isinstance(data, dict) else None
    version = sdk.get('version') if isinstance(sdk, dict) else None
    if isinstance(version, str) and version.strip():
        _add(out, path, 1, f'"version": "{version}"', 'dotnet', version.strip(),
             scope='build', hardness=RECOMMENDED)


def _gradle_wrapper(text: str, path: str, out: List[Requirement]) -> None:
    match = re.search(r'distributionUrl=.*?gradle-([\d.]+)-(?:bin|all)\.zip', text)
    if match:
        _add(out, path, 1, match.group(0).strip(), 'gradle', match.group(1),
             scope='build', hardness=RECOMMENDED)


_ROCKSPEC_LUA = re.compile(r'["\']lua\s*(>=|~>|==|>)?\s*([\d.]+)', re.IGNORECASE)


def _rockspec(text: str, path: str, out: List[Requirement]) -> None:
    """A Lua rock runs on the interpreter: the version is a real runtime floor."""
    match = _ROCKSPEC_LUA.search(text)
    if match:
        operator = '>=' if match.group(1) in (None, '>', '>=') else match.group(1)
        _add(out, path, 1, match.group(0), 'lua', operator + match.group(2),
             scope='build', hardness=RECOMMENDED)
        return
    _add(out, path, 1, 'rockspec', 'lua', '', scope='build', hardness=RECOMMENDED)


def _tag_version(tag: str):
    """Pick the toolchain number out of a devcontainer image tag.

    `python:3.12-bookworm` starts with the version, while the Node images use
    `<image-major>-<node>-<distro>` (`javascript-node:4-24-trixie`); reading the
    first group there would report Node 4.
    """
    groups = tag.split('-')
    if len(groups) >= 3 and groups[0].isdigit() and groups[1].isdigit():
        return _VERSION.search(groups[1])
    return _VERSION.search(tag)


def _devcontainer(text: str, path: str, out: List[Requirement]) -> None:
    """Read the toolchain the project's dev container is built on.

    This is a recommendation for developers, not a hard requirement: the image is a
    convenience environment, so its versions live in the build column.
    """
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return
    if not isinstance(data, dict):
        return
    image = data.get('image')
    if isinstance(image, str):
        match = _DC_IMAGE.search(image.strip())
        if match and match.group(1) in _DC_NAMES and match.group(2):
            version = _tag_version(match.group(2))
            if version:
                _add(out, path, 1, image, _DC_NAMES[match.group(1)], version.group(1),
                     scope='build', hardness=RECOMMENDED)
        features = data.get('features')
        if not isinstance(features, dict):
            features = {}
        for reference, options in features.items():
            match = _DC_FEATURE.search(str(reference))
            key = _DC_NAMES.get(match.group(1)) if match else None
            version = options.get('version') if isinstance(options, dict) else None
            if not key or not isinstance(version, str):
                continue
            number = _VERSION.search(version)
            if number:
                _add(out, path, 1, f'{reference} version={version}', key, number.group(1),
                     scope='build', hardness=RECOMMENDED)


# --- GitHub Actions workflows -------------------------------------------

_CI_VERSION_KEY = re.compile(r'\b(python|node|go)-version\s*:\s*(.+)')
_CI_VERSION_FILE = re.compile(r'\b(python|node|go)-version-file\s*:\s*(\S+)')
_CI_USES = re.compile(r'(?:^|\s)uses:\s*(\S+)')
_CI_USES_VALUE = re.compile(r'(?:^|\s)uses:\s*(.+?)\s*(?:#.*)?$')
_MATRIX_REF = re.compile(r'\$\{\{\s*matrix\.([\w.-]+)')
_ENV_REF = re.compile(r'\$\{\{\s*env\.([\w.-]+)')
_CI_CHECKOUT_USES = re.compile(r'uses:\s*actions/checkout\b')
_ENV_NAME = r'[A-Za-z_][A-Za-z0-9_]*'
_CI_FALLBACK = re.compile(r"\|\|\s*'([^']+)'")
_VERSION_TOKEN = re.compile(r'v?(\d+(?:\.\d+){0,3})')
_FLOW_INCLUDE = re.compile(r'-\s*\{(.+)\}\s*$')
_FLOW_PAIR = re.compile(r"([\w.-]+)\s*:\s*('[^']*'|\"[^\"]*\"|[^,}]+)")
# `owner/repo/.github/workflows/x.yml@ref`: a reusable workflow in another
# repository. Groups: (owner/repo, /.github/workflows/x.yml, ref).
_EXTERNAL_TARGET = re.compile(
    r'^([A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9_.-]{1,100})'
    r'(/\.github/workflows/[^@]+)@(.+)$')
# Shell assignments inside a composite action's `run:` block that pin a
# toolchain version (`PYTHON_VERSION=3.11.4 make build`).
_RUN_VERSION_CONST = re.compile(
    r'\b(PYTHON|NODE|GO|RUST|JAVA|DOTNET|RUBY|DART)_VERSION\s*=\s*["\']?(\d+(?:\.\d+){0,3})')
_CONST_KEYS = {'PYTHON': 'python', 'NODE': 'node', 'GO': 'go', 'RUST': 'rustc',
               'JAVA': 'java', 'DOTNET': 'dotnet', 'RUBY': 'ruby', 'DART': 'dart'}
# The remote-installer idiom: `curl -fsSL https://... | sh`. No version can be
# read from it, but it deserves an honest unknown rather than silence.
_REMOTE_INSTALLER = re.compile(r'\b(?:curl|wget)\b[^\n|]*\|\s*(?:sudo\s+)?(?:ba|z|da)?sh\b')


def parse_external_target(target: str) -> Optional[Tuple[str, str, str]]:
    """(owner/repo, workflow_path, ref) of an external reusable-workflow target."""
    match = _EXTERNAL_TARGET.match(target)
    if match is None:
        return None
    return match.group(1), match.group(2), match.group(3)


def _external_url(owner_repo: str, workflow_path: str, ref: str) -> str:
    return f'https://github.com/{owner_repo}/blob/{ref}{workflow_path}'


def external_workflow_targets(files: Dict[str, str]) -> List[str]:
    """Distinct external reusable-workflow targets the snapshot references."""
    targets: List[str] = []
    for path, text in sorted(files.items()):
        normalized = str(path).replace('\\', '/')
        if not (normalized.startswith('.github/workflows/')
                and PurePosixPath(path).suffix.lower() in {'.yml', '.yaml'}):
            continue
        for line in text.splitlines():
            match = _CI_USES_VALUE.search(line)
            if not match:
                continue
            target = _clean_value(match.group(1))
            if parse_external_target(target) is not None and target not in targets:
                targets.append(target)
    return targets


def _record_ref(refs: Optional[List[Dict[str, str]]], path: str, target: str,
                reason: str, url: str) -> None:
    """Remember one unresolved external reference for the report diagnostics."""
    if refs is None:
        return
    record = {'path': path, 'url': url, 'reason': reason}
    if record not in refs:
        refs.append(record)


def _docker_uses(target: str, path: str, number: int, line: str,
                 out: List[Requirement]) -> None:
    """`uses: docker://image:tag` names the container a step runs in."""
    match = re.match(r'([^\s:]+)(?::(\S+))?', target[len('docker://'):])
    if match is None:
        return
    key = _IMAGE_KEYS.get(match.group(1).lower())
    if key is None:
        return
    version = _VERSION.search(match.group(2) or '')
    if version:
        _add(out, path, number, line, key, version.group(1),
             scope='build', hardness=RECOMMENDED)


def _unresolved_reason(tool: str, value: str, variables: Dict[str, List[str]],
                       unreliable: bool, env_values: Dict[str, List[str]]) -> str:
    """Why a `${{ ... }}` version could not be read statically; names the blocker.

    Reliable matrix values that are not version numbers are listed verbatim
    (`lts/*`、`latest`), so the reader sees the actual cause; an unreliable
    matrix (`exclude:`) keeps the generic reason because the surviving values
    cannot be known.
    """
    cap = 4
    ref = _MATRIX_REF.search(value)
    if ref is not None and not unreliable:
        values = [v for v in variables.get(ref.group(1), []) if v]
        if values:
            shown = '、'.join(values[:cap]) + (' 等' if len(values) > cap else '')
            return (f'{tool} 版本由 CI matrix 变量 {ref.group(1)} 定义'
                    f'（{shown} 非静态版本号），无法静态解析')
        return f'{tool} 版本由 CI matrix 变量 {ref.group(1)} 定义，无法静态解析'
    env_ref = _ENV_REF.search(value)
    if env_ref is not None and not unreliable:
        values = [v for v in env_values.get(env_ref.group(1), []) if v]
        if len(values) > 1:
            shown = '、'.join(values[:cap]) + (' 等' if len(values) > cap else '')
            return (f'{tool} 版本由 env 变量 {env_ref.group(1)} 的多个定义决定'
                    f'（{shown}），无法静态解析')
        return f'{tool} 版本由 env 变量 {env_ref.group(1)} 定义，无法静态解析'
    return f'{tool} 版本由 CI matrix 变量或工作流输入定义，无法静态解析'


def _ci_workflow(text: str, path: str, out: List[Requirement],
                 files: Dict[str, str], refs: Optional[List[Dict[str, str]]],
                 fetched: Dict[str, str]) -> None:
    """Read toolchain versions, matrix variables and external workflow reuse."""
    _scan_ci(text, path, out, files, set(), 0, refs, fetched)


def _scan_ci(text: str, path: str, out: List[Requirement],
             files: Dict[str, str], visited: Set[str], depth: int,
             refs: Optional[List[Dict[str, str]]], fetched: Dict[str, str],
             is_action: bool = False, suppress_unknown: bool = False) -> None:
    """Line-based reader for GitHub workflow and composite-action files.

    ``is_action`` additionally reads toolchain pins from `run:` blocks.
    ``suppress_unknown`` (a fetched external workflow was read only for the
    positive facts it carries) drops unknown rows; nested external references
    still land in ``refs``.
    """
    variables, unreliable = _collect_matrix(text)
    env_values = _collect_env(text)
    checkout_paths = _collect_checkout_paths(text)
    used = set()

    def unknown(line_number: int, line_text: str, key: str, reason: str,
                *, external: bool = False) -> None:
        if not suppress_unknown:
            _add_unknown(out, path, line_number, line_text, key, reason, external=external)

    const_found = False
    installer_found = False
    for number, line in enumerate(text.splitlines(), 1):
        if is_action:
            const = _RUN_VERSION_CONST.search(line)
            if const:
                const_found = True
                _add(out, path, number, line, _CONST_KEYS[const.group(1)],
                     const.group(2), hardness=RECOMMENDED)
                continue
            if not installer_found and _REMOTE_INSTALLER.search(line):
                installer_found = True
                continue
        match = _CI_VERSION_FILE.search(line)
        if match:
            tool, target = match.group(1), _clean_value(match.group(2))
            body = files.get(target)
            if body is None:
                # The file may sit behind a checkout directory prefix
                # (`path: mirror` + `node-version-file: mirror/.nvmrc`).
                for prefix in checkout_paths:
                    if target == prefix or target.startswith(prefix + '/'):
                        candidate = target[len(prefix):].lstrip('/')
                        if candidate and candidate in files:
                            body = files[candidate]
                            target = candidate
                            break
            if body is None:
                unknown(number, line, f'{tool}-version-file',
                        f'{tool} 版本文件 {target} 未包含在本次读取的源码中，无法读取版本')
                continue
            version = _version_from_file(PurePosixPath(target).name, body)
            if not version:
                unknown(number, line, f'{tool}-version-file',
                        f'{tool} 版本文件 {target} 中未识别到版本号')
                continue
            _add(out, path, number, line, tool, version, hardness=RECOMMENDED)
            continue
        match = _CI_VERSION_KEY.search(line)
        if match:
            tool, value = match.group(1), match.group(2).strip()
            if '${{' in value:
                version = _resolve_expression(value, variables, unreliable, env_values)
                if version:
                    _add(out, path, number, line, tool, version, hardness=RECOMMENDED)
                else:
                    unknown(number, line, f'{tool}-version',
                            _unresolved_reason(tool, value, variables, unreliable,
                                               env_values))
                continue
            # A matrix line may list several targets; the highest one is the
            # version the suite is actually exercised on.
            numbers = [v.rstrip('.') for v in re.findall(r'\d+(?:\.\d+)*\.?', value)]
            if numbers:
                _add(out, path, number, line, tool, max(numbers, key=_version_key),
                     hardness=RECOMMENDED)
            continue
        match = _CI_USES_VALUE.search(line)
        if match:
            target = _clean_value(match.group(1))
            if target in used:
                continue
            if target.startswith('./'):
                if target.startswith('./.github/workflows/'):
                    # Local reusable workflow: its file was already scanned.
                    continue
                used.add(target)
                action_dir = target[2:]
                body = None
                action_path = ''
                for candidate in (action_dir + '/action.yml', action_dir + '/action.yaml'):
                    if candidate in files:
                        body, action_path = files[candidate], candidate
                        break
                if body is None:
                    unknown(number, line, f'uses {target}',
                            f'复合 action {target} 的定义文件（action.yml）未包含在'
                            f'本次读取的源码中，无法读取')
                    continue
                if target in visited:
                    # Already read elsewhere in this workflow: its rows (if any)
                    # are in the report; re-references carry nothing new.
                    continue
                if depth >= 3:
                    used.add(target)
                    unknown(number, line, f'uses {target}',
                            f'复合 action {target} 嵌套过深，未继续读取')
                    continue
                visited.add(target)
                # A composite action may carry its own setup-* steps; its
                # action.yml is part of the snapshot, so read it like a workflow.
                _scan_ci(body, action_path, out, files, visited, depth + 1, refs,
                         fetched, is_action=True)
                continue
            if target.startswith('docker://'):
                used.add(target)
                _docker_uses(target, path, number, line, out)
                continue
            if target.startswith('$'):
                # `${{ ... }}/.github/workflows/x.yml` or a mangled placeholder:
                # the reference target itself cannot be assembled statically.
                used.add(target)
                reason = f'uses 引用由表达式拼接（{target}），引用目标无法静态解析'
                unknown(number, line, f'uses {target}', reason)
                _record_ref(refs, path, target, reason, '')
                continue
            parsed = parse_external_target(target)
            if parsed is not None:
                used.add(target)
                if target in fetched:
                    if target not in visited and depth < 3:
                        visited.add(target)
                        # The workflow text was fetched by the caller; read it
                        # for the positive facts, without letting its own gaps
                        # cost this repository an unknown.
                        _scan_ci(fetched[target], f'external:{target}', out, files,
                                 visited, depth + 1, refs, fetched,
                                 suppress_unknown=True)
                    continue
                owner_repo, workflow_path, ref = parsed
                url = _external_url(owner_repo, workflow_path, ref)
                if suppress_unknown:
                    _record_ref(refs, path, target, '嵌套外部引用未继续读取', url)
                    continue
                unknown(number, line, f'uses {target}',
                        f'版本要求由外部仓库的复用工作流 {target} 定义，'
                        f'外部工作流未读取（{url}），无法判定',
                        external=True)
                _record_ref(refs, path, target, '外部复用工作流未读取', url)
                continue
            if '/.github/workflows/' in target:
                used.add(target)
                reason = (f'复用工作流引用 {target} 的格式无法解析'
                          f'（缺少所有者或 @ref）')
                unknown(number, line, f'uses {target}', reason)
                _record_ref(refs, path, target, reason, '')
                continue
            # A plain remote action (`actions/checkout@v4`): no version row.
    if is_action and installer_found and not const_found:
        unknown(1, 'run: 远程安装脚本', 'ci-installer',
                'run 步骤通过 curl/wget 执行远程安装脚本，'
                '其安装的工具与版本无法静态解析')


def _clean_value(text: str) -> str:
    """Strip YAML quotes and decorations from one matrix entry."""
    return text.strip().strip('\'"').strip()


def _split_values(text: str) -> List[str]:
    """`[a, b]` becomes a list; a bare scalar stays one entry."""
    text = text.strip()
    if text.startswith('[') and text.endswith(']'):
        return [_clean_value(item) for item in text[1:-1].split(',') if _clean_value(item)]
    return [_clean_value(text)] if _clean_value(text) else []


def _version_token(text: str) -> str:
    match = _VERSION_TOKEN.search(str(text))
    return match.group(1) if match else ''


def _collect_matrix(text: str):
    """Variables defined in `strategy.matrix` blocks.

    Returns ``(variables, unreliable)``. `include:` items add values;
    `exclude:`, dynamic expressions or block-style lists that were not fully
    understood set ``unreliable`` so the caller reports an unknown instead of
    guessing a version that may not be in the tested set.
    """
    variables: Dict[str, List[str]] = {}
    unreliable = False
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        head = re.match(r'(\s*)matrix:\s*(?:#.*)?$', lines[index])
        if not head:
            index += 1
            continue
        indent = len(head.group(1))
        index += 1
        child_indent = None
        section = ''  # '' | 'include' | 'block:<name>'
        while index < len(lines):
            line = lines[index]
            if not line.strip() or line.lstrip().startswith('#'):
                index += 1
                continue
            current = len(line) - len(line.lstrip())
            if current <= indent:
                break
            if child_indent is None or current < child_indent:
                child_indent = current
                section = ''
            content = line.strip()
            if section.startswith('block:'):
                item = re.match(r'-\s+(.+)$', content)
                if item:
                    variables.setdefault(section[6:], []).append(_clean_value(item.group(1)))
                    index += 1
                    continue
                section = ''
            item = re.match(r'-\s+([\w.-]+)\s*:\s*(.+)$', content) if section == 'include' else None
            if section == 'include' and item is None:
                # Flow-style include entry: `- {name: X, python: '3.15', os: y}`.
                flow = _FLOW_INCLUDE.match(content)
                if flow:
                    for name, value in _FLOW_PAIR.findall(flow.group(1)):
                        variables.setdefault(name, []).append(_clean_value(value))
                    index += 1
                    continue
            field = re.match(r'([\w.-]+)\s*:\s*(.*)$', content)
            if section == 'include' and item:
                variables.setdefault(item.group(1), []).append(_clean_value(item.group(2)))
            elif field:
                name, value = field.group(1), field.group(2)
                if current == child_indent:
                    section = ''
                    if name == 'include':
                        section = 'include'
                    elif name == 'exclude':
                        # Excluded combinations may remove the highest entry.
                        unreliable = True
                    elif value == '':
                        section = 'block:' + name
                    elif '${{' in value:
                        unreliable = True
                    else:
                        variables.setdefault(name, []).extend(_split_values(value))
                elif section == 'include':
                    # A deeper `key: value` line continues an include entry.
                    variables.setdefault(name, []).extend(_split_values(value))
            index += 1
    return variables, unreliable


def _collect_env(text: str) -> Dict[str, List[str]]:
    """Values defined under `env:` blocks anywhere in the file.

    A name redefined in several scopes keeps every distinct value; callers
    only trust names with a single unambiguous, non-dynamic value.
    """
    values: Dict[str, List[str]] = {}
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not re.match(r'\s*env:\s*(?:#.*)?$', line):
            continue
        indent = len(line) - len(line.lstrip())
        for follow in lines[index + 1:]:
            if not follow.strip() or follow.lstrip().startswith('#'):
                continue
            if len(follow) - len(follow.lstrip()) <= indent:
                break
            pair = re.match(rf'({_ENV_NAME})\s*:\s*(.+?)\s*$', follow.strip())
            if pair:
                name = pair.group(1)
                value = _clean_value(pair.group(2))
                bucket = values.setdefault(name, [])
                if value and value not in bucket:
                    bucket.append(value)
    return values


def _collect_checkout_paths(text: str) -> List[str]:
    """`path:` targets of `actions/checkout` steps in the file.

    A workflow may check out the repository (or another ref) into a
    subdirectory and then reference version files relative to it, e.g.
    `node-version-file: mirror/.nvmrc` after `path: mirror`.
    """
    found: List[str] = []
    lines = text.splitlines()
    for index, line in enumerate(lines):
        if not _CI_CHECKOUT_USES.search(line):
            continue
        # The step block belongs to the enclosing `- ` item, whose dash may sit
        # at a shallower indent than the `uses:` line itself.
        step_indent = len(line) - len(line.lstrip())
        for back in range(index, -1, -1):
            dash = re.match(r'(\s*)-\s', lines[back])
            if dash and len(dash.group(1)) <= step_indent:
                step_indent = len(dash.group(1))
                break
        for follow in lines[index + 1:]:
            if not follow.strip() or follow.lstrip().startswith('#'):
                continue
            if len(follow) - len(follow.lstrip()) <= step_indent:
                break
            if _CI_USES.search(follow) or re.match(r'\s*(run|shell)\s*:', follow):
                break
            match = re.match(r'\s*path:\s*(\S+)', follow)
            if match:
                value = _clean_value(match.group(1))
                if value and '${{' not in value and value not in found:
                    found.append(value.rstrip('/'))
                break
    return found


def _resolve_expression(value: str, variables: Dict[str, List[str]], unreliable: bool,
                        env_values: Dict[str, List[str]]) -> str:
    """Best static reading of a `${{ ... }}` version expression, or ''."""
    ref = _MATRIX_REF.search(value)
    fallback = _CI_FALLBACK.search(value)
    if ref and not unreliable:
        versions = [v for v in (_version_token(x) for x in variables.get(ref.group(1), [])) if v]
        if versions:
            return max(versions, key=_version_key)
    env_ref = _ENV_REF.search(value)
    if env_ref and (ref is None or unreliable or not variables.get(ref.group(1))):
        values = env_values.get(env_ref.group(1), [])
        if len(values) == 1 and '${{' not in values[0]:
            token = _version_token(values[0])
            if token:
                return token
    if fallback and (ref is None or unreliable or not variables.get(ref.group(1))):
        return _version_token(fallback.group(1))
    return ''


def _version_from_file(name: str, text: str) -> str:
    """Read a toolchain version out of a `-version-file` target."""
    if name == 'go.mod':
        match = re.search(r'^\s*go\s+(\d+(?:\.\d+){0,2})', text, re.MULTILINE)
        return match.group(1) if match else ''
    if name == 'pyproject.toml':
        # setup-python reads `requires-python`, never the project's own version.
        match = re.search(r'^\s*requires-python\s*=\s*["\']([^"\']+)["\']', text, re.MULTILINE)
        return match.group(1) if match else ''
    return _version_token(text)


def _add_unknown(out: List[Requirement], path: str, line: int, text: str, key: str,
                 reason: str, *, external: bool = False) -> None:
    """A CI fact this reader cannot resolve: shown as 无法判断, never silent.

    References to external reusable workflows carry the ``ci.external.`` id
    prefix so the engine can scope them separately from parse-level unknowns:
    a project that declares its toolchain locally demotes them, a project that
    does not keeps them unknown with the URL in the reason.
    """
    prefix = 'ci.external.' if external else 'ci.coverage.'
    out.append(Requirement(
        id=f'{prefix}{re.sub(r"[^A-Za-z0-9_.-]+", "-", key).strip("-") or "item"}',
        category='coverage',
        key=key,
        minimum='',
        recommended=None,
        value_type=ValueType.ENUM,
        unit=None,
        origin=Origin.DECLARED,
        source=f'{path}:detected',
        dimension='coverage',
        hardness=RECOMMENDED,
        scope='run',
        evidence=Evidence(source='container_ci', grade='B', path=path, line=line,
                          quote=text.strip()[:200]),
        preset_status=Status.UNKNOWN,
        preset_actual=reason,
    ))

