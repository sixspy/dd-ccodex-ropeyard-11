"""ropeyard-11 · 争用失败测：满位入架令牌败方占用计数与入架正式关系均零增。

场景：竞用货位 RY11-RACE 容量 1、占用 0（恰好一个空位）。每轮用
Barrier 让两个卷盘的入架请求在同一刻并发打出（并发双请求），由数据库
原子容量裁决发放「入架令牌」：恰有一方 200 得令牌（occupied 0->1 且
写一条 reels.rack_bay 正式关系），败方必须 400 且 occupied 不抬高、
自身 rack_bay 仍为空、不留正式入架关系，并留 assign_bay_denied 审计。

旧实现「先 SELECT 校验再 UPDATE +1」非原子，并发交错时双方都过校验、
双双落正式关系且 occupied=2（超容脏增）——本文件在修复前必须红。
"""
from __future__ import annotations

import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

RACE_BAY = "RY11-RACE"
ROUNDS = 20
STORM_ATTACKERS = 4


@pytest.fixture()
def race_scene(tmp_path, monkeypatch):
    db_path = tmp_path / "ry_f11_race.db"
    monkeypatch.setenv("ROPEYARD_DB", str(db_path))

    from backend.db import bootstrap, connect
    import app as app_module
    from app import app

    conn = bootstrap(db_path)
    monkeypatch.setattr(app_module, "_conn", conn)

    conn.execute(
        "INSERT INTO rack_bays(bay_code,zone,capacity,occupied,note) VALUES(?,?,?,?,?)",
        (RACE_BAY, "争用区", 1, 0, "ropeyard-11 竞用货位：仅余一个空位"),
    )
    reel_ids: dict[str, int] = {}
    for i in range(ROUNDS * 2):
        code = f"RY11-R{i:02d}"
        cur = conn.execute(
            "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (code, 1, 800.0, 800.0, 14.0, "待检", "", "2026-12-02T00:00:00Z"),
        )
        reel_ids[code] = cur.lastrowid
    # 已满风暴用卷
    storm_ids: list[int] = []
    for i in range(STORM_ATTACKERS):
        code = f"RY11-STORM-{i}"
        cur = conn.execute(
            "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
            "VALUES(?,?,?,?,?,?,?,?)",
            (code, 1, 800.0, 800.0, 14.0, "待检", "", "2026-12-02T00:00:00Z"),
        )
        storm_ids.append(cur.lastrowid)
    conn.commit()

    with TestClient(app) as client:
        login = client.post("/api/login", json={"username": "foreman", "password": "rope-demo"})
        assert login.status_code == 200, login.text
        headers = {"X-Token": login.json()["token"]}
        yield SimpleNamespace(
            db_path=db_path,
            connect=connect,
            client=client,
            headers=headers,
            reel_ids=reel_ids,
            storm_ids=storm_ids,
        )
    conn.close()


def _bay(scene):
    c = scene.connect(scene.db_path)
    try:
        return c.execute(
            "SELECT bay_code,capacity,occupied FROM rack_bays WHERE bay_code=?", (RACE_BAY,)
        ).fetchone()
    finally:
        c.close()


def _assigned_codes(scene):
    c = scene.connect(scene.db_path)
    try:
        return [
            r[0]
            for r in c.execute(
                "SELECT reel_code FROM reels WHERE rack_bay=? ORDER BY id", (RACE_BAY,)
            ).fetchall()
        ]
    finally:
        c.close()


