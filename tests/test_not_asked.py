"""A picture nobody tapped for that cannot be drawn says nothing: the outfit says "See it worn" as before. And where
customers are told nothing about the inside, an owner reads what the image service answered."""
from __future__ import annotations

import html
import re
import sqlite3
import time
from contextlib import closing
from unittest import mock

from tests.test_app import AppCase
from tests.test_looks import WithPictures, some_outfits
from tests.test_production import HX, ProductionCase
from wardrobe import db, imagegen, looks, paths, settings

WILL_NOT = "Google answered 400 image_safety: blocked"
NO_CREDIT = ("Google answered 402 payment_required: Your prepayment credits are depleted. Please go to the billing "
             "page at https://billing.example/projects to manage your project. Adding funds helps.")
TO_THE_OWNER = "Google says: Your prepayment credits are depleted."


class Later:
    """As on a server: a drawing runs after the page was answered. `jobs`: the drawings waiting to run."""

    def later(self) -> list:
        jobs: list = []
        patch = mock.patch.object(looks, "_spawn", jobs.append)
        patch.start()
        self.addCleanup(patch.stop)
        return jobs


class APictureNobodyTappedFor(Later, WithPictures, AppCase):
    def setUp(self):
        super().setUp()
        self.switch_on()
        self.with_rules(by_itself_per_day=5)

    def ask(self, outfit, **more):
        return self.client.post("/outfits/look", data={"key": outfit.key, **more}, headers=HX)

    def page(self, address="/outfits"):
        return self.client.get(address).data.decode()

    @staticmethod
    def slide(page, outfit):
        return re.search(rf'<article class="slide" id="outfit-{outfit.key}".*?</article>', page, re.S).group(0)

    def test_as_on_a_phone_it_fails_after_the_page_was_answered_and_nothing_is_said(self):
        outfit = some_outfits(1)[0]
        jobs = self.later()
        self.refuse = imagegen.DrawError("refused", WILL_NOT)
        shown = self.ask(outfit, by_itself="1")
        self.assertEqual(shown.status_code, 200)
        band = shown.data.decode()
        self.assertIn("Drawing this outfit", band, "the page was answered while it is drawn")
        asks = html.unescape(re.search(r'hx-get="(/outfits/look/[^"]+)"', band).group(1))
        with self.assertLogs("capsule.looks", level="WARNING") as logged:
            jobs.pop()()
        self.assertIn("image_safety", logged.output[0], "the log still has why")
        # The band asks how the drawing is going: "See it worn" comes back, and not a word about it.
        answer = self.client.get(asks, headers=HX)
        self.assertEqual(answer.status_code, 200, "the band is answered, so it stops saying 'Drawing'")
        box = answer.data.decode()
        self.assertIn(">See it worn</button>", box)
        for word in ("declined", "Try again", "look-msg", "data-auto-look", "by_itself", "image_safety", "Drawing"):
            self.assertNotIn(word, box)
        # The same after a reload. And it is not asked for by itself again while the failure is remembered: an
        # outfit that cannot be drawn does not use up the day's pictures one visit after another.
        page = self.page()
        for word in ("declined", "Try again", "image_safety"):
            self.assertNotIn(word, page)
        slide = self.slide(page, outfit)
        self.assertIn(">See it worn</button>", slide)
        self.assertNotIn("data-auto-look", slide)
        self.assertEqual(page.count(' data-auto-look="ahead"'), page.count('<article class="slide" id="outfit-') - 1,
                         "the others are still drawn by themselves")
        self.assertEqual(self.ask(outfit, by_itself="1").status_code, 204, "a page from before asks again: not by itself")
        self.assertEqual(len(self.drawn), 1)
        self.assertEqual((db.looks_by_themselves(0), db.look_requests(0)), (1, 1), "it may have been billed: it counts")
        # Once the failure is forgotten (an hour, or a restart) it is as if it had never been asked for.
        with mock.patch.object(looks, "STARTED", time.time() + 1):
            self.assertIn('data-auto-look="ahead"', self.slide(self.page(), outfit))

    def test_a_tap_says_what_goes_wrong_before_it_and_after_it(self):
        outfit = some_outfits(1)[0]
        self.refuse = imagegen.DrawError("refused", WILL_NOT)
        with self.assertLogs("capsule.looks", level="WARNING"):
            self.assertEqual(self.ask(outfit, by_itself="1").status_code, 204)     # (drawn at once here: see above)
        self.assertNotIn("declined", self.page())
        with self.assertLogs("capsule.looks", level="WARNING"):
            tapped = self.ask(outfit).data.decode()
        self.assertIn("The AI declined to draw this outfit.", tapped, "he tapped for this one: he is told")
        self.assertIn(">Try again</button>", tapped)
        slide = self.slide(self.page(), outfit)
        self.assertIn("The AI declined to draw this outfit.", slide, "and it stays said, as it always was")
        self.assertNotIn("data-auto-look", slide)
        self.assertEqual(self.ask(outfit, by_itself="1").status_code, 204, "nor is it tried by itself meanwhile")
        self.assertIn("declined", self.slide(self.page(), outfit), "which would have taken the words away")
        self.assertEqual(len(self.drawn), 2)
        self.refuse = None
        self.assertIn("look-pic", self.ask(outfit).data.decode(), "'Try again' draws it")

    def test_an_outfit_just_added_whose_picture_fails_says_nothing(self):
        outfit = some_outfits(1)[0]
        self.refuse = imagegen.DrawError("empty", "Google answered without a picture")
        with self.assertLogs("capsule.looks", level="WARNING"):
            added = self.client.post("/outfits/save", data={"key": outfit.key, "sig": outfit.sig, "want": "save"})
        self.assertEqual(added.status_code, 302)
        self.assertEqual(len(self.drawn), 1, "it was tried")
        self.assertIn(outfit.key, db.saved_keys(), "the yes stands")
        for address in ("/", "/outfits?occasion=saved", "/outfits"):
            page = self.page(address)
            self.assertIn("See it worn", page, address)
            for word in ("without a picture", "Try again"):
                self.assertNotIn(word, page, address)
        with self.assertLogs("capsule.looks", level="WARNING"):
            self.assertIn("The AI answered without a picture.", self.ask(outfit).data.decode(), "a tap there is told")

    def test_one_that_stopped_part_way_says_nothing_and_one_he_tapped_for_does(self):
        by_itself, tapped = some_outfits(2)
        self.later()                                         # neither drawing ever comes back
        self.assertEqual(self.ask(by_itself, by_itself="1").status_code, 200)
        self.assertEqual(self.ask(tapped).status_code, 200)
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            con.execute("UPDATE looks SET started_at = started_at - ?", (looks.STALE_SECONDS + 5,))
            con.commit()
        page = self.page()
        self.assertIn("That took too long and was stopped.", self.slide(page, tapped))
        quiet = self.slide(page, by_itself)
        self.assertIn(">See it worn</button>", quiet)
        for word in ("took too long", "Try again", "data-auto-look"):
            self.assertNotIn(word, quiet)

    def test_with_auto_a_failure_is_said_as_after_a_tap(self):
        # config/looks.toml, auto = true: every outfit looked at is drawn, as it always was (app.drawn_by_itself).
        outfit = some_outfits(1)[0]
        self.with_rules(auto=True, by_itself_per_day=0)
        self.refuse = imagegen.DrawError("refused", WILL_NOT)
        with self.assertLogs("capsule.looks", level="WARNING"):
            shown = self.ask(outfit, by_itself="1")
        self.assertIn("The AI declined to draw this outfit.", shown.data.decode())


