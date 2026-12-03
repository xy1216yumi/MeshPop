"""P3 记忆隔离回归：白名单分类 + 作用域可见性过滤。

运行：仓库 venv 下 `python scripts/meshpop/test_memory_scope.py`

覆盖：
1. 任务级信息（路径/外链/任务标识/评估结论/生成参数/一次性排障脚本）被拒写；
2. 用户偏好、项目事实放行并打 user/agent 标记；
3. session 级原始事件仅同 thread 可见，跨 thread 被过滤；
4. user/agent 级记忆跨会话可见（设计如此）。
写入与检索在临时目录的独立记忆库上进行，跑完即删，不触碰真实数据。
"""
from __future__ import annotations

import importlib.util
import json
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "plugins" / "generate-3d"


def _load_memory_scope():
    spec = importlib.util.spec_from_file_location("memory_scope", PLUGIN / "memory_scope.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["memory_scope"] = mod
    spec.loader.exec_module(mod)
    return mod


ms = _load_memory_scope()

failures: list[str] = []


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS" if cond else "FAIL"), name + (f"  | {detail}" if detail else ""))
    if not cond:
        failures.append(name)


# ---- 1. 白名单分类（纯函数） ----------------------------------------------

reject_cases = [
    ("wooden_chair.glb 已保存到 output/ 目录", "文件/资产路径"),
    ("模型地址 http://example.com:10049/static/xxx.glb", "网络地址"),
    ("thr_01M88569T9JJMMC0GDGNNHJZCS 本轮生成的模型", "任务/事件标识"),
    ("第1次评估置信度62%，建议重试，ss_steps=25", "本轮评估结论"),
    ("slat_guidance=6.0，slat_steps=29", "本次生成参数"),
    ("平台自带的 /api/segment 接口不可用，本地用 OpenCV 分割，脚本 split_final.py", "一次性排障/本地脚本"),
]
for text, reason in reject_cases:
    v = ms.classify(text)
    check(f"拒写：{reason}", v["allow"] is False and reason in v["reasons"], text[:32])

allow_cases = [
    ("用户偏好用中文沟通，回复风格简洁直接，喜欢 Q 版可爱风格", "user"),
    ("项目代号 MeshPop，基于开源 Octop 二次开发，模型权重不回传本地", "agent"),
]
for text, kind in allow_cases:
    v = ms.classify(text)
    check(f"放行：{kind}", v["allow"] is True and v["kind"] == kind, text[:32])

# ---- 2. 临时库上的写入 / 打标 / 可见性 ------------------------------------

TMP = Path(tempfile.mkdtemp(prefix="meshpop_mem_test_"))
AGENT = "TESTAG"
T1, T2 = "thr-test-t1", "thr-test-t2"


class StubScope:
    def __init__(self) -> None:
        self.thread_id = T1

    def current_scope(self) -> tuple[str, str]:
        return AGENT, self.thread_id


stub = StubScope()
ms.init(TMP / "agents", stub)

try:
    stub.thread_id = T1
    pref = "用户偏好用中文沟通，回复简洁直接"
    fact = "项目使用 TRELLIS 流水线生成 3D 模型"
    task = "model.glb 已通过 output/ 发送，地址 http://x/static/a.glb，评估置信度 62%"

    r_pref = ms.memory_save(pref, topic="用户偏好")
    r_fact = ms.memory_save(fact, topic="项目事实")
    r_task = ms.memory_save(task)
    check("偏好放行落库", "Memory saved" in r_pref)
    check("项目事实放行落库", "Memory saved" in r_fact)
    check("任务级信息拒写", "未写入长期记忆" in r_task)

    db = TMP / "agents" / AGENT / ".octop" / "memory.sqlite"
    check("临时记忆库已创建", db.exists())

    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    raw_tbl = f"agent_{AGENT.lower()}_raw_events"
    rows = con.execute(f"SELECT content, payload FROM {raw_tbl}").fetchall()
    con.close()

    pref_row = next((r for r in rows if "中文沟通" in (r["content"] or "")), None)
    fact_row = next((r for r in rows if "TRELLIS" in (r["content"] or "")), None)
    task_row = next((r for r in rows if "model.glb" in (r["content"] or "")), None)
    check("偏好原子落库", pref_row is not None)
    check("事实原子落库", fact_row is not None)
    check("任务级信息未落库", task_row is None)

    if pref_row:
        scope = json.loads(pref_row["payload"] or "{}").get("metadata", {}).get("scope", {})
        check("偏好标记 user + T1", scope.get("kind") == "user" and scope.get("thread_id") == T1)
    if fact_row:
        scope = json.loads(fact_row["payload"] or "{}").get("metadata", {}).get("scope", {})
        check("事实标记 agent + T1", scope.get("kind") == "agent" and scope.get("thread_id") == T1)

    # user/agent 级跨会话可见（设计如此）
    stub.thread_id = T2
    check("偏好跨 thread 可见", "中文沟通" in ms.memory_search("沟通语言风格"))
    check("事实跨 thread 可见", "TRELLIS" in ms.memory_search("3D 生成流水线"))

    # session 级原始事件：同 thread 可见，跨 thread 过滤
    service = ms._service(AGENT)
    service.capture_turn(user="T1 会话临时调试细节 splitter 参数", assistant="已记录本轮结论",
                        session_id=T1, thread_id=T1)
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    ev = con.execute(
        f"SELECT id FROM {raw_tbl} WHERE content LIKE '%splitter%' ORDER BY rowid DESC LIMIT 1"
    ).fetchone()
    con.close()
    check("T1 原始事件已捕获", ev is not None)

    if ev is not None:
        raw_hit = {"layer": "raw", "path": f"raw/2026-11-25/{ev['id']}", "snippet": "splitter"}
        stub.thread_id = T2
        check("session 事件跨 thread 不可见", not ms._is_visible(raw_hit, AGENT, T2))
        stub.thread_id = T1
        check("session 事件同 thread 可见", ms._is_visible(raw_hit, AGENT, T1))
finally:
    shutil.rmtree(TMP, ignore_errors=True)

print()
if failures:
    print(f"{len(failures)} 项失败：{failures}")
    sys.exit(1)
print("记忆隔离回归全部通过")
