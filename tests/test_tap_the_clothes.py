"""On a touch screen the clothes on the man can be tapped (app.js 6f): a tap on an outfit's front picture opens the
piece that is worn where it landed, so nobody has to hit a dot.

The server says where each piece is (looks.place_spots, from config/looks.toml [taps]) and the page passes it on, on
each piece's dot (outfits.html). The walk-through taps a picture in a real browser ("on a phone a tap on the man opens
the piece he tapped"); these check what the server and the page say, for every outfit a wardrobe makes.
"""
import re
import shutil
import tempfile
from pathlib import Path

from wardrobe import config, db, looks, outfits, selection
from wardrobe.app import TAPS_CLOTHES
from wardrobe.config import ConfigError

from .test_app import AppCase
from .test_looks import WithPictures

BESIDE_HIM = ((50, 8), (8, 50), (92, 50), (20, 20), (80, 95), (50, 99))     # his head, the white around him


def opened_by_a_tap(board: dict, x: float, y: float) -> dict | None:
    """The piece a tap at x %, y % of the picture opens, decided as app.js 6f decides it: the first piece, from the
    innermost layer outwards (the last piece back to the first), one of whose boxes holds the point; else none."""
    for piece in reversed(board["pieces"]):
        if any(box[0] <= x < box[2] and box[1] <= y < box[3] for box in piece["area"]):
            return piece
    return None


class WithEveryOutfit(WithPictures, AppCase):
    OLD_START = True        # a big wardrobe (having.the_old_start): coats, jackets, blazers, jumpers over shirts

    def setUp(self):
        super().setUp()
        self.switch_on()

    def boards(self) -> list[dict]:
        """Every outfit the wardrobe makes, as the page gets it: its pieces, each with its dot's place and its boxes."""
        boards = [{"pieces": outfits.snapshot(outfit), "outfit": outfit} for outfit in outfits.all_outfits(selection.build())]
        self.assertTrue(looks.attach(boards))
        self.assertGreater(len(boards), 20)
        return boards


