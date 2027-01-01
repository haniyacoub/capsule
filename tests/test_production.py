"""Production mode: customer accounts, isolation between customers, and the guards around them."""
import html
import io
import json
import os
import re
import runpy
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from html import unescape
from pathlib import Path
from unittest import mock

from wardrobe import capsule, catalog, config, db, guests, mail, paths, selection, settings, shared
from wardrobe import profile as profile_mod
from wardrobe.collect.browser import Session
from wardrobe.app import create_app, eur

from . import having

PASSWORD = "correct horse battery"
HX = {"HX-Request": "true"}


def fresh_files():
    for path in (paths.DB_PATH, paths.CATALOG_PATH, paths.DATA_DIR / shared.POOL_NAME):
        path.unlink(missing_ok=True)
    catalog._cache = shared._cache = None


def words(html: str) -> str:
    """What a visitor reads on a page: its text, without the tags and without the head."""
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html.split("</head>", 1)[-1])).strip()


def description(html: str) -> str:
    """The page's description for search results and shared links ("" when it has none)."""
    found = re.search(r'<meta name="description" content="([^"]*)">', html)
    return found.group(1) if found else ""


class ProductionCase(unittest.TestCase):
    def setUp(self):
        fresh_files()
        self._before = (settings.PRODUCTION, settings.SECRET_KEY, settings.SITE_URL)
        settings.PRODUCTION, settings.SECRET_KEY = True, "t" * 48
        mail.OUTBOX.clear()
        self.app = create_app()

    def tearDown(self):
        settings.PRODUCTION, settings.SECRET_KEY, settings.SITE_URL = self._before
        fresh_files()

    def token(self, client) -> str:
        client.get("/login")                         # any page gives the visitor a session
        with client.session_transaction() as session:
            return session["csrf"]

    def post(self, client, url, headers=None, **data):
        return client.post(url, data={**data, "csrf_token": self.token(client)}, headers=headers or {})

    def member(self, email, password=PASSWORD):
        """A browser that has signed up and is logged in."""
        client = self.app.test_client()
        response = self.post(client, "/signup", email=email, password=password)
        self.assertEqual(response.status_code, 302, response.data[:300])
        return client

    def user_id(self, email) -> int:
        return db.get_user_by_email(email)["id"]


class PublicSite(ProductionCase):
    def test_visitors_see_the_website_not_the_app(self):
        # A visitor's home page is the example wardrobe's outfits (test_guests.py), never a customer's app; the website's
        # own words are at /about.
        visitor = self.app.test_client()
        for url in ("/", "/about"):
            home = visitor.get(url)
            self.assertEqual(home.status_code, 200, url)
            self.assertIn(b"Create a free account", home.data, url)
            self.assertNotIn(b"Minimum quality", home.data, url)
            self.assertNotIn(b'class="tabs"', home.data, url)
        for url in ("/legal/impressum", "/legal/privacy", "/legal/terms", "/login", "/signup", "/forgot",
                    "/robots.txt", "/static/app.css"):
            self.assertEqual(visitor.get(url).status_code, 200, url)
        self.assertEqual(visitor.get("/legal/nonsense").status_code, 404)
        self.assertEqual(visitor.get("/healthz").get_json(), {"status": "ok"})

    def test_the_typeface_comes_from_this_site_with_its_licence(self):
        # Fetching fonts from Google's servers is unlawful in Germany (LG München, 2022). Stilsmith serves its
        # one typeface, Archivo, itself, with its open licence next to it, and no page asks another site for a font.
        visitor = self.app.test_client()
        font = "archivo-latin-wdth-normal.woff2"
        fonts = Path(self.app.static_folder) / "fonts"
        self.assertEqual(sorted(f.name for f in fonts.iterdir()), ["OFL-Archivo.txt", font],
                         "static/fonts holds Archivo and its licence, and nothing left over from an earlier typeface")
        response = visitor.get(f"/static/fonts/{font}")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_data()[:4], b"wOF2", f"{font} is not a web font")
        response.close()
        response = visitor.get("/static/fonts/OFL-Archivo.txt")
        licence = response.get_data(as_text=True)
        response.close()
        self.assertIn("SIL Open Font License", licence)
        self.assertIn("The Archivo Project Authors", licence)
        response = visitor.get("/static/app.css")
        css = response.get_data(as_text=True)
        response.close()
        addresses = re.findall(r"url\(([^)]*)\)", css)
        self.assertEqual([a for a in addresses if "woff" in a], [f'"fonts/{font}"'], "one font file, Archivo")
        self.assertEqual([a for a in addresses if "//" in a], [], "the stylesheet loads something from another site")
        self.assertNotIn("@import", css)
        self.assertNotIn("Instrument", css, "the earlier typefaces are gone")
        self.assertNotIn("serif;", css.replace("sans-serif;", ""), "no serif anywhere")
        # The wordmark is the site's name as it is set, put in capitals by the stylesheet, not typed in capitals.
        self.assertRegex(css, r"\.brand \{[^}]*text-transform: uppercase")
        # The font is asked for with the page, not only once the stylesheet has arrived, and every page asks
        # only this site for it: the public pages, a customer's pages and the error page.
        preload = f'<link rel="preload" href="/static/fonts/{font}" as="font" type="font/woff2" crossorigin>'
        ada = self.member("ada@example.com")
        pages = [(visitor, url) for url in ("/", "/about", "/login", "/signup", "/forgot", "/legal/impressum",
                                            "/legal/privacy", "/legal/terms", "/no-such-page")]
        pages += [(ada, url) for url in ("/outfits", "/", "/list", "/slots", "/profile", "/account")]
        for client, url in pages:
            words = client.get(url).get_data(as_text=True)
            if url != "/no-such-page":      # the error page stands on its own and leaves the font to the stylesheet
                self.assertIn(preload, words, url)
            self.assertIn('class="brand" href="', words, url)
            self.assertIn(f">{settings.SITE_NAME}</a>", words, url)
            self.assertNotIn(f">{settings.SITE_NAME.upper()}<", words, url)
            elsewhere = [tag for tag in re.findall(r"<link[^>]*>", words)
                         if re.search(r'href="(https?:)?//', tag) and re.search(r"font|stylesheet|preconnect", tag)]
            self.assertEqual(elsewhere, [], f"{url} asks another site for a font or a stylesheet")
            self.assertNotIn("fonts.googleapis", words, url)
            self.assertNotIn("fonts.gstatic", words, url)

    def test_the_app_needs_a_login(self):
        # With visitors kept out (guests = false in config/site.toml), every page of the app needs a login.
        visitor = self.app.test_client()
        with mock.patch.object(guests, "door_open", return_value=False):
            for url in ("/outfits", "/my-outfits", "/list", "/slots", "/profile", "/account", "/slot/white-tee"):
                response = visitor.get(url)
                self.assertEqual(response.status_code, 302, url)
                self.assertIn("/login?next=", response.headers["Location"])
            button = self.post(visitor, "/settings", headers=HX, mode="cheapest")
            self.assertEqual(button.status_code, 401)
            self.assertEqual(button.headers["HX-Redirect"], "/login")
        # With visitors let in (the default), Outfits shows an example wardrobe to look through (test_guests.py);
        # every other page still needs a login, and a button leads to creating an account, saying why.
        self.assertTrue(guests.door_open())
        self.assertEqual(visitor.get("/outfits").status_code, 200)
        for url in ("/list", "/my-outfits", "/slots", "/profile", "/account", "/slot/white-tee"):
            response = visitor.get(url)
            self.assertEqual(response.status_code, 302, url)
            self.assertIn("/login?next=", response.headers["Location"])
        button = self.post(visitor, "/settings", headers=HX, mode="cheapest")
        self.assertEqual((button.status_code, button.headers["HX-Redirect"]), (401, "/signup?why=you"))

    def test_security_headers_and_cookie_flags(self):
        settings.SITE_URL = "https://capsule.example"
        app = create_app()
        response = app.test_client().get("/login")
        for header in ("Content-Security-Policy", "X-Content-Type-Options", "X-Frame-Options", "Referrer-Policy"):
            self.assertIn(header, response.headers)
        self.assertIn("script-src 'self'", response.headers["Content-Security-Policy"])
        cookie = response.headers["Set-Cookie"]
        for flag in ("Secure", "HttpOnly", "SameSite=Lax"):
            self.assertIn(flag, cookie)

    def test_it_will_not_start_without_a_real_secret(self):
        settings.SECRET_KEY = "short"
        with self.assertRaises(SystemExit):
            create_app()

    def test_it_will_not_start_on_the_values_the_example_file_comes_with(self):
        # deploy/app.env.example is public: whoever forgets to change a line must not end up running on it.
        example = (paths.ROOT / "deploy" / "app.env.example").read_text()
        given = dict(line.split("=", 1) for line in example.splitlines() if line and not line.startswith("#"))
        self.assertGreaterEqual(len(given["SECRET_KEY"]), 32, "long enough to pass the length check, so it needs its own")
        settings.SECRET_KEY = given["SECRET_KEY"]
        with self.assertRaises(SystemExit) as stop:
            create_app()
        self.assertIn("placeholder", str(stop.exception))
        settings.SECRET_KEY = "t" * 48
        with mock.patch.object(settings, "INVITE_CODE", given["INVITE_CODE"]), self.assertRaises(SystemExit) as stop:
            create_app()
        self.assertIn("placeholder", str(stop.exception))

    def test_the_landing_page_says_what_stilsmith_is_in_plain_words(self):
        # A stranger gives the page a few seconds. It says who Stilsmith is for, in the customer's words rather than
        # the planner's; it has one way to log in (the header's) and no drawings from the demo data; search results
        # and shared links get a description. AI pictures are off here (no key), so no model is promised.
        # Its words are at /about, linked from a visitor's header and from every page's foot (a visitor's home page,
        # "/", is the example wardrobe's outfits: test_guests.py), and still at "/" while visitors may not look around.
        page = self.app.test_client().get("/about").get_data(as_text=True)
        with mock.patch.object(guests, "door_open", return_value=False):
            main = [re.search(r"<main>.*</main>", self.app.test_client().get(url).get_data(as_text=True), re.S).group(0)
                    for url in ("/", "/about")]
        self.assertEqual(main[0], main[1], "the same words")
        text = words(page)
        self.assertRegex(text, r"\bmen's wardrobe\b")
        # Menswear only, said in the headline, the page's title and the first step.
        self.assertIn("A small menswear wardrobe where everything goes with everything.", text)
        self.assertIn("<title>Stilsmith — menswear: a small wardrobe that works together</title>", page)
        # The size of the wardrobe follows the budget (config/budget.toml), and that is all it promises of the budget:
        # on the stores' real prices a small budget may not buy what it plans (test_budget.py).
        self.assertIn("Stilsmith plans menswear pieces that all go together, as many as your budget sets (up to 24), "
                      "and you can change any of them.", text)
        self.assertIn("plans a men's wardrobe in one colour palette, sized to your budget (up to 24 pieces),", text)
        self.assertIn("or let Stilsmith fit everything to your budget, and say so where even the cheapest options "
                      "cost more.", text)
        # How the wardrobe comes about is said as it works: it is the outfits he says yes to (test_yes.py).
        self.assertIn("Say yes to the outfits you like", text)
        self.assertIn("Your wardrobe is the pieces of the outfits you say yes to, and each outfit says what it would "
                      "add: how many new pieces, and what they cost.", text)
        self.assertIn("Your shopping list holds only the pieces of the outfits you said yes to.", text)
        for planner in ("slot", "candidate", "score"):
            self.assertNotIn(planner, text.lower())
        self.assertEqual(text.count("Log in"), 1, "one way to log in: the header's")
        self.assertIn("Create a free account", text)
        self.assertIn("Free. You buy straight from the stores, in your sizes. Stilsmith never takes payment.", text)
        # Nothing is published here, so every customer gets the invented demo products: the page says so, in the
        # words of the "Demo data" line inside, and promises no real product from a named store
        # (test_programmes.py has the page with a published list).
        self.assertIn("picks a product for each and shows you the outfits they make. For now the products are "
                      "invented examples, not real products, prices or stock.", text)
        self.assertNotIn("real product for each", text)
        for store in ("COS", "Weekday"):
            self.assertNotIn(store, text)
        self.assertNotIn("/mock/img", page)
        self.assertNotIn("<img", page)
        self.assertEqual(description(page), "Plan a men's wardrobe where everything goes with everything, sized to "
                                            "your budget: up to 24 pieces. Free.")
        self.assertNotIn("model", text + description(page))
        self.assertEqual(description(self.app.test_client().get("/login").get_data(as_text=True)), "",
                         "the description belongs to the landing page")

    def test_the_public_pages_lead_a_customer_to_the_outfits(self):
        ada = self.member("ada@example.com")
        for url in ("/legal/impressum", "/legal/privacy", "/legal/terms"):
            nav = re.search(r'<nav class="public-nav"[^>]*>(.*?)</nav>', ada.get(url).get_data(as_text=True), re.S).group(1)
            self.assertEqual(re.findall(r'href="([^"]*)">([^<]*)</a>', nav), [("/outfits", "Open my outfits")], url)

    def test_reading_the_website_sets_no_cookie(self):
        # A visitor who only reads (the landing page, the legal pages, a page that isn't there, the icon) is given no
        # cookie, so there is nothing to ask consent for. The forms that need one for their token (sign-up, log-in, a
        # forgotten password) still set it through their hidden field, and a customer's buttons still carry the token.
        # (Outfits too, open to a visitor without an account: the example wardrobe, test_guests.py.)
        for url in ("/", "/about", "/legal/impressum", "/legal/privacy", "/legal/terms", "/no-such-page",
                    "/favicon.ico", "/outfits"):
            visitor = self.app.test_client()
            for ask in (visitor.get, visitor.head):
                response = ask(url)
                self.assertNotIn("Set-Cookie", response.headers, f"{ask.__name__.upper()} {url}")
                response.close()
            self.assertIsNone(visitor.get_cookie("session"), url)
        for url in ("/signup", "/login", "/forgot"):
            for ask in ("get", "head"):
                response = getattr(self.app.test_client(), ask)(url)
                self.assertEqual(response.status_code, 200, f"{ask.upper()} {url}")
                self.assertIn("session=", response.headers.get("Set-Cookie", ""), f"{ask.upper()} {url}")
        self.assertNotIn("hx-headers", self.app.test_client().get("/").get_data(as_text=True))
        ada = self.member("ada@example.com")
        self.assertIn("hx-headers", ada.get("/legal/privacy").get_data(as_text=True), "a customer's pages carry the token")

    def test_asking_with_head_is_never_taken_for_a_sent_form(self):
        # Link checkers and "curl -I" ask with HEAD. It gets the page, as GET does: it is not a failed log-in (enough of
        # those lock the address out), it asks for no reset link and it doesn't use one up.
        visitor = self.app.test_client()
        for url in ("/login", "/signup", "/forgot"):
            self.assertEqual(visitor.head(url).status_code, 200, url)
        self.assertEqual(db.failed_logins("", "127.0.0.1", settings.LOGIN_WINDOW_SECONDS), (0, 0))
        self.assertNotIn("reset link", visitor.get("/login").get_data(as_text=True), "HEAD /forgot sent the form")
        self.member("ada@example.com")
        self.post(visitor, "/forgot", email="ada@example.com")
        reset = re.search(r"/reset/[\w-]+", mail.OUTBOX[-1]["body"]).group(0)
        self.assertEqual(visitor.head(reset).status_code, 200)
        self.assertEqual(visitor.get(reset).status_code, 200, "the link still works after a HEAD")

    def test_stilsmith_has_its_own_icons(self):
        # Browsers and search engines ask for /favicon.ico by themselves (Google wants a multiple of 48 px); an iPhone
        # puts the 180 px square on its home screen; Android installs Stilsmith from the manifest's PNGs, opening the
        # outfits, in the colour of the page. Every file is the size it says it is.
        visitor = self.app.test_client()

        def fetch(url):
            response = visitor.get(url)
            self.assertEqual(response.status_code, 200, url)
            data, kind = response.get_data(), response.mimetype
            response.close()
            return data, kind

        def png_size(data: bytes) -> str:
            self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n", "not a PNG")
            return f"{int.from_bytes(data[16:20], 'big')}x{int.from_bytes(data[20:24], 'big')}"

        icon, kind = fetch("/favicon.ico")
        self.assertEqual((kind, icon[:4]), ("image/x-icon", b"\x00\x00\x01\x00"), "an ICO file")
        self.assertEqual(png_size(icon[22:]), "48x48")
        touch, kind = fetch("/static/apple-touch-icon.png")
        self.assertEqual((kind, png_size(touch)), ("image/png", "180x180"))

        page = visitor.get("/").get_data(as_text=True)
        for link in ('<link rel="icon" href="/favicon.ico" sizes="48x48">',
                     '<link rel="icon" href="/static/icon.svg" type="image/svg+xml">',
                     '<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">'):
            self.assertIn(link, page)
        self.assertNotIn('rel="icon" href="data:', page)
        manifest = json.loads(fetch("/static/app.webmanifest")[0])
        # The manifest is a plain file, so it names the product itself: as the setting every page takes it from.
        self.assertEqual((manifest["name"], manifest["short_name"]), (settings.SITE_NAME, settings.SITE_NAME),
                         "the installed app is called what the pages call it")
        self.assertEqual(manifest["start_url"], "/outfits", "the installed app opens on the outfits, Stilsmith's home")
        light = re.search(r'<meta name="theme-color" content="([^"]+)" media="\(prefers-color-scheme: light\)">', page)
        self.assertEqual(manifest["theme_color"], light.group(1))
        pngs = {(i["sizes"], i["purpose"]): i["src"] for i in manifest["icons"] if i["type"] == "image/png"}
        self.assertEqual(set(pngs), {("192x192", "any"), ("512x512", "any"), ("512x512", "maskable")})
        for (sizes, _), src in pngs.items():
            data, kind = fetch(src)
            self.assertEqual((kind, png_size(data)), ("image/png", sizes), src)

    def test_unfinished_pages_and_log_in_stay_out_of_search_results(self):
        # The legal pages say 'Not written yet', and log-in, a forgotten password and a reset link are nothing to find
        # in a search engine. The landing page and sign-up are.
        noindex = '<meta name="robots" content="noindex">'
        visitor = self.app.test_client()
        for url in ("/legal/impressum", "/legal/privacy", "/legal/terms"):
            page = visitor.get(url).get_data(as_text=True)
            self.assertIn(noindex, page, url)
            self.assertIn("Not written yet", page, "the tag goes with the placeholder")
        for url in ("/login", "/forgot"):
            self.assertIn(noindex, visitor.get(url).get_data(as_text=True), url)
        for url in ("/", "/about", "/signup"):
            self.assertNotIn(noindex, visitor.get(url).get_data(as_text=True), url)
        self.member("ada@example.com")
        self.post(visitor, "/forgot", email="ada@example.com")
        reset = re.search(r"/reset/[\w-]+", mail.OUTBOX[-1]["body"]).group(0)
        self.assertIn(noindex, visitor.get(reset).get_data(as_text=True))


