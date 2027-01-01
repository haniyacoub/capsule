"""Size check, saved outfits, and the shopping list."""
import re
import unittest
from pathlib import Path

from wardrobe import catalog, db, export, outfits, paths, programmes, selection, sizecheck, sizes, yes
from wardrobe import profile as profile_mod
from wardrobe.app import create_app

from . import having

HX = {"HX-Request": "true"}
CHARTS = sizes.load_charts()
ME = {**profile_mod.EXAMPLE, "top_size": "M", "waist": 32, "length": 32, "shoe": "43",
      "height_cm": 180, "weight_kg": 78}
IN_STOCK = sizes.SizeStatus(True, "M", "M in stock")


def check(category="knit", store="cos", fit="regular", size=IN_STOCK, **profile):
    data = {"store": store, "fit": fit}
    return sizecheck.check(data, size, {**ME, **profile}, category, CHARTS)


def notes(category="knit", store="cos", fit="regular", size=IN_STOCK, **profile):
    return check(category, store, fit, size, **profile).notes


class SizeCheck(unittest.TestCase):
    def test_nothing_to_say_about_a_regular_item_in_your_size(self):
        self.assertEqual(notes(), [])

    def test_oversized_and_slim_cuts_are_flagged(self):
        # The cut is the card's "Fit:" line, not one of the notes about your size.
        self.assertEqual((check(fit="oversized").fit, check(fit="oversized").fit_flag),
                         ("oversized, runs large. Size down for a regular fit.", True))
        self.assertEqual((check(fit="slim").fit, check(fit="slim").fit_flag), ("slim, sits close to the body.", True))
        self.assertEqual((check(fit="relaxed").fit, check(fit="relaxed").fit_flag), ("relaxed", False),
                         "only the two cuts the spec names are flagged")
        self.assertEqual((check().fit, check().fit_flag), ("", False), "a regular cut says nothing")
        for fit in ("oversized", "slim", "relaxed"):
            self.assertEqual(notes(fit=fit), [], fit)
        # height and weight tune the advice
        self.assertEqual(check(fit="oversized", height_cm=185, weight_kg=68).fit,
                         "oversized, runs large. On a slim build it looks bigger still: consider one size down.")
        self.assertEqual(check(fit="slim", height_cm=175, weight_kg=88).fit,
                         "slim, sits close to the body. Consider one size up.")
        self.assertNotIn("one size up", check(fit="slim").fit)

    def test_between_sizes_by_the_stores_chart(self):
        self.assertEqual(notes(), [], "no chest entered: no chart check")
        border = notes(chest_cm=98)                      # COS: M ends and L begins at 98
        self.assertTrue(any("Between sizes at COS" in n and "M" in n and "L" in n for n in border), border)
        other = notes(chest_cm=100)                      # squarely an L at COS
        self.assertTrue(any("COS's chart puts a 100 cm chest in L; you entered M" in n for n in other), other)
        self.assertEqual(notes(store="weekday", chest_cm=98), [], "the same chest is a plain M at Weekday")
        self.assertTrue(any("outside" in n for n in notes(chest_cm=140)))

    def test_trouser_waist_against_the_chart(self):
        label_42 = sizes.SizeStatus(True, "42", "42 in stock")
        at_border = notes("trousers", "zara", size=label_42, waist_cm=86)
        self.assertTrue(any("Between sizes at Zara" in n and "42" in n and "44" in n for n in at_border), at_border)
        disagree = notes("trousers", "zara", size=label_42, waist_cm=92)
        self.assertTrue(any("puts an 92 cm waist in 46" in n for n in disagree), disagree)

    def test_half_shoe_sizes_and_odd_lengths(self):
        shoes = notes("sneakers", size=sizes.SizeStatus(True, "43", "43 in stock"), shoe="42.5")
        self.assertTrue(any("between 42 and 43" in n for n in shoes), shoes)
        jeans = notes("jeans", "weekday", size=sizes.SizeStatus(True, "32/34", "32/34 in stock"), length=33)
        self.assertTrue(any("length 33" in n and "34" in n for n in jeans), jeans)

    def test_one_length_garments_for_tall_and_short_people(self):
        self.assertTrue(any("192 cm" in n for n in notes("coat", height_cm=192)))
        self.assertTrue(any("run long" in n for n in notes("trousers", height_cm=166)))
        self.assertEqual(notes("coat", height_cm=180), [])
        with_length = sizes.SizeStatus(True, "32/32", "32/32 in stock")
        self.assertEqual(notes("jeans", "weekday", size=with_length, height_cm=195), [], "jeans come in lengths")
        self.assertEqual(notes("tee", height_cm=195), [], "a tee's length is not flagged")

    def test_missing_size_information_is_said_out_loud(self):
        # Truthfully: nobody opened the store's product page, so the sizes were not checked, at a store named.
        unknown = sizes.SizeStatus(True, None, "unknown", known=False)
        self.assertEqual(notes(size=unknown)[-1], "Sizes not checked at COS: look on its page before you buy.")
        self.assertEqual(notes(store="weekday", size=unknown)[-1],
                         "Sizes not checked at Weekday: look on its page before you buy.")

    def test_the_likely_label_when_a_store_gives_no_sizes(self):
        for store, category, expected in [("cos", "tee", "M"), ("cos", "coat", "M / 48"), ("cos", "trousers", "48"),
                                          ("zara", "chinos", "42"), ("weekday", "jeans", "32/32"), ("cos", "boots", "43")]:
            self.assertEqual(sizecheck.usual_size(ME, category, store, CHARTS), expected, (store, category))

    def test_chart_lookup(self):
        table = {"S": [90, 94], "M": [94, 98], "L": [98, 102]}
        self.assertEqual(sizecheck.by_chart(table, 96, 1.5), ("M", None))
        self.assertEqual(sizecheck.by_chart(table, 97, 1.5), ("M", "L"))
        self.assertEqual(sizecheck.by_chart(table, 94.5, 1.5), ("M", "S"))
        self.assertEqual(sizecheck.by_chart(table, 102, 1.5), ("L", None))
        self.assertEqual(sizecheck.by_chart(table, 80, 1.5), (None, None))


