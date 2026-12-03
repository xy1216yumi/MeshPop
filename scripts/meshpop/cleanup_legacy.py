"""MeshPop 收尾清理：修正工作区漂移 + 删除 MeshPop 之前的会话记录与缓存产物。

用法（仓库 venv）：
  python scripts/meshpop/cleanup_legacy.py            # dry-run，只打印计划
  python scripts/meshpop/cleanup_legacy.py --apply    # 备份后执行

范围（已审计）：
- 保留：11-24 猫女、11-25 狐狸两条 MeshPop 时代会话；metrics 指标库不动。
- 删除：11-17 / 11-18 三条原始 Octop 探测会话（线程、消息、轨迹事件、用量、历史投影、
  记忆原始事件），以及它们在工作区缓存的 GLB / PNG / 预览图 / 临时脚本 / 会话日志。
- 配置：把 agent 的 workspace_dir 从旧 home（C:\\Users\\Administrator\\.octop\\...）
  指回当前 OCTOP_HOME 下的工作区；随后整目录清空旧 home 残留。
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DATA = REPO.parent / "MeshPop_data"
AGENT = "ZYVMVW"
MAIN_DB = DATA / "octop.db"
AGENT_DIR = DATA / "agents" / AGENT
MEMORY_DB = AGENT_DIR / ".octop" / "memory.sqlite"
OLD_HOME = Path.home() / ".octop" / "agents" / AGENT

LEGACY_THREADS = [
    "thr_01M7MBBKB1NE7E7KGV8R940W79",  # 11-17 沙发上的猫
    "thr_01M7MBRR5Q0Y8WSMC2GX99WKZ9",  # 11-18 图片生成 3D
    "thr_01M7P6XJC4RJV7SFJWVQ8W9A70",  # 11-18 戒指与钻石分割
]

# 旧会话工作区里要清掉的根级临时脚本（generated/、inbound/ 下整体审计为旧产物）
LEGACY_ROOT_SCRIPTS = ["split_final.py", "split_parts3.py"]
LEGACY_SESSION_LOGS = ["2026-11-17.jsonl", "2026-11-18.jsonl"]

APPLY = "--apply" in sys.argv


def _sql(con: sqlite3.Connection, sql: str, params: tuple = ()) -> int:
    cur = con.execute(sql, params)
    return cur.rowcount


def plan(title: str, lines: list[str]) -> None:
    print(f"\n## {title}")
    for x in lines:
        print("  -", x)


def backup_main_db() -> Path:
    """用 sqlite 在线备份 API 做一致性快照，避免直接复制 WAL/SHM 句柄。"""
    ts = time.strftime("%Y%m%d-%H%M%S")
    bdir = DATA / "backups"
    bdir.mkdir(parents=True, exist_ok=True)
    dst = bdir / f"octop.db-{ts}"
    src = sqlite3.connect(str(MAIN_DB))
    try:
        sink = sqlite3.connect(str(dst))
        try:
            src.backup(sink)
        finally:
            sink.close()
    finally:
        src.close()
    print(f"[backup] 主库已备份到 {dst}")
    return dst


def export_legacy_messages(con: sqlite3.Connection, dest: Path) -> None:
    dump = {}
    for t in LEGACY_THREADS:
        rows = con.execute(
            "SELECT role, seq, message_json FROM thread_messages WHERE thread_id=? ORDER BY seq",
            (t,),
        ).fetchall()
        dump[t] = [{"role": r[0], "seq": r[1], "message_json": json.loads(r[2] or "{}")} for r in rows]
    dest.write_text(json.dumps(dump, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[backup] 旧会话消息导出 {dest}")


def fix_workspace_dir(con: sqlite3.Connection) -> None:
    row = con.execute("SELECT config_json FROM agents WHERE agent_id=?", (AGENT,)).fetchone()
    cfg = json.loads(row[0] or "{}")
    old = cfg.get("workspace_dir")
    new = str(AGENT_DIR)
    if old == new:
        plan("配置 workspace_dir", [f"已是目标路径 {new}，无需修改"])
        return
    plan("配置 workspace_dir", [f"{old}  ->  {new}"])
    cfg["workspace_dir"] = new
    con.execute("UPDATE agents SET config_json=? WHERE agent_id=?", (json.dumps(cfg, ensure_ascii=False), AGENT))


def delete_thread_records(con: sqlite3.Connection) -> None:
    marks = ",".join("?" for _ in LEGACY_THREADS)
    tables = [
        ("threads", "thread_id"),
        ("thread_messages", "thread_id"),
        ("trajectory_events", "thread_id"),
        ("thread_history_projection", "thread_id"),
        ("usage_log", "thread_id"),
    ]
    lines: list[str] = []
    for table, col in tables:
        n = con.execute(f"SELECT COUNT(*) FROM {table} WHERE {col} IN ({marks})", LEGACY_THREADS).fetchone()[0]
        lines.append(f"{table}: 删除 {n} 行")
        if APPLY:
            con.execute(f"DELETE FROM {table} WHERE {col} IN ({marks})", LEGACY_THREADS)
    plan("主库旧会话记录", lines)


def delete_memory_raw() -> None:
    if not MEMORY_DB.exists():
        plan("记忆库原始事件", [f"记忆库不存在：{MEMORY_DB}"])
        return
    from octop_memory.storage.backends.fts_text import register_fts_functions

    con = sqlite3.connect(str(MEMORY_DB))
    register_fts_functions(con)
    prefix = f"agent_{AGENT.lower()}"
    raw = f"{prefix}_raw_events"
    marks = ",".join("?" for _ in LEGACY_THREADS)
    n = con.execute(f"SELECT COUNT(*) FROM {raw} WHERE thread_id IN ({marks})", LEGACY_THREADS).fetchone()[0]
    plan("记忆库原始事件", [f"{raw}: 删除 {n} 条旧会话原始事件"])
    if APPLY:
        con.execute(f"DELETE FROM {raw} WHERE thread_id IN ({marks})", LEGACY_THREADS)
        con.commit()
    con.close()


def collect_legacy_files() -> list[Path]:
    files: list[Path] = []
    for sub in ("generated", "inbound"):
        d = AGENT_DIR / sub
        if d.exists():
            files += [p for p in d.rglob("*") if p.is_file()]
    for name in LEGACY_ROOT_SCRIPTS:
        p = AGENT_DIR / name
        if p.exists():
            files.append(p)
    sess = AGENT_DIR / ".octop" / "sessions"
    for name in LEGACY_SESSION_LOGS:
        p = sess / name
        if p.exists():
            files.append(p)
    return files


def delete_legacy_files() -> None:
    files = collect_legacy_files()
    plan("工作区缓存产物（MeshPop_data）", [f"{len(files)} 个文件"])
    for p in files:
        rel = p.relative_to(AGENT_DIR)
        size = p.stat().st_size
        print(f"    {rel}  ({size} B)")
        if APPLY:
            p.unlink()


def purge_old_home() -> None:
    if not OLD_HOME.exists():
        plan("旧 home 残留目录", [f"不存在：{OLD_HOME}"])
        return
    total = sum(f.stat().st_size for f in OLD_HOME.rglob("*") if f.is_file())
    plan("旧 home 残留目录（整目录清空）", [f"{OLD_HOME}  合计 {total/1024:.0f} KB"])
    if APPLY:
        shutil.rmtree(OLD_HOME)
        print(f"    已删除 {OLD_HOME}")


def main() -> None:
    print(f"模式：{'APPLY（写库/删文件）' if APPLY else 'DRY-RUN（只预览）'}")
    print(f"主库：{MAIN_DB}\n工作区：{AGENT_DIR}\n旧 home：{OLD_HOME}")

    con = sqlite3.connect(str(MAIN_DB))
    con.row_factory = sqlite3.Row

    if APPLY:
        backup_main_db()
        bdir = DATA / "backups"
        ts = time.strftime("%Y%m%d-%H%M%S")
        export_legacy_messages(con, bdir / f"legacy-messages-{ts}.json")

    fix_workspace_dir(con)
    delete_thread_records(con)

    if APPLY:
        con.commit()
    con.close()

    delete_memory_raw()
    delete_legacy_files()
    purge_old_home()

    print("\n完成。" if APPLY else "\nDry-run 结束；加 --apply 执行。")


if __name__ == "__main__":
    main()
