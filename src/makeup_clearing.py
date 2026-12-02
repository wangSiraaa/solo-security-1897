"""补课券清算窗口主驱动（离线、纯标准库）。

复跑：python3 src/makeup_clearing.py
依次处理：
  S2026Q1   ：题面基准（4 刻只给东 + 2 刻三班通用）→ 东4/西1/北1
  S2026Q1R  ：第一张券完整验为东、西两班 → 三班各 2
  S2026Q1H  ：北班只停半刻 → 东4/西1.5/北0.5
  S2026Q2   ：同号券双站去重、替代件缺片挂账，补件后再结算（含 1/3、2/3 分数章）
  S2026Q3*  ：验过空目录清零 / 未验目录不结清
内账落 outputs/makeup_ledger.json，逐季明细落 outputs/makeup_report.json。
"""
from __future__ import annotations

import json
import os
import sys
from fractions import Fraction

sys.path.insert(0, os.path.dirname(__file__))

from voucher_model import (  # noqa: E402
    F, VoucherFragment, SeasonCatalog, OutageSeal, fdec, fenc,
)
from voucher_registry import RegistrationDesk, OutageDesk  # noqa: E402
from clearing import ClearingInput, clear_season, ClearingLedger  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
IN = os.path.join(ROOT, "inputs")
OUT = os.path.join(ROOT, "outputs")
F = Fraction


def _load(name: str) -> dict:
    with open(os.path.join(IN, name)) as fh:
        return json.load(fh)


def _build_registration(cfg: dict) -> RegistrationDesk:
    desk = RegistrationDesk(cfg["season"])
    desk.attach_catalog(SeasonCatalog.from_dict(cfg["catalog"]))
    for raw in cfg.get("fragments", []):
        desk.accept_fragment(VoucherFragment.from_dict(raw))
    desk.settle_registration()
    return desk


def _build_outage(cfg: dict, class_order, extra=None) -> OutageDesk:
    od = OutageDesk(cfg["season"], tuple(class_order))
    for raw in cfg.get("outage_seals", []):
        od.accept(OutageSeal.from_dict(raw))
    for raw in extra or []:
        od.accept(OutageSeal.from_dict(raw))
    return od


def _run_clear(season: str, class_order, vouchers, caps) -> dict:
    inp = ClearingInput(season=season, class_order=tuple(class_order),
                        vouchers=vouchers)
    return clear_season(inp, caps)


def _print_result(title: str, cfg: dict, result: dict) -> None:
    print(f"\n=== {title}（{cfg['season']}）===")
    if "expect" in cfg:
        got = result["class_received"]
        ok = all(got[k] == v for k, v in cfg["expect"].items())
        print("  期望", cfg["expect"], " 实得", got, " =>", "通过" if ok else "不符")
    print("  班实得（按班号）:",
          " ".join(f"{c}={result['class_received'][c]}"
                   for c in result["class_order"]))
    print("  排序实得向量:", result["received_vector_sorted"])
    for tr in result["transfers"]:
        print(f"    划拨 {tr['voucher']}({tr['teacher']}) -> {tr['class']} : {tr['hours']} 刻")
    print("  券未用余额:", result["voucher_leftover"])
    for line in result["class_lines"]:
        print(f"    {line['class']}: 停课 {line['outage_hours']} / 实得 {line['received']}"
              f" / {'已补足' if line['filled'] else '未补足'} — {line['why_not_more']}")
    rnd = result["flow_method"]["rounds"][-1]
    print("  末层水位", rnd["water_level"], "卡住证据:")
    for b in rnd["bottlenecks"]:
        if b["kind"] == "class_cap_full":
            print(f"    - {b['class']} 班停课额满（{b['occupied']}/{b['outage_hours']}）")
        else:
            print(f"    - 班组 {b['classes']} 的可用券合计 {b['available_total']} "
                  f"已在水位需求 {b['demand_at_level']} 分尽")


