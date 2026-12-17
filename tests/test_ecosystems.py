"""Declared runtime versions from Maven, Gradle, Composer, Bundler, .NET, Elixir, SwiftPM."""
from repocheck.detect.ecosystems import detect_ecosystems


def _one(files, paths):
    reqs = detect_ecosystems(files, paths)
    assert len(reqs) == 1, reqs
    return reqs[0]


def test_maven_java_version_is_read():
    text = ('<project>\n  <properties>\n'
            '    <maven.compiler.release>17</maven.compiler.release>\n'
            '  </properties>\n</project>\n')
    req = _one({'pom.xml': text}, ['pom.xml'])
    assert (req.key, req.minimum, req.scope, req.hardness) == ('java', '17', 'build', 'hard')
    assert req.evidence.path == 'pom.xml' and req.evidence.line == 3


def test_maven_legacy_1_8_is_normalised():
    text = '<project><properties><java.version>1.8</java.version></properties></project>'
    assert _one({'pom.xml': text}, ['pom.xml']).minimum == '8'


def test_gradle_source_compatibility():
    text = "android {\n  compileOptions {\n    sourceCompatibility JavaVersion.VERSION_11\n  }\n}"
    assert _one({'build.gradle': text}, ['build.gradle']).minimum == '11'


def test_composer_php_requirement():
    text = '{\n  "require": {\n    "php": ">=8.1",\n    "ext-json": "*"\n  }\n}\n'
    req = _one({'composer.json': text}, ['composer.json'])
    assert (req.key, req.minimum) == ('php', '>=8.1')
    assert req.evidence.line == 3


def test_composer_without_php_requirement_is_silent():
    assert detect_ecosystems({'composer.json': '{"require": {"psr/log": "^3"}}'}, ['composer.json']) == []


def test_gemfile_and_gemspec_ruby():
    assert _one({'Gemfile': 'source "https://rubygems.org"\nruby "3.2.2"\n'}, ['Gemfile']).minimum == '3.2.2'
    gemspec = "Gem::Specification.new do |s|\n  s.required_ruby_version = '>= 3.0'\nend\n"
    assert _one({'demo.gemspec': gemspec}, ['demo.gemspec']).minimum == '>= 3.0'


def test_csproj_target_framework():
    text = '<Project>\n  <PropertyGroup>\n    <TargetFramework>net8.0</TargetFramework>\n  </PropertyGroup>\n</Project>'
    req = _one({'App.csproj': text}, ['App.csproj'])
    assert (req.key, req.minimum) == ('dotnet', '8.0')


def test_mix_exs_elixir_range():
    text = 'def project do\n  [app: :demo, elixir: "~> 1.14", version: "0.1.0"]\nend\n'
    assert _one({'mix.exs': text}, ['mix.exs']).minimum == '>= 1.14'


def test_package_swift_tools_version():
    text = '// swift-tools-version:5.9\nimport PackageDescription\n'
    assert _one({'Package.swift': text}, ['Package.swift']).minimum == '5.9'


def test_missing_manifest_content_is_not_invented():
    assert detect_ecosystems({}, ['pom.xml', 'composer.json']) == []


def test_r_description_depends():
    text = 'Package: rlang\nDepends: R (>= 3.5.0), methods\n'
    req = _one({'DESCRIPTION': text}, ['DESCRIPTION'])
    assert (req.key, req.minimum, req.ecosystem) == ('R', '>=3.5.0', 'cran')


def test_julia_project_compat():
    text = '[deps]\nJSON = "1"\n\n[compat]\njulia = "1.6"\n'
    req = _one({'Project.toml': text}, ['Project.toml'])
    assert (req.key, req.minimum) == ('julia', '>=1.6')


def test_dart_pubspec_environment_sdk():
    text = ('name: demo\nenvironment:\n  sdk: ">=3.0.0 <4.0.0"\n'
            'dependencies:\n  http: ^1.0.0\n')
    req = _one({'pubspec.yaml': text}, ['pubspec.yaml'])
    assert (req.key, req.minimum) == ('dart', '>=3.0.0 <4.0.0')


def test_haskell_tested_with_uses_the_lowest_ghc():
    text = 'name: aeson\ntested-with: GHC ==9.4.7 || ==9.2.8\n'
    assert _one({'aeson.cabal': text}, ['aeson.cabal']).minimum == '>=9.2.8'


