"""The app end to end, through its pages, on the demo data."""
import html
import re
import shutil
import tempfile
import unittest
from pathlib import Path

from markupsafe import escape

from wardrobe import capsule, catalog, colours, config, db, english, export, outfits, paths, selection, shared
from wardrobe import profile as profile_mod
from wardrobe.app import create_app, eur, weblink

from . import having
from .test_production import ProductionCase
from .test_production import words as page_words

HX = {"HX-Request": "true"}


class AppCase(unittest.TestCase):
    # A test about something else that needs the big wardrobe every account started with until 19 Nov 2026 (a coat,
    # a blazer, boots ...) sets this: its customer starts as they did then (having.the_old_start). A new account now
    # starts at 300 € (9 pieces) on "Best for budget".
    OLD_START = False

    def setUp(self):
        for path in (paths.DB_PATH, paths.CATALOG_PATH):   # a fresh first run for every test
            path.unlink(missing_ok=True)
        catalog._cache = None
        self.client = create_app().test_client()
        if self.OLD_START:
            having.the_old_start()

    def post(self, url, **data):
        return self.client.post(url, data=data, headers=HX)

    def set_mode(self, mode, threshold=70):
        return self.post("/settings", mode=mode, threshold=threshold)

    def view(self, slot_id):
        return selection.build().get(slot_id)

    def first(self, category):
        return next(s for s in selection.build().slots if s.garment.key == category)


class Pages(AppCase):
    def test_every_page_renders(self):
        w = selection.build()
        urls = ["/", "/outfits", "/outfits?occasion=office&n=24&seed=7", "/slots", "/profile"]
        urls += [f"/slot/{s.slot['id']}" for s in w.slots]
        urls += [f"/slot/{w.slots[0].slot['id']}?sort=score"]
        for url in urls:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertEqual(self.client.get("/slot/nope").status_code, 404)

    def test_first_run_is_demo_data_with_a_capsule(self):
        w = selection.build()
        self.assertEqual(w.source, "mock")
        self.assertEqual(sum(view.planned for view in w.slots), 9, "what the example's 300 € buy (config/budget.toml)")
        self.assertEqual(w.mode, "budget", "a new account starts on Best for budget")
        self.assertEqual(w.n_unfilled, 0)
        self.assertIn(b"Demo data", self.client.get("/").data)

    def test_missing_images_fall_back_to_the_garments_drawing(self):
        having.the_old_start()          # a plan with chinos (the 300 € plan a new account starts with has none)
        chinos = self.first("chinos")
        html = self.client.get(f"/slot/{chinos.slot['id']}").data.decode()
        self.assertIn('class="pic noimg drawn"', html)        # Weekday chinos have no image in the demo data
        self.assertEqual(self.client.get("/mock/img/tee.svg?c=1f2a44").status_code, 200)
        self.assertEqual(self.client.get("/mock/img/does-not-exist.jpg").status_code, 404)

    def test_buttons_from_another_site_are_refused(self):
        r = self.client.post("/settings", data={"mode": "cheapest"}, headers={"Origin": "http://evil.example"})
        self.assertEqual(r.status_code, 403)

    def test_an_sqlite_that_can_freeze_the_app_is_named_at_start(self):
        # SQLite 3.51.0 and 3.51.1 can deadlock when threads open and close connections at once: every page then
        # waits for ever. The start-up lines say so, with what to do, and the app still starts (a distribution may
        # have patched its copy). Every other version says nothing.
        import contextlib
        import io
        from unittest import mock
        for version in ((3, 51, 0), (3, 51, 1, 0)):
            problem = db.sqlite_problem(version)
            self.assertIn("SQLite " + ".".join(str(n) for n in version[:3]), problem)
            self.assertIn("Use a Python whose SQLite is 3.51.2 or newer, or 3.50 or older", problem)
        for version in ((3, 50, 4), (3, 51, 2), (3, 46, 1), (3, 52, 0)):
            self.assertEqual(db.sqlite_problem(version), "", version)
        said = io.StringIO()
        with mock.patch.object(db, "sqlite_problem", return_value="This Python uses SQLite 3.51.1, which can freeze"), \
                contextlib.redirect_stderr(said):
            client = create_app().test_client()
        self.assertIn("Warning: This Python uses SQLite 3.51.1, which can freeze", said.getvalue())
        self.assertEqual(client.get("/").status_code, 200, "it still starts")
        said = io.StringIO()
        with mock.patch.object(db, "sqlite_problem", return_value=""), contextlib.redirect_stderr(said):
            create_app()
        self.assertNotIn("SQLite", said.getvalue())

    def test_the_chosen_price_level_is_said_in_words(self):
        # What a level means is its tooltip's words (selection.HINTS), which only a mouse can show: under the six
        # levels the chosen one's words are there to read, on a phone too, and the levels point at them for a
        # screen reader. They change with the level, in the same answer that changes the pieces.
        hint = lambda page: html.unescape(re.search(r'<p class="level-hint" id="level-hint"[^>]*>(.*?)</p>', page, re.S).group(1))  # noqa: E731
        page = self.client.get("/").get_data(as_text=True)
        self.assertEqual(hint(page), selection.HINTS["budget"] + ".", "the level a new account starts on")
        self.assertIn('role="radiogroup" aria-label="Which option fills each piece: a price level, or the best your '
                      'budget buys" aria-describedby="level-hint"', page)
        for mode in ("top", "budget", "cheap"):
            answer = self.set_mode(mode).get_data(as_text=True)
            self.assertIn('<p class="level-hint" id="level-hint" hx-swap-oob="true">', answer)
            self.assertEqual(hint(answer), selection.HINTS[mode] + ".", mode)
            self.assertEqual(hint(self.client.get("/").get_data(as_text=True)), selection.HINTS[mode] + ".", mode)

    def test_an_edit_to_the_stylesheet_shows_at_the_next_reload(self):
        # On your own machine the version in the stylesheet's address (?v=) is worked out for every page, so the
        # browser fetches an edited file at once. (In production it is worked out once per start: test_production.py.)
        from unittest import mock
        with tempfile.TemporaryDirectory() as folder, mock.patch("wardrobe.app.ROOT", Path(folder)):
            css = Path(folder) / "wardrobe" / "static" / "app.css"
            css.parent.mkdir(parents=True)
            css.write_text("body {}")
            client = create_app().test_client()

            def version() -> str:
                return re.search(r"/static/app\.css\?v=(\w+)", client.get("/outfits").get_data(as_text=True)).group(1)

            before = version()
            css.write_text("body { color: red }")
            self.assertNotEqual(version(), before)


class Selection(AppCase):
    def test_cheapest_takes_the_lowest_price_in_stock(self):
        self.set_mode("cheapest", 0)
        for s in selection.build().slots:
            in_stock = [c for c in s.cands if c.available]
            self.assertEqual(s.chosen.price, min(c.price for c in in_stock), s.slot["name"])

    def test_a_minimum_quality_takes_the_lowest_price_above_it(self):
        self.set_mode("cheapest", 80)
        for s in selection.build().slots:
            good = [c for c in s.cands if c.available and c.score.total >= 80]
            if good:
                self.assertGreaterEqual(s.chosen.score.total, 80, s.slot["name"])
                self.assertEqual(s.chosen.price, min(c.price for c in good), s.slot["name"])
                self.assertFalse(s.warn)
            else:   # nothing good enough: best available, flagged
                self.assertEqual(s.chosen.score.total, max(c.score.total for c in s.cands if c.available))
                self.assertTrue(s.warn)

    def test_impossible_threshold_still_fills_every_slot_with_a_warning(self):
        self.set_mode("cheapest", 100)
        w = selection.build()
        self.assertEqual(w.n_unfilled, 0)
        self.assertTrue(all(s.warn for s in w.slots))

    def test_toggle_updates_cards_and_summary_together(self):
        having.the_whole_plan()         # the cards are those of his wardrobe: here, every piece of the plan
        cheap = self.set_mode("cheapest", 0)
        cheap_total = selection.build().total
        good = self.set_mode("cheapest", 85)
        good_total = selection.build().total
        self.assertGreater(good_total, cheap_total)
        for r in (cheap, good):
            html = r.data.decode()
            self.assertIn('id="summary"', html)
            self.assertIn('hx-swap-oob="true"', html)
            self.assertIn('class="slot ', html)

    def test_total_is_price_times_quantity(self):
        having.the_whole_plan()         # every piece is in his wardrobe, the white tee with its spare
        w = selection.build()
        expected = sum(s.chosen.price * s.qty for s in w.slots)
        self.assertAlmostEqual(w.total, expected, places=2)
        self.assertAlmostEqual(w.remaining, w.budget - w.total, places=2)
        self.assertTrue(any(s.qty > 1 for s in w.slots))


