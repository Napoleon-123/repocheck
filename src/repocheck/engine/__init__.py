"""Pure judgment engine.

Inputs are a repository snapshot and a :class:`MachineProfile`; the engine
never probes the machine and never executes repository code.
"""
from __future__ import annotations

import re
from dataclasses import replace
from pathlib import PurePosixPath
from typing import Any, Dict, List, Optional, Tuple

from ..contracts import (
    AssessmentReport, ComparisonItem, Diagnostics, Evidence, LocalEnvironment,
    HARD, MachineProfile, Origin, RECOMMENDED, RepoSnapshot, Requirement, Status,
    profile_to_local,
)
from ..detect.docs import detect_doc_requirements
from ..detect.ecosystems import detect_ecosystems
from ..detect.manifests import analyze
from ..detect.other_manifests import detect_other_manifests
from ..detect.profile import classify, has_prebuilt
from ..detect.runtime_hints import detect_runtime_hints
from .compare import (
    _compare_number, _compare_python_package, _compare_python_version,
    _compare_semver, compare,
)
from .summary import summarize
from ..contracts import overall_label

__all__ = [
    'compare', 'summarize', 'overall_label', 'collect_to_install',
    'install_command', 'build_assessment_report',
    '_compare_python_version', '_compare_python_package', '_compare_semver',
    '_compare_number',
]


def install_command(ecosystem: str, name: str, spec: str) -> str:
    """Render a safe, human-readable install command for one dependency."""
    spec = (spec or '').strip()
    if ecosystem == 'pip':
        if not spec:
            return f'pip install {name}'
        if spec[0] in '<>=!~':
            return f"pip install '{name}{spec}'"
        return f'pip install {name}=={spec}'
    if ecosystem == 'npm':
        return f'npm install {name}{"@" + spec if spec else ""}'
    if ecosystem == 'cargo':
        return f'cargo add {name}{"@" + spec if spec else ""}'
    if ecosystem == 'go':
        version = spec if spec.startswith('v') else ('v' + spec if spec else '')
        return f'go get {name}{"@" + version if version else ""}'
    return f'安装 {name}{" " + spec if spec else ""}'


def _infer_ecosystem(req: Requirement) -> str:
    if req.ecosystem:
        return req.ecosystem
    source = (req.source or '').lower()
    for name in ('pip', 'npm', 'cargo', 'go'):
        if name in source or name in req.id.lower():
            return name
    return 'pip' if req.category == 'package' else 'unknown'


def _installed_versions(machine: MachineProfile, ecosystem: str) -> Dict[str, str]:
    packages = machine.packages or {}
    if ecosystem == 'pip':
        return packages.get('pip', {})
    return packages.get(ecosystem, {})


def collect_to_install(requirements: List[Requirement],
                       machine: MachineProfile) -> Tuple[List[Dict[str, Any]], List[ComparisonItem]]:
    """Split package declarations into pending installs and version conflicts."""
    pending: List[Dict[str, Any]] = []
    conflicts: List[ComparisonItem] = []
    for req in requirements:
        if req.dimension != 'package':
            continue
        ecosystem = _infer_ecosystem(req)
        installed = _installed_versions(machine, ecosystem).get(req.key.lower(), '')
        if installed:
            if ecosystem == 'pip':
                result = _compare_python_package(req.minimum or '', installed)
            else:
                result = _compare_semver(req.minimum or '', installed)
            if result is Status.FAIL:
                conflicts.append(ComparisonItem(
                    requirement=req,
                    actual=installed,
                    minimum_result=Status.WARN,
                    recommended_result=Status.WARN,
                    status=Status.WARN,
                    difference=f'声明 {req.minimum or "未指定版本"}；本机已安装 {installed}',
                    reason='已安装版本与声明冲突，建议在独立环境中安装',
                    missing_data=[], hard_gap=False,
                ))
            continue
        pending.append({
            'id': req.id,
            'name': req.key,
            'spec': req.minimum or '',
            'ecosystem': ecosystem,
            'command': install_command(ecosystem, req.key, req.minimum or ''),
            'scope': req.scope,
            'hardness': req.hardness,
            'evidence': req.evidence.text,
        })
    return pending, conflicts


