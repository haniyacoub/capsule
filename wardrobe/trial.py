"""A trial with invited people: how far each of them got, for the owner.

The question a trial answers is whether people use Stilsmith to the end: open it, look at outfits, say yes to
some, open the list to buy from, and follow a link to a store. The app counts five things an account does
(db.EVENTS, db.note_event), and nothing more than that they happened and when:

    outfits     it opened its outfits (once a sitting, db.SITTING)
    list        it opened its shopping list (once a sitting)
    buy         it opened "Buy this outfit" (once a sitting)
    picture     it asked for an AI picture ("See it worn", "More photos")
    store       it followed a link to a store: with the store's host name ("cos.com"), sent by the page
                when the link is tapped (app.js, POST /went). Not which product, and not the page's address.

Whether he then bought is not known here: a store tells that only to a partner of its programme. Ask him.

    python -m wardrobe trial        every account's line, and the totals: how many got how far

Owners are left out of the totals (they are not the trial), and so are Stilsmith's own accounts. What is counted
is said in the privacy policy (legal.html), is in each person's own copy of his data (db.export_user) and goes
with his account.
"""
from __future__ import annotations

import argparse
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from . import db

HOST = re.compile(r"[a-z0-9]([a-z0-9.-]{0,98}[a-z0-9])?")      # a host name, and nothing that is not one
STEPS = (("opened", "opened Stilsmith"), ("outfits", "looked at outfits"), ("yes", "said yes to an outfit"),
         ("list", "opened a list to buy from"), ("store", "followed a link to a store"))


def host(sent: str) -> str | None:
    """The store's host name as the page sent it, in small letters and without "www." — or None for anything that
    is not a host name: what is stored is never free text."""
    name = (sent or "").strip().lower().removeprefix("www.")
    return name if HOST.fullmatch(name) else None


@dataclass
class Account:
    """One account's line: how far it got."""
    email: str
    made: str                   # when the account was made, as stored
    owner: bool
    opened: bool                # it has been logged in to (its plan was made)
    yes: int                    # outfits said yes to
    outfits: int = 0            # sittings in which the outfits were opened
    lists: int = 0              # … the shopping list or "Buy this outfit"
    pictures: int = 0           # AI pictures asked for
    stores: Counter = field(default_factory=Counter)    # links followed, by store
    days: int = 0               # days on which it did any of this
    last: float | None = None   # when it last did any of this

    @property
    def clicks(self) -> int:
        return sum(self.stores.values())

    def got(self, step: str) -> bool:
        """Whether it got as far as this step (STEPS)."""
        return {"opened": self.opened, "outfits": self.outfits > 0, "yes": self.yes > 0,
                "list": self.lists > 0, "store": self.clicks > 0}[step]


def accounts() -> list[Account]:
    """Every customer's account with what it did (db.trial_accounts), oldest first."""
    out = []
    for row in db.trial_accounts():
        one = Account(row["email"], row["created_at"], bool(row["owner"]), bool(row["opened"]), row["yes"])
        days = set()
        for kind, what, at in row["events"]:
            if kind == "outfits":
                one.outfits += 1
            elif kind in ("list", "buy"):
                one.lists += 1
            elif kind == "picture":
                one.pictures += 1
            elif kind == "store":
                one.stores[what or "?"] += 1
            days.add(datetime.fromtimestamp(at).date())
            one.last = at
        one.days = len(days)
        out.append(one)
    return out


def totals(listed: list[Account]) -> list[tuple[str, int]]:
    """How many of the invited (owners left out) got as far as each step: [("opened Stilsmith", 12), …]."""
    invited = [one for one in listed if not one.owner]
    return [(words, sum(one.got(step) for one in invited)) for step, words in STEPS]


def line(one: Account) -> str:
    """One account in words: "… opened, 3 days, outfits 5×, yes to 4, list 2×, 6 pictures, stores 3 (cos.com 2, …)"."""
    if not one.opened:
        return "not opened yet"
    parts = [f"{one.days} {'day' if one.days == 1 else 'days'}", f"outfits {one.outfits}×", f"yes to {one.yes}",
             f"list {one.lists}×", f"{one.pictures} {'picture' if one.pictures == 1 else 'pictures'}"]
    if one.clicks:
        named = ", ".join(f"{name} {n}" for name, n in one.stores.most_common())
        parts.append(f"stores {one.clicks} ({named})")
    else:
        parts.append("no store link followed")
    if one.last:
        parts.append("last " + datetime.fromtimestamp(one.last).strftime("%-d %b, %H:%M"))
    return "opened, " + ", ".join(parts)


def add_commands(sub) -> None:
    sub.add_parser("trial", help="a trial with invited people: how far each account got, and the totals "
                                 "(trial.py)").set_defaults(func=show)


def show(args: argparse.Namespace) -> None:
    db.init()
    listed = accounts()
    invited = [one for one in listed if not one.owner]
    for one in listed:
        print(f"{one.email:<40} {'(owner) ' if one.owner else ''}{line(one)}")
    print()
    print(f"Of {len(invited)} invited (owners are not counted):")
    for words, n in totals(listed):
        print(f"  {n:>3}  {words}")
    print("Whether anyone bought is not known here: ask them.")
