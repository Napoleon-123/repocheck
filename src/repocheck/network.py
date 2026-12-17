"""Bounded, anonymous collection of one public GitHub repository as a source archive."""
from __future__ import annotations

from concurrent.futures import Future
from contextlib import closing
from datetime import datetime, timezone
from io import BytesIO
import http.client
import json
import re
import socket
import ssl
from pathlib import PurePosixPath
from threading import Thread
from time import monotonic, sleep
from urllib.parse import quote
import tarfile

from .cache import load_snapshot, load_workflow, save_snapshot, save_workflow


_API = 'api.github.com'
_CODELOAD = 'codeload.github.com'
_REPO = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9_.-]{1,100}')
_SHA = re.compile(r'[a-f0-9]{40}')
_TOTAL_SECONDS, _REQUEST_SECONDS = 45, 12
_ARCHIVE_BYTES = 50 * 1024 * 1024
_ARCHIVE_SLACK = 1024 * 1024
_FILE_BYTES, _MAX_FILES = 192 * 1024, 24
_NOTE_LIST_CAP = 100
_HEAD_BYTES = 64 * 1024
_IGNORE = frozenset(('.git', '.hg', '.svn', 'vendor', 'node_modules', 'bower_components',
                     '.venv', 'venv', '__pycache__', '.tox', '.nox', 'target', 'dist',
                     'build', '.next', '.yarn', '.pnpm-store', '.cache', 'site-packages',
                     'examples', 'example', 'samples', 'sample', 'docs', 'doc',
                     'tests', 'test', 'benchmarks', 'benchmark', 'bench'))
_MANIFESTS = {'pyproject.toml', 'requirements.txt', 'package.json', 'Cargo.toml', 'go.mod'}
# Other ecosystems declare their runtime version in these files. They share the
# exemption below so a crowded root cannot bury the authoritative declaration.
_PRIORITY_MANIFESTS = {'pom.xml', 'build.gradle', 'build.gradle.kts', 'composer.json',
                       'Gemfile', 'gems.rb', 'mix.exs', 'Package.swift',
                       'DESCRIPTION', 'Project.toml', 'pubspec.yaml', 'cpanfile',
                       'Makefile.PL', 'build.zig.zon', '.bazelversion', 'build.sbt',
                       'shard.yml', 'flake.nix', 'Podfile', 'Podfile.lock', '.tool-versions',
                       'mise.toml', '.mise.toml', 'devcontainer.json', 'global.json',
                       'gradle-wrapper.properties', '.ruby-version', '.node-version',
                       '.rbenv-version', 'stack.yaml', 'deno.jsonc'}
_PRIORITY_SUFFIXES = ('.gemspec', '.csproj', '.fsproj', '.vbproj', '.cabal',
                      '.nimble', '.opam')
_LOCKS = {'package-lock.json', 'npm-shrinkwrap.json', 'yarn.lock', 'pnpm-lock.yaml',
          'bun.lock', 'bun.lockb', 'Cargo.lock', 'go.sum', 'poetry.lock', 'uv.lock'}
_KEEP_NAMES = _MANIFESTS | _LOCKS | {
    'README', 'README.md', 'README.rst', 'LICENSE', 'LICENSE.md', 'INSTALL', 'INSTALL.md',
    'Dockerfile', 'Makefile', 'CMakeLists.txt', 'config.json', 'generation_config.json',
    'model_index.json', 'tokenizer.json', 'tokenizer_config.json', '.nvmrc', '.python-version',
    'rust-toolchain', 'rust-toolchain.toml', 'Pipfile', 'Pipfile.lock', 'environment.yml',
    'deno.json', 'Package.swift', 'go.work', 'MODULE.bazel',
    # Declared runtime versions for the remaining ecosystems.
    'pom.xml', 'Gemfile', 'gems.rb', 'mix.exs', 'composer.json', 'build.gradle',
    'build.gradle.kts', 'DESCRIPTION', 'Project.toml', 'pubspec.yaml', 'cpanfile',
    'Makefile.PL', 'build.zig.zon', '.bazelversion', 'build.sbt', 'shard.yml',
    'flake.nix', 'Podfile', 'Podfile.lock', '.tool-versions', 'mise.toml', '.mise.toml',
    'devcontainer.json', '.gitmodules',
}
_KEEP_SUFFIXES = {'.gguf', '.safetensors', '.md', '.toml', '.json', '.yaml', '.yml',
                  '.gemspec', '.csproj', '.fsproj', '.vbproj', '.cabal', '.nimble', '.opam',
                  '.rockspec'}