class Accounts(ProductionCase):
    def test_signing_up_lands_in_your_own_capsule(self):
        ada = self.member("ada@example.com")
        page = ada.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Minimum quality", page.data)
        self.assertIn(b"Demo data", page.data)
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(sum(s["qty"] for s in db.list_slots()), 9, "what the example's 300 € buy")
            self.assertEqual(db.get_setting("mode"), "budget", "a new account starts on Best for budget")
        stored = db.get_user_by_email("ADA@example.com")          # addresses are case-insensitive
        self.assertNotIn(PASSWORD, stored["password_hash"])
        self.assertTrue(stored["password_hash"].startswith(("scrypt:", "pbkdf2:")))

    def test_sign_up_checks_what_it_is_given(self):
        visitor = self.app.test_client()
        self.assertEqual(self.post(visitor, "/signup", email="not-an-address", password=PASSWORD).status_code, 400)
        self.assertEqual(self.post(visitor, "/signup", email="a@example.com", password="short").status_code, 400)
        self.assertEqual(self.post(visitor, "/signup", email="a@example.com", password="a@example.com").status_code, 400)
        self.member("taken@example.com")
        again = self.post(self.app.test_client(), "/signup", email="Taken@Example.com", password=PASSWORD)
        self.assertEqual(again.status_code, 400)
        self.assertIsNone(db.get_user_by_email("a@example.com"))

    def test_log_out_and_back_in(self):
        ada = self.member("ada@example.com")
        self.post(ada, "/logout")
        self.assertEqual(ada.get("/account").status_code, 302)
        wrong = self.post(ada, "/login", email="ada@example.com", password="wrong password")
        self.assertEqual(wrong.status_code, 401)
        unknown = self.post(ada, "/login", email="nobody@example.com", password=PASSWORD)
        self.assertEqual(unknown.status_code, 401)
        self.assertIn(b"Email or password is wrong", unknown.data)   # the same answer for both
        back = self.post(ada, "/login", email="ada@example.com", password=PASSWORD, next="/list")
        self.assertEqual((back.status_code, back.headers["Location"]), (302, "/list"))   # back to the page asked for
        elsewhere = self.post(self.app.test_client(), "/login", email="ada@example.com", password=PASSWORD,
                              next="https://evil.example/")
        self.assertEqual(elsewhere.headers["Location"], "/outfits")  # never redirects off the site

    def test_logging_in_opens_the_outfits_and_never_another_site(self):
        self.member("ada@example.com")
        with db.as_user(self.user_id("ada@example.com")):
            db.set_setting("welcome", "done")       # she has been through the welcome (StartsWithAWelcome)

        def lands(**next_page) -> str:
            client = self.app.test_client()
            return self.post(client, "/login", email="ada@example.com", password=PASSWORD, **next_page).headers["Location"]

        self.assertEqual(lands(), "/outfits", "the outfits on the model are Stilsmith's home")
        self.assertEqual(lands(next="/slot/white-tee?sort=score"), "/slot/white-tee?sort=score")
        # Browsers read "\" as "/" and drop tabs and line breaks from an address: each of these leaves the site.
        for elsewhere in ("https://evil.example/", "//evil.example", "/\\evil.example", "\\\\evil.example",
                          "/\t/evil.example", "/\n/evil.example", "javascript:alert(1)", ""):
            self.assertEqual(lands(next=elsewhere), "/outfits", repr(elsewhere))
        bob = self.member("bob@example.com")
        self.assertEqual(bob.get("/login").headers["Location"], "/outfits", "already logged in: straight home")

    def test_guessing_a_password_is_slowed_down(self):
        self.member("ada@example.com")
        guesser = self.app.test_client()
        for _ in range(settings.LOGIN_MAX_FAILURES_PER_EMAIL):
            self.assertEqual(self.post(guesser, "/login", email="ada@example.com", password="guess").status_code, 401)
        locked = self.post(guesser, "/login", email="ada@example.com", password=PASSWORD)
        self.assertEqual(locked.status_code, 429, "even the right password waits once the limit is hit")

    def test_a_forgotten_password_can_be_reset_once(self):
        ada = self.member("ada@example.com")
        visitor = self.app.test_client()
        self.post(visitor, "/forgot", email="nobody@example.com")
        self.assertEqual(mail.OUTBOX, [], "no mail, and the same answer, for an unknown address")
        self.post(visitor, "/forgot", email="ada@example.com")
        link = re.search(r"/reset/[\w-]+", mail.OUTBOX[-1]["body"]).group(0)
        self.assertEqual(visitor.get(link).status_code, 200)
        self.assertEqual(self.post(visitor, link, password="tiny").status_code, 400)
        self.assertEqual(self.post(visitor, link, password="a brand new password").status_code, 302)
        self.assertEqual(visitor.get(link).status_code, 302, "the link works once")
        self.assertEqual(ada.get("/account").status_code, 302, "the old session was signed out")
        self.assertEqual(self.post(visitor, "/login", email="ada@example.com", password=PASSWORD).status_code, 401)
        self.assertEqual(self.post(visitor, "/login", email="ada@example.com",
                                   password="a brand new password").status_code, 302)

    def test_changing_the_password_signs_out_other_devices(self):
        laptop = self.member("ada@example.com")
        phone = self.app.test_client()
        self.post(phone, "/login", email="ada@example.com", password=PASSWORD)
        self.assertEqual(phone.get("/account").status_code, 200)
        self.post(laptop, "/account/password", current=PASSWORD, password="another long password")
        self.assertEqual(laptop.get("/account").status_code, 200, "the device that changed it stays in")
        self.assertEqual(phone.get("/account").status_code, 302)
        self.post(laptop, "/account/password", current="wrong", password="yet another password")
        self.assertEqual(self.post(self.app.test_client(), "/login", email="ada@example.com",
                                   password="another long password").status_code, 302)

    def test_a_copy_of_your_data_and_deleting_it_all(self):
        ada = self.member("ada@example.com")
        uid = self.user_id("ada@example.com")
        copy = json.loads(ada.get("/account/export").data)
        self.assertEqual(copy["account"]["email"], "ada@example.com")
        self.assertIn("profile", copy["settings"])
        self.assertTrue(copy["slots"])
        self.assertNotIn("password", json.dumps(copy).lower())

        self.post(ada, "/account/delete", current="wrong password")
        self.assertIsNotNone(db.get_user(uid), "the wrong password deletes nothing")
        self.post(ada, "/account/delete", current=PASSWORD)
        self.assertIsNone(db.get_user(uid))
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            for table in ("settings", "slots", "saved_outfits", "catalogs", "reset_tokens"):
                rows = con.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id = ?", (uid,)).fetchone()[0]
                self.assertEqual(rows, 0, table)
        self.assertEqual(ada.get("/account").status_code, 302)
        self.assertEqual(self.post(ada, "/login", email="ada@example.com", password=PASSWORD).status_code, 401)


