"""The dots on an outfit's AI picture (app.css ".spot", app.js 6d): small, easy to tap, and with a mouse only there
when the pointer is over the picture or the list of pieces beside it.

The walk-through (tests/browser_check.py, "the dots: small, there when pointed at") looks at them in a real browser.
These read the stylesheet and the script, so that a later change keeps to the same promises.
"""
import re
import unittest
from pathlib import Path

STATIC = Path(__file__).resolve().parent.parent / "wardrobe" / "static"
CSS = re.sub(r"/\*.*?\*/", "", (STATIC / "app.css").read_text(), flags=re.S)
JS = (STATIC / "app.js").read_text()


def rule(selector: str) -> str:
    """What the stylesheet says for exactly this selector."""
    found = re.search(r"(?m)^\s*" + re.escape(selector) + r"\s*\{([^}]*)\}", CSS)
    assert found, f"no rule for {selector}"
    return found.group(1)


def pixels(text: str, name: str) -> float:
    return float(re.search(r"(?<![\w-])" + name + r":\s*(\d+(?:\.\d+)?)px", text).group(1))


class TheDots(unittest.TestCase):
    def test_a_dot_is_small(self):
        dot = rule(".spot")
        self.assertLessEqual(pixels(dot, "width"), 16)
        self.assertEqual(pixels(dot, "width"), pixels(dot, "height"))

    def test_a_dot_has_44_pixels_to_tap(self):
        target = rule(".spot::after")
        self.assertGreaterEqual(pixels(target, "width"), 44)
        self.assertGreaterEqual(pixels(target, "height"), 44)

    def test_with_a_mouse_the_dots_wait_for_the_pointer_or_the_keyboard(self):
        start = CSS.index("@media (hover: hover) {\n  .spot { opacity: 0; }")
        block = CSS[start:CSS.index("\n}", start)]
        shown = re.search(r"\.slide:has\(([^{]*)\) \.spot, \.spot\.lit \{ opacity: 1; \}", block)
        self.assertTrue(shown, block)
        for when in (".stage:hover", ".pieces:hover", ":focus-visible"):
            self.assertIn(when, shown.group(1))
        # Nowhere else are they hidden at rest: on a touch screen they are always there.
        self.assertEqual(CSS.count(".spot { opacity: 0; }"), 1)

    def test_a_dots_label_lets_the_pointer_through_to_the_dot_under_it(self):
        self.assertIn("pointer-events: none", rule(".spot .tip"))

    def test_on_a_computer_with_a_touch_screen_a_touch_brings_the_dots_out_first(self):
        start = CSS.index("@media (hover: hover) {\n  .spot { opacity: 0; }")
        self.assertIn(".slide.touched .spot { opacity: 1; }", CSS[start:CSS.index("\n}", start)])
        self.assertIn("slide.classList.add('touched')", JS)
        self.assertIn("e.pointerType !== 'touch'", JS)

    def test_a_picture_kept_while_a_new_one_is_drawn_does_not_fade_in_again(self):
        self.assertIn("opacity: 1", rule(".look-pic.kept, .look-pic.kept.htmx-added"))
        self.assertIn("img.replaceWith(was)", JS)

    def test_a_dot_and_its_line_in_the_list_mark_each_other(self):
        self.assertIn(".piece-row.lit", CSS)
        self.assertIn(".spot.lit", CSS)
        self.assertIn("other.classList.toggle('lit', on)", JS)

    def test_a_video_left_showing_goes_back_to_the_picture_when_the_row_moves_on(self):
        self.assertIn("if (!inRow(vid)) shut(vid);", JS)


class ThePhotosDownTheSide(unittest.TestCase):
    """On a phone each dot is the piece's own photo instead, in one column on the picture's right edge (app.css,
    ".spots.side"; the walk-through measures it: "on a phone the pieces' photos stand down the picture's side")."""

    def column(self) -> str:
        """The rules that make the dots a column of photos: among the phone's rules, where nothing hovers, in a box
        wide enough."""
        phone = CSS.index("@media (max-width: 759.98px) {\n  .slide { position: relative; }")
        end = CSS.index("\n}\n", phone)
        touch = CSS.index("  @media (hover: none) {\n    @container (min-width: 215px) {\n      .spots.side {", phone)
        self.assertLess(touch, end, "the column is not among the rules for a phone")
        return CSS[touch:CSS.index("\n    }\n", touch)]

    def test_only_where_no_pointer_hovers(self):
        # With a mouse (a narrow window on a computer) the dots wait for the pointer as ever, and the arrow beside
        # the outfit stands on the picture's edge, where the column would be: both are for (hover: hover).
        self.column()
        self.assertEqual(CSS.count(".spots.side {"), 2, "the column, and its foot on a wider picture: nowhere else")
        self.assertIn("@media (hover: hover) and (pointer: fine) {\n  .reel-nav { display: inline-flex; }", CSS)

    def test_where_the_dots_are_dots_the_photo_in_them_is_out_of_sight(self):
        self.assertIn("display: none", rule(".spot .pic"))
        # … and it is shown by one rule only: the column's, on a phone.
        self.assertEqual(len(re.findall(r"\.spot \.pic \{ display: block", CSS)), 1)
        self.assertIn(".spots.side .spot .pic { display: block", self.column())

    def test_the_column_is_on_the_right_edge_and_never_says_whether_there_are_dots(self):
        column = re.search(r"\.spots\.side \{([^}]*)\}", self.column()).group(1)
        for said in ("right: var(--s-2)", "left: auto", "width: clamp(36px, 14cqw, 46px)", "top: var(--side-top)"):
            self.assertIn(said, column)
        # Whether an outfit has dots at all (none over a pose, a surrounding or a video) stays with the dots' own
        # rules: the column changes where they stand and how they look, never `display` on .spots.
        self.assertNotIn("display", column)
        self.assertIn(".stage:has(.look-pic.more) .spots { display: none; }", CSS)
        self.assertIn(".stage:has(.vid.on) .spots", CSS)

    def test_the_photos_share_the_room_between_see_it_move_and_the_label(self):
        photo = re.search(r"\.spots\.side \.spot, \.spots\.side \.spot\.low \{([^}]*)\}", self.column()).group(1)
        self.assertIn("height: min(58px, calc((150cqw - var(--side-top) - var(--side-foot) - 4px * (var(--n) - 1)) / var(--n)))", photo)
        for said in ("position: relative", "left: auto", "top: auto", "border-radius: 0", "background: #fff"):
            self.assertIn(said, photo)

    def test_a_photo_has_no_label_over_it_and_no_dot_in_it(self):
        column = self.column()
        self.assertIn(".spots.side .spot .tip { display: none; }", column)
        self.assertIn(".spots.side .spot::before { content: none; }", column)
        self.assertIn("object-fit: contain", column, "the whole product, never cropped")


if __name__ == "__main__":
    unittest.main()
