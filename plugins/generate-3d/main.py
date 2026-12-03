import os
import sys
import time
import requests
import base64
import json
import random
import importlib.util
from pathlib import Path

import httpx
from openai import OpenAI


def _load_sibling(name: str, filename: str):
    """按文件路径加载同目录模块，并注册进 sys.modules（dataclass 需要）。"""
    mod_name = f"meshpop_generate3d_{name}"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(
        mod_name, Path(__file__).resolve().with_name(filename)
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    spec.loader.exec_module(module)
    return module


# 同目录的 config.py：运行期配置（密钥、网关地址等一律从 env 读取，不写进代码）
cfg = _load_sibling("config", "config.py")

# 同目录的 scope.py：会话级资产作用域（agent + thread 维度）
scope = _load_sibling("scope", "scope.py")
scope.init(cfg.agents_root(), cfg.db_path())

# 代理只在本插件内部屏蔽（trust_env=False），不再改写整个进程的环境变量
_EVAL_CLIENT = None


def eval_client() -> OpenAI:
    """惰性创建 VLM 客户端，缺配置时给出可读的报错而不是导入期崩溃。"""
    global _EVAL_CLIENT
    if _EVAL_CLIENT is None:
        _EVAL_CLIENT = OpenAI(
            api_key=cfg.vlm_api_key(),
            base_url=cfg.vlm_base_url(),
            timeout=cfg.vlm_timeout(),
            http_client=httpx.Client(trust_env=False),
        )
    return _EVAL_CLIENT

def encode_image(image_path):
    with open(image_path, "rb") as image_file:
        return base64.b64encode(image_file.read()).decode('utf-8')


# ---- 上游故障归类（服务端问题：不做自愈重试、不转文生） -----------------------

_OOM_HINTS = ("out of memory", "cuda", "oom", "outofmemory", "显存")
_NET_HINTS = ("connection", "timed out", "timeout", "unreachable", "refused", "connect", "name or service not known")


def _classify_upstream(error_text: str) -> str:
    """把上游报错归类为服务端故障，返回给模型的明确文案（约束其不要反复重试/转文生）。"""
    msg = (error_text or "").strip()
    low = msg.lower()
    if any(h in low for h in _OOM_HINTS):
        return (
            "❌ 推理服务端显存不足（CUDA OOM），本次未产出 3D 模型。"
            "这是服务端故障：不要连续重复调用同一工具，也不要擅自改用文生 3D；"
            "请稍后再试，或联系管理员检查 GPU 显存与常驻进程。"
        )
    if any(h in low for h in _NET_HINTS):
        return (
            "❌ 推理网关暂时不可达或请求超时（服务端故障），本次未产出 3D 模型。"
            "不要连续重复调用同一工具，也不要擅自改用文生 3D；"
            "请稍后再试，或联系管理员确认网关是否在线。"
        )
    return f"❌ 生成失败：{msg or '上游未返回错误信息'}"


# 同目录的 evaluate.py：接地评估（下载预览视频 → 抽帧 → 原图+帧一起给 VLM）
evaluate = _load_sibling("evaluate", "evaluate.py")
evaluate.init(cfg, scope, eval_client)

# 同目录的 retry.py：P5 评估驱动自愈闭环（归因 → 调参/改写提示词 → 有限次重试 + 指标记录）
retry = _load_sibling("retry", "retry.py")
retry.init(cfg, scope, eval_client)

# 同目录的 styles.py：P6 风格预设与参数知识库
styles = _load_sibling("styles", "styles.py")

# 同目录的 memory_scope.py：会话作用域记忆（写入白名单 + 召回过滤），同名覆盖内置记忆工具
memory_scope = _load_sibling("memory_scope", "memory_scope.py")
memory_scope.init(cfg.agents_root(), scope)


def evaluate_3d_quality(reference: str, video_url: str, current_params: dict,
                        reference_kind: str = "image") -> dict:
    """接地评估。返回 verdict（status: success/retry/unverified）。"""
    return evaluate.judge(reference, video_url, current_params, reference_kind)


def _safe_judge(reference, video_url: str, params: dict, reference_kind: str) -> dict:
    """视频地址为空时不强行下载抽帧，直接给未接地结论，避免无意义的评估等待。"""
    if not video_url:
        return {"status": "unverified", "confidence": 0.0,
                "issues": ["预览视频地址为空，跳过接地评估"], "category": "none",
                "suggestion": "none", "grounded": False, "evidence": {}, "checks": []}
    return evaluate.judge(reference, video_url, params, reference_kind)


# 24GB 卡上采样步数上限：预设/归因都不得把初始步数抬到该值以上，避免再次 OOM。
_MAX_STEPS = 12


def _clamp_steps(params: dict) -> dict:
    for knob in ("ss_steps", "slat_steps"):
        if knob in params:
            params[knob] = max(6, min(_MAX_STEPS, int(params[knob])))
    return params


def _poll_status(session: requests.Session, status_url: str, timeout_sec: float) -> dict:
    """按截止时间轮询，直到 success/failed 或超时。返回最后一次状态字典（可能为空）。"""
    status_resp: dict = {}
    lo, hi = cfg.poll_bounds()
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        time.sleep(random.uniform(lo, hi))
        try:
            resp = session.get(status_url, timeout=15)
            if resp.status_code == 200:
                status_resp = resp.json()
                if status_resp.get("status") in ["success", "failed"]:
                    break
        except BaseException:
            continue
    return status_resp


def _poll_timeout_error(task_id, elapsed_ms: int) -> dict:
    return {"ok": False, "task_id": task_id,
            "error": f"任务仍在生成中，轮询超时（{int(cfg.poll_timeout_sec())}s 内未返回最终模型）。"
                     "后端可能仍在推理或 GLB 抽取中，请勿立即重复提交；可稍后凭任务编号查询。",
            "elapsed_ms": elapsed_ms}


def _run_image_once(session: requests.Session, image_path: str, params: dict) -> dict:
    """单次图生请求 + 轮询。返回统一结果字典，不做评估。"""
    started = time.time()
    try:
        with open(image_path, "rb") as f:
            files = {"file": (os.path.basename(image_path), f, "image/jpeg")}
            response = session.post(cfg.api("generate"), files=files, data=params, timeout=60)
        if response.status_code != 200:
            return {"ok": False, "task_id": None,
                    "error": f"HTTP {response.status_code}: {response.text[:200]}",
                    "elapsed_ms": int((time.time() - started) * 1000)}
        task_id = response.json().get("task_id")
    except (requests.RequestException, ValueError) as exc:
        return {"ok": False, "task_id": None, "error": str(exc),
                "elapsed_ms": int((time.time() - started) * 1000)}
    status_resp = _poll_status(session, cfg.api(f"status?task_id={task_id}"), cfg.poll_timeout_sec())
    elapsed_ms = int((time.time() - started) * 1000)
    if not status_resp:
        return {"ok": False, "task_id": task_id,
                "error": "轮询超时：网关未返回任务状态（可能不可达或推理进程已退出）",
                "elapsed_ms": elapsed_ms}
    if status_resp.get("status") == "failed":
        return {"ok": False, "task_id": task_id, "error": status_resp.get("error"),
                "elapsed_ms": elapsed_ms}
    if status_resp.get("status") != "success":
        return _poll_timeout_error(task_id, elapsed_ms)
    return {"ok": True, "task_id": task_id,
            "model_url": status_resp.get("model_url"),
            "video_url": status_resp.get("video_url"),
            "elapsed_ms": elapsed_ms}


def _run_text_once(session: requests.Session, prompt: str, params: dict) -> dict:
    """单次文生请求 + 轮询。返回统一结果字典，不做评估。"""
    started = time.time()
    data = {"prompt": prompt, **params}
    try:
        response = session.post(cfg.api("generate_text"), data=data, timeout=60)
        if response.status_code != 200:
            return {"ok": False, "task_id": None,
                    "error": f"HTTP {response.status_code}: {response.text[:200]}",
                    "elapsed_ms": int((time.time() - started) * 1000)}
        task_id = response.json().get("task_id")
    except (requests.RequestException, ValueError) as exc:
        return {"ok": False, "task_id": None, "error": str(exc),
                "elapsed_ms": int((time.time() - started) * 1000)}
    status_resp = _poll_status(session, cfg.api(f"status?task_id={task_id}"), cfg.poll_timeout_sec())
    elapsed_ms = int((time.time() - started) * 1000)
    if not status_resp:
        return {"ok": False, "task_id": task_id,
                "error": "轮询超时：网关未返回任务状态（可能不可达或推理进程已退出）",
                "elapsed_ms": elapsed_ms}
    if status_resp.get("status") == "failed":
        return {"ok": False, "task_id": task_id, "error": status_resp.get("error"),
                "elapsed_ms": elapsed_ms}
    if status_resp.get("status") != "success":
        return _poll_timeout_error(task_id, elapsed_ms)
    return {"ok": True, "task_id": task_id,
            "model_url": status_resp.get("model_url"),
            "video_url": status_resp.get("video_url"),
            "elapsed_ms": elapsed_ms}


def _base_params(pipeline: str) -> dict:
    """按链路给差异化初始采样参数；预设覆盖在调用处叠加，不在此硬编码。"""
    if pipeline == "text":
        # 24GB 卡上文本链路峰值敏感，步数与图生对齐到 12 保证不 OOM；guidance 放宽给模型发挥空间
        return {"ss_guidance": 6.0, "ss_steps": 12, "slat_guidance": 5.5, "slat_steps": 12}
    # 图生 / 多视图有原图锚点，低步数快速出图，重绘 guidance 收紧贴合轮廓
    return {"ss_guidance": 7.5, "ss_steps": 12, "slat_guidance": 3.0, "slat_steps": 12}


def _run_multiview_once(session: requests.Session, paths: list[str], params: dict) -> dict:
    """单次多视图重建请求 + 轮询。返回统一结果字典，不做评估。"""
    started = time.time()
    opened: list = []
    files: list = []
    try:
        for p in paths:
            f = open(p, "rb")
            opened.append(f)
            ext = Path(p).suffix.lower().lstrip(".")
            mime = "image/png" if ext == "png" else "image/jpeg"
            files.append(("files", (os.path.basename(p), f, mime)))
        try:
            resp = session.post(cfg.api("generate_multiview"), files=files, data=params, timeout=120)
            if resp.status_code != 200:
                return {"ok": False, "task_id": None,
                        "error": f"HTTP {resp.status_code}: {resp.text[:200]}",
                        "elapsed_ms": int((time.time() - started) * 1000)}
            tid = resp.json().get("task_id")
        except (requests.RequestException, ValueError) as exc:
            return {"ok": False, "task_id": None, "error": str(exc),
                    "elapsed_ms": int((time.time() - started) * 1000)}
        status_resp = _poll_status(session, cfg.api(f"status?task_id={tid}"), cfg.poll_timeout_sec())
        elapsed_ms = int((time.time() - started) * 1000)
        if not status_resp:
            return {"ok": False, "task_id": tid,
                    "error": "轮询超时：网关未返回任务状态（可能不可达或推理进程已退出）",
                    "elapsed_ms": elapsed_ms}
        if status_resp.get("status") == "failed":
            return {"ok": False, "task_id": tid, "error": status_resp.get("error"),
                    "elapsed_ms": elapsed_ms}
        if status_resp.get("status") != "success":
            return _poll_timeout_error(tid, elapsed_ms)
        return {"ok": True, "task_id": tid,
                "model_url": status_resp.get("model_url"),
                "video_url": status_resp.get("video_url"),
                "elapsed_ms": elapsed_ms}
    finally:
        for f in opened:
            f.close()


def _resolve_current_image(ref: str = "") -> scope.Asset:
    """解析本轮图片附件；参数为空或未命中时，自动回读本帧附件兜底登记。

    模型不需要自己 ls 找图：只要用户在本轮上传了图，工具直接取当前帧附件。
    """
    # 先把本轮附件登记进帧索引，再按入参解析。
    scope.register_inbound_attachments(scope.latest_inbound_attachments())
    if ref and ref.strip():
        return scope.resolve(ref)
    # 入参为空：取当前帧最新一张已登记图片
    assets = scope.list_assets()
    images = [a for a in assets if Path(a.path).suffix.lower() in scope.IMAGE_SUFFIXES]
    if images:
        return images[-1]
    raise scope.AssetNotFound(
        "本轮没有可用于图生的图片。请让用户重新上传一张参考图；不要改用文生 3D 替代。"
    )


def generate_3d_from_image(image_path: str = "") -> str:
    # 1. 只在当前会话作用域内解析：asset_id / 文件名 / 工作区相对路径 / 附件引用
    try:
        asset = _resolve_current_image(image_path)
    except scope.AssetNotFound as exc:
        return f"❌ {exc}"
    image_path = asset.path
    print(f"[*] 会话作用域命中 {asset.asset_id} -> {image_path}")

    session = requests.Session()
    session.trust_env = False

    params = dict(_base_params("image"))
    total = retry.max_attempts() if retry.enabled() else 1
    attempts: list[dict] = []
    best: dict | None = None

    for attempt in range(1, total + 1):
        try:
            once = _run_image_once(session, image_path, params)
        except BaseException as e:
            return f"❌ {_classify_upstream(str(e))}"
        if not once["ok"]:
            retry.record_metric({
                "pipeline": "image", "reference": image_path, "params": dict(params),
                "task_id": once["task_id"], "pipeline_status": "failed",
                "status": "failed", "error": once.get("error"),
                "attempt": attempt, "total_attempts": total, "elapsed_ms": once["elapsed_ms"],
            })
            return _classify_upstream(once.get("error"))

        scope.record_output(
            asset.asset_id,
            model_url=once["model_url"], video_url=once["video_url"],
            task_id=once["task_id"], params=dict(params),
        )
        verdict = _safe_judge(image_path, once["video_url"], params, "image")
        scope.record_output(asset.asset_id, eval={
            "status": verdict.get("status"), "confidence": verdict.get("confidence"),
            "issues": verdict.get("issues"), "category": verdict.get("category"),
            "grounded": verdict.get("grounded"),
            "frames": (verdict.get("evidence") or {}).get("frames"),
            "elapsed_ms": verdict.get("elapsed_ms"), "params": dict(params),
        })
        retry.record_metric({
            "pipeline": "image", "reference": image_path, "params": dict(params),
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
    return retry.media_envelope(
        report, best["model_url"], best["video_url"],
        eval_payload=retry.build_eval_payload(attempts, success),
    )

def generate_3d_from_multiview(image_paths_str: str) -> str:
    """【多视图 3D 生成】多张同物体不同角度照片联合重建，接评估 + 归因自愈重试闭环。"""
    raw_paths = [p.strip() for p in image_paths_str.split(",") if p.strip()]
    # 先登记本轮附件；参数为空时自动取当前帧全部图片作为多视图输入
    scope.register_inbound_attachments(scope.latest_inbound_attachments())
    if not raw_paths:
        assets = scope.list_assets()
        images = [a for a in assets if Path(a.path).suffix.lower() in scope.IMAGE_SUFFIXES]
        if len(images) >= 2:
            raw_paths = [a.path for a in images]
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
            return f"❌ {_classify_upstream(str(e))}"

        if not once["ok"]:
            retry.record_metric({
                "pipeline": "multiview", "reference": paths, "params": dict(params),
                "task_id": once["task_id"], "pipeline_status": "failed",
                "status": "failed", "error": once.get("error"),
                "attempt": attempt, "total_attempts": total, "elapsed_ms": once["elapsed_ms"],
                "tuning": "resample_only",
            })
            return _classify_upstream(once.get("error"))

        for asset in resolved:
            scope.record_output(
                asset.asset_id,
                model_url=once["model_url"], video_url=once["video_url"],
                task_id=once["task_id"], params=dict(params), pipeline="multiview",
            )

        # 接地评估：参考为多视角原图组，渲染帧与全部参考图一起送 VLM
        verdict = _safe_judge(paths, once["video_url"], params, "image")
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
            "tuning": "resample_only",
        })
        attempts.append({"verdict": verdict, "action": "", "params": dict(params),
                         "task_id": once["task_id"]})
        best = once

        if verdict.get("status") == "success" or not evaluate.should_retry(verdict):
            break
        if attempt == total:
            break

        # 多视图网关 OpenAPI 仅声明 files，未开放 ss/slat 采样参数（未声明字段被静默丢弃）；
        # 该链路重试只能同参重新采样，不做归因调参。
        action = "多视图网关未开放采样参数，同参重新采样"
        attempts[-1]["action"] = action
        print(f"[*] 自愈重试（第 {attempt} 轮后）：{action}")

    success = bool(attempts and attempts[-1]["verdict"].get("status") == "success")
    report = retry.final_report(attempts, success, best["model_url"], best["video_url"])
    return retry.media_envelope(
        report, best["model_url"], best["video_url"],
        eval_payload=retry.build_eval_payload(attempts, success),
    )

def generate_3d_from_text(prompt: str) -> str:
    # P6：先命中风格预设，装配提示词锚点与参数覆盖
    preset = styles.match(prompt)
    params = dict(_base_params("text"))
    current_prompt = prompt
    if preset:
        current_prompt, override = styles.apply(prompt, preset)
        params.update(override)
        params = _clamp_steps(params)
        print(f"[*] 命中风格预设 {preset['id']}（{preset['label']}）：{preset['note']}")

    session = requests.Session()
    session.trust_env = False
    total = retry.max_attempts() if retry.enabled() else 1
    attempts: list[dict] = []
    best: dict | None = None

    for attempt in range(1, total + 1):
        try:
            once = _run_text_once(session, current_prompt, params)
        except BaseException as e:
            return f"❌ {_classify_upstream(str(e))}"

        if not once["ok"]:
            retry.record_metric({
                "pipeline": "text", "prompt": current_prompt, "preset": preset["id"] if preset else None,
                "params": dict(params), "task_id": once["task_id"], "pipeline_status": "failed",
                "status": "failed", "error": once.get("error"), "attempt": attempt, "total_attempts": total,
                "elapsed_ms": once["elapsed_ms"],
            })
            return _classify_upstream(once.get("error"))

        verdict = _safe_judge(current_prompt, once["video_url"], params, "text")
        retry.record_metric({
            "pipeline": "text", "prompt": current_prompt, "preset": preset["id"] if preset else None,
            "params": dict(params), "task_id": once["task_id"], "pipeline_status": "success",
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

        # 归因决定动作：风格类问题改写提示词；其余按策略调参，文生链路随每次随机采样重新出图
        params, action = retry.next_params(verdict, params)
        if verdict.get("category") == "style_mismatch" or verdict.get("suggestion") == "none":
            current_prompt = retry.refine_prompt(current_prompt, verdict)
        attempts[-1]["action"] = action
        print(f"[*] 自愈重试（第 {attempt} 轮后）：{action}")

    success = bool(attempts and attempts[-1]["verdict"].get("status") == "success")
    prefix = f"🎨 风格预设：{preset['label']}\n\n" if preset else ""
    report = prefix + retry.final_report(attempts, success, best["model_url"], best["video_url"])
    return retry.media_envelope(
        report, best["model_url"], best["video_url"],
        eval_payload=retry.build_eval_payload(attempts, success),
    )

def smart_edit_3d(image_path: str = "", instruction: str = "") -> str:
    print(f"🎨 Agent 正在处理智能编辑请求: {instruction}")
    try:
        asset = _resolve_current_image(image_path)
    except scope.AssetNotFound as exc:
        return f"❌ {exc}。请直接使用当前对话的最新图片，不要自己去拼接路径。"
    image_path = asset.path

    sd_prompt_map = {
        "红": "vibrant red ruby gemstone, high brightness, shiny, detailed",
        "蓝": "vibrant blue sapphire gemstone, high brightness, shiny, detailed",
        "亮": "bright, glowing, cinematic lighting, highly detailed",
        "金": "pure gold, metallic texture, luxury, bright"
    }
    
    prompt = "a beautiful jewelry brooch, highly detailed, masterpiece"
    for key, val in sd_prompt_map.items():
        if key in instruction:
            prompt += f", {val}"

    url = cfg.api("repaint")
    try:
        with open(image_path, "rb") as f:
            files = {"file": (os.path.basename(image_path), f, "image/png")}
            data = {"prompt": prompt}
            response = requests.post(url, files=files, data=data, timeout=180)

        res_data = response.json()
        if res_data.get("status") != "success":
            return _classify_upstream(f"重绘失败：{res_data.get('error')}")

        new_image_url = res_data.get("image_url")
        new_image_path = os.path.join(os.path.dirname(image_path), "repainted_temp.png")
        img_data = requests.get(new_image_url, timeout=120).content
        with open(new_image_path, 'wb') as handler:
            handler.write(img_data)

        result = generate_3d_from_image(new_image_path)
        return f"🎨 **智能编辑与 3D 重建完成！**\n原始修改意图：{instruction}\n\n{result}"
    except Exception as e:
        return f"❌ {_classify_upstream(str(e))}"

def _coerce_boxes_permille(boxes_raw, w: int, h: int) -> list:
    """把千分比坐标(0-1000, 左上原点)换算成图像像素坐标，并 clamp 到图内。"""
    out: list = []
    for b in boxes_raw:
        if not isinstance(b, (list, tuple)) or len(b) != 4:
            continue
        try:
            x1, y1, x2, y2 = [float(v) for v in b]
        except (TypeError, ValueError):
            continue
        px1 = max(0, min(w - 1, int(round(x1 / 1000.0 * w))))
        py1 = max(0, min(h - 1, int(round(y1 / 1000.0 * h))))
        px2 = max(px1 + 1, min(w, int(round(x2 / 1000.0 * w))))
        py2 = max(py1 + 1, min(h, int(round(y2 / 1000.0 * h))))
        out.append([px1, py1, px2, py2])
    return out


def segment_and_generate(image_path: str = "", boxes: str = None) -> str:
    print(f"🔪 正在调用分割服务: {image_path}")
    try:
        asset = _resolve_current_image(image_path)
    except scope.AssetNotFound as exc:
        return f"错误：{exc}"
    image_path = asset.path

    # 读图尺寸：把千分比框统一换算成 SAM2 需要的像素坐标
    img_w = img_h = 0
    if boxes:
        try:
            from PIL import Image
            with Image.open(image_path) as im:
                img_w, img_h = im.size
            raw_boxes = json.loads(boxes)
            boxes = json.dumps(_coerce_boxes_permille(raw_boxes, img_w, img_h))
        except Exception as exc:
            print(f"[!] 坐标换算失败，按原样传递: {exc}")

    url = cfg.api("segment")
    try:
        with open(image_path, "rb") as f:
            data = {"boxes": boxes} if boxes else {}
            response = requests.post(url, files={"file": (os.path.basename(image_path), f, "image/png")}, data=data, timeout=120)
            
        res = response.json()
        if res.get("status") != "success":
            return _classify_upstream(f"分割失败：{res}")

        lines = []
        image_blocks = []
        _label_cn = {"frame": "金属架", "gem": "宝石", "part": "部件"}
        for idx, obj in enumerate(res.get("objects", [])):
            img_url = obj.get("url", "")
            area = obj.get("area", "未知")
            label = _label_cn.get(obj.get("label", ""), "物体")
            index = obj.get("index", idx)
            lines.append(f"### {label} {index} (面积: {area})")
            if img_url:
                image_blocks.append({
                    "type": "image",
                    "filename": f"seg_{index}_{label}.png",
                    "media_type": "image/png",
                    "source": {"type": "url", "url": img_url, "media_type": "image/png"},
                })

        report = "🔪 **分割完成！**\n\n" + "\n\n".join(lines)
        return retry.media_envelope(report, None, None, images=image_blocks)
    except Exception as e:
        return f"❌ {_classify_upstream(str(e))}"

def setup(ctx):
    ctx.tool(
        name="generate_3d_from_image",
        fn=generate_3d_from_image,
        description="【图生 3D 专用】根据当前会话中的一张图片生成 3D 模型。参数 image_path 可省略：工具会自动取本轮上传的最新图片；要指定时传当前会话的 asset_id（形如 mp_1a2b3c4d）、工作区相对路径（如 inbound/xxx.png）或 workspace:// 引用即可，不要贴本地磁盘路径。用户发图后立刻调用，不要用 ls / execute 自行寻找路径；找不到图就如实回报请用户重发，不要改用文生 3D。模型文件和预览视频由本工具直接作为附件返回，不要再用 shell 下载，也不要重复调用 send_file_to_user。"
    )
    ctx.tool(
        name="generate_3d_from_multiview",
        fn=generate_3d_from_multiview,
        description="【多视图 3D 生成专用】当用户一次性上传了 2-4 张同一物体不同角度的照片时使用。参数 image_paths_str 可省略：工具会自动取本轮上传的全部图片；要指定时用英文逗号拼接当前会话的 asset_id、工作区相对路径（inbound/xxx.png）或 workspace:// 引用，只解析本次对话内的图片；不要自己写代码生成图片或模型。模型文件和预览视频由本工具直接作为附件返回，不要再用 shell 下载，也不要重复调用 send_file_to_user。"
    )
    ctx.tool(
        name="generate_3d_from_text",
        fn=generate_3d_from_text,
        description="【文生 3D 专用】用户只用文字描述就要 3D 模型时直接调用：纯文字即可发起，不需要先准备图片或草图。把中文描述翻译成专业英文提示词后传入 prompt；风格词会自动装配预设（Q版可爱/写实/低多边形/材质质感/3D打印件）。生成后系统会接地评估，不达标在后台有限次自愈重试，无需重复调用。禁止自己写绘图/建模/渲染脚本，也不要用 shell 先画参考图；3D 模型只能由本工具对接的 TRELLIS 流水线生成。模型文件和预览视频由本工具直接作为附件返回，不要再用 shell 下载，也不要重复调用 send_file_to_user。"
    )
    ctx.tool(
        name="smart_edit_3d",
        fn=smart_edit_3d,
        description="【唯一合法的材质编辑工具】当用户要求修改 3D 模型的颜色、材质、光泽时，必须直接调用此工具。参数 1 是当前会话的 asset_id 或图片文件名，参数 2 是用户指令。严禁自己写代码解析或修改二进制文件！"
    )
    ctx.tool(
        name="segment_and_generate",
        fn=segment_and_generate,
        description="【多物体/部件分割专用】当用户要求把图中的物体或部件分开时使用。参数 image_path 可省略：工具自动取本轮上传的最新图片；要指定时传 asset_id、工作区相对路径（inbound/xxx.png）或 workspace:// 引用，系统只在本次对话内解析。boxes：必须先看图，识别出每一个要分离的部件（金属架主体、每一颗明显宝石/主石/大颗碎钻），对每个部件给出紧贴其边缘的边界框，一次传入全部框；格式为 JSON 字符串 [[x1,y1,x2,y2], ...]，坐标用千分比（0-1000，左上角为原点，x 向右、y 向下），一个框对应一个部件。整图分割（把图里所有物体/部件分开）也必须在看图后给全所有部件的框，禁止把整图分割理解成 boxes 留空；只有图片实在看不清、无法定位任何部件时才允许留空走自动兜底。绝对不要传本地磁盘绝对路径！"
    )
    # 同名覆盖内置 memory_save / memory_search：写入收窄 + 会话作用域召回过滤
    ctx.tool(
        name="memory_save",
        fn=memory_scope.memory_save,
        description="保存一条长期记忆。只接受用户长期偏好、项目级稳定事实和可复用规则；本轮任务的图、模型、参数、评估结论和路径不会写入。一条一句话，去掉本次任务细节。",
    )
    ctx.tool(
        name="memory_search",
        fn=memory_scope.memory_search,
        description="检索长期记忆，只返回当前会话可见内容；本会话的任务级记忆仅在本 thread 内可见，跨会话只召回用户偏好与项目级稳定事实。",
    )