class SaysWhatReallyHappens(ProductionCase):
    """Sign-up, the Account page and the privacy outline say what Stilsmith really does with a customer's data."""

    @staticmethod
    def said(html: str) -> str:
        """A page's words as they read: no tags, no character references, no space left before a full stop."""
        return re.sub(r" ([.,:;)])", r"\1", unescape(words(html)))

    def test_sign_up_asks_nobody_to_accept_the_privacy_policy_and_says_18(self):
        # The privacy policy is information, not terms. Google's terms for its AI models rule out a service for people
        # under 18. Above the form: what an account costs, and that leaving takes everything with it.
        page = self.app.test_client().get("/signup").get_data(as_text=True)
        text = self.said(page)
        self.assertNotIn("accept", text.lower())
        self.assertIn("Free. No card. Delete your account and everything in it at any time.", text)
        self.assertIn("By creating an account you agree to the terms of use and confirm you are 18 or over. "
                      "How Stilsmith uses your data: privacy policy.", text)
        for link in ('<a href="/legal/terms">terms of use</a>', '<a href="/legal/privacy">privacy policy</a>',
                     '<a href="/login">Log in</a>'):
            self.assertIn(link, page)

    def test_the_account_page_names_the_model_and_the_photo_in_what_is_kept_and_what_is_deleted(self):
        ada = self.member("ada@example.com")
        self.post(ada, "/profile/model", build="athletic")
        page = ada.get("/account").get_data(as_text=True)
        cards = {self.said(title): self.said(body)
                 for title, body in re.findall(r"<h2>(.*?)</h2>(.*?)</section>", page, re.S)}
        kept, deleted = cards["Your data"], cards["Delete account"]
        for what in ("the model you built", "your photo"):
            self.assertIn(what, kept)
            self.assertIn(what, deleted)
        self.assertIn("the pictures made from it", deleted)
        self.assertIn("your photo and the pictures made from it (see or delete them on Profile).", kept)
        self.assertIn('href="/profile#photo">Profile</a>', page, "where to see or delete the photo")
        text = self.said(page)
        self.assertIn("Logged in as ada@example.com.", text)
        self.assertIn("Changing it logs you out on every other device.", text)
        self.assertNotRegex(text.lower(), r"\bslots?\b|\bsign(ed|s)? (in|out)\b", "the planner's words, or 'sign in'")
        copy = json.loads(ada.get("/account/export").data)      # what the page lists is in the copy
        self.assertEqual(copy["settings"]["model"], {"build": "athletic"})
        self.assertIn("ai_pictures_asked_for_at", copy)
        self.assertIn("your_photo", copy)

    def test_changing_the_password_says_you_were_logged_out_everywhere_else(self):
        ada = self.member("ada@example.com")
        self.post(ada, "/account/password", current=PASSWORD, password="another long password")
        self.assertIn("Password changed. You've been logged out everywhere else.",
                      self.said(ada.get("/account").get_data(as_text=True)))

    def test_the_privacy_outline_gives_the_times_the_code_keeps_things(self):
        # Facts for the operator's lawyer, each one checked against what the code does: the network addresses kept
        # with every attempt to sign up (1 hour) and with a wrong password (24 hours), the times pictures were asked
        # for (48 hours), the log-in cookie (SESSION_DAYS) and the one that ends with the browser, the right to object
        # and the minimum age.
        import time
        from werkzeug.http import parse_date

        text = self.said(self.app.test_client().get("/legal/privacy").get_data(as_text=True))
        for fact in ("Network (IP) addresses: of each attempt to create an account with a valid email address and "
                     "password, whether or not it then succeeds, kept for 1 hour",
                     "of each wrong password, with the email address that was tried, kept for 24 hours",
                     "The times you asked for a picture are kept for 48 hours",
                     f"keep you logged in for {settings.SESSION_DAYS} days after your last visit",
                     "so do logging out, deleting the account and following an expired reset link",
                     "Reading the other public pages (the home page, these legal pages) sets none",
                     "to object to its use", "Minimum age: 18."):
            self.assertIn(fact, text)
        self.assertIn("Not written yet", text, "facts for a lawyer, not the policy itself")

        now = time.time()
        with closing(sqlite3.connect(paths.DB_PATH)) as con, con:     # one entry just past its time, one just inside
            con.executemany("INSERT INTO signups (ip, at) VALUES (?, ?)",
                            [("192.0.2.1", now - 3600 - 60), ("192.0.2.2", now - 3600 + 60)])
            con.executemany("INSERT INTO login_attempts (email, ip, at) VALUES (?, ?, ?)",
                            [("old@example.com", "192.0.2.1", now - 24 * 3600 - 60),
                             ("young@example.com", "192.0.2.2", now - 24 * 3600 + 60)])
            con.executemany("INSERT INTO look_requests (user_id, at) VALUES (NULL, ?)",
                            [(now - 48 * 3600 - 60,), (now - 48 * 3600 + 60,)])
        self.member("ada@example.com")                                                       # a new account
        logging_in = self.app.test_client()
        self.post(logging_in, "/login", email="ada@example.com", password="not the password")  # a wrong password
        with db.as_user(self.user_id("ada@example.com")):
            db.take_look_ticket(now - 24 * 3600, per_day=100, per_user=10)                       # a picture
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            self.assertEqual({r[0] for r in con.execute("SELECT ip FROM signups")}, {"192.0.2.2", "127.0.0.1"})
            self.assertEqual({r[0] for r in con.execute("SELECT email FROM login_attempts")},
                             {"young@example.com", "ada@example.com"})
            self.assertEqual(con.execute("SELECT COUNT(*) FROM look_requests WHERE at < ?", (now,)).fetchone()[0], 1)

        # Every attempt is kept for the hour, not only the ones that make an account: here a second sign-up with
        # the same address, which is refused.
        refused = self.post(self.app.test_client(), "/signup", email="ada@example.com", password=PASSWORD)
        self.assertEqual(refused.status_code, 400)
        self.assertIn("already an account", refused.get_data(as_text=True))
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM signups WHERE ip = ?", ("127.0.0.1",)).fetchone()[0], 2)
        # ...and only attempts with a valid email address and password, as the outline says: these two are not kept.
        for email, password in (("not an address", PASSWORD), ("eve@example.com", "short")):
            refused = self.post(self.app.test_client(), "/signup", email=email, password=password)
            self.assertEqual(refused.status_code, 400, email)
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM signups WHERE ip = ?", ("127.0.0.1",)).fetchone()[0], 2)

        cookie = self.post(logging_in, "/login", email="ada@example.com", password=PASSWORD).headers["Set-Cookie"]
        lasts = parse_date(re.search(r"Expires=([^;]+)", cookie).group(1)).timestamp() - time.time()
        self.assertAlmostEqual(lasts / 86400, settings.SESSION_DAYS, delta=0.01)
        # The cookie that ends when the browser closes, set to carry a message to the next page (the forms' own is
        # checked in test_reading_the_website_sets_no_cookie).
        bob = self.member("bob@example.com")
        for said, answer in (("log out", self.post(logging_in, "/logout")),
                             ("delete the account", self.post(bob, "/account/delete", current=PASSWORD)),
                             ("an expired reset link", self.app.test_client().get("/reset/no-such-link"))):
            cookie = answer.headers.get("Set-Cookie", "")
            self.assertIn("session=", cookie, said)
            self.assertNotIn("Expires=", cookie, said)


class OutfitsIsHome(ProductionCase):
    """The outfits on the AI model are Stilsmith's home: the first tab, and where log-in and the wordmark lead.
    The plan has no tab: the Wardrobe page, and every message that sends you to it, link to it."""

    BRAND = re.compile(r'<a class="brand" href="([^"]*)">Stilsmith</a>')
    GONE = ("Slots page", "under Slots", "open Outfits")     # pointers to tabs that no longer exist

    @staticmethod
    def tabs(html: str) -> list[tuple[str, str, bool]]:
        """The tab bar, in order: (name, address, marked as the current page)."""
        nav = re.search(r'<nav class="tabs"[^>]*>(.*?)</nav>', html, re.S).group(1)
        return [(name, href, 'aria-current="page"' in more)
                for href, more, name in re.findall(r'<a href="([^"]*)"([^>]*)>([^<]*)</a>', nav)]

    def test_three_plain_tabs_with_the_outfits_first(self):
        ada = self.member("ada@example.com")
        tabs = [("Outfits", "/outfits"), ("My wardrobe", "/"), ("Profile", "/profile")]
        # The plan and a piece's page belong to the Wardrobe, so its tab stays lit there.
        for url, lit in (("/outfits", "Outfits"), ("/", "My wardrobe"), ("/slots", "My wardrobe"),
                         ("/slot/white-tee", "My wardrobe"), ("/list", "My wardrobe"), ("/budget", "Outfits"),
                         ("/profile", "Profile"), ("/account", "Profile")):
            shown = self.tabs(ada.get(url).data.decode())
            self.assertEqual([(name, href) for name, href, _ in shown], tabs, url)
            self.assertEqual([name for name, _, on in shown if on], [lit], url)
        self.assertRegex(ada.get("/profile").data.decode(), r'<p class="cc-account"><a href="/account"><span>Account</span>',
                         "the account is at Profile's foot")
        self.assertNotIn('href="/account"', ada.get("/").data.decode(), "and not in the header beside Profile")

    def test_the_wordmark_leads_home(self):
        visitor = self.app.test_client()
        for url in ("/", "/login", "/signup", "/legal/privacy"):
            self.assertEqual(self.BRAND.search(visitor.get(url).data.decode()).group(1), "/", url)
        ada = self.member("ada@example.com")
        for url in ("/", "/outfits", "/list", "/slots", "/slot/white-tee", "/profile", "/account", "/legal/privacy"):
            self.assertEqual(self.BRAND.search(ada.get(url).data.decode()).group(1), "/outfits", url)

    def test_one_main_heading_on_every_main_page(self):
        ada = self.member("ada@example.com")
        for url, heading in (("/outfits", "Outfits"), ("/", "My wardrobe"), ("/list", "Shopping list"),
                             ("/slots", "Your plan"), ("/profile", "Profile"), ("/budget", "Your budget"), ("/account", "Your account")):
            self.assertEqual(re.findall(r"<h1[^>]*>([^<]*)</h1>", ada.get(url).data.decode()), [heading], url)
        plan = ada.get("/slots").data.decode()
        self.assertIn("<title>Your plan · Stilsmith</title>", plan)
        self.assertRegex(plan, re.compile(r'<p class="crumb"><a href="/">.*?Wardrobe</a></p>', re.S))

    def test_edit_the_plan_is_one_tap_from_the_wardrobe(self):
        ada = self.member("ada@example.com")
        with db.as_user(self.user_id("ada@example.com")):
            pieces = sum(s["qty"] for s in db.list_slots())     # a white tee ×2 is two pieces, as in the bar
            having.the_whole_plan()         # every piece of the plan is in her wardrobe
        self.assertIn(f'Your outfits are made from a plan of {pieces} pieces. <a href="/slots">Edit the plan</a>', ada.get("/").data.decode())
        with db.as_user(self.user_id("ada@example.com")):
            db.replace_slots([])
        empty = ada.get("/").data.decode()
        self.assertIn('<a href="/slots">Edit the plan</a>', empty)
        self.assertNotIn("in your plan ·", empty)
        for gone in self.GONE:
            self.assertNotIn(gone, empty)

    def test_messages_that_send_you_to_the_plan_carry_the_link(self):
        ada = self.member("ada@example.com")
        form = {"top_size": "M", "waist": "32", "length": "32", "shoe": "43", "height_cm": "180", "weight_kg": "75",
                "budget": "1500", "liked": "black, grey, white", "refused": "", "use": "both", "shoes": "on",
                "outerwear": "on", "owned": "<b>lucky</b> charm"}
        saved = self.post(ada, "/profile", **form)
        self.assertEqual(saved.headers["Location"], "/outfits", "the rebuilt plan is shown on the model")
        rebuilt = ada.get("/outfits").data.decode()
        with db.as_user(self.user_id("ada@example.com")):
            pieces = sum(s["qty"] for s in db.list_slots())
            first = db.list_slots()[0]
        self.assertIn(f"Your plan now has {pieces} pieces in your colours.", rebuilt)
        self.assertIn('“&lt;b&gt;lucky&lt;/b&gt; charm” is: add it to your plan by hand. <a href="/slots">Edit the plan</a>',
                      rebuilt, "what the customer typed is shown as text, the link as a link")
        self.assertNotIn("<b>lucky</b>", rebuilt)

        # A plan changed on the plan page is not rebuilt without asking; the line says so, with the button that plans
        # it from these answers (the plan page has the same one).
        self.post(ada, f"/slots/{first['id']}/save", name="My own name", category=first["category"],
                  colour=first["colour"], qty=str(first["qty"]))
        self.post(ada, "/profile", **{**form, "liked": "navy, grey", "owned": ""})
        kept = ada.get("/profile").data.decode()
        line = re.search(r'<div class="flash plan-kept" role="status">.*?</div>', kept, re.S).group(0)
        self.assertIn("<span>Profile saved. Your plan stays as you edited it.</span>", line)
        self.assertIn('<form method="post" action="/slots/repropose" data-confirm="Start over from your profile?', line)
        self.assertIn('<button class="link">Start over from my profile</button>', line)
        self.assertIn('name="csrf_token"', line, "a form of its own, with the page's token")
        self.assertIn("Start over from my profile</button>", ada.get("/slots").data.decode())
        for page in (rebuilt, kept):
            for gone in self.GONE:
                self.assertNotIn(gone, page)


class StartsWithAWelcome(ProductionCase):
    """A new customer is asked a few short things first, one a page (his sizes, what he dresses for, his colours, his
    budget, his stores; where AI pictures are on, also who wears his outfits), each of which he may skip, and then
    shown outfits. Nothing on the way looks like a total of his own: no budget bar
    with figures, no "over budget", and no box of example values to make his. (What the welcome's steps save, and
    what a yes to an outfit does, is tested in test_yes.py.)"""

    EXAMPLE_FORM = {"top_size": "M", "waist": "32", "length": "32", "shoe": "43", "height_cm": "180", "weight_kg": "78",
                    "budget": "300", "liked": "navy, grey, white, olive", "refused": "", "use": "both", "shoes": "on",
                    "outerwear": "on", "owned": ""}

    @staticmethod
    def example_notes(page: str) -> list[str]:
        """Every paragraph on the page that speaks of example values, as the customer reads it."""
        main = page.split("<main>", 1)[1].split("</main>", 1)[0]
        return [text for text in (words(p) for p in re.findall(r"<p[^>]*>.*?</p>", main, re.S)) if "example" in text.lower()]

    def test_signing_up_opens_the_welcome_and_then_the_outfits_with_no_total_of_someone_elses(self):
        ada = self.app.test_client()
        signed_up = self.post(ada, "/signup", email="ada@example.com", password=PASSWORD)
        self.assertEqual((signed_up.status_code, signed_up.headers["Location"]), (302, "/welcome"))
        with ada.session_transaction() as session:
            self.assertNotIn("_flashes", session, "no message to read before the welcome")
        first = ada.get("/welcome").data.decode()
        self.assertIn("Step 1 of 5", first)
        self.assertEqual(re.findall(r"<h1[^>]*>([^<]*)</h1>", first), ["Your sizes"])
        self.assertNotIn('id="summary"', first, "no budget bar in the welcome: he has not chosen anything yet")
        self.assertNotIn("€", first)
        # Skipped five times, he is on the outfits. The bar says his wardrobe is empty; nothing is his total.
        for step in (1, 2, 3, 4, 5):
            skipped = self.post(ada, "/welcome" if step == 1 else f"/welcome/{step}", skip="1")
            self.assertEqual(skipped.headers["Location"], f"/welcome/{step + 1}" if step < 5 else "/outfits")
        page = ada.get("/outfits").data.decode()
        self.assertNotIn("Make them mine", page)
        self.assertNotIn("Starter outfits", page)
        self.assertNotIn('class="starter"', page)
        bar = re.search(r'<section id="summary".*?</section>', page, re.S).group(0)
        self.assertEqual(words(bar), "Your wardrobe: nothing yet . Add the outfits you like, and their pieces are counted here . Set a budget")
        self.assertNotIn("Over", bar)
        self.assertNotIn("1,500", bar, "the budget every account starts with is not his: it is not shown as one")
        for url in ("/", "/list", "/profile"):
            bar = re.search(r'<section id="summary".*?</section>', ada.get(url).data.decode(), re.S).group(0)
            self.assertIn("Your wardrobe: nothing yet", bar, url)
        again = ada.get("/signup")
        self.assertEqual((again.status_code, again.headers["Location"]), (302, "/outfits"), "already has an account")

    def test_someone_who_left_the_welcome_is_offered_it_again_when_he_logs_in_and_not_after_it(self):
        ada = self.member("ada@example.com")

        def lands() -> str:
            client = self.app.test_client()
            return self.post(client, "/login", email="ada@example.com", password=PASSWORD).headers["Location"]

        self.assertEqual(lands(), "/welcome")
        self.post(ada, "/welcome", skip="1")
        self.assertEqual(lands(), "/welcome", "he is not through it yet")
        self.post(ada, "/welcome/4", skip="1")
        self.assertEqual(lands(), "/welcome", "nor after any question but the last")
        self.post(ada, "/welcome/5", skip="1")
        self.assertEqual(lands(), "/outfits")

    def test_the_first_profile_save_shows_the_outfits_and_his_budget_is_his(self):
        ada = self.member("ada@example.com")
        saved = self.post(ada, "/profile", **{**self.EXAMPLE_FORM, "budget": "900"})     # the budget alone, changed
        self.assertEqual(saved.headers["Location"], "/outfits")
        page = ada.get("/outfits").data.decode()
        # The budget sizes the plan (config/budget.toml): his is planned afresh for it, and the outfits show it.
        pieces = capsule.pieces_at({**profile_mod.EXAMPLE, "budget": 900}, 900)
        self.assertIn(f'<p class="flash" role="status">Your plan now has {pieces} pieces in your colours.</p>', page)
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(sum(s["qty"] for s in db.list_slots()), pieces)
        self.assertIn("Your wardrobe: nothing yet", page, "a budget alone puts nothing into his wardrobe")
        # With a piece in his wardrobe the bar counts it against the budget he gave.
        with db.as_user(self.user_id("ada@example.com")):
            having.the_whole_plan(budget=False)
        page = ada.get("/outfits").data.decode()
        self.assertIn(f"of </span><a href=\"/budget\" title=\"Change your budget\"><b>{eur(900)}</b>", page)
        self.assertEqual(self.example_notes(ada.get("/profile").data.decode()), [], "no note about example values left")

    def test_a_new_accounts_profile_says_plainly_what_he_has_not_given_and_has_no_box_of_example_values(self):
        ada = self.member("ada@example.com")
        page = ada.get("/profile").data.decode()
        self.assertNotIn('id="example-note"', page)
        self.assertNotIn("These are example values", page)
        said = [words(p) for p in re.findall(r'<p class="muted small not-given"[^>]*>.*?</p>', page, re.S)]
        self.assertEqual(said, [
            "You have not given your sizes yet. These are the sizes we start with; change them to yours and save.",
            "You have not chosen colours yet. Until you do, your outfits start from navy, grey, white, olive."])
        ask = ada.get("/budget").data.decode()
        self.assertIn("You have not set one yet. Until you do, your outfits are planned for 300", words(ask))
        budget = re.search(r'<input [^>]*name="budget"[^>]*>', ask).group(0)
        self.assertIn('value=""', budget, "the budget field is empty until he gives one")
        # "These are my sizes" on Buy this outfit or the shopping list: the line about the sizes goes.
        self.post(ada, "/profile/sizes-ok")
        page = ada.get("/profile").data.decode()
        self.assertNotIn("You have not given your sizes yet", page)
        self.assertIn("You have not chosen colours yet", page)
        # A save of the form, with a budget typed: the colours and the budget are his now.
        self.post(ada, "/profile", **{**self.EXAMPLE_FORM, "budget": "900"})
        page = ada.get("/profile").data.decode()
        self.assertEqual(re.findall(r'class="muted small not-given"', page), [])
        page = ada.get("/budget").data.decode()
        self.assertIn('value="900"', re.search(r'<input [^>]*name="budget"[^>]*>', page).group(0))

    def test_a_plan_edited_by_hand_is_kept_by_a_save_of_the_profile(self):
        ada = self.member("ada@example.com")
        with db.as_user(self.user_id("ada@example.com")):
            first = db.list_slots()[0]
        self.post(ada, f"/slots/{first['id']}/save", name="My own name", category=first["category"],
                  colour=first["colour"], qty=str(first["qty"]))
        saved = self.post(ada, "/profile", **{**self.EXAMPLE_FORM, "liked": "black, grey"})
        self.assertEqual(saved.headers["Location"], "/profile", "the edited plan stays")
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(db.list_slots()[0]["name"], "My own name")


