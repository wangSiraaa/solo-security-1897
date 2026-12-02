"""登记席：碎片重建券面、封存目录核对、替代关系与挂账/补件。

登记规则（对应题目）：
  - 多站重复收妥同一张（同季同券号）只登一次：碎片按 identity 归并；
  - 重建后的券面必须能在发券人封存的当季目录中逐条对上（签章/班别/总刻数）；
  - 改额度或班别须有“可验的替代关系 + 完整新券”：目录条目的 replaces 指向
    旧券，且新券面与目录完全一致才生效，旧券随即作废；
  - 目录已指定替换件（pending_replacement_serial）却还在半途 → 该季先挂起等补件，
    不把旧券拿去结清；
  - 验过的空目录可以清零；缺目录（未验或缺席）不据此结清。
清算席的停课章独立收取，同 seal_id 重复送达只占一次。
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
from typing import Dict, List, Optional, Tuple

from voucher_model import (
    F, Voucher, VoucherFragment, SeasonCatalog, CatalogEntry,
    OutageSeal, rebuild_voucher, fenc,
)


@dataclass
class RegisteredVoucher:
    voucher: Voucher
    source_stations: List[str]
    fragment_count: int
    superseded: bool = False          # 被有效替代券顶替
    note: str = ""


@dataclass
class PendingItem:
    identity: Tuple[str, str]
    reason: str
    fragment_count: int
    stations: List[str]
    detail: str = ""


class RegistrationDesk:
    def __init__(self, season: str):
        self.season = season
        self._fragments: Dict[Tuple[str, str], List[VoucherFragment]] = {}
        self.catalog: Optional[SeasonCatalog] = None
        self.registered: Dict[Tuple[str, str], RegisteredVoucher] = {}
        self.pending: Dict[Tuple[str, str], PendingItem] = {}
        self.rejected: List[dict] = []
        self.audit: List[str] = []

    # ------------------------------------------------------------ 收件
    def accept_fragment(self, frag: VoucherFragment) -> None:
        ident = (frag.season or self.season, frag.serial or "?")
        if frag.serial is None:
            self.rejected.append({"fragment": frag.piece_id,
                                  "reason": "碎片无券号，无法归并"})
            return
        self._fragments.setdefault(ident, []).append(frag)

    def attach_catalog(self, catalog: SeasonCatalog) -> None:
        if catalog.season != self.season:
            raise ValueError("目录季别与登记席季别不符")
        self.catalog = catalog

    # ------------------------------------------------------------ 登记/核对
    def settle_registration(self) -> dict:
        # 补件可能让上一轮的挂起券变为完整：每轮按当前碎片与目录重算，
        # 先清空易变的 pending/registered（rejected 与 audit 留作历史轨迹）。
        self.pending.clear()
        for rv in self.registered.values():
            rv.superseded = False
            rv.note = ""
        if self.catalog is None or not self.catalog.verified:
            # 缺目录 / 目录未验：所有重建券一律挂起，不据此结清
            for ident, frags in self._fragments.items():
                voucher, problems = rebuild_voucher(ident, frags)
                self.pending[ident] = PendingItem(
                    ident, "catalog_missing_or_unverified", len(frags),
                    sorted({f.station for f in frags if f.station}),
                    "; ".join(problems) if voucher is None else "等待可核对的封存目录",
                )
            self.audit.append(f"{self.season}: 缺已验目录，全部券挂起，不结清")
            return self._status()

        if self.catalog.is_empty and not self.catalog.entries:
            # 验过的空目录：本季无券，可清零
            for ident, frags in self._fragments.items():
                self.rejected.append({
                    "identity": list(ident),
                    "reason": "封存目录为空（已验），传来的券无目录条目，清零拒收",
                })
            self._fragments.clear()
            self.audit.append(f"{self.season}: 验过空目录，登记清零")
            return self._status()

        # 1) 重建
        rebuilt: Dict[Tuple[str, str], Tuple[Voucher, List[str], List[VoucherFragment]]] = {}
        for ident, frags in self._fragments.items():
            voucher, problems = rebuild_voucher(ident, frags)
            if voucher is None:
                self.pending[ident] = PendingItem(
                    ident, "incomplete_fragments", len(frags),
                    sorted({f.station for f in frags if f.station}),
                    "; ".join(problems),
                )
                continue
            rebuilt[ident] = (voucher, problems, frags)

        # 2) 半途替代件：目录声明了替换件但新券尚未完整到达 → 相关旧券先挂起
        pending_serials = {e.pending_replacement_serial
                           for e in self.catalog.entries.values()
                           if e.pending_replacement_serial}
        for entry in self.catalog.entries.values():
            if entry.pending_replacement_serial:
                old = entry.voucher.identity
                if (self.season, entry.pending_replacement_serial) not in rebuilt:
                    if old in rebuilt or old in self.registered:
                        self.pending[old] = PendingItem(
                            old, "awaiting_replacement",
                            len(self._fragments.get(old, [])),
                            sorted({f.station for f in self._fragments.get(old, [])
                                    if f.station}),
                            f"目录指定替换件 {entry.pending_replacement_serial} 尚在半途",
                        )

        # 3) 目录核对 + 替代关系
        # 有效替代：新券 identity 在目录中，replaces 指向旧券，券面与目录完全一致
        replacements: Dict[Tuple[str, str], Tuple[str, str]] = {}
        for ident, (voucher, _problems, _frags) in list(rebuilt.items()):
            entry = self.catalog.entries.get(ident)
            if entry is None:
                self.rejected.append({"identity": list(ident),
                                      "reason": "券面在当季封存目录中无对应条目"})
                self.pending.pop(ident, None)
                continue
            if entry.voucher.face_digest() != voucher.face_digest():
                self.rejected.append({
                    "identity": list(ident),
                    "reason": "券面与封存目录不符",
                    "catalog_digest": entry.voucher.face_digest(),
                    "voucher_digest": voucher.face_digest(),
                })
                continue
            if entry.replaces[0]:
                replacements[ident] = entry.replaces

        # 被替换的旧券：新券完整且已验 → 旧券作废；新券半途的已在上面挂起。
        # 先登记全部通过目录核对的券，再统一应用替代关系（此时旧券必已在册）。
        valid_new = [nid for nid in replacements if nid not in self.pending]
        for ident, (voucher, problems, frags) in rebuilt.items():
            if ident in self.pending or any(
                    r.get("identity") == list(ident) for r in self.rejected):
                continue
            stations = sorted({f.station for f in frags if f.station})
            self.registered[ident] = RegisteredVoucher(
                voucher=voucher,
                source_stations=stations,
                fragment_count=len(frags),
                note="；".join(problems),
            )
            self.audit.append(
                f"{self.season}/{ident[1]}: 登记 {len(frags)} 片/"
                f"{len(stations)} 站，券面核对目录通过"
            )
        for new_id in valid_new:
            old_id = replacements[new_id]
            self.pending.pop(old_id, None)
            old = self.registered.get(old_id)
            if old:
                old.superseded = True
                old.note = f"被 {new_id[1]} 按目录可验替代关系顶替"
                self.audit.append(
                    f"{self.season}/{old_id[1]}: 被 {new_id[1]} 替代作废")

        # 目录中有、实际未传到的券：不登记（不能凭空造券），留审计
        arrived = set(rebuilt) | set(self.registered)
        for ident, entry in self.catalog.entries.items():
            if ident not in arrived and not entry.pending_replacement_serial:
                self.audit.append(f"{ident}: 目录在册但本季无碎片到达，不登记")
        return self._status()

    def active_vouchers(self) -> List[Voucher]:
        """可进入清算的券：已登记、未作废、未处于挂起链上。"""
        blocked = set(self.pending)
        out = []
        for ident, rv in sorted(self.registered.items()):
            if rv.superseded or ident in blocked:
                continue
            out.append(rv.voucher)
        return out

    def _status(self) -> dict:
        return {
            "season": self.season,
            "catalog_verified": bool(self.catalog and self.catalog.verified),
            "catalog_empty": bool(self.catalog and self.catalog.is_empty),
            "registered": [
                {
                    **rv.voucher.to_dict(),
                    "source_stations": rv.source_stations,
                    "fragment_count": rv.fragment_count,
                    "superseded": rv.superseded,
                    "note": rv.note,
                }
                for rv in sorted(self.registered.values(),
                                 key=lambda r: r.voucher.serial)
            ],
            "pending": [
                {
                    "identity": list(p.identity),
                    "reason": p.reason,
                    "fragment_count": p.fragment_count,
                    "stations": p.stations,
                    "detail": p.detail,
                }
                for p in sorted(self.pending.values(),
                                key=lambda p: p.identity[1])
            ],
            "rejected": self.rejected,
            "audit": self.audit,
        }


class OutageDesk:
    """清算席独立收停课章；同章号重复送达只占一次。"""

    def __init__(self, season: str, class_order: Tuple[str, ...]):
        self.season = season
        self.class_order = tuple(class_order)
        self._seals: Dict[str, OutageSeal] = {}
        self.duplicates: List[str] = []

    def accept(self, seal: OutageSeal) -> None:
        if seal.season != self.season:
            raise ValueError("停课章节别不符")
        if seal.seal_id in self._seals:
            prev = self._seals[seal.seal_id]
            if prev.cls != seal.cls or prev.hours != seal.hours:
                raise ValueError(
                    f"同章号 {seal.seal_id} 内容冲突：{prev.cls}/{fenc(prev.hours)} "
                    f"vs {seal.cls}/{fenc(seal.hours)}")
            self.duplicates.append(seal.seal_id)
            return
        if seal.hours <= 0:
            raise ValueError(f"停课时数必须为正：{seal.seal_id}")
        self._seals[seal.seal_id] = seal

    def class_hours(self) -> Dict[str, Fraction]:
        totals = {c: F(0) for c in self.class_order}
        for seal in self._seals.values():
            if seal.cls not in totals:
                raise KeyError(f"停课章的班别 {seal.cls} 不在登记班号次序内")
            totals[seal.cls] += seal.hours
        return totals

    def status(self) -> dict:
        return {
            "season": self.season,
            "seals": [s.to_dict() for s in sorted(self._seals.values(),
                                                  key=lambda s: s.seal_id)],
            "duplicate_seal_ids": list(self.duplicates),
            "class_hours": {c: fenc(q) for c, q in self.class_hours().items()},
        }