class ManualControl(AppCase):
    OLD_START = True        # a big wardrobe: the start every account had until 19 Nov 2026 (having.the_old_start)
    def test_swapping_locks_the_choice_and_the_toggle_respects_it(self):
        self.set_mode("cheapest")
        s = self.first("knit")
        other = next(c for c in s.cands if c.available and c.id != s.chosen.id)
        r = self.post(f"/slot/{s.slot['id']}/pick?view=slot", candidate=other.id)
        self.assertEqual(r.status_code, 200)
        self.assertIn("Chosen and locked", r.data.decode())
        for mode, threshold in (("cheapest", 90), ("top", 70), ("medium", 0)):
            self.set_mode(mode, threshold)
            after = self.view(s.slot["id"])
            self.assertEqual((after.state, after.chosen.id), ("locked", other.id))

    def test_unlocking_hands_the_slot_back_to_the_toggle(self):
        self.set_mode("cheapest")
        s = self.first("coat")
        priciest = max((c for c in s.cands if c.available), key=lambda c: c.price)
        self.post(f"/slot/{s.slot['id']}/pick", candidate=priciest.id)
        self.assertEqual(self.view(s.slot["id"]).chosen.id, priciest.id)
        self.post(f"/slot/{s.slot['id']}/lock")            # tap the lock again
        after = self.view(s.slot["id"])
        self.assertEqual(after.state, "auto")
        self.assertEqual(after.chosen.id, s.chosen.id)

    def test_locking_freezes_the_automatic_pick(self):
        self.set_mode("cheapest", 85)
        s = self.first("shirt")
        self.post(f"/slot/{s.slot['id']}/lock")
        self.set_mode("top", 0)
        after = self.view(s.slot["id"])
        self.assertEqual((after.state, after.chosen.id), ("locked", s.chosen.id))

    def test_already_own_costs_nothing_and_can_be_undone(self):
        before = selection.build()
        s = self.first("coat")
        self.post(f"/slot/{s.slot['id']}/own")
        owned = selection.build()
        self.assertAlmostEqual(owned.total, before.total - s.cost, places=2)
        self.assertEqual(owned.n_owned, 1)
        self.assertEqual(owned.get(s.slot["id"]).cost, 0)
        self.post(f"/slot/{s.slot['id']}/own")
        self.assertAlmostEqual(selection.build().total, before.total, places=2)

    def test_choosing_something_that_is_not_a_candidate_is_refused(self):
        s = self.first("tee")
        self.assertEqual(self.post(f"/slot/{s.slot['id']}/pick", candidate="made-up").status_code, 404)

    def test_locked_item_that_left_the_catalogue_falls_back_with_a_warning(self):
        s = self.first("jeans")
        db.update_slot(s.slot["id"], locked=True, pick="gone-from-the-store")
        after = self.view(s.slot["id"])
        self.assertEqual(after.state, "auto")
        self.assertIsNotNone(after.chosen)
        self.assertTrue(after.warn)

    def test_no_size_in_stock_leaves_the_slot_unfilled_not_broken(self):
        profile_mod.save({**profile_mod.load(), "shoe": "49"})   # no store makes a 49
        w = selection.build()
        sneakers = next(s for s in w.slots if s.garment.key == "sneakers")
        self.assertIsNone(sneakers.chosen)
        self.assertEqual(sneakers.cost, 0)
        self.assertGreaterEqual(w.n_unfilled, 1)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/outfits").status_code, 200)


class APiecesPageInPlainWords(AppCase):
    """A piece's page and the plan page in the customer's words, and keyboard focus that stays where it was."""
    OLD_START = True        # a big wardrobe: the start every account had until 19 Nov 2026 (having.the_old_start)

    def visible(self, url: str) -> str:
        return html.unescape(page_words(self.client.get(url).data.decode()))

    def test_a_piece_and_its_options_are_said_in_the_customers_words(self):
        coat = self.first("coat")
        sid, n = coat.slot["id"], len(coat.cands)
        # One old price, to hear how it is said.
        on_sale = next(c for c in coat.cands if c.price > 0)
        catalog.update(lambda cat: catalog.find(cat, sid, on_sale.id).__setitem__("price_before", on_sale.price + 20))
        page = self.client.get(f"/slot/{sid}").data.decode()
        text = html.unescape(page_words(page))
        for jargon in ("candidate", "slot", "score", "re-propose", "Why this"):
            self.assertNotIn(jargon, text.lower(), f"the piece's page says {jargon!r}")
        # Every demo option has its sizes, so none is "with sizes not checked" (test_size_picks: one that is not).
        self.assertIn(f"{n} options · {coat.n_in_your_size} in your size By price", text)
        self.assertEqual(coat.n_not_checked, 0)
        # The demo account's sizes are still the example's: the pick is said to be in the example size, until the
        # customer says the sizes are his (test_size_picks: the pick line, true in every case).
        self.assertIn("Picked for you: the cheapest option in the example size rated 70 or more. Choose another below "
                      "to swap it in.", text)
        db.set_setting("sizes_confirmed", True)
        text = html.unescape(page_words(self.client.get(f"/slot/{sid}").data.decode()))
        self.assertIn("Picked for you: the cheapest option in your size rated 70 or more. Choose another below to swap "
                      "it in.", text)
        self.assertIn('href="/slot/%s" aria-current="true">By price</a>' % sid, page)
        by_quality = self.client.get(f"/slot/{sid}?sort=score").data.decode()
        self.assertIn('href="/slot/%s?sort=score" aria-current="true">By quality</a>' % sid, by_quality)
        self.assertEqual(by_quality.count('aria-current="true"'), 1, "one way of sorting is the current one")
        # Each option is a section under the piece: its name is a heading one level down, in English where every
        # word is known, with the store's own words (German) under it in small print; otherwise the store's own.
        self.assertEqual(re.findall(r"<h3", page), [])
        self.assertEqual(len(re.findall(r'<h2 lang="(?:en|de)">', page)), n)
        translated = 0
        for c in coat.cands:
            said = english.name(c.data["name"])
            if said:
                translated += 1
                self.assertIn(f'<h2 lang="en">{escape(said)}</h2>', page)
                self.assertIn(f'<p class="orig"><span lang="de">{escape(c.data["name"])}</span>', page)
            else:
                self.assertIn(f'<h2 lang="de">{escape(c.data["name"])}</h2>', page)
        self.assertTrue(translated, "the demo coats have names the word list knows")
        self.assertEqual(page.count('<span class="colour-name" lang="de">'), n)
        # Quality is named beside the store, as on every card ("Quality 73/100", heard as "Quality 73 out of 100"),
        # and how it is rated is shown with the working.
        self.assertEqual(page.count("Quality <span class=\"pill"), n)
        self.assertEqual(page.count('<span class="of" aria-hidden="true">/100</span></span><span class="sr"> out of 100</span>'), n)
        self.assertEqual(page.count("<summary><u>How it's rated</u></summary>"), n)
        self.assertIn(f"Quality {coat.cands[0].score.total}/100", text)
        self.assertIn("Stilsmith rates ", text)
        self.assertEqual(text.count("Fabric counts most. The brand part is Stilsmith's own judgement of how well "
                                    "each store makes this kind of garment."), n)
        self.assertRegex(text, r"× 50% = \d+\.\d", "the working is still shown")
        # What the look says, a screen reader hears too: an old price, a size sold out, your own size.
        self.assertIn('<s class="was"><span class="sr">was </span>', page)
        sizes = re.findall(r'<span class="sz([^"]*)">([^<]+)((?:<span class="sr">[^<]*</span>)*)</span>', page)
        self.assertTrue(sizes)
        for kind, label, heard in sizes:
            self.assertEqual("gone" in kind, ", sold out" in heard, label)
            self.assertEqual("mine" in kind, ", your size" in heard, label)
        self.assertIn(" gone", "".join(kind for kind, _, _ in sizes), "no size sold out to check")
        self.assertIn(" mine", "".join(kind for kind, _, _ in sizes), "no size of yours to check")
        # The store's page opens in a new tab, and that is said.
        self.assertEqual(page.count('<span class="sr"> (opens in a new tab)</span></a>'), n)

    def test_buttons_keep_their_ids_so_keyboard_focus_stays_put(self):
        # HTMX gives focus back to the element with the id that had it: the same id before and after a press.
        def ids(fragment: str) -> dict:
            return {name: [(tag, label.strip()) for tag, label in re.findall(
                        rf'<(button|span)[^>]* id="{name}"[^>]*>(?:\s|<svg.*?</svg>)*([^<]*)', fragment, re.S)]
                    for name in ("slot-lock", "slot-own")}

        self.set_mode("cheapest")
        s = self.first("knit")
        sid = s.slot["id"]
        page = self.client.get(f"/slot/{sid}").data.decode()
        self.assertEqual(ids(page), {"slot-lock": [("button", "Lock this choice")],
                                     "slot-own": [("button", "I already own this")]})
        locked = self.post(f"/slot/{sid}/lock?view=slot").data.decode()
        self.assertEqual(ids(locked)["slot-lock"], [("button", "Unlock (back to automatic)")])
        owned = self.post(f"/slot/{sid}/own?view=slot").data.decode()
        self.assertEqual(ids(owned)["slot-own"], [("button", "I don’t own this after all")])
        self.post(f"/slot/{sid}/own?view=slot")
        self.post(f"/slot/{sid}/lock?view=slot")                     # back to automatic

        other = next(c for c in s.cands if c.id != s.chosen.id and c.price > 0)
        page = self.client.get(f"/slot/{sid}").data.decode()
        self.assertIn(f'<button class="btn small" id="choose-{other.id}"', page)
        self.assertEqual(page.count(f'id="choose-{other.id}"'), 1)
        self.assertIn(f'<span class="chosen-mark" id="choose-{s.chosen.id}" tabindex="-1">', page)
        picked = self.post(f"/slot/{sid}/pick?view=slot", candidate=other.id).data.decode()
        self.assertEqual(picked.count(f'id="choose-{other.id}"'), 1)
        self.assertIn(f'<span class="chosen-mark" id="choose-{other.id}" tabindex="-1">', picked,
                      "the mark that replaces 'Choose this' has its id, and can take focus")
        self.assertIn(f'<button class="btn small" id="choose-{s.chosen.id}"', picked)

    def test_the_plan_page_speaks_of_pieces(self):
        slots = db.list_slots()
        pieces, n_colours = sum(s["qty"] for s in slots), len({s["colour"] for s in slots})
        page = self.client.get("/slots").data.decode()
        text = html.unescape(page_words(page))
        self.assertNotIn("slot", text.lower())
        self.assertIn(f"{pieces} pieces in {n_colours} colours, planned from your profile. These are the pieces your "
                      "outfits are made from. A piece is in your wardrobe, and in your total, once you add an outfit "
                      "that wears it. Where the plan has a piece twice (×2), an outfit adds one; the second is a spare "
                      "you can add on the piece's card in your Wardrobe. Change anything: rename, recolour, remove or "
                      "add. Your outfits update straight away.", text)
        # The example profile dresses for both; the old start's 1,500 € is a budget he has not given.
        # ("set your budget" is a link to Profile's Budget tab: page_words puts a space where its tag was.)
        self.assertRegex(text, r"Planned for everyday and the office, for 1,500 € until you set your budget ?: 24 pieces\.")
        self.assertIn('data-confirm="Start over from your profile? Your plan is rebuilt from scratch, and your edits, '
                      'locked choices and pieces marked as yours are lost. The pieces of the outfits you said yes to '
                      'stay."', page)
        self.assertEqual(text.count("Remove this piece"), len(slots))
        self.assertIn("Add a piece", text)

        def said(response) -> list[str]:
            return [html.unescape(m) for m in re.findall(r'<p class="flash[^"]*" role="status">(.*?)</p>',
                                                         self.client.get(response.headers["Location"]).data.decode(), re.S)]

        added = said(self.client.post("/slots/add", data={"name": "", "category": "overshirt", "colour": "rust", "qty": "1"}))
        self.assertEqual(added, ["Added “Rust overshirt” to your plan."])
        new = db.list_slots()[-1]
        removed = said(self.client.post(f"/slots/{new['id']}/delete"))
        self.assertEqual(removed, ["Removed “Rust overshirt” from your plan."])
        again = said(self.client.post("/slots/repropose"))
        self.assertEqual(again, [f"Started over from your profile: your plan has {pieces} pieces."])
        empty = profile_mod.load()
        db.replace_slots([])
        self.assertIn("No pieces in your plan yet. Add one below, or start over from your profile.", self.visible("/slots"))
        profile_mod.save({**empty, "use": "office"})
        # An empty plan is not what his answers plan: the page says what they would plan instead, and after
        # "Start over" what it was planned for.
        self.assertRegex(self.visible("/slots"), r"From your profile as it is now \(the office, 1,500 € until you set "
                                                 r"your budget ?\), your plan would have 15 pieces\.")
        self.client.post("/slots/repropose")
        self.assertRegex(self.visible("/slots"), r"Planned for the office, for 1,500 € until you set your budget ?: "
                                                 r"15 pieces\.")

    def test_adding_or_saving_a_piece_is_answered_inside_that_piece(self):
        # The plan page comes back at the piece just added or saved (#slot-<id>), far down the page on a phone: what
        # that came to is said inside that piece, as a status line, and nothing about it at the page's top. Removing
        # a piece is said at the top: the piece is gone.
        flash = re.compile(r'<p class="flash[^"]*" role="status">(.*?)</p>', re.S)

        def answered(response) -> tuple[str, list[str], dict[str, list[str]]]:
            """Where the answer lands, the messages at the page's top, and those inside each piece that has any."""
            location = response.headers["Location"]
            page = self.client.get(location).data.decode()
            top = page.split("<main>", 1)[1].split("<h1>", 1)[0]
            pieces = {m.group(1): flash.findall(m.group(2)) for m in re.finditer(r'<li id="slot-([^"]+)">(.*?)</li>', page, re.S)}
            return location, flash.findall(top), {sid: said for sid, said in pieces.items() if said}

        where, top, inside = answered(self.client.post("/slots/add", data={"name": "", "category": "overshirt",
                                                                            "colour": "rust", "qty": "1"}))
        new = db.list_slots()[-1]["id"]
        self.assertEqual(where, f"/slots#slot-{new}")
        self.assertEqual((top, inside), ([], {new: ["Added “Rust overshirt” to your plan."]}))
        where, top, inside = answered(self.client.post(f"/slots/{new}/save", data={
            "name": "Rust work overshirt", "category": "overshirt", "colour": "rust", "qty": "1"}))
        self.assertEqual(where, f"/slots#slot-{new}")
        self.assertEqual((top, inside), ([], {new: ["Saved “Rust work overshirt”."]}))
        where, top, inside = answered(self.client.post(f"/slots/{new}/delete"))
        self.assertEqual((where, top, inside), ("/slots", ["Removed “Rust work overshirt” from your plan."], {}))

    def test_an_answer_to_part_of_a_piece_page_takes_no_message_away(self):
        # A button pressed on a piece's page (Lock, Choose this, I already own this) is answered with that part of the
        # page only (HTMX). A message still waiting for the next whole page, of any kind, is not read by that answer:
        # it is said on the page it was meant for, and what pasted links came to inside its own section.
        sid = self.first("coat").slot["id"]
        with self.client.session_transaction() as session:
            session["_flashes"] = [("message", "A message for the next page."), ("import", "Added “Some coat”.")]
        part = self.post(f"/slot/{sid}/lock?view=slot")
        self.assertIn('id="slot-lock"', part.data.decode(), "not the piece page's part")
        self.assertNotIn("A message for the next page.", part.data.decode())
        page = self.client.get(f"/slot/{sid}").data.decode()
        top, add = page.split("<main>", 1)[1].split('id="add"', 1)
        self.assertIn('<p class="flash" role="status">A message for the next page.</p>', top)
        self.assertNotIn("Some coat", top)
        self.assertIn('<p class="flash" role="status">Added “Some coat”.</p>', add)
        self.assertNotIn("A message for the next page.", self.client.get(f"/slot/{sid}").data.decode(), "said once")


