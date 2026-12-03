# -*- coding: utf-8 -*-
"""一次性补丁：把多视图函数替换为评估+自愈重试闭环版本；文生基线参数改走 _base_params。"""
from pathlib import Path

MAIN = Path(r"D:\AAAApython\Octop_harness\MeshPop\plugins\generate-3d\main.py")

NEW_FUNC = '''def generate_3d_from_multiview(image_paths_str: str) -> str:
    """【多视图 3D 生成】多张同物体不同角度照片联合重建，接评估 + 归因自愈重试闭环。"""
    raw_paths = [p.strip() for p in image_paths_str.split(",") if p.strip()]
    if len(raw_paths) < 2:
        return "❌ 多视图重建需要至少 2 张同一物体不同角度的照片；单图请用图生链路。"
    print(f"📸 多视图生成，共 {len(raw_paths)} 张图")

    resolved: list = []
    paths: list[str] = []
    for p in raw_paths:
        try:
            asset = scope.resolve(p)
        except scope.AssetNotFound as exc:
            return f"❌ {exc}"
        resolved.append(asset)
        paths.append(asset.path)
        print(f"[*] 多视图作用域命中 {asset.asset_id} -> {asset.path}")

    session = requests.Session()
    session.trust_env = False

    params = dict(_base_params("image"))
    total = retry.max_attempts() if retry.enabled() else 1
    attempts: list[dict] = []
    best: dict | None = None

    for attempt in range(1, total + 1):
        try:
            once = _run_multiview_once(session, paths, params)
        except BaseException as e:
            return f"❌ 请求发生异常：{str(e)}"

        if not once["ok"]:
            retry.record_metric({
                "pipeline": "multiview", "reference": paths, "params": dict(params),
                "task_id": once["task_id"], "pipeline_status": "failed",
                "status": "failed", "error": once.get("error"),
                "attempt": attempt, "total_attempts": total, "elapsed_ms": once["elapsed_ms"],
            })
            return f"❌ 生成失败：{once.get('error')}"

        for asset in resolved:
            scope.record_output(
                asset.asset_id,
                model_url=once["model_url"], video_url=once["video_url"],
                task_id=once["task_id"], params=dict(params), pipeline="multiview",
            )

        # 接地评估：参考为多视角原图组，渲染帧与全部参考图一起送 VLM
        verdict = evaluate.judge(paths, once["video_url"], params, "image")
        for asset in resolved:
            scope.record_output(asset.asset_id, eval={
                "status": verdict.get("status"), "confidence": verdict.get("confidence"),
                "issues": verdict.get("issues"), "category": verdict.get("category"),
                "grounded": verdict.get("grounded"),
                "frames": (verdict.get("evidence") or {}).get("frames"),
                "elapsed_ms": verdict.get("elapsed_ms"), "params": dict(params),
            })
        retry.record_metric({
            "pipeline": "multiview", "reference": paths, "params": dict(params),
            "task_id": once["task_id"], "pipeline_status": "success",
            "status": verdict.get("status"),
            "confidence": verdict.get("confidence"), "category": verdict.get("category"),
            "issues": verdict.get("issues"), "grounded": verdict.get("grounded"),
            "attempt": attempt, "total_attempts": total,
            "gen_elapsed_ms": once["elapsed_ms"], "eval_elapsed_ms": verdict.get("elapsed_ms"),
            "model_url": once["model_url"], "video_url": once["video_url"],
        })
        attempts.append({"verdict": verdict, "action": "", "params": dict(params),
                         "task_id": once["task_id"]})
        best = once

        if verdict.get("status") == "success" or not evaluate.should_retry(verdict):
            break
        if attempt == total:
            break

        params, action = retry.next_params(verdict, params)
        attempts[-1]["action"] = action
        print(f"[*] 自愈重试（第 {attempt} 轮后）：{action} → {params}")

    success = bool(attempts and attempts[-1]["verdict"].get("status") == "success")
    report = retry.final_report(attempts, success, best["model_url"], best["video_url"])
    return retry.media_envelope(report, best["model_url"], best["video_url"])

'''

src = MAIN.read_text(encoding="utf-8")
start = src.index("def generate_3d_from_multiview")
end = src.index("def generate_3d_from_text")
src = src[:start] + NEW_FUNC + src[end:]

old_text = ('    base_params = {"ss_guidance": 6.0, "ss_steps": 25, '
            '"slat_guidance": 5.5, "slat_steps": 25}\n'
            '    params = dict(base_params)')
new_text = '    params = dict(_base_params("text"))'
if old_text in src:
    src = src.replace(old_text, new_text)
    print("[*] 文生基线参数已切换到 _base_params")
else:
    print("[!] 文生基线参数片段未命中，需人工核对")

MAIN.write_text(src, encoding="utf-8")
print("[*] 多视图闭环补丁写入完成")
