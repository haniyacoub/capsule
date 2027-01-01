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


class TheClothesOnTheMan(unittest.TestCase):
    """On a touch screen a tap on the garment itself opens its piece (app.js 6f; the walk-through taps a real picture:
    "on a phone a tap on the man opens the piece he tapped"). Nothing is laid over the man for it, and the dots are
    dots on a phone too."""

    def tapped(self) -> str:
        """The part of the script that opens the piece under a tap (6f)."""
        return JS[JS.index("  // 6f. "):JS.index("  // 7. AI pictures")]

    def test_on_a_phone_the_dots_are_dots(self):
        # The column of the pieces' photos that stood on the picture's edge on a phone is gone: nothing there but
        # the dots, and nothing hides them on a touch screen.
        for gone in (".spots.side", ".spot .pic", "--side-top", "--side-foot"):
            self.assertNotIn(gone, CSS)
        self.assertEqual(CSS.count(".spot { opacity: 0; }"), 1, "hidden at rest somewhere else than with a mouse")
        self.assertIn(".stage:has(.look-pic.more) .spots { display: none; }", CSS)
        self.assertIn(".stage:has(.vid.on) .spots", CSS)

    def test_only_a_finger_and_never_the_touch_that_brought_the_dots_out(self):
        tapped = self.tapped()
        self.assertIn("if (!finger || broughtOut || e.defaultPrevented", tapped)
        self.assertIn("finger = e.pointerType === 'touch';", JS)
        self.assertEqual(JS.count("broughtOut = true;"), 1)
        self.assertLess(JS.index("slide.classList.add('touched')"), JS.index("broughtOut = true;"))

    def test_it_presses_the_pieces_dot_and_only_where_a_dot_opens_the_pop_up(self):
        tapped = self.tapped()
        self.assertIn("dot.click();", tapped)
        self.assertIn(""".querySelectorAll('.spot[hx-target="#piece-body"]')""", tapped)
        # From the innermost layer outwards: a shirt's collar before the jumper over it, that before the coat.
        self.assertIn("return dots.reverse().find((dot) => boxes(dot.dataset.area).some((box) => inBox(x, y, box))) || null;", tapped)
        self.assertIn("if (!frame || !visible(frame)) return null;", tapped)       # another picture, a video: no dots
        # What can be tapped on the picture keeps its own tap, and the words on the picture are not the man.
        self.assertIn("e.target.closest('a, button, input, label, video, .band')", tapped)
        self.assertIn(".about-head h2, .about-head .board-cost, .look-pic .ai-chip", tapped)

    def test_the_taps_are_heard_on_the_outfits_box_not_on_the_page(self):
        # iOS sends a tap on a picture to the page's script only as far as something that counts as tappable.
        self.assertIn("looks.addEventListener('click', (e) => {\n    if (!finger || broughtOut", self.tapped())
        self.assertIn(".stage .look-pic:not(.more) img { cursor: pointer;", CSS)

    def test_the_hint_is_for_touch_screens_takes_no_tap_and_keeps_clear_of_his_head(self):
        self.assertIn("display: none", rule(".tap-hint"))
        touch = CSS[CSS.index("@media (hover: none) {\n  .tap-hint {"):]
        touch = touch[:touch.index("\n}\n")]
        hint = re.search(r"\.tap-hint \{([^}]*)\}", touch).group(1)
        for said in ("display: block", "left: var(--s-2)", "top: var(--s-2)", "max-width: calc(40% - var(--s-2))"):
            self.assertIn(said, hint)
        self.assertIn(".stage:has(.band) .tap-hint { display: none; }", touch)
        self.assertRegex(CSS, r"\.spots \{ display: none;[^}]*pointer-events: none; \}")       # … which the hint, one of them, inherits
        self.assertNotIn("pointer-events", hint)
        self.assertIn("looks.querySelectorAll('.tap-hint').forEach((hint) => hint.remove());", JS)


if __name__ == "__main__":
    unittest.main()
