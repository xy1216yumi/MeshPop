"""P5 自愈重试闭环（Self-correction Loop）。

链路：单次生成 → 接地评估 → 归因分类 → 决定下一步动作（调参 / 改写提示词）→ 有限次重试。

归因分类（由 evaluate 模块从 VLM 结构化输出解析）：
    missing_part   缺部件 / 缺面 / 破洞
    proportions    比例 / 轮廓失调
    texture        糊面 / 拉伸 / 材质错误
    artifact       碎片 / 悬空 / 背景残留
    style_mismatch 与描述风格不符（主要靠改写提示词，不靠调参）
    none           无明确分类

调参策略（只在图生链路上游参数有效；文生链路当前网关只接受 prompt，重试主要靠提示词改写）：
    missing_part / artifact → 提升 SS 与 SLAT 采样步数，补全几何
    proportions              → 提升 SLAT guidance，收紧轮廓约束
    texture                  → 提升 SS guidance 与 SLAT 步数，改善表面细节
    style_mismatch           → 不改参数，改写提示词补风格锚点

所有参数调整都有上下界，避免盲目堆步数/guidance 烧算力。
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

_CATEGORY_LABEL = {
    "missing_part": "缺部件/破洞",
    "proportions": "比例失调",
    "texture": "纹理材质",
    "artifact": "渲染伪影",
    "style_mismatch": "风格不符",
    "none": "未归类",
}

_BOUNDS: dict[str, tuple[float, float]] = {
    "ss_steps": (6, 12),
    "ss_guidance": (1.0, 12.0),
    "slat_steps": (6, 12),
    "slat_guidance": (1.0, 12.0),
}

# 归因 → 参数增量
_CATEGORY_DELTAS: dict[str, dict[str, float]] = {
    "missing_part": {"ss_steps": 10, "slat_steps": 4},
    "artifact": {"ss_steps": 10, "slat_steps": 4},
    "proportions": {"slat_guidance": 0.5},
    "texture": {"ss_guidance": 1.5, "slat_steps": 4},
    "style_mismatch": {},
    "none": {},
}

# 兜底：VLM 只给了 suggestion 旋钮时的增量
_SUGGESTION_DELTA: dict[str, tuple[str, float]] = {
    "ss_steps": ("ss_steps", 10),
    "ss_guidance": ("ss_guidance", 1.5),
    "slat_steps": ("slat_steps", 4),
    "slat_guidance": ("slat_guidance", 0.5),
}

_cfg = None
_scope = None
_client_factory = None


def init(cfg_module, scope_module, client_factory=None) -> None:
    global _cfg, _scope, _client_factory
    _cfg = cfg_module
    _scope = scope_module
    _client_factory = client_factory


def enabled() -> bool:
    return _cfg.retry_enabled()


def max_attempts() -> int:
    return _cfg.retry_max_attempts()


def clamp_params(params: dict) -> dict:
    """把参数压回安全区间；步数取整，guidance 保留一位小数。"""
    out: dict[str, float] = {}
    for key, (lo, hi) in _BOUNDS.items():
        if key in params:
            val = float(params[key])
            val = max(lo, min(hi, val))
            out[key] = int(val) if key.endswith("steps") else round(val, 2)
    return out


def next_params(verdict: dict, params: dict) -> tuple[dict, str]:
    """根据评估结论算出下一轮参数与动作标签。返回 (new_params, action_label)。"""
    category = str(verdict.get("category") or "none").lower()
    deltas = dict(_CATEGORY_DELTAS.get(category, {}))
    action = f"归因：{_CATEGORY_LABEL.get(category, category)}"

    if not deltas:
        suggestion = str(verdict.get("suggestion") or "none").lower()
        if suggestion in _SUGGESTION_DELTA:
            knob, delta = _SUGGESTION_DELTA[suggestion]
            deltas = {knob: delta}
            action += f"；旋钮 {suggestion} +{delta}"
        elif category == "style_mismatch":
            action += "；改写提示词补风格锚点"
        else:
            action += "；保持参数，重新采样"

    merged = dict(params)
    for key, delta in deltas.items():
        merged[key] = merged.get(key, 0) + delta
    return clamp_params(merged), action


def refine_prompt(prompt: str, verdict: dict) -> str:
    """让 VLM 按评估问题改写英文提示词；失败时原样返回，不阻塞主流程。"""
    issues = "; ".join(verdict.get("issues") or [])
    category = verdict.get("category") or "none"
    instruction = f"""
You are refining a 3D generation prompt for TRELLIS.
Original English prompt: {prompt}
Detected problem category: {category}
Observed issues: {issues}

