"""从静态体检结果生成迁移建议；不执行目标仓库或迁移工具。"""


import shutil
from pathlib import PurePosixPath


_READY = "已声明要求满足，未实际启动"
_GATE = {
    _READY: "仅通过静态检查，未取得真实 profile。",
    "未识别出可运行程序": "迁移不适用；先确认仓库中有可执行代码和入口。",
    "当前环境不满足": "暂不适合实施迁移；先解决目标项目的必需条件，再记录原行为。",
    "无法确认": "暂不实施迁移；先为入口、依赖和本机环境补证，再复核。",
}
_SOURCE = {".py", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".go", ".rs"}
_SKIP = {"vendor", "node_modules", "dist", "build", "target", "docs", "examples", "fixtures"}


def _clues(paths: list[str]) -> dict[str, str]:
    """各取一个路径示例；不读取文件，也不假定不同路径属于同一子项目。"""
    clues: dict[str, str] = {}
    for raw in paths:
        p = PurePosixPath(raw.lower())
        dirs = set(p.parts[:-1])
        if (dirs & _SKIP or any(d.startswith(".") for d in dirs)
                or p.suffix not in _SOURCE or p.name.endswith(".d.ts")):
            continue
        if (dirs & {"bench", "benches", "benchmark", "benchmarks"}
                or p.stem.startswith(("bench_", "benchmark_"))
                or p.stem in {"bench", "benchmark"} or p.stem.endswith(".bench")):
            kind = "基准"
        elif (dirs & {"test", "tests", "__tests__", "spec"} or p.stem.startswith("test_")
              or p.stem in {"test", "tests", "spec"} or p.stem.endswith(("_test", ".test", ".spec"))):
            kind = "测试"
        elif p.suffix != ".rs" and p.stem not in {"__init__", "__main__", "main", "setup", "conftest"}:
            kind = "模块"
        else:
            continue
        clues.setdefault(kind, raw)
        if len(clues) == 3:
            break
    return clues


def assess(paths: list[str], rows: list[dict], overall: str) -> list[str]:
    tools = {name: shutil.which(name) for name in ("fast-anything", "rust-anything", "cargo", "rustc")}
    inventory = "；".join(f"{name}={'已找到' if path else '未找到'}" for name, path in tools.items())
    lines = [f"目标项目：{overall}。{_GATE[overall]}"]
    if overall in {"当前环境不满足", "无法确认"}:
        for row in rows:
            if row['required'] and row['state'] != '已满足':
                lines.append(f"待复核：{row['group']} / {row['name']}（{row['state']}）；"
                             f"要求：{row['want']}；本机：{row['actual']}；依据：{row['evidence']}。")
    lines.append(f"本机迁移工具（仅查 PATH，未运行或安装，不改变项目判定）：{inventory}。")
    if overall != _READY:
        return lines

    clues = _clues(paths)
    lines.append("路径线索：" + "；".join(f"{k}：{clues.get(k, '未识别')}" for k in ("模块", "测试", "基准"))
                 + "。文件名不能证明热点、测试覆盖或兼容性。")
    lines.append("热点加速（EL4CTEO/fast-anything）：先用代表性负载测量，区分 CPU 计算与 I/O 等待。"
                 "只在实测定位热点后考虑加速；工具辅助记录、验证和切换，Rust 实现仍需开发。")

    missing = [n for n in ("rust-anything", "cargo", "rustc") if not tools[n]]
    missing += [k + "路径线索" for k in ("测试", "模块") if k not in clues]
    lines.append("渐进移植（erkamyaman/rust-anything）：上游 README 说明 analyze/profile 分别给出移植计划和负载剖析，"
                 "record 记录原行为，gate 回放对照，go 一次处理一个单元；CLI/HTTP 服务还可用 app record 记录入口行为、"
                 "用 front-door 把未移植请求交回原实现。这些流程未在本机运行，与目标项目的兼容性未知；"
                 "样本通过不能证明所有行为一致。")
    if missing:
        lines.append("移植决策：先补数据，缺少：" + "、".join(missing) + "；暂不实施。")
    else:
        lines.append("移植决策：先留原实现基线和输入输出快照；确认工具适配、模块可隔离且测试覆盖其边界后，"
                     "可做一个可回退的模块试点。新旧实现用同一批样例做行为回放，性能单独测；"
                     "行为不一致或收益未达标就切回原实现。")
    lines.append("框架替换或整项重写是独立决策，不是渐进移植的自动结果。没有明确目标框架和可验证收益，"
                 "不建议整项重写；重审前需核对原生及平台依赖、行为验收标准和回退条件。")
    return lines