def _as_machine(value: Any) -> Tuple[MachineProfile, LocalEnvironment]:
    if isinstance(value, MachineProfile):
        return value, profile_to_local(value)
    local = value
    return local.to_profile(), local


MANIFEST_NAMES = {'pyproject.toml', 'requirements.txt', 'package.json', 'Cargo.toml',
                  'go.mod', 'pom.xml', 'build.gradle', 'build.gradle.kts', 'composer.json',
                  'Gemfile', 'gems.rb', 'mix.exs', 'Package.swift', 'DESCRIPTION',
                  'Project.toml', 'pubspec.yaml', 'cpanfile', 'Makefile.PL',
                  'build.zig.zon', 'CMakeLists.txt', 'Pipfile', 'environment.yml'}
MANIFEST_SUFFIXES = ('.gemspec', '.csproj', '.fsproj', '.vbproj', '.cabal')


def _is_supported_manifest(path: str) -> bool:
    return (PurePosixPath(path).name in MANIFEST_NAMES
            or str(path).endswith(MANIFEST_SUFFIXES))


def _empty_reason(snapshot: RepoSnapshot, total_declared: int,
                  network_errors: List[str], to_install: List[Dict[str, Any]]) -> str:
    manifests = [p for p in snapshot.paths if _is_supported_manifest(p)]
    if network_errors or not snapshot.complete:
        outcomes = {str(n.get('outcome', '')) for n in snapshot.network if isinstance(n, dict)}
        if '请求限流' in outcomes or any('403' in str(e) for e in network_errors):
            return ('本次未能读取仓库数据：GitHub 匿名接口已限流（同一出口每小时约 60 次）。'
                    '请等待约一小时或更换网络后重试；原始记录见报告底部「采集说明」。')
        if '安全连接失败' in outcomes:
            return ('本次未能读取仓库数据：与 GitHub 的加密连接被中断（TLS），'
                    '通常是网络抖动或中间设备导致。请稍后重试；'
                    '原始记录见报告底部「采集说明」。')
        if '请求超时' in outcomes:
            return '本次未能读取仓库数据：GitHub 请求超时。请稍后重试；原始记录见报告底部「采集说明」。'
        details = '；'.join([str(x) for x in (*snapshot.notes, *network_errors) if x][:2])
        return (f'本次未能完整读取仓库数据：{details}。请稍后重试；'
                '报告底部「采集说明」列出了原始记录。' if details else
                '本次未能完整读取仓库数据；请稍后重试，详见底部「采集说明」。')
    if total_declared or to_install:
        return ''
    if not manifests:
        return ('仓库中未识别到受支持的清单（Python、Node、Rust、Go、Java、PHP、'
                'Ruby、.NET、Elixir、Swift、R、Julia、Dart、Haskell、Perl、Zig、CMake），'
                '因此没有可对照的运行要求。')
    listed = '、'.join(manifests[:3])
    extra = f' 等 {len(manifests)} 份' if len(manifests) > 3 else ''
    return (f'已读取清单 {listed}{extra}，但其中未声明运行时版本或第三方依赖；'
            '没有可对照的要求，不代表项目有问题。')


_VERSION_IN_TEXT = re.compile(r'\d+(?:\.\d+)*')
_MERGE_DIMENSIONS = ('runtime', 'system_lib', 'os', 'cpu', 'memory', 'disk', 'gpu')


def _version_tuple(text: Any) -> Optional[Tuple[int, ...]]:
    match = _VERSION_IN_TEXT.search(str(text or ''))
    if not match:
        return None
    return tuple(int(part) for part in match.group(0).split('.'))


