"""清算席：公平清算、双核法交叉验算、卡住说明、内账与回执幂等。

输入：登记席放行的券（Voucher 列表）、清算席独立收取的各班停课数、登记班号次序。
输出：
  - 逐券逐班划拨（Fraction 精确分数）、各班实得、券未用余额；
  - 分层水位与每层的卡住证据（某班停课额补足 / 一组班的可用券合计已分尽）；
  - 流网（rational_flow.WaterFill）与分层 LP（rational_lp.LeximinLP）两路结果
    的独立交叉验算；班实得向量必须严格一致，划拨都须满足全部容量约束；
  - 办结回执带确定性回执号，同一份再送来不二次占用（ledger 去重）。
"""
from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from fractions import Fraction
from typing import Dict, List, Sequence, Tuple

from voucher_model import F, Voucher, fenc
from rational_flow import WaterFill
from rational_lp import LeximinLP


class ClearingError(ValueError):
    pass


@dataclass
class ClearingInput:
    season: str
    class_order: Tuple[str, ...]
    vouchers: List[Voucher]

    def check(self) -> None:
        ids = [v.identity for v in self.vouchers]
        if len(set(ids)) != len(ids):
            raise ClearingError("券号重复，登记席去重失效")
        for v in self.vouchers:
            if v.total <= 0:
                raise ClearingError(f"券 {v.serial} 总刻数非正")
            unknown = [c for c in v.classes if c not in self.class_order]
            if unknown:
                raise ClearingError(f"券 {v.serial} 含未知班别 {unknown}")
            if v.season != self.season:
                raise ClearingError(f"券 {v.serial} 季别不符")


def _validate_flows(
    vouchers: Sequence[Voucher],
    class_order: Tuple[str, ...],
    caps: Dict[str, Fraction],
    alloc: Dict[Tuple[str, str], Fraction],
    levels: Dict[str, Fraction],
) -> List[str]:
    problems: List[str] = []
    vmap = {v.serial: v for v in vouchers}
    used_per_v: Dict[str, Fraction] = {v.serial: F(0) for v in vouchers}
    got_per_c: Dict[str, Fraction] = {c: F(0) for c in class_order}
    for (vid, cls), q in alloc.items():
        if q < 0:
            problems.append(f"{vid}->{cls} 划拨为负 {fenc(q)}")
            continue
        if vid not in vmap:
            problems.append(f"划拨引用未知券 {vid}")
            continue
        if cls not in vmap[vid].classes:
            problems.append(f"券 {vid} 不适用班 {cls}")
        used_per_v[vid] += q
        got_per_c[cls] += q
    for v in vouchers:
        if used_per_v[v.serial] > v.total:
            problems.append(
                f"券 {v.serial} 分出 {fenc(used_per_v[v.serial])} 超票面 {fenc(v.total)}")
    for c in class_order:
        if got_per_c[c] > caps[c]:
            problems.append(
                f"班 {c} 实得 {fenc(got_per_c[c])} 超停课数 {fenc(caps[c])}")
        if got_per_c[c] != levels.get(c):
            problems.append(
                f"班 {c} 划拨合计 {fenc(got_per_c[c])} 与实得向量 {fenc(levels.get(c, F(0)))} 不符")
    return problems