class WhereEachPieceIs(WithEveryOutfit):
    def test_every_piece_has_the_boxes_of_where_it_is_worn(self):
        taps = looks.load_rules()["taps"]
        seen = set()
        for board in self.boards():
            pieces = board["pieces"]
            upper = [p for p in pieces if p["role"] in looks.UPPER]
            self.assertTrue(upper, "an outfit with nothing above the waist")
            for piece in pieces:
                if piece["role"] == "shoes":
                    self.assertEqual(piece["area"], taps["feet"])
                elif piece["role"] == "bottom":
                    self.assertEqual(piece["area"], taps["legs"])
            # Above the waist: what is worn outermost has the sleeves and outer panels (a coat also its panels below
            # the hands; a jacket ends above them). The chest is the layer's that covers it, the first that is no
            # coat or jacket; what is worn under that one has what shows of it: under a jumper the collar, under a
            # layer worn open the strip between its panels.
            outermost, layers = upper[0], [p for p in upper if p["role"] != "outer"]
            sides = taps["sides"] + (taps["skirt"] if outermost["category"] == "coat" else [])
            self.assertTrue(layers, "a coat or jacket over nothing")
            for depth, piece in enumerate(layers):
                shows = taps["chest"] if depth == 0 else taps["collar" if layers[depth - 1]["category"] == "knit" else "strip"]
                self.assertEqual(piece["area"], (sides if piece is outermost else []) + shows,
                                 [(p["role"], p["category"]) for p in upper])
            if outermost["role"] == "outer":
                self.assertEqual(outermost["area"], sides)
            seen.add(("coat" if outermost["category"] == "coat" else "jacket" if outermost["role"] == "outer" else "none",
                      tuple("jumper" if p["category"] == "knit" and p["role"] == "mid" else "open" if p["role"] == "mid" else "top"
                            for p in layers)))
        # (Not an empty promise: the wardrobe makes outfits with a coat, with a jacket and with neither, and under
        # them a top alone, a top under a jumper, and a top under a layer worn open.)
        self.assertLessEqual({"coat", "jacket", "none"}, {outer for outer, _ in seen}, seen)
        self.assertLessEqual({("top",), ("jumper", "top"), ("open", "top")}, {layers for _, layers in seen}, seen)

    def test_a_tap_where_a_dot_is_opens_that_dots_piece(self):
        # The boxes and the dots agree: the place of a piece's dot is a place where a tap opens that piece. (So no two
        # pieces of an outfit have their dot in the same place either.)
        for board in self.boards():
            for piece in board["pieces"]:
                opened = opened_by_a_tap(board, *piece["spot"])
                self.assertIs(opened, piece, f"a tap on the dot of the {piece['slot_name']} ({piece['role']}) at {piece['spot']} "
                                             f"opens {opened and opened['slot_name']}: {[(p['role'], p['category'], p['spot']) for p in board['pieces']]}")

    def test_a_tap_on_the_trousers_the_shoes_or_a_sleeve_opens_that_piece(self):
        for board in self.boards():
            by_role = {piece["role"]: piece for piece in reversed(board["pieces"])}     # (of two of a role: the first)
            outermost = next(p for p in board["pieces"] if p["role"] in looks.UPPER)
            for x, y in ((50, 58), (45, 75), (57, 86)):
                self.assertIs(opened_by_a_tap(board, x, y), by_role.get("bottom"), (x, y))
            for x, y in ((43, 93), (60, 91)):
                self.assertIs(opened_by_a_tap(board, x, y), by_role.get("shoes"), (x, y))
            for x, y in ((33, 35), (70, 45), (31, 55)):
                self.assertIs(opened_by_a_tap(board, x, y), outermost, (x, y))
            # A coat's panels hang below the hands; beside a jacket there is only his hand and the white.
            for x, y in ((33, 62), (68, 62)):
                self.assertIs(opened_by_a_tap(board, x, y), outermost if outermost["category"] == "coat" else None, (x, y))

    def test_a_tap_beside_him_opens_nothing(self):
        for board in self.boards():
            for x, y in BESIDE_HIM:
                self.assertIsNone(opened_by_a_tap(board, x, y), (x, y))

    def test_on_the_chest_a_tap_opens_the_layer_that_shows_there(self):
        for board in self.boards():
            layers = [p for p in board["pieces"] if p["role"] in ("mid", "top")]
            cover, under = layers[0], layers[1:]
            # Its panels beside the strip, and its lower half: the layer that covers the chest, never a coat over it.
            for x, y in ((42, 30), (59, 38), (50, 47), (45, 41), (61, 49)):
                self.assertIs(opened_by_a_tap(board, x, y), cover, (x, y))
            if not under:
                for x, y in ((50, 20), (50, 30), (50, 42)):
                    self.assertIs(opened_by_a_tap(board, x, y), cover, (x, y))
            elif cover["category"] == "knit":        # a jumper: the shirt shows at the collar, and nowhere below it
                self.assertIs(opened_by_a_tap(board, 50, 20), under[0])
                for x, y in ((50, 30), (50, 42), (47, 24)):
                    self.assertIs(opened_by_a_tap(board, x, y), cover, (x, y))
            else:                                    # worn open: the T-shirt or shirt shows down the upper middle
                for x, y in ((50, 20), (50, 30), (48, 42), (54, 36)):
                    self.assertIs(opened_by_a_tap(board, x, y), under[0], (x, y))

    def test_a_blazer_open_over_a_jumper_over_a_shirt_has_three_dots_in_three_places(self):
        # (No wardrobe of ours makes this outfit today, but a saved one could hold it: two layers over a shirt.)
        pieces = [{"role": role, "category": category, "slot_name": category}
                  for role, category in (("mid", "blazer"), ("mid", "knit"), ("top", "shirt"), ("bottom", "chinos"), ("shoes", "boots"))]
        rules = looks.load_rules()
        looks.place_spots(pieces, rules)
        spots, taps = rules["hotspots"], rules["taps"]
        self.assertEqual([p["spot"] for p in pieces[:3]], [spots["mid"], spots["top"], spots["collar"]])
        self.assertEqual([p["area"] for p in pieces[:3]], [taps["sides"] + taps["chest"], taps["strip"], taps["collar"]])
        board = {"pieces": pieces}
        for piece in pieces:
            self.assertIs(opened_by_a_tap(board, *piece["spot"]), piece, piece["category"])


