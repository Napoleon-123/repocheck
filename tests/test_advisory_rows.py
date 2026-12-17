"""Advisory rows stay warnings: wrappers, environment files, CI targets, prebuilt builds."""
from repocheck.contracts import (
    RepoSnapshot, RepositoryInfo, Status, make_machine,
)
from repocheck.engine import build_assessment_report


def machine(tools=None):
    return make_machine(
        cpu={}, memory={}, disk={}, gpu=[],
        os={'system': 'Darwin', 'python_version': '3.12.0'},
        tools=tools or {}, python_packages={}, collected_at='')


def snapshot(files):
    return RepoSnapshot(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', True),
        files=files, paths=list(files), languages={}, network=[], notes=[], complete=True)


def only_row(report):
    rows = [c for c in report.comparisons if c.requirement.hardness != 'info']
    assert len(rows) == 1, rows
    return rows[0]


def test_gradle_wrapper_keeps_gradle_advisory():
    """gradlew downloads Gradle itself; a missing global gradle must not gate."""
    report = build_assessment_report(snapshot({
        'gradle/wrapper/gradle-wrapper.properties':
            'distributionUrl=https\\://services.gradle.org/distributions/gradle-8.5-bin.zip\n',
    }), machine())
    row = only_row(report)
    assert row.requirement.key == 'gradle'
    assert row.status is Status.WARN
    assert report.summary.overall_status is not Status.FAIL


def test_environment_files_keep_their_tools_advisory():
    """conda / nix / Podfile describe an environment that will be created here."""
    cases = (
        ('environment.yml', 'name: x\ndependencies:\n  - python=3.11\n', 'conda'),
        ('flake.nix', '{ inputs.nixpkgs.url = "github:NixOS/nixpkgs"; }\n', 'nix'),
        ('Podfile', "platform :ios, '13.0'\n", 'pod'),
    )
    for path, text, key in cases:
        report = build_assessment_report(snapshot({path: text}), machine())
        row = only_row(report)
        assert row.requirement.key == key, path
        assert row.status is Status.WARN, path
        assert report.summary.overall_status is not Status.FAIL, path


def test_ci_matrix_target_stays_advisory():
    """A CI matrix names what CI tests with; this host is not required to match."""
    report = build_assessment_report(snapshot({
        '.github/workflows/ci.yml':
            'jobs:\n  build:\n    steps:\n      - uses: actions/setup-node@v4\n'
            '        with:\n          node-version: 18\n',
    }), machine())
    row = only_row(report)
    assert row.requirement.key == 'node'
    assert row.status is Status.WARN
    assert report.summary.overall_status is not Status.FAIL


def test_devcontainer_toolchains_stay_advisory():
    """A dev container names the environment it will create, like conda/nix."""
    report = build_assessment_report(snapshot({
        '.devcontainer/devcontainer.json':
            '{"image": "mcr.microsoft.com/devcontainers/javascript-node:18",'
            ' "features": {"ghcr.io/devcontainers/features/go:1": {"version": "1.21"}}}\n',
    }), machine())
    rows = {c.requirement.key: c for c in report.comparisons
            if c.requirement.hardness != 'info'}
    assert rows['node'].status is Status.WARN
    assert rows['go'].status is Status.WARN
    assert report.summary.overall_status is not Status.FAIL


def test_devcontainer_cannot_mask_a_manifest_java_pin():
    """The pom pin is the primary evidence; the container row stays advisory."""
    report = build_assessment_report(snapshot({
        '.devcontainer/devcontainer.json':
            '{"features": {"ghcr.io/devcontainers/features/java:1":'
            ' {"version": "17.0.21.1-ms"}}}\n',
        'pom.xml':
            '<project><properties><java.version>17</java.version></properties></project>\n',
    }), machine())
    java_rows = [c for c in report.comparisons if c.requirement.key == 'java']
    failing = [c for c in java_rows if c.status is Status.FAIL]
    assert failing and failing[0].requirement.evidence.path == 'pom.xml'
    assert report.summary.overall_status is Status.FAIL


def test_container_row_does_not_absorb_a_manifest_pin():
    """Container evidence and manifest evidence stay separate rows with their own verdicts."""
    report = build_assessment_report(snapshot({
        '.devcontainer/devcontainer.json':
            '{"image": "mcr.microsoft.com/devcontainers/javascript-node:20"}\n',
        'package.json': '{"engines": {"node": ">=18"}}\n',
    }), machine())
    rows = {c.requirement.evidence.path: c for c in report.comparisons
            if c.requirement.key == 'node'}
    assert rows['package.json'].status is Status.FAIL
    assert rows['.devcontainer/devcontainer.json'].status is Status.WARN
    assert report.summary.overall_status is Status.FAIL