def _merge_floors(requirements: List[Requirement],
                  merge_roots: bool = False) -> List[Requirement]:
    """Collapse repeated declarations of one tool within one project root.

    llama.cpp ships three CMakeLists at 3.14.3 / 3.18 / 3.22.2. They describe one
    machine: only the strictest floor decides the verdict, so it is reported once
    and the weaker ones become a note on that row. Different roots stay separate
    because a monorepo's subprojects are judged independently.

    ``merge_roots`` is the explicit opt-in for the other reading of a monorepo:
    one machine must satisfy every subproject, so the strictest declaration wins
    and the others hang off the surviving row as related evidence.
    """
    out: List[Requirement] = []
    slots: Dict[Tuple[str, str, str, str, str], int] = {}
    for req in requirements:
        mergeable = (req.hardness != 'info' and req.scope in ('run', 'build')
                     and req.dimension in _MERGE_DIMENSIONS)
        version = _version_tuple(req.minimum) if mergeable else None
        if version is None:
            out.append(req)
            continue
        root = '' if merge_roots else (req.id.split('/', 1)[0] if '/' in req.id else '')
        # Hardness stays in the slot: a CI target such as `python-version: 3.15`
        # must not be promoted to a hard floor by merging with the manifest's 3.11.
        slot = (root, req.dimension, req.key, req.scope, req.hardness)
        if slot not in slots:
            slots[slot] = len(out)
            out.append(req)
            continue
        index = slots[slot]
        current = _version_tuple(out[index].minimum) or ()
        if version > current:
            req.related_evidence = list(out[index].related_evidence) + [out[index].evidence]
            out[index] = req
        else:
            out[index].related_evidence.append(req.evidence)
    # A lock file repeating the manifest's floor at 'recommended' is the same
    # requirement; keep the hard row so the table does not list it twice.
    hard_floors: Dict[Tuple[str, str, str, str], Tuple[int, ...]] = {}
    for req in out:
        if req.hardness != HARD:
            continue
        root = '' if merge_roots else (req.id.split('/', 1)[0] if '/' in req.id else '')
        key = (root, req.dimension, req.key, req.scope)
        version = _version_tuple(req.minimum) or ()
        if version > hard_floors.get(key, ()):
            hard_floors[key] = version

    def _covered_by_hard(req: Requirement) -> bool:
        root = '' if merge_roots else (req.id.split('/', 1)[0] if '/' in req.id else '')
        floor = hard_floors.get((root, req.dimension, req.key, req.scope)) or ()
        version = _version_tuple(req.minimum) or ()
        return bool(floor) and bool(version) and version <= floor

    kept = []
    for req in out:
        if req.hardness != HARD and _covered_by_hard(req):
            continue
        kept.append(req)
    out = kept
    for req in out:
        if req.related_evidence:
            paths = [e.path for e in req.related_evidence if e.path]
            listed = '、'.join(paths[:2]) + (' 等' if len(paths) > 2 else '')
            note = f'另有 {len(req.related_evidence)} 处较低要求'
            if listed:
                note += f'（{listed}）'
            req.evidence.quote = f'{req.evidence.quote}；{note}'.lstrip('；')
    # Subprojects are judged separately on purpose, but the reader must be told
    # that two rows describing one tool are two roots, not a contradiction.
    # In merge mode the rows were folded on purpose, so the note would contradict
    # the table it annotates.
    roots: Dict[tuple, List[str]] = {}
    for req in out:
        root = req.id.split('/', 1)[0] if '/' in req.id else ''
        bucket = roots.setdefault((req.dimension, req.key, req.scope), [])
        if root and root not in bucket:
            bucket.append(root)
    for req in out:
        if merge_roots:
            break
        bucket = roots[(req.dimension, req.key, req.scope)]
        if len(bucket) > 1:
            named = '、'.join(bucket[:3]) + (' 等' if len(bucket) > 3 else '')
            req.evidence.quote = (
                f'{req.evidence.quote}；在 {len(bucket)} 个子项目中分别判定（{named}）'
            ).lstrip('；')
    return out


_NODE_KEYS = {'node', 'npm', 'pnpm', 'yarn', 'bun'}
# Kinds where Node is the thing being run. Everywhere else a package.json is a
# frontend/docs/build tool, and its `engines` must not fail the whole repository.
_NODE_PRIMARY_KINDS = {'cli', 'server', 'desktop'}


def _scope_node_toolchain(requirements: List[Requirement], project_kind: str) -> List[Requirement]:
    """Demote Node run/hard requirements in a non-Node project to build advice.

    `cpp-llm` ships a demo UI with `engines.node >=22`; `py-api-client` uses pnpm
    for its docs. Treating either as the repository's runtime made a missing Node
    a hard "不满足" for a C++ engine and a Python client. The version still shows
    as a build recommendation, with the reason written into the evidence text.
    """
    if project_kind in _NODE_PRIMARY_KINDS:
        return requirements
    for req in requirements:
        if req.key not in _NODE_KEYS or req.scope != 'run' or req.hardness != HARD:
            continue
        req.hardness = RECOMMENDED
        note = '非 Node 主项目：按可选工具链处理'
        if note not in req.evidence.quote:
            req.evidence.quote = f'{req.evidence.quote}；{note}'.lstrip('；')
    return requirements