class WhatThePageSays(WithEveryOutfit):
    def first_outfit(self, page: str) -> str:
        return page[page.index("<article"):page.index("</article>")]

    def test_each_dot_says_where_its_piece_is(self):
        taps = looks.load_rules()["taps"]
        said = lambda boxes: " ".join(",".join(str(v) for v in box) for box in boxes)      # noqa: E731
        first = self.first_outfit(self.client.get("/outfits").data.decode())
        self.assertIn('<div class="spots">', first)
        dots = re.findall(r'<a class="spot(?: low)?"[^>]*>', first)
        self.assertGreaterEqual(len(dots), 3)
        areas = [re.search(r' data-area="([^"]*)"', dot) for dot in dots]
        self.assertTrue(all(areas), "a dot that does not say where its piece is")
        areas = [found.group(1) for found in areas]
        self.assertEqual(areas[-2:], [said(taps["legs"]), said(taps["feet"])], "the trousers, then the shoes")
        self.assertTrue(areas[0].startswith(said(taps["sides"])), "what is worn outermost has the sleeves")
        self.assertEqual(sum(said(taps["chest"]) in area for area in areas), 1, "one layer covers the chest")
        self.assertEqual(len(set(areas)), len(areas), "two pieces in the same place")
        # A dot asks for its pop-up as one opened from the picture; the piece's photo and its line do not.
        for dot in dots:
            self.assertIn("&amp;on=man", dot)
        others = re.findall(r'<a class="(?:tile|piece-row)"[^>]*>', first)
        self.assertGreaterEqual(len(others), 2 * len(dots))
        for other in others:
            self.assertNotIn("on=man", other)
            self.assertNotIn("data-area", other)
        # Nothing of the column of photos that stood on the picture's edge on a phone is left.
        self.assertNotIn("spots side", first)
        self.assertNotIn('<span class="pic', first[first.index('<div class="spots"'):first.index('<div class="about"')])

    def test_a_saved_outfit_has_its_dots_and_no_more(self):
        # There a dot leads to the store's page: a tap beside it opens nothing, and the page says nothing to go by.
        outfit = outfits.generate(selection.build(), limit=1)[0][0]
        self.post("/outfits/look", key=outfit.key)
        self.post("/outfits/save", key=outfit.key)
        saved = self.client.get("/outfits?occasion=saved").data.decode()
        first = self.first_outfit(saved)
        self.assertIn("look-pic", first)
        self.assertIn('<div class="spots">', first)
        self.assertGreaterEqual(len(re.findall(r'<a class="spot', first)), 3)
        for said in ("data-area", "on=man", "tap-hint"):
            self.assertNotIn(said, saved)

    def test_tap_the_clothes_is_said_until_a_piece_was_opened_from_a_picture(self):
        hint = '<span class="tap-hint" aria-hidden="true">Tap the clothes</span>'
        page = self.client.get("/outfits").data.decode()
        slides = page.count('<article class="slide" id="outfit-')
        self.assertGreaterEqual(slides, 3)
        self.assertEqual(page.count(hint), slides, "not on every outfit's picture")
        # It comes after the dots in their box: the stylesheet counts the dots there (the first, the second …).
        self.assertEqual(len(re.findall(r'<div class="spots">\s*<a class="spot', page)), slides)
        self.assertEqual(len(re.findall(re.escape(hint) + r'\s*</div>', page)), slides)
        self.assertIsNone(db.get_setting(TAPS_CLOTHES))
        first = self.first_outfit(page)
        opens = lambda cls: re.search(r'<a class="' + cls + r'"[^>]*hx-get="([^"]+)"', first).group(1).replace("&amp;", "&")      # noqa: E731
        # A piece opened from its photo or its line is not a piece opened from the picture: the hint stays.
        self.assertEqual(self.client.get(opens("tile")).status_code, 200)
        self.assertEqual(self.client.get(opens("piece-row")).status_code, 200)
        self.assertEqual(self.client.get("/outfits").data.decode().count(hint), slides)
        # One opened from the picture: said no more, on any outfit, and not again later.
        self.assertEqual(self.client.get(opens("spot(?: low)?")).status_code, 200)
        self.assertIs(db.get_setting(TAPS_CLOTHES), True)
        self.assertNotIn("tap-hint", self.client.get("/outfits").data.decode())
        self.assertEqual(self.client.get(opens("spot(?: low)?")).status_code, 200)
        self.assertNotIn("tap-hint", self.client.get("/outfits", query_string={"occasion": "all"}).data.decode())

    def test_a_pop_up_that_cannot_be_opened_teaches_nothing(self):
        # An outfit that changed in the meantime: no pop-up, so he has not seen that a tap on the clothes opens one.
        self.assertEqual(self.client.get("/outfits/piece", query_string={"at": "gone", "slot": "x", "on": "man"}).status_code, 409)
        self.assertIsNone(db.get_setting(TAPS_CLOTHES))
        self.assertIn("tap-hint", self.client.get("/outfits").data.decode())


