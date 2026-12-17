"""Data contracts for RepoCheck AssessmentReport and related types (schema 2.0).

Schema 2.0 keeps every 1.0 field and adds evidence, dimension, hardness and scope
to each requirement, plus the install list and machine profiles on the report.
"""
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional

SCHEMA_VERSION = '2.0'

# Evidence sources and the trust they carry. Grade D can never produce "不满足".
GRADES = ('A', 'B', 'C', 'D')
SOURCES = ('manifest', 'container_ci', 'doc', 'model_config', 'runtime_hint', 'local_probe')

HARD = 'hard'                # unmet -> 不满足
RECOMMENDED = 'recommended'  # unmet -> 有建议
INFO = 'info'                # shown as a hint only, never judged

DIMENSIONS = ('os', 'cpu', 'memory', 'disk', 'gpu', 'runtime', 'package', 'system_lib', 'coverage')


class Status(str, Enum):
    PASS = 'pass'
    WARN = 'warn'
    FAIL = 'fail'
    UNKNOWN = 'unknown'
    NOT_APPLICABLE = 'not_applicable'


STATUS_TEXT = {Status.PASS: '已满足', Status.WARN: '有建议', Status.FAIL: '不满足',
               Status.UNKNOWN: '无法判断', Status.NOT_APPLICABLE: '不适用'}


class ValueType(str, Enum):
    NUMBER = 'number'
    PYTHON_VERSION = 'python_version'
    SEMVER = 'semver'
    ENUM = 'enum'
    BOOLEAN = 'boolean'


class Origin(str, Enum):
    DECLARED = 'declared'
    INFERRED = 'inferred'


@dataclass
class Evidence:
    """Where a requirement comes from. `path` is a repository-relative path or a probe command."""
    source: str = 'manifest'
    grade: str = 'A'
    path: Optional[str] = None
    line: Optional[int] = None
    quote: str = ''

    @property
    def text(self) -> str:
        """`路径:行号 · 原文引用`; the line is omitted when unknown."""
        head = self.path or self.source
        if self.line is not None:
            head += f':{self.line}'
        return f'{head} · {self.quote}' if self.quote else head


@dataclass
class Requirement:
    id: str
    category: str                 # legacy grouping label: runtime | tool | package | hardware | ...
    key: str                      # python, node, requests, node.os ...
    minimum: Optional[str]
    recommended: Optional[str]
    value_type: ValueType
    unit: Optional[str]
    origin: Origin
    source: str                   # legacy pointer such as "pyproject.toml:project.requires-python"
    # schema 2.0
    dimension: str = 'runtime'    # one of DIMENSIONS
    hardness: str = HARD          # HARD | RECOMMENDED | INFO
    scope: str = 'run'            # run | build
    confidence: float = 1.0
    evidence: Evidence = field(default_factory=Evidence)
    # Weaker duplicate declarations folded into this one (same tool, same root).
    related_evidence: List[Evidence] = field(default_factory=list)
    preset_status: Optional[Status] = None   # the detector already knows the outcome
    preset_actual: str = ''
    ecosystem: str = ''           # pip | npm | cargo | go, for packages
    required: bool = True

    @property
    def is_package(self) -> bool:
        return self.dimension == 'package'


@dataclass
class ComparisonItem:
    requirement: Requirement
    actual: Optional[str]
    minimum_result: Status
    recommended_result: Status
    status: Status
    difference: str
    reason: str
    # schema 2.0
    missing_data: List[str] = field(default_factory=list)
    hard_gap: bool = False        # a hard, run-scope requirement that is unmet


@dataclass
class Summary:
    pass_count: int
    warn_count: int
    fail_count: int
    unknown_count: int
    not_applicable_count: int
    overall_status: Status
    total_declared: int
    # schema 2.0
    to_install_count: int = 0
    hard_gaps: int = 0
    # schema 2.0 (additive): 'full' when every requirement source was readable,
    # 'partial' when something that may carry requirements stayed unread.
    confidence: str = 'full'
    # schema 2.0 (additive): how many failures are a missing toolchain versus an
    # installed-but-too-old one; the install plan differs for each.
    fail_missing: int = 0
    fail_outdated: int = 0


