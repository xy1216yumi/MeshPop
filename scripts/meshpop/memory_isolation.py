"""记忆隔离配套治理脚本（#18）。

背景：内置中间件会把每轮对话捕获为 L0 原始事件，并在会话结束时自动
提取（extract）提升为长期 atom。这条链路不经过插件白名单，任务级细节
（接口报错、本地分割脚本、产物路径/参数）可能被沉淀成长期记忆。

本脚本做两件事：

1. 关闭目标 agent 的自动提取/提升（``memory.extract_on_session_end=False``）。
   原始事件仍按会话留存用于当轮召回；跨会话长期记忆只来自通过白名单的
   显式 ``memory_save``。
2. 扫描现有未撤销的 atom，凡断言命中任务级白名单拒绝模式的，按规则软撤销
   （``deprecated_at`` 置位，不删除行）。

用法：
    python memory_isolation.py                 # 先 dry-run，只看将改什么
    python memory_isolation.py --apply         # 写库并撤销命中 atom
    python memory_isolation.py --agent ZYVMVW --apply
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sqlite3
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
PLUGIN = REPO / "plugins" / "generate-3d"
DATA = Path(os.environ.get("OCTOP_HOME", REPO.parent / "MeshPop_data"))
DB = DATA / "octop.db"
AGENTS_ROOT = DATA / "agents"


def _load_memory_scope():
    spec = importlib.util.spec_from_file_location("memory_scope", PLUGIN / "memory_scope.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["memory_scope"] = mod
    spec.loader.exec_module(mod)
    mod.init(AGENTS_ROOT, _StubScope())
    return mod


class _StubScope:
    """脚本直连场景：不依赖 langgraph 上下文，仅满足 memory_scope 初始化签名。"""

    def current_scope(self) -> tuple[str, str]:
        return "admin", "script"


def _config_memory(db: Path, agent_id: str, *, apply: bool) -> dict:
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True) if not apply else sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    row = con.execute("SELECT config_json FROM agents WHERE agent_id=?", (agent_id,)).fetchone()
    if row is None:
        raise SystemExit(f"agent {agent_id} 不存在")
    cfg = json.loads(row["config_json"] or "{}")
    mem = cfg.get("memory") if isinstance(cfg.get("memory"), dict) else {}
    before = dict(mem)
    mem["extract_on_session_end"] = False
    cfg["memory"] = mem
    print(f"[config] agent={agent_id}")
    print(f"  旧 memory 段: {json.dumps(before, ensure_ascii=False)}")
    print(f"  新 memory 段: {json.dumps(mem, ensure_ascii=False)}")
    if apply:
        con.execute("UPDATE agents SET config_json=? WHERE agent_id=?",
                    (json.dumps(cfg, ensure_ascii=False), agent_id))
        con.commit()
    con.close()
    return cfg


def _deprecate_task_atoms(memory_scope, agent_id: str, *, apply: bool) -> list[dict]:
    service = memory_scope._service(agent_id)
    memory = getattr(service, "_memory", None)
    if memory is None:
        raise SystemExit("无法打开 Memory 后端")

    prefix = f"agent_{agent_id}".lower()
    atom_tbl = f"{prefix}_atoms"
    con = sqlite3.connect(f"file:{memory_scope._db_path(agent_id)}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    rows = con.execute(
        f"SELECT id, assertion, deprecated_at FROM {atom_tbl} WHERE deprecated_at IS NULL"
    ).fetchall()
    con.close()

    hits: list[dict] = []
    for r in rows:
        verdict = memory_scope.classify(r["assertion"] or "")
        if verdict["allow"]:
            continue
        hits.append({"atom_id": r["id"], "assertion": (r["assertion"] or "")[:100],
                     "reasons": verdict["reasons"]})
        if apply:
            ok = memory.deprecate_atom(
                r["id"], actor="auto",
                note="任务级信息，按记忆隔离白名单撤销（memory_isolation.py）",
            )
            print(f"  撤销 {r['id']}  ok={ok}  reasons={verdict['reasons']}")
    return hits


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", default="ZYVMVW")
    ap.add_argument("--apply", action="store_true", help="真正写库；缺省为 dry-run")
    args = ap.parse_args()

    print(f"DB: {DB}  apply={args.apply}\n")
    memory_scope = _load_memory_scope()
    _config_memory(DB, args.agent, apply=args.apply)
    print()
    hits = _deprecate_task_atoms(memory_scope, args.agent, apply=args.apply)
    print(f"\n命中任务级 atom {len(hits)} 条:")
    for h in hits:
        print(f"  - {h['atom_id']} [{','.join(h['reasons'])}] {h['assertion']}")
    if not args.apply:
        print("\n(dry-run：未写库。加 --apply 执行)")


if __name__ == "__main__":
    main()
