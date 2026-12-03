"""线架货位。

ropeyard-11（路线甲）：满位禁卷盘入架。容量校验与占用计数落表收敛为
一条原子条件抢占语句 ``UPDATE rack_bays SET occupied=occupied+1
WHERE bay_code=? AND occupied<capacity``——校验即谓词、计数即落表，
由 SQLite 写锁串行裁决，并发双请求只有一方 rowcount=1 得令牌；
败方 rowcount=0 抛 RuleError，调用方整笔回滚，入架关系与占用计数同败，
零脏增。严禁只改前端色块而不动这个落口。
"""
from __future__ import annotations

import sqlite3
from typing import Any

from backend.db import row_dict, rows_dict
from backend.rules import RuleError


def decorate_bay(bay: dict[str, Any] | None) -> dict[str, Any] | None:
    """给货位行补同屏真值：剩余容量 room、是否满位 full、状态文案。

    颜色/禁用/标签全部派生自这组字段，前端不得另算一套可能错位的口径。
    """
    if bay is None:
        return None
    cap = int(bay["capacity"])
    occ = int(bay["occupied"])
    room = max(0, cap - occ)
    full = occ >= cap
    out = dict(bay)
    out["room"] = room
    out["full"] = bool(full)
    out["state_text"] = "满位禁入" if full else f"可入架·余{room}"
    return out


def list_bays(conn: sqlite3.Connection) -> list[dict]:
    rows = rows_dict(
        conn.execute("SELECT * FROM rack_bays ORDER BY bay_code").fetchall()
    )
    return [decorate_bay(r) for r in rows]  # type: ignore[misc]


def get_bay_by_code(conn: sqlite3.Connection, bay_code: str) -> dict | None:
    return row_dict(
        conn.execute("SELECT * FROM rack_bays WHERE bay_code=?", (bay_code,)).fetchone()
    )


def claim_slot(conn: sqlite3.Connection, bay_code: str) -> dict:
    """原子抢占一个货位名额（甲路线的入架令牌）。

    必须在调用方开启的同一数据库事务内、与正式入架关系写入一起提交；
    满位或货位不存在时抛 RuleError，且不产生任何计数增量。
    返回抢占后的货位原始行。
    """
    cur = conn.execute(
        "UPDATE rack_bays SET occupied = occupied + 1 "
        "WHERE bay_code = ? AND occupied < capacity",
        (bay_code,),
    )
    if cur.rowcount != 1:
        bay = get_bay_by_code(conn, bay_code)
        if not bay:
            raise RuleError(f"线架货位 {bay_code} 不存在")
        raise RuleError(
            f"线架货位 {bay_code} 已满（占用 {int(bay['occupied'])}/容量 "
            f"{int(bay['capacity'])}），禁止卷盘入架"
        )
    bay = get_bay_by_code(conn, bay_code)
    assert bay is not None
    return bay


def release_slot(conn: sqlite3.Connection, bay_code: str) -> None:
    """原子释放一个名额，计数不下穿 0（发运清空/跨位移动腾位用）。"""
    conn.execute(
        "UPDATE rack_bays SET occupied = occupied - 1 "
        "WHERE bay_code = ? AND occupied > 0",
        (bay_code,),
    )


def occupy_one(conn: sqlite3.Connection, bay_code: str) -> dict:
    """兼容旧调用：占一个名额（等价原子 claim_slot）。"""
    return claim_slot(conn, bay_code)


def release_one(conn: sqlite3.Connection, bay_code: str) -> dict | None:
    """兼容旧调用：释放一个名额并返回刷新后的货位行。"""
    bay = get_bay_by_code(conn, bay_code)
    if not bay:
        return None
    release_slot(conn, bay_code)
    return get_bay_by_code(conn, bay_code)


def create_bay(
    conn: sqlite3.Connection,
    bay_code: str,
    zone: str,
    capacity: int,
    note: str = "",
) -> dict:
    if capacity <= 0:
        raise RuleError("容量无效")
    try:
        conn.execute(
            "INSERT INTO rack_bays(bay_code,zone,capacity,occupied,note) VALUES(?,?,?,?,?)",
            (bay_code.strip(), zone.strip(), int(capacity), 0, note or ""),
        )
    except sqlite3.IntegrityError as e:
        raise RuleError("货位号已存在") from e
    return get_bay_by_code(conn, bay_code)  # type: ignore[return-value]


def zone_summary(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT zone, COUNT(*) AS bays, SUM(capacity) AS cap, SUM(occupied) AS occ "
        "FROM rack_bays GROUP BY zone ORDER BY zone"
    ).fetchall()
    return rows_dict(rows)


def board_summary(conn: sqlite3.Connection) -> dict[str, Any]:
    """总览/卷盘仓同屏对账：容量、占用、余量、满位数（口径只认 rack_bays 落表）。"""
    rows = list_bays(conn)
    capacity = sum(int(b["capacity"]) for b in rows)
    occupied = sum(int(b["occupied"]) for b in rows)
    return {
        "bays": rows,
        "capacity": capacity,
        "occupied": occupied,
        "room": max(0, capacity - occupied),
        "full_count": sum(1 for b in rows if bool(b["full"])),
        "bay_count": len(rows),
    }