class WhatAnOwnerReads(Later, WithPictures, ProductionCase):
    def setUp(self):
        super().setUp()
        self.switch_on()
        self.with_rules(by_itself_per_day=5)
        settings.SITE_URL = "https://capsule.example"       # a service that is out in the world
        self.ada, self.owner = self.member("ada@example.com"), self.member("owner@example.com")
        self.assertEqual(db.add_owner("owner@example.com"), "added")
        self.keys = re.findall(r'id="outfit-(\w+)"', self.ada.get("/outfits").data.decode())
        self.assertEqual(re.findall(r'id="outfit-(\w+)"', self.owner.get("/outfits").data.decode()), self.keys,
                         "both look at the same outfits, on the same model: one picture for both")

    def ask(self, client, key, **more):
        return self.post(client, "/outfits/look", headers=HX, key=key, **more)

    def nothing_internal(self, shown: str):
        for internal in ("402", "Google", "credits", "billing"):
            self.assertNotIn(internal, shown)

    def test_the_same_failure_read_by_a_customer_and_by_an_owner(self):
        key, other = self.keys[:2]
        self.refuse = imagegen.DrawError("account", NO_CREDIT, free=True)
        with self.assertLogs("capsule.looks", level="ERROR"):
            shown = self.ask(self.ada, key).data.decode()
        self.assertIn(looks.CLOSED, shown)
        self.nothing_internal(shown)
        page = self.ada.get("/outfits").data.decode()
        self.assertIn(looks.CLOSED, page)
        self.nothing_internal(page)
        page = self.owner.get("/outfits").data.decode()
        self.assertIn(TO_THE_OWNER, page, "the picture is the same one: the owner reads what the service answered")
        self.assertNotIn(looks.CLOSED, page)
        self.assertNotIn("Adding funds", page, "its first sentence: the rest is in the log")
        self.assertNotIn("billing.example", page)
        # While the service is being left alone, a tap is answered at once: each with his words.
        said = self.ask(self.ada, other).data.decode()
        self.assertIn(looks.CLOSED, said)
        self.nothing_internal(said)
        said = self.ask(self.owner, other).data.decode()
        self.assertIn(TO_THE_OWNER, said)
        self.assertIn(">Try again</button>", said)
        self.assertEqual(len(self.drawn), 1, "and the service was not asked again")
        # Put right: the picture is drawn, and nothing of the failure is kept with it.
        self.time_passes()
        self.refuse = None
        self.assertIn("look-pic", self.ask(self.ada, key).data.decode())
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            self.assertEqual(con.execute("SELECT status, quiet, error, for_owner FROM looks").fetchall(),
                             [("ready", 0, None, None)])
        self.assertNotIn("Google says", self.owner.get("/outfits").data.decode())

    def test_an_owner_too_is_told_nothing_about_a_picture_nobody_tapped_for_until_he_taps(self):
        key = self.keys[0]
        self.refuse = imagegen.DrawError("account", NO_CREDIT, free=True)
        with self.assertLogs("capsule.looks", level="ERROR"):
            self.assertEqual(self.ask(self.owner, key, by_itself="1").status_code, 204)
        page = self.owner.get("/outfits").data.decode()
        for word in ("Google says", "not available", "Try again", "data-auto-look"):
            self.assertNotIn(word, page)                    # (no outfit is marked: the service is being left alone)
        tapped = self.ask(self.owner, key).data.decode()
        self.assertIn(TO_THE_OWNER, tapped, "one tap, and he knows why no pictures come")
        self.assertEqual(len(self.drawn), 1)
        self.assertEqual(db.look_requests(0), 0, "turned away at the door: nothing was billed, nothing counts")

    def test_a_picture_that_waited_its_turn_while_the_service_failed_for_another(self):
        class Line:      # both drawing turns are taken when he asks; one is free by the time his picture's turn comes
            def acquire(self, blocking=True):
                return blocking

            def release(self):
                pass

        key = self.keys[0]
        jobs = self.later()
        with mock.patch.object(looks, "_TURNS", Line()):
            self.assertIn("Waiting its turn", self.ask(self.ada, key).data.decode())
            looks._held = (time.time() + 60, looks.CLOSED, "Google says: No.")
            jobs.pop()()
        self.assertEqual(self.drawn, [], "the service is being left alone: it was not asked")
        self.assertIn(looks.CLOSED, self.ada.get("/outfits").data.decode())
        self.assertIn("Google says: No.", self.owner.get("/outfits").data.decode())
        self.assertNotIn("Google", self.ada.get("/outfits").data.decode())

    def test_a_customer_is_not_an_owner_because_the_service_said_so(self):
        # What the service answered is never the customer's to read, whoever the picture's row was written for.
        key = self.keys[0]
        self.refuse = imagegen.DrawError("key", "Google answered 401 unauthenticated: API key not valid.", free=True)
        with self.assertLogs("capsule.looks", level="ERROR"):
            self.assertIn("Google says: API key not valid.", self.ask(self.owner, key).data.decode())
        shown = self.ada.get("/outfits").data.decode()
        self.assertIn(looks.CLOSED, shown)
        for internal in ("401", "Google", "API key"):
            self.assertNotIn(internal, shown)
        visitor = self.app.test_client()
        self.assertNotIn("Google", visitor.get("/", follow_redirects=True).data.decode())


