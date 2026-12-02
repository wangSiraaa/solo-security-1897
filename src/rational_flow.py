"""有理容量流网与逐层公平注水（纯标准库，Fraction 精确运算）。

两种核法之一（题目“核法一”）：
  券 -> 可用班别 构成二分容量网，源到券的容量 = 券面总刻数，班到汇的容量
  = 班级停课数。注水时把尚未封顶的班统一抬高同一截水位 δ，已冻结班用
  “下界=上界=既定量”的边固定；用带容量下界的可行流判断某水位是否可兑现。
  每层的临界水位只可能出现在：某班停课额封顶，或某子集班级的可用券容量
  被吃尽。逐候选裁决，分数精确，不做二分、不引浮点容差。
  冻结后从最小割/紧子集读出卡住证据，直到全部班冻结。
"""
from __future__ import annotations

from itertools import combinations
from fractions import Fraction
from typing import Dict, List, Optional, Sequence, Set, Tuple

F = Fraction


def fenc(q: Fraction) -> str:
    return str(q.numerator) if q.denominator == 1 else f"{q.numerator}/{q.denominator}"


SRC = "S"
SNK = "T"
SS = "S*"      # 下界可行流的超源/超汇
TT = "T*"
BIG = F(10 ** 18)


class Edge:
    __slots__ = ("u", "v", "cap", "rev", "eid", "lower")

    def __init__(self, u: str, v: str, cap: Fraction,
                 rev: int, eid: int, lower: Fraction = F(0)):
        self.u = u
        self.v = v
        self.cap = cap
        self.rev = rev
        self.eid = eid
        self.lower = lower


class Dinic:
    def __init__(self, nodes: Sequence[str]):
        self.nodes = list(nodes)
        self.g: Dict[str, List[Edge]] = {n: [] for n in nodes}
        self.originals: List[Tuple[str, str, Fraction, Fraction]] = []

    def add_edge(self, u: str, v: str, upper: Fraction,
                 lower: Fraction = F(0)) -> int:
        eid = len(self.originals)
        self.originals.append((u, v, lower, upper))
        fwd = Edge(u, v, upper - lower, len(self.g[v]), eid, lower)
        bak = Edge(v, u, F(0), len(self.g[u]), -1, F(0))
        self.g[u].append(fwd)
        self.g[v].append(bak)
        return eid

    def _bfs(self, s: str, t: str) -> Optional[Dict[str, int]]:
        level = {s: 0}
        queue = [s]
        head = 0
        while head < len(queue):
            u = queue[head]
            head += 1
            for e in self.g[u]:
                if e.cap > 0 and e.v not in level:
                    level[e.v] = level[u] + 1
                    queue.append(e.v)
        return level if t in level else None

    def _dfs(self, u: str, t: str, pushed: Fraction,
             level: Dict[str, int], it: Dict[str, int]) -> Fraction:
        if u == t:
            return pushed
        while it[u] < len(self.g[u]):
            e = self.g[u][it[u]]
            if e.cap > 0 and level.get(e.v, -1) == level[u] + 1:
                d = self._dfs(e.v, t, min(pushed, e.cap), level, it)
                if d > 0:
                    e.cap -= d
                    self.g[e.v][e.rev].cap += d
                    return d
            it[u] += 1
        return F(0)

    def max_flow(self, s: str, t: str) -> Fraction:
        flow = F(0)
        while True:
            level = self._bfs(s, t)
            if level is None:
                return flow
            it = {n: 0 for n in self.nodes}
            while True:
                pushed = self._dfs(s, t, BIG, level, it)
                if pushed == 0:
                    break
                flow += pushed

    def reachable_from(self, s: str) -> Set[str]:
        seen = {s}
        queue = [s]
        head = 0
        while head < len(queue):
            u = queue[head]
            head += 1
            for e in self.g[u]:
                if e.cap > 0 and e.v not in seen:
                    seen.add(e.v)
                    queue.append(e.v)
        return seen


