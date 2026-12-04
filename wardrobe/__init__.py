"""Stilsmith — a wardrobe builder for COS and Weekday: stores with a partner programme.

Module map (each file does one job):

    garments.py     the garment types the app knows about
    colours.py      colour names (English and the stores' German), swatches, families
    capsule.py      proposes the slot list from your profile
    profile.py      your sizes, budget, colours
    composition.py  parses "80 % Wolle, 20 % Polyamid" into fibres; estimates from a name
    scoring.py      quality score 0-100, driven by config/scoring.toml
    sizes.py        "is this in stock in my size?" per store
    sizecheck.py    notes on cut, between-sizes, length — driven by config/size_charts.toml
    selection.py    the five price levels, the minimum quality, locks, owned, totals
    outfits.py      outfit combinations from the selected pieces
    looks.py        AI pictures of an outfit being worn (config/looks.toml)
    person.py       who the model in those pictures is: a few choices, or your photo
    figure.py       the drawn figure on Profile that takes those choices at once (no AI)
    imagegen.py     talks to the image services (OpenAI, Google) that draw them
    style.py        the style brief: styles, colours, fits; how it steers stores, products and outfits (config/style.toml)
    stylechat.py    the style chat on Profile: Google's text model suggests a brief from his own words
    mockchat.py     a stand-in for that model, for tests and previews
    videos.py       "See it move": a short AI video of an outfit's picture, its limits and Pro accounts
    videogen.py     talks to Google's video model that makes those videos
    export.py       the shopping list (page, Markdown, CSV), for the wardrobe or one outfit
    programmes.py   which stores customers are offered: only those with a partner programme
    menswear.py     Stilsmith is for men: which products are menswear, for every feed and pasted link
    catalog.py      reads/writes data/catalog.json (what the stores sell)
    db.py           reads/writes data/wardrobe.db (what you decided)
    collect/        the collector behind `python -m wardrobe refresh`
        browser.py    one visible Chrome window, robots.txt, pauses, stop at a refusal
        cos.py, weekday.py   reading each store's category pages
        matching.py   which products on a category page fit a slot
        manual.py     importing a pasted product link
        generic.py    reading a product page the customer saved from his browser, for any store
    mock.py         invented demo catalogue (before the first refresh)
    tryon.py        extension point for a true virtual try-on of the actual garments (not built)
    feeds/          the licensed store feeds behind `python -m wardrobe stores` and `feeds`
        registry.py   config/feeds.toml -> the stores table, stale feeds, ending a store
        refresh.py    fetch a feed when it changed, replace that store's products in one go
        rows.py, google.py, awin_csv.py, tradedoubler.py   reading each format into product rows
    app.py          the web pages
    owner.py        the owner's pages (every store's catalogue, /stores) and `python -m wardrobe owner`
    trial.py        a trial with invited people: what is counted, and `python -m wardrobe trial`

Running for customers (see PRODUCTION.md):

    settings.py     local or production, read from environment variables
    auth.py         accounts, log-in, password reset, CSRF, your-data and delete
    access.py       behind Cloudflare Access: whoever it has checked needs no password
    onboarding.py   what a new user starts with
    shared.py       the store catalogue all customers share, and `publish`
    mail.py         outgoing email
    wsgi.py         entry point for gunicorn
"""

__version__ = "1.0.0"