class SlotsAndProfile(AppCase):
    def test_add_edit_remove_a_slot(self):
        n = len(db.list_slots())
        self.client.post("/slots/add", data={"name": "", "category": "overshirt", "colour": "burgundy", "qty": "1"})
        slots = db.list_slots()
        self.assertEqual(len(slots), n + 1)
        new = slots[-1]
        self.assertEqual(new["name"], "Burgundy overshirt")       # named from colour + garment
        self.assertTrue(self.view(new["id"]).cands, "demo candidates appear for the new slot")

        self.post(f"/slot/{new['id']}/lock")
        self.client.post(f"/slots/{new['id']}/save",
                         data={"name": "Rust overshirt", "category": "overshirt", "colour": "rust", "qty": "2"})
        edited = db.get_slot(new["id"])
        self.assertEqual((edited["name"], edited["colour"], edited["qty"]), ("Rust overshirt", "rust", 2))
        self.assertFalse(edited["locked"], "a recoloured slot drops its old pick")

        self.client.post(f"/slots/{new['id']}/delete")
        self.assertEqual(len(db.list_slots()), n)

    def test_bad_slot_input_is_refused(self):
        r = self.client.post("/slots/add", data={"category": "cape", "colour": "navy"})
        self.assertEqual(r.status_code, 400)

    def test_saving_the_profile_rebuilds_the_plan_and_keeps_your_choices(self):
        form = {"top_size": "L", "waist": "34", "length": "32", "shoe": "44", "height_cm": "185",
                "weight_kg": "85", "budget": "900", "liked": "black, white, burgundy",
                "refused": "navy", "use": "everyday", "shoes": "on"}
        saved = self.client.post("/profile", data=form)
        self.assertEqual(saved.headers["Location"], "/outfits", "the new plan is shown on the model")
        prof = profile_mod.load()
        self.assertFalse(prof["example"])
        self.assertEqual((prof["top_size"], prof["budget"], prof["outerwear"]), ("L", 900, False))
        colours_used = {s["colour"] for s in db.list_slots()}
        self.assertIn("black", colours_used)
        self.assertIn("burgundy", colours_used)
        self.assertNotIn("navy", colours_used)
        self.assertFalse({s["category"] for s in db.list_slots()} & {"coat", "jacket"})
        self.assertEqual(selection.build().budget, 900)

        # A product chosen by hand no longer freezes the plan: the next change rebuilds it, and keeps
        # the choice, because a white tee is in the new plan too.
        tee = self.view("white-tee")
        other = next(c for c in tee.cands if c.available and c.id != tee.chosen.id)
        self.post("/slot/white-tee/pick", candidate=other.id)
        self.client.post("/profile", data={**form, "liked": "grey, white", "refused": ""})
        colours_used = {s["colour"] for s in db.list_slots()}
        self.assertIn("grey", colours_used)
        self.assertNotIn("burgundy", colours_used, "the plan follows the new answers")
        after = self.view("white-tee")
        self.assertEqual((after.state, after.chosen.id), ("locked", other.id), "the choice made by hand is kept")
        self.assertIn("Kept your 1 hand-picked piece.", self.client.get("/outfits").data.decode())

    def test_a_colour_both_liked_and_refused_is_refused_whatever_the_budget_field_holds(self):
        form = {"top_size": "L", "waist": "34", "length": "32", "shoe": "44", "height_cm": "185", "weight_kg": "85",
                "liked": "black, navy", "refused": "navy", "use": "everyday", "shoes": "on"}
        for budget in ("900", "", "0"):
            profile, notes = profile_mod.from_form({**form, "budget": budget}, profile_mod.load())
            self.assertEqual((profile["liked"], profile["refused"]), (["black"], ["navy"]), f"budget typed: {budget!r}")
            self.assertIn("You both like and refuse navy — treated as refused.", notes)
            self.assertEqual("A budget has to be more than 0 €, so what you typed was not saved as your budget." in notes, budget == "0")

    def test_the_profile_says_what_each_field_is(self):
        page = self.client.get("/profile").data.decode()
        self.assertEqual(re.findall(r"<h1[^>]*>([^<]*)</h1>", page), ["About you"], "one main heading")
        self.assertIn("<h2>Your model</h2>", page)
        about = page[page.index('<form class="form" id="about-you"'):]
        about = about[:about.index("</form>")]
        labels = [html.unescape(re.sub(r"<[^>]+>", "", label)).strip()
                  for label in re.findall(r'<label class="field"><span>(.*?)</span>', about)]
        # In the order of the tabs: You, (Body: the model's chips), Sizes, Colours, Budget.
        self.assertEqual(labels, ["Things to build around (one per line, e.g. “white leather sneakers”)",
                                  "Tops", "Shoes (EU)", "Trouser waist (inches)", "Trouser length (inches)", "Height (cm)",
                                  "Weight (kg)", "Chest (cm, optional)", "Body waist (cm, optional)",
                                  "Colours you like (most important first, separated by commas)", "Colours to avoid",
                                  "Your amount (EUR)"])          # (under "Other amount": the budget's choices)
        self.assertIn("We use these to warn you when a cut runs slim or large, or a size may not fit. Add your chest and "
                      "body waist to compare yourself with each store's size chart.", about)
        self.assertIn('<h2 class="sec" id="use-label">What do you dress for?</h2>', about)
        self.assertIn('role="group" aria-labelledby="use-label"', about, "the boxes are named by their heading")
        self.assertIn('<h2 class="sec" id="sizes">Sizes</h2>', about)
        for name in ("liked", "refused"):        # colour names: a phone's autocorrect would only change them
            field = re.search(rf'<input [^>]*name="{name}"[^>]*>', about).group(0)
            self.assertIn('autocorrect="off"', field, name)
            self.assertIn('spellcheck="false"', field, name)
        for jargon in ("slot", "size check", "Colours I ", "comma-separated", "What it is for", "Trousers "):
            self.assertNotIn(jargon, about)

    def test_the_colours_are_swatches_to_tap_that_fill_the_same_two_fields(self):
        # Every colour Stilsmith knows is a swatch to tap, in the colour the plan and the pictures show for it, named as
        # the two text fields name it. The page sends the swatches hidden: app.js shows them, so that without
        # JavaScript the fields are typed in as before.
        page = self.client.get("/profile").data.decode()
        about = page[page.index('<form class="form" id="about-you"'):]
        about = about[:about.index("</form>")]
        self.assertIn('<div class="swatches" data-swatches hidden>', about, "the swatches are not left to the script to show")
        swatches = re.findall(r'<button type="button" class="swatch" data-colour="([^"]+)" aria-pressed="false">'
                              r'<i style="background:(#[0-9a-f]{6})">', about)
        self.assertEqual(swatches, [(c.label.lower(), c.hex) for c in colours.COLOURS.values()])
        self.assertEqual(len(swatches), 25)
        self.assertIn('role="group" aria-labelledby="colours-label"', about, "the swatches are named by their heading")
        self.assertIn('role="status"', about, "nothing tells a screen reader what a tap did")
        typed = about[about.index("data-typed-colours"):]
        self.assertNotIn("hidden", typed[:typed.index(">")], "without JavaScript the text fields would be hidden too")
        self.assertIn('name="liked" value="navy, grey, white, olive"', typed, "the example's colours, as the swatches read them")

        # What the swatches write after tapping navy, olive, then black twice is saved as typing it would be.
        form = {"top_size": "M", "waist": "32", "length": "32", "shoe": "43", "height_cm": "180", "weight_kg": "78",
                "budget": "1500", "liked": "navy, olive", "refused": "black", "use": "both", "shoes": "on",
                "outerwear": "on"}
        self.client.post("/profile", data=form)
        prof = profile_mod.load()
        self.assertEqual((prof["liked"], prof["refused"]), (["navy", "olive"], ["black"]))
        self.assertEqual(capsule.build_palette(prof["liked"], prof["refused"])["accent"], "olive")
        self.assertIn(("Accent", colours.get("olive")), capsule.plan_colours(prof, db.list_slots())["chips"],
                      "the plan's accent is not olive")
        self.assertIn("olive", {s["colour"] for s in db.list_slots()}, "no olive piece in the rebuilt plan")
        page = self.client.get("/profile").data.decode()
        self.assertIn('name="liked" value="navy, olive"', page)
        self.assertIn('name="refused" value="black"', page)

    def test_a_budget_change_plans_the_wardrobe_afresh_and_keeps_what_he_chose(self):
        # The budget sizes the plan (config/budget.toml): a new one plans the wardrobe afresh, as new colours do
        # (until 19 Nov 2026 it left the plan as it was). A product he chose by hand, and its lock, stay.
        s = self.first("knit")
        other = next(c for c in s.cands if c.available and c.id != s.chosen.id)
        self.post(f"/slot/{s.slot['id']}/pick", candidate=other.id)
        current = profile_mod.load()
        form = {"top_size": current["top_size"], "waist": current["waist"], "length": current["length"],
                "shoe": current["shoe"], "height_cm": current["height_cm"], "weight_kg": current["weight_kg"],
                "budget_choice": "600", "budget": "", "liked": "navy, grey, white, olive", "refused": "", "use": "both",
                "shoes": "on", "outerwear": "on", "owned": ""}
        before = {x["id"] for x in db.list_slots()}
        self.assertEqual(self.client.post("/profile", data=form).headers["Location"], "/outfits")
        after = {x["id"] for x in db.list_slots()}
        self.assertLess(before, after, "600 € plan the 300 € plan's pieces and more")
        self.assertEqual(capsule.count(db.list_slots()), 12)
        self.assertEqual(selection.build().budget, 600)
        view = self.view(s.slot["id"])
        self.assertEqual((view.chosen.id, view.state), (other.id, "locked"))

    def test_a_budget_of_999_is_accepted_by_the_field_and_saved(self):
        # The field had step="10": a browser refused 999 with a bubble of its own and never sent it.
        page = self.client.get("/profile").data.decode()
        field = dict(re.findall(r'([\w-]+)="([^"]*)"', re.search(r'<input [^>]*name="budget"[^>]*>', page).group(0)))
        self.assertEqual(field.get("id"), "budget", "the budget in the bar at the top leads to this field")
        self.assertIn(field.get("step", "1"), ("1", "any"), "a browser would refuse a budget that is not a multiple of the step")
        self.assertLessEqual(int(field.get("min", "0")), 999)
        current = profile_mod.load()
        form = {"top_size": current["top_size"], "waist": current["waist"], "length": current["length"],
                "shoe": current["shoe"], "height_cm": current["height_cm"], "weight_kg": current["weight_kg"],
                "budget": "999", "liked": "navy, grey, white, olive", "refused": "", "use": "both",
                "shoes": "on", "outerwear": "on", "owned": ""}
        self.client.post("/profile", data=form)
        self.assertEqual(selection.build().budget, 999)
        having.the_whole_plan(budget=False)     # the bar says the budget beside a total: with pieces in his wardrobe
        self.assertIn(f"of {eur(999)}", BudgetBar.phone_line(self.client.get("/profile").data.decode()))


