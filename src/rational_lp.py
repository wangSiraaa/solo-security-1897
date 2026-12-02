"""核法二：每笔“券-班”分配一个有理变量，分层固定公平目标（纯标准库）。

变量 x_{v,c}（券 v 给班 c 的刻数，仅在适用边出现），约束：
  x >= 0；每张券 Σ_c x_{v,c} <= 券面；每个班 Σ_v x_{v,c} <= 停课数。
公平层级按“班实得从小到大”逐位最大化（leximin）：每层引入辅助变量 t，
在已固定班级为等式的前提下最大化 t，并要求所有未固定班实得 >= t；
达到水位 t* 后，把所有“上界恰为 t*”（即本层无法再高）的班固定为等式，
进入下一层。班实得总额由此唯一确定；再按登记班号次序对逐边变量做
确定性最大化，得到可复现的逐券逐班划拨（同分解内的 tie-break）。
所有系数为 Fraction，直接复用 fractional_lp 的两阶段单纯形。
"""
from __future__ import annotations

from fractions import Fraction
from typing import Dict, List, Sequence, Tuple

from fractional_lp import simplex_maximize, OPTIMAL

F = Fraction


def fenc(q: Fraction) -> str:
    return str(q.numerator) if q.denominator == 1 else f"{q.numerator}/{q.denominator}"


class LeximinLP:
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
        # 确定性变量次序：券号升序，券内按登记班号次序
        self.edges: List[Tuple[str, str]] = [
            (vid, c) for vid in sorted(self.vouchers)
            for c in self.eligibility[vid]
            if c in self.class_order
        ]
        self.index = {e: i for i, e in enumerate(self.edges)}
        self.n = len(self.edges)
        self.A: List[List[Fraction]] = []
        self.b: List[Fraction] = []
        self.tags: List[dict] = []
        self.class_targets: Dict[str, Fraction] = {}
        self.layers: List[dict] = []
        self._build_base()

    # ------------------------------------------------------------ 约束装配
    def _row(self, coeffs: Dict[int, Fraction]) -> List[Fraction]:
        row = [F(0)] * (self.n + 1)          # 最后一列留给辅助 t
        for i, a in coeffs.items():
            row[i] = a
        return row

    def _add(self, row: List[Fraction], rhs: Fraction, tag: dict) -> None:
        assert len(row) == self.n + 1
        self.A.append(row)
        self.b.append(rhs)
        self.tags.append(tag)

    def _build_base(self) -> None:
        for vid in sorted(self.vouchers):
            coeffs = {self.index[(vid, c)]: F(1)
                      for c in self.eligibility[vid] if (vid, c) in self.index}
            self._add(self._row(coeffs), self.vouchers[vid],
                      {"kind": "voucher_cap", "voucher": vid})
        for c in self.class_order:
            coeffs = {self.index[(v, c)]: F(1)
                      for v in self.vouchers if (v, c) in self.index}
            self._add(self._row(coeffs), self.caps[c],
                      {"kind": "class_cap", "class": c})

    def _class_expr(self, cls: str) -> List[Fraction]:
        return self._row({self.index[(v, cls)]: F(1)
                          for v in self.vouchers if (v, cls) in self.index})

    def _solve(self, c: Sequence[Fraction]):
        assert len(c) == self.n + 1
        return simplex_maximize(self.A, self.b, list(c))

    def _fix_class(self, cls: str, value: Fraction) -> None:
        expr = self._class_expr(cls)
        self._add(expr, value, {"kind": "fixed_class", "class": cls})
        self._add([-a for a in expr], -value,
                  {"kind": "fixed_class", "class": cls, "neg": True})
        self.class_targets[cls] = value

    def _drop_probes(self, saved: int) -> None:
        del self.A[saved:], self.b[saved:], self.tags[saved:]

    # ------------------------------------------------------------ 分层 leximin
    def run(self) -> dict:
        remaining = list(self.class_order)
        while remaining:
            saved = len(self.A)
            # y_c - t >= 0 对所有未固定班：写成 -y_c + t <= 0
            for cls in remaining:
                expr = self._class_expr(cls)
                probe = [-a for a in expr]
                probe[-1] = F(1)
                self._add(probe, F(0), {"kind": "probe_lower", "class": cls})
            c = [F(0)] * self.n + [F(1)]     # max t
            st, t_star, _ = self._solve(c)
            assert st == OPTIMAL and t_star >= 0
            self._drop_probes(saved)

            # 本层触顶班：在固定 t* 后其个体上界恰为 t*（再高就破坏 leximin）
            frozen_now: List[str] = []
            support: Dict[str, Fraction] = {}
            saved2 = len(self.A)
            for cls in remaining:
                expr = self._class_expr(cls)
                self._add([-a for a in expr], -t_star,
                          {"kind": "probe_level", "class": cls})
            for cls in remaining:
                st2, ub, _ = self._solve(self._class_expr(cls))
                assert st2 == OPTIMAL
                support[cls] = ub
                if ub == t_star:
                    frozen_now.append(cls)
            self._drop_probes(saved2)
            if not frozen_now:                 # 数值上的防御性兜底
                frozen_now = [min(remaining, key=lambda c: support[c])]
            for cls in frozen_now:
                self._fix_class(cls, t_star)
            self.layers.append({
                "water_level": fenc(t_star),
                "frozen_now": list(frozen_now),
                "support_upper_bounds": {c: fenc(v) for c, v in support.items()},
            })
            remaining = [c for c in remaining if c not in frozen_now]

        # 班实得总额已唯一；按班号次序对应的边顺序，逐边最大化固定分解
        x = [F(0)] * self.n
        for e in self.edges:
            i = self.index[e]
            c = [F(1) if j == i else F(0) for j in range(self.n + 1)]
            st, val, _ = self._solve(c)
            assert st == OPTIMAL
            x[i] = val
            row = self._row({i: F(1)})
            self._add(row, val, {"kind": "fixed_edge", "edge": list(e)})
            self._add([-a for a in row], -val,
                      {"kind": "fixed_edge", "edge": list(e), "neg": True})

        allocations = {e: x[self.index[e]] for e in self.edges
                       if x[self.index[e]] != 0}
        return {
            "levels": dict(self.class_targets),
            "layers": self.layers,
            "allocations": allocations,
            "edges": list(self.edges),
        }