def main() -> None:
    os.makedirs(OUT, exist_ok=True)
    ledger = ClearingLedger(os.path.join(OUT, "makeup_ledger.json"))
    report = {}

    # ---------- 季 1 基准 ----------
    cfg1 = _load("makeup_s1_basic.json")
    reg1 = _build_registration(cfg1)
    od1 = _build_outage(cfg1, cfg1["class_order"])
    res1 = _run_clear(cfg1["season"], cfg1["class_order"],
                      reg1.active_vouchers(), od1.class_hours())
    ledger.season_state(cfg1["season"]).update({
        "registration": reg1._status(), "outage": od1.status()})
    ledger.record_stage(cfg1["season"], "cleared", "基准季清算完成")
    rcp1 = ledger.close_receipt(cfg1["season"], res1)
    rcp1_dup = ledger.close_receipt(cfg1["season"], res1)     # 重放：必须幂等
    res1["receipt"] = {"first": rcp1, "replay": rcp1_dup}
    report[cfg1["season"]] = {"registration": reg1._status(),
                              "outage": od1.status(), "clearing": res1}
    _print_result("季1 基准", cfg1, res1)

    # ---------- 季 1R 反事实：换适用班别，沿用同一流网结构重算 ----------
    cfg1r = _load("makeup_s1_reclass.json")
    reg1r = _build_registration(cfg1r)
    od1r = _build_outage(cfg1r, cfg1r["class_order"])
    res1r = _run_clear(cfg1r["season"], cfg1r["class_order"],
                       reg1r.active_vouchers(), od1r.class_hours())
    ledger.season_state(cfg1r["season"]).update({
        "registration": reg1r._status(), "outage": od1r.status()})
    ledger.record_stage(cfg1r["season"], "cleared", "仅换 V1 适用班别，重算最优分配")
    ledger.close_receipt(cfg1r["season"], res1r)
    report[cfg1r["season"]] = {"registration": reg1r._status(),
                               "outage": od1r.status(), "clearing": res1r}
    _print_result("季1R 换班别反事实", cfg1r, res1r)

    # ---------- 季 1H 北班半刻 ----------
    cfg1h = _load("makeup_s1_half.json")
    reg1h = _build_registration(cfg1h)
    od1h = _build_outage(cfg1h, cfg1h["class_order"])
    res1h = _run_clear(cfg1h["season"], cfg1h["class_order"],
                       reg1h.active_vouchers(), od1h.class_hours())
    ledger.season_state(cfg1h["season"]).update({
        "registration": reg1h._status(), "outage": od1h.status()})
    ledger.record_stage(cfg1h["season"], "cleared", "北班停课 1/2 刻")
    ledger.close_receipt(cfg1h["season"], res1h)
    report[cfg1h["season"]] = {"registration": reg1h._status(),
                               "outage": od1h.status(), "clearing": res1h}
    _print_result("季1H 北班半刻", cfg1h, res1h)

    # ---------- 季 2 阶段A：挂账 ----------
    cfg2 = _load("makeup_s2_pending.json")
    reg2 = _build_registration(cfg2)
    od2 = _build_outage(cfg2, cfg2["class_order"])
    st2 = ledger.season_state(cfg2["season"])
    st2.update({"registration": reg2._status(), "outage": od2.status()})
    ledger.record_stage(cfg2["season"], "held",
                        "替代件 V3 缺片，整季挂账等补件，不结清")
    print("\n=== 季2 阶段A 挂账（%s）===" % cfg2["season"])
    print("  挂起项:", [(p["identity"], p["reason"]) for p in reg2._status()["pending"]])
    print("  已登记但暂不放行的券:",
          [v.serial for v in reg2.active_vouchers()])
    print("  停课章（含重复投递去重）:", od2.status()["class_hours"],
          " 重复章号:", od2.status()["duplicate_seal_ids"])

    # ---------- 季 2 阶段B：补件到齐再结算 ----------
    cfg2b = _load("makeup_s2_supplement.json")
    for raw in cfg2b["extra_fragments"]:
        reg2.accept_fragment(VoucherFragment.from_dict(raw))
    reg2.settle_registration()
    od2b = _build_outage(cfg2, cfg2["class_order"], cfg2b["extra_outage_seals"])
    vouchers2 = reg2.active_vouchers()
    res2 = _run_clear(cfg2["season"], cfg2["class_order"],
                      vouchers2, od2b.class_hours())
    st2.update({"registration_after_supplement": reg2._status(),
                "outage_after_supplement": od2b.status()})
    ledger.record_stage(cfg2["season"], "cleared", "V3 补件到齐，V2 作废后清算")
    rcp2 = ledger.close_receipt(cfg2["season"], res2)
    rcp2_dup = ledger.close_receipt(cfg2["season"], res2)
    res2["receipt"] = {"first": rcp2, "replay": rcp2_dup}
    report[cfg2["season"]] = {
        "stage_a": {"registration": st2["registration"], "outage": st2["outage"]},
        "stage_b": {"registration": reg2._status(),
                    "outage": od2b.status(), "clearing": res2},
    }
    _print_result("季2 阶段B 补件后", cfg2b, res2)
    print("  作废券:", [r["serial"] for r in reg2._status()["registered"]
                       if r["superseded"]])

    # ---------- 季 3：空目录清零 / 未验目录不结清 ----------
    for name, title in [
        ("makeup_s3_empty_catalog.json", "季3 验过空目录"),
        ("makeup_s3_unverified_catalog.json", "季3 未验目录"),
    ]:
        cfg3 = _load(name)
        reg3 = _build_registration(cfg3)
        od3 = _build_outage(cfg3, cfg3["class_order"])
        entry = {"registration": reg3._status(), "outage": od3.status()}
        if reg3.active_vouchers():
            res3 = _run_clear(cfg3["season"], cfg3["class_order"],
                              reg3.active_vouchers(), od3.class_hours())
            entry["clearing"] = res3
            ledger.close_receipt(cfg3["season"], res3)
        else:
            entry["clearing"] = None
            ledger.record_stage(cfg3["season"], "no_clearance",
                                "无可放行券（空目录清零或目录未验挂起）")
        report[cfg3["season"]] = entry
        print(f"\n=== {title}（{cfg3['season']}）===")
        print("  登记券数:", len(reg3.active_vouchers()),
              " 挂起:", [(p["identity"], p["reason"])
                        for p in reg3._status()["pending"]],
              " 拒收:", len(reg3._status()["rejected"]))

    ledger.save()
    with open(os.path.join(OUT, "makeup_report.json"), "w") as fh:
        json.dump(report, fh, indent=2, ensure_ascii=False, default=_default)
    print("\n清算窗口复跑完成：")
    print("  明细 -> outputs/makeup_report.json")
    print("  内账 -> outputs/makeup_ledger.json")


def _default(obj):
    if isinstance(obj, Fraction):
        return fenc(obj)
    raise TypeError(type(obj))


if __name__ == "__main__":
    main()