class BudgetBar(AppCase):
    """The bar at the top of the wardrobe's pages. A phone shows it as one line ("1,073.20 € of 1,500 € ·
    426.80 € left"); the labels Total, Budget and Left are hidden there but stay in the page, for screen
    readers and for the walk-through, which reads the figures by them."""
    OLD_START = True        # a big wardrobe: the start every account had until 19 Nov 2026 (having.the_old_start)

    def setUp(self):
        super().setUp()
        having.the_whole_plan()     # pieces in his wardrobe and a budget he gave: the bar has figures to show

    @staticmethod
    def bar(page: str) -> str:
        return re.search(r'<section id="summary".*?</section>', page, re.S).group(0)

    @staticmethod
    def phone_line(page: str) -> str:
        """The bar's words as a phone shows them: without its labels."""
        text = re.sub(r"<[^>]+>", " ", re.sub(r'<span class="lbl">.*?</span>', "", BudgetBar.bar(page)))
        return html.unescape(re.sub(r"[ \t\r\n]+", " ", text)).strip()     # as a browser does: no-break spaces stay

    def labels(self, page: str) -> list[str]:
        return re.findall(r'<span class="lbl">(.*?)</span>', page)

    def test_one_line_with_every_figure_labelled_and_the_budget_leading_to_its_field(self):
        w = selection.build()
        self.assertGreaterEqual(w.remaining, 0)
        page = self.client.get("/").data.decode()
        self.assertTrue(self.phone_line(page).startswith(f"{eur(w.total)} of {eur(w.budget)} · {eur(w.remaining)} left"),
                        self.phone_line(page))
        self.assertEqual(self.labels(page), ["Total", "Budget", "Left"])
        first = re.search(r'<div class="num">(.*?)</div>', page).group(1)       # the walk-through reads the total here
        self.assertEqual(first, f'<span class="lbl">Total</span><b>{eur(w.total)}</b>')
        self.assertIn('<a href="/profile#budget"', page)
        self.assertIn('id="budget"', self.client.get("/profile").data.decode())

    def test_over_budget_says_by_how_much(self):
        profile_mod.save({**profile_mod.load(), "budget": 500})
        w = selection.build()
        page = self.client.get("/list").data.decode()
        self.assertIn('class="summary over"', page)
        self.assertIn(f"of {eur(500)} · Over by {eur(-w.remaining)}", self.phone_line(page))
        self.assertEqual(self.labels(page), ["Total", "Budget", "Over budget"])

    def test_pieces_with_nothing_to_buy_are_counted_in_the_bar(self):
        profile_mod.save({**profile_mod.load(), "shoe": "49"})   # no store makes a 49
        w = selection.build()
        self.assertGreaterEqual(w.n_unfilled, 1)
        self.assertIn('<span class="warn">', self.bar(self.client.get("/").data.decode()),
                      "phones show the line under the figures only when it has this count of missing pieces")
        self.assertNotIn("with nothing to buy yet", self.bar(self.client.get("/").data.decode()),
                         "with one reason, a phone says the reason itself")

    def test_a_phone_says_the_total_when_pieces_have_nothing_to_buy_for_more_than_one_reason(self):
        # "10 pieces not in the product list yet · 2 pieces not in stock in your size" wraps on a phone, and the bar
        # would then grow past the room kept for it (--bar-h). A phone shows the total; a screen reader hears it all.
        profile_mod.save({**profile_mod.load(), "shoe": "49", "refused": ["navy", "black", "grey"]})
        db.replace_slots(capsule.propose(profile_mod.load())[0])
        having.the_whole_plan()         # the new plan's pieces are in his wardrobe too
        w = selection.build()
        self.assertEqual(len(w.unfilled_words), 2, w.unfilled_words)
        self.assertEqual(w.n_nothing_to_buy, w.n_missing + w.n_no_size)
        bar = self.bar(self.client.get("/").data.decode())
        self.assertIn(f'<span class="why">{" · ".join(w.unfilled_words)}</span>', bar)
        self.assertIn(f'<span class="ph" aria-hidden="true">{w.n_nothing_to_buy} pieces with nothing to buy yet</span>', bar)


