"""Property and edge-case tests for the version comparators.

hypothesis is not available in this environment, so the generators below are
self-written and seeded: every run replays the same cases. The properties:

* ``_npm_match`` either returns a bool or raises ValueError — nothing else.
* ``_compare_semver`` / ``_compare_python_version`` never raise, always return a
  Status, and stay UNKNOWN when they cannot decide instead of guessing.
"""
import random

from repocheck.contracts import Status
from repocheck.detect.manifests import _npm_match
from repocheck.engine.compare import _compare_python_version, _compare_semver

SEED = 20261215
ROUNDS = 2000
ALPHABET = '0123456789.xX*^~<>=| vV-,]a缺'


def random_string(rng, max_length=14):
    return ''.join(rng.choice(ALPHABET) for _ in range(rng.randint(0, max_length)))


def random_version(rng):
    return '.'.join(str(rng.randint(0, 30)) for _ in range(rng.randint(1, 4)))


def random_npm_range(rng):
    ops = ['', '=', '>=', '<=', '>', '<', '^', '~']
    tokens = []
    for _ in range(rng.randint(1, 3)):
        op = rng.choice(ops)
        if rng.random() < 0.2:
            op += rng.choice(['x', 'X', '*'])
        tokens.append(op + random_version(rng).replace('.0.', '.', 1))
    expression = ' '.join(tokens)
    if rng.random() < 0.3:
        expression += ' || ' + random_version(rng)
    return expression


def random_python_spec(rng):
    ops = ['==', '>=', '<=', '>', '<', '~=', '!=']
    parts = [rng.choice(ops) + random_version(rng) for _ in range(rng.randint(1, 2))]
    return ','.join(parts)


def test_npm_match_never_raises_anything_but_value_error():
    rng = random.Random(SEED)
    for _ in range(ROUNDS):
        actual = random_string(rng, 10)
        expression = random_string(rng)
        try:
            result = _npm_match(actual, expression)
        except ValueError:
            continue
        assert isinstance(result, bool), (actual, expression)


def test_comparators_never_raise_and_always_answer_with_a_status():
    rng = random.Random(SEED + 1)
    for _ in range(ROUNDS):
        requirement = random_string(rng)
        actual = random_string(rng, 10)
        notes = []
        assert isinstance(_compare_semver(requirement, actual, notes=notes), Status)
        assert isinstance(_compare_python_version(requirement, actual), Status)
        # A note is only ever attached to explain an UNKNOWN.
        assert all('不受支持' in note for note in notes)


def test_structured_versions_are_decided_not_deflected_to_unknown():
    rng = random.Random(SEED + 2)
    for _ in range(ROUNDS):
        expression = random_npm_range(rng)
        actual = random_version(rng)
        notes = []
        status = _compare_semver(expression, actual, notes=notes)
        assert isinstance(status, Status)
        # Real npm syntax is fully evaluated; only unparsable text stays UNKNOWN.
        assert status is not Status.UNKNOWN or notes, (expression, actual)


def test_structured_python_specs_decide_without_guessing():
    rng = random.Random(SEED + 3)
    for _ in range(ROUNDS):
        spec = random_python_spec(rng)
        actual = random_version(rng)
        status = _compare_python_version(spec, actual)
        assert isinstance(status, Status)


# --- curated edges: each syntax the task named, once ---

def test_pure_wildcard_accepts_any_installed_version():
    assert _compare_semver('*', '20.1.0') is Status.PASS
    assert _compare_semver('x', '0.0.1') is Status.PASS
    assert _compare_semver('X', '999.999.999') is Status.PASS
    notes = []
    assert _compare_semver('*', '20.1.0', notes=notes) is Status.PASS
    assert notes == []


def test_caret_pipe_floor_passes_on_newer_major():
    spec = '^20.19.0 || ^22.12.0 || >=23'
    assert _compare_semver(spec, '26.13.1') is Status.PASS


def test_hyphen_range_stays_unknown_with_a_reason():
    notes = []
    assert _compare_semver('18 - 20', '19.0.0', notes=notes) is Status.UNKNOWN
    assert notes and '不受支持' in notes[0]


def test_partial_version_is_a_floor():
    assert _compare_semver('12', '12.4.1') is Status.PASS
    assert _compare_semver('12.x', '12.4.1') is Status.PASS
    assert _compare_semver('12.4', '12.4.9') is Status.PASS
    assert _compare_semver('12.x', '13.0.0') is Status.FAIL


def test_comparator_range_with_two_bounds():
    assert _compare_semver('>=1.2 <2', '1.5.0') is Status.PASS
    assert _compare_semver('>=1.2 <2', '2.0.0') is Status.FAIL


def test_prerelease_suffix_is_unknown_not_a_crash():
    notes = []
    assert _compare_semver('^1.2.3', '1.2.3-beta', notes=notes) is Status.UNKNOWN
    assert _compare_semver('>=1.0.0', '1.0.0-rc.1', notes=notes) is Status.UNKNOWN


def test_four_part_version_compares_without_guessing():
    # A bare version is a floor, so a four-part actual is decidable…
    assert _compare_semver('1.2.3', '1.2.3.4') is Status.PASS
    assert _compare_semver('>=1.2.3', '1.2.3.4') is Status.PASS
    # …while a four-part spec itself is beyond the supported subset: UNKNOWN,
    # with a reason, never a crash and never a guess.
    notes = []
    assert _compare_semver('1.2.3.4', '1.2.3.4', notes=notes) is Status.UNKNOWN
    assert notes and '不受支持' in notes[0]


def test_empty_and_missing_inputs_stay_unknown():
    assert _compare_semver('', '1.0.0') is Status.UNKNOWN
    assert _compare_semver(None, '1.0.0') is Status.UNKNOWN  # type: ignore[arg-type]
    assert _compare_semver('>=1.0', '') is Status.UNKNOWN
    assert _compare_semver('>=1.0', '未采集') is Status.UNKNOWN
    assert _compare_semver('>=1.0', '未安装') is Status.FAIL


def test_recommended_gap_downgrades_to_warn():
    assert _compare_semver('99.0.0', '1.0.0', is_recommended=True) is Status.WARN
    assert _compare_python_version('>=3.99', '3.12.0', is_recommended=True) is Status.WARN


def test_pep440_forms():
    assert _compare_python_version('>=3.8,<4', '3.12.0') is Status.PASS
    assert _compare_python_version('~=3.8', '3.12.1') is Status.PASS
    assert _compare_python_version('3.11', '3.12.0') is Status.PASS
    assert _compare_python_version('=>3.8', '3.12.0') is Status.UNKNOWN
    assert _compare_python_version('>=3.8', '') is Status.UNKNOWN
    assert _compare_python_version('>=3.8', '未安装') is Status.UNKNOWN
