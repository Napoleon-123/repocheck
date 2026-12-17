# 发布检查清单

每次对外发布（GitHub Release、推送 main、转公开仓库）前，按顺序执行并通过全部检查。任何一步失败即停下修复，不带病发布。

## 1. 静态质量门

```sh
python3 -m pytest -q                 # 全部通过
python3 -m ruff check src tests scripts
python3 -m mypy src
```

`tests/test_hygiene.py` 会扫描 git 跟踪内容，确认无私有目录、本机路径或构建机解释器泄漏；新增夹具若含路径，请使用 `user`/`example`/`realuser` 占位符。

## 2. 构建与发布门禁

```sh
python3 scripts/build.py dist --install
python3 scripts/release_check.py dist
```

`release_check.py` 是只读门禁（exit 0/1），核对：跟踪白名单、无 >1MB 大文件、zipapp 首行 `#!/usr/bin/env python3 -I`、vendored `packaging`（含 dist-info 许可署名）、wheel 不含 tests/docs、pyproject 必填元数据。

## 3. 自包含冒烟（干净环境）

```sh
python3 -m venv /tmp/rc-venv
/tmp/rc-venv/bin/python -c "import packaging"   # 应报 ModuleNotFoundError（证明环境干净）
/tmp/rc-venv/bin/python dist/repocheck --version
/tmp/rc-venv/bin/python dist/repocheck --fixture tests/fixtures/minimal --public --html /tmp/rc.html
test -s /tmp/rc.html
```

zipapp 在**未安装 packaging** 的解释器下必须能完整出报告，否则 vendoring 失效。

## 4. 分享面抽查

- 用 `--public` 导出一份报告，肉眼确认无用户名、无绝对路径（家目录已改写为 `~`）。
- `git ls-files` 里不得出现 `desktop/`、`docs/superpowers/`、`docs/research/`、`dist/`、`.tmp/`。
- 版本号：日常发布保持 patch 递增；转公开仓库的首次 Release 需升一个次版本号。

## 5. CI

`.github/workflows/test.yml`：`lint` job 跑 ruff+mypy，`test` job 跑 ubuntu/macos × Python 3.11–3.13 矩阵。私有阶段仅在 pull_request 和手动触发时运行；转公开时恢复 push 触发。
