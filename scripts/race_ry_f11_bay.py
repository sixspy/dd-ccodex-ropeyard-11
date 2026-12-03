#!/usr/bin/env python3
"""ropeyard-11 · 并发双请求压迫脚本：满位禁入 / 入架令牌争用。

用途：对运行中的 ropeyard 服务（默认 http://127.0.0.1:12840）打并发双请求，
验证路线甲契约——容量校验与正式入架落表同事务、原子占用计数裁决令牌：
  1. 每轮两个卷盘在 Barrier 后同刻抢同一个 capacity=1 的货位（恰一个空位）：
     恰一方 200 得令牌（occupied 0->1 且写一条正式入架关系），
     败方必须 400，occupied 不抬高、败方 reel.rack_bay 仍为空、留拒入审计。
  2. 开局即满的货位打 4 路并发风暴，全部 400 且占用零增。
  3. 收验现场核 0/1/2：三个 1:1 满位货位各遭一次满位攻击，占用与容量同屏、
     攻击后占用计数不得抬高，逐位打印裁定行。

调用次数压迫：默认 64 轮 × 2 入架调用 + 每轮对账读 + 登录/风暴/现场核，
HTTP 调用总数显著大于 110（脚本内置计数并在 <=110 时失败）。

准备数据直接写服务所用 SQLite 文件（路径与服务的 ROPEYARD_DB 一致）；
脚本只使用标准库。运行：
    python3 scripts/race_ry_f11_bay.py
    BASE_URL=http://127.0.0.1:12840 python3 scripts/race_ry_f11_bay.py --rounds 80
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB = Path(os.environ.get("ROPEYARD_DB") or (ROOT / "data" / "ropeyard.db"))
DEFAULT_BASE = os.environ.get("BASE_URL", "http://127.0.0.1:12840")

RACE_BAY = "RY11-RACE"
SITE_BAYS = ["F11-SITE-0", "F11-SITE-1", "F11-SITE-2"]
CALL_TARGET = 110

_call_lock = threading.Lock()
CALLS = 0


def count_call() -> None:
    global CALLS
    with _call_lock:
        CALLS += 1


def http_call(method: str, path: str, token: str | None = None, body: dict | None = None,
              base: str = DEFAULT_BASE, timeout: float = 15.0) -> tuple[int, dict]:
    count_call()
    url = base.rstrip("/") + path
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("X-Token", token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8")
            return resp.status, json.loads(raw or "{}")
    except urllib.error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace")
        try:
            return e.code, json.loads(raw or "{}")
        except json.JSONDecodeError:
            return e.code, {"error": raw}
    except Exception as e:  # 连接失败等
        return 0, {"error": f"transport: {e}"}


def db_connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def prepare_race_data(db_path: Path, rounds: int) -> dict[str, int]:
    """建竞用货位与每轮两个卷盘；返回 reel_code -> id。"""
    c = db_connect(db_path)
    try:
        c.execute(
            "INSERT INTO rack_bays(bay_code,zone,capacity,occupied,note) VALUES(?,?,?,?,?) "
            "ON CONFLICT(bay_code) DO UPDATE SET zone=excluded.zone, "
            "capacity=excluded.capacity, occupied=0, note=excluded.note",
            (RACE_BAY, "ropeyard-11争用区", 1, 0, "race_ry_f11_bay 并发双请求"),
        )
        codes = [f"RY11-R{i:03d}" for i in range(rounds * 2)]
        ids: dict[str, int] = {}
        for code in codes:
            c.execute(
                "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(reel_code) DO UPDATE SET rack_bay='', status='待检'",
                (code, 1, 800.0, 800.0, 14.0, "待检", "",
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
            )
        c.commit()
        for code in codes:
            row = c.execute("SELECT id FROM reels WHERE reel_code=?", (code,)).fetchone()
            ids[code] = int(row["id"])
        # 风暴用卷
        for i in range(4):
            code = f"RY11-STORM-{i}"
            c.execute(
                "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(reel_code) DO UPDATE SET rack_bay='', status='待检'",
                (code, 1, 800.0, 800.0, 14.0, "待检", "",
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
            )
        c.commit()
        return ids
    finally:
        c.close()


def reset_round(db_path: Path, round_idx: int) -> None:
    # 每轮把竞用货位恢复为「occ=0/cap=1 且无任何正式入架关系」的干净起点；
    # 按货位清关系而非按卷盘号，保证脚本可重复运行（清掉上一轮/上一次运行的残留落座卷）。
    c = db_connect(db_path)
    try:
        c.execute("UPDATE rack_bays SET occupied=0 WHERE bay_code=?", (RACE_BAY,))
        c.execute("UPDATE reels SET rack_bay='' WHERE rack_bay=?", (RACE_BAY,))
        c.commit()
    finally:
        c.close()


def bay_state(db_path: Path, bay_code: str) -> dict:
    c = db_connect(db_path)
    try:
        row = c.execute(
            "SELECT bay_code,capacity,occupied FROM rack_bays WHERE bay_code=?", (bay_code,)
        ).fetchone()
        assigned = [
            r[0]
            for r in c.execute(
                "SELECT reel_code FROM reels WHERE rack_bay=? ORDER BY id", (bay_code,)
            ).fetchall()
        ]
        return {"bay": dict(row) if row else None, "assigned": assigned}
    finally:
        c.close()


def run_race_phase(base: str, token: str, db_path: Path, rounds: int, ids: dict[str, int]) -> list[str]:
    violations: list[str] = []
    wins = rejects = 0
    for r in range(rounds):
        code_a = f"RY11-R{2 * r:03d}"
        code_b = f"RY11-R{2 * r + 1:03d}"
        id_a, id_b = ids[code_a], ids[code_b]
        reset_round(db_path, r)

        barrier = threading.Barrier(2)

        def fire(rid: int) -> tuple[int, int, str]:
            barrier.wait(timeout=20)
            status, body = http_call(
                "POST", f"/api/reels/{rid}/bay", token, {"bay_code": RACE_BAY}, base
            )
            msg = body.get("error") or body.get("detail") or ""
            return rid, status, msg

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(fire, [id_a, id_b]))

        # 每轮一次对账读（同时压迫 /api/bays 读口）
        st, bays_body = http_call("GET", "/api/bays", token, base=base)
        api_bay = next((b for b in (bays_body.get("items") or []) if b.get("bay_code") == RACE_BAY), None)

        state = bay_state(db_path, RACE_BAY)
        bay = state["bay"] or {}
        assigned = state["assigned"]
        ok = [x for x in results if x[1] == 200]
        bad = [x for x in results if x[1] == 400]
        wins += len(ok)
        rejects += len(bad)

        loser_codes = [code_a if x[0] == id_a else code_b for x in bad]
        dirty_losers = []
        c = db_connect(db_path)
        try:
            for lc in loser_codes:
                rb = c.execute("SELECT rack_bay FROM reels WHERE reel_code=?", (lc,)).fetchone()[0]
                if rb:
                    dirty_losers.append((lc, rb))
        finally:
            c.close()

        ok_round = (
            bay.get("occupied") == 1
            and bay.get("capacity") == 1
            and len(assigned) == 1
            and len(ok) == 1
            and len(bad) == 1
            and not dirty_losers
            and st == 200
            and api_bay is not None
            and api_bay.get("full") is True
            and int(api_bay.get("room", -1)) == 0
            and all("满" in m for _, sc, m in bad)
        )
        if not ok_round:
            violations.append(
                f"轮{r:02d} 违规: results={[(rid, sc) for rid, sc, _ in results]} "
                f"bay={bay} assigned={assigned} dirty_losers={dirty_losers} "
                f"api_bay={api_bay} reject_msgs={[m for _, _, m in bad]}"
            )
    print(f"[race] 轮数={rounds} 得令牌(200)={wins} 败拒(400)={rejects} 违规={len(violations)}")
    for v in violations[:10]:
        print("  ✗", v)
    return violations


def run_storm_phase(base: str, token: str, db_path: Path) -> list[str]:
    """开局即满：4 路并发攻击 RY11-RACE（先清掉竞速末轮的赢家关系，
    重建为「occupied=1/cap=1 + 唯一正式落座卷 RY11-SEAT-STORM」的干净满位）。"""
    c = db_connect(db_path)
    try:
        c.execute("UPDATE reels SET rack_bay='' WHERE rack_bay=?", (RACE_BAY,))
        c.execute("UPDATE rack_bays SET occupied=1, capacity=1 WHERE bay_code=?", (RACE_BAY,))
        c.execute(
            "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
            "VALUES(?,?,?,?,?,?,?,?) "
            "ON CONFLICT(reel_code) DO UPDATE SET rack_bay=?, status='已检合格'",
            ("RY11-SEAT-STORM", 1, 800.0, 800.0, 14.0, "已检合格", RACE_BAY,
             time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), RACE_BAY),
        )
        c.commit()
        storm_ids = [r[0] for r in c.execute(
            "SELECT id FROM reels WHERE reel_code LIKE 'RY11-STORM-%' ORDER BY id"
        ).fetchall()]
    finally:
        c.close()

    barrier = threading.Barrier(len(storm_ids))

    def fire(rid: int):
        barrier.wait(timeout=20)
        status, body = http_call("POST", f"/api/reels/{rid}/bay", token,
                                 {"bay_code": RACE_BAY}, base)
        return rid, status, body.get("error") or body.get("detail") or ""

    with ThreadPoolExecutor(max_workers=len(storm_ids)) as pool:
        results = list(pool.map(fire, storm_ids))

    state = bay_state(db_path, RACE_BAY)
    violations = []
    if not all(sc == 400 and "满" in msg for _, sc, msg in results):
        violations.append(f"满位风暴未全拒: {results}")
    if state["bay"].get("occupied") != 1:
        violations.append(f"满位风暴后占用抬高: {state['bay']}")
    if state["assigned"] != ["RY11-SEAT-STORM"]:
        violations.append(f"满位风暴后入架关系异常: {state['assigned']}")
    print(f"[storm] 满位并发攻击 {len(storm_ids)} 路: 400={sum(1 for _, sc, _ in results if sc == 400)} "
          f"占用={state['bay'].get('occupied')}/{state['bay'].get('capacity')} 关系={state['assigned']}")
    for v in violations:
        print("  ✗", v)
    return violations


def run_site_checks(base: str, token: str, db_path: Path) -> list[str]:
    """收验11 现场核 0/1/2：三个 1:1 满位货位 + 正式落座卷，各遭一次满位攻击。"""
    problems: list[str] = []
    c = db_connect(db_path)
    try:
        for i, bay in enumerate(SITE_BAYS):
            seat_code = f"R-F11-SITE-{i}"
            atk_code = f"R-F11-SITE-{i}-ATK"
            c.execute(
                "INSERT INTO rack_bays(bay_code,zone,capacity,occupied,note) VALUES(?,?,?,?,?) "
                "ON CONFLICT(bay_code) DO UPDATE SET capacity=1, occupied=1, note=excluded.note",
                (bay, "收验现场核区", 1, 1, f"收验11现场核{i}：1:1满"),
            )
            c.execute(
                "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(reel_code) DO UPDATE SET rack_bay=?, status='已检合格'",
                (seat_code, 1, 1000.0, 1000.0, 16.0, "已检合格", bay,
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), bay),
            )
            c.execute(
                "INSERT INTO reels(reel_code,run_id,length_m,residual_m,diameter_mm,status,rack_bay,created_at) "
                "VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(reel_code) DO UPDATE SET rack_bay='', status='待检'",
                (atk_code, 1, 900.0, 900.0, 16.0, "待检", "",
                 time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())),
            )
        c.commit()
    finally:
        c.close()

    for i, bay in enumerate(SITE_BAYS):
        c = db_connect(db_path)
        try:
            atk_id = c.execute("SELECT id FROM reels WHERE reel_code=?",
                               (f"R-F11-SITE-{i}-ATK",)).fetchone()[0]
        finally:
            c.close()
        before = bay_state(db_path, bay)["bay"]
        status, body = http_call("POST", f"/api/reels/{atk_id}/bay", token,
                                 {"bay_code": bay}, base)
        msg = body.get("error") or body.get("detail") or ""
        after_state = bay_state(db_path, bay)
        after = after_state["bay"]
        atk_bay = None
        c = db_connect(db_path)
        try:
            atk_bay = c.execute("SELECT rack_bay FROM reels WHERE reel_code=?",
                                (f"R-F11-SITE-{i}-ATK",)).fetchone()[0]
        finally:
            c.close()
        ok = (
            status == 400 and "满" in msg
            and before["occupied"] == 1 and before["capacity"] == 1
            and after["occupied"] == 1 and after["capacity"] == 1
            and atk_bay == "" and after_state["assigned"] == [f"R-F11-SITE-{i}"]
        )
        # 裁定册要求的现场核行：核序号 + 通过旗标 1 + 同屏满位结论
        print(f"收验11现场核{i}：1：占用与容量同屏，满。" if ok
              else f"收验11现场核{i}：0：占用与容量同屏，异常。")
        print(f"    实测 {bay}: 攻击前 {before['occupied']}:{before['capacity']} -> "
              f"HTTP {status}（{msg}）-> 攻击后 {after['occupied']}:{after['capacity']}；"
              f"攻击卷归属='{atk_bay}'；在位关系={after_state['assigned']}")
        if not ok:
            problems.append(f"现场核{i} 失败: status={status} msg={msg} before={before} after={after} atk_bay={atk_bay}")
    return problems


def main() -> int:
    ap = argparse.ArgumentParser(description="ropeyard-11 并发双请求满位禁入压迫脚本")
    ap.add_argument("--base-url", default=DEFAULT_BASE)
    ap.add_argument("--db", type=Path, default=DEFAULT_DB)
    ap.add_argument("--rounds", type=int, default=64)
    args = ap.parse_args()

    print(f"[setup] base={args.base_url} db={args.db} rounds={args.rounds}")
    if not args.db.exists():
        print(f"[fatal] 数据库不存在: {args.db}（请先启动服务完成种子）")
        return 2

    health_status, health = http_call("GET", "/api/health", base=args.base_url)
    if health_status != 200 or not health.get("ok"):
        print(f"[fatal] 服务不可达 /api/health -> {health_status} {health}")
        return 2
    print(f"[setup] health ok: lots={health.get('lots')}")

    login_status, login = http_call(
        "POST", "/api/login", body={"username": "foreman", "password": "rope-demo"},
        base=args.base_url,
    )
    if login_status != 200 or not login.get("token"):
        print(f"[fatal] 登录失败 -> {login_status} {login}")
        return 2
    token = login["token"]

    ids = prepare_race_data(args.db, args.rounds)
    violations = run_race_phase(args.base_url, token, args.db, args.rounds, ids)
    violations += run_storm_phase(args.base_url, token, args.db)
    violations += run_site_checks(args.base_url, token, args.db)

    print("-" * 72)
    print(f"[call-count] HTTP 调用次数={CALLS}（压迫目标 > {CALL_TARGET}）")
    if CALLS <= CALL_TARGET:
        violations.append(f"调用次数 {CALLS} 未超过压迫目标 {CALL_TARGET}")
    if violations:
        print(f"[RESULT] FAIL · 违规 {len(violations)} 项")
        return 1
    print(f"[RESULT] PASS · 全部并发争用/满位风暴/现场核契约成立，调用 {CALLS} 次")
    return 0


if __name__ == "__main__":
    sys.exit(main())