class Isolation(ProductionCase):
    def test_two_customers_never_see_each_others_wardrobe(self):
        ada, bob = self.member("ada@example.com"), self.member("bob@example.com")
        a, b = self.user_id("ada@example.com"), self.user_id("bob@example.com")

        self.post(ada, "/slots/add", name="Ada's secret scarf slot", category="cardigan", colour="burgundy", qty="1")
        self.post(ada, "/slot/white-tee/own")
        with db.as_user(a):
            ada_slots = {s["id"] for s in db.list_slots()}
            ada_total = selection.build().total
            self.assertTrue(db.get_slot("white-tee")["owned"])
        with db.as_user(b):
            bob_slots = {s["id"] for s in db.list_slots()}
            self.assertFalse(db.get_slot("white-tee")["owned"])
            self.assertNotEqual(selection.build().total, ada_total)
        secret = (ada_slots - bob_slots).pop()

        self.assertNotIn(b"secret scarf", bob.get("/slots").data)
        self.assertEqual(bob.get(f"/slot/{secret}").status_code, 404)
        self.assertEqual(self.post(bob, f"/slots/{secret}/delete").status_code, 404)
        self.assertEqual(self.post(bob, f"/slot/{secret}/own").status_code, 404)
        with db.as_user(a):
            self.assertIsNotNone(db.get_slot(secret), "still there for its owner")

        export = json.loads(bob.get("/account/export").data)
        self.assertNotIn("secret scarf", json.dumps(export))

    def test_saved_outfits_and_added_items_are_private_too(self):
        ada, bob = self.member("ada@example.com"), self.member("bob@example.com")
        with db.as_user(self.user_id("ada@example.com")):
            knit = next(s["id"] for s in db.list_slots() if s["category"] == "knit")
        link = "https://www.cos.com/de-de/x/product/slim-fine-merino-crew-neck-jumper-black-4100000901"
        self.post(ada, f"/slot/{knit}/import", urls=link)
        self.assertIn(b"Slim fine merino crew neck jumper", ada.get(f"/slot/{knit}").data)
        self.assertNotIn(b"Slim fine merino crew neck jumper", bob.get(f"/slot/{knit}").data)

        key = re.search(r'id="outfit-(\w+)"', ada.get("/outfits").data.decode()).group(1)
        self.assertEqual(self.post(ada, "/outfits/save", headers=HX, key=key).status_code, 200)
        self.assertIn(b"My outfits 1", ada.get("/my-outfits").data)
        self.assertNotIn(b"My outfits 1", bob.get("/my-outfits").data)
        self.assertIn(b"No outfits in your wardrobe yet", bob.get("/my-outfits").data)

    def test_the_database_refuses_to_guess_whose_data_is_meant(self):
        with self.assertRaises(RuntimeError):
            db.list_slots()                      # no request, no signed-in user: nothing is returned
        with self.assertRaises(RuntimeError):
            db.set_setting("mode", "cheapest")


class Guards(ProductionCase):
    def test_every_change_needs_the_pages_own_token(self):
        ada = self.member("ada@example.com")
        self.assertEqual(ada.post("/settings", data={"mode": "cheapest"}).status_code, 400)
        self.assertEqual(ada.post("/settings", data={"mode": "cheapest", "csrf_token": "made-up"}).status_code, 400)
        self.assertEqual(ada.post("/logout").status_code, 400)
        with_header = ada.post("/settings", data={"mode": "cheapest", "threshold": "70"},
                               headers={**HX, "X-CSRF-Token": self.token(ada)})
        self.assertEqual(with_header.status_code, 200)
        page = ada.get("/").data.decode()
        self.assertIn(f'"X-CSRF-Token": "{self.token(ada)}"', page.replace("&#34;", '"'))
        self.assertEqual(page.count('name="csrf_token"'), page.count("<form"), "every form carries the token")
        other_site = ada.post("/settings", data={"mode": "good", "csrf_token": self.token(ada)},
                              headers={"Origin": "https://evil.example"})
        self.assertEqual(other_site.status_code, 403)

    def test_no_browser_is_ever_opened_on_the_server(self):
        ada = self.member("ada@example.com")
        with db.as_user(self.user_id("ada@example.com")):
            knit = next(s["id"] for s in db.list_slots() if s["category"] == "knit")
        with mock.patch.object(Session, "__init__", side_effect=AssertionError("a browser was started")):
            response = self.post(ada, f"/slot/{knit}/import",
                                 urls="https://www.cos.com/de-de/men/knitwear/product/grobstrickpullover-wolle-1092837465")
        self.assertEqual(response.status_code, 302)
        page = ada.get(f"/slot/{knit}").data
        self.assertIn(b'<span lang="de">Grobstrickpullover wolle</span>', page, "named from the link, without its article number")
        self.assertIn(b'<h2 lang="en">Chunky-knit jumper wool</h2>', page, "and that name in English")

        from wardrobe.__main__ import main
        for command in (["refresh"], ["mock"], ["serve"]):
            with self.assertRaises(SystemExit) as stop:
                main(command)
            self.assertIn("production", str(stop.exception))

    def test_a_crash_shows_a_plain_page_not_a_stack_trace(self):
        ada = self.member("ada@example.com")
        with mock.patch("wardrobe.selection.build", side_effect=ValueError("secret internals")):
            response = ada.get("/outfits")
        self.assertEqual(response.status_code, 500)
        text = unescape(words(response.get_data(as_text=True)))
        self.assertIn("Something went wrong on our side It's not you. Try again in a minute. Go to your outfits", text)
        self.assertNotIn(b"secret internals", response.data)
        self.assertNotIn(b"Traceback", response.data)
        self.assertEqual(ada.get("/no-such-page").status_code, 404)

    def test_new_accounts_per_connection_are_limited(self):
        with mock.patch.object(settings, "SIGNUPS_PER_IP_PER_HOUR", 2):
            self.member("one@example.com")
            self.member("two@example.com")
            third = self.post(self.app.test_client(), "/signup", email="three@example.com", password=PASSWORD)
        self.assertEqual(third.status_code, 400)
        self.assertIsNone(db.get_user_by_email("three@example.com"))


class ErrorPages(ProductionCase):
    """An error page says what happened in Stilsmith's words, never in Werkzeug's sentences for developers, with the
    wordmark, the way home and the legal links."""

    LEGAL = [("/legal/impressum", "Impressum"), ("/legal/privacy", "Privacy policy"), ("/legal/terms", "Terms of use")]

    @staticmethod
    def links(html: str) -> list[tuple[str, str]]:
        return [(href, unescape(name)) for href, name in re.findall(r'<a [^>]*href="([^"]*)"[^>]*>([^<]*)</a>', html)]

    def test_a_page_that_is_not_there_says_so_in_stilsmiths_words(self):
        missing = self.app.test_client().get("/no-such-page")
        self.assertEqual(missing.status_code, 404)
        page = missing.get_data(as_text=True)
        text = unescape(words(page))
        self.assertIn("We can't find that page The link may be old, or the page may have moved.", text)
        self.assertIn("<title>We can&#39;t find that page · Stilsmith</title>", page)
        for werkzeug in ("requested URL", "on the server", "check your spelling"):
            self.assertNotIn(werkzeug, text)
        self.assertEqual(self.links(page), [("/", "Stilsmith"), ("/", "Go to the home page"), *self.LEGAL])
        self.assertRegex(page, r'<a class="brand" href="/">Stilsmith</a>', "the wordmark, as on every page")

        ada = self.member("ada@example.com")
        mine = ada.get("/no-such-page").get_data(as_text=True)
        self.assertEqual(self.links(mine), [("/outfits", "Stilsmith"), ("/outfits", "Go to your outfits"), *self.LEGAL])
        # An address that only takes a form, opened as a page, is one that isn't there for the customer.
        self.assertIn("We can't find that page", unescape(words(ada.get("/logout").get_data(as_text=True))))

    def test_a_form_that_did_not_go_through_says_so_in_stilsmiths_words(self):
        ada = self.member("ada@example.com")
        # Sent without the page's token (a page kept open too long): Stilsmith's own message is shown.
        stale = ada.post("/settings", data={"mode": "cheapest"})
        self.assertEqual(stale.status_code, 400)
        self.assertIn("That didn't go through This page was open for too long or was not sent from Stilsmith. "
                      "Reload it and try again. Go to your outfits", unescape(words(stale.get_data(as_text=True))))
        # A form from another website: Stilsmith's line in place of Werkzeug's "You don't have the permission to…".
        foreign = ada.post("/settings", data={"mode": "cheapest", "csrf_token": self.token(ada)},
                           headers={"Origin": "https://evil.example"})
        self.assertEqual(foreign.status_code, 403)
        text = unescape(words(foreign.get_data(as_text=True)))
        self.assertIn("That didn't go through Reload the page and try again.", text)
        self.assertNotIn("permission", text)
        # Stilsmith's own words given to abort() take the place of the line.
        gone = self.post(ada, "/outfits/save", key="no-such-outfit")
        self.assertEqual(gone.status_code, 409)
        self.assertIn("That changed in the meantime That outfit no longer exists — reload the page.",
                      unescape(words(gone.get_data(as_text=True))))

    def test_every_error_page_leads_a_customer_back_to_the_outfits(self):
        # Whatever went wrong, the way home for someone logged in is Stilsmith's home, the outfits: also when the request
        # is refused before anything else is looked at (a form sent from another website).
        ada = self.member("ada@example.com")
        with mock.patch("wardrobe.selection.build", side_effect=ValueError("a crash")):
            crash = ada.get("/outfits")
        answers = {
            400: ada.post("/settings", data={"mode": "cheapest"}),
            403: ada.post("/settings", data={"mode": "cheapest", "csrf_token": self.token(ada)},
                          headers={"Origin": "https://evil.example"}),
            404: ada.get("/no-such-page"),
            405: ada.get("/logout"),
            409: self.post(ada, "/outfits/save", key="no-such-outfit"),
            500: crash,
            501: self.post(ada, "/outfits/tryon", key="any"),
        }
        for code, response in answers.items():
            page = response.get_data(as_text=True)
            self.assertEqual(response.status_code, code)
            home = [("/outfits", "Stilsmith"), ("/outfits", "Go to your outfits"), *self.LEGAL]
            self.assertEqual(self.links(page), home, code)
        # Stilsmith's own words, not the code's: no file names.
        tryon = unescape(words(answers[501].get_data(as_text=True)))
        self.assertIn("Not available yet Trying outfits on yourself isn't built yet.", tryon)
        self.assertNotIn(".py", tryon)

    def test_a_config_file_with_a_typo_shows_stilsmiths_own_page_and_tells_only_the_log(self):
        # The file's name, its line and the TOML reader's words are for whoever runs Stilsmith: in production they go to
        # the log, and visitors and customers see the page for any fault on Stilsmith's side. (On your own machine the
        # page names the file and the line: test_app.py, EditingTheRules.)
        ada = self.member("ada@example.com")
        with tempfile.TemporaryDirectory() as folder:
            shutil.copytree(config.CONFIG_DIR, Path(folder) / "config")
            scoring = Path(folder) / "config" / "scoring.toml"
            typed = scoring.read_text(encoding="utf-8").replace("[weights]", "[weights", 1)     # a bracket left out
            scoring.write_text(typed, encoding="utf-8")
            with mock.patch.object(config, "CONFIG_DIR", Path(folder) / "config"), \
                    self.assertLogs(self.app.logger, "ERROR") as log:
                config._cache.clear()
                try:
                    with self.assertRaises(config.ConfigError) as typo:
                        config.load("scoring.toml")
                    response = ada.get("/outfits")
                finally:
                    config._cache.clear()
        page = response.get_data(as_text=True)
        self.assertEqual(response.status_code, 500)
        self.assertIn("Something went wrong on our side It's not you. Try again in a minute. Go to your outfits",
                      unescape(words(page)))
        detail = str(typo.exception)
        self.assertIn("config/scoring.toml has a syntax error", detail)
        for secret in (detail, detail.split(": ", 1)[1], "scoring.toml", "config/", "needs fixing"):
            self.assertNotIn(secret, unescape(page))
        self.assertIn(detail, "\n".join(log.output), "the operator finds the detail in the log")


