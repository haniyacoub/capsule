"""Outfits, worn first: the outfits he looks at are drawn by themselves (config/looks.toml, by_itself_per_day), so many
a day for each customer and no more."""
from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from unittest import mock

from tests.test_app import AppCase
from tests.test_looks import WithPictures, some_outfits
from tests.test_production import ProductionCase, words
from wardrobe import db, guests, imagegen, looks, paths
from wardrobe.config import ConfigError


class OutfitsLookedAtAreDrawnByThemselves(WithPictures, AppCase):
    def setUp(self):
        super().setUp()
        self.switch_on()

    def rules(self, **pictures):
        rules = looks.load_rules()
        return mock.patch.object(looks, "load_rules", lambda *a, **k: {**rules, "pictures": {**rules["pictures"], **pictures}})

    def ask(self, outfit, **more):
        return self.client.post("/outfits/look", data={"key": outfit.key, **more}, headers={"HX-Request": "true"})

    def page(self, address="/outfits"):
        return self.client.get(address).data.decode()

    def marks(self, address="/outfits"):
        return self.page(address).count(' data-auto-look="ahead"')

    @staticmethod
    def outfits_on(page):
        return page.count('<article class="slide" id="outfit-')

    def test_every_outfit_without_a_picture_is_marked_while_todays_last(self):
        with self.rules(by_itself_per_day=0):
            self.assertNotIn("data-auto-look", self.page())
        with self.rules(by_itself_per_day=2):
            page = self.page()
            self.assertGreater(self.outfits_on(page), 3)
            self.assertEqual(page.count(' data-auto-look="ahead"'), self.outfits_on(page))
            self.assertEqual(page.count('name="by_itself" value="1" disabled'), self.outfits_on(page),
                             "said to the server only when the page asks by itself, never with a tap")
            # Wherever he looks at outfits: another choice of them, a shuffle, the ones he added.
            for other in ("/outfits?seed=7", "/outfits?occasion=office", "/outfits?n=24"):
                self.assertGreater(self.marks(other), 0, other)
        self.assertEqual(self.drawn, [], "opening the page draws nothing: the page asks, once an outfit is on screen")

    def test_so_many_a_day_and_not_counted_as_asked_for(self):
        first, second, third = some_outfits(3)
        with self.rules(by_itself_per_day=2):
            with mock.patch.object(db, "note_event") as noted:
                shown = self.ask(first, by_itself="1")
            self.assertEqual(shown.status_code, 200)
            self.assertIn("look-pic", shown.data.decode())
            self.assertNotIn(mock.call("picture"), noted.mock_calls)
            self.assertEqual(self.ask(second, by_itself="1").status_code, 200)
            self.assertEqual(len(self.drawn), 2)
            self.assertEqual(looks.by_itself_left(), 0)
            nothing = self.ask(third, by_itself="1")
            self.assertEqual((nothing.status_code, nothing.data), (204, b""), "today's are used up: nothing is said")
            self.assertEqual(len(self.drawn), 2, "two a day")
            self.assertNotIn("data-auto-look", self.page(), "and the page no longer asks")
            self.assertIn(">See it worn</button>", self.page())
            # A picture that is there is shown for nothing, also with today's used up.
            again = self.ask(first, by_itself="1")
            self.assertEqual(again.status_code, 200)
            self.assertIn("look-pic", again.data.decode())
            self.assertEqual(len(self.drawn), 2)
            self.assertEqual(self.ask(third).status_code, 200)
            self.assertEqual(len(self.drawn), 3, "a tap always asks")
        self.assertEqual((db.looks_by_themselves(0), db.look_requests(0)), (2, 3), "which were drawn without a tap is kept")

    def test_a_new_day_starts_afresh(self):
        first, second = some_outfits(2)
        with self.rules(by_itself_per_day=1):
            self.assertEqual(self.ask(first, by_itself="1").status_code, 200)
            self.assertEqual(self.ask(second, by_itself="1").status_code, 204)
            self.assertEqual(self.marks(), 0)
            with mock.patch.object(looks, "_today_began", lambda: time.time() + 1):     # midnight has passed
                self.assertGreater(self.marks(), 0)
                self.assertEqual(self.ask(second, by_itself="1").status_code, 200)
        self.assertEqual(len(self.drawn), 2)
        self.assertLessEqual(time.time() - looks._today_began(), 24 * 3600 + 3600, "today began at midnight")

    def test_they_count_in_the_days_pictures_and_stop_with_them(self):
        first, second = some_outfits(2)
        with self.rules(by_itself_per_day=5, per_day=1):
            self.assertEqual(looks.by_itself_left(), 1, "never more than the pictures left at all")
            self.assertEqual(self.ask(first, by_itself="1").status_code, 200)
            self.assertEqual(self.ask(second, by_itself="1").status_code, 204)
            self.assertNotIn("data-auto-look", self.page())
        self.assertEqual(len(self.drawn), 1)
        self.assertEqual(db.look_requests(0), 1)

    def test_one_that_cost_nothing_gives_its_place_back_and_one_that_may_have_cost_keeps_it(self):
        first, second, third = some_outfits(3)
        # (Here a drawing is over before the page is answered, so one that failed is answered with nothing; on a
        # server it is drawn in the background, and the page learns of the failure when it asks how it is going.)
        with self.rules(by_itself_per_day=1):
            self.refuse = imagegen.DrawError("busy", "could not be reached", free=True)
            self.assertEqual(self.ask(first, by_itself="1").status_code, 204)
            self.assertEqual(len(self.drawn), 1, "it was tried")
            self.assertEqual((db.looks_by_themselves(0), db.look_requests(0)), (0, 0), "nothing was drawn or billed")
            self.time_passes()
            self.refuse = imagegen.DrawError("empty", "no picture came back")
            self.assertEqual(self.ask(second, by_itself="1").status_code, 204)
            self.assertEqual(len(self.drawn), 2)
            self.assertEqual(db.looks_by_themselves(0), 1, "it may have been billed: it counts")
            self.refuse = None
            self.assertEqual(self.ask(third, by_itself="1").status_code, 204)
        self.assertEqual(len(self.drawn), 2, "today's one is used up")

    def test_switched_off_or_out_of_date_it_says_and_draws_nothing(self):
        outfit = some_outfits(1)[0]
        with self.rules(by_itself_per_day=0, auto=False):
            self.assertEqual(self.ask(outfit, by_itself="1").status_code, 204)
        with self.rules(by_itself_per_day=3):
            self.assertEqual(self.client.post("/outfits/look", data={"key": "gone", "by_itself": "1"}).status_code, 204)
            self.assertEqual(self.client.post("/outfits/look", data={"key": "gone"}).status_code, 409)
            looks._held = (time.time() + 60, "The AI is busy or did not answer in time. Try again in a minute.", "")
            self.assertEqual(self.ask(outfit, by_itself="1").status_code, 204, "the service is being left alone")
            self.assertNotIn("data-auto-look", self.page())
            self.time_passes()
            with mock.patch.object(guests, "is_guest", lambda: True):
                self.assertEqual(self.ask(outfit, by_itself="1").status_code, 204, "never for a visitor")
        self.assertEqual(self.drawn, [])
        self.assertEqual(db.look_requests(0), 0)

    def test_only_the_front_picture_and_never_a_new_version(self):
        outfit = some_outfits(1)[0]
        with self.rules(by_itself_per_day=5):
            self.assertEqual(self.ask(outfit, by_itself="1").status_code, 200)
            for more in ({"again": "1", "sure": "1"}, {"shot": "walking"}, {"more": "1"}):
                shown = self.ask(outfit, by_itself="1", **more)
                self.assertEqual(shown.status_code, 200, more)
                self.assertIn("look-pic", shown.data.decode(), more)
        self.assertEqual(len(self.drawn), 1, "whatever else such a request says is not read")
        self.assertEqual(db.looks_by_themselves(0), 1)

    def test_with_auto_every_outfit_looked_at_is_drawn_and_none_counts_among_todays(self):
        first, second = some_outfits(2)
        with self.rules(auto=True, by_itself_per_day=1):
            page = self.page()
            self.assertEqual(page.count(" data-auto-look>"), self.outfits_on(page))
            self.assertNotIn('data-auto-look="ahead"', page, "only the outfit on screen, as before")
            self.assertEqual(self.ask(first, by_itself="1").status_code, 200)
            self.assertEqual(self.ask(second, by_itself="1").status_code, 200)
        self.assertEqual(len(self.drawn), 2)
        self.assertEqual((db.looks_by_themselves(0), db.look_requests(0)), (0, 2))

    def test_the_number_is_checked_and_may_be_left_out(self):
        shipped = looks.load_rules()
        self.assertEqual(shipped["pictures"]["by_itself_per_day"], 10, "config/looks.toml as it comes")
        self.assertNotIn("first", shipped["pictures"], "the first outfit alone, once a day: replaced by the number")
        for wrong in (-1, 1.5, True, "ten"):
            with self.assertRaises(ConfigError, msg=repr(wrong)):
                looks._check({**shipped, "pictures": {**shipped["pictures"], "by_itself_per_day": wrong}})
        without = {name: value for name, value in shipped["pictures"].items() if name != "by_itself_per_day"}
        looks._check({**shipped, "pictures": without})
        with mock.patch.object(looks, "load_rules", lambda *a, **k: {**shipped, "pictures": without}):
            self.assertEqual(looks.by_itself_left(), 0)
            self.assertNotIn("data-auto-look", self.page())
            self.assertEqual(self.ask(some_outfits(1)[0], by_itself="1").status_code, 204)