class TheOwnersSentence(AppCase):
    def read(self, detail: str, kind: str = "account") -> str:
        return looks._for_owner(imagegen.DrawError(kind, detail))

    def test_it_is_the_services_first_sentence(self):
        self.assertEqual(self.read(NO_CREDIT), "Google says: Your prepayment credits are depleted.")
        self.assertEqual(self.read("OpenAI answered 401 invalid_api_key: Incorrect API key provided", "key"),
                         "OpenAI says: Incorrect API key provided.")
        self.assertEqual(self.read("Google answered 404 not_found: models/x-1.5 is not found for v1beta.\n Call "
                                   "ListModels to see more.", "model"),
                         "Google says: models/x-1.5 is not found for v1beta.")
        # A long one is cut short: the band over a picture on a phone has two lines for it.
        long = self.read("Google answered 403: " + "word " * 80)
        self.assertEqual(len(long), len("Google says: ") + 60)
        self.assertTrue(long.startswith("Google says: word word") and long.endswith("…"), long)

    def test_without_words_from_the_service_it_is_the_operators_line(self):
        self.assertEqual(self.read("Google answered 403"), looks.SAY["account"])
        self.assertEqual(self.read(""), looks.SAY["account"])
        self.assertEqual(self.read("the key contains characters that no key has", "key"), looks.SAY["key"])

    def test_customers_words_are_never_replaced_by_it(self):
        # Only where customers are told nothing about the inside: every other line is the same for everybody.
        for said in ("The AI is busy or did not answer in time. Try again in a minute.", ""):
            self.assertEqual(looks._to_owner(said, "Google says: No."), said)
        self.assertEqual(looks._to_owner(looks.CLOSED, None), looks.CLOSED)