class TheName(ProductionCase):
    """The product is called Stilsmith wherever someone meets it: every page's title and wordmark, the email, the
    command line. Its name before is on no page and in no message. The name is one setting (settings.SITE_NAME)."""

    OLD_NAME = "Capsule"
    TITLE = re.compile(r"<title>([^<]*)</title>")
    WORDMARK = re.compile(r'<a class="brand" href="[^"]*">([^<]*)</a>')

    def named(self, client, url: str, status: int = 200) -> None:
        answer = client.get(url)
        self.assertEqual(answer.status_code, status, url)
        page = answer.get_data(as_text=True)
        self.assertRegex(" ".join(self.TITLE.findall(page)), r"^(Stilsmith — .+|.+ · Stilsmith)$", url)
        self.assertEqual(self.WORDMARK.findall(page), ["Stilsmith"], url)
        self.assertNotIn(self.OLD_NAME, page, url)

    def test_the_name_is_one_setting(self):
        self.assertEqual(settings.SITE_NAME, "Stilsmith")

    def test_every_page_says_stilsmith_in_its_title_and_wordmark_and_never_its_old_name(self):
        visitor = self.app.test_client()
        for url in ("/", "/login", "/signup", "/forgot", "/legal/impressum", "/legal/privacy", "/legal/terms"):
            self.named(visitor, url)
        self.named(visitor, "/no-such-page", 404)
        ada = self.member("ada@example.com")
        db.add_owner("ada@example.com")                 # so that the owner's page is among them
        outfits = ada.get("/outfits").get_data(as_text=True)
        buy = html.unescape(re.search(r'href="(/outfits/buy\?at=[^"]+)"', outfits).group(1))
        for url in ("/outfits", "/my-outfits", buy, "/", "/slots", "/slot/white-tee", "/list", "/profile",
                    "/account", "/stores", "/legal/privacy"):
            self.named(ada, url)
        self.named(ada, "/no-such-page", 404)
        self.post(visitor, "/forgot", email="ada@example.com")
        self.named(visitor, re.search(r"/reset/[\w-]+", mail.OUTBOX[-1]["body"]).group(0))
        # The words a customer reads on the pages come from the setting too, here on sign-up and Account (and in the
        # photo's consent box on Profile, which shows only while pictures are on: test_looks.py).
        self.assertIn("How Stilsmith uses your data", words(visitor.get("/signup").get_data(as_text=True)))
        self.assertIn("Everything Stilsmith keeps about you", words(ada.get("/account").get_data(as_text=True)))

    def test_the_password_email_is_from_stilsmith_and_says_so(self):
        self.member("ada@example.com")
        sent = []

        class MailServer:          # stands in for the mail server: keeps the message instead of sending it
            def __init__(self, *args, **kwargs): pass
            def __enter__(self): return self
            def __exit__(self, *exc): return False
            def starttls(self, **kwargs): pass
            def send_message(self, message): sent.append(message)

        with mock.patch.object(settings, "SMTP_URL", "smtp://mail.example:587"), \
                mock.patch("smtplib.SMTP", MailServer):
            self.post(self.app.test_client(), "/forgot", email="ada@example.com")
        self.assertEqual(mail.OUTBOX[-1]["subject"], "Reset your Stilsmith password")
        self.assertTrue(mail.OUTBOX[-1]["body"].startswith("Someone asked to reset the Stilsmith password"))
        self.assertEqual([m["Subject"] for m in sent], ["Reset your Stilsmith password"])
        self.assertEqual(sent[0]["From"], settings.MAIL_FROM)
        # Unless MAIL_FROM says otherwise, the sender is named after the product too.
        with mock.patch.dict(os.environ):
            os.environ.pop("MAIL_FROM", None)
            self.assertEqual(runpy.run_path(settings.__file__)["MAIL_FROM"], "Stilsmith <no-reply@localhost>")

    def test_a_copy_of_your_data_is_named_after_stilsmith(self):
        ada = self.member("ada@example.com")
        copy = ada.get("/account/export")
        self.assertEqual(copy.headers["Content-Disposition"], "attachment; filename=stilsmith-my-data.json")

    def test_the_command_line_says_stilsmith(self):
        from wardrobe.__main__ import main
        printed = io.StringIO()
        with self.assertRaises(SystemExit), redirect_stdout(printed):
            main(["--help"])
        said = " ".join(printed.getvalue().split())
        self.assertIn("Stilsmith, a capsule wardrobe builder", said)
        self.assertIn("the accounts that run Stilsmith", said)
        self.assertIn("the stores whose product feeds Stilsmith may use", said)
        self.assertNotIn(self.OLD_NAME, said)


class StilsmithsOwnFiles(ProductionCase):
    """The stylesheet, the scripts and the fonts are kept by browsers for a year without asking again, so moving between
    pages fetches only the page: on a slow phone connection, a round trip less before anything shows. Each address names
    one version of its file, and none of Stilsmith's own files carries the login cookie (a shared cache such as
    Cloudflare's keeps no file that sets one)."""

    YEAR = "public, max-age=31536000, immutable"
    FONTS = ["/static/fonts/archivo-latin-wdth-normal.woff2"]

    @staticmethod
    def versioned(html: str) -> dict[str, str]:
        """The page's addresses that carry ?v=, by file name: {"app.css": "/static/app.css?v=…", …}."""
        return {path.rsplit("/", 1)[1]: f"{path}?v={v}" for path, v in re.findall(r'"(/static/[^"?]+)\?v=([^"]+)"', html)}

    def test_the_stylesheet_scripts_and_fonts_are_kept_for_a_year_without_a_cookie(self):
        ada = self.member("ada@example.com")
        files = self.versioned(ada.get("/outfits").get_data(as_text=True))
        self.assertEqual(sorted(files), ["app.css", "app.js", "htmx.min.js"])
        self.assertEqual(len({url.split("?v=")[1] for url in files.values()}), 1, "one version for the three")
        for who, client in (("a visitor", self.app.test_client()), ("a customer", ada)):
            for url in [*files.values(), *self.FONTS]:
                for ask in (client.get, client.head):
                    response = ask(url)
                    said = f"{ask.__name__.upper()} {url} for {who}"
                    self.assertEqual(response.status_code, 200, said)
                    self.assertEqual(response.headers.get("Cache-Control"), self.YEAR, said)
                    self.assertNotIn("Set-Cookie", response.headers, said)
                    self.assertNotIn("cookie", response.headers.get("Vary", "").lower(), said)
                    response.close()
        # Asked again with what the browser already has (a proxy might): not changed, and still kept for a year.
        first = ada.get(files["app.css"])
        again = ada.get(files["app.css"], headers={"If-None-Match": first.headers["ETag"]})
        first.close()
        again.close()
        self.assertEqual((again.status_code, again.headers.get("Cache-Control")), (304, self.YEAR))
        # Every page still renews the login cookie, so a customer's login is counted from the last visit.
        self.assertIn("session=", ada.get("/outfits").headers.get("Set-Cookie", ""))

    def test_the_icon_browsers_ask_for_by_themselves_carries_no_cookie(self):
        # /favicon.ico is one of Stilsmith's own files, the same for everyone: no account is looked up for it, and it
        # neither sets the login cookie nor says "Vary: Cookie" (a shared cache keeps neither).
        ada = self.member("ada@example.com")
        with mock.patch("wardrobe.db.get_user", side_effect=AssertionError("an account was looked up")):
            for who, client in (("a visitor", self.app.test_client()), ("a customer", ada)):
                for ask in (client.get, client.head):
                    response = ask("/favicon.ico")
                    said = f"{ask.__name__.upper()} /favicon.ico for {who}"
                    self.assertEqual((response.status_code, response.mimetype), (200, "image/x-icon"), said)
                    self.assertNotIn("Set-Cookie", response.headers, said)
                    self.assertNotIn("cookie", response.headers.get("Vary", "").lower(), said)
                    response.close()

    def test_the_version_is_worked_out_once_per_start(self):
        # Looking at every file under static/ takes about half a millisecond, and one click on a price level renders
        # eight templates. In production the files don't change while Stilsmith runs (an update restarts it), so their
        # version is worked out once, at the start: no page looks at the files again. The next start sees an edit.
        # (On your own machine an edit shows at once: test_app.py.)
        from wardrobe.app import _asset_version
        with tempfile.TemporaryDirectory() as folder, mock.patch("wardrobe.app.ROOT", Path(folder)):
            css = Path(folder) / "wardrobe/static/app.css"
            css.parent.mkdir(parents=True)
            css.write_text("body {}")
            self.app = create_app()
            ada, visitor = self.member("ada@example.com"), self.app.test_client()
            started = self.versioned(ada.get("/outfits").get_data(as_text=True))["app.css"]
            css.write_text("body { color: red }")               # an edit while it runs
            with mock.patch("wardrobe.app._asset_version", side_effect=AssertionError("the files were looked at")):
                pages = [ada.get("/outfits"), ada.get("/list"), ada.get("/profile"), visitor.get("/"),
                         visitor.get("/no-such-page")]
                click = self.post(ada, "/settings", headers=HX, mode="cheap")
                stylesheet = ada.get(started)
            self.assertEqual([p.status_code for p in pages], [200, 200, 200, 200, 404])
            self.assertEqual(click.status_code, 200, "a price-level click")
            for response in pages:
                self.assertEqual(self.versioned(response.get_data(as_text=True))["app.css"], started)
            self.assertEqual(stylesheet.headers.get("Cache-Control"), self.YEAR, "the address the pages name")
            stylesheet.close()
            self.app = create_app()                             # the next start
            restarted = self.versioned(self.app.test_client().get("/").get_data(as_text=True))["app.css"]
            self.assertNotEqual(restarted, started)
            self.assertEqual(restarted, f"/static/app.css?v={_asset_version()}")

    def test_an_address_is_never_kept_with_a_file_it_did_not_name(self):
        from wardrobe.app import _asset_version
        visitor = self.app.test_client()
        # A page made before an update asks for the version it knew: it gets the file, checked again next time.
        old = visitor.get("/static/app.css?v=from-before-an-update")
        self.assertEqual((old.status_code, old.headers.get("Cache-Control")), (200, "no-cache"))
        old.close()
        # The manifest and the icons keep their addresses for good (phones remember them), so they are kept for a day.
        for url in ("/static/app.webmanifest", "/static/icon.svg", "/static/apple-touch-icon.png", "/static/icon-192.png",
                    "/favicon.ico"):
            response = visitor.get(url)
            self.assertEqual(response.headers.get("Cache-Control"), "public, max-age=86400", url)
            response.close()
        # The version changes with any file under static/: a new htmx in static/vendor/, even saved within the same
        # instant, and an older copy of the stylesheet put back.
        with tempfile.TemporaryDirectory() as folder, mock.patch("wardrobe.app.ROOT", Path(folder)):
            css, htmx = Path(folder) / "wardrobe/static/app.css", Path(folder) / "wardrobe/static/vendor/htmx.min.js"
            htmx.parent.mkdir(parents=True)
            css.write_text("body {}")
            htmx.write_text("// htmx 2.0.0")
            same_instant = (2_000_000_000 * 10**9,) * 2
            for file in (css, htmx):
                os.utime(file, ns=same_instant)
            seen = [_asset_version()]
            htmx.write_text("// htmx 2.0.10")
            os.utime(htmx, ns=same_instant)
            seen.append(_asset_version())
            os.utime(css, ns=(1_000_000_000 * 10**9,) * 2)
            seen.append(_asset_version())
        self.assertEqual(len(set(seen)), 3, f"the version did not change with the files: {seen}")

    def test_the_website_loads_no_htmx(self):
        # htmx runs the buttons of a customer's pages. The website's own pages have none, so a visitor reading them never
        # downloads it. (A visitor's home page is the example wardrobe's outfits, whose pieces open with htmx, as on
        # /outfits: test_guests.py.)
        def scripts(client, url) -> list[tuple[str, bool]]:
            """The scripts a page loads, each with whether its address carries ?v=."""
            found = re.findall(r'<script[^>]* src="([^"]+)"', client.get(url).get_data(as_text=True))
            return [(src.split("?")[0], "?v=" in src) for src in found]

        visitor = self.app.test_client()
        for url in ("/about", "/signup", "/login", "/forgot", "/legal/privacy"):
            self.assertEqual(scripts(visitor, url), [("/static/app.js", True)], url)
        with mock.patch.object(guests, "door_open", return_value=False):     # "/" is the website's page again
            self.assertEqual(scripts(visitor, "/"), [("/static/app.js", True)])
        ada = self.member("ada@example.com")
        for url in ("/outfits", "/", "/list", "/slots", "/profile", "/account"):
            self.assertEqual(scripts(ada, url), [("/static/vendor/htmx.min.js", True), ("/static/app.js", True)], url)

    def test_pictures_and_your_photo_keep_their_own_rules(self):
        # Not Stilsmith's own files: an outfit's picture is kept by the customer's own browser only (private), and the
        # customer's photo is never kept at all.
        ada = self.member("ada@example.com")
        with tempfile.TemporaryDirectory() as folder:
            jpeg = Path(folder) / "picture.jpg"
            jpeg.write_bytes(b"\xff\xd8\xff\xe0 a picture")
            with mock.patch("wardrobe.looks.image", return_value=jpeg):
                picture = ada.get("/looks/picture.jpg")
            with mock.patch("wardrobe.person.photo", return_value=jpeg):
                photo = ada.get("/profile/photo")
            picture.close()
            photo.close()
        self.assertEqual((picture.status_code, picture.headers["Cache-Control"]),
                         (200, "private, max-age=31536000, immutable"))
        self.assertEqual((photo.status_code, photo.headers["Cache-Control"]), (200, "no-store"))


CODE = "by-invitation-2026"


