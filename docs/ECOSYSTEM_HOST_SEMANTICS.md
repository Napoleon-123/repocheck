# 生态清单：哪些事实真正约束「宿主」？

判定原则只有一句：**清单里写的是“这台机器必须有什么”，才参与宿主判定；描述目标平台、环境内自建或构建产物的事实，只作证据。**

| 生态 | 判宿主？ | 依据 | 实现 / 理由 |
|---|---|---|---|
| Nix (`flake.nix`) | 只判 `nix` 可执行文件是否存在 | `nixpkgs.url` 是输入源，`flake.lock` 的 `narHash` 是内容哈希，两者都不是版本号；Nix 版本本身不决定项目能否求值 | `ecosystems._PRESENCE_TOOL` → `nix`，`minimum=''`（构建列、建议级）。**不编造版本**；除非将来 flake 明确写出可解析的 `nix` 版本门槛，才另加解析 |
| CocoaPods (`Podfile`) | `platform :ios, '13.0'` **不判** | 它描述 App 的目标系统，不是运行 `pod` 的机器 | `_pod_quote` 只把平台写进证据文本，不生成版本要求 |
| CocoaPods (`Podfile.lock`) | **判** `pod >= COCOAPODS` | `COCOAPODS:` 记录生成锁文件的 CocoaPods 版本；旧版 `pod` 读新锁可能失败，这是工具自身的下限 | `ecosystems._pod_lock` → `key='pod'`、`scope='build'`、`hardness='recommended'`；版本行会替换同 key 的 presence 行 |
| Conda (`environment.yml`) | **不判**环境内 python | `- python=3.11` 由 conda 在环境内创建，不要求宿主装 3.11；宿主只需要 `conda` 本身 | `_conda_quote` 把 pin 作为上下文证据；要求是 `conda` presence（构建列、建议级） |
| Conda + `requirements.txt`（无 env） | 按 Python 项目的常规规则判 | 没有环境文件时，`requirements.txt` 不能单独声明 Python 下限；若 `pyproject.toml`/CI 写了 `requires-python`，按该声明判宿主 | 沿用 `manifests` 的 Python 解析与 `compare` 的 PEP 440 规则；不因 `requirements.txt` 凭空生成版本 |

## 三条容易越界的写法

1. **把锁文件哈希当版本**：`narHash`、`integrity`、`sha256` 都是内容摘要，不是版本，不能与 `nix --version` 比较。
2. **把平台当宿主**：`platform :ios`、`TargetFramework=net8.0`、`GOOS=windows` 是产物目标；只有它们对应的 SDK/工具链缺失才影响构建，且应落在构建列。
3. **把环境内自建当宿主**：conda/venv/nvm 里的解释器由项目自己创建，宿主版本只影响“能否创建该环境”，不影响“消费该库”。

对应测试：`tests/test_ecosystems.py::test_podfile_lock_names_the_cocoapods_tool_floor`、`::test_podfile_lock_version_replaces_presence_row`、`::test_conda_env_pin_is_shown_as_context_not_a_host_floor`、`::test_optional_toolchain_manifests_check_presence_only`。