def clear_season(
    inp: ClearingInput,
    caps: Dict[str, Fraction],
) -> dict:
    inp.check()
    unknown = [c for c in caps if c not in inp.class_order]
    if unknown:
        raise ClearingError(f"停课数含未知班别 {unknown}")
    caps = {c: caps.get(c, F(0)) for c in inp.class_order}

    voucher_totals = {v.serial: v.total for v in inp.vouchers}
    eligibility = {v.serial: tuple(c for c in inp.class_order if c in v.classes)
                   for v in inp.vouchers}

    # 核法一：流网逐层注水
    flow = WaterFill(voucher_totals, eligibility, caps, inp.class_order)
    flow_res = flow.run()
    # 核法二：分层有理 LP
    lp = LeximinLP(voucher_totals, eligibility, caps, inp.class_order)
    lp_res = lp.run()

    flow_levels = {c: flow_res["levels"][c] for c in inp.class_order}
    lp_levels = {c: lp_res["levels"][c] for c in inp.class_order}
    if flow_levels != lp_levels:
        raise ClearingError(
            f"双核法班实得不一致：流网 {flow_levels} vs LP {lp_levels}")

    p1 = _validate_flows(inp.vouchers, inp.class_order, caps,
                         flow_res["allocations"], flow_levels)
    p2 = _validate_flows(inp.vouchers, inp.class_order, caps,
                         lp_res["allocations"], lp_levels)
    if p1 or p2:
        raise ClearingError(f"划拨约束核验失败：流网 {p1}；LP {p2}")

    # 以 LP 的确定性分解为对外划拨（边顺序按班号次序），流网提供独立卡住证据
    allocations = lp_res["allocations"]
    used_per_v: Dict[str, Fraction] = {v.serial: F(0) for v in inp.vouchers}
    for (vid, cls), q in allocations.items():
        used_per_v[vid] += q

    transfers = [
        {
            "voucher": vid,
            "class": cls,
            "hours": fenc(q),
            "teacher": next(v.teacher for v in inp.vouchers if v.serial == vid),
        }
        for (vid, cls), q in sorted(
            allocations.items(),
            key=lambda kv: (kv[0][0], inp.class_order.index(kv[0][1])),
        )
    ]
    leftovers = {
        v.serial: fenc(v.total - used_per_v[v.serial])
        for v in sorted(inp.vouchers, key=lambda v: v.serial)
    }
    class_lines = []
    for c in inp.class_order:
        line = {
            "class": c,
            "outage_hours": fenc(caps[c]),
            "received": fenc(lp_levels[c]),
            "filled": lp_levels[c] == caps[c],
        }
        line["why_not_more"] = (
            "该班停课数已补足" if line["filled"]
            else "见分层卡住证据：可用券容量在当前水位分尽")
        class_lines.append(line)

    return {
        "season": inp.season,
        "class_order": list(inp.class_order),
        "class_received": {c: fenc(lp_levels[c]) for c in inp.class_order},
        "received_vector_sorted": [
            fenc(q) for q in sorted(lp_levels.values())
        ],
        "transfers": transfers,
        "voucher_leftover": leftovers,
        "class_lines": class_lines,
        "flow_method": {"rounds": flow_res["rounds"]},
        "lp_method": {"layers": lp_res["layers"]},
        "cross_check": {
            "levels_match": True,
            "flow_levels": {c: fenc(flow_levels[c]) for c in inp.class_order},
            "lp_levels": {c: fenc(lp_levels[c]) for c in inp.class_order},
            "constraint_violations": [],
        },
    }


# ---------------------------------------------------------------- 内账/回执
class ClearingLedger:
    """清算内账：落盘 JSON，季别状态、挂账、补件、办结回执幂等可追溯。"""

    def __init__(self, path: str):
        self.path = path
        self.data = {
            "seasons": {},
            "closed_receipts": [],
            "receipt_index": {},
        }
        if os.path.exists(path):
            with open(path) as fh:
                self.data = json.load(fh)

    def save(self) -> None:
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        tmp = self.path + ".tmp"
        with open(tmp, "w") as fh:
            json.dump(self.data, fh, indent=2, ensure_ascii=False,
                      default=_json_default)
        os.replace(tmp, self.path)

    def season_state(self, season: str) -> dict:
        return self.data["seasons"].setdefault(season, {
            "registration": None,
            "outage": None,
            "stage": "opened",
            "clearings": [],
            "history": [],
        })

    def record_stage(self, season: str, stage: str, note: str = "") -> None:
        st = self.season_state(season)
        st["stage"] = stage
        st["history"].append({"stage": stage, "note": note})

    def close_receipt(self, season: str, result: dict) -> dict:
        """办结：同一季重复送办结回执只认第一次，不二次占用余额。"""
        st = self.season_state(season)
        digest = hashlib.sha256(
            json.dumps(result["transfers"], sort_keys=True,
                       ensure_ascii=False).encode("utf-8")
        ).hexdigest()
        receipt_id = f"RCP-{season}-{digest[:10]}"
        if receipt_id in self.data["receipt_index"]:
            return {
                "receipt_id": receipt_id,
                "duplicate": True,
                "note": "同一份办结回执已受理，未二次占用券额",
            }
        payload = {
            "receipt_id": receipt_id,
            "season": season,
            "transfers": result["transfers"],
            "class_received": result["class_received"],
            "voucher_leftover": result["voucher_leftover"],
        }
        self.data["closed_receipts"].append(payload)
        self.data["receipt_index"][receipt_id] = True
        st["stage"] = "closed"
        st["receipt"] = payload
        self.save()
        return {"receipt_id": receipt_id, "duplicate": False, **payload}


def _json_default(obj):
    if isinstance(obj, Fraction):
        return fenc(obj)
    raise TypeError(f"不可序列化类型 {type(obj)}")
