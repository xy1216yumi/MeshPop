"""接地（grounded）质量评估：让 VLM 真的看到 3D 预览视频的渲染帧。

旧实现只把原图喂给 VLM，并在提示里写"请你在脑海中假设你看到了这个 3D 模型"，
等于让模型凭想象判断，结论基本是噪声，也就导致"重试/不重试"没有依据。

新实现：
    1. 下载网关返回的预览视频；
    2. 用 ffmpeg（imageio-ffmpeg 自带二进制）均匀抽 N 帧；
    3. 把「原图 + 渲染帧」一起送给 VLM，要求输出结构化 JSON；
    4. 任何一步失败就返回 status="unverified"，不再假装评估成功。
"""

from __future__ import annotations

import base64
import io
import json
import subprocess
import tempfile
import time
from pathlib import Path

import requests
from PIL import Image

_cfg = None
_scope = None
_client_factory = None
_MAX_SIDE = 640


def init(cfg_module, scope_module, client_factory=None) -> None:
    global _cfg, _scope, _client_factory
    _cfg = cfg_module
    _scope = scope_module
    _client_factory = client_factory


def _frames_target() -> int:
    try:
        return max(1, min(8, int(_cfg.get("MESHPOP_EVAL_FRAMES", "4"))))
    except ValueError:
        return 4


def _min_confidence() -> float:
    try:
        return float(_cfg.get("MESHPOP_EVAL_MIN_CONFIDENCE", "0.5"))
    except ValueError:
        return 0.5


def enabled() -> bool:
    return _cfg.get("MESHPOP_EVAL_ENABLED", "1").strip().lower() not in {"0", "false", "no", "off"}


def _ffmpeg_exe() -> str | None:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def download_video(url: str, dest_dir: Path, timeout: int = 120) -> Path | None:
    if not url:
        return None
    try:
        session = requests.Session()
        session.trust_env = False
        resp = session.get(url, timeout=timeout, stream=True)
        if resp.status_code != 200:
            print(f"[!] 预览视频下载失败: HTTP {resp.status_code}")
            return None
        dest_dir.mkdir(parents=True, exist_ok=True)
        path = dest_dir / "preview.mp4"
        with open(path, "wb") as fh:
            for chunk in resp.iter_content(chunk_size=1024 * 512):
                if chunk:
                    fh.write(chunk)
        return path if path.stat().st_size > 0 else None
    except Exception as exc:
        print(f"[!] 预览视频下载异常: {exc}")
        return None


def _video_duration(video: Path) -> float:
    try:
        import imageio_ffmpeg

        gen = imageio_ffmpeg.read_frames(str(video))
        meta = next(gen)
        gen.close()
        return float(meta.get("duration") or 0.0)
    except Exception:
        return 0.0


def extract_frames(video: Path, out_dir: Path, n: int) -> list[Path]:
    exe = _ffmpeg_exe()
    if exe is None:
        print("[!] 缺少 ffmpeg，无法抽帧")
        return []
    out_dir.mkdir(parents=True, exist_ok=True)
    duration = _video_duration(video)
    frames: list[Path] = []
    for i in range(n):
        # 首帧贴近起点（避免纯黑开场），其余在 1/(n-1) 到末帧之间均匀取
        if n == 1:
            ts = duration * 0.5 if duration > 0 else 0.0
        elif i == 0:
            ts = 0.02 if duration > 0 else 0.0
        else:
            raw = duration * i / (n - 1) if duration > 0 else float(i)
            # 末帧贴死点时长会 Seek 越界导致抽帧失败，向内留 0.1s 余量
            ts = max(0.0, min(raw, duration - 0.1)) if duration > 0 else raw
        out = out_dir / f"frame_{i:02d}.jpg"
        cmd = [
            exe, "-y", "-loglevel", "error",
            "-ss", f"{ts:.2f}", "-i", str(video),
            "-frames:v", "1",
            "-vf", f"scale='min({_MAX_SIDE},iw)':-2",
            str(out),
        ]
        try:
            subprocess.run(cmd, check=True, capture_output=True, timeout=60)
        except Exception as exc:
            print(f"[!] 抽帧失败 (t={ts:.2f}): {exc}")
            continue
        if out.exists() and out.stat().st_size > 0:
            frames.append(out)
    return frames