def lower_bound_flow(
    nodes: Sequence[str],
    edges: Sequence[Tuple[str, str, Fraction, Fraction]],
    maximize: bool = False,
) -> Tuple[bool, Dict[int, Fraction], Set[str], List[Tuple[str, str, Fraction, Fraction]]]:
    """带容量下界的可行流。

    edges 每项 (u, v, lower, upper)，要求 0 <= lower <= upper。
    标准变换：balance[v] = Σ入下界 - Σ出下界；
      balance>0 由超源 SS 补入，balance<0 向超汇 TT 排出，
      再跑 SS->TT 最大流，需求全满足即可行。
    返回 (可行?, 原始边 eid -> 实际流量, SS 残量可达集, 原始边表)。
    """
    all_nodes = sorted(set(nodes) | {SS, TT})
    dinic = Dinic(all_nodes)
    balance: Dict[str, Fraction] = {n: F(0) for n in all_nodes}
    for u, v, lo, hi in edges:
        if not (F(0) <= lo <= hi):
            raise ValueError(f"非法容量区间 [{lo}, {hi}] on {u}->{v}")
        dinic.add_edge(u, v, hi, lo)
        balance[u] -= lo
        balance[v] += lo
    # T->S 无限回流：把“带源汇的可行流”转成循环流，下界流量才能经网络回补
    return_eid = None
    if SRC in balance and SNK in balance:
        return_eid = dinic.add_edge(SNK, SRC, BIG)

    need = F(0)
    for n in sorted(all_nodes):
        bal = balance[n]
        if bal > 0:
            dinic.add_edge(SS, n, bal)
            need += bal
        elif bal < 0:
            dinic.add_edge(n, TT, -bal)

    got = dinic.max_flow(SS, TT)
    feasible = got == need
    if feasible and maximize:
        # 撤掉 T->S 回流边（正、反边残量都置零），再在残量网推 S->T 最大流，
        # 否则回流边会让增广在 S/T 间循环、无法把松弛上界真正填满。
        if return_eid is not None:
            for u in dinic.nodes:
                for e in dinic.g[u]:
                    if e.eid == return_eid:
                        e.cap = F(0)
                    elif e.eid < 0 and dinic.g[e.v][e.rev].eid == return_eid:
                        e.cap = F(0)
        dinic.max_flow(SRC, SNK)
    flows: Dict[int, Fraction] = {}
    if feasible:
        for u in dinic.nodes:
            for e in dinic.g[u]:
                if e.eid >= 0:
                    _, _, lo0, hi0 = dinic.originals[e.eid]
                    flows[e.eid] = lo0 + (hi0 - lo0 - e.cap)
    reach = dinic.reachable_from(SS) if feasible else set()
    return feasible, flows, reach, list(dinic.originals)