_APPLICATION_KINDS = {'server', 'cli', 'desktop', 'app'}
# Interpreted/JVM runtimes are needed to start an application; compiled
# toolchains (go, rustc) only build it, and releases usually ship a binary.
_RUNTIME_KEYS = {'java', 'node', 'dotnet', 'php', 'ruby', 'python', 'deno'}


def _judge_ci_plumbing(item: ComparisonItem, has_local_runtime: bool) -> ComparisonItem:
    """A reusable CI workflow is machinery, not a requirement of this machine.

    Reading it may reveal versions CI tests, but an unreadable one says nothing
    about whether the project runs here; that is a coverage gap, reported through
    confidence=partial, not a reason to refuse a verdict.
    """
    req = item.requirement
    is_ref = req.id.startswith('ci.external.') or req.key.strip().startswith('uses ')
    # Without any local runtime declaration the workflow could be the only
    # source of truth, so silence there would be a guess.
    if item.status is Status.UNKNOWN and is_ref and has_local_runtime:
        return replace(item, status=Status.NOT_APPLICABLE,
                       minimum_result=Status.NOT_APPLICABLE,
                       recommended_result=Status.NOT_APPLICABLE,
                       reason='外部复用工作流未读取；CI 流水线不属于本机运行要求（数据不完整）')
    return item


_ENV_FILE_KEYS = {'conda', 'nix', 'pod'}


def _wrapper_managed_keys(paths: List[str]) -> set:
    """Tools a checked-in wrapper downloads on its own.

    Only a wrapper shipped in the repository counts (gradlew's properties,
    mvnw, tools/bazel). A version file such as .bazelversion or stack.yaml
    names a version but downloads nothing, so it stays a hard gate.
    """
    normalized = {str(p).replace('\\', '/').removeprefix('./') for p in paths}
    names = {p.rsplit('/', 1)[-1] for p in normalized}
    keys = set()
    if any(p.endswith('gradle-wrapper.properties') for p in normalized):
        keys.add('gradle')
    if {'mvnw', 'mvnw.cmd'} & names:
        keys.add('maven')
    if 'tools/bazel' in normalized:
        keys.add('bazel')
    return keys


def _judge_missing_runtime(item: ComparisonItem, include_build: bool,
                           wrapper_keys: set) -> ComparisonItem:
    """A declared toolchain that is absent means the project cannot be built here.

    Project-owner rule: any compiler, interpreter or language runtime the
    manifests declare is a hard gate, whether the repository is an application or
    a library. Four kinds of row stay advisory because they do not describe what
    this machine must provide: CI matrix targets (what the project is tested
    with), environment files (conda / nix / Podfile / devcontainer describe an
    environment that will be created), wrapper-managed toolchains, and build rows
    of a project that ships a prebuilt artifact (it can be run without rebuilding).
    """
    req = item.requirement
    path = (req.evidence.path or '').replace('\\', '/')
    # A checked-in wrapper (gradlew / mvnw / tools/bazel) downloads its own
    # tool: a missing global copy does not stop the wrapper, so advice not gate.
    wrapper_managed = req.key in wrapper_keys
    # The dev container names the image its tools come from; the host is not
    # expected to install them, exactly like conda/nix. The exemption holds only
    # while every evidence source is the container itself: one manifest pin and
    # the project requires the tool no matter what the container provides.
    evidence_paths = [path] + [(e.path or '').replace('\\', '/')
                               for e in req.related_evidence]
    devcontainer_managed = all(
        p.rsplit('/', 1)[-1] == 'devcontainer.json' for p in evidence_paths)
    # The build column is not judged when a release artifact ships: showing
    # "不满足" there while the summary counts no failure reads as a bug.
    precompiled_build = req.scope == 'build' and not include_build
    exempt = (req.key in _ENV_FILE_KEYS or wrapper_managed or devcontainer_managed
              or precompiled_build or path.startswith('.github/')
              or req.hardness == 'info' or req.dimension != 'runtime')
    if (not exempt and item.actual == '未安装'
            and item.status is Status.WARN):
        return replace(item, status=Status.FAIL, minimum_result=Status.FAIL,
                       reason=f'缺少工具链 {req.key}；本机无法构建或运行该项目',
                       hard_gap=True)
    # A hard row that failed at compare() already says "不满足"; it must count
    # as a hard gap too, or the summary reads "1 failure, 0 hard gaps".
    if not exempt and item.actual == '未安装' and item.status is Status.FAIL \
            and not item.hard_gap:
        return replace(item, hard_gap=True)
    return item


