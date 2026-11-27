"""首次启动写入的演示图稿与四个一键演示脚本。

拓扑（端点只有编号，不依赖坐标）::

        1 ──L1── 2 ──L5── 5
        │        │        │
       L4       L2 共边   L6
        │        │        │
        4 ──L3── 3 ──L7── 6

    甲件外廓 = L1 L2 L3 L4（方形），镂空 = L8（端点 7-8）
    乙件外廓 = L2 L5 L6 L7（方形），镂空 = L9（端点 9-10）

L2(2-3) 是甲乙共边，全局只有一条刀线，只切一次。合计 9 条刀线 ≤ 14。

连片取件演示（run_pickup_demo）保留 L2 不切，把 L8/L9 镂空与其余 6 条
独有外廓全切完后登记甲乙整片取下；run_pickup_broken_demo 则连 L2 一起切，
演示连片被拆散后取件登记 409 退回原清单。
"""

from __future__ import annotations

from typing import Any

from . import service

DEFAULT_ARTWORK_ID = "default"

DEMO_ARTWORK: dict[str, Any] = {
    "id": DEFAULT_ARTWORK_ID,
    "name": "双件共边演示图稿",
    "lines": [
        {"id": "L1", "endpoints": [1, 2]},
        {"id": "L2", "endpoints": [2, 3]},    # 甲乙共边
        {"id": "L3", "endpoints": [3, 4]},
        {"id": "L4", "endpoints": [4, 1]},
        {"id": "L5", "endpoints": [2, 5]},
        {"id": "L6", "endpoints": [5, 6]},
        {"id": "L7", "endpoints": [6, 3]},
        {"id": "L8", "endpoints": [7, 8]},    # 甲件镂空
        {"id": "L9", "endpoints": [9, 10]},   # 乙件镂空
    ],
    "pieces": [
        {
            "id": "A",
            "name": "甲件",
            "outer_lines": ["L1", "L2", "L3", "L4"],
            "hole_lines": ["L8"],
        },
        {
            "id": "B",
            "name": "乙件",
            "outer_lines": ["L2", "L5", "L6", "L7"],
            "hole_lines": ["L9"],
        },
    ],
}


def ensure_seed() -> None:
    """确保内置演示稿存在；不破坏调用方已切换的 current 图稿指针。"""
    from .artwork import parse_artwork

    if service.db.load_artwork_payload(DEFAULT_ARTWORK_ID) is None:
        art = parse_artwork(DEMO_ARTWORK, artwork_id=DEFAULT_ARTWORK_ID)
        # save_artwork 会把 current 设为 default，仅在库内还没有图稿时发生
        service.db.save_artwork(
            art.id, art.name, art.raw if art.raw else DEMO_ARTWORK
        )
    elif service.db.get_current_artwork_id() is None:
        service.db.set_current_artwork(DEFAULT_ARTWORK_ID)


def _report(line_id: str, end: Any) -> dict[str, Any]:
    resp = service.report_cut(
        {"artwork_id": DEFAULT_ARTWORK_ID, "line_id": line_id, "retract_end": end}
    )
    # 精简上报响应，便于演示输出
    return {
        "line_id": resp["line_id"],
        "retract_end": resp["retract_end"],
        "duplicate": resp["duplicate"],
        "endpoint_conflict": resp["endpoint_conflict"],
        "current_tip": resp["current_tip"],
        "blocked": resp["blocked"],
        "new_blocked_pieces": resp["new_blocked_pieces"],
    }


def run_shared_edge_demo() -> dict[str, Any]:
    """共边续切 + 同线重报刀尖不变。"""
    ensure_seed()
    service.reset(DEFAULT_ARTWORK_ID)

    log: list[dict[str, Any]] = []
    # 先正确切完甲件镂空 L8（任意方向，报收刀端 8）
    log.append(_report("L8", 8))
    # 沿 4 -> 1 -> 2 连续接切 L4、L1，刀尖最后停在 2
    log.append(_report("L4", 1))
    log.append(_report("L1", 2))
    # 操作员/网络重报 L1，且收刀端写成另一端 1：刀尖必须仍是 2
    log.append(_report("L1", 1))

    plan = service.stored_plan(DEFAULT_ARTWORK_ID)
    state = service.state_view(DEFAULT_ARTWORK_ID)
    return {
        "scenario": "shared-edge-resume",
        "title": "共边续切：甲件镂空先切，外廓切了一半，L1 被重报一次",
        "artwork": DEMO_ARTWORK,
        "operator_log": log,
        "key_points": [
            "L2 是甲乙共边，全图只有一条，续切顺序中最多出现一次",
            "最后一条是 L1 的重复上报，duplicate=true，current_tip 仍为 2",
            "从刀尖 2 出发，/api/plan 给出额外起刀最少的方向序列",
        ],
        "state": state,
        "plan": plan,
    }


