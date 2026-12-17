"""Offline transport contract for the two-request archive collector."""
import gzip
import io
import json
import os
import socket
import ssl
import tarfile
import time
import unittest
from unittest.mock import patch

from repocheck import network

API = 'api.github.com'
CODELOAD = 'codeload.github.com'
ROOT = '/repos/acme/demo'
SHA = 'a' * 40
COMMIT_ROUTE = (API, ROOT + '/commits/HEAD')
ARCHIVE_ROUTE = (CODELOAD, f'/acme/demo/tar.gz/{SHA}')
PROBES = {'pypi.org', 'registry.npmjs.org', 'index.crates.io', 'proxy.golang.org'}


class Response(io.BytesIO):
    def __init__(self, body=b'', status=200, headers=None, no_body=False):
        super().__init__(body if isinstance(body, bytes) else json.dumps(body).encode())
        self.status = status
        self.headers = headers or {}
        self.no_body = no_body

    def getheader(self, name, default=None):
        return self.headers.get(name.lower(), default)

    def read(self, size=-1):
        if self.no_body or size < 0:
            raise AssertionError('unexpected or unbounded body read')
        return super().read(size)

    read1 = read


def make_archive(entries):
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode='w:gz') as archive:
        for path, text in entries.items():
            data = text.encode()
            info = tarfile.TarInfo('acme-demo-' + SHA + '/' + path)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
    return raw.getvalue()