# How many identical "installed version differs" rows are still worth showing one
# by one. Three is the point where a reader can still scan package names; from four
# on the repetition hides the rest of the table, and projects that pin against a
# pre-populated interpreter routinely produce a dozen or more.
DEFAULT_FOLD_CONFLICTS = 4


def _fold_conflicts(items: List[ComparisonItem],
                    threshold: int = DEFAULT_FOLD_CONFLICTS) -> List[ComparisonItem]:
    """Show a pile of conflicting package pins as one row.

    A project that pins seventeen packages against a pre-populated interpreter used
    to produce seventeen identical "installed version differs" lines. They all say
    the same thing, so they become one row carrying the count and a sample of the
    names; the remaining names stay in the install guidance of the report.
    """
    conflicts = [c for c in items if c.reason.startswith('已安装版本与声明冲突')]
    if threshold <= 0 or len(conflicts) < threshold:
        return items
    names = [c.requirement.key for c in conflicts]
    sample = '、'.join(names[:8]) + (f' 等 {len(names)} 个' if len(names) > 8 else '')
    first = conflicts[0].requirement
    merged = replace(first, id='run.package.conflict', key='依赖版本冲突', minimum='',
                     recommended=None, hardness=RECOMMENDED,
                     evidence=Evidence(source='manifest', grade=first.evidence.grade,
                                       path=first.evidence.path, quote=sample))
    row = ComparisonItem(
        requirement=merged, actual=f'{len(names)} 个包',
        minimum_result=Status.WARN, recommended_result=Status.WARN, status=Status.WARN,
        difference=f'{len(names)} 个包的声明版本与本机已安装版本不一致',
        reason='已安装版本与声明冲突，建议在独立环境中安装',
        missing_data=[], hard_gap=False,
    )
    folded: List[ComparisonItem] = []
    placed = False
    for item in items:
        if item in conflicts:
            if not placed:
                folded.append(row)
                placed = True
            continue
        folded.append(item)
    return folded


def _scope_external_unknowns(requirements: List[Requirement]) -> List[Requirement]:
    """Demote unread external reusable-workflow references when the project
    declares its own runtime versions.

    ``uses: owner/repo/.github/workflows/x.yml@ref`` points at CI machinery in
    another repository. When the project itself declares the runtime it needs
    (pyproject ``requires-python``, a rockspec lua line, a pubspec dart
    constraint...), that local declaration is the requirement and the external
    workflow only repeats CI plumbing: the row becomes 不适用 and points at the
    local declarations. Without any local declaration the row stays unknown,
    with the workflow URL in the reason.
    """
    declared = [req for req in requirements
                if req.dimension == 'runtime' and (req.minimum or '').strip()
                and not (req.evidence.path or '').startswith('external:')]
    external = [req for req in requirements
                if req.id.startswith('ci.external.')
                and req.preset_status is Status.UNKNOWN]
    if not declared or not external:
        return requirements
    shown = '、'.join(
        f'{req.key} {(req.minimum or "").strip()}'
        f'（{PurePosixPath(req.evidence.path or "").name or req.evidence.path}）'
        for req in declared[:3]) + (' 等' if len(declared) > 3 else '')
    for req in external:
        req.preset_status = Status.NOT_APPLICABLE
        req.preset_actual = (f'{req.preset_actual}；'
                             f'本项目已本地声明 {shown}，按本地声明判定')
    return requirements


