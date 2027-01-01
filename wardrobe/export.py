"""The shopping list: what is selected right now, grouped by store.

`build()` turns the wardrobe into plain rows, which the Shopping list page and Buy this outfit show.

A piece whose chosen product is sold out in your size is not a row to buy: it is
listed apart (`sold_out`), counts nothing in any total, and the page says so, with
the next best product in your size.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from . import catalog, programmes
from .selection import Cand, SlotView, StoreSaid, Wardrobe, gone_words, said_once


@dataclass
class Line:
    slot: str
    product: str
    colour: str
    size: str
    qty: int
    unit_price: float
    url: str
    image_url: str = ""         # the store's photo of the product
    hex: str = ""               # its colour, shown where there is no photo
    # On the pages a row is short (_buy_groups.html): the piece and its price, the store's product by name, the colour
    # and the size. Under it only what there is to act on about this very product's size (`cautions`,
    # selection.Cand.size_cautions) and what was said of how it was picked (`said`). What is true of the whole store
    # (sizes not checked, fabric estimated) is said once under the store's name (StoreGroup.said).
    cand: Cand | None = None
    cautions: list[str] = field(default_factory=list)
    said: str = ""
    view: SlotView | None = None    # the piece itself: for a sold-out line, what is offered in its place
    slot_id: str = ""           # the piece's own page: where its fabric, fit and quality are said in full
    spares: int = 0             # how many of `qty` are spares he added on the piece's card: said beside the count

    @property
    def spare_words(self) -> str:
        """'one is a spare' or '2 are spares', or nothing."""
        return "" if not self.spares else "one is a spare" if self.spares == 1 else f"{self.spares} are spares"

    @property
    def total(self) -> float:
        return round(self.unit_price * self.qty, 2)


@dataclass
class StoreGroup:
    key: str
    label: str
    lines: list[Line] = field(default_factory=list)

    @property
    def subtotal(self) -> float:
        return round(sum(line.total for line in self.lines), 2)

    @property
    def said(self) -> StoreSaid | None:
        """What is true of this store's products on the list, said once under its name instead of on every row
        (selection.said_once): sizes not checked, fabric estimated or not stated. None with nothing to say."""
        once = said_once([line.cand for line in self.lines if line.cand is not None])
        return once[0] if once else None

    @property
    def pieces(self) -> int:
        return sum(line.qty for line in self.lines)


@dataclass
class ShoppingList:
    groups: list[StoreGroup]
    owned: list[str]
    missing: list[tuple[str, str]]      # (slot, why nothing is selected)
    total: float
    budget: float
    collected: str
    demo: bool
    sold_out: list[Line] = field(default_factory=list)     # chosen, but sold out in your size: not to buy, not counted
    example_sizes: bool = False     # the sizes are still the example's: "in the example size"
    budget_known: bool = True       # False until he gave a budget: then nothing is "left" or "over" (Wardrobe.budget_known)

    @property
    def remaining(self) -> float:
        return round(self.budget - self.total, 2)

    @property
    def pieces(self) -> int:
        return sum(g.pieces for g in self.groups)

    @property
    def pieces_sold_out(self) -> int:
        return sum(line.qty for line in self.sold_out)

    @property
    def gone_words(self) -> str:
        """What is true of the pieces listed apart: 'sold out in your size', 'not made in your size', or 'sold out
        or not made in your size' (selection.gone_words)."""
        not_made = sum(line.qty for line in self.sold_out if line.view and line.view.not_made)
        return gone_words(self.pieces_sold_out - not_made, not_made, self.example_sizes)


def build(w: Wardrobe, only: tuple[str, ...] | None = None) -> ShoppingList:
    """The list for the whole wardrobe, or with `only` for the slots of one outfit (one of each)."""
    groups: dict[str, StoreGroup] = {}
    owned: list[str] = []
    missing: list[tuple[str, str]] = []
    sold_out: list[Line] = []
    for s in w.slots:
        if only is not None and s.slot["id"] not in only:
            continue
        if s.state == "owned":
            owned.append(s.slot["name"])
            continue
        c = s.chosen
        if c is None:
            missing.append((s.slot["name"], s.note or "nothing selected"))
            continue
        if s.sold_out:      # not a line of a store's basket: said apart, with what is in stock in his size
            sold_out.append(Line(
                slot=s.shown_name, product=c.data.get("name", ""), colour=c.data.get("colour", ""),
                size=c.size_to_order, qty=s.qty if only is None else 1, unit_price=c.price,
                url=c.data.get("url", ""), image_url=c.data.get("image_url") or "", hex=c.colour_hex, cand=c, view=s,
                slot_id=s.slot["id"]))
            continue
        cautions = c.size_cautions
        store = c.data.get("store", "")
        group = groups.setdefault(store, StoreGroup(store, programmes.label(store) if store else "Other"))
        group.lines.append(Line(
            slot=s.shown_name, product=c.data.get("name", ""), colour=c.data.get("colour", ""),
            size=c.size_to_order, qty=s.qty if only is None else 1, unit_price=c.price,
            url=c.data.get("url", ""),
            image_url=c.data.get("image_url") or "", hex=c.colour_hex, cand=c, cautions=cautions,
            spares=s.qty - 1 if only is None else 0, slot_id=s.slot["id"], said=s.note + "." if s.note else ""))
    order = list(programmes.offered())       # the stores in the order config/stores.toml lists them
    ordered = sorted(groups.values(), key=lambda g: order.index(g.key) if g.key in order else 99)
    total = w.total if only is None else round(sum(g.subtotal for g in ordered), 2)
    # As of the day the oldest product on it was collected: each price and stock holds as of its own day.
    lines = [line for group in ordered for line in group.lines] + sold_out
    collected = catalog.oldest_label([line.cand.data for line in lines if line.cand is not None], (w.plan or w).as_of)
    return ShoppingList(groups=ordered, owned=owned, missing=missing, total=total, budget=w.budget,
                        collected=collected, demo=w.source == "mock", sold_out=sold_out,
                        example_sizes=w.example_sizes, budget_known=w.budget_known)


@dataclass
class Basket:
    """One part of My wardrobe (_wardrobe_body.html): a store with the pieces to buy there, or the pieces that are
    in no store's basket: sold out in his size, nothing found yet, already his."""
    label: str
    kind: str               # "store", "sold", "missing", "owned"
    views: list[SlotView]
    subtotal: float = 0.0
    lines: dict[str, Line] = field(default_factory=dict)       # by the piece's id: what its store button says

    @property
    def pieces(self) -> int:
        return sum(view.qty for view in self.views)


def baskets(w: Wardrobe) -> list[Basket]:
    """His wardrobe store by store, in the list's own order and with its own sums (build), so that My wardrobe and
    the Shopping list never say two things."""
    sl = build(w)
    by_id = {view.slot["id"]: view for view in w.slots}
    out = [Basket(g.label, "store", [by_id[line.slot_id] for line in g.lines], g.subtotal,
                  {line.slot_id: line for line in g.lines}) for g in sl.groups]
    sold = [view for view in w.slots if view.sold_out and view.state != "owned"]
    if sold:                    # first, as on the list: each has a swap to take
        out.insert(0, Basket(sl.gone_words[:1].upper() + sl.gone_words[1:], "sold", sold))
    rest = [view for view in w.slots if view.state != "owned" and view.chosen is None]
    owned = [view for view in w.slots if view.state == "owned"]
    return (out + ([Basket("Nothing to buy yet", "missing", rest)] if rest else [])
            + ([Basket("You already own", "owned", owned)] if owned else []))
