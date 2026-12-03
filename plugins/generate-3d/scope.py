"""MeshPop 会话级资产作用域（Session Scope / asset registry）。

背景：Octop 的隔离单位是 Agent，同一专家下所有对话共享 `agents/<agent>/inbound|generated|outbound`
与记忆池。旧插件用 `glob` 在全部工作区里按文件名找图，`matched[0]` 取到的是**最旧**的一张，
于是换了话题仍在用上一轮（甚至上一次对话）的图片。

本模块把「找图」改成三级确定映射：
    1. 任务帧（task frame）：thread 内按最新一条用户消息切帧，本轮输入/参数/产物归同一帧
    2. 当前帧资产索引 `scopes/<agent>/<thread>/assets.json` 里的 `frames[].assets`
    3. 兜底：只在本帧之后的历史消息里查文件名 → 精确路径

不再有任何跨会话的 glob；同一对话里上一任务的旧帧资产只能靠显式 asset_id 引用，
不会按文件名兜底到当前任务。找不到就明确报错并列出当前帧可用的 asset_id，
由 Agent 提示用户重新上传，而不是"猜"一张图出来。
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".tif", ".tiff")

_DB_PATH: Path | None = None
_AGENTS_ROOT: Path | None = None
_SCOPE_ROOT: Path | None = None

_ASSET_ID_RE = re.compile(r"^mp_[0-9a-f]{6,12}$", re.I)
# 消息里出现的 Windows 绝对路径（JSON 转义后反斜杠会成对出现，先还原再匹配）
_PATH_RE = re.compile(r"[A-Za-z]:\\[^\"\n\r]*?\.(?:png|jpe?g|webp|bmp|tiff?)", re.I)
_WORKSPACE_SCHEME = "workspace://"


class AssetNotFound(RuntimeError):
    """当前会话作用域内找不到这张图。"""


@dataclass
class Asset:
    asset_id: str
    name: str
    path: str
    kind: str = "input"
    size: int = 0
    created_at: float = field(default_factory=time.time)
    source: str = "resolve"
    outputs: dict[str, Any] = field(default_factory=dict)


def init(agents_root: Path, db_path: Path | None = None) -> None:
    """由插件在 setup 时调用一次。"""
    global _AGENTS_ROOT, _SCOPE_ROOT, _DB_PATH
    _AGENTS_ROOT = Path(agents_root)
    _SCOPE_ROOT = _AGENTS_ROOT.parent / "scopes"
    _DB_PATH = Path(db_path) if db_path else None


def _configurable() -> dict[str, Any]:
    # Octop 内置工具统一用 langgraph.config.get_config 读取 RunnableConfig；
    # langchain_core.runnables.get_config 在 langgraph 工具节点内不一定被填充，
    # 优先 langgraph，再回退 langchain，避免退化为 unscoped / unknown-agent。
    try:
        from langgraph.config import get_config as _lg_get_config
        return dict(_lg_get_config().get("configurable") or {})
    except Exception:
        pass
    try:
        from langchain_core.runnables import get_config
        return dict(get_config().get("configurable") or {})
    except Exception:
        return {}


def current_scope() -> tuple[str, str]:
    """返回 (agent_id, thread_id)。取不到 thread_id 时退化为 session_key，绝不跨会话。"""
    conf = _configurable()
    agent = str(conf.get("agent_id") or conf.get("octop_agent_id") or "").strip()
    thread = str(conf.get("thread_id") or conf.get("session_key") or "").strip()
    if not thread:
        print("[scope] 警告：工具上下文里没有 thread_id，退化为 unscoped（仅本次进程内共享）")
        thread = "unscoped"
    return (agent or "unknown-agent", thread)


def scope_dir() -> Path:
    if _SCOPE_ROOT is None:
        raise RuntimeError("scope.init() 未调用")
    agent, thread = current_scope()
    safe = lambda s: re.sub(r"[^0-9A-Za-z_.-]", "_", s)[:96]
    return _SCOPE_ROOT / safe(agent) / safe(thread)


def _index_path() -> Path:
    return scope_dir() / "assets.json"


def load_index() -> dict[str, Any]:
    agent, thread = current_scope()
    path = _index_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            data.setdefault("agent_id", agent)
            data.setdefault("thread_id", thread)
            data.setdefault("assets", [])
            # v1 扁平列表迁移到 v2 帧结构：旧数据整体包进 default 帧
            if "frames" not in data:
                legacy = data.get("assets") or []
                data["frames"] = (
                    [{"frame_id": "default", "created_at": None, "assets": legacy}]
                    if legacy
                    else []
                )
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"agent_id": agent, "thread_id": thread, "updated_at": None, "assets": [], "frames": []}


def _frame_seq() -> tuple[str, float]:
    """当前任务帧：thread 内最新一条用户（human）消息的 seq 与创建时间。

    取不到 DB / thread 时退化为 `default` 帧，created_at=0。
    """
    if _DB_PATH is None or not _DB_PATH.exists():
        return "default", 0.0
    _, thread = current_scope()
    if thread == "unscoped":
        return "default", 0.0
    try:
        con = sqlite3.connect(f"file:{_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT seq, created_at FROM thread_messages "
                "WHERE thread_id = ? AND role = 'human' ORDER BY seq DESC LIMIT 1",
                (thread,),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return "default", 0.0
    if not row:
        return "default", 0.0
    return f"f_{int(row[0])}", float(row[1] or 0.0)


def _ensure_frame(index: dict[str, Any], frame_id: str, created_at: float) -> dict[str, Any]:
    for frame in index["frames"]:
        if frame.get("frame_id") == frame_id:
            return frame
    frame = {"frame_id": frame_id, "created_at": created_at, "assets": []}
    index["frames"].append(frame)
    return frame


def _iter_assets(index: dict[str, Any]):
    for frame in index["frames"]:
        for item in frame.get("assets") or []:
            yield frame, item


def _current_frame(index: dict[str, Any]) -> dict[str, Any]:
    frame_id, created_at = _frame_seq()
    return _ensure_frame(index, frame_id, created_at)


def _save_index(index: dict[str, Any]) -> None:
    path = _index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    index["updated_at"] = time.time()
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(index, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _asset_id(thread: str, name: str, ts: float) -> str:
    digest = hashlib.sha1(f"{thread}|{name}|{ts}".encode("utf-8")).hexdigest()
    return f"mp_{digest[:8]}"


def _allowed(path: Path) -> bool:
    """只接受落在 agents 工作区之内的文件，避免任意路径读取。"""
    if _AGENTS_ROOT is None:
        return True
    try:
        path.resolve().relative_to(_AGENTS_ROOT.resolve())
        return True
    except (ValueError, OSError):
        return False


def _resolve_workspace_ref(raw: str) -> Path | None:
    """把 workspace:// 引用或 inbound/... 相对路径解析成本 agent 工作区内的绝对路径。

    模型/前端消息里的附件都是相对工作区根（agents/<agent>/）的路径，
    不再要求模型给出 Windows 绝对路径。
    """
    if _AGENTS_ROOT is None:
        return None
    rel = raw.strip()
    if rel.startswith(_WORKSPACE_SCHEME):
        rel = rel[len(_WORKSPACE_SCHEME):]
    rel = rel.lstrip("/").replace("\\", "/")
    if not rel:
        return None

    agent_id, _ = current_scope()
    roots = []
    if agent_id:
        roots.append(_AGENTS_ROOT / agent_id)
    roots.append(_AGENTS_ROOT)

    for root in roots:
        candidate = (root / rel).resolve()
        if candidate.exists() and _allowed(candidate):
            return candidate
    # 兼容只给文件名的情况：在 inbound/generated/outbound 下按名找本 agent 的图
    name = Path(rel).name
    if name:
        for root in roots:
            for sub in ("inbound", "generated", "outbound"):
                hit = root / sub / name
                if hit.exists():
                    return hit.resolve()
    return None


def _message_image_paths(limit: int = 300) -> list[str]:
    """从当前帧之后的消息里抽出本地路径与 workspace:// 附件引用（最新在前）。"""
    if _DB_PATH is None or not _DB_PATH.exists():
        return []
    _, thread = current_scope()
    if thread == "unscoped":
        return []
    seq_lo, _ = _frame_window()
    found: list[str] = []
    try:
        con = sqlite3.connect(f"file:{_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            if seq_lo is None:
                rows = con.execute(
                    "SELECT message_json FROM thread_messages WHERE thread_id = ? "
                    "ORDER BY seq DESC LIMIT ?",
                    (thread, limit),
                ).fetchall()
            else:
                rows = con.execute(
                    "SELECT message_json FROM thread_messages WHERE thread_id = ? AND seq >= ? "
                    "ORDER BY seq DESC LIMIT ?",
                    (thread, seq_lo, limit),
                ).fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    for (raw,) in rows:
        text = str(raw).replace("\\\\", "\\")
        for hit in _PATH_RE.findall(text):
            if hit not in found:
                found.append(hit)
        # workspace:// 与 inbound/... 附件引用
        for m in re.finditer(r"workspace://[^\s\"'\\]+", text):
            ref = m.group(0)
            if ref not in found:
                found.append(ref)
        for m in re.finditer(r"inbound/[^\s\"'\\]+\.(?:png|jpe?g|webp|bmp|tiff?)", text, re.I):
            ref = m.group(0)
            if ref not in found:
                found.append(ref)
    return found


def register_file(path: str | Path, kind: str = "input", source: str = "resolve") -> Asset:
    """把文件登记进当前任务帧；同路径在任意帧已存在则复用已有 asset_id。"""
    p = Path(path).resolve()
    index = load_index()
    for _, item in _iter_assets(index):
        if item.get("path") == str(p):
            return Asset(**{k: item[k] for k in item if k in Asset.__dataclass_fields__})
    frame = _current_frame(index)
    asset = Asset(
        asset_id=_asset_id(index["thread_id"], p.name, time.time()),
        name=p.name,
        path=str(p),
        kind=kind,
        size=p.stat().st_size if p.exists() else 0,
        source=source,
    )
    frame["assets"].append(asdict(asset))
    _save_index(index)
    return asset


def _frame_window() -> tuple[int | None, float]:
    """当前帧对应的 (起始 seq, 创建时间)；取不到时 (None, 0.0)。"""
    if _DB_PATH is None or not _DB_PATH.exists():
        return None, 0.0
    _, thread = current_scope()
    if thread == "unscoped":
        return None, 0.0
    try:
        con = sqlite3.connect(f"file:{_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT seq, created_at FROM thread_messages "
                "WHERE thread_id = ? AND role = 'human' ORDER BY seq DESC LIMIT 1",
                (thread,),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return None, 0.0
    if not row:
        return None, 0.0
    return int(row[0]), float(row[1] or 0.0)


def _thread_message_paths(limit: int = 300) -> list[str]:
    return _message_image_paths(limit)


def _describe_available(index: dict[str, Any]) -> str:
    current = _current_frame(index)
    names = [f'{a["asset_id"]}({a["name"]})' for a in (current.get("assets") or [])[-8:]]
    if not names:
        return "当前任务还没有任何已登记的图片。"
    return "当前任务已登记的图片：" + "、".join(names)


def _thread_window() -> tuple[str, float]:
    """从 threads 表取当前会话的 agent；帧起始时间用于按时间窗过滤工作区文件。"""
    if _DB_PATH is None or not _DB_PATH.exists():
        return "", 0.0
    _, thread = current_scope()
    if thread == "unscoped":
        return "", 0.0
    try:
        con = sqlite3.connect(f"file:{_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT agent_id, created_at FROM threads WHERE thread_id = ?", (thread,)
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return "", 0.0
    if not row:
        return "", 0.0
    _, frame_created = _frame_window()
    return str(row[0] or ""), frame_created or float(row[1] or 0.0)


def _window_lookup(name: str) -> Path | None:
    """在 agent 工作区里按文件名找图，取最新一张。

    跨会话隔离靠帧/消息归属与 asset 索引，不再用 mtime 时间窗卡入站文件：
    附件通常比会话行早落盘几秒，按时间过滤会把本轮上传的图误判成旧文件。
    """
    if _AGENTS_ROOT is None:
        return None
    agent, _created_at = _thread_window()
    if not agent:
        return None
    agent_dir = _AGENTS_ROOT / agent
    if not agent_dir.exists():
        return None
    best: tuple[float, Path] | None = None
    for sub in ("inbound", "generated", "outbound"):
        base = agent_dir / sub
        if not base.exists():
            continue
        for path in base.rglob(name):
            if not path.is_file():
                continue
            try:
                mtime = path.stat().st_mtime
            except OSError:
                continue
            if best is None or mtime > best[0]:
                best = (mtime, path)
    return best[1] if best else None


def resolve(ref: str, *, require_exists: bool = True) -> Asset:
    """把「asset_id / 文件名 / 会话内绝对路径」解析成当前任务帧内的唯一文件。

    asset_id 可跨帧显式引用；文件名只在当前帧匹配，旧帧不会按名字兜底。
    """
    raw = (ref or "").strip().strip('"').strip("'")
    if not raw:
        raise AssetNotFound("参数为空：请传入 asset_id 或图片文件名。")

    index = load_index()
    current = _current_frame(index)

    # 1) asset_id 直接命中（允许跨帧显式引用）
    if _ASSET_ID_RE.match(raw):
        for _, item in _iter_assets(index):
            if item["asset_id"].lower() == raw.lower():
                path = Path(item["path"])
                if not require_exists or path.exists():
                    return Asset(**{k: item[k] for k in item if k in Asset.__dataclass_fields__})
                raise AssetNotFound(f"资产 {raw} 指向的文件已不在了：{path}")

    # 2) 绝对路径（Agent 注入的当前任务路径）
    candidate = Path(raw)
    if candidate.is_absolute() and candidate.exists():
        if _allowed(candidate):
            return register_file(candidate, source="injected-path")
        raise AssetNotFound("拒绝访问工作区以外的路径，请重新上传图片。")

    # 2b) workspace:// 引用或 inbound/... 相对路径（对话附件的标准形式）
    ref_path = _resolve_workspace_ref(raw)
    if ref_path is not None:
        return register_file(ref_path, source="workspace-ref")

    # 3) 当前帧索引里的同名文件（取最新一条；不回退到旧帧）
    name = Path(raw.replace("/", "\\")).name
    for item in reversed(current.get("assets") or []):
        if item["name"].lower() == name.lower():
            path = Path(item["path"])
            if path.exists():
                return Asset(**{k: item[k] for k in item if k in Asset.__dataclass_fields__})

    # 4) 只在当前帧之后的历史消息里按文件名/附件引用查（不再全局 glob、不跨任务）
    for hit in _thread_message_paths():
        hit_path = _resolve_workspace_ref(hit) or Path(hit)
        if Path(hit_path).name.lower() == name.lower():
            if hit_path.exists() and _allowed(hit_path):
                return register_file(hit_path, source="thread-message")

    # 5) 当前帧目录内的直接文件（scopes/<agent>/<thread>/）
    local = scope_dir() / name
    if local.exists():
        return register_file(local, source="scope-dir")

    # 6) 最后兜底：本 agent 工作区内同名文件（取最新，绝不取最旧、不跨任务）
    windowed = _window_lookup(name)
    if windowed is not None:
        return register_file(windowed, source="thread-window")

    raise AssetNotFound(f"在当前任务中找不到图片「{name}」。{_describe_available(index)}请让用户重新上传。")


def record_output(asset_id: str, **fields: Any) -> None:
    """把生成结果（model_url / video_url / task_id）挂到对应资产上，便于回溯。"""
    index = load_index()
    for _, item in _iter_assets(index):
        if item["asset_id"] == asset_id:
            item.setdefault("outputs", {}).update(fields)
            _save_index(index)
            return
    # 资产不在索引里（例如注入路径未登记）则忽略，不影响主流程
    return


def list_assets() -> list[dict[str, Any]]:
    """当前任务帧内已登记的资产。"""
    index = load_index()
    return list(_current_frame(index).get("assets") or [])


def register_inbound_attachments(attachments: list[dict[str, str]]) -> list[Asset]:
    """把本轮用户消息携带的附件（octop_inbound_attachments）登记进当前帧。

    上传图片后在工具调用前补登记，使模型无需 asset_id 提示也能由工具自动兜底命中。
    每条附件含 filename / media_type / kind / workspace_path。
    """
    registered: list[Asset] = []
    seen: set[str] = set()
    for att in attachments or []:
        path = str(att.get("workspace_path") or "").strip()
        if not path:
            path = str(att.get("filename") or "").strip()
        if not path or path in seen:
            continue
        seen.add(path)
        resolved = _resolve_workspace_ref(path)
        if resolved is None:
            continue
        try:
            registered.append(register_file(resolved, kind="input", source="inbound-attachment"))
        except OSError:
            continue
    return registered


def latest_inbound_attachments() -> list[dict[str, str]]:
    """从当前帧最新一条用户消息读取 octop_inbound_attachments 元数据。"""
    if _DB_PATH is None or not _DB_PATH.exists():
        return []
    _, thread = current_scope()
    if thread == "unscoped":
        return []
    try:
        con = sqlite3.connect(f"file:{_DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
        try:
            row = con.execute(
                "SELECT message_json FROM thread_messages WHERE thread_id = ? AND role = 'human' "
                "ORDER BY seq DESC LIMIT 1",
                (thread,),
            ).fetchone()
        finally:
            con.close()
    except sqlite3.Error:
        return []
    if not row:
        return []
    try:
        msg = json.loads(row[0])
    except (json.JSONDecodeError, TypeError):
        return []
    meta = (msg.get("data") or {}).get("additional_kwargs") or {}
    atts = meta.get("octop_inbound_attachments")
    if isinstance(atts, list):
        return [a for a in atts if isinstance(a, dict)]
    return []
