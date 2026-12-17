# Changelog

## 0.1.2 — 2026-12-17

- 构建指纹：`--version` 与报告 JSON 的 `generator` 字段携带版本、commit、dirty 标志与构建时间；
  源码运行与 pip 安装版回退为纯版本号
- `scripts/board.py`：单次构建、用产物直跑看板，逐份校验指纹，指纹不一致即失败；
  `index.html` 页脚打印构建指纹
- Java 门槛：Maven / Gradle 声明的 java 版本为硬性要求，清单（pom.xml）为主证据，
  devcontainer 证据仅在单独成行时保持建议级别
- wrapper 豁免改为“仓库自带 wrapper 才豁免”：gradlew（gradle-wrapper.properties）、
  mvnw / mvnw.cmd、tools/bazel；`.bazelversion` 单独存在与 stack.yaml 仍为硬门槛
- 缺工具链的失败理由补上工具名（`缺少工具链 <tool>：本机未安装`）
- 安装器：保留 Python 3.11 版本闸门，启动器候选列表不再包含机器特定路径（hygiene 门禁恢复绿色）

## 0.1.1 — 2026-12-16

- 初始发布：对照公开 GitHub 项目的运行要求与本机环境，不执行目标项目代码
- 报告 JSON / HTML / CSV / diff 导出；`--public` 脱敏分享路径
- 判定链：缺工具链硬门槛、CI 矩阵与环境文件建议、gradle wrapper 豁免、
  fail 分档（未安装 / 版本不满足）