def test_concurrent_dual_requests_last_slot_token_loser_zero(race_scene):
    """每轮双请求抢最后一个空位：恰一胜一败；败方计数/关系双零增。"""
    s = race_scene
    violations: list[dict] = []
    total_200 = 0
    total_400 = 0

    for r in range(ROUNDS):
        code_a = f"RY11-R{2 * r:02d}"
        code_b = f"RY11-R{2 * r + 1:02d}"
        id_a, id_b = s.reel_ids[code_a], s.reel_ids[code_b]

        # 轮间重置：货位回到 occ=0/cap=1，清空全部竞用卷的旧归属，保证本轮独立
        c = s.connect(s.db_path)
        c.execute("UPDATE rack_bays SET occupied=0 WHERE bay_code=?", (RACE_BAY,))
        c.execute("UPDATE reels SET rack_bay='' WHERE reel_code LIKE 'RY11-R%'")
        c.commit()
        c.close()

        barrier = threading.Barrier(2)

        def fire(rid: int):
            barrier.wait(timeout=15)
            resp = s.client.post(
                f"/api/reels/{rid}/bay", headers=s.headers, json={"bay_code": RACE_BAY}
            )
            return rid, resp.status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(fire, [id_a, id_b]))

        bay = _bay(s)
        assigned = _assigned_codes(s)
        ok_ids = [rid for rid, sc in results if sc == 200]
        reject_ids = [rid for rid, sc in results if sc == 400]
        total_200 += len(ok_ids)
        total_400 += len(reject_ids)

        loser_codes = [
            code_a if rid == id_a else code_b for rid in reject_ids
        ]
        loser_dirty = []
        for lc in loser_codes:
            c = s.connect(s.db_path)
            row = c.execute("SELECT rack_bay FROM reels WHERE reel_code=?", (lc,)).fetchone()
            c.close()
            if row[0] != "":
                loser_dirty.append((lc, row[0]))

        if not (
            bay["occupied"] == 1
            and bay["capacity"] == 1
            and len(assigned) == 1
            and len(ok_ids) == 1
            and len(reject_ids) == 1
            and not loser_dirty
        ):
            violations.append(
                {
                    "round": r,
                    "status": results,
                    "bay": dict(bay),
                    "assigned": assigned,
                    "loser_dirty": loser_dirty,
                }
            )

    assert not violations, f"并发争用出现超容/败方脏增: {violations[:3]}"
    assert total_200 == ROUNDS
    assert total_400 == ROUNDS

    # 审计对账：每轮一笔成功入架 + 一笔满位/抢位败拒入
    c = s.connect(s.db_path)
    try:
        rows = c.execute(
            "SELECT action, COUNT(*) AS n FROM audit_log WHERE detail LIKE ? GROUP BY action",
            (f"%{RACE_BAY}%",),
        ).fetchall()
    finally:
        c.close()
    counts = {r["action"]: r["n"] for r in rows}
    assert counts.get("assign_bay") == ROUNDS, counts
    assert counts.get("assign_bay_denied") == ROUNDS, counts


def test_concurrent_storm_on_already_full_bay_all_losers_zero(race_scene):
    """货位开局即满（occ=cap=1，已有正式落座卷）：4 路并发攻击必须全败且零增。"""
    s = race_scene
    c = s.connect(s.db_path)
    c.execute("UPDATE rack_bays SET occupied=1 WHERE bay_code=?", (RACE_BAY,))
    c.execute(
        "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        ("RY11-SEAT-RACE", 1, 800.0, 800.0, 14.0, "已检合格", RACE_BAY, "2026-12-02T00:00:00Z"),
    )
    c.commit()
    c.close()

    barrier = threading.Barrier(STORM_ATTACKERS)

    def fire(rid: int):
        barrier.wait(timeout=15)
        resp = s.client.post(
            f"/api/reels/{rid}/bay", headers=s.headers, json={"bay_code": RACE_BAY}
        )
        return rid, resp.status_code, (resp.json().get("error") or resp.json().get("detail") or "")

    with ThreadPoolExecutor(max_workers=STORM_ATTACKERS) as pool:
        results = list(pool.map(fire, s.storm_ids))

    assert all(sc == 400 for _, sc, _ in results), results
    assert all("满" in msg for _, _, msg in results), results

    bay = _bay(s)
    assert bay["occupied"] == 1, dict(bay)
    assigned = _assigned_codes(s)
    assert assigned == ["RY11-SEAT-RACE"], assigned

    c = s.connect(s.db_path)
    try:
        denied = c.execute(
            "SELECT COUNT(*) AS n FROM audit_log WHERE action='assign_bay_denied' AND detail LIKE ?",
            (f"%{RACE_BAY}%",),
        ).fetchone()["n"]
    finally:
        c.close()
    assert denied == STORM_ATTACKERS, f"拒入审计数 {denied} != {STORM_ATTACKERS}"