def test_perl_three_digit_version_is_normalised():
    assert _one({'cpanfile': "requires 'perl', '5.036';\n"},
                ['cpanfile']).minimum == '>=5.36'
    makefile = "use ExtUtils::MakeMaker;\nMIN_PERL_VERSION => '5.010',\n"
    assert _one({'Makefile.PL': makefile}, ['Makefile.PL']).minimum == '>=5.10'


def test_zig_minimum_version():
    text = '.{\n  .name = .demo,\n  .minimum_zig_version = "0.12.0",\n}\n'
    req = _one({'build.zig.zon': text}, ['build.zig.zon'])
    assert (req.key, req.minimum) == ('zig', '>=0.12.0')


def test_new_ecosystems_are_recommendations_in_the_build_column():
    """Consuming a library must not require its language runtime on this machine."""
    req = _one({'DESCRIPTION': 'Depends: R (>= 4.0)\n'}, ['DESCRIPTION'])
    assert req.scope == 'build' and req.hardness == 'recommended'


def test_bazel_version_pin():
    req = _one({'.bazelversion': '7.1.1\n'}, ['.bazelversion'])
    assert (req.key, req.minimum, req.ecosystem) == ('bazel', '7.1.1', 'bazel')


def test_scala_build_sbt():
    text = 'ThisBuild / scalaVersion := "3.3.1"\nname := "demo"\n'
    assert _one({'build.sbt': text}, ['build.sbt']).minimum == '3.3.1'


def test_crystal_shard_yml():
    text = 'name: demo\ncrystal: ">= 1.9.0"\n'
    assert _one({'shard.yml': text}, ['shard.yml']).minimum == '>=1.9.0'


def test_nim_nimble_requires():
    text = 'version = "1.0"\nrequires "nim >= 1.6.0"\n'
    assert _one({'demo.nimble': text}, ['demo.nimble']).minimum == '>=1.6.0'


def test_ocaml_opam_dependency():
    text = 'depends: [\n  "ocaml" {>= "4.14.0"}\n]\n'
    assert _one({'demo.opam': text}, ['demo.opam']).minimum == '>=4.14.0'


def test_optional_toolchain_manifests_check_presence_only():
    for name, text, key in (
        ('flake.nix', '{ inputs.nixpkgs.url = "github:NixOS/nixpkgs"; }\n', 'nix'),
        ('environment.yml', 'name: x\ndependencies:\n  - python=3.11\n', 'conda'),
        ('Podfile', "platform :ios, '13.0'\n", 'pod'),
    ):
        req = _one({name: text}, [name])
        assert (req.key, req.minimum) == (key, '')
        assert req.hardness == 'recommended'


def test_conda_env_pin_is_shown_as_context_not_a_host_floor():
    from repocheck.detect.ecosystems import detect_ecosystems
    rows = detect_ecosystems({'environment.yml': 'dependencies:\n  - python=3.11\n'},
                             ['environment.yml'])
    assert len(rows) == 1
    row = rows[0]
    assert (row.key, row.minimum, row.hardness) == ('conda', '', 'recommended')
    assert row.evidence.quote == '环境内自建 python=3.11'


def test_podfile_lock_names_the_cocoapods_tool_floor():
    """`platform :ios` is the app target; only COCOAPODS: constrains this machine."""
    from repocheck.detect.ecosystems import detect_ecosystems
    text = ('PODS:\n  - AFNetworking (4.0.1)\n\nCOCOAPODS: 1.15.2\n')
    rows = detect_ecosystems({'Podfile.lock': text}, ['Podfile.lock'])
    assert len(rows) == 1
    row = rows[0]
    assert (row.key, row.minimum, row.scope, row.hardness) == ('pod', '>=1.15.2', 'build',
                                                              'recommended')
    assert 'COCOAPODS' in row.evidence.quote


def test_podfile_lock_version_replaces_presence_row():
    from repocheck.detect.ecosystems import detect_ecosystems
    rows = detect_ecosystems(
        {'Podfile': "platform :ios, '13.0'\n", 'Podfile.lock': 'COCOAPODS: 1.16.2\n'},
        ['Podfile', 'Podfile.lock'])
    assert len(rows) == 1
    assert (rows[0].key, rows[0].minimum) == ('pod', '>=1.16.2')
