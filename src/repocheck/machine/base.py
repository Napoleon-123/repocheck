"""Shared rules for probing the local machine.

Everything here only runs commands that live in trusted directories. The result
of a probe is plain data (:class:`repocheck.contracts.MachineProfile`); nothing
outside this package may run system commands to learn about the machine.
"""
from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable

HOME_BIN = str(Path.home() / '.cargo' / 'bin')
# Directories whose binaries RepoCheck is willing to execute. Anything that only
# wins on PATH (for example a `node` script inside an untrusted directory) is recorded as unverified.
TRUSTED_DIRS = ('/opt/homebrew/bin', '/usr/local/bin', '/usr/local/go/bin', '/usr/bin', '/bin', HOME_BIN)
# Fixed system binaries used for OS-level probes. Looked up by directory, never through PATH.
SYSTEM_DIRS = ('/usr/bin', '/bin', '/usr/sbin', '/sbin')

NUM = r'(?:0|[1-9][0-9]{0,8})'
RELEASE = rf'{NUM}\.{NUM}(?:\.{NUM})?'


def _clean_env() -> dict[str, str]:
    return {'PATH': os.pathsep.join(TRUSTED_DIRS), 'HOME': str(Path.home()), 'LC_ALL': 'C',
            'GOTOOLCHAIN': 'local', 'GOWORK': 'off', 'GOENV': 'off', 'GOPROXY': 'off',
            'RUSTUP_AUTO_INSTALL': '0'}


def _execute(executable: str, args: list[str], timeout: float) -> str | None:
    """Run a trusted executable and return merged output, or None when it failed or timed out."""
    try:
        proc = subprocess.run([executable, *args], cwd='/', env=_clean_env(), timeout=timeout,
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                              text=True, encoding='utf-8', errors='replace')
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout.strip() if proc.returncode == 0 else None


def locate(binary: str) -> tuple[str | None, str]:
    """Resolve `binary` the way a shell would, but refuse to run an untrusted winner.

    Returns the executable path (or None) plus a reason: ``not-installed`` or ``untrusted``.

    The directory is checked without resolving symlinks: Homebrew and similar
    package managers populate their bin directory with symlinks into a cellar.

    A GUI-launched app inherits a minimal PATH that usually omits ``/opt/homebrew/bin``
    and ``~/.cargo/bin``, so a tool the user plainly has would look "not installed".
    When the shell cannot resolve the name at all we therefore fall back to the same
    trusted directories we are willing to execute from. We do *not* fall back when PATH
    does resolve, but to an untrusted location: silently running a different binary than
    the user's shell would pick is worse than reporting it as unverified.
    """
    found = shutil.which(binary)
    if not found:
        for directory in TRUSTED_DIRS:
            candidate = os.path.join(directory, binary)
            if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
                return candidate, ''
        return None, 'not-installed'
    if os.path.dirname(found) not in TRUSTED_DIRS:
        return None, 'untrusted'
    return found, ''


def run_trusted(args: list[str], timeout: float = 3.0) -> str | None:
    """Run `args[0]` only if the PATH winner is in a trusted directory."""
    executable, _ = locate(args[0])
    if executable is None:
        return None
    return _execute(executable, list(args[1:]), timeout)


def run_system(args: list[str], timeout: float = 3.0) -> str | None:
    """Run a fixed system binary by directory lookup; PATH is never consulted."""
    for directory in SYSTEM_DIRS:
        candidate = os.path.join(directory, args[0])
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return _execute(candidate, list(args[1:]), timeout)
    return None


def read_file(path: str) -> str:
    try:
        with open(path, encoding='utf-8', errors='replace') as f:
            return f.read().strip()
    except OSError:
        return ''