_LFS_PREFIX = 'version https://git-lfs.github.com/spec/v1'
_SOURCES = (
    ('pypi.org', '/simple/pip/', {'pyproject.toml', 'requirements.txt', 'Pipfile.lock',
                                 'poetry.lock', 'pdm.lock', 'uv.lock', 'pylock.toml'}, {'Python'}),
    ('registry.npmjs.org', '/-/ping', {'package.json', 'package-lock.json', 'npm-shrinkwrap.json',
                                      'yarn.lock', 'pnpm-lock.yaml', 'bun.lock', 'bun.lockb'},
     {'JavaScript', 'TypeScript'}),
    ('index.crates.io', '/config.json', {'Cargo.toml', 'Cargo.lock'}, {'Rust'}),
    ('proxy.golang.org', '/golang.org/x/mod/@latest', {'go.mod', 'go.sum', 'go.work.sum'}, {'Go'}),
)
_LANGUAGE_BY_EXT = {
    'py': 'Python', 'js': 'JavaScript', 'jsx': 'JavaScript', 'mjs': 'JavaScript',
    'cjs': 'JavaScript', 'ts': 'TypeScript', 'tsx': 'TypeScript', 'rs': 'Rust',
    'go': 'Go', 'swift': 'Swift', 'c': 'C', 'h': 'C', 'cc': 'C++', 'cpp': 'C++',
    'java': 'Java', 'rb': 'Ruby', 'php': 'PHP', 'sh': 'Shell', 'md': 'Markdown',
    'html': 'HTML', 'css': 'CSS', 'json': 'JSON', 'toml': 'TOML', 'yaml': 'YAML',
    'yml': 'YAML', 'sql': 'SQL', 'zig': 'Zig', 'r': 'R', 'jl': 'Julia',
    'dart': 'Dart', 'ex': 'Elixir', 'exs': 'Elixir', 'kt': 'Kotlin', 'cs': 'C#',
    'pl': 'Perl', 'pm': 'Perl', 'hs': 'Haskell', 'lhs': 'Haskell',
}


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _remaining(deadline):
    seconds = deadline - monotonic()
    if seconds <= 0:
        raise TimeoutError('已达时间上限')
    return seconds


def _http_failure(response):
    status = response.status
    if status == 429 or (status == 403 and (response.getheader('X-RateLimit-Remaining') == '0'
                                            or response.getheader('Retry-After') is not None)):
        return '请求限流'
    if status == 403:
        return '访问被拒绝'
    if status == 404:
        return '资源不存在或不公开'
    if 300 <= status < 400:
        return '未跟随重定向'
    return 'HTTP 请求失败'


def _exchange(host, method, path, limit, deadline):
    status = None
    try:
        with closing(http.client.HTTPSConnection(host, timeout=_remaining(deadline))) as conn:
            conn.connect()
            _remaining(deadline)
            conn.request(method, path, headers={'User-Agent': 'RepoCheck', 'Accept-Encoding': 'identity'})
            with conn.getresponse() as response:
                status = response.status
                if not 200 <= status < 300:
                    return status, _http_failure(response), f'{method} HTTP {status}', None
                if method == 'HEAD':
                    return status, '可连通', 'HEAD；未读取响应正文', b''
                length = response.getheader('Content-Length')
                length = int(length) if length is not None else None
                body = bytearray()
                while len(body) <= limit and (length is None or length <= limit):
                    _remaining(deadline)
                    part = response.read1(min(65536, limit + 1 - len(body)))
                    if not part:
                        if length is not None and length != len(body):
                            return status, '响应不完整', '正文长度与声明不一致', None
                        return status, '可连通', f'GET；已读取 {len(body)} 字节', body
                    body.extend(part)
                return status, '超过读取上限', f'响应上限 {limit} 字节', None
    except socket.gaierror as exc:
        return status, '域名解析失败', f'DNS: {exc}', None
    except ssl.SSLError as exc:
        return status, '安全连接失败', f'TLS: {exc}', None
    except TimeoutError as exc:
        return status, '请求超时', str(exc) or '等待网络响应超时', None
    except (OSError, http.client.HTTPException, ValueError) as exc:
        return status, '连接或响应异常', f'{type(exc).__name__}: {exc}', None


