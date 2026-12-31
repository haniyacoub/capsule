"""A store's product photo, asked for in the size a page shows.

Some stores' category pages name their photos in the largest size there is: 2000 to 3840 pixels wide and up to 1.6 MB
each, for a box of 80 to 270 pixels. On a phone such a photo takes seconds, and the box stays empty until then. The
stores' own photo servers hand out any size asked for in the address, as they do for the stores' own pages, so the
page asks for one wide enough for the largest box on a sharp phone screen (WIDTH). It is one size everywhere: a photo
seen in one box is not fetched again for another.

The browser still fetches the photo from the store. Nothing is copied or kept here, and the address in the product
list stays as it was collected. An address of any other server is used as it is.
"""
from __future__ import annotations

import html
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

WIDTH = 600

# Photo server -> what to add to the address (or to change in it) for a photo WIDTH pixels wide.
_ASKS: dict[str, dict[str, str]] = {
    "image.hm.com": {"imwidth": str(WIDTH)},
    "images.footlocker.com": {"wid": str(WIDTH), "fmt": "webp"},
    "cdn.media.amplience.net": {"w": str(WIDTH)},              # Carhartt WIP
    "static.pullandbear.net": {"w": str(WIDTH)},
}


def sized(url: str | None) -> str:
    """The address of a product photo in the size the pages show; any other address as it is."""
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        ask = _ASKS.get(parts.hostname or "")
    except ValueError:                    # not an address: the box shows the garment's drawing in its place
        return url
    if ask is None:
        return url
    # Read off a page's HTML, an address can still have its "&" written as "&amp;": the server would not know "amp;w".
    said = dict(parse_qsl(html.unescape(parts.query), keep_blank_values=True))
    return urlunsplit(parts._replace(query=urlencode({**said, **ask})))
