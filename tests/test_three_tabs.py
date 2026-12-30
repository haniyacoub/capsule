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


class ThePiecesByStore(AppCase):
    def test_every_piece_once_and_the_sums_of_the_list(self):
        having.the_whole_plan()
        w = selection.build().mine
        sl, parts = export.build(w), export.baskets(w)
        self.assertEqual([(b.label, b.subtotal) for b in parts if b.kind == "store"], [(g.label, g.subtotal) for g in sl.groups])
        self.assertEqual(sorted(v.slot["id"] for b in parts for v in b.views), sorted(v.slot["id"] for v in w.slots))
        page = self.client.get("/").data.decode()
        self.assertEqual(page.count('class="btn buy-go"'), sum(len(g.lines) for g in sl.groups), "one tap to each product")
        self.assertIn('<a href="/list">Print or download the list</a>', page)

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
