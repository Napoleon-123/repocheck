"""README/INSTALL prose requirement extraction (strict patterns only)."""
from repocheck.contracts import make_machine
from repocheck.detect.docs import detect_doc_requirements
from repocheck.engine import build_assessment_report
from repocheck.fixture import snapshot_from_fixture


def doc_files(body, name='README.md'):
    return {name: body}, [name]


def test_require_word_plus_tool_plus_version():
    reqs = detect_doc_requirements(*doc_files(
        'This project requires CUDA 11.8 and Python 3.10.\n'))
    cuda = next(r for r in reqs if r.key == 'cuda')
    assert cuda.minimum == '11.8'
    assert cuda.hardness == 'recommended' and cuda.evidence.grade == 'C'
    assert cuda.dimension == 'system_lib' and cuda.scope == 'run'


def test_build_tools_are_build_scope():
    reqs = detect_doc_requirements(*doc_files(
        'Building requires GCC 9.4, G++ 9.4, CMake 3.24 and Ninja 1.11.\n'))
    keys = {r.key: r for r in reqs}
    assert keys['gcc'].minimum == '9.4' and keys['gcc'].scope == 'build'
    assert keys['g++'].minimum == '9.4'
    assert keys['cmake'].minimum == '3.24'
    assert keys['ninja'].minimum == '1.11'
    assert all(r.scope == 'build' for r in reqs)


def test_requirements_section_list_items_count():
    reqs = detect_doc_requirements(*doc_files(
        '# Demo\n\n## Requirements\n\n- GCC 10 or newer\n- Java 17\n- 4 GB RAM\n'))
    keys = {r.key: r.minimum for r in reqs}
    assert keys['gcc'] == '10'
    assert keys['java'] == '17'


def test_chinese_requirement_sentence():
    reqs = detect_doc_requirements(*doc_files('本项目需要 CUDA 12.1 及以上版本。\n'))
    assert next(r for r in reqs if r.key == 'cuda').minimum == '12.1'


def test_install_file_and_docs_md_are_scanned():
    files = {'INSTALL': 'You need JDK 17 to build.\n',
             'docs/setup.md': 'Requires Maven 3.9.\n',
             'docs/deep/guide.md': 'Requires GCC 12\n'}
    reqs = detect_doc_requirements(files, list(files))
    keys = {r.key for r in reqs}
    assert keys == {'java', 'mvn'}


def test_nvidia_driver_sentence():
    reqs = detect_doc_requirements(*doc_files(
        'Requires NVIDIA driver 525.60 or newer.\n'))
    driver = next(r for r in reqs if r.key == 'nvidia-driver')
    assert driver.minimum == '525.60' and driver.dimension == 'runtime'


def test_operator_forms_are_accepted():
    reqs = detect_doc_requirements(*doc_files(
        'Requires CMake >= 3.20, Clang version 14, GNU Make 4.3.\n'))
    keys = {r.key: r.minimum for r in reqs}
    assert keys['cmake'] == '3.20'
    assert keys['clang'] == '14'
    assert keys['make'] == '4.3'


def test_highest_version_per_tool_wins():
    reqs = detect_doc_requirements(*doc_files(
        'Requires GCC 9. Older docs mention GCC 8.\nRequires GCC 12 in the CI note.\n'))
    assert next(r for r in reqs if r.key == 'gcc').minimum == '12'


def test_gradle_and_openjdk_map_to_probe_keys():
    reqs = detect_doc_requirements(*doc_files(
        'You need Gradle 8.5 and OpenJDK 21.\n'))
    keys = {r.key: r.minimum for r in reqs}
    assert keys['gradle'] == '8.5' and keys['java'] == '21'


def test_engine_includes_doc_requirement_when_manifest_is_silent():
    import tempfile
    from pathlib import Path
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / 'README.md').write_text('This project requires CUDA 11.8.\n', encoding='utf-8')
        (root / 'requirements.txt').write_text('flask==3.0.0\n', encoding='utf-8')
        snapshot = snapshot_from_fixture(root)
    machine = make_machine(tools={'python': '3.12.0'}, packages={'pip': {'flask': '3.0.0'}})
    report = build_assessment_report(snapshot, machine)
    row = next(c for c in report.comparisons if c.requirement.key == 'cuda')
    assert row.status.value in ('warn', 'unknown')


# --- 10 negatives: prose that must NOT become a requirement ---

def test_plain_prose_without_require_word_is_ignored():
    reqs = detect_doc_requirements(*doc_files(
        'We use CMake 3.24 and CUDA 12.1 in our pipeline.\n'))
    assert reqs == []


def test_negated_requirement_is_ignored():
    reqs = detect_doc_requirements(*doc_files(
        'CUDA 12.1 is no longer required.\nYou do not need GCC 10.\n构建不需要 CUDA 11.8。\n'))
    assert reqs == []


def test_optional_tools_are_ignored():
    reqs = detect_doc_requirements(*doc_files(
        'GCC 12 is optional; the default toolchain works.\n'))
    assert reqs == []


def test_code_blocks_are_ignored():
    reqs = detect_doc_requirements(*doc_files(
        '```bash\nsudo apt install cmake 3.22\n# requires CUDA 11.8\n```\n'))
    assert reqs == []


def test_badges_are_ignored():
    reqs = detect_doc_requirements(*doc_files(
        '[![build](https://img.shields.io/badge/requires-GCC%2012-blue)](x)\n'))
    assert reqs == []


def test_javascript_is_not_java():
    reqs = detect_doc_requirements(*doc_files(
        'This project requires JavaScript 2023 features.\n'))
    assert reqs == []


def test_no_version_no_requirement():
    reqs = detect_doc_requirements(*doc_files(
        'Building requires GCC and CMake.\n'))
    assert reqs == []


def test_make_as_verb_is_ignored():
    reqs = detect_doc_requirements(*doc_files(
        'Requires you to make 3 backups before upgrading CUDA 12.\n'))
    assert [r for r in reqs if r.key == 'make'] == []


def test_non_list_paragraph_in_requirements_section_is_ignored():
    reqs = detect_doc_requirements(*doc_files(
        '## Requirements\n\nGCC 10 is used here. See the list below.\n\n- -\n'))
    assert [r for r in reqs if r.key == 'gcc'] == []


def test_ticket_numbers_are_not_versions():
    reqs = detect_doc_requirements(*doc_files(
        'Requires GNU Make; see ticket 4312 for details.\n'))
    assert reqs == []
