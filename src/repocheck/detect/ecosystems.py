"""Maven, Gradle, Composer, Bundler, .NET, Elixir and SwiftPM declarations.

These ecosystems have no dependency resolver here. Only the runtime or toolchain
version written in the manifest is read. Java pins are a hard gate (a JVM project
without its JDK cannot be built); the other ecosystems stay recommendations in
the build column: a library the user merely consumes must not be declared
"不满足" just because this machine has no PHP runtime installed.
"""
from __future__ import annotations

import json
import re
from pathlib import PurePosixPath
from typing import Dict, List, Optional, Tuple

from ..contracts import Evidence, HARD, Origin, RECOMMENDED, Requirement, ValueType

_JAVA = re.compile(r'<(?:java\.version|maven\.compiler\.release|maven\.compiler\.source|'
                   r'maven\.compiler\.target)>\s*([\w.]+)\s*<')
_GRADLE = re.compile(r'(?:sourceCompatibility|targetCompatibility)\s*=?\s*'
                     r'(?:JavaVersion\.)?(?:VERSION_)?["\']?(\d+(?:[._]\d+)*)')
_KOTLIN_JVM = re.compile(r'jvmTarget\s*=?\s*["\']([\d.]+)["\']')
_GEMFILE_RUBY = re.compile(r'^\s*ruby\s+[\'"]([^\'"]+)[\'"]', re.MULTILINE)
_GEMSPEC_RUBY = re.compile(r'required_ruby_version\s*=\s*[\'"]([^\'"]+)[\'"]')
_CS_TFM = re.compile(r'<TargetFrameworks?>\s*net(\d+)\.(\d+)[^<]*</TargetFrameworks?>')
_MIX_ELIXIR = re.compile(r'elixir:\s*["\']([^"\']+)["\']')
_SWIFT_TOOLS = re.compile(r'swift-tools-version:\s*([\d.]+)')
_R_DEPENDS = re.compile(r'^Depends:((?:[^\n]*\n)(?:[ \t]+[^\n]*\n)*)', re.MULTILINE)
_R_MIN = re.compile(r'\bR\s*\(\s*>=\s*([\d.]+)\s*\)')
_JULIA_COMPAT = re.compile(r'^julia\s*=\s*"([^"]+)"', re.MULTILINE)
_DART_ENV = re.compile(r'^environment:\s*$\n((?:[ \t]+.*\n)*)', re.MULTILINE)
_DART_SDK = re.compile(r"^\s+sdk:\s*['\"]?([^'\"\n#]+)", re.MULTILINE)
_HASKELL_TESTED = re.compile(r'tested-with\s*:\s*([^\n]+)')
_GHC = re.compile(r'==\s*!?(\d+(?:\.\d+)+)')
_PERL_CPANFILE = re.compile(r"requires\s+['\"]perl['\"]\s*,\s*['\"]([^'\"]+)['\"]")
_PERL_MAKEFILE = re.compile(r"MIN_PERL_VERSION\s*=>\s*['\"]([^'\"]+)['\"]")
_ZIG_MIN = re.compile(r'minimum_zig_version\s*=\s*"([^"]+)"')
_BAZEL_PIN = re.compile(r'^(\d+(?:\.\d+)+)')
_SBT_SCALA = re.compile(r'scalaVersion\s*:=\s*"([^"]+)"')
_CRYSTAL = re.compile(r'^\s*crystal:\s*[\'"]?([^\'"\n]+)', re.MULTILINE)
_NIM = re.compile(r'requires\s+"nim\s+([><=~^\s]*[\d.]+)"')
_OCAML = re.compile(r'"ocaml"\s*\{\s*>=\s*"([\d.]+)"')
# Podfile.lock records the CocoaPods version that generated it. That version is
# not a projec target (unlike `platform :ios`), it constrains the tool itself.
_POD_LOCK = re.compile(r'^\s*COCOAPODS:\s*([\d.]+)\s*$', re.MULTILINE)


def _line_of(text: str, pattern: str) -> Tuple[Optional[int], str]:
    for number, line in enumerate(text.splitlines(), 1):
        if pattern in line:
            return number, line
    return None, ''


def _norm_java(value: str) -> str:
    value = value.strip().replace('_', '.').lstrip('vV')
    if value.startswith('1.'):
        parts = value.split('.')
        if len(parts) >= 2 and parts[1].isdigit():
            return str(int(parts[1]))
    return value


