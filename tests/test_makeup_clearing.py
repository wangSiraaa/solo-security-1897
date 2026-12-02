"""补课券清算窗口回归（离线、纯标准库）。

运行：python3 tests/test_makeup_clearing.py
覆盖：
  - 题面三算例（基准 / 换班别反事实 / 北班半刻）的逐班实得与逐券划拨；
  - 碎片重建、多站同号去重、字段冲突、目录核对、替代作废、挂账补件；
  - 验过空目录清零、未验目录不结清、停课章重复去重、回执幂等；
  - 200 个随机有理实例：流网注水与分层 LP 的班实得向量严格一致，
    且两套划拨都满足券面/停课额/适用班别全部硬约束，并通过 leximin 最优性探测。
"""
import json
import os
import random
import subprocess
import sys
from fractions import Fraction

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))

from voucher_model import (  # noqa: E402
    F, Voucher, VoucherFragment, SeasonCatalog, CatalogEntry,
    OutageSeal, rebuild_voucher, fenc,
)
from voucher_registry import RegistrationDesk, OutageDesk  # noqa: E402
from rational_flow import WaterFill, lower_bound_flow  # noqa: E402
from rational_lp import LeximinLP  # noqa: E402
from clearing import ClearingInput, clear_season, ClearingLedger, _validate_flows  # noqa: E402

ORDER = ("东", "西", "北")


def _basic_setup():
    vouchers = [
        Voucher("师甲", "S", "V1", ("东",), F(4)),
        Voucher("师乙", "S", "V2", ("东", "西", "北"), F(2)),
    ]
    caps = {c: F(4) for c in ORDER}
    return vouchers, caps


def test_three_headline_cases() -> None:
    # 1) 基准
    vouchers, caps = _basic_setup()
    r = clear_season(ClearingInput("S", ORDER, vouchers), caps)
    assert r["class_received"] == {"东": "4", "西": "1", "北": "1"}
    assert {(t["voucher"], t["class"]): t["hours"] for t in r["transfers"]} == {
        ("V1", "东"): "4", ("V2", "西"): "1", ("V2", "北"): "1"}
    assert all(v == "0" for v in r["voucher_leftover"].values())

    # 2) 第一张券准给东、西 → 三班各 2
    vouchers2 = [
        Voucher("师甲", "S", "V1", ("东", "西"), F(4)),
        Voucher("师乙", "S", "V2", ("东", "西", "北"), F(2)),
    ]
    r2 = clear_season(ClearingInput("S", ORDER, vouchers2), caps)
    assert r2["class_received"] == {"东": "2", "西": "2", "北": "2"}

    # 3) 北班只停半刻 → 东4 西3/2 北1/2
    caps3 = {"东": F(4), "西": F(4), "北": F(1, 2)}
    r3 = clear_season(ClearingInput("S", ORDER, vouchers), caps3)
    assert r3["class_received"] == {"东": "4", "西": "3/2", "北": "1/2"}
    print("题面三算例通过")


def test_rebuild_and_dedup() -> None:
    ident = ("S", "V1")
    frags = [
        VoucherFragment("师甲", "S", "V1", None, None, "东站", "a"),
        VoucherFragment(None, None, None, ("东", "西"), None, "西站", "b"),
        VoucherFragment(None, None, None, ("东", "西"), F(3), "北站", "c"),
        VoucherFragment(None, None, None, ("东", "西"), F(3), "北站", "c2"),
    ]
    v, notes = rebuild_voucher(ident, frags)
    assert v and v.total == 3 and v.classes == ("东", "西")
    assert len(notes) == 1 and "3 站" in notes[0]

    # 字段冲突必须失败
    bad = frags + [VoucherFragment(None, None, None, ("北",), F(3), "z", "d")]
    v2, problems = rebuild_voucher(ident, bad)
    assert v2 is None and any("冲突" in p for p in problems)

    # 非正总额拒收
    v3, p3 = rebuild_voucher(ident, [
        VoucherFragment("t", "S", "V1", ("东",), F(0), "x", "e")])
    assert v3 is None and any("正有理数" in p for p in p3)
    print("碎片重建/多站去重/冲突校验通过")


def _catalog(season, entries, verified=True, empty=False):
    return SeasonCatalog(season, {e.voucher.identity: e for e in entries},
                         verified=verified, is_empty=empty)


def test_registration_replacement_and_hold() -> None:
    season = "S2"
    cat = _catalog(season, [
        CatalogEntry(Voucher("甲", season, "V1", ("东", "西", "北"), F(3))),
        CatalogEntry(Voucher("乙", season, "V2", ("西", "北"), F(2)),
                     pending_replacement_serial="V3"),
        CatalogEntry(Voucher("乙", season, "V3", ("东", "西", "北"), F(2)),
                     replaces=(season, "V2")),
    ])
    desk = RegistrationDesk(season)
    desk.attach_catalog(cat)
    # V1 两站同号
    for st in ("东站", "西站"):
        desk.accept_fragment(VoucherFragment(
            "甲", season, "V1", ("东", "西", "北"), F(3), st, "x"))
    desk.accept_fragment(VoucherFragment(
        "乙", season, "V2", ("西", "北"), F(2), "西站", "y"))
    desk.accept_fragment(VoucherFragment(
        "乙", season, "V3", None, None, "北站", "z"))   # V3 缺片
    desk.settle_registration()
    pend = {p.identity[1]: p.reason for p in desk.pending.values()}
    assert "V2" in pend and pend["V2"] == "awaiting_replacement"
    assert "V3" in pend and pend["V3"] == "incomplete_fragments"
    assert [v.serial for v in desk.active_vouchers()] == ["V1"]

    # 补件到齐
    desk.accept_fragment(VoucherFragment(
        "乙", season, "V3", ("东", "西", "北"), F(2), "北站", "z2"))
    desk.settle_registration()
    serials = {v.serial for v in desk.active_vouchers()}
    assert serials == {"V1", "V3"}
    assert desk.registered[(season, "V2")].superseded
    print("挂账/补件/替代作废通过")


