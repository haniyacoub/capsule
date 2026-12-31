"""A trial with invited people: what the app counts, and what `python -m wardrobe trial` says (trial.py)."""
import contextlib
import io
import json
import re
import sqlite3
import time
import unittest
from contextlib import closing
from pathlib import Path

from wardrobe import db, outfits, paths, selection, trial
from wardrobe.__main__ import main

from .test_production import HX, ProductionCase

SCRIPT = (Path(__file__).resolve().parents[1] / "wardrobe" / "static" / "app.js").read_text()


class Trial(ProductionCase):
    def cli(self, *argv: str) -> str:
        """What `python -m wardrobe …` prints, run where the site runs."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            main(list(argv))
        return out.getvalue()

    def events(self, email: str) -> list[tuple[str, str]]:
        """What this account did, oldest first: [("outfits", ""), ("store", "cos.com")]."""
        one = next(row for row in db.trial_accounts() if row["email"] == email)
        return [(kind, what) for kind, what, _ in one["events"]]

    def sig(self, email: str) -> str:
        with db.as_user(self.user_id(email)):
            return outfits.generate(selection.build(), limit=1)[0][0].sig

    def later(self, seconds: float) -> None:
        """Every event so far happened that much longer ago."""
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            con.execute("UPDATE events SET at = at - ?", (seconds,))
            con.commit()


class WhatIsCounted(Trial):
    def test_the_pages_a_trial_is_about_are_counted_once_a_sitting(self):
        ada = self.member("ada@example.com")
        self.assertEqual(self.events("ada@example.com"), [], "signing up and the first page are not events")
        for _ in range(3):
            self.assertEqual(ada.get("/outfits").status_code, 200)
        self.assertEqual(self.events("ada@example.com"), [("outfits", "")], "one sitting, counted once")
        self.assertEqual(ada.get("/list").status_code, 200)
        self.assertEqual(ada.get("/outfits/buy", query_string={"at": self.sig("ada@example.com")}).status_code, 200)
        self.assertEqual(ada.get("/list").status_code, 200)
        self.assertEqual(self.events("ada@example.com"), [("outfits", ""), ("list", ""), ("buy", "")])
        self.later(db.SITTING + 1)
        ada.get("/outfits")
        self.assertEqual(self.events("ada@example.com"), [("outfits", ""), ("list", ""), ("buy", ""), ("outfits", "")],
                         "half an hour on, it is another sitting")

    def test_an_outfit_that_is_not_his_is_no_visit_to_buy_this_outfit(self):
        ada = self.member("ada@example.com")
        self.assertEqual(ada.get("/outfits/buy", query_string={"at": "nothing"}).status_code, 404)
        self.assertEqual(self.events("ada@example.com"), [])

    def test_a_followed_store_link_is_counted_with_the_stores_host_and_nothing_else(self):
        ada = self.member("ada@example.com")
        self.assertEqual(self.post(ada, "/went", host="www.COS.com").status_code, 204)
        self.assertEqual(self.post(ada, "/went", host="www.cos.com").status_code, 204, "every tap is counted")
        self.assertEqual(self.post(ada, "/went", host="herrenausstatter.de").status_code, 204)
        self.assertEqual(self.events("ada@example.com"),
                         [("store", "cos.com"), ("store", "cos.com"), ("store", "herrenausstatter.de")])
        for sent in ("", "https://cos.com/de-de/product/1", "cos.com/path", "two words", "a" * 101, "-cos.com",
                     "<script>"):
            self.assertEqual(self.post(ada, "/went", host=sent).status_code, 204, sent)
        self.assertEqual(len(self.events("ada@example.com")), 3, "what is not a host name is not kept")

    def test_only_someone_logged_in_is_counted_and_only_with_the_forms_token(self):
        ada = self.member("ada@example.com")
        self.assertEqual(ada.post("/went", data={"host": "cos.com"}).status_code, 400, "no token: refused")
        stranger = self.app.test_client()
        answer = self.post(stranger, "/went", host="cos.com")
        self.assertEqual(answer.status_code, 302, "a visitor is shown the door, as at any button (guests.py)")
        self.assertRegex(answer.headers["Location"], r"^/(signup|login)")
        self.assertNotEqual(self.post(stranger, "/went", headers=HX, host="cos.com").status_code, 204)
        self.assertEqual(self.events("ada@example.com"), [])
        self.assertEqual(db.trial_accounts()[0]["email"], "ada@example.com")
        self.assertEqual(len(db.trial_accounts()), 1)

    def test_a_visitor_looking_at_the_example_is_not_counted(self):
        with db.as_user(self.user_id_of_new("bob@example.com")):
            token = db.set_read_only()
            try:
                db.note_event("outfits")
                db.note_event("store", "cos.com")
            finally:
                db.reset_read_only(token)
        self.assertEqual(self.events("bob@example.com"), [])

    def user_id_of_new(self, email: str) -> int:
        self.member(email)
        return self.user_id(email)

    def test_only_the_five_events_exist(self):
        self.member("ada@example.com")
        with db.as_user(self.user_id("ada@example.com")):
            with self.assertRaises(ValueError):
                db.note_event("anything")
            db.note_event("picture")
        self.assertEqual(self.events("ada@example.com"), [("picture", "")])
        self.assertEqual(db.EVENTS, ("outfits", "list", "buy", "picture", "store"))

    def test_the_page_tells_the_app_which_store_and_only_on_a_customers_pages(self):
        # The script is not run here (tests/browser_check.py does that by hand): these are the words it stands on.
        self.assertIn("function noteWent(e)", SCRIPT)
        self.assertIn("a[target=\"_blank\"][href^=\"http\"]", SCRIPT)
        self.assertIn("new URLSearchParams({ host })", SCRIPT, "the host name, and nothing else")
        self.assertIn("!customerPage ||", SCRIPT)
        self.assertIn("data-start-again", SCRIPT, '"Start again" opens no page')
        self.assertIn("document.addEventListener('auxclick', noteWent, true)", SCRIPT, "a middle click opens a tab too")


class HisOwnData(Trial):
    def test_what_is_counted_is_in_his_copy_and_goes_with_his_account(self):
        ada, bob = self.member("ada@example.com"), self.member("bob@example.com")
        ada.get("/outfits")
        self.post(ada, "/went", host="cos.com")
        self.post(bob, "/went", host="weekday.com")
        copy = json.loads(ada.get("/account/export").data)["what_you_opened"]
        self.assertEqual([(one["what"], one.get("store")) for one in copy], [("outfits", None), ("store", "cos.com")])
        self.assertRegex(copy[0]["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.assertNotIn("weekday.com", json.dumps(json.loads(ada.get("/account/export").data)), "never another's")
        db.delete_user(self.user_id("ada@example.com"))
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            self.assertEqual(con.execute("SELECT kind, what FROM events").fetchall(), [("store", "weekday.com")])

    def test_the_privacy_policy_says_what_is_counted(self):
        page = re.sub(r"\s+", " ", self.app.test_client().get("/legal/privacy").get_data(as_text=True))
        self.assertIn("<b>What you open:</b>", page)
        self.assertIn("that you followed a link to a store, with the store's web address", page)
        self.assertIn("Stilsmith does not learn whether you buy anything", page)
        self.assertIn("deleted with your account", page)


class TheOwnersCount(Trial):
    def test_every_account_has_its_line_and_the_totals_leave_owners_out(self):
        ada, bob = self.member("ada@example.com"), self.member("bob@example.com")
        self.member("cleo@example.com")
        self.member("owner@example.com").get("/outfits")
        db.add_owner("owner@example.com")
        db.create_user("dan@example.com", "!cloudflare-access")        # made for him, never logged in to
        db.internal_account("example@stilsmith.invalid", make=True)   # Stilsmith's own: not in the count at all

        ada.get("/outfits")
        key = re.search(r'id="outfit-(\w+)"', ada.get("/outfits").data.decode()).group(1)
        self.assertEqual(self.post(ada, "/outfits/save", headers=HX, key=key).status_code, 200)
        ada.get("/list")
        with db.as_user(self.user_id("ada@example.com")):
            db.note_event("picture")
        for host in ("cos.com", "cos.com", "weekday.com"):
            self.post(ada, "/went", host=host)
        bob.get("/outfits")

        said = self.cli("trial")
        lines = {line.split()[0]: " ".join(line.split()[1:]) for line in said.splitlines() if "@" in line}
        self.assertEqual(set(lines), {"ada@example.com", "bob@example.com", "cleo@example.com", "owner@example.com",
                                      "dan@example.com"})
        self.assertRegex(lines["ada@example.com"],
                         r"^opened, 1 day, outfits 1×, yes to 1, list 1×, 1 picture, "
                         r"stores 3 \(cos\.com 2, weekday\.com 1\), last \d+ \w+, \d\d:\d\d$")
        self.assertRegex(lines["bob@example.com"],
                         r"^opened, 1 day, outfits 1×, yes to 0, list 0×, 0 pictures, no store link followed, last ")
        self.assertEqual(lines["cleo@example.com"],
                         "opened, 0 days, outfits 0×, yes to 0, list 0×, 0 pictures, no store link followed")
        self.assertEqual(lines["dan@example.com"], "not opened yet")
        self.assertTrue(lines["owner@example.com"].startswith("(owner) opened, "))
        self.assertIn("Of 4 invited (owners are not counted):", said)
        self.assertEqual({words: int(n) for n, words in re.findall(r"^ +(\d+)  (.+)$", said, flags=re.M)},
                         {"opened Stilsmith": 3, "looked at outfits": 2, "said yes to an outfit": 1,
                          "opened a list to buy from": 1, "followed a link to a store": 1})
        self.assertIn("Whether anyone bought is not known here: ask them.", said)

    def test_with_nobody_invited_it_says_so_in_numbers(self):
        said = self.cli("trial")
        self.assertIn("Of 0 invited (owners are not counted):", said)
        self.assertIn("  0  opened Stilsmith", said)

    def test_days_are_days_on_which_he_did_something(self):
        self.member("ada@example.com")
        with db.as_user(self.user_id("ada@example.com")):
            db.note_event("outfits")
            self.later(3 * 24 * 3600)
            db.note_event("buy")
        ada = next(one for one in trial.accounts() if one.email == "ada@example.com")
        self.assertEqual((ada.days, ada.outfits, ada.lists, ada.clicks), (2, 1, 1, 0))
        self.assertAlmostEqual(ada.last, time.time(), delta=60)
        self.assertTrue(ada.got("list"))
        self.assertFalse(ada.got("store"))


class TheDatabaseFromBefore(Trial):
    def test_it_gains_the_table_and_nothing_else_changes(self):
        self.member("ada@example.com")
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            con.executescript("DROP TABLE events; PRAGMA user_version = 12;")
            before = set(con.execute("SELECT type, name, tbl_name, sql FROM sqlite_master"))
            users = con.execute("SELECT * FROM users").fetchall()
        db.init()
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            after = set(con.execute("SELECT type, name, tbl_name, sql FROM sqlite_master"))
            self.assertEqual({row[1] for row in after - before}, {"events", "events_user"})
            self.assertEqual(before - after, set())
            self.assertEqual(con.execute("SELECT * FROM users").fetchall(), users)
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)


if __name__ == "__main__":
    unittest.main()