@dataclass
class MachineProfile:
    """The computer a repository is judged against.

    Produced by the probe layer (``repocheck.machine``) or read from a file; the
    comparison engine only ever receives this data and never probes anything.
    """
    id: str = 'local'
    label: str = '本机探测'
    source: str = 'local_probe'          # local_probe | file
    schema_version: str = SCHEMA_VERSION
    os: Dict[str, Any] = field(default_factory=dict)
    cpu: Dict[str, Any] = field(default_factory=dict)       # model, cores, threads, arch
    memory: Dict[str, Any] = field(default_factory=dict)    # total_gb, available_gb, used_gb
    disk: Dict[str, Any] = field(default_factory=dict)      # total_gb, free_gb, used_gb, path
    gpu: List[Dict[str, Any]] = field(default_factory=list)
    tools: Dict[str, str] = field(default_factory=dict)
    system_libs: Dict[str, str] = field(default_factory=dict)
    packages: Dict[str, Dict[str, str]] = field(default_factory=dict)  # by manager: pip, npm, cargo, go
    collected_at: str = ''
    # Commands that exist on PATH but were not executed, with the reason.
    unverified: Dict[str, str] = field(default_factory=dict)

    @property
    def python_version(self) -> str:
        return str(self.os.get('python_version') or self.tools.get('python') or '')


@dataclass
class LocalEnvironment:
    """Flat 1.0 view of a MachineProfile, still written to JSON as `local_environment`."""
    cpu: Dict[str, Any]
    memory: Dict[str, Any]
    disk: Dict[str, Any]
    gpu: List[Dict[str, Any]]
    os: Dict[str, Any]
    tools: Dict[str, str]
    python_packages: Dict[str, str]
    collected_at: str

    def to_profile(self, **extra: Any) -> MachineProfile:
        data = {'cpu': self.cpu, 'memory': self.memory, 'disk': self.disk, 'gpu': self.gpu,
                'os': self.os, 'tools': self.tools, 'packages': {'pip': self.python_packages},
                'collected_at': self.collected_at, **extra}
        return MachineProfile(**data)


def profile_to_local(profile: MachineProfile) -> LocalEnvironment:
    return LocalEnvironment(cpu=dict(profile.cpu), memory=dict(profile.memory), disk=dict(profile.disk),
                            gpu=list(profile.gpu), os=dict(profile.os), tools=dict(profile.tools),
                            python_packages=dict(profile.packages.get('pip', {})),
                            collected_at=profile.collected_at)


def make_machine(**parts: Any) -> MachineProfile:
    """Build a profile from LocalEnvironment-style keyword arguments."""
    env_keys = set(LocalEnvironment.__dataclass_fields__)
    env = {k: parts.pop(k) for k in list(parts) if k in env_keys}
    env.setdefault('cpu', {})
    env.setdefault('memory', {})
    env.setdefault('disk', {})
    env.setdefault('os', {})
    env.setdefault('tools', {})
    env.setdefault('gpu', [])
    env.setdefault('python_packages', {})
    env.setdefault('collected_at', '')
    return LocalEnvironment(**env).to_profile(source=parts.pop('source', 'local_probe'), **parts)


@dataclass
class RepositoryInfo:
    name: str
    ref: str
    sha: Optional[str]
    source: str
    completeness: bool


@dataclass
class Diagnostics:
    network_errors: List[str]
    collection_warnings: List[str]
    parsing_errors: List[str]
    degraded: bool
    # schema 2.0 (additive): unresolved references to external reusable
    # workflows, one record per reference: {path, url, reason}.
    external_refs: List[Dict[str, str]] = field(default_factory=list)
    # schema 2.0 (additive): {source, detail} for each source left unread.
    unread: List[Dict[str, str]] = field(default_factory=list)


@dataclass
class RepoSnapshot:
    repository: RepositoryInfo
    files: Dict[str, str]
    paths: List[str]
    languages: Dict[str, int]
    network: List[Dict[str, Any]]
    notes: List[str]
    complete: bool
    # Paths whose stored text is a head-cut of a larger file (oversized locks).
    truncated: List[str] = field(default_factory=list)


OVERALL_LABELS = {Status.PASS: '可运行（静态满足）', Status.WARN: '可用，有建议',
                  Status.FAIL: '不满足', Status.UNKNOWN: '无法判断', Status.NOT_APPLICABLE: '不适用'}


def overall_label(status: Status) -> str:
    return OVERALL_LABELS.get(status, '无法判断')


@dataclass
class AssessmentReport:
    schema_version: str = SCHEMA_VERSION
    repository: Optional[RepositoryInfo] = None
    local_environment: Optional[LocalEnvironment] = None
    requirements: List[Requirement] = field(default_factory=list)
    comparisons: List[ComparisonItem] = field(default_factory=list)
    summary: Optional[Summary] = None
    diagnostics: Optional[Diagnostics] = None
    # Evidence that used to be dropped by the unified renderer.
    network: List[Dict[str, Any]] = field(default_factory=list)
    languages: Dict[str, int] = field(default_factory=dict)
    migration: List[str] = field(default_factory=list)
    empty_reason: str = ''
    # schema 2.0
    machines: List[MachineProfile] = field(default_factory=list)
    to_install: List[Dict[str, Any]] = field(default_factory=list)
    overall_label: str = '无法判断'
    project_kind: str = ''
