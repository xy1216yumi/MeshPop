"""P10 基线对照聚合：对比 harness 组与 direct 组的流水线成功率、评估通过率、时延与重试次数。

数据来源（同一 agent 的 metrics 目录）：
    generations.jsonl        harness 组：插件评估 + 自愈重试后的每次尝试
    baseline_direct.jsonl    direct 组：baseline_direct.py 直连网关的单次结果

用法：
    python scripts/meshpop/aggregate_metrics.py
    python scripts/meshpop/aggregate_metrics.py --agent ZYVMVW --out metrics_report.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "plugins" / "generate-3d"))

import config  # noqa: E402


def _load_jsonl(path: Path) -> list[dict]:
    rows: list[dict] = []
    if not path.exists():
        return rows
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def _avg(values: list[float]) -> float | None:
    return round(statistics.mean(values), 1) if values else None


def summarize(rows: list[dict]) -> dict:
    n = len(rows)
    if n == 0:
        return {"n": 0}
    pipeline_ok = sum(1 for r in rows if r.get("pipeline_status") == "success")
    eval_ok = sum(1 for r in rows if r.get("status") == "success")
    latencies = [r.get("gen_elapsed_ms") or r.get("elapsed_ms") for r in rows]
    latencies = [x for x in latencies if isinstance(x, (int, float))]
    attempts = [r.get("attempt") for r in rows if isinstance(r.get("attempt"), (int, float))]
    retried = sum(1 for r in rows if (r.get("attempt") or 1) > 1)
    conf = [r.get("confidence") for r in rows if isinstance(r.get("confidence"), (int, float))]
    unverified = sum(1 for r in rows if r.get("status") == "unverified")
    return {
        "n": n,
        "pipeline_success_rate": round(pipeline_ok / n, 3),
        "eval_pass_rate": round(eval_ok / n, 3),
        "avg_gen_ms": _avg(latencies),
        "avg_attempts": _avg(attempts),
        "retry_rate": round(retried / n, 3),
        "avg_confidence": _avg(conf),
        "unverified_rate": round(unverified / n, 3),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="聚合 harness vs direct 基线指标")
    ap.add_argument("--agent", default="ZYVMVW")
    ap.add_argument("--out", default="", help="可选：把汇总结果写成 JSON 文件")
    args = ap.parse_args()

    metrics_dir = Path(config.agents_root()) / args.agent / "metrics"
    harness_rows = _load_jsonl(metrics_dir / "generations.jsonl")
    direct_rows = _load_jsonl(metrics_dir / "baseline_direct.jsonl")

    report: dict[str, dict] = {}
    for group, rows in (("harness", harness_rows), ("direct", direct_rows)):
        for pipeline in ("text", "image", "multiview"):
            sub = [r for r in rows if r.get("pipeline") == pipeline]
            if sub:
                report[f"{group}/{pipeline}"] = summarize(sub)

    print(f"指标目录：{metrics_dir}\n")
    header = (f"{'组别/链路':<22}{'样本':>5}{'流水线成功率':>12}{'评估通过率':>12}"
              f"{'平均尝试':>9}{'重试率':>9}{'平均置信':>9}{'未接地率':>10}{'平均生成ms':>12}")
    print(header)
    print("-" * len(header))
    for key, s in report.items():
        if s["n"] == 0:
            continue
        eval_rate = "-" if key.startswith("direct") else f"{s['eval_pass_rate']:.0%}"
        conf = "-" if s["avg_confidence"] is None else f"{s['avg_confidence']:.2f}"
        unver = "-" if key.startswith("direct") else f"{s['unverified_rate']:.0%}"
        print(f"{key:<22}{s['n']:>5}{s['pipeline_success_rate']:>12.0%}{eval_rate:>12}"
              f"{(s['avg_attempts'] or 1):>9.2f}{s['retry_rate']:>9.0%}{conf:>9}{unver:>10}"
              f"{(s['avg_gen_ms'] or 0):>12.0f}")

    if args.out:
        Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\n汇总已写入 {args.out}")


if __name__ == "__main__":
    main()