class AppCase(unittest.TestCase):
    def setUp(self):
        for path in (paths.DB_PATH, paths.CATALOG_PATH):
            path.unlink(missing_ok=True)
        catalog._cache = None
        self.client = create_app().test_client()


class SizeCheckInTheApp(AppCase):
    def test_body_measurements_are_optional_and_feed_the_check(self):
        form = {"top_size": "M", "waist": "32", "length": "32", "shoe": "43", "height_cm": "180",
                "weight_kg": "78", "budget": "1500", "liked": "navy, grey, white, olive", "refused": "",
                "use": "both", "shoes": "on", "outerwear": "on", "owned": "", "chest_cm": "", "waist_cm": ""}
        self.client.post("/profile", data=form)
        self.assertIsNone(profile_mod.load()["chest_cm"])
        self.client.post("/profile", data={**form, "chest_cm": "98,5", "waist_cm": "abc"})
        prof = profile_mod.load()
        self.assertEqual((prof["chest_cm"], prof["waist_cm"]), (98.5, None))
        flagged = [c for s in selection.build().slots for c in s.cands
                   if any("chest" in n for n in c.check.notes)]
        self.assertTrue(flagged, "tops now carry chart notes")

    def test_notes_show_on_the_slot_page_and_the_card(self):
        w = selection.build()
        view = next(s for s in w.slots if any(c.data["fit"] == "oversized" and c.available for c in s.cands))
        cand = next(c for c in view.cands if c.data["fit"] == "oversized" and c.available)
        said = "Fit: oversized, runs large. Size down for a regular fit."
        self.assertIn(said, self.client.get(f"/slot/{view.slot['id']}").data.decode())
        having.the_whole_plan()         # the piece is in his wardrobe, so its card is on the Wardrobe page
        self.client.post(f"/slot/{view.slot['id']}/pick", data={"candidate": cand.id}, headers=HX)
        self.assertIn(said, self.client.get("/").data.decode())

    def test_the_size_to_order_is_the_stores_own_label(self):
        w = selection.build()
        trousers = next(s for s in w.slots if s.garment.key == "trousers")
        labels = {c.data["store"]: c.size_to_order for c in trousers.cands}
        self.assertEqual(labels["cos"], "48")                     # W32 at COS
        self.assertEqual(labels["weekday"], "48")
        jeans = next(s for s in w.slots if s.garment.key == "jeans")
        labels = {c.data["store"]: c.size_to_order for c in jeans.cands}
        self.assertEqual(labels["weekday"], "32/32")              # W32 L32 on Weekday's jeans: the same waist, its own label