def _norm_range(value: str) -> str:
    """Turn RubyGems/Elixir operators into the range syntax used by the comparator."""
    text = value.strip()
    text = re.sub(r'^~\>\s*', '>= ', text)
    return text


# Manifests that name a language but do not always pin its version. When the
# version is missing the requirement still exists as "this toolchain must be
# present": a Zig package cannot be built without Zig, and the machine check can
# answer that without inventing a version floor.
_PRESENCE_TOOL = {
    'DESCRIPTION': ('R', 'cran'),
    'Project.toml': ('julia', 'julia'),
    'pubspec.yaml': ('dart', 'pub'),
    'build.zig.zon': ('zig', 'zig'),
    'cpanfile': ('perl', 'cpan'),
    'Makefile.PL': ('perl', 'cpan'),
    'flake.nix': ('nix', 'nix'),
    'environment.yml': ('conda', 'conda'),
    'Podfile': ('pod', 'cocoapods'),
    'fpm.toml': ('fpm', 'fortran'),
}


def _nix_quote(text: str) -> str:
    match = re.search(r'nixpkgs\.url\s*=\s*"([^"]+)"', text)
    if match:
        return f'inputs.nixpkgs = {match.group(1)}'
    match = re.search(r'nixos-\d{2}\.\d{2}', text)
    return match.group(0) if match else ''


def _pod_quote(text: str) -> str:
    match = re.search(r"^\s*platform\s+:([a-z]+)\s*,\s*['\"]([\d.]+)['\"]", text, re.MULTILINE)
    return f'platform :{match.group(1)} {match.group(2)}（目标平台，不是宿主要求）' if match else ''


def _bazel(text: str, path: str) -> Optional[Requirement]:
    match = _BAZEL_PIN.match(text.strip())
    if not match:
        return None
    return _req(path, 1, text.strip().splitlines()[0], 'bazel', match.group(1), 'bazel')


def _scala(text: str, path: str) -> Optional[Requirement]:
    match = _SBT_SCALA.search(text)
    if not match:
        return None
    line, quote = _line_of(text, 'scalaVersion')
    return _req(path, line, quote or match.group(0), 'scala', match.group(1), 'sbt')


def _crystal(text: str, path: str) -> Optional[Requirement]:
    match = _CRYSTAL.search(text)
    if not match:
        return None
    minimum = _floor(match.group(1))
    if not minimum:
        return None
    line, quote = _line_of(text, 'crystal:')
    return _req(path, line, quote or match.group(0), 'crystal', minimum, 'shards')


def _nim(text: str, path: str) -> Optional[Requirement]:
    match = _NIM.search(text)
    if not match:
        return None
    minimum = _floor(match.group(1))
    if not minimum:
        return None
    line, quote = _line_of(text, 'requires "nim')
    return _req(path, line, quote or match.group(0), 'nim', minimum, 'nimble')


def _ocaml(text: str, path: str) -> Optional[Requirement]:
    match = _OCAML.search(text)
    if not match:
        return None
    line, quote = _line_of(text, '"ocaml"')
    return _req(path, line, quote or match.group(0), 'ocaml', '>=' + match.group(1), 'opam')


def _pod_lock(text: str, path: str) -> Optional[Requirement]:
    """`COCOAPODS:` in Podfile.lock is the only CocoaPods host-side version fact.

    `platform :ios, '13.0'` in the Podfile describes the app target, not this
    machine, so it stays context. The lock's generator version is a floor for the
    `pod` binary that will read the lock.
    """
    match = _POD_LOCK.search(text)
    if not match:
        return None
    line, quote = _line_of(text, 'COCOAPODS:')
    return _req(path, line, quote or match.group(0), 'pod', '>=' + match.group(1),
                'cocoapods')


def _presence(path: str, key: str, ecosystem: str, quote: str = '') -> Requirement:
    return _req(path, 1, quote or '清单未声明最低版本，仅要求该工具链存在', key, '', ecosystem)


def _conda_quote(text: str) -> str:
    """A conda env installs its own interpreter, so the pin is context, not a host floor."""
    for line in text.splitlines():
        match = re.match(r'\s*-\s*python\s*[=<>!]+\s*([\w.*]+)', line)
        if match:
            return f'环境内自建 python={match.group(1)}'
    return ''