def _bounded_exchange(host, method, path, limit, deadline):
    result = Future()

    def work():
        try:
            result.set_result(_exchange(host, method, path, limit, deadline))
        except Exception as exc:
            result.set_exception(exc)

    Thread(target=work, daemon=True).start()
    try:
        return result.result(timeout=_remaining(deadline))
    except TimeoutError:
        return None, '请求超时', '已达本次请求的时间上限', None
    except Exception as exc:
        # A transport bug must surface as a logged failure row (visible in the
        # report) instead of crashing the run and hiding everything else.
        return None, '连接或响应异常', f'{type(exc).__name__}: {exc}', None


def _tar_path(name: str) -> str | None:
    """Strip the GitHub top-level directory and reject unsafe paths."""
    path = str(name).replace('\\', '/').lstrip('/')
    parts = path.split('/')
    if any(part in ('', '.', '..') for part in parts):
        return None
    if any(part in _IGNORE for part in parts):
        return ''
    first = parts[0]
    # codeload names the root `<repo>-<sha>`, and the no-sha fallback uses
    # `<repo>-HEAD`. Both must be stripped: a leftover prefix hides
    # `.github/workflows/` from the CI reader and defeats the ignore list.
    if len(parts) > 1 and re.search(r'-(?:HEAD|[0-9a-f]{7,40})$', first, re.IGNORECASE):
        parts = parts[1:]
        if not parts:
            return None
    if any(part in _IGNORE for part in parts):
        return ''
    return '/'.join(parts)


def _keep_file(path: str) -> bool:
    pure = PurePosixPath(path)
    if path.startswith('.github/workflows/'):
        return True
    return pure.name in _KEEP_NAMES or pure.suffix.lower() in _KEEP_SUFFIXES


_CI_WORKFLOW = re.compile(r'(^|/)\.github/workflows/[^/]+\.ya?ml$')


def _priority(path: str) -> bool:
    """Files whose content decides the verdict: manifests and CI matrices.

    CI workflows count: the matrix is the only place many repositories state the
    version they actually test, and losing it silently made two runs of one repo
    report different requirements.
    """
    name = PurePosixPath(path).name
    return (name in _MANIFESTS or name in _PRIORITY_MANIFESTS
            or path.endswith(_PRIORITY_SUFFIXES) or bool(_CI_WORKFLOW.search(path)))


def _is_manifest(path: str) -> bool:
    name = PurePosixPath(path).name
    return (name in _MANIFESTS or name in _PRIORITY_MANIFESTS
            or path.endswith(_PRIORITY_SUFFIXES))


def _lfs_size(text: str) -> int | None:
    if not text.startswith(_LFS_PREFIX):
        return None
    match = re.search(r'^size\s+(\d+)\s*$', text, re.MULTILINE)
    return int(match.group(1)) if match else None


def parse_gitmodules(text: str) -> list:
    """(name, path) pairs declared in a .gitmodules file; malformed lines are skipped."""
    subs, name, path = [], None, None
    for line in text.splitlines():
        line = line.strip()
        match = re.match(r'\[submodule\s+"([^"]+)"\]', line)
        if match:
            if name is not None:
                subs.append((name, path))
            name, path = match.group(1), None
            continue
        if name is not None and '=' in line:
            key, _, value = line.partition('=')
            if key.strip() == 'path':
                path = value.strip()
    if name is not None:
        subs.append((name, path))
    return subs