class ThePrivacyOutlineSaysSo(ProductionCase):
    def said(self, **pictures):
        rules = looks.load_rules()
        with mock.patch.object(looks, "load_rules", lambda *a, **k: {**rules, "pictures": {**rules["pictures"], **pictures}}):
            return words(self.app.test_client().get("/legal/privacy").get_data(as_text=True))

    def test_how_many_a_day_and_that_the_times_are_kept(self):
        text = self.said(by_itself_per_day=10)
        self.assertIn("and when you look at an outfit on Outfits (that outfit and the one after it), "
                      "for at most 10 outfits a day.", text)
        self.assertIn("each time a picture of you is drawn, also when one is drawn without a tap;", text)
        self.assertIn("so are the times one was drawn for you without a tap.", text)
        self.assertIn("for at most 1 outfit a day.", self.said(by_itself_per_day=1))
        self.assertIn("when you add the outfit to your wardrobe. An outfit's further pictures",
                      self.said(by_itself_per_day=0))


class TheCountInTheDatabase(AppCase):
    def test_tickets_drawn_by_themselves_are_marked_and_limited_on_their_own(self):
        self.assertTrue(db.take_look_ticket(0, 9, None)[0])
        first, _ = db.take_look_ticket(0, 9, None, by_itself=(0, 2))
        self.assertTrue(first)
        self.assertTrue(db.take_look_ticket(0, 9, None, by_itself=(0, 2))[0])
        self.assertEqual(db.take_look_ticket(0, 9, None, by_itself=(0, 2)), (0, "itself"))
        self.assertEqual((db.looks_by_themselves(0), db.look_requests(0)), (2, 3), "a refusal counts nothing")
        self.assertTrue(db.take_look_ticket(0, 9, None)[0], "one he asked for is not held to it")
        db.drop_look_request(first)
        self.assertEqual(db.looks_by_themselves(0), 1, "given back")
        self.assertTrue(db.take_look_ticket(0, 9, None, by_itself=(0, 2))[0])
        self.assertEqual(db.take_look_ticket(0, 9, None, by_itself=(time.time() + 1, 2))[0] > 0, True,
                         "only today's are counted")
        self.assertEqual(db.take_look_ticket(0, 5, None, by_itself=(0, 9)), (0, "all"), "the day's total holds too")

    def test_a_database_from_before_gets_the_column_and_keeps_its_count(self):
        now = time.time()
        with closing(sqlite3.connect(paths.DB_PATH)) as con:        # the table as version 13 had it
            con.execute("INSERT INTO look_requests (user_id, at) VALUES (1, ?), (1, ?)", (now - 120, now - 60))
            con.commit()
            con.executescript("ALTER TABLE look_requests DROP COLUMN by_itself; PRAGMA user_version = 13;")
            self.assertNotIn("by_itself", [r[1] for r in con.execute("PRAGMA table_info(look_requests)")])
        db.init()
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            self.assertEqual(con.execute("SELECT user_id, at, by_itself FROM look_requests ORDER BY id").fetchall(),
                             [(1, now - 120, 0), (1, now - 60, 0)])
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        self.assertGreaterEqual(db.SCHEMA_VERSION, 14)
        db.init()                                                   # a second start changes nothing
        self.assertTrue(db.take_look_ticket(0, 9, None, by_itself=(0, 1))[0])
        self.assertEqual((db.looks_by_themselves(0), db.look_requests(0)), (1, 3))

    def test_his_copy_of_his_data_says_which_were_drawn_by_themselves(self):
        db.take_look_ticket(0, 9, None)
        db.take_look_ticket(0, 9, None, by_itself=(0, 5))
        copy = db.export_user()
        self.assertEqual((len(copy["ai_pictures_asked_for_at"]), len(copy["ai_pictures_drawn_by_themselves_at"])), (1, 1))
