"""The welcome a new customer gets, as a few short questions, one a page: which question of how many each page is,
what he dresses for with its styles, his stores, "Skip all", and, where AI pictures are on, who wears his outfits in
them: a model he puts together, or he himself, from a photo. (His sizes, his colours and his budget, and that skipping
answers nothing: test_yes.py, TheWelcome. That it opens after signing up: test_production.py, StartsWithAWelcome. The
way to the style chat from its last page: test_style.py, FromTheWelcome.)"""
from __future__ import annotations

import io
import re

from wardrobe import db, looks, person, programmes, shared, style
from wardrobe import profile as profile_mod
from wardrobe.app import PHOTO_CONSENT

from .test_looks import PHOTO, WithPictures
from .test_production import PASSWORD, ProductionCase, words


class NewCustomers(ProductionCase):
    def uid(self, email="ada@example.com") -> int:
        return self.user_id(email)

    def profile(self, email="ada@example.com") -> dict:
        with db.as_user(self.uid(email)):
            return profile_mod.load()

    def setting(self, key: str, email="ada@example.com"):
        with db.as_user(self.uid(email)):
            return db.get_setting(key)

    def answered(self, email="ada@example.com") -> set:
        with db.as_user(self.uid(email)):
            return profile_mod.answered()

    @staticmethod
    def as_it_opens(page: str) -> dict:
        """What a question's own form sends when "Continue" is pressed on the page untouched."""
        form = page.split('<form class="form" method="post"', 1)[1].split("</form>", 1)[0]
        sent: dict = {}
        for tag in re.findall(r"<input[^>]*>", form):
            name, value = re.search(r'name="(\w+)"', tag), re.search(r'value="([^"]*)"', tag)
            kind = re.search(r'type="(\w+)"', tag).group(1)
            if name and (kind not in ("checkbox", "radio") or " checked" in tag):
                sent.setdefault(name.group(1), []).append(value.group(1) if value else "on")
        for name, options in re.findall(r'<select name="(\w+)">(.*?)</select>', form, re.S):
            sent[name] = re.findall(r"<option selected>([^<]*)</option>", options)
        return sent

    @staticmethod
    def fields(page: str) -> set[str]:
        """The names of the fields the page's forms send, but for the token every form has."""
        return set(re.findall(r'<(?:input|select|textarea)[^>]* name="(\w+)"', page)) - {"csrf_token"}