def scan_archive(stream, limit: int, languages: dict | None = None, *,
                 max_files: int | None = None, file_bytes: int | None = None):
    """Read a gzipped source archive in memory.

    Returns ``(files, paths, lfs, notes, truncated)`` where each note is
    ``(text, incomplete)``: only the notes that actually cost coverage mark the
    run incomplete, and ``truncated`` lists the kept files whose stored text is
    a head-cut of a larger body (oversized locks). Only small text files that
    carry requirements are kept; every other regular file contributes its path
    and, optionally, its byte count to the language estimate. No member is
    written to disk and no content outside the kept set is decoded.

    The member list is read twice: first for headers only, then for the chosen
    bodies. Priority files (manifests and CI matrices) are selected before any
    byte budget is spent, so one archive always yields one requirement set.
    ``max_files`` / ``file_bytes`` override the default read budgets; files the
    budget skipped are listed item by item in the notes.
    """
    max_files = _MAX_FILES if max_files is None else max_files
    file_bytes = _FILE_BYTES if file_bytes is None else file_bytes
    files: dict = {}
    paths: list = []
    lfs: dict = {}
    notes: list = []
    truncated: set = set()
    unsafe, headers = [], []
    try:
        probe = tarfile.open(fileobj=stream, mode='r|gz')
    except (tarfile.TarError, OSError, EOFError) as exc:
        notes.append((f'源码包无法解包：{type(exc).__name__}：{exc}', True))
        return files, paths, lfs, notes, truncated
    try:
        for member in probe:
            path = _tar_path(member.name)
            if path == '':
                continue
            if path is None:
                if member.isfile():
                    unsafe.append(member.name[:120])
                continue
            if (member.islnk() or member.issym() or not member.isfile() or
                    any(part in _IGNORE for part in PurePosixPath(path).parts[:-1])):
                continue
            if type(member.size) is not int or member.size < 0:
                notes.append((f'{path}：成员大小无效，已跳过', False))
                continue
            headers.append((path, member.size))
            if languages is not None:
                ext = PurePosixPath(path).suffix.lower().lstrip('.')
                language = _LANGUAGE_BY_EXT.get(ext)
                if language:
                    languages[language] = languages.get(language, 0) + member.size
    except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
        notes.append((f'源码包读取中断：{type(exc).__name__}：{exc}', True))
    finally:
        probe.close()
    for name in unsafe:
        notes.append((f'源码包含不安全路径，已忽略：{name}', True))

    paths = [path for path, _ in headers]
    kept = [(path, size) for path, size in headers if _keep_file(path)]
    priority = sorted((item for item in kept if _priority(item[0])), key=lambda i: i[0])
    rest = sorted((item for item in kept if not _priority(item[0])), key=lambda i: i[0])
    chosen: list = []
    used = 0
    # The count budget caps priority files too: a monorepo with hundreds of
    # manifests must not read unbounded. What the cap drops is listed below.
    for path, size in priority:
        if len(chosen) >= max_files:
            break
        chosen.append(path)
    for path, size in rest:
        if len(chosen) >= max_files or used + size > limit:
            continue
        chosen.append(path)
        used += size
    # Any archive larger than the byte budget is reported, even when every
    # requirement file still fitted: the reader deserves to know coverage stopped.
    stopped = (sum(size for _, size in headers) > limit
               or len(chosen) < len(kept))
    selected = set(chosen)
    dropped = [path for path, _ in kept
               if path not in selected and _is_manifest(path)]

    if chosen:
        try:
            stream.seek(0)
        except (AttributeError, OSError, ValueError):
            pass
        try:
            archive = tarfile.open(fileobj=stream, mode='r|gz')
        except (tarfile.TarError, OSError, EOFError) as exc:
            notes.append((f'源码包无法解包：{type(exc).__name__}：{exc}', True))
            return files, paths, lfs, notes, truncated
        try:
            for member in archive:
                path = _tar_path(member.name)
                if path is None or path not in selected:
                    continue
                handle = archive.extractfile(member)
                if handle is None:
                    continue
                data = handle.read(member.size)
                if len(data) > file_bytes:
                    # A lock file's declared floor sits in its first lines, so the head
                    # is still worth reading; other oversized files stay path-only.
                    if PurePosixPath(path).name in _LOCKS:
                        try:
                            files[path] = data[:_HEAD_BYTES].decode('utf-8-sig')
                            # Only a body the head actually cut counts as truncated;
                            # a small `file_bytes` override must not mislabel a
                            # lock the head read in full.
                            if len(data) > _HEAD_BYTES:
                                truncated.add(path)
                                notes.append((f'{path}：{len(data)} 字节，内容不完整（已截断），'
                                              f'仅读取开头 {_HEAD_BYTES // 1024} KB。', False))
                            continue
                        except UnicodeDecodeError:
                            pass
                    notes.append((f'{path}：单文件超过 {file_bytes} 字节上限，仅记录路径。', False))
                    continue
                try:
                    text = data.decode('utf-8-sig')
                except UnicodeDecodeError:
                    continue
                lfs_size = _lfs_size(text)
                if lfs_size is not None:
                    lfs[path] = lfs_size
                files[path] = text
        except (tarfile.TarError, OSError, EOFError, ValueError) as exc:
            notes.append((f'源码包读取中断：{type(exc).__name__}：{exc}', True))
        finally:
            archive.close()

    if stopped:
        # Files the read budget skipped are listed item by item so the reader can
        # see exactly what coverage lost; the list is capped to keep notes sane.
        skipped = [path for path, _ in kept if path not in selected]
        shown = '、'.join(skipped[:_NOTE_LIST_CAP])
        extra = f' 等 {len(skipped)} 个' if len(skipped) > _NOTE_LIST_CAP else ''
        budget = f'读取预算（最多 {max_files} 个文件 / {limit} 字节上限）用尽'
        if dropped:
            notes.append((f'{budget}；{len(skipped)} 个文件未读取（含 {len(dropped)} 个清单）：'
                          f'{shown}{extra}，覆盖范围不完整。', True))
        elif skipped:
            notes.append((f'{budget}；{len(skipped)} 个文件未读取：{shown}{extra}，'
                          f'全部清单已读取，结论不受影响。', False))
        else:
            notes.append((f'源码包解压后超过 {limit} 字节上限，已停止读取正文；'
                          f'全部清单已在前 {len(files)} 个文件中读到，结论不受影响。', False))
    return files, paths, lfs, notes, truncated