class TheSettings(WithEveryOutfit):
    """config/looks.toml is meant to be edited by hand: on a copy here (as test_looks.SettingsFile does)."""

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
        path = config.CONFIG_DIR / "looks.toml"
        text = path.read_text(encoding="utf-8")
        self.assertIn(old, text)
        path.write_text(text.replace(old, new), encoding="utf-8")

    def test_every_dot_lies_in_its_own_pieces_box(self):
        # As the file comes: the trousers' dot in the legs, the shoes' in the feet, a coat's on its panel, the dot
        # of the layer that covers the chest in the chest and outside what shows of the layers under it, and those
        # layers' dots in the strip and in the collar.
        rules = looks.load_rules()
        spots, taps = rules["hotspots"], rules["taps"]
        within = lambda at, boxes: any(b[0] <= at[0] < b[2] and b[1] <= at[1] < b[3] for b in boxes)      # noqa: E731
        for dot, place in (("bottom", "legs"), ("shoes", "feet"), ("outer", "sides"), ("mid", "chest"), ("top", "chest"),
                           ("top", "strip"), ("collar", "collar")):
            self.assertTrue(within(spots[dot], taps[place]), f"the dot for {dot} at {spots[dot]} is not in {place}")
        self.assertFalse(within(spots["mid"], taps["strip"]), "a blazer's dot lies in the strip of the T-shirt under it")
        self.assertFalse(within(spots["top"], taps["collar"]), "a jumper's dot lies in the collar of the shirt under it")
        self.assertEqual(sorted(taps), sorted(looks.TAPS))

    def test_the_boxes_come_from_the_file(self):
        self.edit("feet   = [[34, 88, 68, 98]]", "feet   = [[30, 90, 70, 99]]")
        board = {"pieces": outfits.snapshot(outfits.generate(selection.build(), limit=1)[0][0])}
        looks.attach([board])
        self.assertEqual(next(p["area"] for p in board["pieces"] if p["role"] == "shoes"), [[30, 90, 70, 99]])
        self.assertIn('data-area="30,90,70,99"', self.client.get("/outfits").data.decode())

    def test_boxes_that_share_room_are_refused_and_so_is_what_is_no_box(self):
        feet, chest = "feet   = [[34, 88, 68, 98]]", "chest  = [[40, 17, 62, 50]]"
        for old, new, why in (
                (feet, "feet   = [[34, 80, 68, 98]]", "shares room"),                    # with the legs
                (chest, "chest  = [[39, 17, 62, 50]]", "shares room"),                   # with a sleeve
                ("strip  = [[46, 17, 55, 44]]", "strip  = [[46, 17, 55, 60]]", "must lie in the chest"),
                ("collar = [[44, 17, 58, 23]]", "collar = [[38, 17, 58, 23]]", "must lie in the chest"),
                (feet, "feet   = [[68, 88, 34, 98]]", "left, top, right, bottom"),
                (feet, "feet   = [34, 88, 68, 98]", "left, top, right, bottom"),
                (feet, "feet   = [[34, 88, 68, 120]]", "left, top, right, bottom"),
                (feet, "feet   = []", "a list of boxes"),
                (feet, "hands  = [[34, 88, 68, 98]]", "not a place on the man")):
            with self.subTest(new=new):
                self.edit(old, new)
                with self.assertRaises(ConfigError) as refused:
                    looks.load_rules()
                self.assertIn(why, str(refused.exception))
                self.edit(new, old)
        looks.load_rules()

    def test_without_the_table_only_the_dots_open_a_piece(self):
        path = config.CONFIG_DIR / "looks.toml"
        text = path.read_text(encoding="utf-8")
        last = "collar = [[44, 17, 58, 23]]\n"
        path.write_text(text.replace(text[text.index("[taps]\n"):text.index(last) + len(last)], ""), encoding="utf-8")
        self.assertNotIn("taps", looks.load_rules())
        board = {"pieces": outfits.snapshot(outfits.generate(selection.build(), limit=1)[0][0])}
        looks.attach([board])
        self.assertEqual([p["area"] for p in board["pieces"]], [[]] * len(board["pieces"]))
        page = self.client.get("/outfits").data.decode()
        self.assertIn('<div class="spots">', page)
        self.assertNotIn("data-area", page)