class RebuildingThePlan(AppCase):
    """Saving new colours, uses or owned things rebuilds the plan and keeps what was picked or marked as
    owned by hand. Only a plan changed on the plan page itself is left as it is, until you start over."""
    OLD_START = True        # a big wardrobe: the start every account had until 19 Nov 2026 (having.the_old_start)

    NEW = {"liked": "black, grey, white", "use": "office"}

    def profile_form(self, **changes) -> dict:
        """The Profile form as the page sends it: today's answers with these changes (None unticks a box)."""
        p = profile_mod.load()

        def names(keys):
            return ", ".join(colours.get(k).label.lower() for k in keys)

        form = {"top_size": p["top_size"], "waist": p["waist"], "length": p["length"], "shoe": p["shoe"],
                "height_cm": p["height_cm"], "weight_kg": p["weight_kg"], "budget": p["budget"],
                "liked": names(p["liked"]), "refused": names(p["refused"]), "use": p["use"], "owned": p["owned"],
                "shoes": "on" if p["shoes"] else None, "outerwear": "on" if p["outerwear"] else None}
        form.update(changes)
        return {k: v for k, v in form.items() if v is not None}

    def save_profile(self, **changes):
        return self.client.post("/profile", data=self.profile_form(**changes))

    def messages(self, url="/outfits") -> str:
        """What the next page says at the top, as the customer reads it (links kept as tags)."""
        page = self.client.get(url).data.decode()
        return " | ".join(html.unescape(m) for m in re.findall(r'<p class="flash" role="status">(.*?)</p>', page, re.S))

    def plan_kept(self, url="/profile") -> str:
        """The line a save of new answers says when it leaves a plan edited by hand as it is: its words, then its
        button and where that sends ("[Start over from my profile: /slots/repropose]"), or "" when there is none."""
        page = self.client.get(url).data.decode()
        found = re.search(r'<div class="flash plan-kept" role="status"><span>(.*?)</span>\s*<form method="post" '
                          r'action="([^"]+)"[^>]*>.*?<button class="link">(.*?)</button></form></div>', page, re.S)
        return f"{html.unescape(found.group(1))} [{found.group(3)}: {found.group(2)}]" if found else ""

    def test_a_swap_in_an_outfit_no_longer_stops_the_profile_from_applying(self):
        outfit = next(o for o in outfits.generate(selection.build(), limit=12)[0] if "white-tee" in o.slots)
        tee = self.view("white-tee")
        other = next(c for c in tee.cands if c.available and c.id != tee.chosen.id)
        swapped = self.post("/slot/white-tee/pick", candidate=other.id, outfit=outfit.sig)
        self.assertIn("/outfits?at=", swapped.headers["Location"], "swapped from inside the outfit")

        saved = self.save_profile(**self.NEW)
        self.assertEqual(saved.headers["Location"], "/outfits", "the new plan is shown on the model")
        used = {s["colour"] for s in db.list_slots()}
        self.assertTrue({"black", "grey", "white"} <= used, used)
        self.assertFalse(used & {"navy", "olive", "indigo", "dark-brown"}, "the example's other colours are gone")
        pieces = sum(s["qty"] for s in db.list_slots())
        self.assertEqual(self.messages(), f"Your plan now has {pieces} pieces in your colours. Kept your 1 hand-picked piece.")
        self.assertEqual(self.view("white-tee").chosen.id, other.id)

    def test_a_kept_choice_keeps_its_product_and_lock_and_owned_pieces_stay_owned(self):
        jumper = self.view("grey-merino-jumper")
        self.post("/slot/grey-merino-jumper/lock")          # freeze what the price level picked
        self.post("/slot/navy-tee/own")                      # "Own it" on the Wardrobe page
        self.save_profile(**{**self.NEW, "use": "both"})     # (both: two white tees; the office list has one)
        after = self.view("grey-merino-jumper")
        self.assertEqual((after.state, after.chosen.id), ("locked", jumper.chosen.id))
        tees = [(s.slot["colour"], s.qty, s.state) for s in selection.build().slots if s.garment.key == "tee"]
        self.assertEqual(tees, [("white", 1, "auto"), ("navy", 1, "owned"), ("black", 1, "auto"), ("grey", 1, "auto")],
                         "the navy tee you own takes the place of one of the two white tees, not both")
        self.assertIn("Kept your 1 hand-picked piece and the 1 you own.", self.messages())

    def test_a_choice_that_no_longer_fits_is_named(self):
        for slot_id in ("navy-merino-jumper", "indigo-jeans"):
            self.post(f"/slot/{slot_id}/lock")
        self.save_profile(**self.NEW)
        self.assertIn("Not kept: Navy merino jumper (not in your new colours), Indigo jeans (not in your new plan).",
                      self.messages())
        self.assertNotIn("Kept your", self.messages())
        self.assertFalse(any(s["locked"] for s in db.list_slots()))

    def test_a_kept_piece_keeps_its_id_so_its_product_is_still_on_offer(self):
        trousers = self.view("charcoal-tailored-trousers")
        other = next(c for c in trousers.cands if c.available and c.id != trousers.chosen.id)
        self.post("/slot/charcoal-tailored-trousers/pick", candidate=other.id)
        self.assertIn("charcoal-wool-trousers", [s["id"] for s in capsule.propose(
            {**profile_mod.load(), "liked": ["navy", "charcoal"]})[0]], "a fresh proposal names it differently")
        self.save_profile(liked="navy, charcoal")
        self.assertNotIn("charcoal-wool-trousers", [s["id"] for s in db.list_slots()])
        after = self.view("charcoal-tailored-trousers")
        self.assertEqual((after.state, after.chosen.id), ("locked", other.id))

    def test_a_kept_choice_that_left_the_catalogue_is_said_not_kept(self):
        db.update_slot("white-tee", locked=True, pick="gone-from-the-store")
        self.save_profile(**self.NEW)
        self.assertIn("Not kept: White tee (no longer in Stilsmith's product list).", self.messages())
        self.assertFalse(db.get_slot("white-tee")["locked"])

    def test_owned_lines_follow_the_profile_and_owned_marks_stay(self):
        self.save_profile(owned="white leather sneakers")
        self.assertTrue(db.get_slot("white-leather-sneakers")["owned"])
        self.post("/slot/stone-chinos/own")                  # marked by hand on the Wardrobe page
        self.save_profile(owned="", liked="black, grey, white")
        self.assertFalse(db.get_slot("white-leather-sneakers")["owned"], "a line deleted from the profile")
        self.assertTrue(db.get_slot("stone-chinos")["owned"], "a piece marked as owned by hand")
        self.assertIn("Kept the 1 piece you own.", self.messages())

    def test_something_owned_never_takes_the_place_of_a_piece_picked_by_hand(self):
        old, _ = capsule.propose(profile_mod.EXAMPLE)
        next(s for s in old if s["id"] == "white-tee").update(locked=True, pick="my-white-tee")
        two_white_tees = {**profile_mod.EXAMPLE, "use": "everyday", "budget": 90}      # and no other tee
        plan = capsule.rebuild({**two_white_tees, "owned": "black tee"}, old)
        tees = [(s["name"], s["qty"], s["owned"], s.get("pick")) for s in plan.slots if s["category"] == "tee"]
        self.assertEqual(tees, [("White tee", 2, False, "my-white-tee"), ("Black tee", 1, True, None)])
        self.assertEqual([s["id"] for s in plan.picked], ["white-tee"])
        # Without a choice made by hand, the black tee takes the place of one of the two white ones.
        slots, _ = capsule.propose({**two_white_tees, "owned": "black tee"})
        self.assertEqual([(s["name"], s["qty"], s["owned"]) for s in slots if s["category"] == "tee"],
                         [("White tee", 1, False), ("Black tee", 1, True)])

    def test_a_plan_edited_on_the_plan_page_is_never_rebuilt_without_asking(self):
        coat = db.get_slot("charcoal-wool-coat")
        self.client.post("/slots/charcoal-wool-coat/save", data={"name": "My charcoal coat", "category": coat["category"],
                                                                 "colour": coat["colour"], "qty": coat["qty"]})
        before = db.list_slots()
        saved = self.save_profile(**self.NEW)
        self.assertTrue(saved.headers["Location"].endswith("/profile"), "it stays on the profile")
        self.assertEqual(db.list_slots(), before, "the plan is exactly as it was edited")
        # Said in one line, with the button that plans it from these answers (the plan page has the same one).
        self.assertEqual(self.plan_kept(), "Profile saved. Your plan stays as you edited it. "
                                           "[Start over from my profile: /slots/repropose]")
        self.assertIn("Start over from my profile</button>", self.client.get("/slots").data.decode())
        self.client.post("/slots/repropose")                # Start over from my profile
        self.assertEqual(self.save_profile(liked="navy, grey").headers["Location"], "/outfits",
                         "after starting over, profile changes apply again")

    def test_adding_recolouring_or_removing_a_piece_counts_as_editing_the_plan(self):
        liked = iter(["black, grey, white", "navy, grey", "black, white", "grey, white"])

        def plan_stays(what):
            before = db.list_slots()
            self.assertTrue(self.save_profile(liked=next(liked)).headers["Location"].endswith("/profile"), what)
            self.assertEqual(db.list_slots(), before, what)
            self.client.post("/slots/repropose")             # start over for the next one

        self.client.post("/slots/add", data={"name": "", "category": "overshirt", "colour": "rust", "qty": "1"})
        plan_stays("a piece added")
        first = db.list_slots()[0]
        self.client.post(f"/slots/{first['id']}/save", data={"name": first["name"], "category": first["category"],
                                                             "colour": "rust", "qty": first["qty"]})
        plan_stays("a piece recoloured")
        self.client.post(f"/slots/{db.list_slots()[-1]['id']}/delete")
        plan_stays("a piece removed")
        same = db.list_slots()[0]
        self.client.post(f"/slots/{same['id']}/save", data={k: same[k] for k in ("name", "category", "colour", "qty", "keywords")})
        self.assertEqual(self.save_profile(liked=next(liked)).headers["Location"], "/outfits",
                         "pressing Save on the plan page without changing anything is no edit")

    def test_sizes_alone_stay_on_the_profile(self):
        # (A budget sizes the plan since 19 Nov 2026: a new one plans it afresh, test_budget.py.)
        self.save_profile()                                  # the customer's own answers, saved once before
        self.messages()                                      # (what that save said, read on the outfits)
        self.post("/slot/white-oxford-shirt/lock")
        before = db.list_slots()
        saved = self.save_profile(top_size="L", waist="33")
        self.assertTrue(saved.headers["Location"].endswith("/profile"))
        self.assertEqual(db.list_slots(), before, "every piece, choice and lock as it was")
        self.assertEqual(self.messages("/profile"), 'Profile saved. <a href="/outfits">See your outfits</a>')

    def test_the_first_save_shows_the_outfits_even_when_only_sizes_changed(self):
        # A new customer's first save of his Profile leads to the outfits. With the colours, the use and the budget
        # the plan started with kept, the plan is already built from them: it stays as it is.
        self.assertTrue(profile_mod.load()["example"])
        self.post("/slot/white-oxford-shirt/lock")
        before = db.list_slots()
        saved = self.save_profile(top_size="L")
        self.assertEqual(saved.headers["Location"], "/outfits")
        self.assertEqual(db.list_slots(), before, "every piece, choice and lock as it was")
        self.assertEqual(self.messages(), "Profile saved.")
        self.assertFalse(profile_mod.load()["example"])

    @staticmethod
    def from_before_plan_edited(customised) -> None:
        """This account as it was before the setting "plan_edited": one setting, "slots_customised", for every change
        made by hand (a lock and a choice too), or none at all. Then the start that brings the database to version 11
        (db._plan_edited_from_before)."""
        with db.connect() as con:
            con.execute("DELETE FROM settings WHERE user_id = ? AND key = 'plan_edited'", (db.uid(),))
            con.execute("PRAGMA user_version = 10")
        if customised is not None:
            db.set_setting("slots_customised", customised)
        db.init()

    def test_an_older_account_that_only_locked_a_product_counts_as_edited_as_it_cannot_be_told_apart(self):
        # Whether "slots_customised" stood for a lock or for an edit was told by comparing the plan with the one its
        # answers propose. Since the plan follows the budget that can no longer be done, so the plan counts as
        # edited: new answers leave it as it is and say how to rebuild it, never without asking.
        self.post("/slot/charcoal-wool-coat/lock")
        before = db.list_slots()
        self.from_before_plan_edited(True)
        self.assertIs(db.get_setting("plan_edited"), True)
        self.assertTrue(self.save_profile(**self.NEW).headers["Location"].endswith("/profile"))
        self.assertEqual(db.list_slots(), before)
        self.assertIn("Profile saved. Your plan stays as you edited it.", self.plan_kept())
        self.client.post("/slots/repropose")                # Start over from my profile: the new answers apply
        self.assertIn("black", {s["colour"] for s in db.list_slots()})
        self.assertIs(db.get_setting("plan_edited"), False)

    def test_an_older_account_with_a_plan_edited_by_hand_keeps_it(self):
        db.update_slot("charcoal-wool-coat", name="My charcoal coat")       # edited before plan_edited existed
        before = db.list_slots()
        self.from_before_plan_edited(True)
        self.assertTrue(self.save_profile(**self.NEW).headers["Location"].endswith("/profile"))
        self.assertEqual(db.list_slots(), before)
        self.assertIs(db.get_setting("plan_edited"), True)

    def test_an_older_account_that_started_over_gets_new_answers_applied(self):
        self.from_before_plan_edited(False)                  # "Start over" was the last change made by hand
        self.assertIs(db.get_setting("plan_edited"), False)
        self.assertEqual(self.save_profile(**self.NEW).headers["Location"], "/outfits")
        self.assertIn("black", {s["colour"] for s in db.list_slots()})

    def test_an_older_account_that_never_changed_its_plan_gets_new_answers_applied(self):
        self.from_before_plan_edited(None)                   # no change made by hand ever wrote a setting
        self.assertIsNone(db.get_setting("plan_edited"))
        self.assertEqual(self.save_profile(**self.NEW).headers["Location"], "/outfits")
        self.assertIn("black", {s["colour"] for s in db.list_slots()})


