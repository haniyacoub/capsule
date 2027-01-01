"""My wardrobe (his outfits on the model, then the pieces by store), the budget's own page, and the picture an outfit
gets by itself when it is added."""
from __future__ import annotations

import re
from unittest import mock

from tests import having
from tests.test_app import AppCase
from tests.test_looks import WithPictures, some_outfits
from wardrobe import db, export, looks, selection
from wardrobe import profile as profile_mod


class APictureWithTheYes(WithPictures, AppCase):
    def setUp(self):
        super().setUp()
        self.switch_on()

    def add(self, outfit, **more):
        return self.client.post("/outfits/save", data={"key": outfit.key, "sig": outfit.sig, "want": "save", **more})

    def test_an_added_outfit_is_drawn_once_and_shown_on_my_wardrobe(self):
        outfit = some_outfits(1)[0]
        self.assertEqual(self.add(outfit).status_code, 302)
        self.assertEqual(len(self.drawn), 1)
        self.add(outfit)
        self.assertEqual(len(self.drawn), 1, "asked for twice, drawn once")
        page = self.client.get("/").data.decode()
        card = re.search(r'<li class="mine-card".*?</li>', page, re.S).group(0)
        self.assertIn("AI picture", card, "the label stays with the picture")
        self.assertNotIn("hx-get", card, "nothing left to wait for")
        self.assertLess(page.index("mine-card"), page.index('id="wardrobe-body"'), "his outfits come before the pieces")

    def test_only_a_new_yes_draws(self):
        outfit = some_outfits(1)[0]
        with self.with_yes(False):
            self.add(outfit)
            self.assertEqual(self.drawn, [], "on_yes = false: only when he presses")
            self.assertIn("See it worn", self.client.get("/").data.decode())
        self.client.post("/outfits/save", data={"key": outfit.key, "want": "remove"})
        self.client.post("/outfits/save", data={"key": outfit.key, "want": "restore"})
        self.assertEqual(self.drawn, [], "Undo puts back what was there and pays for nothing")

    def test_whatever_happens_to_the_picture_the_yes_stands(self):
        first, second = some_outfits(2)
        with mock.patch.object(looks, "request", side_effect=RuntimeError("no")), self.assertLogs(level="ERROR"):
            self.assertEqual(self.add(first).status_code, 302)
        self.assertIn(first.key, db.saved_keys())
        with mock.patch.object(db, "take_look_ticket", return_value=(None, "mine")):      # the day's pictures are used up
            self.assertEqual(self.add(second).status_code, 302)
        self.assertIn(second.key, db.saved_keys())
        self.assertEqual(self.drawn, [])
        self.assertEqual(self.client.get("/").status_code, 200)

    def test_it_is_not_counted_as_a_picture_he_asked_for(self):
        with mock.patch.object(db, "note_event") as noted:
            self.add(some_outfits(1)[0])
        self.assertNotIn(mock.call("picture"), noted.mock_calls)

    def test_the_card_asks_until_the_picture_is_there(self):
        outfit = some_outfits(1)[0]
        self.add(outfit)
        self.assertIn(b"AI picture", self.client.get(f"/wardrobe/outfit/{outfit.key}").data)
        working = looks.Look("k", "working")

        def attach(boards):
            for board in boards:
                board.update(look=working, photos=[], shot="front")
            return True
        with mock.patch.object(looks, "attach", attach):
            self.assertEqual(self.client.get(f"/wardrobe/outfit/{outfit.key}").status_code, 204)
            self.assertIn(f'hx-get="/wardrobe/outfit/{outfit.key}"', self.client.get("/").data.decode())
        self.assertEqual(self.client.get("/wardrobe/outfit/gone").status_code, 286, "taken out: it stops asking")

    @staticmethod
    def with_yes(on: bool):
        rules = looks.load_rules()
        return mock.patch.object(looks, "load_rules",
                                 lambda *a, **k: {**rules, "pictures": {**rules["pictures"], "on_yes": on}})


