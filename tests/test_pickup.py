"""连片取件（留共边整片取下）HTTP + 领域逻辑测试。"""

import sqlite3

from fastapi.testclient import TestClient

from app import db
from app.artwork import parse_artwork
from app.pickup import pickup_candidates, validate_pickup_artwork
from app.seed import DEMO_ARTWORK, DEFAULT_ARTWORK_ID


# --------------------------------------------------------------------------- #
# 领域纯逻辑
# --------------------------------------------------------------------------- #

def _demo_art():
    return parse_artwork(DEMO_ARTWORK, artwork_id=DEFAULT_ARTWORK_ID)


def test_validate_default_artwork_is_pickup_compatible():
    art = _demo_art()
    assert validate_pickup_artwork(art) == []


def test_validate_rejects_outer_shared_by_three():
    body = {
        "id": "t3",
        "lines": [
            {"id": "S", "endpoints": [1, 2]},
            {"id": "X", "endpoints": [2, 3]},
            {"id": "Y", "endpoints": [3, 4]},
            {"id": "Z", "endpoints": [4, 1]},
        ],
        "pieces": [
            {"id": "A", "outer_lines": ["S", "X"]},
            {"id": "B", "outer_lines": ["S", "Y"]},
            {"id": "C", "outer_lines": ["S", "Z"]},
        ],
    }
    art = parse_artwork(body, artwork_id="t3")
    errors = validate_pickup_artwork(art)
    assert any(e["code"] == "outer_line_shared_by_more_than_two" for e in errors)


def test_validate_rejects_line_both_outer_and_hole():
    body = {
        "id": "th",
        "lines": [
            {"id": "L1", "endpoints": [1, 2]},
            {"id": "L2", "endpoints": [2, 3]},
            {"id": "L3", "endpoints": [3, 1]},
        ],
        "pieces": [
            {"id": "A", "outer_lines": ["L1", "L2"], "hole_lines": ["L2"]},
            {"id": "B", "outer_lines": ["L2", "L3"]},
        ],
    }
    art = parse_artwork(body, artwork_id="th")
    errors = validate_pickup_artwork(art)
    assert any(e["code"] == "line_used_as_both_outer_and_hole" for e in errors)


def test_candidate_not_pickable_until_holes_and_unique_outer_done():
    art = _demo_art()
    # 只切镂空，独有外廓未切
    groups = pickup_candidates(art, {"L8", "L9"})
    assert len(groups) == 1
    g = groups[0]
    assert g["piece_ids"] == ["A", "B"]
    assert g["handed_line_ids"] == ["L2"]
    assert g["eligible"] is False

    # 镂空 + 全部独有外廓切完，共边 L2 不切 → 可取
    cut = {"L8", "L9", "L1", "L3", "L4", "L5", "L6", "L7"}
    g2 = pickup_candidates(art, cut)[0]
    assert g2["eligible"] is True
    assert g2["handed_line_ids"] == ["L2"]


def test_cutting_shared_edge_breaks_connected_sheet():
    art = _demo_art()
    cut = {"L8", "L9", "L1", "L2", "L3", "L4", "L5", "L6", "L7"}
    groups = pickup_candidates(art, cut)
    assert groups == []  # 共边一切，A/B 都成单件，无连片组


# --------------------------------------------------------------------------- #
# HTTP 关键路径
# --------------------------------------------------------------------------- #

def _make_pickup_ready(client) -> None:
    client.post("/api/demo/reset")
    for line_id, end in [
        ("L8", 8), ("L9", 10),
        ("L1", 2), ("L3", 4), ("L4", 1),
        ("L5", 5), ("L6", 6), ("L7", 3),
    ]:
        r = client.post("/api/reports", json={"line_id": line_id, "retract_end": end})
        assert r.status_code == 200


def test_candidates_endpoint_lists_pickable_group(client):
    _make_pickup_ready(client)
    r = client.get("/api/pickups/candidates")
    assert r.status_code == 200
    data = r.json()
    assert len(data["groups"]) == 1
    g = data["groups"][0]
    assert g["piece_ids"] == ["A", "B"]
    assert g["handed_lines"] == ["L2"]
    assert g["eligible"] is True


def test_register_pickup_persists_and_skips_shared_edge_in_plan(client):
    _make_pickup_ready(client)
    r = client.post("/api/pickups", json={"piece_ids": ["A", "B"]})
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["registered"] is True
    pickup = data["pickup"]
    assert pickup["piece_ids"] == ["A", "B"]
    assert pickup["handed_lines"] == ["L2"]

    # 续切方案跳过移交线 L2：剩余刀路不含 L2，但实切记录仍只有 8 条
    plan = data["plan"]
    assert "L2" not in plan["order"]
    assert plan["excluded_lines"] == ["L2"]
    assert plan["handed_over_lines"] == ["L2"]
    assert plan["status"] == "complete"

    state = client.get("/api/state").json()
    assert state["cut_count"] == 8  # 实切记录未被篡改
    assert state["picked_piece_ids"] == ["A", "B"]
    assert state["handed_over_lines"] == ["L2"]
    assert all(s["picked_up"] for s in state["piece_statuses"])