def test_devcontainer_exemption_requires_container_only_evidence():
    from repocheck.contracts import ComparisonItem, Evidence, Origin, Requirement, ValueType
    from repocheck.engine import _judge_missing_runtime

    def item(related):
        req = Requirement(
            id='ci.build.java', category='runtime', key='java', minimum='',
            recommended=None, value_type=ValueType.SEMVER, unit=None,
            origin=Origin.DECLARED, source='container:declared',
            dimension='runtime', hardness='recommended', scope='build',
            evidence=Evidence(source='manifest', path='.devcontainer/devcontainer.json',
                              line=1, quote='feature java'))
        req.related_evidence = list(related)
        return ComparisonItem(
            requirement=req, actual='未安装', minimum_result=Status.WARN,
            recommended_result=Status.WARN, status=Status.WARN, difference='',
            reason='清单建议该工具链；本机未检测到（不影响判定）', missing_data=[],
            hard_gap=False)

    note = Evidence(source='manifest', path='pom.xml', line=1, quote='java.version')
    assert _judge_missing_runtime(item([note]), True, set()).status is Status.FAIL
    assert _judge_missing_runtime(item([]), True, set()).status is Status.WARN


def test_maven_java_pin_is_a_hard_gate():
    """A JVM project that pins java cannot be built without the JDK."""
    report = build_assessment_report(snapshot({
        'pom.xml':
            '<project><properties><java.version>17</java.version></properties></project>\n',
    }), machine())
    row = [c for c in report.comparisons if c.requirement.key == 'java'][0]
    assert row.requirement.hardness == 'hard'
    assert row.status is Status.FAIL
    assert row.hard_gap is True
    assert report.summary.fail_count == 1
    assert report.summary.hard_gaps == 1


def test_bazel_version_file_alone_is_a_gate():
    """`.bazelversion` names a version but downloads nothing by itself."""
    report = build_assessment_report(snapshot({'.bazelversion': '7.1.0\n'}), machine())
    row = [c for c in report.comparisons if c.requirement.key == 'bazel'][0]
    assert row.status is Status.FAIL
    assert report.summary.overall_status is Status.FAIL


def test_bazel_with_a_repo_wrapper_is_advisory():
    """A checked-in tools/bazel wrapper is the repo downloading bazel itself."""
    report = build_assessment_report(snapshot({
        '.bazelversion': '7.1.0\n',
        'tools/bazel': '#!/bin/sh\nexec bazelisk "$@"\n',
    }), machine())
    row = [c for c in report.comparisons if c.requirement.key == 'bazel'][0]
    assert row.status is Status.WARN


def test_stack_stays_a_hard_gate():
    """stack downloads GHC but not itself; a missing stack still blocks."""
    report = build_assessment_report(snapshot({
        'stack.yaml': 'resolver: lts-22.0\n',
    }), machine())
    row = [c for c in report.comparisons if c.requirement.key == 'stack'][0]
    assert row.status is Status.FAIL


def test_wrapper_files_are_recognized():
    from repocheck.engine import _wrapper_managed_keys
    assert _wrapper_managed_keys(['gradle/wrapper/gradle-wrapper.properties']) == {'gradle'}
    assert _wrapper_managed_keys(['mvnw']) == {'maven'}
    assert _wrapper_managed_keys(['mvnw.cmd']) == {'maven'}
    assert _wrapper_managed_keys(['tools/bazel']) == {'bazel'}
    assert _wrapper_managed_keys(['.bazelversion', 'pom.xml', 'stack.yaml']) == set()


def test_precompiled_build_row_stays_advisory():
    """A shipped artifact means the build column advises; it must not fail the run."""
    report = build_assessment_report(snapshot({
        '.github/workflows/release.yml':
            'name: Release\non:\n  push:\n    tags: ["v*"]\njobs: {}\n',
        'CMakeLists.txt': 'cmake_minimum_required(VERSION 3.20)\n',
    }), machine())
    row = [c for c in report.comparisons if c.requirement.key == 'cmake'][0]
    assert row.status is Status.WARN
    assert row.hard_gap is False
    assert report.summary.fail_count == 0
    assert report.summary.hard_gaps == 0
    assert report.summary.overall_status is not Status.FAIL


def test_build_row_without_prebuilt_is_still_a_hard_gap():
    """Without a release artifact the same missing toolchain blocks the build."""
    report = build_assessment_report(
        snapshot({'CMakeLists.txt': 'cmake_minimum_required(VERSION 3.20)\n'}),
        machine())
    row = [c for c in report.comparisons if c.requirement.key == 'cmake'][0]
    assert row.status is Status.FAIL
    assert '缺少工具链' in row.reason
    assert report.summary.fail_count == 1