# name -> (command, arguments, version pattern). `python` and `pip` are special-cased
# because the interpreter that runs RepoCheck is the only Python we report.
TOOL_COMMANDS: dict[str, tuple[str, list[str], str]] = {
    'node': ('node', ['--version'], rf'v?({NUM}\.{NUM}\.{NUM})'),
    'npm': ('npm', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'yarn': ('yarn', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'pnpm': ('pnpm', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'bun': ('bun', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'cargo': ('cargo', ['--version'], rf'cargo ({RELEASE})'),
    'rustc': ('rustc', ['--version'], rf'rustc ({RELEASE})'),
    'rustup': ('rustup', ['--version'], rf'rustup ({RELEASE})'),
    'go': ('go', ['version'], rf'go version go({RELEASE}) [a-z0-9]+/[a-z0-9]+'),
    'java': ('java', ['-version'], r'version "(\d+(?:\.\d+)*)'),
    'docker': ('docker', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'git': ('git', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'cmake': ('cmake', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'gcc': ('gcc', ['-dumpversion'], rf'({NUM}(?:\.{NUM}){{0,2}})'),
    'g++': ('g++', ['-dumpversion'], rf'({NUM}(?:\.{NUM}){{0,2}})'),
    'clang': ('clang', ['--version'], rf'clang version ({RELEASE})'),
    'make': ('make', ['--version'], rf'GNU Make ({RELEASE})'),
    'ninja': ('ninja', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'php': ('php', ['-v'], rf'PHP ({NUM}\.{NUM}\.{NUM})'),
    'ruby': ('ruby', ['--version'], rf'ruby ({NUM}\.{NUM}\.{NUM})'),
    'composer': ('composer', ['--version'], rf'Composer version ({NUM}\.{NUM}\.{NUM})'),
    'mvn': ('mvn', ['-v'], rf'Apache Maven ({NUM}\.{NUM}\.{NUM})'),
    'gradle': ('gradle', ['--version'], rf'Gradle ({RELEASE})'),
    'dotnet': ('dotnet', ['--version'], rf'({NUM}\.{NUM}\.{NUM})'),
    'elixir': ('elixir', ['--version'], rf'Elixir ({NUM}\.{NUM}\.{NUM})'),
    'mix': ('mix', ['--version'], rf'Mix ({NUM}\.{NUM}\.{NUM})'),
    'swift': ('swift', ['--version'], rf'Swift version ({RELEASE})'),
    'R': ('Rscript', ['--version'], rf'version ({NUM}\.{NUM}\.{NUM})'),
    'julia': ('julia', ['--version'], rf'julia version ({NUM}\.{NUM}\.{NUM})'),
    'dart': ('dart', ['--version'], rf'Dart SDK version: ({NUM}\.{NUM}\.{NUM})'),
    'ghc': ('ghc', ['--version'], rf'version ({NUM}\.{NUM}\.{NUM})'),
    'perl': ('perl', ['-v'], rf'v({NUM}\.{NUM}\.{NUM})'),
    'zig': ('zig', ['version'], rf'^({NUM}\.{NUM}\.{NUM})'),
    'bazel': ('bazel', ['--version'], rf'bazel ({NUM}\.{NUM}\.{NUM})'),
    'scala': ('scala', ['-version'], rf'Scala (?:code runner|compiler) version ({NUM}\.{NUM}\.{NUM})'),
    'crystal': ('crystal', ['--version'], rf'Crystal ({NUM}\.{NUM}\.{NUM})'),
    'nim': ('nim', ['--version'], rf'Nim Compiler Version ({NUM}\.{NUM}\.{NUM})'),
    'ocaml': ('ocaml', ['-version'], rf'version ({NUM}\.{NUM}\.{NUM})'),
    'nix': ('nix', ['--version'], rf'nix \(Nix\) ({NUM}\.{NUM})'),
    'conda': ('conda', ['--version'], rf'conda ({NUM}\.{NUM}\.{NUM})'),
    'pod': ('pod', ['--version'], rf'^({NUM}\.{NUM}\.{NUM})'),
    'lua': ('lua', ['-v'], rf'Lua ({NUM}\.{NUM}\.{NUM})'),
    'deno': ('deno', ['--version'], rf'deno ({NUM}\.{NUM}\.{NUM})'),
    'stack': ('stack', ['--version'], rf'Version ({NUM}\.{NUM}\.{NUM})'),
    'fpm': ('fpm', ['--version'], rf'Version:? ({NUM}\.{NUM}\.{NUM})'),
}

YES, NO, MAYBE = '已满足', '不满足', '无法判断'


def probe_tools() -> tuple[dict[str, str], dict[str, str]]:
    """Return (installed tool versions, commands that exist but were not executed)."""
    tools = {'python': platform.python_version()}
    unverified: dict[str, str] = {}
    pip = _execute(sys.executable, ['-m', 'pip', '--version'], 3.0)
    if pip:
        tools['pip'] = pip.split()[1] if len(pip.split()) > 1 else pip
    for name, (binary, args, pattern) in TOOL_COMMANDS.items():
        executable, reason = locate(binary)
        if executable is None:
            if reason == 'untrusted':
                unverified[name] = 'PATH 首选命令不在可信目录，未执行：' + str(shutil.which(binary))
            continue
        output = _execute(executable, args, 3.0)
        match = re.search(pattern, output) if output else None
        if match:
            tools[name] = match.group(1)
        else:
            unverified[name] = '探测失败或无法识别输出'
    return tools, unverified


# Keys used by the manifest detectors. `node-platform` asks Node itself for
# `process.platform` and `process.arch`, which is the vocabulary package.json uses.
DETECTOR_COMMANDS: dict[str, tuple[str, list[str], str]] = {
    **TOOL_COMMANDS,
    'node-platform': ('node', ['-p', 'process.platform + " " + process.arch'], r'([a-z0-9]+ [a-z0-9_]+)'),
}


def probe_tool(key: str, commands: dict[str, tuple[str, list[str], str]] = DETECTOR_COMMANDS,
               locate_fn: Callable[[str], tuple[str | None, str]] = locate,
               execute_fn: Callable[[str, list[str], float], str | None] = _execute) -> tuple[str, str]:
    """Probe one tool for a detector: (YES, version) / (NO, reason) / (MAYBE, reason)."""
    binary, args, pattern = commands[key]
    if os.name != 'posix':
        return MAYBE, '此平台未配置可信探测目录'
    executable, reason = locate_fn(binary)
    if executable is None:
        if reason == 'untrusted':
            return MAYBE, 'PATH 首选命令不在可信目录，未执行：' + str(shutil.which(binary))
        return NO, '本机 PATH 未找到 ' + binary
    output = execute_fn(executable, args, 3.0)
    match = re.fullmatch(pattern, output) if output else None
    return (YES, match[1]) if match else (MAYBE, '探测失败或无法识别输出')


def python_packages() -> dict[str, str]:
    """Installed distributions of the interpreter that runs RepoCheck, lowercased name -> version."""
    from importlib import metadata
    packages = {}
    try:
        for dist in metadata.distributions():
            name, version = dist.metadata['Name'], dist.version
            if name and version:
                packages[name.lower()] = version
    except (ValueError, TypeError, KeyError, AttributeError, OSError, RecursionError):
        # A single broken distribution must not hide the rest of the environment.
        pass
    return packages