# ---------------------------------------------------------------- 公平注水
class WaterFill:
    """对 (券, 班别, 停课额) 做 leximin 公平注水。"""

    def __init__(
        self,
        vouchers: Dict[str, Fraction],
        eligibility: Dict[str, Tuple[str, ...]],
        caps: Dict[str, Fraction],
        class_order: Tuple[str, ...],
    ):
        self.vouchers = dict(vouchers)
        self.eligibility = {k: tuple(v) for k, v in eligibility.items()}
        self.caps = dict(caps)
        self.class_order = tuple(class_order)
        self.levels: Dict[str, Fraction] = {c: F(0) for c in class_order}
        self.frozen: Set[str] = set()
        self.rounds: List[dict] = []
        self.allocations: Dict[Tuple[str, str], Fraction] = {}

    def _edges(self, targets: Dict[str, Fraction]):
        """目标班量 targets：冻结班固定，活动班给到各自目标。

        班级节点串联拆分：券边进入 C:c，经容量边 C:c -> CO:c（上界=停课数），
        再由 CO:c -> T 的下界=上界=目标量保证“目标必须恰好兑现”。
        """
        nodes = [SRC, SNK] + [f"V:{v}" for v in self.vouchers]
        for c in self.class_order:
            nodes += [f"C:{c}", f"CO:{c}"]
        edges: List[Tuple[str, str, Fraction, Fraction]] = []
        for vid, total in self.vouchers.items():
            edges.append((SRC, f"V:{vid}", F(0), total))
        for vid, classes in self.eligibility.items():
            for c in classes:
                edges.append((f"V:{vid}", f"C:{c}", F(0), BIG))
        for c in self.class_order:
            tgt = targets[c]
            # 容量边对所有班都保留：冻结班同样不得超过其停课数。
            edges.append((f"C:{c}", f"CO:{c}", F(0), self.caps[c]))
            edges.append((f"CO:{c}", SNK, tgt, tgt))
        return nodes, edges

    def _feasible(self, targets):
        nodes, edges = self._edges(targets)
        return lower_bound_flow(nodes, edges)

    def _subset_capacity(self, subset: Tuple[str, ...], level: Fraction) -> Fraction:
        """冻结班固定、子集外活动班固定在本层水位时，子集 A 能获得的最大总量。

        用一次 S->T 最大流求得，结果只取决于网络容量，与具体流分解无关：
          - 冻结班、子集外活动班：汇边下界=上界=既定量；
          - 子集内活动班：汇边下界=本层水位、上界=各自停课额，尽量多收。
        返回子集汇边的总通过量。
        """
        subset_set = set(subset)
        nodes = [SRC, SNK] + [f"V:{v}" for v in self.vouchers]
        for c in self.class_order:
            nodes += [f"C:{c}", f"CO:{c}"]
        edges: List[Tuple[str, str, Fraction, Fraction]] = []
        for vid, total in self.vouchers.items():
            edges.append((SRC, f"V:{vid}", F(0), total))
        for vid, classes in self.eligibility.items():
            for c in classes:
                edges.append((f"V:{vid}", f"C:{c}", F(0), BIG))
        for c in self.class_order:
            edges.append((f"C:{c}", f"CO:{c}", F(0), self.caps[c]))
            if c in subset_set:
                edges.append((f"CO:{c}", SNK, level, BIG))
            else:
                fixed = self.levels[c]
                edges.append((f"CO:{c}", SNK, fixed, fixed))
        ok, flows, _, orig = lower_bound_flow(nodes, edges, maximize=True)
        assert ok
        total = F(0)
        for eid, (u, v, lo, hi) in enumerate(orig):
            if v == SNK and u.startswith("CO:") and u[3:] in subset_set:
                total += flows.get(eid, F(0))
        return total

    def _candidate_levels(self, active: List[str], level: Fraction) -> List[Fraction]:
        """本层活动班统一目标水位 t 的全部临界点（绝对值，分解无关）。

        对每个活动班子集 A 求其最大可获总量 cap(A)（一次最大流），则 A 的统一
        水位临界为 cap(A)/|A|；再并入各班停课额与逐班最大可达量。所有量均为
        精确分数，公共水位的可行性最终仍由 _feasible 严格裁决。
        """
        cands: Set[Fraction] = set(self.caps[c] for c in active)
        for r in range(1, len(active) + 1):
            for subset in combinations(sorted(active), r):
                cap_a = self._subset_capacity(subset, level)
                base = sum((min(level, self.caps[c]) for c in subset), F(0))
                # cap(A) 已含本层水位下的既定量；临界水位 = 当前 + 可再分摊空间
                if cap_a >= base:
                    cands.add(level + (cap_a - base) / len(subset))
        cur = min(self.levels[c] for c in active)
        return sorted(t for t in cands if t > cur)

    def _targets(self, active: List[str], level: Fraction) -> Dict[str, Fraction]:
        targets = dict(self.levels)
        for c in active:
            targets[c] = min(level, self.caps[c])
        return targets

    def _max_reachable(self, active: List[str], level: Fraction) -> Dict[str, Fraction]:
        """每个活动班在“其余活动班与冻结班都钉在本层水位”时单独能达到的最大量。

        这正是 leximin 同层冻结判据：若某班连单独再抬一点都做不到（可达量仍为
        本层水位），它就在本层被券容量锁死；能抬高的班进入下一层。逐班各跑一次
        带下界的 S->T 最大流，全部精确分数。
        """
        out: Dict[str, Fraction] = {}
        active_set = set(active)
        for target in active:
            nodes = [SRC, SNK] + [f"V:{v}" for v in self.vouchers]
            for c in self.class_order:
                nodes += [f"C:{c}", f"CO:{c}"]
            edges: List[Tuple[str, str, Fraction, Fraction]] = []
            for vid, total in self.vouchers.items():
                edges.append((SRC, f"V:{vid}", F(0), total))
            for vid, classes in self.eligibility.items():
                for c in classes:
                    edges.append((f"V:{vid}", f"C:{c}", F(0), BIG))
            for c in self.class_order:
                edges.append((f"C:{c}", f"CO:{c}", F(0), self.caps[c]))
                if c == target:
                    edges.append((f"CO:{c}", SNK, level, BIG))
                else:
                    fixed = self.levels[c] if c not in active_set else min(level, self.caps[c])
                    edges.append((f"CO:{c}", SNK, fixed, fixed))
            ok, flows, _, orig = lower_bound_flow(nodes, edges, maximize=True)
            assert ok
            got = F(0)
            for eid, (u, v, lo, hi) in enumerate(orig):
                if u == f"CO:{target}" and v == SNK:
                    got = flows.get(eid, F(0))
            out[target] = min(got, self.caps[target])
        return out

    def _voucher_used(self, flows: Dict[int, Fraction], edges,
                      vid: str) -> Fraction:
        total = F(0)
        for eid, (u, v, lo, hi) in enumerate(edges):
            if u == f"V:{vid}" and v.startswith("C:"):
                total += flows.get(eid, F(0))
        return total

    def _tight_evidence(self, active: List[str], level: Fraction,
                        flows: Dict[int, Fraction], edges, reach: Set[str],
                        capped: List[str], locked: List[str]) -> List[dict]:
        out: List[dict] = []
        # 1) 停课额补足的班：列出其停课数与已占时数
        for c in capped:
            out.append({
                "kind": "class_cap_full",
                "class": c,
                "outage_hours": fenc(self.caps[c]),
                "occupied": fenc(self.levels[c]),
                "note": "该班停课数已补足，不能再收",
            })
        # 2) 被券容量锁死的班：给出其可用券合计、当前已占与残余
        if locked:
            elig = {c: [v for v in self.vouchers if c in self.eligibility[v]]
                    for c in locked}
            vids = tuple(sorted({v for vs in elig.values() for v in vs}))
            residual = {v: self.vouchers[v] - self._voucher_used(flows, edges, v)
                        for v in vids}
            frozen_share = F(0)
            for eid, (u, v, lo, hi) in enumerate(edges):
                if u.startswith("V:") and v.startswith("C:"):
                    vid, cls = u[2:], v[2:]
                    if vid in vids and cls in self.frozen:
                        frozen_share += flows.get(eid, F(0))
            out.append({
                "kind": "voucher_capacity_tight",
                "classes": list(locked),
                "vouchers": [
                    {"voucher": v, "total": fenc(self.vouchers[v]),
                     "eligible_classes": list(self.eligibility[v]),
                     "residual": fenc(residual[v])}
                    for v in vids
                ],
                "available_total": fenc(sum((self.vouchers[v] for v in vids), F(0))),
                "occupied_by_frozen_classes": fenc(frozen_share),
                "residual_total": fenc(sum((residual[v] for v in vids), F(0))),
                "demand_at_level": fenc(
                    sum((min(level, self.caps[c]) for c in locked), F(0))),
                "note": "探针证明这些班再抬高即不可行：可用券已在当前水位分尽",
            })
        return out

    def run(self) -> dict:
        if not self.class_order:
            return {"levels": {}, "rounds": [], "allocations": {}}
        while len(self.frozen) < len(self.class_order):
            active = [c for c in self.class_order if c not in self.frozen]
            # 活动班在进入本层时处于同一水位（leximin 同层性质）
            cur = min(self.levels[c] for c in active)
            assert all(self.levels[c] == cur for c in active)

            best_t, best_pack = cur, None
            # 临界点 = 子集最大容量候选 ∪ 各班停课额 ∪ 逐班最大可达量。
            # 都为精确分数且分解无关；公共统一水位天花板必落其中，由可行流裁决。
            reachable = self._max_reachable(active, cur)
            cand = set(self._candidate_levels(active, cur))
            cand.update(self.caps[c] for c in active)
            cand.update(reachable.values())
            for t in sorted(x for x in cand if x > cur):
                targets = dict(self.levels)
                for c in active:
                    targets[c] = t
                ok, flows, reach, edges = self._feasible(targets)
                if ok and t > best_t:
                    best_t, best_pack = t, (flows, reach, edges)
            if best_pack is None:
                ok, flows, reach, edges = self._feasible(dict(self.levels))
                assert ok
                best_t, best_pack = cur, (flows, reach, edges)
            # 取一张满足本层目标的可行流（下界=上界=目标），作为证据与终局划拨
            targets = self._targets(active, best_t)
            ok, flows, reach, edges = self._feasible(targets)
            assert ok
            for c in active:
                self.levels[c] = min(best_t, self.caps[c])

            # 在本层水位上重算逐班可达量：可达量仍等于本层水位即被券容量锁死。
            reachable = self._max_reachable(active, best_t)
            capped = [c for c in active if self.caps[c] <= best_t]
            locked = [c for c in active
                      if c not in capped and reachable[c] <= best_t]
            newly = sorted(capped + locked)
            if not newly:
                newly = list(active)           # 券面整体耗尽，余量班一并固定
            evidence = self._tight_evidence(
                active, best_t, flows, edges, reach, capped, locked)
            self.rounds.append({
                "water_level": fenc(best_t),
                "increment": fenc(best_t - cur),
                "active_before": list(active),
                "frozen_now": list(newly),
                "levels_after": {c: fenc(self.levels[c]) for c in self.class_order},
                "bottlenecks": evidence,
            })
            self.frozen.update(newly)

        targets = dict(self.levels)
        ok, flows, _, edges = self._feasible(targets)
        assert ok
        id_of = {(u, v): eid for eid, (u, v, lo, hi) in enumerate(edges)}
        for vid in self.vouchers:
            for c in self.eligibility[vid]:
                q = flows.get(id_of[(f"V:{vid}", f"C:{c}")], F(0))
                if q != 0:
                    self.allocations[(vid, c)] = q
        return {
            "levels": dict(self.levels),
            "rounds": self.rounds,
            "allocations": dict(self.allocations),
        }