class ByInvitation(ProductionCase):
    """INVITE_CODE is set: the website is open to all, creating an account needs the code."""

    def setUp(self):
        super().setUp()
        invited = mock.patch.object(settings, "INVITE_CODE", CODE)
        invited.start()
        self.addCleanup(invited.stop)

    def join(self, email, **more):
        return self.post(self.app.test_client(), "/signup", email=email, password=PASSWORD, **more)

    def test_the_pages_say_so(self):
        visitor = self.app.test_client()
        self.assertIn(b"by invitation", visitor.get("/about").data)     # the website's words (a visitor's "/" is outfits)
        signup = visitor.get("/signup").get_data(as_text=True)
        self.assertIn('name="code"', signup)
        # One paragraph: two lines one under the other, with no space between them, read as one broken paragraph.
        self.assertIn('<p class="muted">Stilsmith is open by invitation for now. You need the code you were given. '
                      'Free. No card. Delete your account and everything in it at any time.</p>', signup)

    def test_no_account_without_the_code(self):
        for attempt in ({}, {"code": ""}, {"code": "by-invitation-2025"}, {"code": CODE.upper()}):
            refused = self.join("eve@example.com", **attempt)
            self.assertEqual(refused.status_code, 400, attempt)
            self.assertIn(b"invitation code is not right", refused.data)
        self.assertIsNone(db.get_user_by_email("eve@example.com"))

    def test_the_code_lets_you_in(self):
        self.assertEqual(self.join("ada@example.com", code=f" {CODE} ").status_code, 302)      # pasted with spaces around it
        self.assertIsNotNone(db.get_user_by_email("ada@example.com"))

    def test_an_invitation_link_fills_the_code_in(self):
        page = self.app.test_client().get(f"/signup?code={CODE}")
        self.assertIn(f'value="{CODE}"'.encode(), page.data)

    def test_the_code_cannot_be_tried_at_speed(self):
        with mock.patch.object(settings, "SIGNUPS_PER_IP_PER_HOUR", 3):
            for guess in range(3):
                self.assertEqual(self.join("eve@example.com", code=f"guess-number-{guess}").status_code, 400)
            late = self.join("eve@example.com", code=CODE)
        self.assertEqual(late.status_code, 400, "the right code, after too many wrong ones from the same connection")
        self.assertIn(b"Too many", late.data)
        self.assertIsNone(db.get_user_by_email("eve@example.com"))

    def test_what_is_not_counted_says_nothing_about_the_code(self):
        # A form that is refused before it is counted (here: a password too short) must be refused
        # the same way with the right code and with a wrong one.
        wrong = self.post(self.app.test_client(), "/signup", email="eve@example.com", password="short", code="a-wrong-guess")
        right = self.post(self.app.test_client(), "/signup", email="eve@example.com", password="short", code=CODE)
        self.assertEqual((wrong.status_code, right.status_code), (400, 400))
        for answer in (wrong, right):
            self.assertNotIn(b"invitation code is not right", answer.data)

    def test_those_who_have_an_account_log_in_as_before(self):
        with mock.patch.object(settings, "INVITE_CODE", ""):
            self.member("ada@example.com")
        back = self.post(self.app.test_client(), "/login", email="ada@example.com", password=PASSWORD)
        self.assertEqual(back.status_code, 302)

    def test_a_code_too_short_to_keep_anybody_out_stops_the_start(self):
        with mock.patch.object(settings, "INVITE_CODE", "abc"), self.assertRaises(SystemExit) as stop:
            create_app()
        self.assertIn("INVITE_CODE", str(stop.exception))

    def test_without_a_code_anybody_may_join(self):
        with mock.patch.object(settings, "INVITE_CODE", ""):
            visitor = self.app.test_client()
            self.assertNotIn(b'name="code"', visitor.get("/signup").data)
            self.assertNotIn(b"by invitation", visitor.get("/").data)
            self.assertEqual(self.join("ada@example.com").status_code, 302)