class PiecesWithNothingToBuy(AppCase):
    """A piece the product list has nothing for says so, and offers the colours Stilsmith has in one tap
    (the published list is tested in test_production.py; this is your own machine)."""
    OLD_START = True        # a big wardrobe: the start every account had until 19 Nov 2026 (having.the_old_start)

    @staticmethod
    def collected(slot_id, sku, colour):
        return {"id": f"weekday-{sku}", "slot_id": slot_id, "store": "weekday", "name": "Pullover", "slug": "pullover",
                "price": 39.95, "colour": colour, "colour_hex": None, "sizes_all": ["M"], "sizes_in_stock": ["M"],
                "url": "https://www.example.com/de/", "image_url": "", "source": "collected"}

    def test_on_your_own_machine_the_colours_on_offer_are_those_collected(self):
        catalog.save({"source": "collected", "collected_at": "2026-11-11T17:00:00+01:00", "stores": {}, "candidates": [
            self.collected("grey-merino-jumper", "1", "Grau"), self.collected("navy-merino-jumper", "2", "Marineblau"),
            {**self.collected("navy-merino-jumper", "3", "Schwarz"), "source": "manual"}]})     # yours: not on offer
        on_offer = shared.colours_on_offer("knit")
        ids = {key: {product["id"] for product in products} for key, products in on_offer.items()}
        self.assertEqual((ids["grey"], ids["navy"]), ({"weekday-1"}, {"weekday-2"}))
        self.assertNotIn("black", on_offer)
        self.assertEqual(shared.colours_on_offer("coat"), {})

        # A black jumper added on the plan page could only copy one of the two: nothing is offered, and it says why,
        # truly: Stilsmith's grey and navy knitwear is there, as the grey and the navy jumper.
        self.client.post("/slots/add", data={"name": "", "category": "knit", "colour": "black", "qty": "1"})
        jumper = selection.build().get("black-jumper")
        self.assertEqual((jumper.note, jumper.offers), ("Not in Stilsmith's product list in black yet", []))
        page = html.unescape(self.client.get("/slot/black-jumper").data.decode())
        self.assertIn("Stilsmith's knitwear in other colours you wear is already in your plan, so this piece is left out "
                      "of your outfits and your total.", page)
        self.assertNotIn("Stilsmith has no knitwear", page)
        self.assertIn("python -m wardrobe refresh --slot black-jumper", page)
        having.the_whole_plan()         # the Wardrobe page shows the pieces of his wardrobe: here, all of the plan
        self.assertIn("Stilsmith has no coats yet", html.unescape(self.client.get("/").data.decode()))
        self.assertEqual(self.client.post("/slot/black-jumper/colour", data={"colour": "grey"}).status_code, 409)

    def test_a_new_colour_renames_a_piece_named_after_its_colour(self):
        from wardrobe.app import recoloured_name
        self.assertEqual(recoloured_name("Black wool blazer", "black", "navy"), "Navy wool blazer")
        self.assertEqual(recoloured_name("Light grey tee", "light-grey", "navy"), "Navy tee")
        self.assertEqual(recoloured_name("Black tee", "black", "light-grey"), "Light grey tee")
        self.assertEqual(recoloured_name("black tee", "black", "green"), "forest green tee")
        self.assertEqual(recoloured_name("My lucky blazer", "black", "navy"), "My lucky blazer")
        self.assertEqual(recoloured_name("Blackwatch shirt", "black", "navy"), "Blackwatch shirt")

    def test_the_demo_has_something_for_every_piece(self):
        w = selection.build()
        self.assertEqual((w.n_missing, w.n_no_size, w.n_no_price, w.unfilled_words), (0, 0, 0, []))
        self.assertFalse([s.slot["name"] for s in w.slots if s.offers or s.left_out])
        self.assertNotIn("not in the product list", self.client.get("/").data.decode())


