"""连片取件领域逻辑。

业务背景
--------
有些纸样要**留着共边不切**，整片从板上取下后交给后道分切。本模块负责：

1. 校验图稿是否适用于连片取件：
   - 件号唯一；
   - 外廓线最多被两件纸样共用；
   - 镂空线与外廓线分开（同一条刀线不能既当外廓又当镂空）。
2. 沿**未切共边**构造纸样邻接图，求连通分量（连片组）。
3. 判定每个连片组是否“可取”：
   - 组内至少两件；
   - 组内各件镂空线全部切完；
   - 各件独有的外廓线（即不属于组内未切共边的外廓线）全部切断；
   - 组成员均尚未被取走。

组内那些仍未切的共边就是随整片**移交后道分切**的刀线（handed lines）。
"""

from __future__ import annotations

from typing import Any

from .artwork import Artwork


class PickupError(ValueError):
    """连片取件请求不合法 / 当前不可取。``details`` 携带结构化明细。"""

    def __init__(self, message: str, details: dict[str, Any] | list[Any] | None = None):
        super().__init__(message)
        self.message = message
        self.details = details if details is not None else []


# --------------------------------------------------------------------------- #
# 图稿适用性校验
# --------------------------------------------------------------------------- #

def validate_pickup_artwork(art: Artwork) -> list[dict[str, Any]]:
    """返回适用性错误明细；空列表表示该图稿可用于连片取件。"""
    errors: list[dict[str, Any]] = []

    # 1) 件号唯一
    seen_piece: dict[str, Any] = {}
    for p in art.pieces:
        if p.key in seen_piece:
            errors.append(
                {"code": "duplicate_piece_id", "piece_id": p.id,
                 "message": f"件号 {p.id!r} 重复，连片取件要求件号唯一"}
            )
        seen_piece[p.key] = p.id

    # 2) 外廓线最多两件共用
    outer_refs: dict[str, list[str]] = {}
    for p in art.pieces:
        for k in set(p.outer_keys):
            outer_refs.setdefault(k, []).append(p.key)
    for lk, piece_keys in outer_refs.items():
        if len(piece_keys) > 2:
            ln = art.line_by_key.get(lk)
            errors.append(
                {
                    "code": "outer_line_shared_by_more_than_two",
                    "line_id": ln.id if ln else lk,
                    "piece_ids": [
                        next((pp.id for pp in art.pieces if pp.key == pk), pk)
                        for pk in piece_keys
                    ],
                    "message": (
                        f"刀线 {ln.id if ln else lk!r} 被 {len(piece_keys)} 件纸样"
                        "共用为外廓，连片取件仅支持最多两件共用"
                    ),
                }
            )

    # 3) 镂空线与外廓线分开：任一刀线不能同时出现在外廓与镂空清单中
    hole_refs: dict[str, list[str]] = {}
    for p in art.pieces:
        for k in set(p.hole_keys):
            hole_refs.setdefault(k, []).append(p.key)
    for lk, hole_pieces in hole_refs.items():
        if lk in outer_refs:
            ln = art.line_by_key.get(lk)
            errors.append(
                {
                    "code": "line_used_as_both_outer_and_hole",
                    "line_id": ln.id if ln else lk,
                    "outer_piece_ids": [
                        next((pp.id for pp in art.pieces if pp.key == pk), pk)
                        for pk in outer_refs[lk]
                    ],
                    "hole_piece_ids": [
                        next((pp.id for pp in art.pieces if pp.key == pk), pk)
                        for pk in hole_pieces
                    ],
                    "message": (
                        f"刀线 {ln.id if ln else lk!r} 同时被用作外廓线与镂空线，"
                        "连片取件要求镂空线与外廓线分开"
                    ),
                }
            )
    return errors


def shared_outer_edges(art: Artwork) -> dict[str, tuple[str, str]]:
    """共边刀线 key -> 共用它的两件纸样 key（已校验过最多两件）。"""
    refs: dict[str, list[str]] = {}
    for p in art.pieces:
        for k in set(p.outer_keys):
            refs.setdefault(k, []).append(p.key)
    return {k: tuple(v) for k, v in refs.items() if len(v) >= 2}


# --------------------------------------------------------------------------- #
# 沿未切共边求连片组
# --------------------------------------------------------------------------- #

def _adjacency(art: Artwork, cut_keys: set[str]) -> dict[str, set[str]]:
    """只沿**未切**共边建立纸样邻接表。"""
    adj: dict[str, set[str]] = {p.key: set() for p in art.pieces}
    for line_key, (a, b) in shared_outer_edges(art).items():
        if line_key in cut_keys:
            continue  # 共边已被切开，连片在此处断开
        adj.setdefault(a, set()).add(b)
        adj.setdefault(b, set()).add(a)
    return adj


def _connected_components(adj: dict[str, set[str]]) -> list[list[str]]:
    seen: set[str] = set()
    groups: list[list[str]] = []
    for start in adj:
        if start in seen:
            continue
        stack = [start]
        comp: list[str] = []
        seen.add(start)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nxt in adj[cur]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        groups.append(sorted(comp))
    return groups


