import json
import os
import unittest
from importlib import metadata
from unittest.mock import patch

from repocheck.detect import manifests
from repocheck.machine.base import probe_tool


GREEN = '已声明要求满足，未实际启动'
RED = '当前环境不满足'
UNKNOWN = '无法确认'
YES, NO, MAYBE = '已满足', '不满足', '无法判断'


class AnalyzeTests(unittest.TestCase):
    def setUp(self):
        self.tools = {'node': (YES, '20.4.1'), 'node-platform': (YES, 'darwin arm64'),
                      'cargo': (YES, '1.80.0'), 'rustc': (YES, '1.80.0'), 'go': (YES, '1.22.1')}
        probe = patch.object(manifests, '_probe', side_effect=self.tools.__getitem__)
        self.probe = probe.start()
        self.addCleanup(probe.stop)

    def check(self, files, paths=(), complete=True):
        rows, result = manifests.legacy_analyze(files, list(paths), complete)
        for row in rows:
            self.assertEqual(set(row), {'group', 'name', 'want', 'actual', 'state', 'evidence', 'required'})
            self.assertIn(row['state'], (YES, NO, MAYBE))
            self.assertIsInstance(row['required'], bool)
            for field in ('group', 'name', 'want', 'actual', 'evidence'):
                self.assertIsInstance(row[field], str)
                self.assertTrue(row[field])
        return rows, result

    def test_no_manifest_or_partial_tree(self):
        for paths, complete, expected in [([], True, '未识别出可运行程序'),
                (['README.md', 'docs/image.png'], True, '未识别出可运行程序'),
                ([], False, UNKNOWN), (['nested/main.py'], True, UNKNOWN),
                (['tools/pom.xml'], True, UNKNOWN), (['ops/compose.yaml'], True, UNKNOWN),
                (['ui/index.html'], True, UNKNOWN), (['db/init.sql'], True, UNKNOWN),
                (['ui/package.json'], True, UNKNOWN),
                (['package-lock.json'], True, UNKNOWN)]:
            with self.subTest(paths=paths, complete=complete):
                self.assertEqual(self.check({}, paths, complete)[1], expected)
        self.assertEqual(self.check({'requirements.txt': ''}, complete=False)[1], UNKNOWN)
        self.assertEqual(self.check({'web/package.json': '{}'}, ['cli/main.py'])[1], UNKNOWN)

    def test_multicomponent_three_states_and_lock(self):
        files = {'api/pyproject.toml': '[project]\nrequires-python = ">=3.11,<4"',
                 'web/package.json': json.dumps({'engines': {'node': '<20'}, 'dependencies': {'abc': '^1'}})}
        rows, overall = self.check(files, ['web/package-lock.json', 'api/src/main.py', 'web/index.ts'])
        self.assertEqual(overall, RED)
        self.assertEqual({r['group'] for r in rows}, {'api', 'web'})
        self.assertEqual({r['state'] for r in rows}, {YES, NO, MAYBE})
        self.assertTrue(any(r['required'] and r['state'] == MAYBE and 'abc' in r['name'] for r in rows))
        self.assertTrue(any(not r['required'] and 'package-lock.json' in r['evidence'] for r in rows))

    def test_python_marker_and_local_versions(self):
        with patch.object(metadata, 'version', side_effect=lambda name: {'pkg': '2.4.1'}[name]):
            rows, overall = self.check({'requirements.txt': 'pkg~=2.4  # note\nskip; python_version < "2"\n'})
            self.assertEqual(overall, GREEN)
            self.assertTrue(any('pkg' in r['name'] and r['actual'] == '2.4.1' for r in rows))
            self.assertEqual(self.check({'requirements.txt': 'pkg<2'})[1], RED)
            self.assertEqual(self.check({'requirements.txt': 'pkg[extra]>=2'})[1], UNKNOWN)
        with patch.object(metadata, 'version', side_effect=metadata.PackageNotFoundError):
            self.assertEqual(self.check({'requirements.txt': 'missing-dep'})[1], RED)
            self.assertEqual(self.check({'pyproject.toml': '[project.optional-dependencies]\ntest=["missing-dep"]'})[1], GREEN)

    def test_pip_multiline_does_not_check_fragments_as_packages(self):
        with patch.object(metadata, 'version', return_value='1.2'):
            text = 'pkg==1.' + chr(92) + '\n2\n'
            self.assertEqual(self.check({'requirements.txt': text})[1], GREEN)
            self.assertEqual(self.check({'requirements.txt': 'pkg==' + chr(92)})[1], UNKNOWN)

    def test_python_unsupported_is_not_satisfied(self):
        for path, text in [('pyproject.toml', '[project]\ndynamic=["dependencies"]'),
                           ('pyproject.toml', '[project]\nrequires-python="^3.11"'),
                           ('pyproject.toml', '[project]\ndependencies="oops"'),
                           ('pyproject.toml', '[tool.poetry.dependencies]\npython="^3.11"'),
                           ('requirements.txt', '-r other.txt'), ('requirements.txt', 'a @ file:///tmp/a')]:
            with self.subTest(text=text):
                self.assertEqual(self.check({path: text})[1], UNKNOWN)

    def test_node_ranges(self):
        for want, expected in [('>=18 <21', GREEN), ('^20.1.0 || 22.x', GREEN), ('20', GREEN),
                               ('~20.3.0', RED), ('<=20', GREEN), ('>20', RED),
                               ('20.4.2', RED), ('>=20 || bad', UNKNOWN), ('lts/*', UNKNOWN)]:
            with self.subTest(want=want):
                self.assertEqual(self.check({'package.json': json.dumps({'engines': {'node': want}})})[1], expected)

    def test_node_platform_uses_runtime_and_denials(self):
        for oses, cpus, expected in [(['linux', 'darwin'], ['arm64'], GREEN),
                                     (['!darwin'], ['arm64'], RED), (['!win32'], ['x64'], RED),
                                     (['darwin'], {'arm': True}, UNKNOWN)]:
            with self.subTest(oses=oses, cpus=cpus):
                self.assertEqual(self.check({'package.json': json.dumps({'os': oses, 'cpu': cpus})})[1], expected)

    def test_node_dependency_classes(self):
        fields = {'devDependencies': {'test-kit': '1'}, 'optionalDependencies': {'addon': '2'},
                  'dependencies': {'addon': '1'}, 'peerDependencies': {'peer': '*'},
                  'peerDependenciesMeta': {'peer': {'optional': True}}}
        rows, overall = self.check({'package.json': json.dumps(fields)}, ['yarn.lock'])
        self.assertEqual(overall, GREEN)
        self.assertEqual({r['required'] for r in rows if r['state'] == MAYBE}, {False})
        fields['peerDependencies']['required-peer'] = '*'
        self.assertEqual(self.check({'package.json': json.dumps(fields)})[1], UNKNOWN)

    def test_rust_and_go_minimums_and_deps(self):
        cargo = '[package]\nname="app"\nrust-version="1.80"\n[dev-dependencies]\ntest-kit="1"\n'
        mod = 'module example.org/app\n\ngo 1.22.1\n'
        self.assertEqual(self.check({'rs/Cargo.toml': cargo, 'srv/go.mod': mod})[1], GREEN)
        self.assertEqual(self.check({'Cargo.toml': cargo.replace('1.80', '1.81')})[1], RED)
        self.assertEqual(self.check({'go.mod': mod.replace('1.22.1', '1.22.2')})[1], RED)
        files = {'rs/Cargo.toml': cargo + '[dependencies]\nserde={version="1",features=["derive"]}',
                 'srv/go.mod': mod + 'require (\n example.org/lib v1.2.0 // indirect\n)\nrequire example.org/other v0.3.0'}
        rows, result = self.check(files)
        self.assertEqual(result, UNKNOWN)
        self.assertEqual({r['group'] for r in rows if r['state'] == MAYBE and r['required']}, {'rs', 'srv'})
        for name in ['serde', 'example.org/lib', 'example.org/other']:
            self.assertTrue(any(name in r['name'] and r['required'] for r in rows))

    def test_dev_only_manifests_do_not_block_runtime(self):
        rows, result = self.check({'requirements.txt': ''}, ['requirements-dev.txt'])
        self.assertEqual(result, GREEN)
        self.assertTrue(any(not r['required'] and 'requirements-dev.txt' in r['evidence'] for r in rows))

    def test_missing_build_backend_is_not_a_runtime_failure(self):
        text = '[project]\nname="demo"\n[build-system]\nrequires=["isolated-builder>=2"]'
        with patch.object(metadata, 'version', side_effect=metadata.PackageNotFoundError):
            rows, overall = self.check({'pyproject.toml': text})
        self.assertEqual(overall, GREEN)
        row, = [r for r in rows if 'isolated-builder' in r['name']]
        self.assertEqual((row['state'], row['required']), (NO, False))
        self.assertIn('源码构建', row['evidence'])

    def test_detect_invalid_build_system_and_nonstandard_json(self):
        for path, text in [('package.json', '{"version": NaN}'),
                           ('pyproject.toml', '[project]\nname="demo"\n[build-system]\nbuild-backend="backend"')]:
            with self.subTest(path=path):
                self.assertEqual(self.check({path: text})[1], UNKNOWN)

    def test_broken_manifests_and_unsupported_versions(self):
        for path, text in [('package.json', '[]'), ('package.json', '{'), ('pyproject.toml', '['),
                           ('Cargo.toml', '[package]\nrust-version="1.*"'), ('go.mod', 'no go module'),
                           ('go.mod', 'module a\ngo 1.22\nrequire (\n'), ('go.mod', 'module a\ngo 1.x')]:
            with self.subTest(path=path, text=text):
                self.assertEqual(self.check({path: text})[1], UNKNOWN)

    def test_missing_tool_vs_probe_failure(self):
        for state, expected in [(NO, RED), (MAYBE, UNKNOWN)]:
            self.tools['node'] = state, '探测结果'
            self.assertEqual(self.check({'package.json': '{}'})[1], expected)

    def test_remote_commands_are_data_only(self):
        rows, overall = self.check({'package.json': json.dumps({'scripts': {'start': 'do-not-run'},
                                    'dependencies': {'not-a-program': '1'}, 'engines': {'untrusted': '1'}})})
        self.assertEqual(overall, UNKNOWN)
        self.assertTrue(all(call.args[0] == 'node' for call in self.probe.call_args_list))


