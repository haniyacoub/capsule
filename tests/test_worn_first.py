"""Outfits, worn first: the first outfit's picture drawn by itself (config/looks.toml, first), once a day at the most."""
from __future__ import annotations

from datetime import date
from unittest import mock

from tests.test_app import AppCase
from tests.test_looks import WithPictures, some_outfits
from wardrobe import db, looks


class TheFirstOutfitIsDrawnByItself(WithPictures, AppCase):
    def setUp(self):
        super().setUp()
        self.switch_on()

    def rules(self, **pictures):
        rules = looks.load_rules()
        return mock.patch.object(looks, "load_rules", lambda *a, **k: {**rules, "pictures": {**rules["pictures"], **pictures}})

    def ask(self, outfit, **more):
        return self.client.post("/outfits/look", data={"key": outfit.key, **more}, headers={"HX-Request": "true"})

    def marks(self, address="/outfits"):
        return self.client.get(address).data.decode().count(" data-auto-look")

    def test_only_the_first_outfit_of_outfits_just_opened(self):
        with self.rules(first=False):
            self.assertEqual(self.marks(), 0)
        with self.rules(first=True):
            self.assertEqual(self.marks(), 1)
            for other in ("/outfits?seed=7", "/outfits?occasion=office", "/outfits?occasion=saved", "/outfits?n=24"):
                self.assertEqual(self.marks(other), 0, other)
        self.assertEqual(self.drawn, [], "opening the page draws nothing: the page asks, once it is on screen")

    def test_once_a_day_and_not_counted_as_asked_for(self):
        first, second = some_outfits(2)
        with self.rules(first=True):
            with mock.patch.object(db, "note_event") as noted:
                self.assertEqual(self.ask(first, by_itself="1").status_code, 200)
            self.assertNotIn(mock.call("picture"), noted.mock_calls)
            self.assertEqual(len(self.drawn), 1)
            self.assertEqual(self.ask(second, by_itself="1").status_code, 204)
            self.assertEqual(len(self.drawn), 1, "one a day")
            self.assertEqual(self.marks(), 0)
            self.assertEqual(self.ask(second).status_code, 200)
            self.assertEqual(len(self.drawn), 2, "a tap always asks")
            db.set_setting("first_drawn", date(2020, 1, 1).isoformat())
            self.assertEqual(self.ask(some_outfits(3)[2], by_itself="1").status_code, 200)
            self.assertEqual(len(self.drawn), 3, "another day")

    def test_switched_off_or_out_of_date_it_says_and_draws_nothing(self):
        outfit = some_outfits(1)[0]
        with self.rules(first=False, auto=False):
            self.assertEqual(self.ask(outfit, by_itself="1").status_code, 204)
        with self.rules(first=True):
            self.assertEqual(self.client.post("/outfits/look", data={"key": "gone", "by_itself": "1"}).status_code, 204)
            self.assertEqual(self.client.post("/outfits/look", data={"key": "gone"}).status_code, 409)
        self.assertEqual(self.drawn, [])