class MyOutfitsIsPartOfMyWardrobe(WithPictures, AppCase):
    """The outfits he added, one at a time and large (/my-outfits): the page Outfits is, under My wardrobe's tab. It was
    a filter of Outfits ("?occasion=saved"), so "See them large" on My wardrobe left for the Outfits tab."""

    def setUp(self):
        super().setUp()
        self.switch_on()
        self.outfit = some_outfits(1)[0]
        self.client.post("/outfits/save", data={"key": self.outfit.key, "sig": self.outfit.sig, "want": "save"})
        self.key = self.outfit.key

    def test_the_tab_the_row_and_the_budget_in_the_header(self):
        page = self.client.get("/my-outfits").data.decode()
        self.assertIn(f'id="outfit-{self.key}"', page)
        self.assertIn('<a href="/" class="on" aria-current="page">My wardrobe</a>', page)
        self.assertNotIn('<a href="/outfits" class="on"', page)
        # As on Outfits, a phone has no budget bar here (the picture is the screen): the header says the budget.
        self.assertIn('<a class="top-budget" href="/budget"', page)
        self.assertIn('<a class="top-budget" href="/budget"', self.client.get("/outfits").data.decode())
        self.assertNotIn('class="top-budget"', self.client.get("/").data.decode())
        # No dock and no filters: nothing here is on offer.
        self.assertNotIn('id="dock"', page)
        self.assertNotIn("Shuffle", page)
        self.assertEqual(re.findall(r'<a class="chip-link[^"]*" href="([^"]+)"', page)[:2], ["/", "/my-outfits"])

    def test_its_pictures_lead_back_to_it(self):
        # Asked for without JavaScript (a small picture tapped, "More photos"): back to My outfits, not to Outfits.
        here = "http://localhost/my-outfits"
        more = self.client.post("/outfits/look", data={"key": self.key, "more": "1", "shown": "front"},
                                headers={"Referer": here})
        self.assertEqual((more.status_code, more.headers["Location"]), (302, f"/my-outfits#outfit-{self.key}"))
        street = self.client.post("/outfits/look", data={"key": self.key, "shot": "street"}, headers={"Referer": here})
        self.assertEqual(street.headers["Location"], f"/my-outfits?shot=street&shot_of={self.key}#outfit-{self.key}")
        page = self.client.get(street.headers["Location"].split("#")[0]).data.decode()
        self.assertIn('<div class="look-pic more">', page[page.index(f'id="look-{self.key}"'):])
        # From Outfits it is still Outfits; from another site, never there.
        on_offer = self.client.post("/outfits/look", data={"key": self.key, "shot": "street"},
                                    headers={"Referer": "http://localhost/outfits?occasion=all"})
        self.assertEqual(on_offer.headers["Location"],
                         f"/outfits?occasion=all&shot=street&shot_of={self.key}#outfit-{self.key}")
        away = self.client.post("/outfits/look", data={"key": self.key, "shot": "street"},
                                headers={"Referer": "https://elsewhere.example/my-outfits"})
        self.assertEqual(away.headers["Location"], f"/outfits?shot=street&shot_of={self.key}#outfit-{self.key}")

    def test_full_size_leads_back_to_it(self):
        real = self.pictures_on_disk()[0]
        full = f"/looks/{real}/full"
        page = self.client.get(full, query_string={"outfit": self.key},
                               headers={"Referer": "http://localhost/my-outfits?removed=abc"}).data.decode()
        self.assertIn(f'<a href="/my-outfits?removed=abc#outfit-{self.key}">', page)
        self.assertIn("Back to my outfits", page)
        self.assertIn('<a href="/" class="on" aria-current="page">My wardrobe</a>', page)
        # With no page to go back to, an outfit of his is shown where his outfits are.
        alone = self.client.get(full, query_string={"outfit": self.key}).data.decode()
        self.assertIn(f'<a href="/my-outfits#outfit-{self.key}">', alone)
        self.assertIn("Back to my outfits", alone)
        # From Outfits (the outfit he just added is still in its row there): back to Outfits.
        offer = self.client.get(full, query_string={"outfit": self.key},
                                headers={"Referer": "http://localhost/outfits?occasion=office"}).data.decode()
        self.assertIn(f'<a href="/outfits?occasion=office#outfit-{self.key}">', offer)
        self.assertIn("Back to the outfits", offer)
        self.assertIn('<a href="/outfits" class="on" aria-current="page">Outfits</a>', offer)
        # An outfit that is not his, with no page to go back to: Outfits, as before.
        other = some_outfits(2)[1]
        self.assertNotEqual(other.key, self.key)
        not_his = self.client.get(full, query_string={"outfit": other.key}).data.decode()
        self.assertIn(f'<a href="/outfits#outfit-{other.key}">', not_his)

    def test_buy_this_outfit_of_one_he_added_stays_in_my_wardrobe(self):
        # "Buy this outfit" under an outfit of his lit the Outfits tab and led back to Outfits. An outfit he added is
        # part of My wardrobe: that tab is lit, and the way back leads to it under My outfits.
        crumb = re.compile(r'<p class="crumb"><a href="([^"]+)">.*?</svg> Back to the outfit</a></p>', re.S)
        mine = self.client.get("/my-outfits").data.decode()
        self.assertIn(f'href="/outfits/buy?at={self.outfit.sig}">Buy this outfit</a>', mine)
        page = self.client.get("/outfits/buy", query_string={"at": self.outfit.sig}).data.decode()
        self.assertEqual(crumb.search(page).group(1), f"/my-outfits#outfit-{self.key}")
        self.assertIn('<a href="/" class="on" aria-current="page">My wardrobe</a>', page)
        self.assertNotIn('<a href="/outfits" class="on"', page)
        # One he has not added is an outfit on offer: Outfits, as before.
        other = some_outfits(2)[1]
        page = self.client.get("/outfits/buy", query_string={"at": other.sig}).data.decode()
        self.assertEqual(crumb.search(page).group(1).replace("&amp;", "&"), f"/outfits?at={other.sig}")
        self.assertIn('<a href="/outfits" class="on" aria-current="page">Outfits</a>', page)
        # Added from its Buy page ("Add to my wardrobe" there), it is his from then on; taken out again, it is not.
        self.client.post("/outfits/save", data={"key": other.key, "sig": other.sig, "want": "save", "on": "buy"})
        page = self.client.get("/outfits/buy", query_string={"at": other.sig}).data.decode()
        self.assertEqual(crumb.search(page).group(1), f"/my-outfits#outfit-{other.key}")
        self.client.post("/outfits/save", data={"key": other.key, "sig": other.sig, "want": "remove", "on": "buy"})
        page = self.client.get("/outfits/buy", query_string={"at": other.sig}).data.decode()
        self.assertEqual(crumb.search(page).group(1).replace("&amp;", "&"), f"/outfits?at={other.sig}")
        self.assertIn('<a href="/outfits" class="on" aria-current="page">Outfits</a>', page)

    def test_a_change_made_there_comes_back_there(self):
        # Take out, and Undo: both stay in My outfits (app.outfits_save, on=saved).
        out = self.client.post("/outfits/save", data={"key": self.key, "want": "remove", "on": "saved"})
        self.assertEqual(out.headers["Location"], f"/my-outfits?removed={self.key}")
        page = self.client.get(out.headers["Location"]).data.decode()
        self.assertIn("out of your wardrobe", page)
        self.assertIn('<a href="/" class="on" aria-current="page">My wardrobe</a>', page)
        back = self.client.post("/outfits/save", data={"key": self.key, "want": "restore", "on": "saved"})
        self.assertEqual(back.headers["Location"], f"/my-outfits#outfit-{self.key}")


