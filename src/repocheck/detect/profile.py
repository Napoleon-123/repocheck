"""Project profile detection.

Classification uses only repository paths and already-parsed dependency names.
No file content beyond manifests is inspected here and no command is executed.
"""
from __future__ import annotations

import tomllib
from pathlib import PurePosixPath
from typing import Dict, Iterable, List, Set

from ..contracts import Requirement

KINDS = (
    'llm_training', 'llm_inference', 'api_client', 'model_repo',
    'desktop', 'server', 'cli', 'library', 'docs', 'unrecognized',
)

RUNTIME_MANIFESTS = {
    'pyproject.toml', 'requirements.txt', 'package.json',
    'Cargo.toml', 'go.mod',
}

TRAIN_PATHS = ('train', 'finetune', 'lora', 'axolotl', 'unsloth', 'trl')
TRAIN_DEPS = {'axolotl', 'unsloth', 'trl', 'peft', 'deepspeed', 'bitsandbytes', 'accelerate'}

INFERENCE_PATHS = ('llama.cpp', 'llama_cpp', 'vllm', 'ollama', 'text-generation-webui',
                   'inference', 'serve.py', 'server.py', 'predict')
INFERENCE_DEPS = {'vllm', 'llama-cpp-python', 'ollama', 'text-generation-webui',
                  'transformers', 'torch', 'sentence-transformers'}

API_PATHS = ('openai', 'anthropic', 'api_client', 'api-client')
API_DEPS = {'openai', 'anthropic', '@anthropic-ai/sdk', 'cohere', 'together',
            'groq', 'mistralai', 'google-generativeai'}

MODEL_PATHS = ('config.json', 'model.safetensors', 'model_index.json',
               'tokenizer.json', 'tokenizer_config.json', 'generation_config.json')
MODEL_SUFFIXES = ('.gguf', '.safetensors', '.bin', '.mlc', '.onnx')

# `main.swift` is not a desktop signal: example targets carry one too.
DESKTOP_PATHS = ('src-tauri', 'tauri.conf.json', 'electron', '.xcodeproj')
DESKTOP_DEPS = {'electron', 'tauri', '@tauri-apps/cli'}

SERVER_PATHS = ('app.py', 'server.py', 'server.js', 'main.py', 'wsgi.py', 'asgi.py',
                'dockerfile', 'docker-compose')
SERVER_DEPS = {'fastapi', 'flask', 'django', 'uvicorn', 'gunicorn', 'starlette'}

CLI_PATHS = ('cli.py', 'cli.js', '__main__.py', 'cmd/', 'src/bin/', 'bin/', 'main.rs', 'clap', 'ripgrep')
# A dependency on a UI toolkit (click) is not an entry point; `__main__.py` is.
CLI_DEPS = {'clap', 'typer', 'argparse', 'ripgrep', 'httpie'}

LIBRARY_PATHS = ('__init__.py', 'lib/', 'src/', 'build.zig', 'build.zig.zon',
                 'DESCRIPTION', 'Project.toml', 'pubspec.yaml')
DOC_PATHS = ('readme', 'docs/', 'doc/', 'examples/')

PURE_PY_BACKENDS = {
    'setuptools.build_meta', 'flit_core.buildapi', 'hatchling.build',
    'poetry.core.masonry.api', 'pdm.backend',
}


def _paths_lower(paths: Iterable[str]) -> List[str]:
    return [str(path).replace('\\', '/').lower() for path in paths]


# Fixtures under test/example trees describe test cases, not what the project is.
_TEST_SEGMENTS = {'test', 'tests', 'test_suite', 'example', 'examples', 'bench', 'benches'}


def _fixture_segment(segment: str) -> bool:
    """`ios_test`, `flutter_http_example` and `test_suite` are fixtures too."""
    return (segment in _TEST_SEGMENTS or segment.startswith(('test_', 'example'))
            or segment.endswith(('_test', '_tests', 'example')))
# Python/JS entry-point names that are also ordinary package module names.
_MODULE_SCRIPTS = {'app.py', 'server.py', 'main.py', 'wsgi.py', 'asgi.py', 'cli.py', 'cli.js'}


