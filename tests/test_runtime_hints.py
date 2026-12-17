"""Runtime hint detectors: small version files and script shebangs."""
from repocheck.detect.runtime_hints import detect_runtime_hints


def test_nvmrc_becomes_node_requirement():
    reqs = detect_runtime_hints({'.nvmrc': '18.12.0\n'}, ['.nvmrc'])
    node = next(r for r in reqs if r.key == 'node')
    assert node.minimum == '18.12.0'
    assert node.evidence.grade == 'B' and node.evidence.line == 1
    assert node.evidence.source == 'runtime_hint'


def test_python_version_and_rust_toolchain():
    files = {
        '.python-version': '3.11.4\n',
        'rust-toolchain.toml': '[toolchain]\nchannel = "1.75.0"\n',
        'rust-toolchain': '1.72.0\n',
    }
    reqs = detect_runtime_hints(files, list(files))
    by_key = {}
    for req in reqs:
        by_key.setdefault(req.key, []).append(req)
    assert by_key['python'][0].minimum == '==3.11.4'
    rust = by_key['rustc']
    assert {r.minimum for r in rust} == {'1.75.0', '1.72.0'}
    assert all(r.scope == 'build' for r in rust)


def test_shebang_implies_runtime_presence():
    files = {
        'bin/tool.py': '#!/usr/bin/env python3\nprint(1)\n',
        'bin/tool.js': '#!/usr/bin/env node\nconsole.log(1)\n',
    }
    reqs = detect_runtime_hints(files, list(files))
    keys = {r.key for r in reqs}
    assert {'python', 'node'} <= keys
    assert all(r.minimum == '' for r in reqs if r.key in ('python', 'node'))
    assert all(r.evidence.line == 1 for r in reqs)
