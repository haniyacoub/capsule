"""Product photos in the size the page shows (photos.py), and the garment's drawing where there is none."""
import re
import unittest

from wardrobe import photos
from wardrobe.app import create_app
from wardrobe.garments import GARMENTS


class TheSizeAskedFor(unittest.TestCase):
    def test_a_photo_server_that_sends_the_largest_photo_is_asked_for_the_pages_size(self):
        for url, expected in (
                ("https://image.hm.com/assets/hm/aa/bb/1.jpg", "https://image.hm.com/assets/hm/aa/bb/1.jpg?imwidth=600"),
                ("https://images.footlocker.com/is/image/X/123", "https://images.footlocker.com/is/image/X/123?wid=600&fmt=webp"),
                ("https://static.pullandbear.net/a/1.jpg?ts=17", "https://static.pullandbear.net/a/1.jpg?ts=17&w=600")):
            self.assertEqual(photos.sized(url), expected)

    def test_an_address_read_off_a_page_with_its_ampersands_still_written_out(self):
        self.assertEqual(photos.sized("https://cdn.media.amplience.net/i/x/1?%24ST%24=&amp;w=3840&amp;fmt=auto&amp;qlt=default"),
                         "https://cdn.media.amplience.net/i/x/1?%24ST%24=&w=600&fmt=auto&qlt=default")

    def test_any_other_address_is_used_as_it_is(self):
        for url in ("/mock/img/tee.svg?c=%23ffffff", "https://example.com/a.jpg?b=1&amp;c=2",
                    "https://image.hm.com.example.com/a.jpg", "https://[broken/a.jpg"):
            self.assertEqual(photos.sized(url), url)
        self.assertEqual(photos.sized(None), "")


class NoPhoto(unittest.TestCase):
    def test_every_garment_can_be_drawn_in_the_photos_place(self):
        app = create_app()
        with app.test_request_context("/"):
            pic = app.jinja_env.get_template("_macros.html").module.pic
            for kind in GARMENTS:
                said = str(pic("", "#ffffff", kind=kind))
                self.assertIn("noimg drawn", said)
                address = re.search(r"--drawing:url\('([^']+)'\)", said).group(1).replace("&amp;", "&")
                self.assertEqual(app.test_client().get(address).status_code, 200, kind)
            self.assertNotIn("--drawing", str(pic("", "#ffffff")), "no kind given: the colour alone")


if __name__ == "__main__":
    unittest.main()
