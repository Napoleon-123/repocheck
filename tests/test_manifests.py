"""The new detector produces Requirement objects without probing the machine."""
import subprocess

import pytest

from repocheck.contracts import Status
from repocheck.detect.manifests import analyze


def test_manifest_requirement_has_line_number():
    text = '[project]\nname="x"\nversion="1"\ndependencies=["requests>=2.0"]\n'
    reqs = analyze({'pyproject.toml': text}, ['pyproject.toml'], True)
    dep = next(r for r in reqs if r.key == 'requests')
    assert dep.dimension == 'package'
    assert dep.evidence.path == 'pyproject.toml' and dep.evidence.line == 4
    assert 'requests>=2.0' in dep.evidence.text


def test_parsers_do_not_probe(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('检测器不得执行命令')
    monkeypatch.setattr(subprocess, 'run', forbidden)
    reqs = analyze({'package.json': '{"engines":{"node":">=18"}}'},
                   ['package.json'], True)
    assert any(r.key == 'node' for r in reqs)


def test_runtime_and_platform_requirements_are_classified():
    files = {
        'package.json': '{"engines":{"node":">=18","pnpm":">=8"},'
                        '"os":["darwin","linux"],"cpu":["arm64","x64"],'
                        '"dependencies":{"express":"^4.18.0"}}'
    }
    reqs = analyze(files, list(files), True)
    by_key = {r.key: r for r in reqs}
    assert by_key['node'].dimension == 'runtime'
    assert by_key['node'].value_type.value == 'semver'
    assert by_key['node.os'].dimension == 'os'
    assert by_key['node.arch'].dimension == 'cpu'
    assert by_key['express'].dimension == 'package'
    assert by_key['express'].ecosystem == 'npm'
    assert by_key['engines.pnpm'].preset_status is Status.UNKNOWN


def test_cargo_and_go_requirements_are_build_scope():
    files = {
        'Cargo.toml': '[package]\nname="x"\nversion="1"\nedition="2021"\n'
                      'rust-version="1.70"\n\n[dependencies]\nserde="1.0"\n',
        'go.mod': 'module x\n\ngo 1.21\n\nrequire github.com/x/y v1.0.0\n',
    }
    reqs = analyze(files, list(files), True)
    rustc = [r for r in reqs if r.key == 'rustc']
    assert rustc and all(r.scope == 'build' for r in rustc)
    assert any(r.key == 'serde' and r.ecosystem == 'cargo' and r.scope == 'build' for r in reqs)
    go = next(r for r in reqs if r.key == 'go')
    assert go.scope == 'build' and go.minimum == '>=1.21'
    assert any(r.key == 'github.com/x/y' and r.ecosystem == 'go' for r in reqs)


def test_dynamic_metadata_is_a_hint_but_dynamic_dependencies_are_unknown():
    files = {
        'pyproject.toml': ('[project]\nname="x"\nversion="1"\n'
                           'dynamic=["version", "dependencies"]\n'),
        'package-lock.json': '{}',
    }
    reqs = analyze(files, list(files), True)
    rows = [r for r in reqs if '动态声明' in r.key]
    # `version` is packaging metadata: it cannot affect whether this machine runs
    # the project, so it must not count as an unverifiable requirement.
    version = next(r for r in rows if 'version' in r.key)
    assert version.hardness == 'info'
    # The dependency set is different: skipping the backend leaves a real gap.
    deps = next(r for r in rows if 'dependencies' in r.key)
    assert deps.hardness != 'info' and deps.preset_status is Status.UNKNOWN
    lock = next(r for r in reqs if r.evidence.path == 'package-lock.json')
    assert lock.hardness == 'info' and lock.evidence.grade == 'D'


def test_unparsable_manifest_is_unknown_not_silent():
    reqs = analyze({'pyproject.toml': '[project\n'}, ['pyproject.toml'], True)
    assert any(r.preset_status is Status.UNKNOWN and r.evidence.grade == 'A' for r in reqs)


def test_workspace_inherited_edition_is_resolved():
    """`edition.workspace = true` is a pointer; the root value decides the floor."""
    files = {
        'Cargo.toml': '[workspace]\nmembers=["core"]\n\n'
                      '[workspace.package]\nedition="2021"\nrust-version="1.70"\n',
        'core/Cargo.toml': '[package]\nname="core"\nversion="0.1.0"\n'
                           'edition.workspace=true\nrust-version.workspace=true\n',
    }
    reqs = analyze(files, list(files), True)
    rustc = [r for r in reqs if r.key == 'rustc']
    assert rustc, [r.key for r in reqs]
    assert not any('workspace' in (r.minimum or '') for r in rustc)
    # 1.70 from `rust-version` (the authoritative floor), 1.56 from edition 2021.
    assert {'1.70', '1.56'} <= {r.minimum for r in rustc}
    # Root and member declare the same floor; it is reported once, not twice.
    assert sum(1 for r in rustc if r.minimum == '1.70') == 1


def test_missing_workspace_edition_names_the_file():
    files = {
        'Cargo.toml': '[workspace]\nmembers=["core"]\n',
        'core/Cargo.toml': '[package]\nname="core"\nversion="0.1.0"\nedition.workspace=true\n',
    }
    reqs = analyze(files, list(files), True)
    edition = [r for r in reqs if r.key == 'edition']
    assert edition and edition[0].preset_status is Status.UNKNOWN
    assert 'Cargo.toml' in edition[0].preset_actual
    assert 'workspace.package.edition' in edition[0].preset_actual


def test_package_manager_pin_is_a_recommendation():
    files = {'package.json': '{"packageManager": "pnpm@11.19.0+sha512.abc"}'}
    reqs = analyze(files, ['package.json'], True)
    req = next(r for r in reqs if r.key == 'pnpm')
    assert req.minimum == '11.19.0'
    assert req.hardness == 'recommended' and req.dimension == 'runtime'


def test_requirements_txt_defers_python_floor_to_pyproject():
    files = {
        'requirements.txt': 'requests==2.0\n',
        'pyproject.toml': '[project]\nname="x"\nrequires-python=">=3.10"\n',
    }
    reqs = analyze(files, list(files), True)
    assert [r.minimum for r in reqs if r.key == 'python'] == ['>=3.10']


def test_requirements_txt_alone_does_not_invent_a_python_requirement():
    # A requirements file lists packages; only `requires-python` can state a floor.
    reqs = analyze({'requirements.txt': 'requests==2.0\n'}, ['requirements.txt'], True)
    assert not any(r.key == 'python' for r in reqs)
    assert any(r.key == 'Python 版本' and r.preset_status is Status.UNKNOWN for r in reqs)


def test_go_toolchain_directive_adds_a_build_floor():
    text = 'module example.com/x\n\ngo 1.21\n\ntoolchain go1.23.2\n'
    reqs = analyze({'go.mod': text}, ['go.mod'], True)
    rows = [(r.key, r.minimum, r.scope) for r in reqs if r.key == 'go']
    assert ('go', '>=1.21', 'build') in rows
    assert ('go', '>=1.23.2', 'build') in rows


def test_uv_lock_python_floor_is_read():
    text = 'version = 1\nrequires-python = ">=3.10"\n'
    reqs = analyze({'uv.lock': text}, ['uv.lock'], True)
    row = next(r for r in reqs if r.key == 'python' and r.minimum)
    assert (row.minimum, row.evidence.grade) == ('>=3.10', 'B')


def test_tool_versions_and_mise_are_build_recommendations():
    from repocheck.detect.runtime_hints import detect_runtime_hints
    rows = detect_runtime_hints(
        {'.tool-versions': 'nodejs 20.11.1\npython 3.12.2\n'}, ['.tool-versions'])
    keys = {(r.key, r.minimum, r.scope) for r in rows}
    assert ('node', '>=20.11.1', 'build') in keys
    assert ('python', '>=3.12.2', 'build') in keys
    mise = detect_runtime_hints({'mise.toml': '[tools]\npython = "3.11"\n'}, ['mise.toml'])
    assert [(r.key, r.minimum) for r in mise] == [('python', '>=3.11')]


def test_devcontainer_image_and_feature_versions():
    import json
    from repocheck.detect.other_manifests import detect_other_manifests
    text = json.dumps({
        'image': 'mcr.microsoft.com/devcontainers/python:3.12',
        'features': {'ghcr.io/devcontainers/features/node:1': {'version': '20'}},
    })
    rows = detect_other_manifests({'devcontainer.json': text}, ['devcontainer.json'])
    found = {(r.key, r.minimum) for r in rows}
    assert ('python', '3.12') in found and ('node', '20') in found
    assert all(r.scope == 'build' for r in rows)


def test_dotnet_global_json_and_gradle_wrapper():
    import json
    from repocheck.detect.other_manifests import detect_other_manifests
    rows = detect_other_manifests(
        {'global.json': json.dumps({'sdk': {'version': '8.0.203'}})}, ['global.json'])
    assert [(r.key, r.minimum, r.scope, r.hardness) for r in rows] == \
        [('dotnet', '8.0.203', 'build', 'recommended')]
    props = ('distributionUrl=https\\://services.gradle.org/distributions/'
             'gradle-8.7-bin.zip\n')
    rows = detect_other_manifests({'gradle/wrapper/gradle-wrapper.properties': props},
                                  ['gradle/wrapper/gradle-wrapper.properties'])
    assert [(r.key, r.minimum) for r in rows] == [('gradle', '8.7')]


def test_lua_rockspec_and_deno_manifest():
    from repocheck.detect.other_manifests import detect_other_manifests
    rock = 'dependencies = { "lua >= 5.1", "luasocket" }\n'
    rows = detect_other_manifests({'resty-http.rockspec': rock}, ['resty-http.rockspec'])
    assert [(r.key, r.minimum, r.scope, r.hardness) for r in rows] == \
        [('lua', '>=5.1', 'build', 'recommended')]
    rows = detect_other_manifests({'deno.json': '{}'}, ['deno.json'])
    assert [(r.key, r.minimum, r.hardness) for r in rows] == [('deno', '', 'hard')]


def test_ruby_and_node_version_files():
    from repocheck.detect.runtime_hints import detect_runtime_hints
    assert [(r.key, r.minimum) for r in
            detect_runtime_hints({'.ruby-version': 'ruby-3.2.2'}, ['.ruby-version'])] == \
        [('ruby', '3.2.2')]
    assert [(r.key, r.minimum) for r in
            detect_runtime_hints({'.node-version': 'v20.11.0'}, ['.node-version'])] == \
        [('node', '20.11.0')]


def test_ci_matrix_takes_the_highest_tested_version():
    from repocheck.detect.other_manifests import detect_other_manifests
    path = '.github/workflows/ci.yml'
    text = '    strategy:\n      matrix:\n        node-version: [18.x, 20.x, 22.x]\n'
    rows = detect_other_manifests({path: text}, [path])
    assert [(r.key, r.minimum, r.hardness) for r in rows] == [('node', '22', 'recommended')]


def test_a_crashing_parser_is_recorded_not_swallowed(monkeypatch):
    """B2: a parser bug must surface as a visible unresolved row, never silence."""
    from repocheck.detect import manifests

    def boom(sink, text):
        raise RuntimeError('parser exploded')

    monkeypatch.setitem(manifests.PARSERS, 'package.json', boom)
    rows = analyze({'package.json': '{"engines":{"node":">=20"}}'}, ['package.json'], True)
    assert len(rows) == 1, rows
    row = rows[0]
    assert row.preset_status is Status.UNKNOWN
    assert 'RuntimeError：parser exploded' in (row.preset_actual or '')
    assert 'package.json' in (row.source or row.preset_actual or '')


def test_truncated_lock_rows_are_labeled_as_cut_not_malformed():
    """B3: rows from head-cut files say 内容不完整（已截断）, never 格式非法."""
    uv = 'version = 1\nrequires-python = ">=3.11"\n' + '# pad\n' * 10
    files = {'uv.lock': uv, 'package-lock.json': '{"lockfileVersion":3,'}
    rows = analyze(files, list(files), True, truncated=list(files))
    cut = [r for r in rows if '内容不完整（已截断）' in (r.preset_actual or '')]
    assert {r.key for r in cut} == {'uv.lock', 'package-lock.json'}
    assert any(r.preset_actual == '内容不完整（已截断），未分析此清单' for r in cut)
    # The head still carries the floor: it is judged, not discarded.
    py = [r for r in rows if r.key == 'python']
    assert py and py[0].minimum == '>=3.11'
    assert not any('格式非法' in (r.preset_actual or '') for r in rows)


def test_parser_crash_on_truncated_content_names_the_truncation(monkeypatch):
    """B3: a parser bug on cut content is reported as truncation, not bad source."""
    from repocheck.detect import manifests

    def boom(sink, text):
        raise RuntimeError('parser exploded')

    monkeypatch.setitem(manifests.PARSERS, 'uv.lock', boom)
    rows = analyze({'uv.lock': 'version = 1\n'}, ['uv.lock'], True,
                   truncated=['uv.lock'])
    assert any('内容不完整（已截断）：RuntimeError：parser exploded'
               in (r.preset_actual or '') for r in rows)