class FetchTests(unittest.TestCase):
    def setUp(self):
        self.routes = {}
        self.calls = []
        self.enterContext(patch('socket.create_connection', side_effect=AssertionError('live socket')))
        self.enterContext(patch('http.client.HTTPSConnection', side_effect=self.connection))
        self.enterContext(patch.dict(os.environ, GITHUB_TOKEN='must-not-send',
                                     HTTPS_PROXY='https://untrusted.invalid'))
        # Rate-limit backoff must not slow the suite down.
        self.enterContext(patch.object(network, 'sleep', lambda seconds: None))

    def connection(self, host, *, timeout):
        self.assertGreater(timeout, 0)
        case = self

        class Connection:
            def connect(self):
                pass

            def request(self, method, path, *, headers):
                case.calls.append((host, method, path))
                case.assertFalse({'authorization', 'proxy-authorization', 'cookie'} &
                                 {h.lower() for h in headers})
                if host in PROBES:
                    case.assertEqual(method, 'HEAD')
                    self.response = case.routes.get((host, path), Response(no_body=True))
                else:
                    case.assertEqual(method, 'GET')
                    self.response = case.routes[host, path]

            def getresponse(self):
                if isinstance(self.response, Exception):
                    raise self.response
                return self.response() if callable(self.response) else self.response

            def close(self):
                pass

        return Connection()

    def snapshot(self, entries, *, sha=SHA):
        route = (CODELOAD, f'/acme/demo/tar.gz/{sha}')
        self.routes.update({
            COMMIT_ROUTE: Response({'sha': sha}),
            route: Response(make_archive(entries)),
        })

    def fetch(self):
        result = network.fetch_repo('acme/demo')
        self.assertEqual(set(result), {'repo', 'sha', 'languages', 'files', 'paths',
                                       'lfs', 'truncated', 'complete', 'notes', 'network'})
        self.assertEqual(result['repo'], 'acme/demo')
        targets = {r['target'] for r in result['network']}
        self.assertEqual(targets, {f'https://{h}{p}' for h, _, p in self.calls})
        for row in result['network']:
            self.assertEqual(set(row), {'target', 'at', 'ms', 'status', 'outcome',
                                        'detail', 'purpose', 'required'})
            self.assertIn(row['purpose'], ('acquire', 'probe'))
        return result

    def test_pinned_snapshot_and_official_head_probes(self):
        files = {'pyproject.toml': '[project]\nname="示例"\n',
                 'ui/package.json': '{}', 'go.mod': 'module example.test/a\n'}
        ignored = ['node_modules/dep/package.json', 'vendor/go.mod', 'docs/guide.md']
        entries = dict(files)
        entries.update({path: 'noise' for path in ignored})
        self.snapshot(entries)
        result = self.fetch()
        self.assertTrue(result['complete'], result['notes'])
        self.assertEqual(result['sha'], SHA)
        self.assertEqual(result['files'], files)
        self.assertCountEqual(result['paths'], list(files))
        self.assertEqual([h for h, m, _ in self.calls if m == 'HEAD'],
                         ['pypi.org', 'registry.npmjs.org', 'proxy.golang.org'])
        self.assertEqual(sum(1 for r in result['network'] if r['purpose'] == 'acquire'), 2)

    def test_lfs_pointer_is_recorded_without_download(self):
        pointer = ('version https://git-lfs.github.com/spec/v1\n'
                   'oid sha256:' + 'b' * 64 + '\nsize 987654321\n')
        self.snapshot({'model.gguf': pointer})
        result = self.fetch()
        self.assertEqual(result['lfs'], {'model.gguf': 987654321})
        self.assertLess(len(result['files']['model.gguf']), 200)
        self.assertTrue(result['complete'])

    def test_invalid_repo_never_opens_connection(self):
        for repo in ('', 'x', '/x/y', '../bad', 'org/..', 'org/a%2fb', 'org/a?b',
                     'https://api.github.com/x/y', 'a/b\n', '-bad/demo', 'x/y/z'):
            with self.subTest(repo=repo):
                result = network.fetch_repo(repo)
                self.assertFalse(result['complete'])
                self.assertTrue(result['notes'])
                self.assertFalse(result['network'])
        self.assertFalse(self.calls)

    def test_transport_failures_are_distinguishable(self):
        def archive():
            return Response(make_archive({'pyproject.toml': '[project]\nname="x"\n'}))
        for response, code, keyword in (
            (Response(status=404), 404, '不存在'),
            (Response(status=403), 403, '拒绝'),
            # Rate-limited lookups back off and retry, so every attempt needs a
            # fresh response object, just like a real connection would get.
            (lambda: Response(status=403, headers={'x-ratelimit-remaining': '0'}), 403, '限流'),
            (lambda: Response(status=429), 429, '限流'),
            (Response(status=302, headers={'location': 'http://untrusted.invalid'},
                      no_body=True), 302, '重定向'),
            (socket.gaierror('dns'), None, 'DNS'),
            (ssl.SSLError('tls'), None, 'TLS'),
            (TimeoutError(), None, '超时'),
        ):
            with self.subTest(code=code, keyword=keyword):
                self.calls.clear()
                self.routes[COMMIT_ROUTE] = response
                # The commit lookup is optional, so the run continues with the
                # default-branch archive and still reports what it found.
                self.routes[(CODELOAD, '/acme/demo/tar.gz/HEAD')] = archive
                result = network.fetch_repo('acme/demo')
                self.assertTrue(result['complete'], result['notes'])
                self.assertEqual(result['sha'], '')
                self.assertTrue(any(keyword in note for note in result['notes']),
                                result['notes'])
                first = result['network'][0]
                self.assertEqual(first['status'], code)
                self.assertIn(keyword, first['outcome'] + first['detail'])

    def test_transient_tls_failure_is_retried_once(self):
        self.snapshot({'package.json': '{}'})
        attempts = []

        def flaky():
            attempts.append(1)
            if len(attempts) == 1:
                raise ssl.SSLError('tls eof')
            return Response({'sha': SHA})

        self.routes[COMMIT_ROUTE] = flaky
        result = self.fetch()
        self.assertTrue(result['complete'], result['notes'])
        self.assertEqual(len(attempts), 2)
        self.assertIn('自动重试', result['network'][0]['detail'])

    def test_oversized_archive_is_incomplete(self):
        info = tarfile.TarInfo('acme-demo-' + SHA + '/big.bin')
        info.size = 1024 * 1024 * 1024
        self.routes[COMMIT_ROUTE] = Response({'sha': SHA})
        self.routes[ARCHIVE_ROUTE] = Response(
            gzip.compress(info.tobuf(format=tarfile.PAX_FORMAT) + b'\0' * 1024))
        result = self.fetch()
        self.assertFalse(result['complete'])
        self.assertEqual(result['sha'], SHA)
        self.assertIn('上限', '\n'.join(result['notes']))

    def test_request_blocked_cannot_hold_report_past_deadline(self):
        release = __import__('threading').Event()

        def blocked():
            release.wait(2)
            return Response({'sha': SHA})

        self.routes[COMMIT_ROUTE] = blocked
        try:
            start = time.monotonic()
            with patch.object(network, '_TOTAL_SECONDS', 0.1):
                result = network.fetch_repo('acme/demo')
            self.assertLess(time.monotonic() - start, 2)
            self.assertFalse(result['complete'])
            self.assertIn('超时', result['network'][0]['outcome'])
        finally:
            release.set()


if __name__ == '__main__':
    unittest.main()
