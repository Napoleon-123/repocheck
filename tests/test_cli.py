import argparse
import io
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from repocheck import __main__ as cli


class ReportTests(unittest.TestCase):
    def test_only_public_repo_root_is_accepted(self):
        self.assertEqual(cli.repo_name('https://github.com/pallets/click.git/'), 'pallets/click')
        for bad in ('https://localhost/a/b', 'https://github.com/o/r/tree/main',
                    '../abc', 'abc/..', 'https://token@github.com/o/r', 'o/r?token=x', '-invalid/demo', 'bad_/demo'):
            with self.subTest(bad=bad), self.assertRaises(argparse.ArgumentTypeError):
                cli.repo_name(bad)

    def test_network_failure_remains_visible_in_both_reports(self):
        data = dict(repo='o/r', sha='', languages={}, files={}, paths=[], complete=False,
                    notes=['<script>sample</script>'], network=[dict(target='api.github.com',
                    at='2026-11-30T16:00:00+08:00', ms=15, status=429, outcome='已限流', detail='实测')])
        with TemporaryDirectory() as d, patch.object(cli, 'fetch_repo', return_value=data):
            target = Path(d) / 'report.html'
            out = io.StringIO()
            with redirect_stdout(out), redirect_stderr(io.StringIO()):
                cli.main(['o/r', '--html', str(target)])
            html = target.read_text(encoding='utf-8')
            for value in ['429', 'api.github.com', '无法确认', '2026-11-30T16:00:00+08:00', '迁移']:
                self.assertIn(value, html)
                self.assertIn(value, out.getvalue())
            # Untrusted notes must reach the HTML only in an escaped form: either as HTML
            # entities or as JSON unicode escapes inside the embedded data block.
            self.assertTrue('&lt;script&gt;sample&lt;/script&gt;' in html
                            or '\\u003cscript\\u003esample\\u003c' in html)
            # The raw script tag from user input should not appear unescaped
            self.assertNotIn('<script>sample</script>', html)

    def test_existing_report_is_preserved(self):
        with TemporaryDirectory() as d:
            path = Path(d) / 'report.html'
            path.write_text('previous run')
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit), patch.object(cli, 'fetch_repo') as fetch:
                cli.main(['o/r', '--html', str(path)])
            fetch.assert_not_called()
            self.assertEqual(path.read_text(), 'previous run')
