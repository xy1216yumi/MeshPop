"""MeshPop 会话作用域记忆（P3：写入收窄 + 召回过滤）。

Octop 内置的 ``memory_save`` 直接把内容写进 agent 级全局原子库，写入时不带来源会话，
召回时也不按会话隔离。本模块在插件层用同名工具覆盖内置实现，做两件事：

1. **写入白名单**：任务级信息（本次生成的图/模型/参数/评估结论/路径/任务 id）不进长期记忆；
   只有用户长期偏好、项目级稳定事实、可复用规则允许写入，并把来源 ``agent_id/thread_id/kind``
   打到 atom 的原始事件 payload 里。
2. **召回过滤**：``memory_search`` 返回结果后，按作用域过滤——
   ``session`` 级原子只在同一 thread 内可见；``agent`` / ``user`` 级跨会话可见；
   旧库中没有作用域标记的历史原子按 legacy 保留，不做破坏性迁移。

本模块不修改第三方包；独立构造 ``MemoryService`` 直连该 agent 的 memory.sqlite。
"""

from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


_AGENTS_ROOT: Path | None = None
_SERVICES: dict[str, Any] = {}
_LOCK = threading.RLock()
_scope: Any = None


# ---- 写入白名单 -------------------------------------------------------------

# 任务级信号：命中任意一条即拒绝写入长期记忆。
_REJECT_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"inbound/|workspace_path|/static/|/api/|\.glb|\.mp4|\.png|\.jpe?g|\.webp|\.bmp|\.tif|\.py\b|\.js\b|\.sh\b|\.ps1\b", re.I), "文件/资产路径"),
    (re.compile(r"[A-Za-z]:\\", re.I), "本机绝对路径"),
    (re.compile(r"https?://", re.I), "网络地址"),
    (re.compile(r"\b(thr_|evt_|mp_|[0-9a-f]{8}-[0-9a-f]{4})"), "任务/事件标识"),
    (re.compile(r"本次|刚刚|刚才|这次|当前这轮|上一轮|这张图|这个模型|本次生成|本次服务端"), "本轮任务指代"),
    (re.compile(r"评估|重试|置信度|评分|打分|retry|unverified|参数错误"), "本轮评估结论"),
    (re.compile(r"ss_steps|slat_steps|ss_guidance|slat_guidance|steps\s*=|guidance\s*="), "本次生成参数"),
    (re.compile(r"接口不可用|接口报错|服务端报|接口 500|本地用|本地脚本|自写脚本|分割脚本|脚本保留|临时脚本"), "一次性排障/本地脚本"),
]

_USER_PREF_RE = re.compile(r"偏好|总是|默认|习惯|不要|必须|喜欢|称呼|语言|时区|雷区|沟通偏好")


def init(agents_root: Path, scope_module: Any) -> None:
    """由插件 setup 调用一次。``scope_module`` 提供 ``current_scope()``。"""
    global _AGENTS_ROOT, _scope
    _AGENTS_ROOT = Path(agents_root)
    _scope = scope_module


def classify(content: str) -> dict[str, Any]:
    """判定一条内容是否允许写入长期记忆。

    返回 ``{"allow": bool, "kind": "user"|"agent"|None, "reasons": [...]}``。
    """
    reasons = [label for rx, label in _REJECT_PATTERNS if rx.search(content)]
    if reasons:
        return {"allow": False, "kind": None, "reasons": reasons}
    kind = "user" if _USER_PREF_RE.search(content) else "agent"
    return {"allow": True, "kind": kind, "reasons": []}


# ---- MemoryService 直连 -----------------------------------------------------

def _agent_workspace(agent_id: str) -> Path:
    assert _AGENTS_ROOT is not None, "memory_scope.init 尚未调用"
    return _AGENTS_ROOT / agent_id


def _db_path(agent_id: str) -> Path:
    """与 octop 侧 ``memory_db_path`` 一致：工作区 ``.octop/memory.sqlite``。"""
    return _agent_workspace(agent_id) / ".octop" / "memory.sqlite"


def _close(agent_id: str) -> None:
    """测试/重建时释放直连库句柄。"""
    with _LOCK:
        service = _SERVICES.pop(agent_id, None)
        if service is not None:
            memory = getattr(service, "_memory", None)
            backend = getattr(memory, "backend", None)
            close_fn = getattr(backend, "close", None)
            if callable(close_fn):
                close_fn()


def _service(agent_id: str) -> Any:
    with _LOCK:
        cached = _SERVICES.get(agent_id)
        if cached is not None:
            return cached
        from octop_memory import Memory, MemoryService  # noqa: PLC0415

        db = _db_path(agent_id)
        memory = Memory(
            namespace=f"agent_{agent_id}",
            backend="sqlite",
            backend_config={"db_path": str(db)},
        )
        service = MemoryService(memory, host="meshpop")
        _SERVICES[agent_id] = service
        return service


# ---- 召回侧作用域查询（只读） ----------------------------------------------

def _table_prefix(agent_id: str) -> str:
    return f"agent_{agent_id}".lower()