def _matches(paths: List[str], tokens: Iterable[str], path_set: set | None = None,
             skip_test_dirs: bool = False) -> bool:
    """True when a token names a path segment, a directory prefix or a dotted suffix.

    Substring matching is deliberately narrow now: `release-please-config.json` is not
    `config.json`, and `trained_models/` is not a `train/` directory. Matching those
    used to label an MCP server as a model repository. A leading word still matches a
    file stem when it ends at a word boundary, so `train_lora.py` stays training and
    `serve.py` stays inference while `server.py` does not match `serve`.

    For kind signals (`server`, `cli`) two false positives matter:

    - `test_suite/no_std/src/main.rs` is a fixture, not the app entry;
    - `src/flask/app.py` is a package module when its directory has `__init__.py`.

    Neither should decide the project kind. Callers that ask for kind signals pass
    `path_set` and `skip_test_dirs=True`; model/training path matching keeps the old
    behaviour.
    """
    for path in paths:
        segments = path.split('/')
        name = segments[-1]
        stem = name.split('.')[0]
        if skip_test_dirs and any(_fixture_segment(segment) for segment in segments[:-1]):
            continue
        for token in tokens:
            if token.endswith('/'):
                directory = token.rstrip('/')
                if directory and (directory in segments[:-1] or path.startswith(token)):
                    return True
            elif token.startswith('.'):
                # Suffix tokens cover files (`config.json`) and bundle directories
                # (`Riot.xcodeproj/project.pbxproj`), whose name is the parent segment.
                if name.endswith(token) or any(segment.endswith(token) for segment in segments[:-1]):
                    return True
            elif name == token or token in segments:
                if path_set is not None and token in _MODULE_SCRIPTS:
                    # A module can sit in a namespace package directory
                    # (`src/flask/sansio/app.py`), so any ancestor package counts.
                    ancestors = ['/'.join(segments[:i]) for i in range(1, len(segments))]
                    if any(f'{ancestor}/__init__.py' in path_set for ancestor in ancestors):
                        continue
                return True
            elif '.' not in token and (stem == token or stem.startswith(token + '_')):
                return True
    return False


def classify(paths: List[str], requirements: List[Requirement]) -> str:
    lowered = _paths_lower(paths)
    deps = {str(r.key).lower() for r in requirements}
    # Both families appear in a serving project (vllm ships `vllm/lora` and a `trl`
    # integration), so weigh declared dependencies and count the matching signals
    # instead of letting the first token win. A declared training dependency still
    # outranks paths, because that is what the project actually does.
    train = len([t for t in TRAIN_PATHS if _matches(lowered, [t])]) + (2 if deps & TRAIN_DEPS else 0)
    infer = len([t for t in INFERENCE_PATHS if _matches(lowered, [t])]) + (2 if deps & INFERENCE_DEPS else 0)
    if train > infer:
        return 'llm_training'
    if infer:
        return 'llm_inference'
    if _matches(lowered, API_PATHS) or deps & API_DEPS:
        return 'api_client'
    path_set = set(lowered)
    if _matches(lowered, MODEL_PATHS) or any(p.endswith(MODEL_SUFFIXES) for p in lowered):
        return 'model_repo'
    if _matches(lowered, DESKTOP_PATHS, path_set, skip_test_dirs=True) or deps & DESKTOP_DEPS:
        return 'desktop'
    if _matches(lowered, SERVER_PATHS, path_set, skip_test_dirs=True) or deps & SERVER_DEPS:
        return 'server'
    if _matches(lowered, CLI_PATHS, path_set, skip_test_dirs=True) or deps & CLI_DEPS:
        return 'cli'
    if _matches(lowered, LIBRARY_PATHS):
        return 'library'
    # Documentation is the weakest signal: every repository can carry a README,
    # so it must not outrank a real source layout.
    if _matches(lowered, DOC_PATHS) or any(p.startswith('readme') for p in lowered):
        # A repository that declares a runtime requirement is not a docs site,
        # whatever else it ships.
        if any(r.dimension in ('runtime', 'package') for r in requirements):
            return 'library'
        return 'docs'
    return 'unrecognized'


def find_roots(paths: List[str]) -> List[str]:
    """Directories that contain a runtime manifest."""
    roots: Set[str] = set()
    for path in paths:
        pure = PurePosixPath(str(path).replace('\\', '/'))
        if pure.name in RUNTIME_MANIFESTS:
            roots.add(str(pure.parent))
    return sorted(roots)


def has_prebuilt(files: Dict[str, str], paths: List[str]) -> bool:
    """True when a release workflow or a pure-Python build backend is available."""
    for path in paths:
        name = str(path).replace('\\', '/')
        if name.startswith('.github/workflows/') and 'release' in PurePosixPath(name).name.lower():
            return True
    text = files.get('pyproject.toml')
    if text:
        try:
            data = tomllib.loads(text)
        except (ValueError, TypeError):
            return False
        build = data.get('build-system')
        if isinstance(build, dict) and build.get('build-backend') in PURE_PY_BACKENDS:
            return True
    return False