class BuyingInYourSizes(AppCase):
    """Buy this outfit and the shopping list: the sizes to order in, said first, and honestly while they are
    the example's; the product's photo and the store's link on every line; and what the prices leave out."""
    OLD_START = True        # a big wardrobe: the start every account had until 19 Nov 2026 (having.the_old_start)

    profile_form = RebuildingThePlan.profile_form       # the Profile form as the page sends it
    EXAMPLE_SIZES = "Your sizes: Tops M · Trousers W32 L32 · Shoes 43 · Change"
    # Until he has given his sizes, the line says so plainly, with the sizes every line below is in.
    WARNING = ("You have not given your sizes yet. Until you do, every size here is our example size: Tops M · "
               "Trousers W32 L32 · Shoes 43 · Give your sizes")

    def setUp(self):
        super().setUp()
        having.the_whole_plan()     # the shopping list is of his wardrobe: here, every piece of the plan

    def outfit(self):
        return outfits.generate(selection.build(), limit=1)[0][0]

    def read(self, url, **query) -> str:
        """A page as the customer reads it: tags dropped, spaces collapsed."""
        page = self.client.get(url, query_string=query).data.decode()
        return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", page)).split())

    def both(self) -> dict:
        return {"buy": self.read("/outfits/buy", at=self.outfit().sig), "list": self.read("/list")}

    def test_a_new_account_is_told_its_sizes_are_the_examples(self):
        self.assertTrue(profile_mod.sizes_unconfirmed(profile_mod.load()))
        for name, page in self.both().items():
            self.assertNotIn("Your sizes:", page, name)       # nothing calls the example's sizes his
            self.assertIn(self.WARNING + " These are my sizes", page, name)
        buy = self.client.get("/outfits/buy", query_string={"at": self.outfit().sig}).data.decode()
        self.assertIn('<a href="/profile#sizes">Give your sizes', buy)
        self.assertNotIn('class="your-sizes example"', buy, "a plain line, not a coloured box")
        self.assertIn('<h2 class="sec" id="sizes">Sizes</h2>', self.client.get("/profile").data.decode(), "where Change leads")

    def test_a_profile_saved_with_only_new_colours_still_has_the_example_sizes(self):
        # Any save clears profile["example"], also this one, which left the sizes at M, W32 L32 and 43.
        self.client.post("/profile", data=self.profile_form(liked="black, white"))
        self.assertFalse(profile_mod.load()["example"])
        for name, page in self.both().items():
            self.assertNotIn("Your sizes:", page, name)
            self.assertIn(self.WARNING, page, name)

    def test_these_are_my_sizes_takes_the_warning_away(self):
        back = self.client.post("/profile/sizes-ok", data={"at": self.outfit().sig})
        self.assertTrue(back.headers["Location"].startswith("/outfits/buy?at="), "back to the Buy page it was pressed on")
        self.assertIn("Sizes saved.", self.client.get(back.headers["Location"]).data.decode())
        for name, page in self.both().items():
            self.assertIn(self.EXAMPLE_SIZES, page, name)         # still said: they are his own now
            self.assertNotIn("example size", page, name)
            self.assertNotIn("These are my sizes", page, name)
        self.assertEqual(self.client.post("/profile/sizes-ok").headers["Location"], "/list", "pressed on the list")

    def test_other_sizes_saved_on_the_profile_take_the_warning_away(self):
        self.client.post("/profile", data=self.profile_form(top_size="L", waist="34", length="30", shoe="44"))
        for name, page in self.both().items():
            self.assertIn("Your sizes: Tops L · Trousers W34 L30 · Shoes 44 · Change", page, name)
            self.assertNotIn("example size", page, name)
        # Typed in by the customer, even the example's own sizes are his: the warning does not come back.
        self.client.post("/profile", data=self.profile_form(top_size="M", waist="32", length="32", shoe="43"))
        self.assertIn(self.EXAMPLE_SIZES, self.both()["list"])
        self.assertNotIn("example size", self.both()["list"])

    def test_one_size_written_two_ways_is_the_same_size(self):
        example = profile_mod.EXAMPLE
        self.assertTrue(profile_mod.same_sizes({**example, "top_size": "m", "waist": "32", "shoe": "43.0"}, example))
        self.assertTrue(profile_mod.same_sizes({**example, "shoe": "43,0"}, example))
        self.assertFalse(profile_mod.same_sizes({**example, "shoe": "42.5"}, example))
        self.assertFalse(profile_mod.same_sizes({**example, "length": 34}, example))

    def test_every_line_shows_the_products_photo_or_colour_and_links_to_the_store(self):
        w, outfit = selection.build(), self.outfit()
        seen = []
        for url, query, sl in (("/outfits/buy", {"at": outfit.sig}, export.build(w, only=outfit.slots)),
                               ("/list", {}, export.build(w))):
            page = self.client.get(url, query_string=query).data.decode()
            shown = re.findall(r'<li class="buy">(.*?)</li>', page, re.S)
            lines = [line for g in sl.groups for line in g.lines]
            self.assertEqual(len(shown), len(lines), url)
            self.assertGreaterEqual(len(lines), 2, url)
            seen += lines
            for html_line, line in zip(shown, lines):
                # The swatch of the product's colour is always there: it shows where the photo is missing.
                swatch = f'<span class="pic{"" if line.image_url else " noimg"}" style="--sw:{line.hex};'
                self.assertIn(swatch, html_line)
                if line.image_url:
                    self.assertIn(f'<img src="{escape(line.image_url)}"', html_line)
                # The product's name in one language: English where every word is known, otherwise the store's own
                # (German). The store's own words beside an English name are on the piece's card only.
                said = english.name(line.product)
                self.assertIn(f'<span lang="{"en" if said else "de"}">{escape(said or line.product)}</span>', html_line)
                # The line's main action is one button to the product at its store that says the store and the size
                # to order (review N1): "Open at COS, order M".
                # Said as the line says the size: how many where more than one, "(example size)" until he gives his.
                store = next(g.label for g in sl.groups if line in g.lines)
                example = " (example size)" if profile_mod.sizes_unconfirmed(profile_mod.load()) else ""
                words = str(self.client.application.jinja_env.get_template("_macros.html").module.order_words(
                    line, store, bool(example)))
                self.assertTrue(words.startswith(f"Open at {store}, "), words)
                self.assertIn(f'<a class="btn buy-go" href="{escape(weblink(line.url))}" target="_blank" '
                              f'rel="noopener noreferrer">{escape(words)}&nbsp;', html_line)
                self.assertIn(f"Size: <b>{escape(line.size)}</b>{example}", html_line)
                self.assertEqual(html_line.count('target="_blank"'), 1, "one way to the store per line, not two")
                if said:
                    self.assertNotIn(f'>{escape(line.product)}<', html_line, "one language per name on a row")
                self.assertIn(f'Colour: <span lang="de">{escape(line.colour)}</span> · Size: <b>{escape(line.size)}</b>',
                              html_line)
        # Both kinds were checked: the demo data has products with a photo and one without (the chinos of Weekday
        # and OTTO).
        self.assertTrue(any(line.image_url for line in seen) and not all(line.image_url for line in seen))

    def test_a_lines_button_says_the_size_as_truthfully_as_the_line(self):
        # Every case of the size a line can say: the store's label, the usual size to check, nothing known.
        from types import SimpleNamespace as Line
        words = self.client.application.jinja_env.get_template("_macros.html").module.order_words
        self.assertEqual(str(words(Line(size="M", qty=1), "COS", False)), "Open at COS, order M")
        self.assertEqual(str(words(Line(size="M", qty=2), "COS", False)), "Open at COS, order 2 in M")
        self.assertEqual(str(words(Line(size="M", qty=1), "COS", True)), "Open at COS, order M (example size)")
        self.assertEqual(str(words(Line(size="M (check)", qty=1), "COS", False)), "Open at COS, order M (check)")
        self.assertEqual(str(words(Line(size="check", qty=1), "Weekday", True)), "Open at Weekday, choose your size there")
        self.assertEqual(str(words(Line(size="43 (check)", qty=1), "COS", True)), "Open at COS, order 43 (example size, check)")

    def test_the_buy_page_leads_with_the_outfits_total_and_says_what_the_prices_leave_out(self):
        outfit = self.outfit()
        page = self.client.get("/outfits/buy", query_string={"at": outfit.sig}).data.decode()
        self.assertNotIn('id="summary"', page, "no budget bar: the wardrobe's total is not this outfit's")
        self.assertIn(f'<p class="buy-head"><b>{eur(outfit.cost)}</b>', page)
        self.assertIn(f"{outfit.label} · {len(outfit.pieces)} pieces · prices and stock as of ", page)
        # A piece of it he owns is not bought: the count says what is.
        self.post(f"/slot/{outfit.slots[0]}/own")
        owning = self.client.get("/outfits/buy", query_string={"at": outfit.sig}).data.decode()
        self.assertIn(f"{outfit.label} · {len(outfit.pieces) - 1} pieces to buy · prices and stock as of ", owning)
        self.assertIn('id="summary"', self.client.get("/list").data.decode(), "the list keeps it")
        for name, words in self.both().items():
            self.assertIn("Prices include VAT. Each store adds its own delivery costs at checkout.", words, name)
            self.assertIn("You pay once per store, as each has its own basket and checkout.", words, name)
        self.assertIn("Prices include VAT. Each store adds its own delivery costs at checkout.",
                      self.client.get("/list.md").data.decode())

    def test_what_you_own_is_named_the_same_way_everywhere(self):
        outfit = self.outfit()
        self.post(f"/slot/{outfit.slots[-1]}/own")
        for page in (self.read("/outfits/buy", at=outfit.sig), self.read("/list"), self.read("/list.md")):
            self.assertIn("You already own", page)
            self.assertNotIn("Already yours", page)
            self.assertNotIn("Already own", page)


