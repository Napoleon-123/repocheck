"""One tool declared several times must produce one verdict, not three rows."""
from repocheck.contracts import ComparisonItem, Evidence, Requirement, Status, ValueType, Origin
from repocheck.detect.manifests import analyze
from repocheck.engine import _fold_conflicts, _merge_floors


def req(key, minimum, path='CMakeLists.txt', rid=None, scope='build', hardness='hard',
        dimension='runtime'):
    return Requirement(
        id=rid or f'{scope}.{dimension}.{key}', category='runtime', key=key,
        minimum=minimum, recommended=None, value_type=ValueType.SEMVER, unit=None,
        origin=Origin.DECLARED, source=f'{path}:x', dimension=dimension,
        hardness=hardness, scope=scope,
        evidence=Evidence(grade='A', path=path, line=1, quote=f'{key} {minimum}'))


def test_same_root_floors_collapse_to_the_strictest():
    reqs = [req('cmake', '3.14.3', 'CMakeLists.txt'),
            req('cmake', '3.22.2', 'ggml/CMakeLists.txt'),
            req('cmake', '3.18', 'examples/CMakeLists.txt')]
    merged = _merge_floors(reqs)
    assert len(merged) == 1
    row = merged[0]
    assert row.minimum == '3.22.2'
    # the surviving row still points at the file that carries the strictest floor
    assert row.evidence.path == 'ggml/CMakeLists.txt'
    assert len(row.related_evidence) == 2
    assert '另有 2 处较低要求' in row.evidence.quote


def test_different_roots_are_judged_separately():
    reqs = [req('rustc', '1.70', 'a/Cargo.toml', rid='a/build.runtime.rustc'),
            req('rustc', '1.75', 'b/Cargo.toml', rid='b/build.runtime.rustc')]
    merged = _merge_floors(reqs)
    assert sorted(r.minimum for r in merged) == ['1.70', '1.75']
    assert all(not r.related_evidence for r in merged)


def test_merge_roots_opt_in_folds_to_the_strictest_floor():
    """`--merge-roots` reads a monorepo as one machine: strictest wins, others link."""
    reqs = [req('rustc', '1.70', 'a/Cargo.toml', rid='a/build.runtime.rustc'),
            req('rustc', '1.75', 'b/Cargo.toml', rid='b/build.runtime.rustc')]
    merged = _merge_floors(reqs, merge_roots=True)
    assert len(merged) == 1
    row = merged[0]
    assert row.minimum == '1.75'
    assert row.evidence.path == 'b/Cargo.toml'
    assert [e.path for e in row.related_evidence] == ['a/Cargo.toml']
    # One row is intentional here; it must not claim the roots are judged separately.
    assert '子项目中分别判定' not in row.evidence.quote


def test_non_version_requirements_are_not_merged_away():
    reqs = [req('gpu', 'CUDA', dimension='runtime'),
            req('gpu', 'ROCm', dimension='runtime')]
    assert len(_merge_floors(reqs)) == 2


def test_cargo_patch_table_is_a_note_not_an_unknown():
    files = {'Cargo.toml': '[package]\nname = "x"\n\n[patch.crates-io]\nserde = { path = "serde" }\n'}
    reqs = analyze(files, ['Cargo.toml'], True)
    patch = [r for r in reqs if r.key == 'patch']
    assert patch and all(r.hardness == 'info' for r in patch)


def test_manifest_without_version_falls_back_to_tool_presence():
    """`build.zig.zon` may omit minimum_zig_version; presence is still decidable."""
    from repocheck.detect.ecosystems import detect_ecosystems
    req = detect_ecosystems({'build.zig.zon': '.{ .name = .x }'}, ['build.zig.zon'])[0]
    assert (req.key, req.minimum) == ('zig', '')
    assert req.hardness == 'recommended' and req.scope == 'build'
    assert '未声明最低版本' in req.evidence.quote


def test_fold_threshold_is_configurable():
    items = [req('pkg%d' % i, '==1.0', dimension='package') for i in range(3)]
    conflicts = [ComparisonItem(
        requirement=item, actual='2.0', minimum_result=Status.WARN,
        recommended_result=Status.WARN, status=Status.WARN,
        difference='x', reason='已安装版本与声明冲突，建议在独立环境中安装',
        missing_data=[], hard_gap=False) for item in items]
    assert len(_fold_conflicts(conflicts, 4)) == 3
    folded = _fold_conflicts(conflicts, 3)
    assert len(folded) == 1 and '3 个包' in folded[0].difference
    assert _fold_conflicts(conflicts, 0) is conflicts


def test_report_merge_roots_opt_in_is_visible_in_the_table():
    """Default: two roots, two rows. --merge-roots: one row at the strictest floor."""
    from repocheck.contracts import RepoSnapshot, RepositoryInfo, make_machine
    from repocheck.engine import build_assessment_report

    snap = RepoSnapshot(
        repository=RepositoryInfo('test/repo', 'main', 'a' * 40, 'github', True),
        files={'a/pyproject.toml': '[project]\nrequires-python = ">=3.10"\n',
               'b/pyproject.toml': '[project]\nrequires-python = ">=3.12"\n'},
        paths=['a/pyproject.toml', 'b/pyproject.toml'], languages={}, network=[],
        notes=[], complete=True)
    machine = make_machine(cpu={}, memory={}, disk={}, gpu=[],
                           os={'system': 'Darwin', 'python_version': '3.11.0'},
                           tools={'python': '3.11.0'}, python_packages={}, collected_at='')

    separate = build_assessment_report(snap, machine)
    py_rows = [c for c in separate.comparisons if c.requirement.key == 'python']
    assert len(py_rows) == 2
    assert {c.status for c in py_rows} == {Status.PASS, Status.FAIL}

    merged = build_assessment_report(snap, machine, merge_roots=True)
    py_rows = [c for c in merged.comparisons if c.requirement.key == 'python']
    assert len(py_rows) == 1
    assert py_rows[0].status is Status.FAIL
    assert py_rows[0].requirement.minimum == '>=3.12'
