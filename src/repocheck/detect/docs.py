"""Requirements stated in README/INSTALL prose.

Only strict sentence patterns are trusted: a require word (or a
"Requirements" list item) plus a known tool name plus a version number.
Everything else in prose is ignored, so an enthusiastic README cannot
invent requirements the project never stated.
"""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from typing import Dict, List, Tuple

from ..contracts import (
    Evidence, Origin, RECOMMENDED, Requirement, ValueType,
)

# (tool + version regex, probe key, dimension, scope)
_TOOLS: List[Tuple[str, str, str, str]] = [
    (r'\bCUDA\b[\s:=~>-]*(?:version\s+|v\.?\s*)?(\d+(?:\.\d+){0,2})',
     'cuda', 'system_lib', 'run'),
    (r'\bNVIDIA\b[^.\n]{0,24}?\b[Dd]river\b[\s:=~>-]*(?:version\s+|v\.?\s*)?(\d+(?:\.\d+){0,2})',
     'nvidia-driver', 'runtime', 'run'),
    (r'\bGCC\b[\s:=~>-]*(?:version\s+|v\.?\s*)?(\d+(?:\.\d+){0,2})',
     'gcc', 'runtime', 'build'),
    (r'\bG\+\+[\s:=~>-]*(?:version\s+|v\.?\s*)?(\d+(?:\.\d+){0,2})',
     'g++', 'runtime', 'build'),
    (r'\bClang\b[\s:=~>-]*(?:version\s+|v\.?\s*)?(\d+(?:\.\d+){0,2})',
     'clang', 'runtime', 'build'),
    (r'\bCMake\b[\s:=~>-]*(?:version\s+|v\.?\s*)?(\d+(?:\.\d+){0,2})',
     'cmake', 'runtime', 'build'),
    (r'\bNinja\b[\s:=~>-]*(?:version\s+|v\.?\s*)?(\d+(?:\.\d+){0,2})',
     'ninja', 'runtime', 'build'),
    (r'\bGNU\s+[Mm]ake\b[\s:=~>-]*(?:version\s+)?(\d+(?:\.\d+){0,2})',
     'make', 'runtime', 'build'),
    (r'\bmake\s*(?:>=|≥)\s*(\d+(?:\.\d+){0,2})',
     'make', 'runtime', 'build'),
    (r'\bOpenJDK\b[\s:=~>-]*(?:version\s+)?(\d+(?:\.\d+){0,2})',
     'java', 'runtime', 'run'),
    (r'\bJDK\b[\s:=~>-]*(?:version\s+)?(\d+(?:\.\d+){0,2})',
     'java', 'runtime', 'run'),
    (r'\bJava\b(?:\s+(?:SE|JRE|Runtime))?\s*(?:>=|≥|version\s+|v)?\s*(\d+(?:\.\d+){0,2})',
     'java', 'runtime', 'run'),
    (r'\bMaven\b[\s:=~>-]*(?:version\s+)?(\d+(?:\.\d+){0,2})',
     'mvn', 'runtime', 'build'),
    (r'\bGradle\b[\s:=~>-]*(?:version\s+)?(\d+(?:\.\d+){0,2})',
     'gradle', 'runtime', 'build'),
]

_REQUIRES = re.compile(
    r'(?:\b(?:requir(?:e[sd]?|ing|ements?)|prerequisites?|need[sd]?|needed|needing|mandatory)'
    r'|必须|需要|要求|依赖|至少)', re.IGNORECASE)
_NEGATION = re.compile(
    r'(?:\bdoes\s+not\b|\bdon(?:\'|’)t\b|\bdoesn(?:\'|’)t\b|\bno\s+longer\b'
    r'|\bnot\s+(?:require|need|recommended)\b|\boptional\b|\bwithout\b'
    r'|不需要|无需|无须|不要求|不必|可选)', re.IGNORECASE)
_SECTION = re.compile(
    r'^\s{0,3}(?:#+\s*)?(?:\*\*)?\s*'
    r'(?:Requirements?|Prerequisites?|Build requirements?|Environment|环境要求|前置条件|依赖环境|系统要求)'
    r'\s*:?\s*(?:\*\*)?\s*$', re.IGNORECASE)
_HEADING = re.compile(r'^\s{0,3}#{1,6}\s')
_LIST_ITEM = re.compile(r'^\s{0,8}(?:[-*+]|\d+[.)])\s+')


def _version_key(text: str) -> Tuple[int, ...]:
    return tuple(int(part) for part in text.split('.') if part.isdigit())


def _scan_doc(text: str, path: str, best: Dict[str, tuple]) -> None:
    in_section = False
    fence = False
    for number, line in enumerate(text.splitlines(), 1):
        stripped = line.strip()
        if stripped.startswith(('```', '~~~')):
            fence = not fence
            continue
        if fence or not stripped:
            continue
        if _HEADING.match(line) or _SECTION.match(line):
            in_section = bool(_SECTION.match(line))
            continue
        if not (_REQUIRES.search(line) or (in_section and _LIST_ITEM.match(line))):
            continue
        if _NEGATION.search(line) or 'shields.io' in line:
            continue
        for pattern, key, dimension, scope in _TOOLS:
            match = re.search(pattern, line, re.IGNORECASE)
            if not match:
                continue
            version = match.group(1)
            current = best.get(key)
            if current is None or _version_key(version) > _version_key(current[2]):
                best[key] = (dimension, scope, version, path, number, stripped[:200])


def detect_doc_requirements(files: Dict[str, str], paths: List[str]) -> List[Requirement]:
    """Extract toolchain requirements stated in root README/INSTALL and docs/*.md."""
    best: Dict[str, tuple] = {}
    for path in sorted(set(paths).union(files)):
        if path not in files:
            continue
        pure = PurePosixPath(str(path))
        name = pure.name
        at_root = not pure.parts[:-1]
        is_readme = at_root and name.upper().startswith(('README', 'INSTALL'))
        is_doc = (len(pure.parts) == 2 and pure.parts[0] == 'docs'
                  and pure.suffix.lower() == '.md')
        if is_readme or is_doc:
            _scan_doc(files[path], str(path), best)
    out: List[Requirement] = []
    for key, (dimension, scope, version, path, number, quote) in sorted(best.items()):
        out.append(Requirement(
            id=f'docs.{scope}.{key}',
            category='system_lib' if dimension == 'system_lib' else 'runtime',
            key=key,
            minimum=version,
            recommended=None,
            value_type=ValueType.SEMVER,
            unit=None,
            origin=Origin.DECLARED,
            source=f'{path}:doc',
            dimension=dimension,
            hardness=RECOMMENDED,
            scope=scope,
            evidence=Evidence(source='doc', grade='C', path=path, line=number,
                              quote=quote),
        ))
    return out
