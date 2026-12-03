"""台账汇总与对账视图。"""
from __future__ import annotations

import sqlite3
from typing import Any

from backend import bay_svc, cutship_svc, proof_svc, reel_svc, twist_svc, yarn_svc
from backend.rules import DOMAIN_BLURB, handbook_sections


def dashboard(conn: sqlite3.Connection) -> dict[str, Any]:
    lots = yarn_svc.lot_summary(conn)
    runs = twist_svc.board(conn)
    proofs = proof_svc.desk(conn)
    cuts = cutship_svc.desk(conn)
    inv = reel_svc.inventory(conn)
    bay_board = bay_svc.board_summary(conn)
    return {
        "blurb": DOMAIN_BLURB.strip(),
        "lots": len(lots),
        "locked_lots": sum(1 for x in lots if int(x["locked"])),
        "open_runs": runs["open_runs"],
        "closed_runs": runs["closed_runs"],
        "formal_proofs": len(proofs["formal"]),
        "shadow_proofs": len(proofs["shadow"]),
        "formal_cuts": len(cuts["formal"]),
        "total_cut_m": cuts["total_cut_m"],
        "reel_residual_m": inv["total_residual_m"],
        # ropeyard-11：占用与容量同屏，口径只认 rack_bays 落表
        "bays": bay_board["bays"],
        "bay_summary": {
            "capacity": bay_board["capacity"],
            "occupied": bay_board["occupied"],
            "room": bay_board["room"],
            "full_count": bay_board["full_count"],
            "bay_count": bay_board["bay_count"],
        },
        "handbook": handbook_sections(),
    }


def reconcile_run(conn: sqlite3.Connection, run_id: int) -> dict[str, Any]:
    detail = twist_svc.run_detail(conn, run_id)
    reels = reel_svc.list_reels(conn, run_id)
    proofs = [
        t
        for t in proof_svc.list_tests(conn)
        if int(t["run_id"]) == int(run_id) and not int(t["is_shadow"])
    ]
    fed = sum(float(l["meters_fed"]) for l in detail["links"])
    reel_len = sum(float(r["length_m"]) for r in reels)
    return {
        "run": detail["run"],
        "avg_tpi": detail["avg_tpi"],
        "meters_fed": round(fed, 2),
        "reel_length_m": round(reel_len, 2),
        "length_gap_m": round(fed - reel_len, 2),
        "reels": reels,
        "proofs": proofs,
        "ok": abs(fed - reel_len) <= max(5.0, fed * 0.08) if fed else True,
    }


def export_snapshot(conn: sqlite3.Connection) -> dict[str, Any]:
    return {
        "lots": yarn_svc.list_lots(conn),
        "runs": twist_svc.list_runs(conn),
        "reels": reel_svc.list_reels(conn),
        "proofs": proof_svc.list_tests(conn, include_shadow=False),
        "cuts": cutship_svc.list_orders(conn, include_shadow=False),
    }