def test_handed_line_report_is_rejected_and_not_persisted(client):
    _make_pickup_ready(client)
    client.post("/api/pickups", json={"piece_ids": ["A", "B"]})

    r = client.post("/api/reports", json={"line_id": "L2", "retract_end": 3})
    assert r.status_code == 409
    body = r.json()
    assert body["details"][0]["code"] == "line_handed_over"
    assert body["details"][0]["line_id"] == "L2"

    state = client.get("/api/state").json()
    assert state["cut_count"] == 8  # 退回的上报没有落库
    assert all(c["line_id"] != "L2" for c in state["cut_lines"])


def test_pickup_registration_rejected_when_not_ready(client):
    client.post("/api/demo/reset")
    # 只切镂空，独有外廓没切完
    client.post("/api/reports", json={"line_id": "L8", "retract_end": 8})
    client.post("/api/reports", json={"line_id": "L9", "retract_end": 10})
    r = client.post("/api/pickups", json={"piece_ids": ["A", "B"]})
    assert r.status_code == 409
    assert "不可取" in r.json()["error"]
    # 没有登记落库
    assert client.get("/api/pickups").json()["pickups"] == []


def test_pickup_registration_rejected_when_shared_edge_cut(client):
    client.post("/api/demo/reset")
    for line_id, end in [
        ("L8", 8), ("L9", 10),
        ("L1", 2), ("L2", 3), ("L3", 4), ("L4", 1),
        ("L5", 5), ("L6", 6), ("L7", 3),
    ]:
        client.post("/api/reports", json={"line_id": line_id, "retract_end": end})

    r = client.post("/api/pickups", json={"piece_ids": ["A", "B"]})
    assert r.status_code == 409
    details = r.json()["details"]
    assert details["code"] == "connected_sheet_broken"
    # 退回原清单
    assert details["requested_piece_ids"] == ["A", "B"]
    assert client.get("/api/pickups").json()["pickups"] == []


def test_unknown_piece_id_is_422(client):
    _make_pickup_ready(client)
    r = client.post("/api/pickups", json={"piece_ids": ["A", "ZZZ"]})
    assert r.status_code == 422
    assert "ZZZ" in str(r.json()["details"])


def test_duplicate_pickup_registration_conflicts(client):
    _make_pickup_ready(client)
    r1 = client.post("/api/pickups", json={"piece_ids": ["A", "B"]})
    assert r1.status_code == 200
    r2 = client.post("/api/pickups", json={"piece_ids": ["A", "B"]})
    assert r2.status_code == 409  # 已取走，不再受理


def test_reset_clears_pickup_records(client):
    _make_pickup_ready(client)
    client.post("/api/pickups", json={"piece_ids": ["A", "B"]})
    r = client.post("/api/reset", json={})
    assert r.status_code == 200
    assert r.json()["deleted"]["pickups"] == 1
    prog = client.get("/api/pickups").json()
    assert prog["pickups"] == []
    assert prog["handed_over_lines"] == []
    # 重置后续切不再跳过 L2
    plan = client.get("/api/plan").json()
    assert "L2" in plan["order"]


def test_pickup_persists_across_connections_and_restart(client):
    _make_pickup_ready(client)
    client.post("/api/pickups", json={"piece_ids": ["A", "B"]})

    # 新连接（模拟重启后新会话）仍能读到取件登记
    c2 = TestClient(client.app)
    prog = c2.get("/api/pickups").json()
    assert prog["picked_piece_ids"] == ["A", "B"]
    assert prog["handed_over_lines"] == ["L2"]

    # 直接读 SQLite 文件，模拟进程重启后的磁盘状态
    conn = sqlite3.connect(db._DB_PATH)
    n = conn.execute("SELECT COUNT(*) FROM pickups").fetchone()[0]
    handed = conn.execute("SELECT handed_keys FROM pickups").fetchone()[0]
    conn.close()
    assert n == 1 and "L2" in handed


def test_pickup_demo_endpoint(client):
    r = client.post("/api/demo/pickup")
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["registration"]["registered"] is True
    # 移交线实切上报被退回
    rej = data["handed_line_report_rejection"]
    assert rej is not None and "Conflict" in rej["type"]
    plan = data["plan"]
    assert "L2" not in plan["order"]
    assert plan["excluded_lines"] == ["L2"]
    # 刀尖与实切记录保留
    assert data["state"]["cut_count"] == 8
    assert data["state"]["current_tip"] == 3


def test_pickup_broken_demo_endpoint(client):
    r = client.get("/api/demo/pickup-broken")
    assert r.status_code == 200
    rej = r.json()["registration_rejection"]
    assert rej is not None
    assert rej["details"]["code"] == "connected_sheet_broken"
    assert rej["details"]["requested_piece_ids"] == ["A", "B"]


def test_replacing_artwork_clears_pickups(client):
    _make_pickup_ready(client)
    client.post("/api/pickups", json={"piece_ids": ["A", "B"]})
    # 同号换稿：重新提交默认图稿（save_artwork 会清掉该稿取件与实切）
    r = client.post("/api/artworks", json=DEMO_ARTWORK)
    assert r.status_code == 200
    prog = client.get("/api/pickups").json()
    assert prog["pickups"] == []
    state = client.get("/api/state").json()
    assert state["cut_count"] == 0