class _Run:
    def __init__(self, repo, timeout: float | None = None):
        self.base = '/repos/' + repo
        self.deadline = monotonic() + (_TOTAL_SECONDS if timeout is None else timeout)
        self.blocked = False
        self.report = dict(repo=repo, sha='', languages={}, files={}, paths=[],
                           lfs={}, truncated=[], complete=True, notes=[], network=[])

    def note(self, message, *, incomplete=True):
        if incomplete:
            self.report['complete'] = False
        if message not in self.report['notes']:
            self.report['notes'].append(message)

    def share(self, fraction):
        now = monotonic()
        return now + max(0, self.deadline - now) * fraction

    def request(self, host, path, method, limit, *, required, until=None, purpose='probe',
                success_outcome='可连通'):
        if self.blocked and host == _API:
            self.note('GitHub 已限流，未继续请求。', incomplete=required)
            return None
        deadline = self.deadline if until is None else min(self.deadline, until)
        start = monotonic()
        if start >= deadline:
            self.note('采集时间预算已用尽，本次请求未发出。', incomplete=required)
            return None
        at = datetime.now(timezone.utc).isoformat(timespec='milliseconds')
        target = f'https://{host}{path}'
        attempts, backoff = 0, 1.0
        while True:
            attempts += 1
            status, outcome, detail, body = _bounded_exchange(
                host, method, path, limit, min(deadline, start + _REQUEST_SECONDS))
            if outcome == '请求限流':
                # The anonymous quota is hourly, but a short Retry-After or a
                # burst limit recovers within seconds: back off exponentially,
                # at most three attempts, and never past the deadline.
                if attempts >= 3 or deadline - monotonic() < backoff:
                    break
                sleep(backoff)
                backoff *= 2
                continue
            if outcome == 'HTTP 请求失败' and status is not None and status >= 500:
                # A 5xx usually clears within seconds: back off exponentially,
                # at most four attempts, never past the deadline. A bare 403 is
                # not retried: without rate-limit headers it is a persistent
                # refusal (private or removed repository), and the rate-limited
                # 403 is classified 请求限流 above with its own backoff.
                if attempts >= 4 or deadline - monotonic() < backoff:
                    break
                sleep(backoff)
                backoff *= 2
                continue
            transient = outcome in ('安全连接失败', '连接或响应异常', '请求超时')
            if not transient or attempts >= 2 or deadline - monotonic() < 1.5:
                break
            sleep(0.4)
        if attempts > 1:
            detail = f'{detail}（自动重试 {attempts - 1} 次）'
        if body is not None and success_outcome != '可连通':
            outcome = success_outcome
        self.report['network'].append(dict(target=target, at=at, ms=int((monotonic() - start) * 1000),
                                           status=status, outcome=outcome, detail=detail,
                                           purpose=purpose, required=required))
        if body is None:
            self.note(f'{target}：{outcome}；{detail}', incomplete=required)
        if host == _API and outcome == '请求限流':
            self.blocked = True
        return body

    def api(self, suffix, limit=1024 * 1024, *, required=True, until=None, purpose='probe'):
        path = self.base + suffix
        body = self.request(_API, path, 'GET', limit, required=required, until=until,
                            purpose=purpose)
        if body is not None:
            try:
                value = json.loads(body)
                if not isinstance(value, dict):
                    raise ValueError('预期 JSON 对象')
                return value
            except (ValueError, RecursionError) as exc:
                self.note(f'{path}：GitHub 响应解析失败（{exc}）', incomplete=required)
        return None


