"""P5/P6 纯函数回归：归因调参策略、参数边界、风格预设命中与装配。

运行：仓库 venv 下 `python scripts/meshpop/test_retry_styles.py`
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "plugins" / "generate-3d"))

import retry  # noqa: E402
import styles  # noqa: E402

failures: list[str] = []


def check(name: str, cond: bool) -> None:
    print(("PASS" if cond else "FAIL"), name)
    if not cond:
        failures.append(name)


# ---- clamp_params -----------------------------------------------------------

base = {"ss_guidance": 7.5, "ss_steps": 12, "slat_guidance": 3.0, "slat_steps": 12}

clamped = retry.clamp_params({"ss_steps": 99, "ss_guidance": 99, "slat_steps": 2, "slat_guidance": -1})
check("clamp 上界步数/guidance", clamped["ss_steps"] == 40 and clamped["ss_guidance"] == 12.0)
check("clamp 下界步数/guidance", clamped["slat_steps"] == 6 and clamped["slat_guidance"] == 1.0)
check("步数取整", isinstance(clamped["ss_steps"], int))

# ---- next_params 归因策略 ----------------------------------------------------

verdict_missing = {"category": "missing_part", "suggestion": "none"}
p, action = retry.next_params(verdict_missing, base)
check("missing_part 补 SS/SLAT 步数", p["ss_steps"] == 22 and p["slat_steps"] == 16)

verdict_prop = {"category": "proportions", "suggestion": "none"}
p, _ = retry.next_params(verdict_prop, base)
check("proportions 提 SLAT guidance", p["slat_guidance"] == 3.5)

verdict_tex = {"category": "texture", "suggestion": "none"}
p, _ = retry.next_params(verdict_tex, base)
check("texture 提 SS guidance 与 SLAT 步数", p["ss_guidance"] == 9.0 and p["slat_steps"] == 16)

verdict_style = {"category": "style_mismatch", "suggestion": "none"}
p, action = retry.next_params(verdict_style, base)
check("style_mismatch 不改参数", p == retry.clamp_params(base))
check("style_mismatch 动作指向改写提示词", "改写提示词" in action)

verdict_fallback = {"category": "none", "suggestion": "slat_steps"}
p, _ = retry.next_params(verdict_fallback, base)
check("suggestion 兜底旋钮生效", p["slat_steps"] == 16)

# ---- styles 预设 -------------------------------------------------------------

check("命中 Q版可爱", styles.match("生成一个可爱的猫女")["id"] == "chibi")
check("命中写实", styles.match("一张写实的金属茶壶")["id"] == "realistic")
check("命中低多边形", styles.match("lowpoly 风格的房子")["id"] == "lowpoly")
check("命中材质质感", styles.match("金属质感的戒指")["id"] == "pbr")
check("未命中返回 None", styles.match("一个普通的杯子") is None)

preset = styles.match("可爱猫女")
augmented, override = styles.apply("a catgirl", preset)
check("锚点追加到提示词", "chibi proportions" in augmented)
check("参数覆盖来自预设", override.get("slat_guidance") == 5.5)
augmented2, _ = styles.apply(augmented, preset)
check("锚点不重复追加", augmented2.count("chibi proportions") == 1)

print()
if failures:
    print(f"{len(failures)} 项失败：{failures}")
    sys.exit(1)
print("全部通过")
