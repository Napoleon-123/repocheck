"""Container, CI and build-tool manifest detectors."""
from repocheck.contracts import Status
from repocheck.detect.other_manifests import detect_other_manifests


def _workflow(body):
    path = '.github/workflows/ci.yml'
    return {path: body}, [path]


def test_dockerfile_base_images_become_runtime_requirements():
    files = {'Dockerfile': 'FROM python:3.11-slim AS build\nRUN pip install -r requirements.txt\n'}
    reqs = detect_other_manifests(files, ['Dockerfile'])
    python = next(r for r in reqs if r.key == 'python')
    assert python.minimum == '3.11'
    assert python.evidence.grade == 'A' and python.evidence.line == 1


def test_ci_matrix_becomes_runtime_requirement():
    files = {'.github/workflows/test.yml': (
        'jobs:\n  test:\n    strategy:\n      matrix:\n'
        '        python-version: ["3.11", "3.12"]\n'
    )}
    reqs = detect_other_manifests(files, list(files))
    pythons = [r for r in reqs if r.key == 'python']
    assert pythons and pythons[0].minimum in ('3.11', '3.12')
    assert pythons[0].hardness == 'recommended'


def test_cmake_minimum_is_build_scope():
    files = {'CMakeLists.txt': 'cmake_minimum_required(VERSION 3.20)\nproject(x)\n'}
    reqs = detect_other_manifests(files, ['CMakeLists.txt'])
    cmake = next(r for r in reqs if r.key == 'cmake')
    assert cmake.minimum == '3.20'
    assert cmake.scope == 'build' and cmake.evidence.line == 1


def test_ci_version_file_is_resolved():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n'
        '      - uses: actions/checkout@v4\n'
        '      - uses: actions/setup-node@v4\n'
        '        with:\n          node-version-file: .nvmrc\n')
    files['.nvmrc'] = 'v20.18.0\n'
    reqs = detect_other_manifests(files, paths + ['.nvmrc'])
    node = next(r for r in reqs if r.key == 'node')
    assert node.minimum == '20.18.0' and node.hardness == 'recommended'


def test_ci_version_file_go_mod_reads_go_directive():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n'
        '      - uses: actions/setup-go@v5\n'
        '        with:\n          go-version-file: go.mod\n')
    files['go.mod'] = 'module example.test/a\n\ngo 1.22\n'
    reqs = detect_other_manifests(files, paths + ['go.mod'])
    go = next(r for r in reqs if r.key == 'go')
    assert go.minimum == '1.22'


def test_missing_version_file_is_reported_not_silent():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n'
        '      - uses: actions/setup-node@v4\n'
        '        with:\n          node-version-file: .nvmrc\n')
    reqs = detect_other_manifests(files, paths)
    row = next(r for r in reqs if r.preset_status is Status.UNKNOWN)
    assert '未包含' in row.preset_actual


def test_matrix_variable_reference_takes_max():
    files, paths = _workflow(
        'jobs:\n  build:\n    strategy:\n      matrix:\n'
        '        node: [18, 20, 22]\n    steps:\n'
        '      - uses: actions/setup-node@v4\n'
        '        with:\n          node-version: ${{ matrix.node }}\n')
    reqs = detect_other_manifests(files, paths)
    node = next(r for r in reqs if r.key == 'node')
    assert node.minimum == '22'


def test_matrix_include_extends_variable():
    files, paths = _workflow(
        'jobs:\n  build:\n    strategy:\n      matrix:\n'
        '        node: [18]\n        include:\n          - node: 22\n    steps:\n'
        '      - uses: actions/setup-node@v4\n'
        '        with:\n          node-version: ${{ matrix.node }}\n')
    reqs = detect_other_manifests(files, paths)
    node = next(r for r in reqs if r.key == 'node')
    assert node.minimum == '22'


def test_unresolvable_matrix_expression_becomes_unknown():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n'
        '      - uses: actions/setup-node@v4\n'
        '        with:\n          node-version: ${{ inputs.node_version }}\n')
    reqs = detect_other_manifests(files, paths)
    row = next(r for r in reqs if r.preset_status is Status.UNKNOWN)
    assert '无法静态解析' in row.preset_actual


def test_matrix_expression_with_literal_fallback():
    files, paths = _workflow(
        'jobs:\n  build:\n    strategy:\n      matrix:\n'
        '        node: [18]\n    steps:\n'
        '      - uses: actions/setup-node@v4\n'
        '        with:\n          node-version: ${{ matrix.node || \'22\' }}\n')
    reqs = detect_other_manifests(files, paths)
    node = next(r for r in reqs if r.key == 'node')
    assert node.minimum == '18'


def test_go_version_key_is_recognised():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n'
        '      - uses: actions/setup-go@v5\n'
        '        with:\n          go-version: \'1.22\'\n')
    reqs = detect_other_manifests(files, paths)
    go = next(r for r in reqs if r.key == 'go')
    assert go.minimum == '1.22'