class SavedOutfits(AppCase):
    def first_key(self):
        boards, _ = outfits.generate(selection.build(), limit=4)
        return boards[0].key, boards[0]

    def test_save_and_unsave_with_the_heart(self):
        key, outfit = self.first_key()
        r = self.client.post("/outfits/save", data={"key": key}, headers=HX)
        self.assertEqual(r.status_code, 200)
        self.assertIn('<span>Take out of my wardrobe</span>', r.data.decode())
        self.assertEqual(db.saved_keys(), {key})
        page = self.client.get("/my-outfits").data.decode()
        self.assertIn(f'id="outfit-{key}"', page)
        self.assertIn("My outfits 1</a>", page)
        self.assertNotIn("/my-outfits", self.client.get("/outfits").data.decode(), "Outfits does not lead to them")

        r = self.client.post("/outfits/save", data={"key": key}, headers=HX)
        self.assertIn('<span>Add to my wardrobe</span>', r.data.decode())
        self.assertEqual(db.saved_keys(), set())
        self.assertIn("No outfits in your wardrobe yet", self.client.get("/my-outfits").data.decode())

    def test_the_heart_does_what_it_showed_also_on_a_page_out_of_date(self):
        # The heart's form says what it asks for. A filled heart asks to remove: on a page gone out of date (the outfit
        # was removed meanwhile, or a second tap came before the first was answered) it leaves the outfit removed
        # rather than saving it again. An empty heart asks to save, and asked twice the outfit is saved once.
        key, _ = self.first_key()
        page = self.client.get("/outfits").data.decode()
        form = page[page.index('<form class="save"'):]
        form = form[:form.index("</form>")]
        self.assertIn('name="want" value="save"', form, "an empty heart asks to save")
        for _ in range(2):
            r = self.client.post("/outfits/save", data={"key": key, "want": "save"}, headers=HX)
            self.assertIn('<span>Take out of my wardrobe</span>', r.data.decode())
            self.assertIn('name="want" value="remove"', r.data.decode(), "a filled heart asks to remove")
            self.assertEqual(db.saved_keys(), {key})
        for _ in range(2):
            r = self.client.post("/outfits/save", data={"key": key, "want": "remove"}, headers=HX)
            self.assertEqual(r.status_code, 200)
            self.assertIn('<span>Add to my wardrobe</span>', r.data.decode())
            self.assertEqual(db.saved_keys(), set(), "a filled heart tapped twice saved the outfit again")

    def test_outfits_has_no_word_for_the_ones_he_added(self):
        # Outfits is for outfits on offer. The ones he said yes to are part of My wardrobe: their page (My outfits)
        # has that tab lit, and its row leads back there and says how many there are. Outfits' own row has no word
        # for them (it had the chip "My outfits 2"), and the button's answer brings no chip with it.
        key, _ = self.first_key()
        saved = self.client.post("/outfits/save", data={"key": key, "want": "save"}, headers=HX).data.decode()
        self.assertNotIn("chip-link", saved)
        self.assertNotIn("hx-swap-oob", saved)
        row = re.compile(r'<div class="chips" role="group" aria-label="([^"]+)">(.*?)</div>', re.S)
        on_offer = self.client.get("/outfits").data.decode()
        label, words = row.search(on_offer).groups()
        self.assertEqual(label, "Which outfits")
        self.assertNotIn("My outfits", words)
        self.assertNotIn("/my-outfits", words)
        self.assertIn('<a href="/outfits" class="on" aria-current="page">Outfits</a>', on_offer)
        mine = self.client.get("/my-outfits").data.decode()
        label, words = row.search(mine).groups()
        self.assertEqual(label, "Where you are")
        self.assertEqual(re.findall(r'<a class="chip-link[^"]*" href="([^"]+)"', words), ["/", "/my-outfits"])
        self.assertRegex(words, r'<a class="chip-link to-wardrobe" href="/"><svg.*?</svg>My wardrobe</a>')
        self.assertIn('<a class="chip-link on" href="/my-outfits" aria-current="page">My outfits 1</a>', words)
        self.assertIn('<a href="/" class="on" aria-current="page">My wardrobe</a>', mine)
        self.assertNotIn('<a href="/outfits" class="on"', mine)
        self.assertNotIn("Shuffle", mine)
        # An address from before it moved leads to where it is now, with whatever else it said.
        old = self.client.get(f"/outfits?occasion=saved&removed={key}")
        self.assertEqual((old.status_code, old.headers["Location"]), (302, f"/my-outfits?removed={key}"))
        self.assertEqual(self.client.get("/outfits?occasion=saved").headers["Location"], "/my-outfits")
        # My wardrobe leads to it twice: "See them large", and each outfit's own card.
        home = self.client.get("/").data.decode()
        self.assertIn('<a href="/my-outfits">See them large</a>', home)
        self.assertIn(f'<a href="/my-outfits#outfit-{key}">', home)

    def test_under_saved_the_heart_removes_the_outfit_from_the_page_with_undo(self):
        # Under Saved the heart takes the outfit off the page (it is sent as a plain form, with JavaScript too), the
        # page says which one was removed, and Undo puts back exactly what was saved: the same day, the same pieces
        # and prices, also when today's wardrobe no longer makes that outfit.
        boards, _ = outfits.generate(selection.build(), limit=4)
        for outfit in boards[:2]:
            self.client.post("/outfits/save", data={"key": outfit.key, "want": "save"}, headers=HX)
        key = boards[0].key
        before = next(fav for fav in db.list_saved() if fav["key"] == key)
        page = self.client.get("/my-outfits").data.decode()
        form = page[page.index('<form class="save"'):]
        form = form[:form.index("</form>")]
        self.assertNotIn("hx-post", form)
        self.assertIn('name="on" value="saved"', form)
        self.assertIn('name="want" value="remove"', form)
        self.client.post("/settings", data={"mode": "cheapest", "threshold": "70"}, headers=HX)
        catalog.update(lambda cat: cat["candidates"].clear())      # the wardrobe can no longer make it

        r = self.client.post("/outfits/save", data={"key": key, "want": "remove", "on": "saved"})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r.headers["Location"], f"/my-outfits?removed={key}")
        page = self.client.get(r.headers["Location"]).data.decode()
        self.assertNotIn(f'id="outfit-{key}"', page, "the outfit removed is still on the Saved page")
        self.assertIn(f'id="outfit-{boards[1].key}"', page)
        self.assertIn("My outfits 1</a>", page)
        self.assertIn(f"Took the {yes.name(before['pieces'])} out of your wardrobe.", page)
        self.assertIn('name="want" value="restore"', page)
        # (Asked again, by a second tap or Back: it stays removed, and nothing breaks.)
        self.assertEqual(self.client.post("/outfits/save", data={"key": key, "want": "remove", "on": "saved"}).status_code, 302)
        self.assertEqual(db.saved_keys(), {boards[1].key})

        r = self.client.post("/outfits/save", data={"key": key, "want": "restore", "on": "saved"})
        self.assertEqual(r.headers["Location"], f"/my-outfits#outfit-{key}")
        self.assertEqual(next(fav for fav in db.list_saved() if fav["key"] == key), before)
        page = self.client.get(f"/my-outfits?removed={key}").data.decode()      # Back to the page that said so
        self.assertIn(f'id="outfit-{key}"', page)
        self.assertNotIn("out of your wardrobe", page, "after Undo the page still says the outfit was removed")
        # Undo asked twice changes nothing; an outfit that was never removed and no longer exists is refused.
        self.assertEqual(self.client.post("/outfits/save", data={"key": key, "want": "restore", "on": "saved"}).status_code, 302)
        self.assertEqual(len(db.list_saved()), 2)
        self.assertEqual(self.client.post("/outfits/save", data={"key": "000000000000", "want": "restore"}).status_code, 409)

    def test_a_favourite_keeps_its_pieces_when_the_wardrobe_moves_on(self):
        key, outfit = self.first_key()
        self.client.post("/outfits/save", data={"key": key}, headers=HX)
        before = db.list_saved()[0]
        self.assertEqual([p["slot_id"] for p in before["pieces"]], [p.view.slot["id"] for p in outfit.pieces])
        self.assertTrue(all(p["name"] and p["hex"] for p in before["pieces"]))

        self.client.post("/settings", data={"mode": "cheapest", "threshold": "70"}, headers=HX)
        catalog.update(lambda cat: cat["candidates"].clear())      # even if the catalogue is wiped
        after = db.list_saved()[0]
        self.assertEqual(after["pieces"], before["pieces"])
        page = self.client.get("/my-outfits").data.decode()
        self.assertIn("changed", page)
        self.assertIn(before["pieces"][0]["name"], page)

    def test_a_single_outfit_has_no_arrows(self):
        # The arrows move to the next or the previous outfit: with one outfit there is none, so there are no arrows
        # (rather than two that never work). With two outfits, or more to show, there are both.
        arrows = re.compile(r'<button class="reel-nav (prev|next)"')
        boards, _ = outfits.generate(selection.build(), limit=4)
        self.client.post("/outfits/save", data={"key": boards[0].key}, headers=HX)
        page = self.client.get("/my-outfits").data.decode()
        self.assertEqual(page.count("data-slide"), 1)
        self.assertEqual(arrows.findall(page), [])
        self.client.post("/outfits/save", data={"key": boards[1].key}, headers=HX)
        self.assertEqual(arrows.findall(self.client.get("/my-outfits").data.decode()), ["prev", "next"])
        self.assertEqual(arrows.findall(self.client.get("/outfits").data.decode()), ["prev", "next"])

    def test_saving_something_that_no_longer_exists_is_refused(self):
        r = self.client.post("/outfits/save", data={"key": "000000000000"}, headers=HX)
        self.assertEqual(r.status_code, 409)