def _piece_by_key(art: Artwork) -> dict[str, Any]:
    return {p.key: p for p in art.pieces}


def pickup_candidates(
    art: Artwork,
    cut_keys: set[str],
    picked_piece_keys: set[str] | None = None,
) -> list[dict[str, Any]]:
    """计算当前实切状态下全部连片组及其可取性。

    只返回沿未切共边相连、且成员数 ≥ 2 的组；单件（无未切共边相连）不成连片。
    """
    picked_piece_keys = picked_piece_keys or set()
    piece_map = _piece_by_key(art)
    adj = _adjacency(art, cut_keys)
    edges = shared_outer_edges(art)

    groups: list[dict[str, Any]] = []
    for comp in _connected_components(adj):
        if len(comp) < 2:
            continue
        member_set = set(comp)

        # 组内未切共边 = 随整片移交后道分切的刀线
        handed_keys = sorted(
            lk for lk, (a, b) in edges.items()
            if lk not in cut_keys and a in member_set and b in member_set
        )

        members: list[dict[str, Any]] = []
        group_eligible = True
        already_picked = False
        for pk in comp:
            p = piece_map[pk]
            missing_holes = [
                art.line_by_key[k].id for k in p.hole_keys if k not in cut_keys
            ]
            # 独有的外廓线 = 外廓线减去组内移交共边；这些必须全部切断
            missing_unique_outer = [
                art.line_by_key[k].id
                for k in p.outer_keys
                if k not in handed_keys and k not in cut_keys
            ]
            is_picked = pk in picked_piece_keys
            member_ok = not missing_holes and not missing_unique_outer and not is_picked
            group_eligible = group_eligible and member_ok
            already_picked = already_picked or is_picked
            members.append(
                {
                    "piece_id": p.id,
                    "name": p.name,
                    "picked_up": is_picked,
                    "missing_hole_lines": missing_holes,
                    "missing_unique_outer_lines": missing_unique_outer,
                    "eligible": member_ok,
                }
            )

        piece_ids = [piece_map[pk].id for pk in comp]
        reasons: list[str] = []
        if already_picked:
            reasons.append("组内存在已取走的纸样")
        bad_members = [
            m["piece_id"] for m in members
            if m["missing_hole_lines"] or m["missing_unique_outer_lines"]
        ]
        if bad_members:
            reasons.append("仍有镂空线或独有外廓线未切完: " + ", ".join(map(str, bad_members)))

        groups.append(
            {
                "group_code": "+".join(str(x) for x in piece_ids),
                "piece_keys": comp,
                "piece_ids": piece_ids,
                "piece_names": {piece_map[pk].id: piece_map[pk].name for pk in comp},
                "size": len(comp),
                "handed_line_ids": [art.line_by_key[k].id for k in handed_keys],
                "handed_line_keys": handed_keys,
                "eligible": group_eligible,
                "already_picked": already_picked,
                "reasons": reasons,
                "members": members,
            }
        )
    return groups


def locate_group(
    art: Artwork,
    cut_keys: set[str],
    requested_keys: list[str],
    picked_piece_keys: set[str] | None = None,
) -> dict[str, Any]:
    """按登记请求的件号清单定位连片组，并校验“整片可取”。

    不合格时抛 :class:`PickupError`（HTTP 映射为 409 或 422）。
    """
    candidates = pickup_candidates(art, cut_keys, picked_piece_keys)
    requested_set = set(requested_keys)
    piece_map = _piece_by_key(art)

    for g in candidates:
        if requested_set == set(g["piece_keys"]):
            if not g["eligible"]:
                raise PickupError(
                    "连片组 %s 当前不可取：%s" % (g["group_code"], "；".join(g["reasons"])),
                    {"code": "group_not_pickable", "group": _public_group(g)},
                )
            return g

    # 请求件号没有完整命中任何连片组：可能共边已切、连片被拆散，或只报了部分件
    requested_ids = [piece_map[k].id for k in requested_keys]
    related = [
        _public_group(g)
        for g in candidates
        if requested_set & set(g["piece_keys"])
    ]
    raise PickupError(
        "所报件号当前不构成可整片取下的连片（共边可能已被切开拆散），"
        "登记退回原清单",
        {
            "code": "connected_sheet_broken",
            "requested_piece_ids": requested_ids,
            "related_groups": related,
        },
    )


def _public_group(g: dict[str, Any]) -> dict[str, Any]:
    """去掉内部 key 字段，适合 HTTP 输出。"""
    return {
        "group_code": g["group_code"],
        "piece_ids": g["piece_ids"],
        "piece_names": g["piece_names"],
        "size": g["size"],
        "handed_lines": g["handed_line_ids"],
        "eligible": g["eligible"],
        "already_picked": g["already_picked"],
        "reasons": g["reasons"],
        "members": g["members"],
    }


def public_candidates(groups: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [_public_group(g) for g in groups]