def test_remote_reusable_workflow_is_flagged():
    files, paths = _workflow(
        'jobs:\n  ci:\n    uses: org/ci/.github/workflows/build.yml@v1\n')
    reqs = detect_other_manifests(files, paths)
    row = next(r for r in reqs if r.preset_status is Status.UNKNOWN)
    assert '外部' in row.preset_actual and row.dimension == 'coverage'


def test_local_composite_action_is_flagged():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n'
        '      - uses: ./.github/actions/setup-env\n')
    reqs = detect_other_manifests(files, paths)
    row = next(r for r in reqs if r.preset_status is Status.UNKNOWN)
    assert '复合 action' in row.preset_actual


def test_local_reusable_workflow_and_plain_actions_are_not_flagged():
    files, paths = _workflow(
        'jobs:\n  ci:\n    uses: ./.github/workflows/shared.yml\n'
        '  build:\n    steps:\n      - uses: actions/checkout@v4\n')
    reqs = detect_other_manifests(files, paths)
    assert not [r for r in reqs if r.preset_status is Status.UNKNOWN]


def test_ci_env_variable_is_resolved():
    files, paths = _workflow(
        'env:\n  PYTHON_MIN_VERSION: "3.13.18"\njobs:\n  build:\n    steps:\n'
        '      - uses: actions/setup-python@v7\n'
        '        with:\n          python-version: ${{ env.PYTHON_MIN_VERSION }}\n')
    reqs = detect_other_manifests(files, paths)
    python = next(r for r in reqs if r.key == 'python')
    assert python.minimum == '3.13.18'


def test_ci_env_conflicting_definitions_stay_unknown():
    files, paths = _workflow(
        'env:\n  GO_VERSION: "1.26"\njobs:\n  a:\n'
        '    env:\n      GO_VERSION: "1.27"\n    steps:\n'
        '      - uses: actions/setup-go@v7\n'
        '        with:\n          go-version: ${{ env.GO_VERSION }}\n')
    reqs = detect_other_manifests(files, paths)
    row = next(r for r in reqs if r.preset_status is Status.UNKNOWN)
    assert '无法静态解析' in row.preset_actual


def test_version_file_behind_checkout_path_prefix():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n'
        '      - uses: actions/checkout@v7\n'
        '        with:\n          path: mirror\n          fetch-depth: 1\n'
        '      - uses: actions/setup-node@v7\n'
        '        with:\n          node-version-file: mirror/.nvmrc\n')
    files['.nvmrc'] = 'v22.20.0\n'
    reqs = detect_other_manifests(files, paths + ['.nvmrc'])
    node = next(r for r in reqs if r.key == 'node')
    assert node.minimum == '22.20.0'


def test_version_file_pyproject_reads_requires_python():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n'
        '      - uses: actions/setup-python@v7\n'
        '        with:\n          python-version-file: pyproject.toml\n')
    files['pyproject.toml'] = ('[project]\nname = "demo"\nversion = "1.2.3"\n'
                               'requires-python = ">=3.11"\n')
    reqs = detect_other_manifests(files, paths + ['pyproject.toml'])
    python = next(r for r in reqs if r.key == 'python')
    assert python.minimum == '>=3.11'


def test_matrix_flow_style_include_is_parsed():
    files, paths = _workflow(
        'jobs:\n  build:\n    strategy:\n      matrix:\n        include:\n'
        "          - {python: '3.15'}\n          - {python: '3.11'}\n    steps:\n"
        '      - uses: actions/setup-python@v7\n'
        '        with:\n          python-version: ${{ matrix.python }}\n')
    reqs = detect_other_manifests(files, paths)
    python = next(r for r in reqs if r.key == 'python')
    assert python.minimum == '3.15'


def test_local_composite_action_with_setup_step_is_read():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n      - uses: ./.github/actions/setup-tooling\n')
    action = '.github/actions/setup-tooling/action.yml'
    files[action] = ('runs:\n  using: composite\n  steps:\n'
                     '    - uses: actions/setup-node@v7\n'
                     '      with:\n        node-version: "22.20.0"\n')
    reqs = detect_other_manifests(files, paths + [action])
    node = next(r for r in reqs if r.key == 'node')
    assert node.minimum == '22.20.0'
    assert node.evidence.path == action


def test_local_composite_script_action_emits_nothing():
    files, paths = _workflow(
        'jobs:\n  build:\n    steps:\n      - uses: ./.github/actions/scripts\n')
    action = '.github/actions/scripts/action.yml'
    files[action] = 'runs:\n  using: composite\n  steps:\n    - run: echo hello\n      shell: bash\n'
    reqs = detect_other_manifests(files, paths + [action])
    assert not [r for r in reqs if r.preset_status is Status.UNKNOWN]
    assert not [r for r in reqs if r.key in ('node', 'python', 'go')]