def _budget_covers(cached: dict, max_files: int | None, max_file_bytes: int | None) -> bool:
    """Whether a cached snapshot was read at least as deep as this request.

    Snapshots saved before the budget was recorded count as the historical
    defaults, so a deeper ``--max-files`` re-fetches instead of being served a
    shallower snapshot.
    """
    want_files = _MAX_FILES if max_files is None else max_files
    want_bytes = _FILE_BYTES if max_file_bytes is None else max_file_bytes
    have_files = cached.get('max_files')
    have_bytes = cached.get('max_file_bytes')
    if not isinstance(have_files, int):
        have_files = _MAX_FILES
    if not isinstance(have_bytes, int):
        have_bytes = _FILE_BYTES
    return have_files >= want_files and have_bytes >= want_bytes


def fetch_repo(repo: str, *, max_files: int | None = None,
               max_file_bytes: int | None = None, use_cache: bool = False,
               timeout: float | None = None) -> dict:
    """Fetch one public owner/repo with at most one SHA lookup and one archive GET.

    With ``use_cache`` a fresh (≤24h) snapshot is loaded from the local cache and
    GitHub is not contacted for it again; dependency-source probes stay live.
    A cached snapshot is only served when it was read at least as deep as this
    request's ``max_files`` / ``max_file_bytes`` budget. ``timeout`` caps the
    whole run in seconds (default ``_TOTAL_SECONDS``).
    """
    run = _Run(repo if isinstance(repo, str) else '', timeout=timeout)
    report = run.report
    if not isinstance(repo, str) or not _REPO.fullmatch(repo) or repo.split('/')[1] in ('.', '..'):
        run.note('仓库名无效；应为 owner/repo。未发出网络请求。')
        return report
    cached = load_snapshot(repo) if use_cache else None
    if cached is not None and _budget_covers(cached, max_files, max_file_bytes):
        report.update(cached)
        run.note('本次结果来自 24 小时内的本地缓存，未重新抓取源码包；'
                 '依赖源连通性仍为实时探测。', incomplete=False)
    else:
        _fetch_fresh(run, repo, max_files=max_files, max_file_bytes=max_file_bytes,
                     use_cache=use_cache)
    names = {path.rsplit('/', 1)[-1] for path in report['paths']}
    probes = [(host, path) for host, path, markers, langs in _SOURCES
              if not markers.isdisjoint(names) or not langs.isdisjoint(report['languages'])]
    for i, (host, path) in enumerate(probes):
        run.request(host, path, 'HEAD', 0, required=False, until=run.share(1 / (len(probes) - i)))
    return report


