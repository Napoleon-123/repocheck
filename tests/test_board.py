"""The board gate refuses reports produced by a different build."""
from scripts.board import FINGERPRINT, gate

FINGERPRINT_MATCH = FINGERPRINT
FP = {'version': '0.1.2', 'commit': '7f8960e',
      'built_at': '20261217T030000Z', 'dirty': False}


def _result(commit='7f8960e', built_at='20261217T030000Z', version='0.1.2'):
    return {'name': 'demo', 'data': {'generator': {
        'version': version, 'commit': commit, 'dirty': False, 'built_at': built_at}}}


def test_fingerprint_line_is_parsed():
    match = FINGERPRINT_MATCH.match('repocheck 0.1.2+7f8960e.20261217T030000Z')
    assert match and match.group(2) == '7f8960e'
    assert FINGERPRINT_MATCH.match('repocheck 0.1.2+7f8960e.20261217T030000Z.dirty')
    assert not FINGERPRINT_MATCH.match('repocheck 0.1.2')


def test_same_build_passes_the_gate():
    assert gate([_result()], FP) == []


def test_other_build_fails_the_gate():
    problems = gate([_result(commit='deadbee'), _result(built_at='20260101T000000Z')],
                    FP)
    assert len(problems) == 2
    assert all('generator' in problem for problem in problems)


def test_missing_generator_fails_the_gate():
    assert gate([{'name': 'old', 'data': {'summary': {}}}], FP)