def run_miscut_demo() -> dict[str, Any]:
    """误切：漏切镂空，直接连续切完甲件外廓 → 脱落受阻、停发刀路。"""
    ensure_seed()
    service.reset(DEFAULT_ARTWORK_ID)

    log: list[dict[str, Any]] = []
    # 沿 1 -> 2 -> 3 -> 4 -> 1 一刀接一刀切完甲件外廓（含共边 L2）
    for line_id, end in [("L1", 2), ("L2", 3), ("L3", 4), ("L4", 1)]:
        log.append(_report(line_id, end))

    plan = service.stored_plan(DEFAULT_ARTWORK_ID)
    state = service.state_view(DEFAULT_ARTWORK_ID)
    return {
        "scenario": "miscut-detached-with-holes-left",
        "title": "误切：未切甲件镂空 L8，先把甲件外廓 L1-L4 全部切完",
        "artwork": DEMO_ARTWORK,
        "operator_log": log,
        "key_points": [
            "最后一刀 L4 使甲件外廓全部切完，甲件脱落，但镂空 L8 未切",
            "四条实切上报与事件全部保留在 SQLite，不回滚",
            "/api/plan 返回 blocked=true、指出甲件、steps=[]（停发刀路）",
            "调用 POST /api/reset 可清空实切进度后重新演示",
        ],
        "state": state,
        "plan": plan,
    }


def run_pickup_demo() -> dict[str, Any]:
    """留共边连片取件：镂空全切、独有外廓切断，共边 L2 不切整片取下。"""
    ensure_seed()
    service.reset(DEFAULT_ARTWORK_ID)

    log: list[dict[str, Any]] = []
    # 1) 两件镂空全切：L8（甲）、L9（乙）
    log.append(_report("L8", 8))
    log.append(_report("L9", 10))
    # 2) 各件独有外廓全切：甲 L1/L3/L4，乙 L5/L6/L7；共边 L2 始终不切
    for line_id, end in [
        ("L1", 2), ("L3", 4), ("L4", 1),
        ("L5", 5), ("L6", 6), ("L7", 3),
    ]:
        log.append(_report(line_id, end))

    before = service.state_view(DEFAULT_ARTWORK_ID)
    candidates = service.pickup_candidates_view(DEFAULT_ARTWORK_ID)

    # 3) 登记连片取件：图稿号 + 这一组的全部件号
    registration = service.register_pickup(
        {"artwork_id": DEFAULT_ARTWORK_ID, "piece_ids": ["A", "B"],
         "note": "留 L2 共边，整片取下交后道分切"}
    )

    # 4) 取件先落库：对移交线 L2 的实切上报必须退回（409，不落库）
    report_rejection: dict[str, Any] | None = None
    try:
        service.report_cut(
            {"artwork_id": DEFAULT_ARTWORK_ID, "line_id": "L2", "retract_end": 3}
        )
    except Exception as exc:  # noqa: BLE001 - 演示脚本需要捕获并展示退回结果
        report_rejection = {
            "type": type(exc).__name__,
            "message": getattr(exc, "message", str(exc)),
            "details": getattr(exc, "details", []),
        }

    plan = service.stored_plan(DEFAULT_ARTWORK_ID)
    state = service.state_view(DEFAULT_ARTWORK_ID)
    return {
        "scenario": "connected-sheet-pickup",
        "title": "连片取件：镂空全切、独有外廓切断，共边 L2 留着不切，甲乙整片取下",
        "artwork": DEMO_ARTWORK,
        "operator_log": log,
        "candidates_before_registration": candidates,
        "state_before_registration": {
            "cut_lines": before["cut_lines"],
            "current_tip": before["current_tip"],
        },
        "registration": registration,
        "handed_line_report_rejection": report_rejection,
        "key_points": [
            "共边 L2 全程未切，沿未切共边识别出连片组 A+B（两件相连）",
            "组内镂空 L8/L9 全切、每件独有外廓全部切断，才列为可取",
            "登记只受理落库时仍可取且尚未取走的整片；取件记录持久化在 SQLite",
            "取件先落库后续切跳过 L2；对 L2 的实切上报被 409 退回且不落库",
            "原始实切记录与刀尖保留；/api/pickups 可查已取件与移交线",
        ],
        "state": state,
        "plan": plan,
    }


def run_pickup_broken_demo() -> dict[str, Any]:
    """共边先被切开拆散连片：取件登记 409 退回原清单。"""
    ensure_seed()
    service.reset(DEFAULT_ARTWORK_ID)

    log: list[dict[str, Any]] = []
    # 镂空与独有外廓照切，但共边 L2 也被切了 → 连片被拆散
    for line_id, end in [
        ("L8", 8), ("L9", 10),
        ("L1", 2), ("L2", 3), ("L3", 4), ("L4", 1),
        ("L5", 5), ("L6", 6), ("L7", 3),
    ]:
        log.append(_report(line_id, end))

    rejection: dict[str, Any] | None = None
    try:
        service.register_pickup(
            {"artwork_id": DEFAULT_ARTWORK_ID, "piece_ids": ["A", "B"]}
        )
    except Exception as exc:  # noqa: BLE001 - 演示脚本展示 409 退回
        rejection = {
            "type": type(exc).__name__,
            "message": getattr(exc, "message", str(exc)),
            "details": getattr(exc, "details", []),
        }

    state = service.state_view(DEFAULT_ARTWORK_ID)
    return {
        "scenario": "connected-sheet-broken-by-cut-shared-edge",
        "title": "共边 L2 先被切开，连片被拆散：取件登记退回原清单",
        "artwork": DEMO_ARTWORK,
        "operator_log": log,
        "registration_rejection": rejection,
        "key_points": [
            "共边 L2 已切，沿未切共边找不到 A+B 连片（连通性断开）",
            "登记返回 409，details 带回原报件号清单 requested_piece_ids=['A','B']",
            "没有任何取件记录落库；实切记录照常保留",
        ],
        "state": state,
    }