def _fetch_fresh(run: _Run, repo: str, *, max_files: int | None,
                 max_file_bytes: int | None, use_cache: bool) -> None:
    """The uncached path: one commit lookup, one archive GET, one archive scan."""
    report = run.report
    # The commit lookup only pins the snapshot to a SHA. It is the one request in
    # the whole run that answers from the rate-limited REST API, so a refusal here
    # must not end the analysis: the archive endpoint is not governed by that
    # quota, and `HEAD` resolves to the default branch just as well.
    commit = run.api('/commits/HEAD', 64 * 1024, required=False, purpose='acquire')
    sha = commit.get('sha') if isinstance(commit, dict) else None
    if _sha(sha):
        report['sha'] = sha
        archive_path = f'/{quote(repo, safe="/")}/tar.gz/{sha}'
    else:
        report['ref'] = 'HEAD'
        archive_path = f'/{quote(repo, safe="/")}/tar.gz/HEAD'
        run.note('未取到提交号（接口限流或不可用），改用默认分支最新快照；'
                 '报告标注为「分支快照」，兼容性结论仍然有效。', incomplete=False)
    body = run.request(_CODELOAD, archive_path, 'GET', _ARCHIVE_BYTES + _ARCHIVE_SLACK,
                       required=True, purpose='acquire')
    if body is not None:
        languages: dict = {}
        files, paths, lfs, notes, truncated = scan_archive(BytesIO(body), _ARCHIVE_BYTES, languages,
                                                           max_files=max_files, file_bytes=max_file_bytes)
        report.update(files=files, paths=paths, lfs=lfs, languages=languages,
                      truncated=sorted(truncated))
        for note, incomplete in notes:
            run.note(note, incomplete=incomplete)
        gitmodules = files.get('.gitmodules')
        if gitmodules is not None:
            # GitHub's tar.gz omits submodule content; say per submodule which
            # requirement sources stayed unread instead of reporting silence.
            for name, sub_path in parse_gitmodules(gitmodules):
                where = sub_path or name
                run.note(f'submodule「{name}」（{where}）：内容未随源码包提供，'
                         f'其中的清单与文档要求（如 package.json、pyproject.toml、'
                         f'Cargo.toml 或 CUDA/驱动版本说明）未读取。', incomplete=False)
        for pointer, size in lfs.items():
            run.note(f'{pointer}：Git LFS 指针（实际内容约 {size} 字节未下载）；'
                     f'该模型/二进制资产的运行时要求（如内存、GPU、CUDA 版本）未读取。',
                     incomplete=False)
        run.note('语言占比按源码包文件扩展名估算。', incomplete=False)
        if not paths:
            run.note('源码包中未识别到可用文件路径。')
        if use_cache:
            save_snapshot(repo, report, ref=report.get('sha') or report.get('ref', 'HEAD'),
                          max_files=_MAX_FILES if max_files is None else max_files,
                          max_file_bytes=_FILE_BYTES if max_file_bytes is None else max_file_bytes)


_RAW = 'raw.githubusercontent.com'
_MAX_EXTERNAL_TARGETS = 5
_EXTERNAL_TOTAL_BYTES = 256 * 1024
_EXTERNAL_SECONDS = 20.0


def fetch_external_workflows(files: dict, network_log: list, *,
                             use_cache: bool = True) -> dict:
    """Read the external reusable workflows the snapshot references.

    Returns ``{target: text}`` for every workflow fetched (or served from the
    ≤24h cache); each request is logged into ``network_log`` like any other
    fetch, with the success outcome ``外部工作流已读取``. Failures are logged
    but never raise and never mark the run incomplete: the caller falls back to
    reporting the reference as unread.
    """
    from .detect.other_manifests import external_workflow_targets, parse_external_target
    result: dict = {}
    targets = external_workflow_targets(files)[:_MAX_EXTERNAL_TARGETS]
    if not targets:
        return result
    run = _Run('', timeout=_EXTERNAL_SECONDS)
    budget = _EXTERNAL_TOTAL_BYTES
    for target in targets:
        parsed = parse_external_target(target)
        if parsed is None:
            continue
        owner_repo, workflow_path, ref = parsed
        cached = load_workflow(target) if use_cache else None
        if cached is not None:
            result[target] = cached
            network_log.append(dict(
                target=f'https://{_RAW}/{owner_repo}/{ref}{workflow_path}',
                at=datetime.now(timezone.utc).isoformat(timespec='milliseconds'),
                ms=0, status=200, outcome='外部工作流已读取（本地缓存）',
                detail='24 小时内的本地缓存，未重新请求', purpose='acquire', required=False))
            continue
        body = run.request(_RAW, f'/{owner_repo}/{ref}{workflow_path}', 'GET', budget,
                           required=False, purpose='acquire',
                           success_outcome='外部工作流已读取')
        if body is None or not body:
            continue
        budget -= len(body)
        text = body.decode('utf-8-sig', errors='replace')
        if not text.strip():
            continue
        result[target] = text
        if use_cache:
            save_workflow(target, text)
    network_log.extend(run.report['network'])
    return result