class ProbeTests(unittest.TestCase):
    def test_skips_executable_outside_trusted_search_path(self):
        def first(binary, path=None):
            dirs = (path if path is not None else os.environ['PATH']).split(os.pathsep)
            return next((d + '/' + binary for d in dirs if d in available), None)

        for available in [{'/private/app/bin'}, {'/private/app/bin', '/usr/bin'}]:
            with self.subTest(available=available), patch.dict(os.environ, {'PATH': '/private/app/bin:/usr/bin'}), \
                 patch('shutil.which', side_effect=first), patch('subprocess.run') as run:
                self.assertEqual(probe_tool('node')[0], MAYBE)
                run.assert_not_called()

    def test_fixed_binary_and_clean_execution_context(self):
        with patch.dict(os.environ, {'NODE_OPTIONS': 'unexpected', 'PATH': '.'}), \
             patch('shutil.which', return_value='/usr/bin/node'), \
             patch('subprocess.run') as run:
            run.return_value.returncode = 0
            run.return_value.stdout = 'v20.4.1\n'
            self.assertEqual(probe_tool('node'), (YES, '20.4.1'))
            args, kwargs = run.call_args
            self.assertNotIn('.', kwargs['env']['PATH'].split(os.pathsep))
            self.assertEqual(list(args[0]), ['/usr/bin/node', '--version'])
            self.assertNotIn('NODE_OPTIONS', kwargs['env'])
            self.assertFalse(kwargs.get('shell', False))
            self.assertEqual(kwargs['cwd'], os.path.abspath(os.sep))
            self.assertGreater(kwargs['timeout'], 0)


if __name__ == '__main__':
    unittest.main()