def _req(path: str, line: Optional[int], quote: str, key: str, minimum: str,
         ecosystem: str, hardness: str = RECOMMENDED) -> Requirement:
    return Requirement(
        id=f'eco.build.{key}',
        category='runtime',
        key=key,
        minimum=minimum,
        recommended=None,
        value_type=ValueType.SEMVER,
        unit=None,
        origin=Origin.DECLARED,
        source=f'{path}:declared',
        dimension='runtime',
        hardness=hardness,
        scope='build',
        ecosystem=ecosystem,
        evidence=Evidence(source='manifest', grade='B', path=path, line=line,
                          quote=quote.strip()[:200]),
    )


def _maven(text: str, path: str) -> Optional[Requirement]:
    match = _JAVA.search(text)
    if not match:
        return None
    line, quote = _line_of(text, match.group(0))
    return _req(path, line, quote or match.group(0), 'java', _norm_java(match.group(1)),
                'maven', hardness=HARD)


def _gradle(text: str, path: str) -> Optional[Requirement]:
    match = _GRADLE.search(text) or _KOTLIN_JVM.search(text)
    if not match:
        return None
    line, quote = _line_of(text, match.group(0).split('=')[0].strip())
    return _req(path, line, quote or match.group(0), 'java', _norm_java(match.group(1)),
                'gradle', hardness=HARD)


def _composer(text: str, path: str) -> Optional[Requirement]:
    try:
        data = json.loads(text)
    except (ValueError, TypeError):
        return None
    require = data.get('require') if isinstance(data, dict) else None
    want = require.get('php') if isinstance(require, dict) else None
    if not isinstance(want, str) or not want.strip():
        return None
    line, quote = _line_of(text, '"php"')
    return _req(path, line, quote or want, 'php', _norm_range(want), 'composer')


def _bundler(text: str, path: str, name: str) -> Optional[Requirement]:
    match = _GEMFILE_RUBY.search(text) if name == 'Gemfile' else _GEMSPEC_RUBY.search(text)
    if not match:
        return None
    line, quote = _line_of(text, 'ruby')
    return _req(path, line, quote or match.group(0), 'ruby', _norm_range(match.group(1)), 'bundler')


def _dotnet(text: str, path: str) -> Optional[Requirement]:
    match = _CS_TFM.search(text)
    if not match:
        return None
    line, quote = _line_of(text, '<TargetFramework')
    return _req(path, line, quote or match.group(0), 'dotnet',
                f'{int(match.group(1))}.{int(match.group(2))}', 'nuget')


def _elixir(text: str, path: str) -> Optional[Requirement]:
    match = _MIX_ELIXIR.search(text)
    if not match:
        return None
    line, quote = _line_of(text, 'elixir:')
    return _req(path, line, quote or match.group(0), 'elixir', _norm_range(match.group(1)), 'hex')


def _swift(text: str, path: str) -> Optional[Requirement]:
    match = _SWIFT_TOOLS.search(text)
    if not match:
        return None
    line, quote = _line_of(text, 'swift-tools-version')
    return _req(path, line, quote or match.group(0), 'swift', match.group(1), 'swiftpm')


def _floor(value: str) -> str:
    """Reduce a toolchain range to the floor the comparator can evaluate."""
    text = value.strip().strip("'\"")
    first = text.split(',')[0].strip()
    first = re.sub(r'^(\^|~>?|>=|==|=)\s*', '', first)
    return f'>={first}' if first[:1].isdigit() else ''


def _r_package(text: str, path: str) -> Optional[Requirement]:
    block = _R_DEPENDS.search(text)
    if not block:
        return None
    match = _R_MIN.search(block.group(1))
    if not match:
        return None
    line, quote = _line_of(text, 'Depends:')
    return _req(path, line, quote or block.group(0).strip(),
                'R', '>=' + match.group(1), 'cran')


def _julia(text: str, path: str) -> Optional[Requirement]:
    match = _JULIA_COMPAT.search(text)
    if not match:
        return None
    minimum = _floor(match.group(1))
    if not minimum:
        return None
    line, quote = _line_of(text, 'julia =')
    return _req(path, line, quote or match.group(0), 'julia', minimum, 'julia')


def _dart(text: str, path: str) -> Optional[Requirement]:
    block = _DART_ENV.search(text)
    if not block:
        return None
    match = _DART_SDK.search(block.group(1))
    if not match:
        return None
    minimum = _floor(match.group(1))
    if not minimum:
        return None
    line, quote = _line_of(text, 'sdk:')
    return _req(path, line, quote or match.group(0), 'dart', minimum, 'pub')