def _b64_jpeg(path: Path) -> str | None:
    try:
        with Image.open(path) as im:
            im = im.convert("RGB")
            im.thumbnail((_MAX_SIDE, _MAX_SIDE))
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85)
            return base64.b64encode(buf.getvalue()).decode("utf-8")
    except Exception as exc:
        print(f"[!] 帧编码失败 {path.name}: {exc}")
        return None


_CATEGORIES = {
    "missing_part",   # 缺部件 / 缺面 / 破洞
    "proportions",    # 比例 / 轮廓失调
    "texture",        # 糊面 / 拉伸 / 材质错误
    "artifact",       # 碎片 / 悬空 / 背景残留
    "style_mismatch", # 与描述风格不符
    "none",
}

# 固定核验维度：前端按行渲染状态徽标。
_CHECK_DIMENSIONS = [
    "结构完整性",
    "目标一致性",
    "纹理材质",
    "渲染伪影",
    "风格一致性",
]
_CHECK_STATUS = {"pass", "warn", "fail"}


def _prompt(params: dict, frame_count: int, reference_kind: str, ref_label: str) -> str:
    return f"""
你是 3D 生成质量评审。下面先给{ref_label}，再给 N 张由生成结果渲染的帧（共 {frame_count} 张，按时间顺序）。
当前生成参数：{json.dumps(params, ensure_ascii=False)}

请只根据你实际看到的画面判断，不要假设。检查项：
1. 结构完整性：主体是否闭合、有无缺面/破洞/粘连；
2. 与目标一致性：轮廓、比例、关键特征是否对应；
3. 纹理与材质：有无糊面、拉伸、明显色块错误；
4. 渲染伪影：闪烁、悬空碎片、背景残留；
5. 风格一致性：是否符合目标描述里的风格。

只输出 JSON：
{{"status":"success" 或 "retry","confidence":0.0-1.0,"issues":["最多三条具体问题"],
"category":"missing_part|proportions|texture|artifact|style_mismatch|none",
"suggestion":"ss_steps|ss_guidance|slat_steps|slat_guidance|none",
"checks":[{{"dimension":"结构完整性|目标一致性|纹理材质|渲染伪影|风格一致性","status":"pass|warn|fail","note":"一句话说明"}}]}}
图片模糊、分辨率低时降低 confidence，不要编造问题。
"""


