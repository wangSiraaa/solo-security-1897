"""补课券领域模型（纯标准库，精确分数）。

券面要素（题目原文）：教师签章、季别、券号、可用班别、总刻数（正有理数刻）。
登记席从多站传来的碎片重建券面，再与发券人封存的当季目录核对；同一物理券
被多站重复收妥只登一次。目录中可声明替代关系（改额度或班别必须带完整新券，
且关系可验）。本模块只放数据结构、重建与序列化，不做清算优化。
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, asdict
from fractions import Fraction
from typing import Dict, List, Optional, Sequence, Tuple

F = Fraction


# ---------------------------------------------------------------- 分数读写
def fenc(q: Fraction) -> str:
    """分数的确定性文本表示：整数写 'n'，其余写 'n/d'，JSON 保真。"""
    q = Fraction(q)
    return str(q.numerator) if q.denominator == 1 else f"{q.numerator}/{q.denominator}"


def fdec(s: str) -> Fraction:
    s = str(s).strip()
    return Fraction(s)


# ---------------------------------------------------------------- 券与碎片
@dataclass(frozen=True)
class Voucher:
    """一张完整券面。identity = (season, serial) 全局唯一。"""

    teacher: str            # 教师签章
    season: str             # 季别
    serial: str             # 券号（同季内唯一）
    classes: Tuple[str, ...]  # 可用班别（按登记班号次序给出）
    total: Fraction         # 总刻数（正有理数）

    @property
    def identity(self) -> Tuple[str, str]:
        return (self.season, self.serial)

    def face_digest(self) -> str:
        """券面封存摘要：替代关系核对与目录比对都用它。"""
        body = "|".join(
            [self.teacher, self.season, self.serial,
             ",".join(self.classes), fenc(self.total)]
        )
        return hashlib.sha256(body.encode("utf-8")).hexdigest()

    def to_dict(self) -> dict:
        return {
            "teacher": self.teacher,
            "season": self.season,
            "serial": self.serial,
            "classes": list(self.classes),
            "total": fenc(self.total),
            "face_digest": self.face_digest(),
        }

    @staticmethod
    def from_dict(d: dict) -> "Voucher":
        return Voucher(
            teacher=d["teacher"],
            season=d["season"],
            serial=d["serial"],
            classes=tuple(d["classes"]),
            total=fdec(d["total"]),
        )


@dataclass
class VoucherFragment:
    """某站实际传到的一片碎片。多站同 identity 的碎片合并重建。"""

    teacher: Optional[str] = None
    season: Optional[str] = None
    serial: Optional[str] = None
    classes: Optional[Tuple[str, ...]] = None
    total: Optional[Fraction] = None
    station: str = ""           # 投递站（用于登记来源与去重审计）
    piece_id: str = ""          # 站内分片号

    @staticmethod
    def from_dict(d: dict) -> "VoucherFragment":
        return VoucherFragment(
            teacher=d.get("teacher"),
            season=d.get("season"),
            serial=d.get("serial"),
            classes=tuple(d["classes"]) if d.get("classes") is not None else None,
            total=fdec(d["total"]) if d.get("total") is not None else None,
            station=d.get("station", ""),
            piece_id=d.get("piece_id", ""),
        )


def rebuild_voucher(
    identity: Tuple[str, str],
    fragments: Sequence[VoucherFragment],
) -> Tuple[Optional[Voucher], List[str]]:
    """把同 identity 的碎片合并成券面。

    规则：
      - 任一券面字段从未出现 → 券不完整，返回 (None, 缺失说明)；
      - 不同碎片对同一字段给出冲突值 → 重建失败（不能挑一片算数）；
      - 总刻数必须是正有理数，否则拒收。
    多站重复（字段完全一致）天然合并，只登一次由登记席按 identity 保证。
    """
    season, serial = identity
    problems: List[str] = []
    acc: Dict[str, object] = {}
    stations = sorted({f.station for f in fragments if f.station})

    def merge(key: str, value: object) -> None:
        if value is None:
            return
        if key in acc and acc[key] != value:
            problems.append(f"字段 {key} 冲突: {acc[key]!r} vs {value!r}")
        else:
            acc[key] = value

    for fr in fragments:
        if fr.season is not None and fr.season != season:
            problems.append(f"碎片季别 {fr.season} 与登记 identity {season} 不符")
        if fr.serial is not None and fr.serial != serial:
            problems.append(f"碎片券号 {fr.serial} 与登记 identity {serial} 不符")
        merge("teacher", fr.teacher)
        merge("classes", fr.classes)
        merge("total", fr.total)

    missing = [k for k in ("teacher", "classes", "total") if k not in acc]
    if missing:
        problems.append("券面缺片，缺字段: " + ",".join(missing))
    if problems:
        return None, problems

    total: Fraction = acc["total"]  # type: ignore[assignment]
    if total <= 0:
        return None, [f"总刻数必须为正有理数，收到 {fenc(total)}"]
    classes = tuple(acc["classes"])  # type: ignore[arg-type]
    if not classes:
        return None, ["可用班别为空"]
    if len(set(classes)) != len(classes):
        return None, [f"可用班别重复: {classes}"]

    return Voucher(
        teacher=str(acc["teacher"]), season=season, serial=serial,
        classes=classes, total=total,
    ), [f"由 {len(stations)} 站 {stations} 的 {len(fragments)} 片重建"]


# ---------------------------------------------------------------- 封存目录
@dataclass(frozen=True)
class CatalogEntry:
    """发券人封存目录中的一条：券面摘要 + 可选替代声明。"""

    voucher: Voucher
    # replaces 指向被本券替换的旧券 identity；空串表示原发券。
    replaces: Tuple[str, str] = ("", "")
    # 目录可预先指定“替换件”券号（新券尚在半途）。该季遇此先挂起等补件。
    pending_replacement_serial: str = ""

    def to_dict(self) -> dict:
        d = self.voucher.to_dict()
        d["replaces"] = list(self.replaces) if self.replaces[0] else []
        d["pending_replacement_serial"] = self.pending_replacement_serial
        return d

    @staticmethod
    def from_dict(d: dict) -> "CatalogEntry":
        rep = d.get("replaces") or ["", ""]
        return CatalogEntry(
            voucher=Voucher.from_dict(d),
            replaces=(rep[0], rep[1]),
            pending_replacement_serial=d.get("pending_replacement_serial", ""),
        )


@dataclass
class SeasonCatalog:
    """一季的封存目录。verified=False 表示目录本身未验，不能据此结清。"""

    season: str
    entries: Dict[Tuple[str, str], CatalogEntry]
    verified: bool
    is_empty: bool = False          # 验过的空目录：可据以清零

    @staticmethod
    def from_dict(d: dict) -> "SeasonCatalog":
        entries = {}
        for raw in d.get("entries", []):
            e = CatalogEntry.from_dict(raw)
            entries[e.voucher.identity] = e
        return SeasonCatalog(
            season=d["season"],
            entries=entries,
            verified=bool(d["verified"]),
            is_empty=bool(d.get("is_empty", False)),
        )

    def to_dict(self) -> dict:
        return {
            "season": self.season,
            "verified": self.verified,
            "is_empty": self.is_empty,
            "entries": [e.to_dict() for e in
                        sorted(self.entries.values(),
                               key=lambda e: (e.voucher.season, e.voucher.serial))],
        }


# ---------------------------------------------------------------- 停课章
@dataclass(frozen=True)
class OutageSeal:
    """清算席独立收取的班级停课凭章（盖章停课时数，正有理数）。"""

    season: str
    cls: str
    hours: Fraction
    seal_id: str            # 章号：同一章重复送达只占一次额度
    station: str = ""

    @staticmethod
    def from_dict(d: dict) -> "OutageSeal":
        return OutageSeal(
            season=d["season"], cls=d["cls"], hours=fdec(d["hours"]),
            seal_id=d["seal_id"], station=d.get("station", ""),
        )

    def to_dict(self) -> dict:
        d = asdict(self)
        d["hours"] = fenc(self.hours)
        return d