def _lookup_hit(hit: dict[str, Any], agent_id: str) -> tuple[str, str | None]:
    """返回 (kind, thread_id)。kind ∈ session/agent/user/legacy。"""
    db = _db_path(agent_id)
    layer = str(hit.get("layer") or "")
    path = str(hit.get("path") or "")
    if not db.exists():
        return "legacy", None

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        ns = _table_prefix(agent_id)
        if layer == "atom":
            m = re.search(r"atom/([0-9a-f-]+)", path)
            if not m:
                return "legacy", None
            row = con.execute(
                f"select raw_event_ids from {ns}_atoms where id = ?", (m.group(1),)
            ).fetchone()
            if row is None:
                return "legacy", None
            event_ids = json.loads(row["raw_event_ids"] or "[]")
            for eid in event_ids:
                ev = con.execute(
                    f"select thread_id, payload from {ns}_raw_events where id = ?", (eid,)
                ).fetchone()
                if ev is None:
                    continue
                payload = json.loads(ev["payload"] or "{}")
                scope = (payload.get("metadata") or {}).get("scope") or {}
                kind = scope.get("kind") or "legacy"
                return kind, ev["thread_id"]
            return "legacy", None

        if layer == "raw":
            m = re.search(r"raw/[^/]+/(evt_[A-Za-z0-9]+)", path)
            if not m:
                return "session", None
            ev = con.execute(
                f"select thread_id from {ns}_raw_events where id = ?", (m.group(1),)
            ).fetchone()
            return "session", ev["thread_id"] if ev else None

        # entity page / wiki 等：按 agent 级处理。
        return "agent", None
    finally:
        con.close()


def _is_visible(hit: dict[str, Any], agent_id: str, thread_id: str) -> bool:
    kind, hit_thread = _lookup_hit(hit, agent_id)
    if kind in ("agent", "user", "legacy"):
        return True
    if kind == "session":
        return hit_thread is not None and hit_thread == thread_id
    return True


# ---- 对外工具函数（同名覆盖内置 memory_save / memory_search） ----------------

def memory_save(content: str, topic: str | None = None) -> str:
    """保存一条长期记忆。

    只接受用户长期偏好、项目级稳定事实和可复用规则；本轮任务的图、模型、参数、
    评估结论和路径不会写入长期记忆。每条允许写入的记忆都会记录来源会话。

    Args:
        content: 要记住的事实，一条一句话，去掉具体任务细节。
        topic: 可选分类主题。
    """
    content = (content or "").strip()
    if not content:
        return "memory_save failed: content is empty"

    agent_id, thread_id = _scope.current_scope()
    verdict = classify(content)
    if not verdict["allow"]:
        return (
            "该内容属于本轮任务级信息（" + "、".join(verdict["reasons"]) + "），"
            "未写入长期记忆；会话产物已登记在本会话工作区。"
            "如果它是长期偏好或稳定事实，请去掉本次任务的具体细节后再保存。"
        )

    if not agent_id or agent_id == "unknown-agent":
        return "memory_save failed: 缺少 agent 上下文，无法确定记忆归属。"

    try:
        service = _service(agent_id)
        service.save(
            content,
            topic=topic,
            metadata={
                "scope": {
                    "agent_id": agent_id,
                    "thread_id": thread_id,
                    "kind": verdict["kind"],
                    "saved_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                }
            },
        )
    except Exception as exc:  # 工具边界软失败，不把堆栈抛给对话
        return f"memory_save failed: {exc.__class__.__name__}"
    return f"Memory saved to octop-memory (scope={verdict['kind']})."


def memory_search(query: str, max_results: int = 5) -> str:
    """检索长期记忆，只返回当前会话可见的内容。

    本会话的任务级记忆仅在本 thread 内可见；跨会话只召回用户偏好与项目级稳定事实。

    Args:
        query: 自然语言检索词。
        max_results: 返回条数上限（默认 5，最多约 20）。
    """
    agent_id, thread_id = _scope.current_scope()
    if not agent_id or agent_id == "unknown-agent":
        return "memory_search failed: 缺少 agent 上下文。"

    try:
        service = _service(agent_id)
        result = service.search(query, max_results=max_results)
    except Exception as exc:
        return f"memory_search failed: {exc.__class__.__name__}"

    hits = result.get("hits", []) if isinstance(result, dict) else []
    kept = [h for h in hits if _is_visible(h, agent_id, thread_id)]
    if not kept:
        empty_reason = result.get("empty_reason") if isinstance(result, dict) else None
        return f"No matching memory entries in this session scope. ({empty_reason or 'empty'})"

    lines: list[str] = []
    for h in kept:
        path = h.get("path", "?")
        layer = h.get("layer") or "?"
        snippet = (h.get("snippet") or "").strip().replace("\n", " ")
        if len(snippet) > 200:
            snippet = snippet[:200] + "..."
        lines.append(f"- [{layer}] {path}\n  {snippet}")
    return "Memory hits:\n" + "\n".join(lines)
