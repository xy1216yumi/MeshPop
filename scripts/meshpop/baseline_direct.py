"""P10 基线对照实验：直连 TRELLIS 网关（绕过插件的评估 / 自愈重试 / 记忆）跑同一批输入。

产出 `direct` 组指标，与 harness 组（插件 `generations.jsonl`）由 `aggregate_metrics.py` 对照聚合。
注意：直连组不做 VLM 评估，`status` 只表示流水线是否跑完；harness 组另有评估通过率。

用法（仓库 venv）：
    python scripts/meshpop/baseline_direct.py --pipeline text --prompts "a red chair,a cute cat figurine"
    python scripts/meshpop/baseline_direct.py --pipeline text --prompts-file prompts.txt --rounds 2
    python scripts/meshpop/baseline_direct.py --pipeline image --images a.png,b.png
"""

from __future__ import annotations

import argparse
import json
import random
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "plugins" / "generate-3d"))

import requests  # noqa: E402

import config  # noqa: E402


def poll(session: requests.Session, status_url: str, rounds: int = 36) -> dict:
    lo, hi = config.poll_bounds()
    for _ in range(rounds):
        time.sleep(random.uniform(lo, hi))
        try:
            resp = session.get(status_url, timeout=15)
            if resp.status_code == 200:
                st = resp.json()
                if st.get("status") in ("success", "failed"):
                    return st
        except BaseException:
            continue
    return {"status": "timeout"}


def main() -> None:
    ap = argparse.ArgumentParser(description="直连网关基线采集（绕过 harness 评估与重试）")
    ap.add_argument("--pipeline", choices=["text", "image", "multiview"], default="text")
    ap.add_argument("--prompts", default="", help="英文提示词，逗号分隔")
    ap.add_argument("--prompts-file", default="", help="每行一个提示词")
    ap.add_argument("--images", default="图片路径，逗号分隔（image / multiview 时用）")
    ap.add_argument("--rounds", type=int, default=1, help="每条输入重复次数")
    ap.add_argument("--agent", default="ZYVMVW", help="指标落库的 agent 目录名")
    args = ap.parse_args()

    prompts: list[str] = []
    if args.prompts_file:
        prompts = [ln.strip() for ln in Path(args.prompts_file).read_text(encoding="utf-8").splitlines() if ln.strip()]
    elif args.prompts:
        prompts = [p.strip() for p in args.prompts.split(",") if p.strip()]
    images = [p.strip() for p in args.images.split(",") if p.strip()]

    session = requests.Session()
    session.trust_env = False

    out_dir = Path(config.agents_root()) / args.agent / "metrics"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "baseline_direct.jsonl"

    def write(record: dict) -> None:
        record["saved_at"] = time.time()
        with open(out_path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")

    if args.pipeline == "text":
        if not prompts:
            raise SystemExit("文生基线需要 --prompts 或 --prompts-file")
        for prompt in prompts:
            for _ in range(args.rounds):
                started = time.time()
                resp = session.post(config.api("generate_text"), data={"prompt": prompt}, timeout=60)
                tid = resp.json().get("task_id")
                st = poll(session, config.api(f"status?task_id={tid}"))
                elapsed = int((time.time() - started) * 1000)
                write({
                    "group": "direct", "pipeline": "text", "prompt": prompt,
                    "task_id": tid, "pipeline_status": st.get("status"),
                    "status": st.get("status"), "attempt": 1, "total_attempts": 1,
                    "gen_elapsed_ms": elapsed, "model_url": st.get("model_url"),
                    "video_url": st.get("video_url"), "error": st.get("error"),
                })
                print(f"[direct text] {tid} {st.get('status')} {elapsed}ms")
    elif args.pipeline == "image":
        if not images:
            raise SystemExit("图生基线需要 --images")
        for img in images:
            for _ in range(args.rounds):
                started = time.time()
                with open(img, "rb") as f:
                    files = {"file": (Path(img).name, f, "image/jpeg")}
                    resp = session.post(config.api("generate"), files=files, timeout=60)
                tid = resp.json().get("task_id")
                st = poll(session, config.api(f"status?task_id={tid}"))
                elapsed = int((time.time() - started) * 1000)
                write({
                    "group": "direct", "pipeline": "image", "reference": img,
                    "task_id": tid, "pipeline_status": st.get("status"),
                    "status": st.get("status"), "attempt": 1, "total_attempts": 1,
                    "gen_elapsed_ms": elapsed, "model_url": st.get("model_url"),
                    "video_url": st.get("video_url"), "error": st.get("error"),
                })
                print(f"[direct image] {tid} {st.get('status')} {elapsed}ms")
    else:
        # multiview：一次请求带多张同物不同角度照片
        if len(images) < 2:
            raise SystemExit("多视图基线需要至少 2 张 --images")
        for _ in range(args.rounds):
            started = time.time()
            opened: list = []
            files: list = []
            try:
                for img in images:
                    f = open(img, "rb")
                    opened.append(f)
                    ext = Path(img).suffix.lower().lstrip(".")
                    mime = "image/png" if ext == "png" else "image/jpeg"
                    files.append(("files", (Path(img).name, f, mime)))
                resp = session.post(config.api("generate_multiview"), files=files, timeout=120)
                tid = resp.json().get("task_id")
                st = poll(session, config.api(f"status?task_id={tid}"))
            finally:
                for f in opened:
                    f.close()
            elapsed = int((time.time() - started) * 1000)
            write({
                "group": "direct", "pipeline": "multiview", "reference": images,
                "task_id": tid, "pipeline_status": st.get("status"),
                "status": st.get("status"), "attempt": 1, "total_attempts": 1,
                "gen_elapsed_ms": elapsed, "model_url": st.get("model_url"),
                "video_url": st.get("video_url"), "error": st.get("error"),
            })
            print(f"[direct multiview] {tid} {st.get('status')} {elapsed}ms")

    print(f"\n指标已追加到 {out_path}")


if __name__ == "__main__":
    main()