class ThePiecesByStore(AppCase):
    def test_every_piece_once_and_the_sums_of_the_list(self):
        having.the_whole_plan()
        w = selection.build().mine
        sl, parts = export.build(w), export.baskets(w)
        self.assertEqual([(b.label, b.subtotal) for b in parts if b.kind == "store"], [(g.label, g.subtotal) for g in sl.groups])
        self.assertEqual(sorted(v.slot["id"] for b in parts for v in b.views), sorted(v.slot["id"] for v in w.slots))
        page = self.client.get("/").data.decode()
        self.assertEqual(page.count('class="btn buy-go"'), sum(len(g.lines) for g in sl.groups), "one tap to each product")
        self.assertIn('<a href="/list">See the shopping list</a>', page)

    def test_an_owned_piece_moves_apart_and_is_not_to_buy(self):
        having.the_whole_plan()
        slot = selection.build().mine.slots[0].slot["id"]
        self.client.post(f"/slot/{slot}/own")
        last = export.baskets(selection.build().mine)[-1]
        self.assertEqual((last.kind, [v.slot["id"] for v in last.views]), ("owned", [slot]))


class TheBudgetsPage(AppCase):
    def test_a_new_budget_plans_the_outfits_and_leads_back_to_them(self):
        before = profile_mod.load()
        saved = self.client.post("/budget", data={"budget_choice": "600", "budget": ""})
        self.assertEqual(saved.headers["Location"], "/outfits")
        now = profile_mod.load()
        self.assertEqual({k for k in now if now[k] != before.get(k)} - {"example"}, {"budget"}, "nothing else changes")
        self.assertEqual(profile_mod.answered() & {"budget"}, {"budget"})
        self.assertNotIn("colours", profile_mod.answered({**now, "example": True}), "only the budget was asked for")
        self.assertIn(">600", self.client.get("/outfits").data.decode())

    def test_the_same_amount_is_his_now_and_changes_no_plan(self):
        plan = db.list_slots()
        self.client.post("/budget", data={"budget_choice": str(profile_mod.load()["budget"]), "budget": ""})
        self.assertTrue(profile_mod.budget_known())
        self.assertEqual(db.list_slots(), plan)

    def test_an_emptied_field_is_no_budget_and_zero_is_refused(self):
        self.client.post("/budget", data={"budget_choice": "600", "budget": ""})
        self.client.post("/budget", data={"budget_choice": "other", "budget": "0"})
        self.assertEqual((profile_mod.load()["budget"], profile_mod.budget_known()), (600, True))
        self.client.post("/budget", data={"budget_choice": "other", "budget": ""})
        self.assertFalse(profile_mod.budget_known())
