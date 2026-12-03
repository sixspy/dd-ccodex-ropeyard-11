"""ropeyard-11 · 失败测乙（假绿分册）：卷盘仓页把满位映成「可入架」假绿。

盯点：前端卷盘仓页必须以同一套 occupied/capacity 真值渲染货位——
满位显式标「满位禁入」、入架下拉禁用满位、容量条变红，而不是只改一个色块
或让满位仍可选中提交。总览页同样要有占用/容量同屏的线架货位面板。

本文件同时钉住 API 真值与静态页面契约（无浏览器环境下以服务端实际下发的
JS/CSS 资源 + /api 数据校验，页面经 FastAPI StaticFiles 真实挂载）。
"""
from __future__ import annotations

import re
import sys
from types import SimpleNamespace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BAY_FULL = "RY11-MIRAGE-FULL"
BAY_ROOM = "RY11-MIRAGE-ROOM"


@pytest.fixture()
def scene(tmp_path, monkeypatch):
    db_path = tmp_path / "ry_f11_mirage.db"
    monkeypatch.setenv("ROPEYARD_DB", str(db_path))

    from backend.db import bootstrap
    import app as app_module
    from app import app

    conn = bootstrap(db_path)
    monkeypatch.setattr(app_module, "_conn", conn)

    # 一个满位（cap1 occ1，且有正式入架卷），一个余量位（cap5 occ2）
    conn.execute(
        "INSERT INTO rack_bays(bay_code,zone,capacity,occupied,note) VALUES(?,?,?,?,?)",
        (BAY_FULL, "mirage区", 1, 1, "假绿钉点：满位"),
    )
    conn.execute(
        "INSERT INTO rack_bays(bay_code,zone,capacity,occupied,note) VALUES(?,?,?,?,?)",
        (BAY_ROOM, "mirage区", 5, 2, "假绿对照：有余量"),
    )
    conn.execute(
        "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        ("RY11-MIRAGE-SEAT", 1, 800.0, 800.0, 14.0, "已检合格", BAY_FULL, "2026-12-02T00:00:00Z"),
    )
    conn.execute(
        "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
        "VALUES(?,?,?,?,?,?,?,?)",
        ("RY11-MIRAGE-TRY", 1, 800.0, 800.0, 14.0, "待检", "", "2026-12-02T00:00:00Z"),
    )
    conn.commit()
    try_id = conn.execute(
        "SELECT id FROM reels WHERE reel_code='RY11-MIRAGE-TRY'"
    ).fetchone()[0]

    with TestClient(app) as client:
        login = client.post("/api/login", json={"username": "foreman", "password": "rope-demo"})
        assert login.status_code == 200, login.text
        headers = {"X-Token": login.json()["token"]}
        yield SimpleNamespace(client=client, headers=headers, try_id=try_id)
    conn.close()


def test_reel_bay_page_asset_exists(scene):
    """卷盘仓页资源由服务真实下发（先开卷盘仓页）。"""
    r = scene.client.get("/assets/js/views/reel_bay.js")
    assert r.status_code == 200
    assert "ViewReelBay" in r.text


def test_reel_bay_page_does_not_paint_full_bay_as_enterable_fake_green(scene):
    """满位必须在页面上被识别为满：有「满」字样、按 full 真值禁用入架选项、
    有 bay-full 满位样式钩子；不得把满位渲染成可提交的绿色可入架项。"""
    js = scene.client.get("/assets/js/views/reel_bay.js").text

    # 1) 同屏占用/容量数字仍在
    assert "occupied" in js and "capacity" in js
    # 2) 满位语义文案（旧页面完全没有「满」字）
    assert "满" in js, "卷盘仓页缺少满位标识文案"
    # 3) 下拉/选项按 full 真值禁用满位，而不是所有货位都可选
    assert re.search(r":disabled=\"[^\"]*full", js) or "disabled" in js, (
        "入架货位下拉未对满位做禁用"
    )
    assert "full" in js, "页面未使用 /api/bays 的 full 真值字段"
    # 4) 满位卡片有独立的满位样式钩子（颜色由 full 派生，而非硬编码色块）
    assert "bay-full" in js, "卷盘仓页缺少 bay-full 满位状态绑定"
    # 5) 前端提交前也要拦一道满位（服务端仍是最终裁决）
    assert re.search(r"full\s*\)?[^\n;]*throw|已满[^\n;]*return|fullBay|isBayFull", js) or (
        "已满" in js and "return" in js
    ), "入架动作缺少前端满位预检"


def test_reel_bay_stylesheet_defines_full_state(scene):
    """样式表必须有由满位状态驱动的样式（红/警示），且与正常可入架绿色区分。"""
    css = scene.client.get("/assets/css/app.css").text
    assert ".bay-full" in css, "app.css 缺少 .bay-full 满位样式"
    assert ".bay-card" in css or ".bay-board" in css, "缺少货位容量板容器样式"


def test_bays_api_feeds_page_honest_full_truth(scene):
    """页面假绿的根因之一是数据口不给满位真值：/api/bays 必须给 full/room。"""
    r = scene.client.get("/api/bays", headers=scene.headers)
    assert r.status_code == 200
    by_code = {b["bay_code"]: b for b in r.json()["items"]}
    assert by_code[BAY_FULL]["full"] is True
    assert by_code[BAY_FULL]["room"] == 0
    assert by_code[BAY_ROOM]["full"] is False
    assert by_code[BAY_ROOM]["room"] == 3


def test_overview_page_and_dashboard_carry_bay_occupancy_capacity(scene):
    """再核总览页：dashboard 数据与 dashboard.js 都要有线架货位占用/容量同屏面板。"""
    r = scene.client.get("/api/dashboard", headers=scene.headers)
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert "bays" in data and isinstance(data["bays"], list), "总览数据缺少 bays 货位板"
    bay = next(b for b in data["bays"] if b["bay_code"] == BAY_FULL)
    assert bay["occupied"] == 1 and bay["capacity"] == 1 and bay["full"] is True
    summary = data.get("bay_summary") or {}
    assert int(summary["capacity"]) >= 6 and int(summary["occupied"]) >= 3
    assert "full_count" in summary

    js = scene.client.get("/assets/js/views/dashboard.js").text
    assert "线架货位" in js or "货位" in js
    assert "occupied" in js and "capacity" in js
    assert "bay-full" in js and "full" in js


def test_page_attack_on_mirage_full_bay_still_refused_by_server(scene):
    """即使页面被绕过，满位入架写口仍必须 400，且不得静默成功（前端假绿不能放行后端）。"""
    r = scene.client.post(
        f"/api/reels/{scene.try_id}/bay",
        headers=scene.headers,
        json={"bay_code": BAY_FULL},
    )
    assert r.status_code == 400
    msg = r.json().get("error") or r.json().get("detail") or ""
    assert "满" in msg