def _haskell(text: str, path: str) -> Optional[Requirement]:
    match = _HASKELL_TESTED.search(text)
    if not match:
        return None
    versions = _GHC.findall(match.group(1))
    if not versions:
        return None
    lowest = min(versions, key=lambda v: tuple(int(p) for p in v.split('.')))
    line, quote = _line_of(text, 'tested-with')
    return _req(path, line, quote or match.group(0), 'ghc', '>=' + lowest, 'hackage')


def _perl(text: str, path: str) -> Optional[Requirement]:
    match = _PERL_CPANFILE.search(text) or _PERL_MAKEFILE.search(text)
    if not match:
        return None
    raw = match.group(1).strip().lstrip('vV')
    # Perl writes minor.patch as three digits each: 5.036 -> 5.36, 5.008001 -> 5.8.1.
    three = re.fullmatch(r'5\.(\d{3})', raw)
    six = re.fullmatch(r'5\.(\d{3})(\d{3})', raw)
    if six:
        raw = f'5.{int(six.group(1))}.{int(six.group(2))}'
    elif three:
        raw = f'5.{int(three.group(1))}'
    line, quote = _line_of(text, 'perl')
    return _req(path, line, quote or match.group(0), 'perl', '>=' + raw, 'cpan')


def _zig(text: str, path: str) -> Optional[Requirement]:
    match = _ZIG_MIN.search(text)
    if not match:
        return None
    line, quote = _line_of(text, 'minimum_zig_version')
    return _req(path, line, quote or match.group(0), 'zig', '>=' + match.group(1), 'zig')


def detect_ecosystems(files: Dict[str, str], paths: List[str]) -> List[Requirement]:
    """Extract the declared runtime version from non-Python/Node/Rust/Go manifests."""
    out: List[Requirement] = []
    seen: Dict[tuple, int] = {}
    # Shallowest first: a monorepo keeps module manifests next to the root one, and the
    # root declaration is the one that describes the project as a whole.
    ordered = sorted(set(paths).union(files),
                     key=lambda p: (str(p).count('/'), str(p)))
    for path in ordered:
        text = files.get(path)
        if text is None:
            continue
        name = PurePosixPath(str(path).replace('\\', '/')).name
        found: Optional[Requirement] = None
        if name == 'pom.xml':
            found = _maven(text, path)
        elif name in ('build.gradle', 'build.gradle.kts'):
            found = _gradle(text, path)
        elif name == 'composer.json':
            found = _composer(text, path)
        elif name in ('Gemfile', 'gems.rb') or name.endswith('.gemspec'):
            found = _bundler(text, path, name)
        elif name.endswith('.csproj') or name.endswith('.fsproj') or name.endswith('.vbproj'):
            found = _dotnet(text, path)
        elif name == 'mix.exs':
            found = _elixir(text, path)
        elif name == 'Package.swift':
            found = _swift(text, path)
        elif name == 'DESCRIPTION':
            found = _r_package(text, path)
        elif name == 'Project.toml':
            found = _julia(text, path)
        elif name == 'pubspec.yaml':
            found = _dart(text, path)
        elif name.endswith('.cabal'):
            found = _haskell(text, path)
        elif name in ('cpanfile', 'Makefile.PL'):
            found = _perl(text, path)
        elif name == 'build.zig.zon':
            found = _zig(text, path)
        elif name == '.bazelversion':
            found = _bazel(text, path)
        elif name == 'build.sbt':
            found = _scala(text, path)
        elif name == 'shard.yml':
            found = _crystal(text, path)
        elif name.endswith('.nimble'):
            found = _nim(text, path)
        elif name.endswith('.opam'):
            found = _ocaml(text, path)
        elif name == 'Podfile.lock':
            found = _pod_lock(text, path)
        if found is None:
            tool = _PRESENCE_TOOL.get(name)
            if tool is None and name.endswith('.cabal'):
                tool = ('ghc', 'hackage')
            if tool is None:
                continue
            quote = _conda_quote(text) if name == 'environment.yml' else ''
            if name == 'flake.nix':
                quote = _nix_quote(text) or quote
            elif name == 'Podfile':
                quote = _pod_quote(text) or quote
            found = _presence(path, tool[0], tool[1], quote)
        marker = (found.dimension, found.key)
        if marker in seen:
            # A presence row ("this toolchain must exist") and a lock row ("this
            # floor") describe the same tool. The versioned one answers more, so
            # it replaces the presence row instead of being dropped by file order.
            previous = out[seen[marker]]
            if not (previous.minimum or '').strip() and (found.minimum or '').strip():
                out[seen[marker]] = found
            continue
        seen[marker] = len(out)
        out.append(found)
    return out