Rewrite into a concise professional English prompt that keeps the original subject and
explicitly addresses the issues. Do not invent new unrelated objects.
Return only JSON: {{"prompt": "the refined English prompt"}}
""".strip()
    try:
        if _client_factory is None:
            return prompt
        client = _client_factory()
        resp = client.chat.completions.create(
            model=_cfg.vlm_model(),
            messages=[{"role": "user", "content": instruction}],
            response_format={"type": "json_object"},
            max_tokens=500,
        )
        text = (resp.choices[0].message.content or "").strip()
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            refined = json.loads(text[start:end + 1]).get("prompt", "").strip()
            if refined and len(refined) >= 8:
                return refined
    except Exception as exc:
        print(f"[!] 提示词改写失败，沿用原提示词: {exc}")
    return prompt


# ---- 指标记录（供 P10 基线对照实验聚合） -------------------------------------

def metrics_dir() -> Path:
    agent, thread = _scope.current_scope()
    safe = lambda s: "".join(ch if ch.isalnum() or ch in "_.-" else "_" for ch in s)[:96]
    return Path(_cfg.agents_root()) / safe(agent) / "metrics"


def record_metric(record: dict) -> None:
    """把单次尝试的指标追加到 generations.jsonl；写失败不影响主流程。"""
    try:
        record.setdefault("group", "harness")
        record = {**record, "saved_at": time.time()}
        path = metrics_dir() / "generations.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        print(f"[!] 指标记录失败: {exc}")


def format_attempt(index: int, verdict: dict, action: str) -> str:
    status = verdict.get("status")
    if status == "unverified":
        label = "未接地"
        issues = "; ".join(verdict.get("issues") or ["原因未知"])
        return f"第 {index} 次：⚠️ 评估未接地（{issues}）"
    label = {"success": "通过", "retry": "建议重试"}.get(status, status)
    line = f"第 {index} 次：{label}（置信 {verdict.get('confidence', 0):.0%}，归因 {_CATEGORY_LABEL.get(verdict.get('category'), '未归类')}）"
    issues = verdict.get("issues") or []
    if issues:
        line += " — " + "；".join(issues[:2])
    if index > 1:
        line += f"（{action}）"
    return line


def _url_name(url: str, fallback: str) -> str:
    if url:
        seg = url.split("?", 1)[0].rstrip("/").split("/")[-1]
        if seg:
            return seg
    return fallback


def _verdict_summary(verdict: dict, index: int, action: str) -> dict:
    return {
        "index": index,
        "status": verdict.get("status"),
        "confidence": verdict.get("confidence", 0.0),
        "category": verdict.get("category", "none"),
        "category_label": _CATEGORY_LABEL.get(verdict.get("category"), "未归类"),
        "issues": list(verdict.get("issues") or []),
        "action": action or "",
        "grounded": bool(verdict.get("grounded")),
        "checks": list(verdict.get("checks") or []),
    }


def build_eval_payload(attempts: list[dict], success: bool) -> dict:
    """汇总多轮评估结果为前端可视化卡片用的结构化载荷。"""
    summaries = [
        _verdict_summary(a["verdict"], i + 1, a.get("action", ""))
        for i, a in enumerate(attempts)
    ]
    final = summaries[-1] if summaries else {
        "status": "unverified", "confidence": 0.0, "category": "none",
        "category_label": "未归类", "issues": [], "action": "", "grounded": False, "checks": [],
    }
    return {"success": success, "final": final, "attempts": summaries}


def media_envelope(
    report: str,
    model_url: str | None,
    video_url: str | None,
    *,
    model_name: str | None = None,
    video_name: str | None = None,
    eval_payload: dict | None = None,
    images: list[dict[str, Any]] | None = None,
) -> str:
    """组装前端可解析的结构化媒体块信封（JSON 数组）。

    - video 块：聊天页直接内嵌播放器（外链直连静态服务）。
    - file 块：GLB 文件卡片（外链直连下载），不落本地工作区，规避工作区漂移。
    - image 块：分割/中间结果图，让调用方能目视核对，而不只是看到外链文本。
    - text 块：评估过程报告，作为气泡正文。
    前端 ``parseStructuredToolOutput`` 按块类型解析；纯 markdown 外链不会被收集。
    """
    blocks: list[dict[str, Any]] = []
    for img in (images or []):
        if img.get("type") != "image" or not (img.get("source") or {}).get("url"):
            continue
        blocks.append(img)
    if video_url:
        blocks.append({
            "type": "video",
            "filename": video_name or _url_name(video_url, "preview.mp4"),
            "media_type": "video/mp4",
            "source": {"type": "url", "url": video_url, "media_type": "video/mp4"},
        })
    if model_url:
        blocks.append({
            "type": "file",
            "filename": model_name or _url_name(model_url, "model.glb"),
            "media_type": "model/gltf-binary",
            "source": {"type": "url", "url": model_url},
        })
    if report:
        blocks.append({"type": "text", "text": report})
    if eval_payload and eval_payload.get("attempts"):
        blocks.append({"type": "eval", "data": eval_payload})
    if not blocks:
        return report
    return json.dumps(blocks, ensure_ascii=False)


def final_report(attempts: list[dict], success: bool, model_url: str, video_url: str) -> str:
    """汇总多轮尝试过程，对用户和复盘都可见依据。产物链接由 media_envelope 单独成块。"""
    lines = [format_attempt(i + 1, a["verdict"], a.get("action", "")) for i, a in enumerate(attempts)]
    head = "🎉 **3D 模型生成成功！**" if success else "⚠️ 已达到最大重试次数，这是当前最佳结果："
    body = "\n".join(lines)
    return f"{head}\n\n{body}"
