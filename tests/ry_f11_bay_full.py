"""ropeyard-11 · 失败测甲：线架货位已满，卷盘仍被正式写入该货位并抬高占用。

裁定路线：甲写法——容量校验与正式入架落表（reels.rack_bay 入架关系）与
rack_bays.occupied 占用计数必须在同一数据库事务内完成；满位时原子抢占失败，
入架关系与占用计数同败，零脏增；拒入必须留审计痕，不得静默成功。

夹具「货位已满却正式入架」：RY11-FULL 容量 1 / 占用 1，且 RY11-SEATED
已是该货位的正式入架行——复现事故现场后再打满位攻击。
"""
from __future__ import annotations

import sys
from types import SimpleNamespace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BAY_FULL = "RY11-FULL"
SEATED_CODE = "RY11-SEATED"
INTRUDER_CODE = "RY11-INTRUDER"
ROOMY_BAY = "RY11-ROOMY"


def _error_payload(resp) -> str:
    data = resp.json()
    return str(data.get("error") or data.get("detail") or "")


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    db_path = tmp_path / "ry_f11_bay_full.db"
    monkeypatch.setenv("ROPEYARD_DB", str(db_path))

    from backend.db import bootstrap, connect
    import app as app_module
    from app import app

    conn = bootstrap(db_path)
    # 让 app 模块的全局连接与本夹具同一个库（登录/读接口走它）；
    # 入架写口在修复后使用独立短连接，经 ROPEYARD_DB 指向同一文件。
    monkeypatch.setattr(app_module, "_conn", conn)

    # 夹具一：货位已满却正式入架（cap=1 occ=1 + 一笔正式入架关系）
    conn.execute(
        "INSERT INTO rack_bays(bay_code,zone,capacity,occupied,note) VALUES(?,?,?,?,?)",
        (BAY_FULL, "ropeyard-11测试区", 1, 1, "ropeyard-11 满位夹具"),
    )
    conn.execute(
        "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (SEATED_CODE, 1, 1000.0, 1000.0, 16.0, "已检合格", BAY_FULL, "2026-12-02T00:00:00Z"),
    )
    # 夹具二：满位攻击卷盘（尚未入架）
    conn.execute(
        "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        (INTRUDER_CODE, 1, 900.0, 900.0, 16.0, "待检", "", "2026-12-02T00:00:00Z"),
    )
    # 夹具三：有余量货位，用于同屏字段对照
    conn.execute(
        "INSERT INTO rack_bays(bay_code,zone,capacity,occupied,note) VALUES(?,?,?,?,?)",
        (ROOMY_BAY, "ropeyard-11测试区", 4, 1, "有余量对照"),
    )
    conn.commit()

    ids = {
        code: conn.execute("SELECT id FROM reels WHERE reel_code=?", (code,)).fetchone()[0]
        for code in (SEATED_CODE, INTRUDER_CODE)
    }

    with TestClient(app) as client:
        login = client.post("/api/login", json={"username": "foreman", "password": "rope-demo"})
        assert login.status_code == 200, login.text
        headers = {"X-Token": login.json()["token"]}
        yield SimpleNamespace(
            db_path=db_path,
            conn=conn,
            connect=connect,
            client=client,
            headers=headers,
            ids=ids,
        )
    conn.close()


def _bay_row(scene, bay_code: str):
    c = scene.connect(scene.db_path)
    try:
        return c.execute(
            "SELECT bay_code,capacity,occupied FROM rack_bays WHERE bay_code=?", (bay_code,)
        ).fetchone()
    finally:
        c.close()


def _reel_bay(scene, reel_code: str) -> str:
    c = scene.connect(scene.db_path)
    try:
        return c.execute("SELECT rack_bay FROM reels WHERE reel_code=?", (reel_code,)).fetchone()[0]
    finally:
        c.close()


def test_fixture_reproduces_full_bay_formal_entry(scene):
    """先用夹具「货位已满却正式入架」复现事故现场：满计数与正式关系同在。"""
    bay = _bay_row(scene, BAY_FULL)
    assert bay["capacity"] == 1
    assert bay["occupied"] == 1  # 占用已满
    assert _reel_bay(scene, SEATED_CODE) == BAY_FULL  # 且存在正式入架行


def test_full_bay_attack_rejected_with_zero_dirty_increment(scene):
    """失败测甲核心：满位仍写入 formal 入架并加占用是事故；正确行为是 400 且双零增。"""
    resp = scene.client.post(
        f"/api/reels/{scene.ids[INTRUDER_CODE]}/bay",
        headers=scene.headers,
        json={"bay_code": BAY_FULL},
    )
    assert resp.status_code == 400, resp.text
    assert "满" in _error_payload(resp)

    bay = _bay_row(scene, BAY_FULL)
    assert bay["occupied"] == 1, "满位攻击后占用计数被抬高（脏增）"
    assert bay["occupied"] <= bay["capacity"]
    assert _reel_bay(scene, INTRUDER_CODE) == "", "攻击卷盘被写入正式入架关系"
    assert _reel_bay(scene, SEATED_CODE) == BAY_FULL, "既有正式入架关系被破坏"


def test_full_bay_attack_leaves_denial_audit_not_silent(scene):
    """满位入架不得静默成功：审计服务必须留下拒入记录（审计页可查）。"""
    resp = scene.client.post(
        f"/api/reels/{scene.ids[INTRUDER_CODE]}/bay",
        headers=scene.headers,
        json={"bay_code": BAY_FULL},
    )
    assert resp.status_code == 400

    c = scene.connect(scene.db_path)
    try:
        denied = c.execute(
            "SELECT COUNT(*) AS n FROM audit_log WHERE action='assign_bay_denied' "
            "AND detail LIKE ?",
            (f"%{BAY_FULL}%",),
        ).fetchone()["n"]
        success = c.execute(
            "SELECT COUNT(*) AS n FROM audit_log WHERE action='assign_bay' AND detail LIKE ?",
            (f"%{BAY_FULL}%",),
        ).fetchone()["n"]
    finally:
        c.close()
    assert denied >= 1, "满位拒入没有写审计，属于静默成功"
    assert success == 0, "被拒的满位入架不应留下成功入架审计"


def test_bays_api_same_screen_occupancy_capacity_full_flag(scene):
    """占用与容量同屏的数据契约：/api/bays 必须给出 occupied/capacity 与 full/room 真值。"""
    resp = scene.client.get("/api/bays", headers=scene.headers)
    assert resp.status_code == 200, resp.text
    items = {b["bay_code"]: b for b in resp.json()["items"]}

    full = items[BAY_FULL]
    assert full["occupied"] == 1 and full["capacity"] == 1
    assert full["full"] is True
    assert int(full["room"]) == 0

    roomy = items[ROOMY_BAY]
    assert roomy["occupied"] == 1 and roomy["capacity"] == 4
    assert roomy["full"] is False
    assert int(roomy["room"]) == 3


def test_assign_bay_service_raises_rule_error_on_full(scene):
    """服务端直调契约：卷盘仓服务对满位必须抛 RuleError（而非返回成功）。"""
    from backend.rules import RuleError
    from backend import reel_svc

    c = scene.connect(scene.db_path)
    try:
        with pytest.raises(RuleError, match="满"):
            reel_svc.assign_bay(c, scene.ids[INTRUDER_CODE], BAY_FULL, "foreman")
        c.rollback()
    finally:
        c.close()

    assert _bay_row(scene, BAY_FULL)["occupied"] == 1
    assert _reel_bay(scene, INTRUDER_CODE) == ""
