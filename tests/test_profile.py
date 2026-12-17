"""Project type detection and per-root requirement ids."""
from repocheck.detect.manifests import analyze
from repocheck.detect.profile import KINDS, classify, find_roots, has_prebuilt


PY_OPENAI = ('[project]\nname="x"\nversion="1"\n'
             'dependencies=["openai>=1.0"]\n')


def test_api_client_kind_makes_gpu_not_applicable():
    reqs = analyze({'pyproject.toml': PY_OPENAI}, ['pyproject.toml'], True)
    assert classify(['pyproject.toml'], reqs) == 'api_client'


def test_two_subprojects_keep_their_own_requirements():
    files = {"a/package.json": '{"engines":{"node":">=14"}}',
             "b/package.json": '{"engines":{"node":">=20"}}'}
    reqs = analyze(files, list(files), True)
    nodes = [r for r in reqs if r.key == 'node']
    assert len(nodes) == 2
    assert {r.evidence.path for r in nodes} == set(files)
    assert {r.id.rsplit('.', 1)[0] for r in nodes} == {'a/run.runtime', 'b/run.runtime'}


def test_classification_order():
    assert classify(['train_lora.py'], []) == 'llm_training'
    assert classify(['serve.py'], []) == 'llm_inference'
    assert classify(['config.json', 'model.safetensors'], []) == 'model_repo'
    assert classify(['src-tauri/tauri.conf.json'], []) == 'desktop'
    assert classify(['app.py'], []) == 'server'
    assert classify(['src/mycli/cli.py'], []) == 'cli'
    assert classify(['src/mylib/__init__.py'], []) == 'library'
    assert classify(['docs/guide.md', 'README.md'], []) == 'docs'
    assert classify([], []) == 'unrecognized'
    assert set(KINDS) >= {'llm_training', 'llm_inference', 'api_client', 'unrecognized'}


def test_classification_ignores_substring_lookalikes():
    """A word inside a longer file name is not that file.

    chrome-devtools-mcp carries `release-please-config.json`, which used to match the
    `config.json` model-repo token and label the whole project `model_repo`.
    """
    paths = ['release-please-config.json', 'puppeteer.config.js', 'eslint.config.js',
             'package.json', 'src/index.ts']
    assert classify(paths, []) != 'model_repo'
    assert classify(['config.json', 'src/index.ts'], []) == 'model_repo'
    assert classify(['trained_models/notes.txt'], []) == 'unrecognized'
    assert classify(['docs/config.json.example'], []) == 'docs'


def test_find_roots():
    paths = ['a/pyproject.toml', 'b/package.json', 'b/src/index.ts', 'docs/README.md']
    assert find_roots(paths) == ['a', 'b']
    assert find_roots(['pyproject.toml']) == ['.']


def test_has_prebuilt():
    assert has_prebuilt({}, ['.github/workflows/release.yml'])
    pyproject = ('[build-system]\nrequires=["setuptools"]\n'
                 'build-backend="setuptools.build_meta"\n')
    assert has_prebuilt({'pyproject.toml': pyproject}, ['pyproject.toml'])
    assert not has_prebuilt({'pyproject.toml': '[project]\nname="x"\n'}, ['pyproject.toml'])


def test_package_modules_do_not_make_a_library_a_server_or_cli():
    """Flask ships `src/flask/app.py` and `src/flask/cli.py`; both are modules."""
    paths = ['pyproject.toml', 'src/flask/__init__.py', 'src/flask/app.py',
             'src/flask/cli.py', 'docs/index.rst']
    assert classify(paths, []) == 'library'


def test_test_fixture_main_rs_does_not_make_serde_a_cli():
    """`test_suite/no_std/src/main.rs` is a fixture, not the app entry."""
    paths = ['Cargo.toml', 'serde/src/lib.rs', 'serde_core/src/lib.rs',
             'test_suite/no_std/src/main.rs']
    assert classify(paths, []) == 'library'


def test_real_crate_binary_still_classifies_as_cli():
    """The fix must not swallow ripgrep's `crates/core/main.rs`."""
    paths = ['Cargo.toml', 'crates/core/main.rs', 'crates/searcher/src/lib.rs']
    assert classify(paths, []) == 'cli'


def test_root_app_py_is_still_a_server():
    assert classify(['app.py', 'requirements.txt'], []) == 'server'


def test_xcodeproj_directory_is_a_desktop_signal():
    """An Xcode bundle is a directory; the `.xcodeproj` token must match the segment."""
    assert classify(['Riot.xcodeproj/project.pbxproj', 'Podfile', 'Riot/AppDelegate.swift'], []) == 'desktop'


def test_flutter_example_bundles_do_not_make_a_dart_package_desktop():
    paths = ['pubspec.yaml', 'pkgs/http/lib/http.dart',
             'pkgs/flutter_http_example/macos/Runner.xcodeproj/project.pbxproj',
             'pkgs/cupertino_http/ios_test/ios/Runner.xcodeproj/project.pbxproj']
    assert classify(paths, []) == 'library'


def test_click_dependency_alone_does_not_make_a_library_a_cli():
    """Flask depends on click for its CLI module; the package is still a library."""
    from repocheck.contracts import Evidence, Origin, Requirement, ValueType
    req = Requirement(id='pkg', category='package', key='click', minimum='>=8',
                      recommended=None, value_type=ValueType.SEMVER, unit=None,
                      origin=Origin.DECLARED, source='pyproject.toml', dimension='package',
                      evidence=Evidence(path='pyproject.toml'))
    paths = ['pyproject.toml', 'src/flask/__init__.py', 'src/flask/app.py',
             'src/flask/cli.py', 'src/flask/sansio/app.py']
    assert classify(paths, [req]) == 'library'


def test_package_main_is_a_cli_entry():
    assert classify(['pyproject.toml', 'src/tox/__init__.py', 'src/tox/__main__.py'], []) == 'cli'
