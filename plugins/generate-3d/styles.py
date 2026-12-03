"""P6 风格预设与参数知识库。

把 3D 生成的风格 know-how 显性化成可配置预设：每个风格绑定
    - 中英文触发词（用户口语 / 模型英文表述都能命中）
    - 英文风格锚点（追加到提示词，避免模型每次自由发挥）
    - 参数覆盖（在 TRELLIS 默认参数上微调）

新增风格时只需在 PRESETS 里加一条，不用改主流程代码。
"""

from __future__ import annotations

# 参数基准：图生默认 ss_guidance 7.5/ss_steps 12/slat_guidance 3.0/slat_steps 12；
# 文生网关默认 ss_guidance 6.0/ss_steps 25/slat_guidance 5.5/slat_steps 25。
PRESETS: list[dict] = [
    {
        "id": "chibi",
        "label": "Q版可爱",
        "aliases": ["可爱", "q版", "萌", "卡通", "chibi", "kawaii", "cute", "动漫"],
        "anchors": "chibi proportions, big head small body, kawaii anime style, soft rounded shapes, pastel colors, sweet expression",
        "params": {"slat_guidance": 5.5},
        "note": "大头小身、圆润柔和、马卡龙配色",
    },
    {
        "id": "realistic",
        "label": "写实",
        "aliases": ["写实", "真实", "照片", "实拍", "逼真", "realistic", "photorealistic", "photo"],
        "anchors": "photorealistic, natural proportions, PBR materials, detailed surface textures, studio lighting",
        "params": {"ss_steps": 25, "slat_steps": 25},
        "note": "自然比例、真实材质、细节拉高采样步数",
    },
    {
        "id": "lowpoly",
        "label": "低多边形",
        "aliases": ["低多边形", "切面", "几何", "low-poly", "lowpoly", "geometric"],
        "anchors": "low-poly geometric style, flat shaded triangular facets, stylized clean silhouette",
        "params": {},
        "note": "三角切面、平直着色、轮廓干净",
    },
    {
        "id": "pbr",
        "label": "材质质感",
        "aliases": ["金属", "质感", "材质", "光泽", "pbr", "metallic", "glossy", "亮面"],
        "anchors": "physically based rendering, metallic and roughness materials, reflective highlights, studio product shot",
        "params": {"slat_guidance": 6.0},
        "note": "金属/粗糙度材质、高光产品光",
    },
    {
        "id": "printable",
        "label": "3D打印件",
        "aliases": ["打印", "手办", "实心", "可打印", "printable", "figurine", "3d print"],
        "anchors": "watertight manifold mesh, thick walls, single-piece solid, no floating parts, clean base",
        "params": {"ss_steps": 25, "slat_steps": 25},
        "note": "水密网格、壁厚、无悬空碎片",
    },
]


def match(text: str) -> dict | None:
    """按触发词命中预设；返回第一条命中的预设，未命中返回 None。"""
    hay = (text or "").lower()
    for preset in PRESETS:
        if any(alias in hay for alias in preset["aliases"]):
            return preset
    return None


def apply(base_prompt: str, preset: dict) -> tuple[str, dict]:
    """把风格锚点追加到提示词，并返回参数覆盖（不修改原基准参数）。"""
    prompt = (base_prompt or "").strip().rstrip(",. ")
    anchors = preset["anchors"]
    if anchors.split(",")[0].strip() not in prompt:
        prompt = f"{prompt}, {anchors}" if prompt else anchors
    return prompt, dict(preset.get("params") or {})


def preset_summary() -> str:
    """给工具描述用的一行清单。"""
    return "；".join(f"{p['label']}({'/'.join(p['aliases'][:3])})" for p in PRESETS)