class TheQuestions(NewCustomers):
    """Where AI pictures are off there are five: his sizes, what he dresses for, his colours, his budget, his stores."""

    TITLES = ["Your sizes", "What you dress for", "Colours you like", "Your budget", "Your stores"]
    FIELDS = [{"top_size", "shoe", "waist", "length"}, {"use", "styles", "styles_shown"}, {"liked"},
              {"budget_choice", "budget"}, {"stores", "stores_shown"}]

    def test_each_page_is_one_question_and_says_which_of_how_many(self):
        ada = self.member("ada@example.com")
        for n, (title, fields) in enumerate(zip(self.TITLES, self.FIELDS), 1):
            address = "/welcome" if n == 1 else f"/welcome/{n}"      # (the first question is the welcome's own address)
            page = ada.get(address).data.decode()
            self.assertIn(f'<p class="welcome-step">Step {n} of 5</p>', page)
            self.assertEqual(re.findall(r"<h1[^>]*>([^<]*)</h1>", page), [title])
            # The line over it is as long as he has come.
            self.assertIn(f'<div class="welcome-bar" aria-hidden="true"><i style="width:{100 * n / 5:.1f}%"></i></div>', page)
            self.assertEqual(self.fields(page), fields, f"{title}: its own fields and no others")
            # "Continue" and "Skip"; on the last page "Show me outfits", and "Skip" is the way out without answering.
            go = re.search(r'<div class="welcome-go">(.*?)</div>', page, re.S).group(1)
            self.assertEqual(re.findall(r"<button[^>]*>([^<]+)</button>", go),
                             ["Show me outfits" if n == 5 else "Continue", "Skip"])
            self.assertIn('<button class="quiet" name="skip" value="1" formnovalidate>Skip</button>', go)
            # "Skip all" on every page but the last, in a form of its own: nothing of the question is sent with it.
            all_of_them = re.findall(r'<form method="post" action="%s">.*?</form>' % address, page, re.S)
            self.assertEqual(len(all_of_them), 0 if n == 5 else 1, title)
            if all_of_them:
                self.assertIn('<button class="quiet" name="skip" value="all">Skip all</button>', all_of_them[0])
                self.assertEqual(self.fields(all_of_them[0]), set())
            self.assertNotIn('class="tabs"', page, "no tabs to leave by")

    def test_what_he_dresses_for_comes_with_the_styles(self):
        ada = self.member("ada@example.com")
        page = ada.get("/welcome/2").data.decode()
        boxes = re.findall(r'<input type="checkbox" name="styles" value="([\w-]+)"( checked)?><span>([^<]+)</span>', page)
        self.assertEqual([(key, label) for key, _, label in boxes], list(style.styles().items()))
        self.assertFalse([key for key, on, _ in boxes if on], "no style is ticked for him")
        self.assertIn("And in which style?", words(page))
        onwards = ada.post("/welcome/2", data={"csrf_token": self.token(ada), "use": ["everyday", "street"],
                                               "styles_shown": "1", "styles": ["minimal", "street"]})
        self.assertEqual(onwards.headers["Location"], "/welcome/3")
        self.assertEqual(self.profile()["use"], ["everyday", "street"])
        with db.as_user(self.uid()):
            self.assertEqual(sorted(style.stored()["styles"]), ["minimal", "street"])
        # Back on the page, and on Profile, they are his.
        for url in ("/welcome/2", "/profile"):
            shown = ada.get(url).data.decode()
            self.assertIn('<input type="checkbox" name="styles" value="minimal" checked>', shown, url)
            self.assertIn('<input type="checkbox" name="use" value="street" checked>', shown, url)
        # A style alone is an answer too: what he dresses for stays unanswered.
        bob = self.member("bob@example.com")
        bob.post("/welcome/2", data={"csrf_token": self.token(bob), "styles_shown": "1", "styles": ["tailored"]})
        with db.as_user(self.uid("bob@example.com")):
            self.assertEqual(style.stored()["styles"], ["tailored"])
        self.assertEqual(self.answered("bob@example.com"), set())
        # "Skip" with the boxes ticked: nothing of them is kept.
        cy = self.member("cy@example.com")
        self.post(cy, "/welcome/2", skip="1", use="office", styles_shown="1", styles="minimal")
        with db.as_user(self.uid("cy@example.com")):
            self.assertFalse(style.active(style.stored()))
        self.assertEqual(self.answered("cy@example.com"), set())

    def stores_sent(self, page: str) -> list[str]:
        """Every store the page's form would send as ticked: the boxes that are ticked, and those kept unseen."""
        return (re.findall(r'<input type="checkbox" name="stores" value="([\w-]+)" checked>', page)
                + re.findall(r'<input type="hidden" name="stores" value="([\w-]+)">', page))

    def test_his_stores_are_the_ones_he_leaves_ticked(self):
        ada = self.member("ada@example.com")
        with db.as_user(self.uid()):
            with_products = [key for key in programmes.offered() if key in shared.stocked()]
        self.assertGreaterEqual(len(with_products), 2, "the demo has products of more than one store")
        page = ada.get("/welcome/5").data.decode()
        boxes = re.findall(r'<input type="checkbox" name="stores" value="([\w-]+)"( checked)?>', page)
        self.assertEqual(boxes, [(key, " checked") for key in with_products],
                         "the stores with products, all ticked: every store is his until he unticks it")
        self.assertIn("data-store-pick", page, "one stays ticked, as on Profile (app.js 13c)")
        gone = with_products[-1]
        done = ada.post("/welcome/5", data={"csrf_token": self.token(ada), "stores_shown": "1",
                                            "stores": [key for key in self.stores_sent(page) if key != gone]})
        self.assertEqual(done.headers["Location"], "/outfits")
        self.assertEqual(self.profile()["stores_off"], [gone])
        with db.as_user(self.uid()):
            self.assertNotIn(gone, profile_mod.stores())
        self.assertNotIn(f'name="stores" value="{gone}" checked', ada.get("/profile").data.decode())
        # None ticked: his pieces need a store to come from, so they stay as they were, and the next page says so.
        bob = self.member("bob@example.com")
        done = self.post(bob, "/welcome/5", stores_shown="1")
        self.assertEqual(self.profile("bob@example.com")["stores_off"], [])
        self.assertIn("At least one store with products must stay ticked, so your stores stay as they were.",
                      words(bob.get(done.headers["Location"]).data.decode()))

    PROFILE = {"top_size": "M", "waist": "32", "length": "32", "shoe": "43", "height_cm": "180", "weight_kg": "78",
               "refused": "", "use": "both", "shoes": "on", "outerwear": "on", "owned": "", "budget": "600"}

    def test_the_colours_he_already_chose_keep_their_order(self):
        # The first of his colours counts most (Profile numbers them as he taps), and the welcome's boxes come in the
        # page's order. Someone who opens the welcome again and presses "Continue" on what is ticked changes nothing:
        # his colours keep their order, and his plan is not built anew.
        ada = self.member("ada@example.com")
        self.post(ada, "/profile", **self.PROFILE, liked="navy, grey, white")
        self.assertEqual(self.profile()["liked"], ["navy", "grey", "white"])
        with db.as_user(self.uid()):
            plan = db.list_slots()
        page = ada.get("/welcome/3").data.decode()
        ticked = re.findall(r'<input type="checkbox" name="liked" value="([\w-]+)" checked>', page)
        self.assertEqual(ticked, ["white", "grey", "navy"], "his colours, ticked, in the page's order")
        ada.post("/welcome/3", data={"csrf_token": self.token(ada), "liked": ticked})
        self.assertEqual(self.profile()["liked"], ["navy", "grey", "white"])
        with db.as_user(self.uid()):
            self.assertEqual(db.list_slots(), plan, "looking through the welcome again rebuilt his plan")
        # One unticked and one new: the ones he keeps stay in his order, the new one follows.
        ada.post("/welcome/3", data={"csrf_token": self.token(ada), "liked": ["white", "black", "navy"]})
        self.assertEqual(self.profile()["liked"], ["navy", "white", "black"])
        # The colours a new account starts with are not his choice: what he ticks is taken in the page's order.
        bob = self.member("bob@example.com")
        self.assertEqual(self.profile("bob@example.com")["liked"], ["navy", "grey", "white", "olive"])
        bob.post("/welcome/3", data={"csrf_token": self.token(bob), "liked": ["white", "grey", "navy"]})
        self.assertEqual(self.profile("bob@example.com")["liked"], ["white", "grey", "navy"])

    def test_going_through_it_again_changes_nothing_he_did_not_change(self):
        # Every page sent as it opens for someone who has answered before: his profile, his styles and his plan are
        # as they were (anyone can open /welcome again to look).
        ada = self.member("ada@example.com")
        self.post(ada, "/profile", **self.PROFILE, liked="olive, navy, white", use_shown="1", styles_shown="1",
                  styles="minimal")
        with db.as_user(self.uid()):
            before = (profile_mod.load(), style.stored(), db.list_slots(), profile_mod.answered())

        for n in (1, 2, 3, 4, 5):
            page = ada.get("/welcome" if n == 1 else f"/welcome/{n}").data.decode()
            answer = ada.post("/welcome" if n == 1 else f"/welcome/{n}", data={**self.as_it_opens(page), "csrf_token": self.token(ada)})
            self.assertEqual(answer.status_code, 302, n)
            with db.as_user(self.uid()):
                now = (profile_mod.load(), style.stored(), db.list_slots(), profile_mod.answered())
            self.assertEqual(now, before, f"page {n} sent as it opened changed something")

    def test_skip_all_ends_it_and_answers_nothing(self):
        ada = self.member("ada@example.com")
        before = self.profile()
        gone = self.post(ada, "/welcome/2", skip="all", use="office", styles_shown="1", styles="minimal")
        self.assertEqual((gone.status_code, gone.headers["Location"]), (302, "/outfits"))
        self.assertEqual(self.setting("welcome"), "done")
        self.assertEqual((self.profile(), self.answered()), (before, set()))
        with db.as_user(self.uid()):
            self.assertFalse(style.active(style.stored()))
        # The welcome is over: logging in opens the outfits.
        client = self.app.test_client()
        landed = self.post(client, "/login", email="ada@example.com", password=PASSWORD)
        self.assertEqual(landed.headers["Location"], "/outfits")