def test_empty_and_unverified_catalog() -> None:
    season = "SE"
    empty_cat = _catalog(season, [], empty=True)
    d1 = RegistrationDesk(season)
    d1.attach_catalog(empty_cat)
    d1.accept_fragment(VoucherFragment("丙", season, "VX", ("东",), F(1), "东", "a"))
    d1.settle_registration()
    assert d1.active_vouchers() == [] and d1.rejected

    d2 = RegistrationDesk("SN")
    d2.attach_catalog(_catalog("SN", [
        CatalogEntry(Voucher("甲", "SN", "V1", ("东",), F(1)))], verified=False))
    d2.accept_fragment(VoucherFragment("甲", "SN", "V1", ("东",), F(1), "东", "a"))
    d2.settle_registration()
    assert d2.active_vouchers() == []
    assert any(p.reason == "catalog_missing_or_unverified"
               for p in d2.pending.values())
    print("空目录清零 / 未验目录不结清通过")


def test_outage_dedup_and_receipt_idempotent() -> None:
    od = OutageDesk("S", ORDER)
    for i in range(3):
        od.accept(OutageSeal("S", "北", F(1, 3), "N1", "北"))
    od.accept(OutageSeal("S", "北", F(2, 3), "N2", "北"))
    assert od.class_hours()["北"] == F(1)
    assert od.duplicates == ["N1", "N1"]

    vouchers, caps = _basic_setup()
    res = clear_season(ClearingInput("S", ORDER, vouchers), caps)
    ledger = ClearingLedger(os.path.join(ROOT, "outputs", "test_ledger.json"))
    r1 = ledger.close_receipt("S", res)
    r2 = ledger.close_receipt("S", res)
    assert not r1["duplicate"] and r2["duplicate"]
    os.remove(os.path.join(ROOT, "outputs", "test_ledger.json"))
    print("停课章去重 / 回执幂等通过")


def test_random_cross_check() -> None:
    random.seed(2026)
    all_classes = ["C1", "C2", "C3", "C4"]
    for trial in range(200):
        ncls = random.randint(1, 4)
        order = tuple(all_classes[:ncls])
        nv = random.randint(1, 5)
        vt, elig = {}, {}
        for k in range(nv):
            vid = f"V{k}"
            kc = random.randint(1, ncls)
            elig[vid] = tuple(random.sample(order, kc))
            vt[vid] = F(random.randint(1, 7), random.randint(1, 4))
        caps = {c: F(random.randint(1, 6), random.randint(1, 3)) for c in order}

        flow = WaterFill(vt, elig, caps, order).run()
        lp = LeximinLP(vt, elig, caps, order).run()
        fl = {c: flow["levels"][c] for c in order}
        ll = {c: lp["levels"][c] for c in order}
        assert fl == ll, (trial, fl, ll)

        vobjs = [Voucher("t", "S", v, elig[v], vt[v]) for v in vt]
        p1 = _validate_flows(vobjs, order, caps, flow["allocations"], fl)
        p2 = _validate_flows(vobjs, order, caps, lp["allocations"], ll)
        assert not p1 and not p2, (trial, p1, p2)

        # leximin 最优性：把最小实得班再抬高（其余维持），必然不可行
        sorted_got = sorted(ll.values())
        mn = sorted_got[0]
        if mn < max(caps.values()):
            target_cls = min(order, key=lambda c: ll[c])
            # 用 LP 加约束验证：目标班 > 其当前值在固定其他班当前值下不可行
            base = LeximinLP(vt, elig, caps, order)
            for c in order:
                base._fix_class(c, ll[c])
            expr = base._class_expr(target_cls)
            base._add([-a for a in expr], -(ll[target_cls] + F(1, 10 ** 9)),
                      {"kind": "probe"})
            st, _, _ = base._solve([F(0)] * (base.n + 1))
            assert st == "infeasible", (trial, target_cls, ll)
    print("200 随机有理实例：双核法一致 + 约束合规 + leximin 最优性通过")


def test_driver_end_to_end() -> None:
    r = subprocess.run([sys.executable, os.path.join(ROOT, "src", "makeup_clearing.py")],
                       cwd=ROOT, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    report = json.load(open(os.path.join(ROOT, "outputs", "makeup_report.json")))
    assert report["S2026Q1"]["clearing"]["class_received"] == \
        {"东": "4", "西": "1", "北": "1"}
    assert report["S2026Q2"]["stage_b"]["clearing"]["class_received"] == \
        {"东": "2", "西": "2", "北": "1"}
    ledger = json.load(open(os.path.join(ROOT, "outputs", "makeup_ledger.json")))
    # 季1 回执重放被标记 duplicate，未二次占用
    s1 = report["S2026Q1"]["clearing"]["receipt"]
    assert s1["first"]["receipt_id"] == s1["replay"]["receipt_id"]
    assert s1["replay"]["duplicate"] is True
    print("端到端驱动 + 落盘内账通过")


if __name__ == "__main__":
    test_three_headline_cases()
    test_rebuild_and_dedup()
    test_registration_replacement_and_hold()
    test_empty_and_unverified_catalog()
    test_outage_dedup_and_receipt_idempotent()
    test_random_cross_check()
    test_driver_end_to_end()
    print("全部补课券清算回归通过")