def _parse_json_loose(raw: str) -> dict:
    """VLM 偶尔会截断或加代码围栏，这里做一次宽松解析。"""
    text = (raw or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.startswith("json"):
            text = text[4:]
    try:
        return json.loads(text)
    except Exception:
        pass
    start, end = text.find("{"), text.rfind("}")
    if start != -1 and end > start:
        try:
            return json.loads(text[start:end + 1])
        except Exception:
            pass
    return {}


def _parse_checks(raw: object) -> list[dict]:
    """归一化 VLM 返回的逐项核验结果；非法条目丢弃，缺省维度不补空行。"""
    if not isinstance(raw, list):
        return []
    out: list[dict] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        dimension = str(item.get("dimension", "")).strip()
        status = str(item.get("status", "")).strip().lower()
        if dimension not in _CHECK_DIMENSIONS or status not in _CHECK_STATUS:
            continue
        note = str(item.get("note", "") or "").strip()
        row: dict = {"dimension": dimension, "status": status}
        if note:
            row["note"] = note
        out.append(row)
    return out


def judge(reference: str, video_url: str, current_params: dict,
          reference_kind: str = "image") -> dict:
    """返回 {"status","confidence","issues","category","suggestion","grounded","evidence"}。

    reference_kind="image"：reference 是原图本地路径，与渲染帧一起送 VLM；
    reference_kind="text" ：reference 是目标文字提示词（文生链路没有原图），作为参照文本。
    """
    started = time.time()
    base = {"grounded": False, "evidence": {}, "elapsed_ms": 0, "category": "none", "checks": []}
    if not enabled():
        return {**base, "status": "unverified", "confidence": 0.0,
                "issues": ["评估已关闭"], "suggestion": "none"}

    frames: list[Path] = []
    try:
        work = Path(tempfile.mkdtemp(prefix="meshpop_eval_"))
        video = download_video(video_url, work)
        if video is not None:
            frames = extract_frames(video, work / "frames", _frames_target())
    except Exception as exc:
        print(f"[!] 评估素材准备失败: {exc}")

    if not frames:
        return {**base, "status": "unverified", "confidence": 0.0,
                "issues": ["未能抽取渲染帧，评估未接地"], "suggestion": "none",
                "elapsed_ms": int((time.time() - started) * 1000)}

    reference_paths: list[str] = []
    if reference_kind == "image":
        reference_paths = list(reference) if isinstance(reference, (list, tuple)) else [str(reference)]
    ref_label = "多视角参考图" if len(reference_paths) > 1 else (
        "原图" if reference_kind == "image" else "目标文字描述")

    reference_b64s: list[str] = []
    if reference_kind == "image":
        for rp in reference_paths:
            b64 = _b64_jpeg(Path(rp))
            if b64:
                reference_b64s.append(b64)
        if not reference_b64s:
            return {**base, "status": "unverified", "confidence": 0.0,
                    "issues": ["参考图无法编码"], "suggestion": "none",
                    "elapsed_ms": int((time.time() - started) * 1000)}

    content = [
        {"type": "text", "text": _prompt(current_params, len(frames), reference_kind, ref_label)},
    ]
    if reference_kind == "image":
        for idx, b64 in enumerate(reference_b64s):
            content.append({"type": "text", "text": f"{ref_label} {idx + 1}/{len(reference_b64s)}："})
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})
    else:
        content.append({"type": "text", "text": f"目标描述：{reference}"})
    for idx, frame in enumerate(frames):
        b64 = _b64_jpeg(frame)
        if b64:
            content.append({"type": "text", "text": f"渲染帧 {idx + 1}/{len(frames)}："})
            content.append({"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}})

    try:
        if _client_factory is None:
            raise RuntimeError("VLM 客户端未注入")
        client = _client_factory()

        def _ask(messages: list) -> str:
            resp = client.chat.completions.create(
                model=_cfg.vlm_model(),
                messages=messages,
                response_format={"type": "json_object"},
                max_tokens=1200,
            )
            return resp.choices[0].message.content or ""

        raw = _ask([{"role": "user", "content": content}])
        data = _parse_json_loose(raw)
        if not data:
            # 解析失败时按严格 schema 重提取一次，避免偶发围栏/截断直接判 unverified
            retry_messages = [
                {"role": "user", "content": content},
                {"role": "user", "content": "上一条输出无法解析为 JSON。请只返回符合评审 schema 的 JSON 对象，不要加解释或代码围栏。"},
            ]
            raw = _ask(retry_messages)
            data = _parse_json_loose(raw)
        if not data:
            raise ValueError("VLM 返回无法解析为 JSON")
        status = str(data.get("status", "unverified")).lower()
        if status not in {"success", "retry"}:
            status = "unverified"
        confidence = float(data.get("confidence", 0.0) or 0.0)
        issues = [str(x) for x in (data.get("issues") or [])][:3]
        suggestion = str(data.get("suggestion", "none")).lower()
        category = str(data.get("category", "none")).lower()
        checks = _parse_checks(data.get("checks"))
        return {
            "status": status,
            "confidence": round(max(0.0, min(1.0, confidence)), 2),
            "issues": issues,
            "category": category if category in _CATEGORIES else "none",
            "suggestion": suggestion if suggestion in
            {"ss_steps", "ss_guidance", "slat_steps", "slat_guidance", "none"} else "none",
            "checks": checks,
            "grounded": True,
            "evidence": {"frames": len(frames), "video_url": video_url},
            "elapsed_ms": int((time.time() - started) * 1000),
        }
    except Exception as exc:
        print(f"[!] VLM 评估调用失败: {exc}")
        return {**base, "status": "unverified", "confidence": 0.0,
                "issues": [f"VLM 调用失败: {exc}"], "suggestion": "none",
                "evidence": {"frames": len(frames)},
                "elapsed_ms": int((time.time() - started) * 1000)}


def should_retry(verdict: dict) -> bool:
    return verdict.get("status") == "retry" and verdict.get("confidence", 0.0) >= _min_confidence()
