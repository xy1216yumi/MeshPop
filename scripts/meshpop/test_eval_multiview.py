"""#25/#26 回归：多视图评估闭环接线、参数自适应起点、抽帧与 JSON 解析鲁棒性。

运行：仓库 venv 下 `python scripts/meshpop/test_eval_multiview.py`
不发网络请求；闭环接线以源码静态断言为准，纯函数直接调用。
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "plugins" / "generate-3d"
sys.path.insert(0, str(PLUGIN))

# 让 scope/agents 根指向仓库数据目录，避免导入期落到 ~/.octop
os.environ.setdefault("OCTOP_HOME", str(REPO.parent / "MeshPop_data"))

import evaluate  # noqa: E402
import main  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool) -> None:
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        failures.append(name)


# ---- JSON 宽松解析 ----------------------------------------------------------

loose = evaluate._parse_json_loose('```json\n{"status": "success", "confidence": 0.9}\n```')
check("围栏 JSON 可解析", loose.get("status") == "success" and loose.get("confidence") == 0.9)

loose = evaluate._parse_json_loose('前面一段说明 {"status":"retry","confidence":0.8} 后面一句')
check("夹在散文中的 JSON 可提取", loose.get("status") == "retry")

check("纯噪声返回空 dict", evaluate._parse_json_loose("无法理解的输出") == {})

# ---- 参数自适应起点 ----------------------------------------------------------

text_p = main._base_params("text")
image_p = main._base_params("image")
mv_p = main._base_params("multiview")  # 非 text 链路走有原图锚点的基线

check("文生基线：高步数、宽 guidance",
      text_p["ss_steps"] == 25 and text_p["slat_steps"] == 25
      and text_p["ss_guidance"] == 6.0 and text_p["slat_guidance"] == 5.5)
check("图生基线：低步数、收紧轮廓 guidance",
      image_p["ss_steps"] == 12 and image_p["slat_steps"] == 12
      and image_p["ss_guidance"] == 7.5 and image_p["slat_guidance"] == 3.0)
check("多视图沿用图生基线", mv_p == image_p)

# ---- 多视图闭环接线（源码静态断言） -----------------------------------------

main_src = (PLUGIN / "main.py").read_text(encoding="utf-8")
eval_src = (PLUGIN / "evaluate.py").read_text(encoding="utf-8")

check("多视图把原图组作为参考送评估",
      'evaluate.judge(paths, once["video_url"], params, "image")' in main_src)
check("多视图失败尝试留痕", '"pipeline": "multiview"' in main_src)
check("多视图成功尝试留痕（含 grounded/confidence）",
      main_src.count('"pipeline": "multiview"') >= 2)
check("单次多视图请求函数已定义", "def _run_multiview_once(" in main_src)
check("闭环循环调用单次函数", "_run_multiview_once(session, paths, params)" in main_src)
check("旧版 60 轮硬轮询已移除", "range(60)" not in main_src and "time.sleep(5)" not in main_src)

# 多视图网关未开放采样参数：重试只能同参重采样，不做归因调参
mv_start = main_src.index("def generate_3d_from_multiview")
mv_end = main_src.index("def generate_3d_from_text")
mv_region = main_src[mv_start:mv_end]

check("多视图返回结构化媒体信封",
      "media_envelope(" in mv_region and 'report, best["model_url"]' in mv_region)

check("多视图重试不调用归因调参 next_params", "next_params" not in mv_region)
check("多视图指标标注 resample_only", mv_region.count('"tuning": "resample_only"') == 2)

# ---- 评估鲁棒性 --------------------------------------------------------------

check("评估支持多参考图列表", "isinstance(reference, (list, tuple))" in eval_src)
check("首帧贴近起点（避开纯黑开场）", "0.02" in eval_src)
check("JSON 解析失败有一次严格重提取", "retry_messages" in eval_src)
check("多视角参考标签生效", "多视角参考图" in eval_src)

print()
if failures:
    print(f"{len(failures)} 项失败：{failures}")
    sys.exit(1)
print("全部通过")