class WhoWearsHisOutfits(WithPictures, NewCustomers):
    """Where AI pictures are on, two more questions: the model (6), and, where customers may upload one, his photo (7)."""

    def setUp(self):
        super().setUp()
        self.switch_on()

    def upload(self, client, data: bytes = PHOTO, **more):
        return client.post("/profile/photo", content_type="multipart/form-data",
                           data={"csrf_token": self.token(client), "photo": (io.BytesIO(data), "me.jpg"), **more})

    def test_two_more_questions_and_one_where_customers_may_not_upload_a_photo(self):
        ada = self.member("ada@example.com")
        self.assertIn("Step 1 of 7", ada.get("/welcome").data.decode())
        for n, title in ((6, "Your model"), (7, "Your photo")):
            page = ada.get(f"/welcome/{n}").data.decode()
            self.assertIn(f'<p class="welcome-step">Step {n} of 7</p>', page)
            self.assertEqual(re.findall(r"<h1[^>]*>([^<]*)</h1>", page), [title])
        self.assertEqual(ada.get("/welcome/8").status_code, 404)
        self.assertEqual(self.post(ada, "/welcome/5", skip="1").headers["Location"], "/welcome/6")
        self.assertEqual(self.post(ada, "/welcome/6", skip="1").headers["Location"], "/welcome/7")
        self.assertEqual(self.setting("welcome"), "new", "not over before the last question")
        self.with_rules(photos=False)
        last = ada.get("/welcome/6").data.decode()
        self.assertIn("Step 6 of 6", last)
        self.assertIn(">Show me outfits</button>", last)
        self.assertEqual(ada.get("/welcome/7").status_code, 404)
        self.assertEqual(self.post(ada, "/welcome/6", skip="1").headers["Location"], "/outfits")

    def test_the_model_he_puts_together_is_saved_and_what_is_sent_is_said_with_it(self):
        ada = self.member("ada@example.com")
        page = ada.get("/welcome/6").data.decode()
        self.assertEqual(re.findall(r'<fieldset class="pick">\s*<legend>([^<]+)</legend>', page),
                         [entry[0] for entry in person.GROUPS.values()], "the menu of Profile's My model tab")
        self.assertEqual(len(re.findall(r'<input type="radio" name="\w+" value="" checked>', page)), len(person.GROUPS),
                         "nothing is chosen for him: every question is on Any")
        self.assertEqual(self.fields(page), set(person.GROUPS), "its own questions and no others")
        said = words(page)
        service = looks.service().label
        self.assertIn("Choose who wears your outfits in the AI pictures.", said)
        self.assertIn(f"What is sent to {service} with each picture", said)
        self.assertIn(f"These words go to {service} with each picture, together with the outfit's pieces.", said)
        self.assertIn("never as numbers; your name, email address and clothing sizes are not sent", said)
        self.assertNotIn('href="#sizes"', page, "no Sizes tab to lead to here")
        self.assertNotIn("the figure in the middle", said, "nor a drawn figure")
        onwards = self.post(ada, "/welcome/6", age="", height="", build="athletic", skin="tan", hair="black",
                            cut="short", beard="")
        self.assertEqual(onwards.headers["Location"], "/welcome/7")
        with db.as_user(self.uid()):
            self.assertEqual(person.load(), {"build": "athletic", "skin": "tan", "hair": "black", "cut": "short"})
        self.assertIn('<input type="radio" name="skin" value="tan" checked>', ada.get("/welcome/6").data.decode())
        self.assertIn('<input type="radio" name="skin" value="tan" checked>', ada.get("/profile").data.decode())
        # "Skip", and a choice that is none of the menu's: nothing is kept.
        bob = self.member("bob@example.com")
        self.post(bob, "/welcome/6", skip="1", skin="tan")
        self.post(bob, "/welcome/6", skin="green", hair="<b>")
        with db.as_user(self.uid("bob@example.com")):
            self.assertEqual(person.load(), {})

    def test_his_photo_is_sent_with_what_he_agrees_to_and_leads_on_to_the_outfits(self):
        ada = self.member("ada@example.com")
        page = ada.get("/welcome/7").data.decode()
        service = looks.service().label
        form = page[page.index("data-photo-form"):]
        form = form[:form.index("</form>")]
        self.assertIn('<input type="hidden" name="then" value="welcome">', form)
        # What he needs to know comes first, then the file, then the box: the words he agrees to are Profile's own
        # (their date is stored with the photo, app.PHOTO_CONSENT); only where to delete it is said for this page.
        facts = " ".join(re.search(r'<p class="photo-facts" id="photo-facts">(.*?)</p>', form, re.S).group(1).split())
        self.assertIn(f"Your photo goes to {service} each time a picture of you is drawn", facts)
        self.assertIn("you can delete it on your Profile at any time, and the pictures made from it go with it", facts)
        box = re.search(r'<label class="check">(.*?)</label>', form, re.S).group(1)
        self.assertIn(f"This is me, I'm 18 or over, and I agree to Stilsmith sending this photo to {service} to draw "
                      "pictures of me in my outfits.", words(box))
        self.assertLess(form.index("photo-facts"), form.index('type="file"'))
        self.assertLess(form.index('type="file"'), form.index('name="agree"'))
        self.assertNotIn(" checked", box, "the box is not ticked for him")
        # The way on without a photo is as easy: one button, under the photo's own form.
        self.assertIn('<button class="btn ghost" name="skip" value="1" form="without-photo">Show me outfits without a photo'
                      '</button>', page)
        without = page.split('<form class="form" id="without-photo" method="post" action="/welcome/7">', 1)[1]
        self.assertEqual(self.fields(without.split("</form>", 1)[0]), set(), "that form sends nothing but the way on")

        # The box not ticked: nothing is kept, and the question's own page says why.
        refused = self.upload(ada, then="welcome")
        self.assertEqual(refused.headers["Location"], "/welcome/7")
        again = ada.get("/welcome/7").data.decode()
        self.assertIn(f"Not saved. Tick the box to confirm that this is you, that you're 18 or over and that the photo "
                      f"may be sent to {service}.", words(again).replace("&#39;", "'"))
        with db.as_user(self.uid()):
            self.assertIsNone(person.photo())
        self.assertEqual((self.setting("photo_consent"), self.setting("welcome")), (None, "new"))
        # A file that is no photo: the same page, with why.
        bad = self.upload(ada, data=b"not a picture at all", then="welcome", agree="on")
        self.assertEqual(bad.headers["Location"], "/welcome/7")
        self.assertIn("Not saved. That file is not a photo this can use.", words(ada.get("/welcome/7").data.decode()))
        # With the box ticked: saved under the words he agreed to, the welcome is over, and the outfits say so.
        saved = self.upload(ada, then="welcome", agree="on")
        self.assertEqual(saved.headers["Location"], "/outfits")
        with db.as_user(self.uid()):
            self.assertIsNotNone(person.photo())
        self.assertEqual((self.setting("photo_consent"), self.setting("welcome")), (PHOTO_CONSENT, "done"))
        outfits_page = ada.get("/outfits").data.decode()
        self.assertIn("Photo saved. Pictures drawn from now on show you.", words(outfits_page))
        self.assertNotIn("Photo saved", words(ada.get("/profile").data.decode()), "said once, not again on Profile")

    def test_someone_who_has_a_photo_is_not_sent_on_without_one(self):
        # Looking through the welcome again with a photo in use: the page says it is in use, offers a different one,
        # and the way on is "Show me outfits", not "… without a photo". His photo stays his.
        ada = self.member("ada@example.com")
        self.upload(ada, agree="on")
        with db.as_user(self.uid()):
            photo = person.photo()
            kept = (photo.read_bytes(), db.get_setting("photo_added"), db.get_setting("photo_consent"))
        page = ada.get("/welcome/7").data.decode()
        said = words(page)
        self.assertIn("The pictures show you in your outfits: they are drawn from the photo you gave.", said)
        self.assertNotIn("without a photo", said)
        self.assertNotIn("You can add one later", said)
        self.assertIn('<button class="btn" name="skip" value="1" form="without-photo">Show me outfits</button>', page)
        self.assertIn("Use a different photo", said)
        self.assertIn('<button class="btn ghost">Replace photo</button>', page)
        gone = self.post(ada, "/welcome/7", skip="1")
        self.assertEqual(gone.headers["Location"], "/outfits")
        with db.as_user(self.uid()):
            self.assertEqual((person.photo().read_bytes(), db.get_setting("photo_added"), db.get_setting("photo_consent")), kept)

    def test_going_through_all_seven_again_changes_nothing_he_did_not_change(self):
        # With a model put together and a photo in use: every page sent as it opens leaves his profile, his plan, his
        # model, his photo and the words he agreed to as they were.
        ada = self.member("ada@example.com")
        self.post(ada, "/welcome/6", build="athletic", skin="tan", hair="black", cut="short")
        self.upload(ada, agree="on")

        def state():
            with db.as_user(self.uid()):
                return (profile_mod.load(), db.list_slots(), person.load(), person.photo().read_bytes(),
                        db.get_setting("photo_added"), db.get_setting("photo_consent"), profile_mod.answered())

        before = state()
        for n in (1, 2, 3, 4, 5, 6):
            address = "/welcome" if n == 1 else f"/welcome/{n}"
            answer = ada.post(address, data={**self.as_it_opens(ada.get(address).data.decode()), "csrf_token": self.token(ada)})
            self.assertEqual(answer.status_code, 302, n)
            self.assertEqual(state(), before, f"page {n} sent as it opened changed something")
        self.assertEqual(self.post(ada, "/welcome/7", skip="1").headers["Location"], "/outfits")
        self.assertEqual(state(), before, "the way on from his photo changed something")

    def test_without_a_photo_and_from_profile_as_before(self):
        # "Show me outfits without a photo": the welcome is over, and no photo is kept.
        bob = self.member("bob@example.com")
        gone = self.post(bob, "/welcome/7", skip="1")
        self.assertEqual(gone.headers["Location"], "/outfits")
        with db.as_user(self.uid("bob@example.com")):
            self.assertIsNone(person.photo())
        self.assertEqual(self.setting("welcome", "bob@example.com"), "done")
        # Sent from Profile, a photo's answer is on Profile, as it was; and the form there still says "here".
        saved = self.upload(bob, agree="on")
        self.assertTrue(saved.headers["Location"].endswith("/profile#photo"))
        profile = bob.get("/profile").data.decode()
        self.assertIn("Photo saved. Pictures drawn from now on show you.", words(profile))
        self.assertIn("you can delete it here at any time", " ".join(profile.split()))
        self.assertNotIn('name="then" value="welcome"', profile)
        # Where customers may not upload a photo, the welcome's word changes nothing about that.
        self.with_rules(photos=False)
        self.assertEqual(self.upload(bob, then="welcome", agree="on").status_code, 404)