class TheDatabaseFromBefore(AppCase):
    def test_it_gets_the_two_columns_and_every_failure_says_what_it_said(self):
        now = time.time()
        with closing(sqlite3.connect(paths.DB_PATH)) as con:        # the table as version 14 had it
            con.executescript("ALTER TABLE looks DROP COLUMN quiet; ALTER TABLE looks DROP COLUMN for_owner; "
                              "PRAGMA user_version = 14;")
            con.execute("INSERT INTO looks (key, status, started_at, error, service) VALUES (?, 'failed', ?, ?, 'x')",
                        ("a" * 24, now, "The AI declined to draw this outfit."))
            con.commit()
            self.assertEqual({"quiet", "for_owner"} & {r[1] for r in con.execute("PRAGMA table_info(looks)")}, set())
        db.init()
        db.init()                                                   # a second start changes nothing
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            self.assertEqual(con.execute("SELECT quiet, for_owner FROM looks").fetchall(), [(0, None)])
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        self.assertGreaterEqual(db.SCHEMA_VERSION, 15)
        with mock.patch.object(looks, "STARTED", 0.0):
            look = looks.get("a" * 24)
        self.assertEqual((look.status, look.message), ("failed", "The AI declined to draw this outfit."))

    def test_every_attempt_writes_whether_anybody_tapped_for_it(self):
        self.assertTrue(db.start_look("k", "x", 0, 0, quiet=True))
        db.fail_look("k", "said", "for the owner")
        self.assertEqual(self.row(), ("failed", 1, "said", "for the owner"))
        self.assertTrue(db.start_look("k", "x", 0, 0), "another try, tapped for")
        self.assertEqual(self.row(), ("waiting", 0, None, None), "what the try before left to say is gone")
        db.fail_look("k", "said again")
        self.assertTrue(db.start_look("k", "x", 0, 0, quiet=True))
        self.assertEqual(self.row(), ("waiting", 1, None, None))

    @staticmethod
    def row():
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            return con.execute("SELECT status, quiet, error, for_owner FROM looks WHERE key = 'k'").fetchone()
