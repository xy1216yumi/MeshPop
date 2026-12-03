# -*- coding: utf-8 -*-
"""多视图重试改为同参重采样：网关未开放采样参数，不调 next_params。"""
from pathlib import Path

MAIN = Path(r"D:\AAAApython\Octop_harness\MeshPop\plugins\generate-3d\main.py")
src = MAIN.read_text(encoding="utf-8")

start = src.index("def generate_3d_from_multiview")
end = src.index("def generate_3d_from_text")
region = src[start:end]

old = '''        params, action = retry.next_params(verdict, params)
        attempts[-1]["action"] = action
        print(f"[*] 自愈重试（第 {attempt} 轮后）：{action} → {params}")'''

new = '''        # 多视图网关 OpenAPI 仅声明 files，未开放 ss/slat 采样参数（未声明字段被静默丢弃）；
        # 该链路重试只能同参重新采样，不做归因调参。
        action = "多视图网关未开放采样参数，同参重新采样"
        attempts[-1]["action"] = action
        print(f"[*] 自愈重试（第 {attempt} 轮后）：{action}")'''

if old not in region:
    raise SystemExit("多视图重试块未命中，未改动")

region = region.replace(old, new, 1)
src = src[:start] + region + src[end:]
MAIN.write_text(src, encoding="utf-8")
print("[*] 多视图重试已改为 resample-only")
