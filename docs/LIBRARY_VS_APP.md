# 「能不能跑」与「能不能用」：库型项目的判定规则

RepoCheck 回答的是**这台机器能不能运行/构建这个仓库**。对应用（CLI、服务、桌面）来说，缺运行时就是硬阻塞；对库来说，还存在第三种用法：**被别的项目依赖**。此时本机不需要该语言的运行时，缺运行时不应判「不满足」。

## 规则

当 `project_kind == library`，且某条 `runtime` 要求在本机**未安装**（`actual == '未安装'`）时：

- 状态从 `fail` 降为 `warn`；
- `hard_gap` 置 `false`；
- 原因必须写明「作为库被依赖不需要本机运行时，仅在本地构建/测试该库时需要」；
- 只有“未安装”触发降级。**版本不匹配仍是 fail/warn 按原规则**，不会被这条规则吞掉；
- 非库型项目（cli/server/api_client/...）保持原判。

这满足铁律 3：不是「未知→通过」，而是有明确证据的「不适用/建议」；报告里仍显示 `有建议`，不会显示 `已满足`。

## 四个样本的前后对比

| 样本 | 类型 | 旧判定 | 新判定 | 原因 |
|---|---|---|---|---|
| `denoland/std` | library（Deno 库） | fail（deno 未安装） | warn | 消费该库不需要本机 deno；本地构建/测试才需要 |
| `csharp-lib` | library（.NET 库） | warn | warn（不变） | `dotnet` 本来就是构建列建议项，缺失已是 warn |
| `ruby-gem` | library（Ruby gem） | warn | warn（不变） | `ruby` 要求来自 gemspec，构建列建议项 |
| `py-lib`（flask） | cli（Flask 自带 `python -m flask` 入口） | warn | warn（不变） | 本机 Python 满足；规则不适用，但不误降级 |

## 分类边界（为什么 Flask 不是 library）

Flask 同时提供库 API 和 `python -m flask` 入口，`src/flask/__main__.py` 是真实的 CLI 入口；`src/flask/app.py`、`src/flask/cli.py` 这类包内模块不会触发 server/cli，但 `__main__.py` 会。因此 py-lib 只验证“CLI 不误降级”，库降级由 `denoland/std` 与 `test_library_missing_runtime_is_warn_with_reason` 覆盖。

## 边界

- 如果仓库同时是「库 + CLI」（例如既有 `lib/` 又有 `src/bin/`），`classify` 会先命中 CLI，规则不生效——这是有意的：仓库自带可执行入口时，缺运行时仍会阻塞运行。
- 如果运行时存在但版本过低，不走降级；库的构建/测试仍受版本约束。
- 该规则只影响结论展示，不改变 `requirements` 流、`to_install` 清单或任何证据。