class BehindCloudflare(ProductionCase):
    """TRUSTED_PROXY_HOPS=1: the app sits behind one proxy (Cloudflare's tunnel) that passes on who
    is asking and whether they came by https. Every request then arrives from the proxy's own address."""

    def setUp(self):
        super().setUp()
        proxied = mock.patch.object(settings, "TRUSTED_PROXY_HOPS", 1)
        proxied.start()
        self.addCleanup(proxied.stop)
        self.app = create_app()

    def join(self, email, came_from):
        """A sign-up as the proxy hands it over: its own note of the visitor's address comes last."""
        client = self.app.test_client()
        headers = {"X-Forwarded-For": came_from, "X-Forwarded-Proto": "https"}
        client.get("/login", headers=headers)
        with client.session_transaction() as session:
            token = session["csrf"]
        return client.post("/signup", data={"email": email, "password": PASSWORD, "csrf_token": token}, headers=headers)

    def test_limits_count_the_visitor_not_the_proxy(self):
        with mock.patch.object(settings, "SIGNUPS_PER_IP_PER_HOUR", 2):
            self.assertEqual(self.join("one@example.com", "203.0.113.7").status_code, 302)
            self.assertEqual(self.join("two@example.com", "203.0.113.7").status_code, 302)
            self.assertEqual(self.join("three@example.com", "203.0.113.7").status_code, 400, "the third from one visitor")
            self.assertEqual(self.join("four@example.com", "198.51.100.9").status_code, 302, "another visitor is not held up")

    def test_a_visitor_cannot_pose_as_somebody_else(self):
        # Whatever a visitor writes into the header themselves comes before the proxy's own entry.
        with mock.patch.object(settings, "SIGNUPS_PER_IP_PER_HOUR", 2):
            self.assertEqual(self.join("one@example.com", "10.0.0.1, 203.0.113.7").status_code, 302)
            self.assertEqual(self.join("two@example.com", "10.0.0.2, 203.0.113.7").status_code, 302)
            self.assertEqual(self.join("three@example.com", "10.0.0.3, 203.0.113.7").status_code, 400)

    def test_https_at_the_proxy_counts_as_https(self):
        visitor = self.app.test_client()
        by_https = visitor.get("/login", headers={"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "https"})
        self.assertIn("max-age", by_https.headers.get("Strict-Transport-Security", ""))
        plain = visitor.get("/login", headers={"X-Forwarded-For": "203.0.113.7", "X-Forwarded-Proto": "http"})
        self.assertNotIn("Strict-Transport-Security", plain.headers)

    def test_without_a_proxy_the_header_is_not_believed(self):
        with mock.patch.object(settings, "TRUSTED_PROXY_HOPS", 0), mock.patch.object(settings, "SIGNUPS_PER_IP_PER_HOUR", 2):
            self.app = create_app()
            self.assertEqual(self.join("one@example.com", "203.0.113.7").status_code, 302)
            self.assertEqual(self.join("two@example.com", "198.51.100.9").status_code, 302)
            self.assertEqual(self.join("three@example.com", "192.0.2.44").status_code, 400, "all three came from one connection")


def product(store, sku, name, price, colour, hex_=None, **more):
    return {"id": f"{store}-{sku}", "slot_id": more.pop("slot_id", "grey-merino-jumper"), "store": store, "name": name,
            "slug": name.lower().replace(" ", "-"), "price": price, "colour": colour, "colour_hex": hex_,
            "composition_text": more.pop("fabric", ""), "fit": "regular", "sizes_all": ["S", "M", "L"],
            "sizes_in_stock": ["S", "M", "L"], "url": f"https://www.example.com/{sku}", "image_url": "",
            "source": more.pop("source", "collected"), **more}


class SharedStoreCatalogue(ProductionCase):
    """Real products for customers: published once, matched to each customer's own slots."""

    def publish(self, extra=(), slots=()):
        """What `python -m wardrobe publish <this service's folder>` does on the operator's machine. `slots`: more of
        the operator's pieces, whose garment type the products collected for them (`extra`) are published with."""
        settings.PRODUCTION = False
        try:
            db.ensure_local_user()
            db.replace_slots([
                {"id": "grey-merino-jumper", "name": "Grey merino jumper", "category": "knit", "colour": "grey"},
                {"id": "white-tee", "name": "White tee", "category": "tee", "colour": "white"}, *slots])
            catalog.save({"source": "collected", "collected_at": "2026-11-11T17:00:00+01:00", "stores": {}, "candidates": [
                product("weekday", "1", "Pullover aus Merinowolle", 49.95, "Grau", fabric="100% Merinowolle"),
                product("cos", "2", "Merino jumper", 89.0, "GREY", "#8d8e91"),
                product("weekday", "3", "Pullover", 29.95, "Marineblau"),
                product("weekday", "4", "Basic T-Shirt", 12.95, "Weiß", slot_id="white-tee", fabric="100% Baumwolle"),
                product("cos", "5", "My own find", 10.0, "Grau", source="manual"),
                *extra]})
            return shared.publish(paths.DATA_DIR)
        finally:
            settings.PRODUCTION = True
            catalog._cache = None

    def knit(self, email, slot="grey-merino-jumper"):
        with db.as_user(self.user_id(email)):
            return [c.id for c in selection.build().get(slot).cands]

    def test_new_customers_start_on_real_products(self):
        self.assertEqual(self.publish(), (4, 0), "your own additions are not published; nothing else was there")
        ada = self.member("ada@example.com")
        with db.as_user(self.user_id("ada@example.com")):
            having.the_whole_plan()         # the Wardrobe page shows the pieces of her wardrobe: here, all of the plan
            # (She starts on Best for budget, where her 300 € buy COS's jumper; on Cheapest it is Weekday's.)
            db.set_setting("mode", "cheapest")
        page = ada.get("/").data
        self.assertNotIn(b"Demo data", page)
        self.assertIn(b"Jumper, merino wool", page, "the real product, by its name in English (english.py)")
        self.assertEqual(sorted(self.knit("ada@example.com")), ["cos-2", "weekday-1"], "grey ones only, from both stores")
        self.assertEqual(self.knit("ada@example.com", "white-tee"), ["weekday-4"])
        with db.as_user(self.user_id("ada@example.com")):
            w = selection.build()
            self.assertEqual(w.source, "collected")
            self.assertGreater(w.n_unfilled, 0, "slots nobody collected stay empty rather than invented")
        self.assertNotIn(b"python -m wardrobe", ada.get("/").data, "customers are not told to run commands")

    def test_products_follow_the_garment_and_colour_not_the_slots_name(self):
        self.publish()
        ada = self.member("ada@example.com")
        self.post(ada, "/slots/add", name="A second grey knit", category="knit", colour="grey", qty="1")
        self.assertEqual(sorted(self.knit("ada@example.com", "a-second-grey-knit")), ["cos-2", "weekday-1"])
        self.post(ada, "/slots/grey-merino-jumper/save", name="Navy jumper", category="knit", colour="navy", qty="1")
        self.assertEqual(self.knit("ada@example.com"), ["weekday-3"], "recolouring a slot changes what fits it")

    def test_customers_on_demo_data_move_to_real_data_when_it_is_published(self):
        ada = self.member("ada@example.com")
        self.assertIn(b"Demo data", ada.get("/").data)
        self.publish()
        self.assertNotIn(b"Demo data", ada.get("/").data)
        self.assertEqual(sorted(self.knit("ada@example.com")), ["cos-2", "weekday-1"])

    def test_a_newer_catalogue_keeps_what_the_customer_added_and_typed(self):
        self.publish()
        ada = self.member("ada@example.com")
        self.post(ada, "/slot/grey-merino-jumper/details", candidate="cos-2", composition="100% Merinowolle")
        self.post(ada, "/slot/grey-merino-jumper/import", urls="https://www.cos.com/de-de/x/product/another-jumper-grey-1234567890")
        self.publish(extra=[product("weekday", "9", "Wollpullover", 59.99, "Grau")])
        ada.get("/")
        self.assertEqual(sorted(self.knit("ada@example.com")), ["cos-1234567890", "cos-2", "weekday-1", "weekday-9"])
        with db.as_user(self.user_id("ada@example.com")):
            cos = next(c for c in selection.build().get("grey-merino-jumper").cands if c.id == "cos-2")
            self.assertEqual(cos.score.fabric_source, "listed", "the fabric she typed in is still there")

    # ── A piece the list has nothing for: said plainly, with the colours Stilsmith has one tap away ──

    def black_and_white(self, email="ada@example.com", extra=(), **answers):
        """A customer who likes black and white. The list has jumpers in grey and navy and tees in white and
        navy only, so the black jumper, the black and grey tees and every other garment have nothing."""
        self.publish(extra=[product("weekday", "7", "T-Shirt aus Baumwolle", 15.0, "Navy", slot_id="white-tee"), *extra])
        client = self.member(email)
        form = {"top_size": "M", "waist": "32", "length": "32", "shoe": "43", "height_cm": "180", "weight_kg": "75",
                "budget": "1500", "liked": "black, white", "refused": "", "use": "both", "shoes": "on",
                "outerwear": "on", "owned": "", **answers}
        self.assertEqual(self.post(client, "/profile", **form).headers["Location"], "/outfits")
        with db.as_user(self.user_id(email)):
            having.the_whole_plan()         # the Wardrobe page shows the pieces of his wardrobe: here, all of the plan
        return client

    @staticmethod
    def offered(page: str, slot_id: str) -> list[str]:
        """The colours the 'Use …' buttons of one piece offer, in the order shown."""
        return re.findall(rf'<form method="post" action="/slot/{slot_id}/colour[^"]*" hx-post="[^"]*">'
                          r'<input type="hidden" name="csrf_token" value="[^"]*">\s*'
                          r'<input type="hidden" name="colour" value="([^"]*)">', page)

    @staticmethod
    def card(page: str, slot_id: str) -> str:
        """One piece's card on the Wardrobe page."""
        return re.search(rf'<article [^>]*id="card-{slot_id}">.*?</article>', page, re.S).group(0)

    def test_a_piece_with_nothing_to_buy_says_so_and_offers_the_colours_stilsmith_has(self):
        ada = self.black_and_white()
        page = html.unescape(ada.get("/").data.decode())
        self.assertNotIn("Nothing found", page)
        self.assertNotIn("unfilled", page)
        card = re.search(r'<article [^>]*id="card-black-merino-jumper">.*?</article>', page, re.S).group(0)
        self.assertIn("Not in Stilsmith's product list in black yet", card)
        # The card's link is named by all it holds, the price and the note too: no aria-label stands in for them
        # (one hid the price from a screen reader). Where it leads is said to a screen reader only, at its end.
        self.assertNotIn("aria-label", re.search(r'<a class="slot-main"[^>]*>', card).group(0))
        self.assertIn('<span class="sr">. See all options</span>', card)
        self.assertIn('<span class="note" id="note-black-merino-jumper">Not in Stilsmith\'s product list in black yet</span>', card)
        self.assertIn("Use navy<span class=\"sr\"> for Black merino jumper</span>", card)
        self.assertEqual(self.offered(page, "black-merino-jumper"), ["navy"],
                         "grey is on offer too, but the grey jumper already has those products")
        self.assertEqual(self.offered(page, "black-tee"), ["navy"], "white: those are the white tee's")
        self.assertIn("Stilsmith has no coats yet, so this piece is left out of your outfits and your total.", page)
        self.assertNotIn("/colour", re.search(r'<article [^>]*id="card-charcoal-wool-coat">.*?</article>', page, re.S).group(0))

        # Every colour offered exists: a piece of that garment in that colour gets products.
        with db.as_user(self.user_id("ada@example.com")):
            w = selection.build()
            collector = config.load("stores.toml")["collector"]
            for view in w.slots:
                for colour in view.offers:
                    found = shared.candidates_for(shared.load(), {**view.slot, "colour": colour.key}, collector)
                    self.assertTrue(found, f"{view.slot['name']}: {colour.key} is offered but fills nothing")
            missing = w.n_missing
        self.assertIn(f"{missing} pieces not in the product list yet", page)

    def test_one_tap_fills_the_piece_renames_it_and_updates_the_bar(self):
        ada = self.black_and_white()
        with db.as_user(self.user_id("ada@example.com")):
            missing = selection.build().n_missing
        forged = ada.post("/slot/black-merino-jumper/colour", data={"colour": "navy"}, headers=HX)   # no page token
        self.assertEqual(forged.status_code, 400)
        answer = self.post(ada, "/slot/black-merino-jumper/colour", headers=HX, colour="navy")
        self.assertEqual(answer.status_code, 200)
        fragment = html.unescape(answer.data.decode())
        card = re.search(r'<article [^>]*id="card-black-merino-jumper">.*?</article>', fragment, re.S).group(0)
        self.assertIn("Navy merino jumper", card)
        self.assertIn('<span lang="en">Jumper</span>', card, "the navy jumper on the list (Pullover) fills it")
        self.assertIn(eur(29.95), card)
        self.assertIn("autofocus", card, "the button pressed is gone: focus goes to the piece")
        self.assertNotIn("/colour", card)
        self.assertIn('id="summary"', fragment)                 # the bar comes along, out of band
        self.assertIn(f"{missing - 1} pieces not in the product list yet", fragment)
        with db.as_user(self.user_id("ada@example.com")):
            slot = db.get_slot("black-merino-jumper")
            self.assertEqual((slot["colour"], slot["name"], slot["locked"]), ("navy", "Navy merino jumper", False))
            self.assertEqual(selection.build().get("black-merino-jumper").chosen.id, "weekday-3")
            self.assertFalse(db.get_setting("plan_edited"), "a colour taken on the Wardrobe is no edit of the plan")
        # ... so new answers on the Profile page still rebuild the plan.
        rebuilt = self.post(ada, "/profile", top_size="M", waist="32", length="32", shoe="43", height_cm="180",
                            weight_kg="75", budget="1500", liked="navy, grey", refused="", use="both", shoes="on",
                            outerwear="on", owned="")
        self.assertEqual(rebuilt.headers["Location"], "/outfits")

    def test_an_older_account_whose_plan_cannot_be_told_apart_is_never_rebuilt_without_asking(self):
        # Accounts from before the "plan_edited" setting have "slots_customised" instead, set by any lock, choice or
        # edit made by hand. The start that brings the database to version 11 (db.py) decides it for them once: where
        # it cannot tell a lock from an edit, the plan counts as edited. A tap on the Wardrobe ("Use navy") is still
        # no edit; new answers leave the plan as it is and say so; "Start over from my profile" rebuilds it.
        ada = self.black_and_white()
        with db.as_user(self.user_id("ada@example.com")):
            with db.connect() as con:
                con.execute("DELETE FROM settings WHERE user_id = ? AND key = 'plan_edited'", (db.uid(),))
                con.execute("PRAGMA user_version = 10")
            db.set_setting("slots_customised", True)
            # None of the plan is in his wardrobe (a piece that is stays through a rebuild: test_yes.py).
            db.set_setting("kept_pieces", [])
        db.init()                                           # the next start: version 11
        with db.as_user(self.user_id("ada@example.com")):
            self.assertIs(db.get_setting("plan_edited"), True, "it cannot tell a lock from an edit")
        self.assertEqual(self.post(ada, "/slot/black-merino-jumper/colour", headers=HX, colour="navy").status_code, 200)
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(db.get_slot("black-merino-jumper")["colour"], "navy")
            before = db.list_slots()
        answers = dict(top_size="M", waist="32", length="32", shoe="43", height_cm="180", weight_kg="75",
                       budget="1500", liked="navy, grey", refused="", use="both", shoes="on", outerwear="on", owned="")
        stays = self.post(ada, "/profile", **answers)
        self.assertTrue(stays.headers["Location"].endswith("/profile"), "new answers leave it as it is")
        self.assertIn("Your plan stays as you edited it", ada.get("/profile").get_data(as_text=True))
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(db.list_slots(), before)
        self.post(ada, "/slots/repropose")                  # Start over from my profile
        with db.as_user(self.user_id("ada@example.com")):
            self.assertIs(db.get_setting("plan_edited"), False)
            self.assertIn("navy", {s["colour"] for s in db.list_slots()})
            self.assertNotIn("black", {s["colour"] for s in db.list_slots() if s["category"] != "jeans"},
                             "the plan follows the new colours (black jeans are a classic, liked or not)")

    # Jeans for a jeans piece in the operator's plan: denim's blues all match one another (collect/matching.py).
    DENIM = [product("weekday", "j1", "Jeans Straight Fit", 39.95, "Blau", slot_id="denim", sizes_all=[], sizes_in_stock=[]),
             product("cos", "j2", "Regular jeans", 85.0, "Dark Blue", slot_id="denim", sizes_all=[], sizes_in_stock=[]),
             product("weekday", "j3", "Space jeans", 60.0, "Blue Rinse - Dunkelblau", slot_id="denim", sizes_all=[],
                     sizes_in_stock=[]),
             product("weekday", "j4", "Jeans Slim Fit", 35.95, "Indigoblau", slot_id="denim", sizes_all=[], sizes_in_stock=[])]
    DENIM_SLOT = {"id": "denim", "name": "Jeans", "category": "jeans", "colour": "indigo"}
    # The profile form's answers, but for the colours.
    ANSWERS = {"top_size": "M", "waist": "32", "length": "32", "shoe": "43", "height_cm": "180", "weight_kg": "75",
               "budget": "1500", "use": "both", "shoes": "on", "outerwear": "on", "owned": ""}

    def test_a_refused_colour_never_comes_back_through_denim(self):
        """With navy refused, "Dunkelblau" and "Dark Blue" jeans (navy, in Stilsmith's colour table) are never options:
        not for the jeans the plan has, nor through a "Use …" offer on jeans the list has nothing for. A piece he keeps
        or adds in navy himself is another matter: it keeps its navy options."""
        self.publish(extra=self.DENIM, slots=[self.DENIM_SLOT])
        form = {**self.ANSWERS, "budget": "1000"}         # plans with one pair of jeans (1,500 € buys black ones too)

        def jeans(email) -> dict:
            """Each jeans piece of the plan: its options' ids, and the products each colour offered for it reaches."""
            with db.as_user(self.user_id(email)):
                out = {}
                for view in selection.build().slots:
                    if view.slot["category"] == "jeans":
                        refused = shared.refused_colours()
                        reached = {c.key: sorted(p["colour"] for p in shared.colours_on_offer("jeans", refused)[c.key])
                                   for c in view.offers}
                        out[view.slot["id"]] = ({c.id for c in view.cands}, reached)
                return out

        bob = self.member("bob@example.com")              # the example's colours: navy is liked
        self.assertEqual(self.post(bob, "/profile", **form, liked="navy, grey", refused="").status_code, 302)
        self.assertEqual(jeans("bob@example.com"), {"indigo-jeans": ({"weekday-j1", "cos-j2", "weekday-j3", "weekday-j4"}, {})},
                         "all four are denim blue")

        ada = self.member("ada@example.com")              # navy refused: the plan still has indigo jeans
        self.assertEqual(self.post(ada, "/profile", **form, liked="grey, white", refused="navy").status_code, 302)
        self.assertEqual(jeans("ada@example.com"), {"indigo-jeans": ({"weekday-j1", "weekday-j4"}, {})})

        cyd = self.member("cyd@example.com")              # black jeans, which the list has none of: "Use indigo"
        self.assertEqual(self.post(cyd, "/profile", **form, liked="black, white", refused="navy").status_code, 302)
        self.assertEqual(jeans("cyd@example.com"), {"black-jeans": (set(), {"indigo": ["Blau", "Indigoblau"]})})
        self.post(cyd, "/slot/black-jeans/colour", headers=HX, colour="indigo")
        self.assertEqual(jeans("cyd@example.com"), {"black-jeans": ({"weekday-j1", "weekday-j4"}, {})})
        page = html.unescape(cyd.get("/slot/black-jeans").data.decode())
        self.assertIn("Jeans Straight Fit", page)
        self.assertNotIn("Dunkelblau", page)
        self.assertNotIn("Dark Blue", page)

        # A navy piece added by hand with navy refused is his own choice: it has the navy jumper the list has.
        added = self.post(ada, "/slots/add", name="", category="knit", colour="navy", qty="1")
        self.assertEqual(self.knit("ada@example.com", added.headers["Location"].split("#slot-")[1]), ["weekday-3"])

        # Navy refused later, on a plan edited by hand: the plan stays, its jeans lose their navy options all the same.
        self.assertEqual(self.knit("bob@example.com", "navy-merino-jumper"), ["weekday-3"], "the Marineblau jumper")
        self.post(bob, "/slots/add", name="", category="overshirt", colour="rust", qty="1")
        stays = self.post(bob, "/profile", **form, liked="grey, white", refused="navy")
        self.assertTrue(stays.headers["Location"].endswith("/profile"), "the edited plan is not rebuilt")
        self.assertEqual(jeans("bob@example.com"), {"indigo-jeans": ({"weekday-j1", "weekday-j4"}, {})})
        # But the navy pieces he kept are navy by his own choice: they keep their navy options.
        self.assertEqual(self.knit("bob@example.com", "navy-merino-jumper"), ["weekday-3"])
        jumper = html.unescape(bob.get("/slot/navy-merino-jumper").get_data(as_text=True))
        self.assertIn("Pullover", jumper)
        self.assertNotIn("Not in Stilsmith's product list in navy yet", jumper)

    def test_a_product_chosen_by_hand_stays_when_its_colour_is_refused_later(self):
        """"Dark Blue" jeans (navy, in Stilsmith's colour table) that he chose himself stay his choice when he refuses
        navy afterwards, also when every customer's products are rebuilt from the list. Unlocked, they go. Once he
        chooses other jeans in their place (on the piece's page, or by the pop-up's swap) they go at once: they were
        kept only for that choice, and are never left among the options of the piece made automatic again."""
        self.publish(extra=self.DENIM, slots=[self.DENIM_SLOT])
        locked = ("locked", "cos-j2", {"weekday-j1", "cos-j2", "weekday-j4"})

        def jeans(email) -> tuple:
            with db.as_user(self.user_id(email)):
                view = selection.build().get("indigo-jeans")
                return view.state, view.chosen.id, {c.id for c in view.cands}, view.note

        def chose_dark_blue_then_refused_navy(email):
            client = self.member(email)                   # the example's colours: navy is liked
            self.assertEqual(self.post(client, "/slot/indigo-jeans/pick", candidate="cos-j2").status_code, 302)
            rebuilt = self.post(client, "/profile", **self.ANSWERS, liked="grey, white", refused="navy")
            self.assertEqual(rebuilt.headers["Location"], "/outfits", "the plan is rebuilt from the new answers")
            message = html.unescape(client.get("/outfits").get_data(as_text=True))
            self.assertIn("Kept your 1 hand-picked piece.", message)
            self.assertNotIn("Not kept", message)
            self.assertEqual(jeans(email)[:3], locked)
            return client

        dan = chose_dark_blue_then_refused_navy("dan@example.com")
        # Every customer's products are rebuilt from the list (a newer list, or a new way of reading it): it stays.
        with db.as_user(self.user_id("dan@example.com")):
            db.set_setting("pool", "an older list")
        page = html.unescape(dan.get("/slot/indigo-jeans").get_data(as_text=True))
        self.assertEqual(jeans("dan@example.com")[:3], locked)
        self.assertNotIn("no longer in the catalogue", page)
        self.assertNotIn("no longer in the catalogue", jeans("dan@example.com")[3] or "")

        # Unlocked, the piece is automatic again, and the automatic pick is never in a colour he refused.
        self.post(dan, "/slot/indigo-jeans/lock")
        state, chosen, options, _ = jeans("dan@example.com")
        self.assertEqual((state, options), ("auto", {"weekday-j1", "weekday-j4"}))
        self.assertIn(chosen, options)

        # Other jeans chosen by hand in their place, on the piece's page or by the pop-up's swap: the "Dark Blue"
        # ones go at once, and are not among the options when the piece is unlocked either.
        for email, where in (("eve@example.com", {}), ("fay@example.com", {"outfit": "a~b"})):
            client = chose_dark_blue_then_refused_navy(email)
            self.assertEqual(self.post(client, "/slot/indigo-jeans/pick", candidate="weekday-j1", **where).status_code, 302)
            self.assertEqual(jeans(email)[:3], ("locked", "weekday-j1", {"weekday-j1", "weekday-j4"}), where)
            self.post(client, "/slot/indigo-jeans/lock")
            state, chosen, options, _ = jeans(email)
            self.assertEqual((state, options), ("auto", {"weekday-j1", "weekday-j4"}), where)
            self.assertIn(chosen, options)

        # An account that chose other jeans before this was so still has the "Dark Blue" ones among its options:
        # unlocking the piece takes them away.
        gus = chose_dark_blue_then_refused_navy("gus@example.com")
        with db.as_user(self.user_id("gus@example.com")):
            db.update_slot("indigo-jeans", pick="weekday-j1", locked=True, owned=False)     # what choosing did then
        self.assertEqual(jeans("gus@example.com")[:3], ("locked", "weekday-j1", {"weekday-j1", "cos-j2", "weekday-j4"}))
        self.post(gus, "/slot/indigo-jeans/lock")
        state, chosen, options, _ = jeans("gus@example.com")
        self.assertEqual((state, options), ("auto", {"weekday-j1", "weekday-j4"}))
        self.assertIn(chosen, options)

    def test_at_most_three_colours_and_the_liked_ones_first(self):
        tees = [product("weekday", f"t{n}", "T-Shirt", 15.0 + n, colour, slot_id="white-tee")
                for n, colour in enumerate(("Navy", "Navy", "Olivgrün", "Bordeaux", "Rostrot"))]
        ada = self.black_and_white(extra=tees, liked="black, white, rust")
        page = html.unescape(ada.get("/").data.decode())
        # Rust because he likes it (white is the white tee's), then the colours most tees on the list are named in.
        self.assertEqual(self.offered(page, "black-tee"), ["rust", "navy", "olive"])

    def test_a_refused_colour_is_never_offered_nor_taken(self):
        ada = self.black_and_white(refused="navy")
        page = html.unescape(ada.get("/").data.decode())
        self.assertNotIn('name="colour" value="navy"', page)
        self.assertNotIn("Use navy", page)
        # The list's other knitwear is grey, and white its other tees: the grey jumper's and the white tee's. The
        # pieces left out say so; "Stilsmith has none" would be untrue beside the grey jumper on the same page.
        self.assertIn("Stilsmith's knitwear in other colours you wear is already in your plan, so this piece is left out "
                      "of your outfits and your total.", self.card(page, "black-merino-jumper"))
        self.assertIn("Stilsmith's T-shirts in other colours you wear are already in your plan, so this piece is left out "
                      "of your outfits and your total.", self.card(page, "black-tee"))
        self.assertIn("Grey merino jumper", page)
        self.assertNotIn("Stilsmith has no knitwear", page)
        self.assertNotIn("Stilsmith has no T-shirts", page)
        with db.as_user(self.user_id("ada@example.com")):
            self.assertFalse([v.slot["name"] for v in selection.build().slots if "navy" in {c.key for c in v.offers}])
        refused = self.post(ada, "/slot/black-merino-jumper/colour", headers=HX, colour="navy")
        self.assertEqual(refused.status_code, 409)
        made_up = self.post(ada, "/slot/black-merino-jumper/colour", headers=HX, colour="tartan")
        self.assertEqual(made_up.status_code, 409)
        self.assertEqual(self.post(ada, "/slot/no-such-piece/colour", headers=HX, colour="navy").status_code, 404)
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(db.get_slot("black-merino-jumper")["colour"], "black")

    def test_the_pieces_own_page_offers_the_same_and_works_without_javascript(self):
        ada = self.black_and_white()
        page = html.unescape(ada.get("/slot/black-tee").data.decode())
        self.assertIn("Not in Stilsmith's product list in black yet.", page)
        self.assertIn('action="/slot/black-tee/colour?view=slot&sort=price"', page)    # answered with this page
        self.assertIn("Or add one you found yourself, by its link below.", page)
        head = re.search(r'<header class="slot-head">.*?</header>', page, re.S).group(0)
        self.assertRegex(head, r'(?s)Use navy.*<p class="add-own">Or add one you found yourself, by its link below\.</p>',
                         "the other way to fill the piece sits right under its colour buttons")
        for gone in ("Slots page", "Nothing found", "Edit the plan</a> to give it another colour"):
            self.assertNotIn(gone, page)
        coat = html.unescape(ada.get("/slot/charcoal-wool-coat").data.decode())
        self.assertIn("Stilsmith has no coats yet, so this piece is left out of your outfits and your total.", coat)
        coat_head = re.search(r'<header class="slot-head">.*?</header>', coat, re.S).group(0)
        self.assertIn('<p class="add-own">Add one you found yourself, by its link below.</p>', coat_head)
        self.assertNotIn("Or add", coat, "no 'Or' where no colour is offered")
        # Left out, it has one more way forward: the plan, where the piece can take another colour or go.
        self.assertIn('<p class="left-out">Stilsmith has no coats yet, so this piece is left out of your outfits and your '
                      'total. <a href="/slots#slot-charcoal-wool-coat">Edit the plan</a></p>', coat_head)
        self.assertIn('<li id="slot-charcoal-wool-coat">', ada.get("/slots").get_data(as_text=True), "where it leads")
        self.assertNotIn('href="/slots#slot-black-tee"', page, "a piece with a colour on offer is not left out")

        swapped = self.post(ada, "/slot/black-tee/colour?view=slot&sort=price", headers=HX, colour="navy")
        body = html.unescape(swapped.data.decode())
        self.assertTrue(body.startswith("<title>Navy tee · Stilsmith</title>"), "the tab is named after the piece")
        self.assertIn('<h1 tabindex="-1" autofocus>Navy tee</h1>', body)
        self.assertIn("T-Shirt aus Baumwolle", body)
        grey_tee = html.unescape(ada.get("/").data.decode())
        self.assertEqual(self.offered(grey_tee, "grey-tee"), [], "the navy tee is the black tee's now: no copy of it")
        # Without JavaScript the form posts and the page comes back, at the piece.
        plain = self.post(ada, "/slot/black-merino-jumper/colour", colour="navy")
        self.assertEqual((plain.status_code, plain.headers["Location"]), (302, "/#card-black-merino-jumper"))
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(db.get_slot("black-merino-jumper")["name"], "Navy merino jumper")

    def test_the_bar_says_what_is_missing_and_what_is_not_in_your_size(self):
        ada = self.black_and_white(top_size="XXL")      # every jumper and tee on the list is S, M or L
        page = ada.get("/").data.decode()
        with db.as_user(self.user_id("ada@example.com")):
            w = selection.build()
            self.assertEqual(w.n_no_size, 3, "the grey jumper and the two white tees")
        self.assertIn(f"{w.n_missing} pieces not in the product list yet", page)
        self.assertIn("3 pieces not in stock in your size", page)

    def test_a_colour_is_offered_only_when_it_fills_the_piece_in_your_size(self):
        xxl = product("weekday", "8", "Pullover aus Wolle", 39.0, "Navy", sizes_all=["XL", "XXL"], sizes_in_stock=["XXL"])
        ada = self.black_and_white(top_size="XXL", extra=[xxl])     # the other jumpers and every tee are S, M or L
        page = html.unescape(ada.get("/").data.decode())
        self.assertEqual(self.offered(page, "black-merino-jumper"), ["navy"], "a navy jumper comes in XXL")
        self.assertEqual(self.offered(page, "black-tee"), [], "the navy tee comes in S, M and L only")
        # White tees are the white tee's: so not "Stilsmith has no T-shirts in your size", which is untrue of them.
        self.assertIn("Stilsmith's T-shirts in other colours you wear are already in your plan or not in your size, so "
                      "this piece is left out of your outfits and your total.", self.card(page, "black-tee"))
        self.post(ada, "/slot/black-merino-jumper/colour", headers=HX, colour="navy")
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(selection.build().get("black-merino-jumper").chosen.id, "weekday-8", "one tap filled it")

    def test_a_piece_left_out_says_truly_why(self):
        """Why a piece stays empty, true to what the customer sees beside it. The list's knitwear is grey or navy, all
        of it in S, M and L. Each customer below has a black merino jumper with nothing to buy."""
        def left_out(client) -> str:
            card = self.card(html.unescape(client.get("/").data.decode()), "black-merino-jumper")
            self.assertNotIn("/colour", card, "nothing is offered")
            return re.search(r'<p class="left-out">(.*?)</p>', card).group(1)

        # Both colours refused: Stilsmith has no knitwear in a colour he wears.
        self.assertEqual(left_out(self.black_and_white("ada@example.com", refused="navy, grey")),
                         "Stilsmith has no knitwear in other colours you wear yet, so this piece is left out of your "
                         "outfits and your total.")
        # Grey refused, and no navy jumper in XXL: none in his size.
        self.assertEqual(left_out(self.black_and_white("bea@example.com", refused="grey", top_size="XXL")),
                         "Stilsmith has no knitwear in your size in other colours you wear yet, so this piece is left out "
                         "of your outfits and your total.")
        # Grey is the grey jumper's (planned, though not in XXL either) and navy is not in XXL.
        self.assertEqual(left_out(self.black_and_white("cyd@example.com", top_size="XXL")),
                         "Stilsmith's knitwear in other colours you wear is already in your plan or not in your size, so "
                         "this piece is left out of your outfits and your total.")

    def test_a_piece_whose_options_in_your_size_have_no_price_says_so(self):
        """A product added by its link has no price until it is typed in (a server never opens the store's page).
        Such a piece is neither missing from the product list nor out of stock in your size."""
        ada = self.black_and_white(refused="navy")
        with db.as_user(self.user_id("ada@example.com")):
            missing = selection.build().n_missing
        self.post(ada, "/slot/black-merino-jumper/import",
                  urls="https://www.cos.com/de-de/men/knitwear/product/strickpullover-schwarz-1234567001")
        page = html.unescape(ada.get("/").data.decode())
        card = re.search(r'<article [^>]*id="card-black-merino-jumper">.*?</article>', page, re.S).group(0)
        self.assertIn("No price yet: add it under “Add details”", card)
        self.assertNotIn("Nothing in stock in your size", card)
        self.assertIn(f"{missing - 1} pieces not in the product list yet · 1 piece with no price yet", page)
        self.assertNotIn("not in stock in your size", page)
        with db.as_user(self.user_id("ada@example.com")):
            w = selection.build()
            self.assertEqual((w.n_missing, w.n_no_size, w.n_no_price), (missing - 1, 0, 1))
        piece = html.unescape(ada.get("/slot/black-merino-jumper").data.decode())
        self.assertIn("No price yet: add it under “Add details”.", piece)
        self.assertIn("missing: price", piece)
        # Its price typed in under "Add details", it is picked and counted with the pieces to buy.
        self.post(ada, "/slot/black-merino-jumper/details", candidate="cos-1234567001", price="45")
        self.assertNotIn("with no price yet", ada.get("/").data.decode())
        with db.as_user(self.user_id("ada@example.com")):
            self.assertEqual(selection.build().get("black-merino-jumper").chosen.id, "cos-1234567001")

    def test_customers_are_never_told_to_run_a_command(self):
        # On your own machine a new piece that nothing was collected for says to run "python -m wardrobe refresh".
        # A customer can't, so a customer never reads it, even when the shared store list can't be read just then.
        self.publish()
        ada = self.member("ada@example.com")
        with mock.patch.object(shared, "build_catalog", return_value=None):
            added = self.post(ada, "/slots/add", name="A burgundy cardigan", category="cardigan", colour="burgundy", qty="1")
        page = ada.get(added.headers["Location"].split("#")[0]).get_data(as_text=True)
        self.assertIn("A burgundy cardigan", page)
        self.assertNotIn("python -m wardrobe", page)

    def test_publishing_is_done_from_your_own_machine(self):
        from wardrobe.__main__ import main
        with self.assertRaises(SystemExit) as stop:
            main(["publish", str(paths.DATA_DIR)])
        self.assertIn("production", str(stop.exception))


class StartedTheWayTheGuideSays(unittest.TestCase):
    """PRODUCTION.md starts the service with WARDROBE_DATA_DIR=./data-production: a folder named
    from where you stand, not by its full path. The other tests all name theirs in full."""

    ASK_FOR_A_PICTURE = """
import time
from wardrobe import db, looks, paths
from wardrobe.app import create_app

app = create_app()
db.init()
key = "ab" * 12
name = f"{key}-{int(time.time())}.png"
looks.folder().mkdir(parents=True, exist_ok=True)
(looks.folder() / name).write_bytes(b"a picture")
db.start_look(key, "a test", 0, 0)
db.touch_look(key)
db.finish_look(key, name)
print(paths.DATA_DIR)
print(app.test_client().get(f"/looks/{name}").status_code)
"""

    def test_a_drawn_picture_is_found_again_when_the_data_folder_is_named_from_where_you_stand(self):
        # It was drawn, saved and announced on the page, and then could not be sent: Flask took
        # "data-production/looks/…" as lying inside the app's own folder (a 500 for every picture).
        settings_of_a_first_start = {name: value for name, value in os.environ.items()
                                     if name not in ("CAPSULE_ENV", "SECRET_KEY", "SITE_URL")}
        with tempfile.TemporaryDirectory() as where:
            ran = subprocess.run(
                [sys.executable, "-c", self.ASK_FOR_A_PICTURE], cwd=where, capture_output=True, text=True,
                env={**settings_of_a_first_start, "WARDROBE_DATA_DIR": "./data-production", "PYTHONPATH": str(paths.ROOT)})
            self.assertEqual(ran.returncode, 0, ran.stderr[-2000:])
            folder, status = ran.stdout.splitlines()[-2:]
            self.assertEqual(Path(folder), Path(where).resolve() / "data-production")
            self.assertEqual(status, "200", ran.stderr[-2000:])


class LocalModeStillWorks(unittest.TestCase):
    """On your own machine nothing changes: no login, one implicit user, and old data is carried over."""

    def setUp(self):
        fresh_files()

    def test_no_accounts_on_your_own_machine(self):
        client = create_app().test_client()
        self.assertEqual(client.get("/").status_code, 200)
        self.assertIn(b"Minimum quality", client.get("/").data)
        self.assertEqual(client.get("/login").status_code, 404)
        self.assertEqual(client.post("/settings", data={"mode": "cheapest", "threshold": "70"}).status_code, 302)
        self.assertNotIn(b"csrf_token", client.get("/slots").data)

    def test_the_outfits_are_home_here_too(self):
        client = create_app().test_client()
        self.assertIn('<a class="brand" href="/outfits">Stilsmith</a>', client.get("/").data.decode())
        self.assertIn('<a href="/outfits" class="on" aria-current="page">Outfits</a>', client.get("/outfits").data.decode())
        client.post("/profile/model", data={"build": "athletic"})
        profile = client.get("/profile").data.decode()
        self.assertRegex(profile, r'Model saved\.[^<]* <a href="/outfits">See your outfits</a></p>')
        self.assertEqual(re.findall(r"<h1[^>]*>([^<]*)</h1>", profile), ["Profile"], "'Your model' is a section of it")

    def test_a_database_from_before_accounts_is_carried_over(self):
        paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(paths.DB_PATH)) as con:  # the single-user layout of version 1
            con.executescript("""
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                CREATE TABLE slots (id TEXT PRIMARY KEY, position INTEGER NOT NULL, name TEXT NOT NULL,
                    category TEXT NOT NULL, colour TEXT NOT NULL, keywords TEXT NOT NULL DEFAULT '',
                    qty INTEGER NOT NULL DEFAULT 1, owned INTEGER NOT NULL DEFAULT 0,
                    locked INTEGER NOT NULL DEFAULT 0, pick TEXT);
                CREATE TABLE saved_outfits (key TEXT PRIMARY KEY, saved_at TEXT NOT NULL, label TEXT NOT NULL,
                    pieces TEXT NOT NULL);
                INSERT INTO settings VALUES ('mode', '"cheapest"'), ('slots_initialised', 'true');
                INSERT INTO slots VALUES ('white-tee', 0, 'White tee', 'tee', 'white', 'heavyweight', 2, 1, 0, NULL);
                INSERT INTO saved_outfits VALUES ('abc', '2026-11-11T12:00:00+01:00', 'Everyday', '[]');
            """)
        db.init()
        self.assertEqual(db.get_setting("mode"), "cheapest")
        slot = db.get_slot("white-tee")
        self.assertEqual((slot["name"], slot["qty"], slot["owned"]), ("White tee", 2, True))
        self.assertEqual(db.saved_keys(), {"abc"})
        with closing(sqlite3.connect(paths.DB_PATH)) as con:
            tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            self.assertFalse({t for t in tables if t.endswith("_v1")}, "the old tables are gone")
            self.assertEqual(con.execute("PRAGMA user_version").fetchone()[0], db.SCHEMA_VERSION)
        db.init()                                            # running it again changes nothing
        self.assertEqual(len(db.list_slots()), 1)


if __name__ == "__main__":
    unittest.main()