class YourSizesForEachCustomer(ProductionCase):
    def test_keeping_the_example_sizes_needs_the_pages_token_and_is_for_that_customer_only(self):
        ada, bob = self.member("ada@example.com"), self.member("bob@example.com")
        for email in ("ada@example.com", "bob@example.com"):
            with db.as_user(self.user_id(email)):
                having.the_whole_plan()         # each has pieces on his shopping list
        self.assertEqual(ada.post("/profile/sizes-ok").status_code, 400, "no token")
        self.assertEqual(self.post(ada, "/profile/sizes-ok").headers["Location"], "/list")
        self.assertNotIn("You have not given your sizes yet", html.unescape(ada.get("/list").data.decode()))
        self.assertIn("You have not given your sizes yet", html.unescape(bob.get("/list").data.decode()))


class Outfits(AppCase):
    OLD_START = True        # a big wardrobe: the start every account had until 19 Nov 2026 (having.the_old_start)
    def test_outfits_are_complete_and_coherent(self):
        w = selection.build()
        boards, total = outfits.generate(w, limit=24)
        self.assertEqual(len(boards), 24)
        self.assertGreater(total, 24)
        order = ["outer", "mid", "top", "bottom", "shoes"]
        for o in boards:
            layers = [("mid" if p.layer == "top" and i < len(o.pieces) - 1 and o.pieces[i + 1].layer == "top"
                       else p.layer) for i, p in enumerate(o.pieces)]
            self.assertEqual(layers, sorted(layers, key=order.index), "top-to-bottom order")
            self.assertIn("bottom", layers)
            self.assertIn("top", layers)
            self.assertIn("shoes", layers)
            accents = {p.colour.family for p in o.pieces if not p.colour.neutral}
            self.assertLessEqual(len(accents), 1)
            low = max(p.view.garment.formality[0] for p in o.pieces)
            high = min(p.view.garment.formality[1] for p in o.pieces)
            self.assertLessEqual(low, high)

    def test_every_piece_gets_an_outing(self):
        w = selection.build()
        boards, _ = outfits.generate(w, limit=24)
        shown = {p.view.slot["id"] for o in boards for p in o.pieces}
        self.assertEqual(shown, {s.slot["id"] for s in w.slots})

    def test_occasion_filter_and_shuffle(self):
        w = selection.build()
        office, _ = outfits.generate(w, occasion="office", limit=12)
        everyday, _ = outfits.generate(w, occasion="everyday", limit=12)
        self.assertTrue(all(o.level >= 3 for o in office))
        self.assertTrue(all(o.level <= 3 for o in everyday))
        a, _ = outfits.generate(w, limit=12, seed=1)
        b, _ = outfits.generate(w, limit=12, seed=2)
        self.assertNotEqual([o.key for o in a], [o.key for o in b])
        again, _ = outfits.generate(w, limit=12, seed=1)
        self.assertEqual([o.key for o in a], [o.key for o in again])

    def test_owned_pieces_still_appear_in_outfits(self):
        s = self.first("sneakers")
        self.post(f"/slot/{s.slot['id']}/own")
        boards, _ = outfits.generate(selection.build(), limit=12)
        owned = [p for o in boards for p in o.pieces if p.owned]
        self.assertTrue(owned)
        self.assertTrue(all(p.price == 0 for p in owned))
        self.assertIn(b"Owned", self.client.get("/outfits").data)


class EditingTheRules(AppCase):
    """config/scoring.toml is meant to be edited by hand — on a copy here."""

    def setUp(self):
        super().setUp()
        self.real_dir = config.CONFIG_DIR
        self.tmp = Path(tempfile.mkdtemp(prefix="capsule-config-"))
        shutil.copytree(self.real_dir, self.tmp / "config")
        config.CONFIG_DIR = self.tmp / "config"
        config._cache.clear()

    def tearDown(self):
        config.CONFIG_DIR = self.real_dir
        config._cache.clear()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def edit(self, old, new):
        path = config.CONFIG_DIR / "scoring.toml"
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def test_a_rule_change_applies_on_the_next_page_load(self):
        knit = self.first("knit")
        merino = next(c for c in knit.cands if c.fabric == "100% merino")
        self.edit("merino    = 100", "merino    = 40")
        again = next(c for c in self.view(knit.slot["id"]).cands if c.id == merino.id)
        self.assertLess(again.score.total, merino.score.total - 20)

    def test_a_typo_gets_a_readable_page_not_a_crash(self):
        self.edit("[weights]", "[weights")
        r = self.client.get("/")
        self.assertEqual(r.status_code, 500)
        self.assertIn(b"config/scoring.toml has a syntax error", r.data)
        # On your own machine the page is for the one who edits the files (production shows Stilsmith's own 500 page).
        self.assertIn(b"A config file needs fixing", r.data)
        self.assertIn(b"Fix the file, save it, and reload this page", r.data)

    def test_a_nonsense_value_is_named(self):
        self.edit("polyester      = 25", 'polyester      = "low"')
        r = self.client.get("/")
        self.assertEqual(r.status_code, 500)
        self.assertIn(b"fabric.fibres.polyester must be a number", r.data)

    def test_price_bands_must_be_in_order(self):
        self.edit("fair             = [7, 40]", "fair             = [70, 40]")
        r = self.client.get("/")
        self.assertEqual(r.status_code, 500)
        self.assertIn(b"price.bands.tee", r.data)


class Safety(AppCase):
    OLD_START = True        # a big wardrobe: the start every account had until 19 Nov 2026 (having.the_old_start)
    def test_only_web_addresses_become_links(self):
        self.assertEqual(weblink("https://www.example.com/de-de/x"), "https://www.example.com/de-de/x")
        self.assertEqual(weblink("javascript:alert(1)"), "#")
        self.assertEqual(weblink(None), "#")

    def test_try_on_is_an_extension_point_not_a_feature(self):
        self.assertNotIn(b"Try on", self.client.get("/outfits").data)
        refused = self.client.post("/outfits/tryon")
        self.assertEqual(refused.status_code, 501)
        self.assertIn("Trying outfits on yourself isn&#39;t built yet.", refused.get_data(as_text=True))
        self.assertNotIn("tryon.py", refused.get_data(as_text=True), "a file name, on a page customers can see")

    def test_unpriced_items_are_never_picked_automatically(self):
        s = self.first("coat")
        data = catalog.load()
        for cand in data["candidates"]:
            if cand["id"] == s.chosen.id:
                cand["price"] = 0
        catalog.save(data)
        self.set_mode("cheapest")
        after = self.view(s.slot["id"])
        self.assertNotEqual(after.chosen.id, s.chosen.id)
        self.assertGreater(after.chosen.price, 0)
        # Nor by hand: the page says where to add the price, in the customer's words ("piece", not "slot").
        refused = self.client.post(f"/slot/{s.slot['id']}/pick", data={"candidate": s.chosen.id})
        self.assertEqual(refused.status_code, 409)
        self.assertIn("That item has no price yet. Add its price on the piece&#39;s page first.",
                      refused.get_data(as_text=True))


class DemoData(AppCase):
    def test_rebuilding_keeps_ids_stable_so_locks_survive(self):
        from wardrobe import mock
        first = [c["id"] for c in mock.build(db.list_slots())["candidates"]]
        second = [c["id"] for c in mock.build(db.list_slots())["candidates"]]
        self.assertEqual(first, second)
        self.assertEqual(len(first), len(set(first)))

    def test_demo_rebuild_never_overwrites_collected_data(self):
        from wardrobe.__main__ import main
        data = catalog.load()
        catalog.save({**data, "source": "collected"})
        with self.assertRaises(SystemExit):
            main(["mock"])
        self.assertEqual(catalog.load()["source"], "collected")


if __name__ == "__main__":
    unittest.main()