class ShoppingList(AppCase):
    def test_grouped_by_store_with_subtotals_that_add_up(self):
        having.the_old_start()          # a big wardrobe (a coat): as every account started until 19 Nov 2026
        having.the_whole_plan()         # every piece is in his wardrobe, the white tee with its spare
        coat = next(s for s in selection.build().slots if s.garment.key == "coat")
        self.client.post(f"/slot/{coat.slot['id']}/own", headers=HX)
        profile_mod.save({**profile_mod.load(), "shoe": "49"})       # nobody stocks a 49
        w = selection.build()
        sl = export.build(w)

        # In the order config/stores.toml lists the stores customers are offered.
        self.assertEqual([g.key for g in sl.groups], [k for k in programmes.offered() if k in {g.key for g in sl.groups}])
        self.assertEqual([g.key for g in sl.groups], ["cos", "weekday", "otto"], "the demo data has products of all three")
        self.assertAlmostEqual(sum(g.subtotal for g in sl.groups), w.total, places=2)
        self.assertEqual(sl.pieces, w.n_buy)
        self.assertEqual(sl.owned, [coat.slot["name"]])
        self.assertTrue(any("sneakers" in slot.lower() for slot, _ in sl.missing))
        tee = next(line for g in sl.groups for line in g.lines if line.qty == 2)
        self.assertAlmostEqual(tee.total, tee.unit_price * 2, places=2)
        for g in sl.groups:
            for line in g.lines:
                self.assertTrue(line.url.startswith("http"))
                self.assertTrue(line.size)

    def test_the_page_and_no_files_of_it(self):
        # The list is a page of the app. It could also be downloaded (a spreadsheet, a text file) and printed by a
        # button: nobody needs a second copy of what is in his wardrobe, so those are gone, and so are their addresses.
        page = self.client.get("/list")
        self.assertEqual(page.status_code, 200)
        said = page.get_data(as_text=True)
        for gone in ("Download", "data-print", "list-tools", "/list.csv", "/list.md", ">Print<"):
            self.assertNotIn(gone, said)
        for address in ("/list.csv", "/list.md"):
            self.assertEqual(self.client.get(address).status_code, 404, address)
        self.assertFalse(hasattr(export, "to_csv") or hasattr(export, "to_markdown"))
        script = (Path(__file__).resolve().parent.parent / "wardrobe" / "static" / "app.js").read_text()
        self.assertNotIn("window.print", script)

    def test_the_pieces_come_first_then_the_total(self):
        # The list comes first, then its total: on a phone the first screen shows the pieces to buy.
        having.the_whole_plan()
        html = self.client.get("/list").get_data(as_text=True)
        lead, store, total = html.find('class="lead list-lead"'), html.find('class="card store-list'), html.find('class="card grand')
        self.assertTrue(0 < lead < store < total, (lead, store, total))

    def test_an_empty_wardrobe_still_gives_a_page(self):
        db.replace_slots([])
        self.assertIn(b"Nothing on your list yet", self.client.get("/list").data)


if __name__ == "__main__":
    unittest.main()