def build_assessment_report(snapshot: RepoSnapshot, target: Any, *,
                            fold_conflicts: int = DEFAULT_FOLD_CONFLICTS,
                            merge_roots: bool = False,
                            external_workflows: Optional[Dict[str, str]] = None) -> AssessmentReport:
    """Build a Schema 2.0 report from a snapshot and a machine profile.

    ``external_workflows`` maps external reusable-workflow targets to fetched
    text; the CI reader reads them instead of reporting the reference as
    unread. Unfetched fixtures pass ``None``.
    """
    machine, local = _as_machine(target)
    requirements = analyze(snapshot.files, snapshot.paths, snapshot.complete,
                           truncated=snapshot.truncated)
    hints = detect_runtime_hints(snapshot.files, snapshot.paths)
    external_refs: List[Dict[str, str]] = []
    others = detect_other_manifests(snapshot.files, snapshot.paths,
                                    external_refs=external_refs,
                                    external_workflows=external_workflows or {})
    ecosystems = detect_ecosystems(snapshot.files, snapshot.paths)
    covered_paths = {r.evidence.path for r in hints + others + ecosystems}
    requirements = [r for r in requirements
                    if not (r.hardness == 'info' and r.evidence.path in covered_paths)]
    known = {(r.dimension, r.key) for r in requirements if r.hardness != 'info'}
    requirements.extend(r for r in hints if (r.dimension, r.key) not in known)
    requirements.extend(others)
    for req in ecosystems:
        if (req.dimension, req.key) in known:
            continue
        known.add((req.dimension, req.key))
        requirements.append(req)
    # Prose in README/INSTALL can state requirements no manifest carries (a
    # CUDA project has no machine-readable CUDA line). Strict sentence
    # patterns only, and a tool any manifest already declared stays with the
    # stronger evidence.
    for req in detect_doc_requirements(snapshot.files, snapshot.paths):
        if (req.dimension, req.key) in known:
            continue
        known.add((req.dimension, req.key))
        requirements.append(req)
    # Workspace members repeat the same declaration (every Cargo.toml inherits the
    # same edition). The machine value is identical, so one row is enough; keeping
    # duplicates only made the table look broken.
    # A requirements.txt cannot state a Python floor; once any source in the
    # repository does (pyproject, CI matrix, Docker base image), the leftover
    # "no Python version" row is noise rather than a gap.
    if any(req.dimension == 'runtime' and req.key == 'python' and (req.minimum or '').strip()
           for req in requirements):
        requirements = [req for req in requirements
                        if not (req.key == 'python' and not (req.minimum or '').strip()
                                and (req.preset_actual or '').startswith('requirements.txt'))]
    seen_rows: Dict[Tuple[str, str, str, str, str], Requirement] = {}
    for req in requirements:
        marker = (req.dimension, req.key, str(req.minimum), req.scope, req.hardness)
        seen_rows.setdefault(marker, req)
    requirements = _merge_floors(list(seen_rows.values()), merge_roots=merge_roots)
    requirements = _scope_external_unknowns(requirements)

    project_kind = classify(snapshot.paths, requirements)
    requirements = _scope_node_toolchain(requirements, project_kind)
    include_build = not has_prebuilt(snapshot.files, snapshot.paths)
    wrapper_keys = _wrapper_managed_keys(snapshot.paths)

    to_install, conflicts = collect_to_install(requirements, machine)
    comparisons: List[ComparisonItem] = []
    for req in requirements:
        if req.hardness == 'info' or req.dimension == 'package':
            continue
        if project_kind == 'api_client' and req.dimension == 'gpu':
            comparisons.append(ComparisonItem(
                requirement=req, actual='不适用', minimum_result=Status.NOT_APPLICABLE,
                recommended_result=Status.NOT_APPLICABLE, status=Status.NOT_APPLICABLE,
                difference='API 调用型项目不需要本机 GPU', reason='项目类型判定依据路径与依赖名',
                missing_data=[], hard_gap=False,
            ))
            continue
        item = compare(req, machine)
        if (project_kind == 'library' and req.dimension == 'runtime'
                and item.status is Status.FAIL and item.actual == '未安装'):
            # "能不能跑" and "能不能用" differ for a library: consuming it does not
            # need the interpreter on this machine, only building/testing it does.
            # This is a warn with an explicit reason, never a silent pass.
            item = replace(
                item, status=Status.WARN, minimum_result=Status.WARN, hard_gap=False,
                reason=(f'本机未安装 {req.key}；作为库被依赖不需要本机运行时，'
                        f'仅在本地构建/测试该库时需要'),
                difference=f'{item.difference}（库型项目：不阻断消费）')
        if not include_build and req.scope == 'build' and item.status is Status.FAIL:
            # The project ships a release artifact, so the build row is not judged.
            # Showing "不满足" next to an overall "已满足" would read as a bug.
            item = replace(
                item, status=Status.WARN, minimum_result=Status.WARN,
                reason='构建要求未满足；项目提供预编译产物，不影响直接运行')
        comparisons.append(item)
    comparisons.extend(conflicts)
    has_local_runtime = any(c.requirement.dimension == 'runtime'
                            and c.requirement.hardness != 'info'
                            and not c.requirement.id.startswith('ci.external.')
                            for c in comparisons)
    comparisons = [_judge_ci_plumbing(item, has_local_runtime) for item in comparisons]
    comparisons = [_judge_missing_runtime(item, include_build, wrapper_keys)
                   for item in comparisons]
    comparisons = _fold_conflicts(comparisons, fold_conflicts)

    # Only a failed *required* request costs coverage. The optional commit lookup
    # may 403 while the archive still arrives, and that must not turn a complete
    # analysis into "无法判断".
    network_errors = [n['detail'] for n in snapshot.network
                      if isinstance(n, dict) and isinstance(n.get('status'), int)
                      and n.get('status', 0) >= 400 and n.get('required', True)]
    # Sources that may carry requirements but were never read. A satisfied row
    # set is not the same as a complete answer, so these gate '已满足'.
    unread: List[Dict[str, str]] = []
    for note in snapshot.notes:
        text, incomplete = note if isinstance(note, tuple) else (note, False)
        if incomplete:
            unread.append({'source': 'collection', 'detail': str(text)})
    # Every recorded reference is a workflow whose text was never read, even when
    # a local declaration let us demote its row. Demotion is an assumption, not
    # data, so it may not turn a run into "数据完整".
    for ref in external_refs:
        unread.append({'source': 'external_workflow',
                       'detail': ref.get('url') or ref.get('path') or '外部工作流'})

    summary = summarize(comparisons, complete=snapshot.complete,
                        network_failed=bool(network_errors), include_build=include_build,
                        unread=len(unread))
    summary.to_install_count = len(to_install)
    summary.hard_gaps = sum(1 for c in comparisons if c.hard_gap)

    status_cn = {Status.PASS: '已满足', Status.WARN: '推荐未达', Status.FAIL: '不满足',
                 Status.UNKNOWN: '无法判断', Status.NOT_APPLICABLE: '不适用'}
    overall_cn = {
        Status.PASS: '已声明要求满足，未实际启动',
        Status.WARN: '无法确认',
        Status.FAIL: '当前环境不满足',
        Status.UNKNOWN: '无法确认',
    }.get(summary.overall_status, '无法判断')
    migration_rows = [
        {'group': c.requirement.category, 'name': c.requirement.key,
         'want': c.requirement.minimum or '—', 'actual': c.actual,
         'state': status_cn.get(c.status, '无法判断'),
         'required': c.requirement.origin == Origin.DECLARED,
         'evidence': c.reason}
        for c in comparisons
    ]
    from ..migration import assess as assess_migration
    migration = assess_migration(snapshot.paths, migration_rows, overall_cn)

    parsing_errors = [r.preset_actual for r in requirements
                      if r.preset_status is Status.UNKNOWN and r.preset_actual]
    return AssessmentReport(
        repository=snapshot.repository,
        local_environment=local,
        machines=[machine],
        overall_label=overall_label(summary.overall_status),
        project_kind=project_kind,
        requirements=requirements,
        comparisons=comparisons,
        summary=summary,
        diagnostics=Diagnostics(
            network_errors=network_errors,
            collection_warnings=snapshot.notes,
            parsing_errors=parsing_errors,
            degraded=not snapshot.complete,
            external_refs=external_refs,
            unread=unread,
        ),
        network=list(snapshot.network),
        languages=dict(snapshot.languages),
        migration=migration,
        to_install=to_install,
        empty_reason=_empty_reason(snapshot, summary.total_declared, network_errors, to_install),
    )
