# Stilsmith

A local web app for building a men's capsule wardrobe from COS and Weekday
(German sites, EUR). It proposes the slots, collects candidates from the stores,
scores them, picks an item per slot at the price level you choose, shows the
outfits they make one at a time, checks sizes and writes the shopping list.

Only stores with a partner (affiliate) programme are offered: each store in
[config/stores.toml](config/stores.toml) has a `programme` line, and a store
whose programme is `"none"` is never shown or collected. Zara has none, so it
is not offered. Of the stores offered, the Stores tab on the Profile page picks
which ones your pieces come from (all of them to start with). Stilsmith is for
men only: every way a product comes in keeps menswear and refuses the rest.

Run as described here, everything stays on this computer: no accounts, no
cloud, no paid APIs. There is one exception, and it is off until you switch it
on: [AI pictures of your outfits](#ai-pictures-of-outfits-optional-costs-money),
drawn by an outside image service with your own key. The same code can also run
as a public service with customer accounts; that is described in
[PRODUCTION.md](PRODUCTION.md).

Working on the code? Start with [CONTRIBUTING.md](CONTRIBUTING.md).

Stilsmith was called Capsule before. Names inside the code keep that old name on
purpose, so that a server already running carries on unchanged: the environment
variable `CAPSULE_ENV` (and its friends), the package `wardrobe`, the data folders,
the database and the repository's name. The product's name on every page, email
and message comes from one setting, `SITE_NAME` in `wardrobe/settings.py`.

## Run it

In the folder that holds the code:

```bash
source .venv/bin/activate
python -m wardrobe
```

Open <http://127.0.0.1:8000>. Stop with `Ctrl+C`. If port 8000 is busy the app
picks the next free one and prints it; `python -m wardrobe serve --port 8123`
chooses one.

Setting up from scratch (a new machine, or a deleted `.venv`). It needs Python
3.13 or newer: check with `python3 --version` (a Mac's own Python is 3.9; get a
newer one with `brew install python@3.14`, then use `python3.14` below).

```bash
git clone https://github.com/haniyacoub/capsule.git && cd capsule
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium     # for ./check.sh browser, and if Google Chrome is missing; about 600 MB
```

### On your phone

```bash
python -m wardrobe serve --lan
```

It prints an address like `http://192.168.x.x:8000`; open that on a phone on the
same Wi-Fi. There is no login, so anyone on that network can open it while it
runs. Use it on a network you trust, and leave `--lan` off otherwise.

Without a login the app answers only when it is asked for by this computer's
own address: `localhost`, a numeric address like the one above, or a name
ending in `.local`. A request arriving under any other name is refused, which
stops a web page elsewhere from talking to it through your browser.

## Refresh the data

```bash
python -m wardrobe refresh                      # every slot, every store: 20 to 30 minutes
python -m wardrobe refresh --store cos          # one store
python -m wardrobe refresh --slot white-tee     # one slot (ids are shown when you mistype one)
python -m wardrobe refresh --max 3              # fewer candidates per slot, faster
```

The collector is for your own machine and for testing only: run it by hand,
never on a schedule, and never as the source for the public site, which is to
use the stores' licensed product feeds ([PRODUCTION.md](PRODUCTION.md#before-customers)).

A Chrome window opens and reads, for each slot, only the category pages listed
for that garment type in [config/stores.toml](config/stores.toml). It is slow on
purpose: one page at a time, a few seconds apart. Leave the window alone and keep
working. The result goes to `data/catalog.json` with the collection time; the
app shows it on the next page load.

What each store gives:

| Store | Collected | Not collected |
| --- | --- | --- |
| Weekday | name, price, colour, picture, sizes in stock | fabric |
| COS | name, price, colour, picture | fabric, sizes in stock |

COS and Weekday answer "Access Denied" when an automated browser opens a product
page, and the collector does not try to get around that: it reads their category
pages only. For those two stores the fabric is **estimated from the product
name** (marked "≈ … estimated", and scored a little lower), and COS items say
"check that your size is in stock".

How it behaves:

- It uses a normal, visible Chrome with its own profile (`data/browser-profile`).
  Nothing about the browser is disguised. Headless browsers are refused outright.
- It reads each store's `robots.txt` first and skips anything disallowed. Search
  pages are disallowed at both, which is why it uses category pages.
- The first refusal, captcha or error from a store ends that store for the run.
  Nothing is retried. What was collected up to there is kept.
- Category addresses change when a store reorganises its menu. If the refresh
  says a page no longer exists, paste the new address into `config/stores.toml`.

### Every product of a store, for the shared list (testing only)

```bash
python -m wardrobe refresh --pool                       # every store with category pages
python -m wardrobe refresh --pool --store hm            # one store
python -m wardrobe refresh --pool --fabric              # each collected product's own page, for its fabric
python -m wardrobe refresh --pool --fabric --max-pages 20    # a sample: 20 pages a store
python -m wardrobe refresh --pool --sort-again          # sort the pool again with changed words, opening no page
python -m wardrobe publish ./data-production            # copy it into a service's list
```

`--pool` reads the same kind of category pages, with the same window and pauses,
but keeps every plain product in every colour, each sorted into one garment type
(`wardrobe/collect/pool.py`), in `data/pool.json`, and writes what it kept and
left out to `data/pool-report.txt` (every store the pool holds). A product is
left out when it fits no garment or two, is patterned (its name or its colour
says so), is sportswear, underwear or a logo line, is another brand's sold at a
store that keeps only its own (`own_brands`), is sold out or has no price of its
own, or is listed twice (the same link and colour). A store collected again
replaces only its own products; `publish` replaces only the collected stores'
products in the service's list and keeps every other store's exactly as they
are. Each product shows the day it was collected ("Prices and stock as of").

After changing the words that sort products (`config/stores.toml`, or a store's
own in the local file), `--sort-again` sorts what the pool holds again, the
same way a collection does, without opening any page.

Stores without a reader of their own are read by a generic one
(`wardrobe/collect/listing.py`). Their category addresses are kept on your
computer only, in `config/collect.local.toml` (git-ignored; the shape is in
`config/collect.local.example.toml`); `config/stores.toml` names the stores.

`--fabric` opens each collected product's own page once, only to read its fabric,
about 9 seconds a page (300 pages, the most a store per run, are about 45
minutes; a later run carries on). COS and Weekday refuse product pages and are
never asked (`product_pages = false`). This list is for testing while the site is
locked: each store's licensed product feed is to replace it.

### Adding things by hand

On any slot's page:

- **Add a product by link**: paste product addresses from the stores offered.
  The pages are not opened; the tool takes what the link says and, if that
  article was seen during a refresh, its name, price and picture. Links to a
  store that is not offered are refused. With one link you can also choose the
  product's page as you saved it from your own browser ("Save page as"): its
  name, price, colour and fabric are read from that file where it states them
  (`wardrobe/collect/generic.py`, for any store). The photo never is. Pasting
  a link again keeps what was already known about it. A product with no price
  yet counts as neutral on price until you type one in.
  A link whose name says another kind of garment than the piece (a shirt
  pasted on the coat) is still added, and the answer says so and how to move
  it; it is not refused, because a name read from a link is rough.
- **Stores with no products yet**: Tom Tailor, OTTO, Hirmer, Breuninger, Blue
  Tomato and Bergfreunde are offered for pasted links only. They have no
  category pages in `config/stores.toml`, so nothing is ever collected from
  them, and the Stores tab lists them apart ("No products yet: paste a link on
  a piece's page"). One of them cannot be your only store.
- **Menswear only** (`wardrobe/menswear.py`, no switch): a link, a saved page
  or a feed product that says it is for women or for children is refused, with
  a sentence saying so. One that says nothing is kept. A children's word
  inside a brand's or a product's name ("Billionaire Boys Club") does not
  count: only a folder (`/kinder/`, "Kinder > Jungen") does, and a men's word
  beside it wins.
- **Add details** on a candidate: type the fabric as printed on the product page
  ("80% Wolle, 20% Polyamid"), the sizes in stock, or a price. These win over
  collected data and survive the next refresh.

To go back to the invented demo data: `python -m wardrobe mock --yes`.

## Edit the scoring rules

Open [config/scoring.toml](config/scoring.toml), change a number, save, reload
the page. No restart. Each option's "How it's rated", on a piece's page, shows the result.

The score is a weighted average of three parts, all in that file:

| Part | What to edit | Example |
| --- | --- | --- |
| Fabric | `[fabric.fibres]` is the value of each fibre; `[fabric.by_category.<garment>]` overrides it per garment | make polyester hurt more in trousers: lower `polyester` under `[fabric.by_category.trousers]` |
| Brand | `[brand.cos]`, `[brand.weekday]`, `[brand.otto]`: 0–100 per garment type | trust Weekday more for knitwear: raise `knit` under `[brand.weekday]` |
| Price | `[price.bands.<garment>]`: the fair price band | accept pricier coats: raise the upper `fair` value and `steep_above` under `[price.bands.coat]` |

`[weights]` sets how much each part counts. `[fabric.adjustments]` holds the
"mostly synthetic" penalty and the wool-rich bonus. `[fabric.name_guess]` controls
the estimate used when a store gives no composition. If you make a typo, the app
shows a page naming the file and the problem instead of crashing (on a live site
the page is Stilsmith's own error page and the file and line are in the log).

## How big the plan is

The budget decides, step by step, with the numbers in [config/budget.toml](config/budget.toml):

1. The money for pieces is the whole budget up to 200 €, plus half of what is above it (300 € gives 250 €; the
   other half buys better versions of the same pieces).
2. Each piece counts at its usual price at a budget store (a tee 9 €, jeans 25 €; only the tee's was read on
   shops' pages, the others are estimates).
3. Each kind of wardrobe he ticked (Everyday, Office, Streetwear) joins when its first three pieces (a top, trousers
   and shoes) fit in that money, in that order; the first kind that does not fit waits, and so does every kind after
   it. An answer from before kinds were ticked (19 Nov 2026) is read as its kinds: "both" is everyday and the office.
4. The pieces of the kinds that joined stand in one line, most needed first, a shared piece once, and the plan is
   the line for as long as the money lasts, with at most 24 pieces. Under 450 € the names leave out merino, wool
   and leather, and so do the words a piece's products are matched by (so a small budget is not offered merino
   jumpers first); the ids keep the full names.

The pieces of each kind, in order, are `RANKED` in `wardrobe/capsule.py`. A plan that exists never changes when the
file does: the next plan made from a profile follows it (a new account, "Start over from my profile", or a Profile
save that rebuilds the plan).

Streetwear's pieces are hoodies, cargo trousers, boxy tees, loose jeans, chunky sneakers, a bomber jacket, a workwear
overshirt and a parka (the last six are the usual garments, planned with those words). An everyday outfit with two of
them is titled "Street", and Outfits has a Street filter for a customer who ticked streetwear: the filters show All and
the kinds he ticked, and the page opens on his only kind, or on All where he ticked several. Under the boxes on Profile
a kind his budget does not reach yet is said with the budget it joins at ("Streetwear joins at about 346 €").

The budget's own page (`/budget`, one tap from the top of Outfits) and the welcome's question about the budget offer five budgets, `[presets]` in the same file: Starter 150 €,
Basic 300 €, Solid 600 €, Full 1,000 €+ and "Other amount", which opens a field for any amount. Beside each is about
how many pieces it plans for what he dresses for, worked out by the rule above, and where a kind of wardrobe waits at
it, the budget it joins at ("Office joins at about 206 €"). The budget is part of what plans the wardrobe, like the
colours: a save that changes it rebuilds the plan, keeping what he chose by hand and the pieces of the outfits he said
yes to. A plan he edited on the plan page is never rebuilt without asking: the page says so in one line, with "Start
over from my profile" (on Profile it first asks about answers changed and not saved yet). The plan page says what the plan
was made for: "Planned for everyday and the office, for 300 €: 9 pieces." Where the plan is not what his answers
plan now, it says what they would plan, and apart from that the pieces of his wardrobe "Start over" would keep. Beside
it are the colours its pieces are in, and only where the pieces show it does it say that trousers and shoes stay
neutral and that the accent colour is on a top layer or two (a small plan has no accent piece). A new account starts with the example's 300 € (until he gives his own) on "Best for budget"; an
account that never chose a price level stays on Cheapest.

## Price levels

Two controls on My wardrobe, behind "Adjust", decide what fills each slot. Neither is a
config value. Under each choice is what your wardrobe would cost with it, and
under the row of levels the chosen one's meaning is said in words (`HINTS` in
`wardrobe/selection.py`, also each level's mouse-over note). (Your
wardrobe is the pieces of the outfits you said yes to: see "Outfits and the
shopping list". The plan, as many slots as your budget buys, is what outfits are made from: see "How big the
plan is".)

- **Price level**: Cheapest, Cheap, Medium, Expensive, Top. For each slot the
  candidates in stock are lined up by price and the level says where on that
  line to pick: the lowest price, a quarter of the way up, the middle, three
  quarters, the highest.
- **Best for budget** is the sixth choice, and not a level: it looks at the
  whole plan, every slot your outfits are made from, not only the ones in your
  wardrobe so far. Every slot starts on its cheapest option that reaches the
  minimum quality, and what is left of your budget pays for upgrades, first
  where a euro buys the most quality on the pieces you would wear in the most
  outfits (shoes and trousers are in many, one of eight tops in few). So a
  slot's product never depends on which outfits you said yes to: a yes adds
  the products the outfit showed, at the prices it showed. A slot where
  nothing reaches the minimum quality starts on its cheapest option and climbs
  with the others, up to its best-rated one, as far as the budget pays for.
  The plan as a whole never goes over the budget: where the budget does not
  buy every piece an option that reaches the minimum quality, the pieces where
  the least quality is lost go under it, only as far as the budget needs, and
  each says so; if even the cheapest options are over the budget, it says so.
  Locked and owned pieces count as money already spent. The rules are
  `fit_budget` and `lower_to_fit` in `wardrobe/selection.py`.
- **Minimum quality**: only candidates scoring at least this are lined up at
  all. 0 means anything goes. ("Best for budget" lets a piece go under it where
  the budget does not reach it for every piece, as above.)

"Top" is the dearest option these stores sell for a slot; none of them is
a luxury brand. To rename a level, change its label in `MODES` at the top of
`wardrobe/selection.py`.

## Size check

Every candidate carries notes about things to check before ordering: an
oversized or slim cut, a half shoe size, a trouser length the item doesn't come
in, one-length garments if you are tall or short. If you enter your chest and
waist on the Profile page, it also compares you with each store's size chart and
says where you fall between two sizes.

The charts are in [config/size_charts.toml](config/size_charts.toml) and are
**approximate**: COS and Zara ask automated visitors not to open their size
guides, so the figures were not collected. Correct them from the size guide on a
product page before relying on a "between sizes" note.

## Outfits and the shopping list

- **Outfits** shows one outfit at a time: swipe, or use the arrows. Tap a piece
  to see the product and its price, swap it for another candidate, wear a
  different piece in its place, or leave it off.
- **Your wardrobe is the outfits you say yes to** (`wardrobe/yes.py`). "Add to
  my wardrobe" on an outfit puts its pieces into your wardrobe; "Not for me"
  means that outfit is not offered again (both have Undo). **My wardrobe** (`/`)
  shows those outfits first, on the model ("See them large" opens them one at a
  time at `/my-outfits`, still under My wardrobe: **Outfits** shows only outfits
  on offer), then their pieces store by store,
  each with a button to the store; the same pieces as a shopping list, with
  the size to order, are at `/list`. My wardrobe,
  the shopping list and the budget bar count only those pieces. Each outfit on
  offer says what it would add ("2 new pieces 208.99 €, 3 already in your
  wardrobe"), outfits that reuse your pieces come first, and one that would
  take you over your budget says by how much. A yes adds exactly what the
  outfit shows: one of each piece it wears, for the outfit's own price. Where
  the plan has a piece twice (two white tees), the second is a spare: the
  piece's card in the Wardrobe offers "Add a spare" and "Take the spare out".
  After a yes or a no you go on from where you were: the next outfit in line,
  the ones you passed still in front. Taking an outfit out again
  ("My outfits") removes only the pieces no other outfit of yours wears. The
  outfits you added keep their pieces as they were, even after the store data
  changes.
- **Buy this outfit** lists the outfit's pieces store by store with the size to
  order. "Open all" brings up every product page of one store at once. Each
  store has its own basket and checkout, so nothing can pay for all of them in
  one go.
- **List**: everything selected now, grouped by store, with the size to order,
  links and subtotals.

## AI pictures of outfits (optional, costs money)

With a key from an image service, the Outfits page shows each outfit worn by a
model instead of as separate product photos, with a dot on every piece that
opens the same pop-up. On a touch screen the clothes themselves can be tapped:
a tap on the trousers, the shoes, a sleeve or the chest opens the piece worn
there (the places are in `config/looks.toml`, `[taps]`, beside the dots': they
are fixed, like the dots, because every front picture has the same pose).
Until someone has opened a piece from a picture once, it says "Tap the
clothes".

What happens: for each outfit the app sends a written description (the model,
each piece's garment type, colour, fabric, cut and the store's product text) to
OpenAI or Google, and gets one picture back. Your name, sizes and budget are
not sent. The service bills every picture to your key, a few cents each.
Pictures are kept in `data/looks/` and never paid for twice.

Switch it on:

```bash
export GEMINI_API_KEY="…"           # from aistudio.google.com
python -m wardrobe
```

Only the service named under `[service]` in `config/looks.toml` draws: Google,
as the file comes. An `OPENAI_API_KEY` counts only once that line says
`use = "openai"`, and with a customer's photo the privacy policy must then
name OpenAI.

For Google, use a key from a Google Cloud project with billing switched on:
Google's image models have no free tier, and its terms forbid free keys for a
service used by people in the EU.

The key lives in the terminal you typed it into. To have it in every new
terminal, add the `export` line to the file `~/.zshrc`. Never put it in a file
inside this folder.

```bash
python -m wardrobe looks            # is it on, and which service draws?
python -m wardrobe looks --test     # draw one sample picture (billed) and say what went wrong if it fails
```

Things to know:

- The clothes in a picture are close to the products, not the products
  themselves: the service draws from words, not from the product photos.
- **Would photos help? A test with your own garments.** Photograph each
  garment of one outfit you own (flat, on a plain light ground, in daylight),
  put the photos in a folder and name each for what it is, the kind first,
  then colour and fabric: `jumper navy merino.jpg`, `trousers grey flannel.jpg`.
  Then:

  ```bash
  python -m wardrobe looks --test-photos ~/Desktop/garment-test/outfit-1
  ```

  It says how it read each photo and about what the run costs, and asks before
  it draws: one picture from the words alone, as the app draws today, and three
  (`--pictures N`, up to nine) with the photos sent along as reference
  pictures. Each run's pictures go into a new folder inside yours, with the
  photos exactly as they were sent, the words sent, and `compare.html` to look
  at them side by side. The photos are sent upright and resized, without where
  and when they were taken (on a Mac, which also reads an iPhone's HEIC files;
  elsewhere they must be JPEG or PNG). The model is always the house model, and
  nothing is kept by the app. Use photos you took of garments you own: a
  store's product photos need the store's written permission first. The rules
  are in `wardrobe/phototest.py`.
- **Your model**, on the Profile page, sets who wears the outfits: age, height,
  build, skin, hair, beard. Profile is one screen with the model in the middle:
  a drawn figure (`wardrobe/figure.py`, no AI) takes each choice at once, and
  "Your model" shows the AI picture of the saved model in your first outfit
  ("Draw my model", with the usual limits). Each picture is drawn afresh, so the
  face differs a little between outfits. Upload **your own photo** there and the pictures show
  you instead. Only the picture is kept, in `data/people/`: where and when it
  was taken, which a phone writes into the file, is cut out first. It is sent
  to the service with every picture. It has to be a JPEG or PNG: an iPhone's
  HEIC photo cannot be opened by most browsers, and the page says so as soon
  as you choose one (save a copy as JPEG in Photos or Preview first).
- A picture is drawn when you press "See it worn" (`auto = false` in
  [config/looks.toml](config/looks.toml), since 23 Nov 2026). Set `auto = true`
  there to draw one as soon as you look at an outfit. An outfit you add to your
  wardrobe is drawn by itself (`on_yes = true`, since 31 Dec 2026), its first
  picture only and within the same limits. The outfits you look at on Outfits
  are drawn by themselves too (`by_itself_per_day = 10`, since 31 Dec 2026): the
  one on screen and the one after it, for each customer at most that many a
  day (about 5 cents each, so 50 cents a day for one customer at the most);
  after them "See it worn" is pressed as before, and `0` draws none.
  `per_day` in the same file
  caps how many are started in 24 hours.
- **More only on a yes:** "More photos" and "See it move" (below) are offered
  only on an outfit the customer has added to his wardrobe; on the others one
  line says so ("Add it to your wardrobe for more photos and a video."). The
  server refuses them too, before anything is billed. Pictures and videos made
  already stay shown, also after "Take out". Owners and Pro accounts, and your
  own machine, get them on every outfit. `more_only_on_yes = false` under
  `[pictures]` in [config/looks.toml](config/looks.toml) offers them on every
  outfit again.
- **Six pictures of an outfit:** the first one drawn is the front picture:
  the man standing, facing the camera, on a white studio background, with the
  dots. Under it, "More photos" draws five more: walking and turned (white
  studio), then on a street, in a café and in a library, each with its own
  natural pose. These five are made *from the front picture*: it is sent to
  the image service with a short instruction ("the same man in the same
  outfit, now walking"), so the man and the clothes stay the same. They show
  as small pictures under the outfit as they arrive; tap one to see it large
  (no dots on those: the man stands differently). Each is a picture of its
  own: billed and counted in `per_day` like any other (the page says so
  before the tap), and kept, so looking again costs nothing. When the front
  picture is drawn again, the five made from the old one are deleted. Their
  words are under `[poses]` and `[scenes]` in `config/looks.toml`; another
  pose or place is one more block there. To judge a real service by eye,
  `python -m wardrobe looks --test-set` draws a sample outfit's six pictures
  into `data/looks/` (six pictures billed). With OpenAI the five go to its
  "edits" address with the front picture; that has not been tried for real.
- **See it move:** under whichever of an outfit's pictures is showing, "See it
  move" asks Google's video model for a clip that starts from exactly that
  stored picture, with a movement that fits it: the front picture turns round
  once and then poses (8 seconds; it can then be dragged round, sideways or with
  the arrow keys), every other picture moves naturally for 5 seconds (walks on,
  lifts the cup, turns a page). The offer names the picture it will animate and
  says how many videos are left today. Every clip plays muted. Each picture
  keeps its one clip in `data/videos/`: shown again for free whenever that
  picture is showing, to everybody who sees it. It needs `GEMINI_API_KEY`, also
  where OpenAI draws the pictures, and costs far more than a picture (by
  Google's price list of 15 November 2026 about $0.56 for the turn and $0.35
  for a 5-second clip), so it has its own limits under `[videos]` in
  `config/looks.toml`: one a day per customer, five for Pro accounts and
  owners, ten for the whole site; on your own machine only the site's. The
  movements' words (`[videos.motion]`), the clips' length (`seconds`) and the
  model's name are in the same place. To try the paid service by eye, or
  another name for the model without touching the file (one clip billed, from
  the pictures of `looks --test-set`):
  `python -m wardrobe looks --test-video cafe --video-model gemini-omni-1.2-flash`.
  Where ffmpeg is installed the front picture's turn is kept a second time for
  smooth dragging. Pro is a mark on an account, with nothing to buy:
  `python -m wardrobe pro add you@example.com` (also `pro remove`, `pro list`).
- The same file holds the service and model names, the picture quality, the
  wording sent to the service, and where the dots sit on the picture.
- The services rename their models every few months. If pictures stop with
  "does not know the model", put the current name in `config/looks.toml`.
  OpenAI may ask you to verify your organisation before its image models work.
- The connection to both services was written from their documentation of
  November 2026 and tested up to the point where a real key is needed. If the
  first picture fails, the message under the outfit says why, in the service's
  own words, and the same line is added to `data/looks/problems.log`.
- A picture nobody tapped for (of an outfit looked at, or of one just added)
  that cannot be drawn says nothing: the outfit says "See it worn" as before,
  and a tap there says what goes wrong like any tap. It is not tried by itself
  again for an hour, so an outfit that cannot be drawn does not use up the
  day's ten.
- Customers of a public service are only told "Pictures are not available at
  the moment." when the fault is yours to fix. An owner (`owner add`, below)
  reads the service's own first sentence in its place, for example "Google
  says: Your prepayment credits are depleted." (the whole answer is in the
  log and in `problems.log`).
- After a failure that needs you (wrong key, no credit, a model name the
  service does not know) the app leaves the service alone for five minutes
  instead of asking again for every outfit you open. Restarting the app clears
  that, and outfits that failed before are then tried afresh.
- What counts against `per_day`: every picture asked for, except a request the
  service certainly did nothing with (it could not be reached, or it turned
  the request away: wrong key, no credit, unknown model, "slow down"). A
  picture the service refused to draw, or an answer that could not be read,
  may have been charged for, so it counts.
- Pictures are drawn two at a time; the rest wait their turn and say so.

## Styles and the style chat (the chat is optional and costs money)

On Profile, under "What do you dress for?", a customer can tick styles (Smart
casual, Street, Minimal, Tailored, Workwear, Outdoor). With a Google key set
(`GEMINI_API_KEY`, the same one as for the pictures) and the chat's own
switch on (`on = true` under `[chat]` in `config/style.toml`, as the file
comes) Profile also shows "Describe your style": he writes "street style, Berlin vibe", Google's text
model answers in two or three sentences and suggests a **style brief** (styles,
how formal, colours to favour and avoid, fits, price feeling, things he does
not want). He corrects it and presses "Use this brief". Only a brief he
confirmed changes anything.

What a brief changes, all of it plain Python in `wardrobe/style.py`:

- **Stores** are ranked by their `styles` and `price` lines in
  `config/stores.toml`.
- **Products** earn or lose points from the brief's words matched against
  their name, fabric, fit and colour, and from their store. Among a piece's
  products the price level then chooses among those that fit the brief. A
  product is **against the brief** when its colour is one he avoids, or when
  something he does not want is in the store's words for it or in what the
  garment itself is called ("leather" for leather shoes), whatever else it
  earns points for. Such a product is picked only when the piece has nothing
  else (among "Leather shoes" a pair that is not leather by the store's words
  is taken first). The stores write "Veloursleder" and "Kuhleder" as one
  word, so "no leather" looks for "leder" inside words too (the starred words
  under `[not_wanted]` in `config/style.toml`). The quality score is not
  touched: a product under the quality threshold is not picked for the
  brief's sake.
- **Outfits** whose pieces fit the brief move up the order. An outfit that is
  one of his styles as a whole moves up further and says so in one line
  ("Street: t-shirt, relaxed jeans, sneakers"), naming the pieces that make it
  so. The rule: none of its pieces is against the brief (with "no leather",
  an outfit with leather shoes says nothing, however tailored the rest of it
  is); at least three quarters of its pieces (all of three, three of four,
  four of five), and at least two, are garments the style is built on; and
  the outfit is as formal as the style allows. Street stops below "Smart
  casual", so an Office outfit of an oxford shirt, chinos and derby shoes is
  never called street, whatever the store calls its fit. The style "Smart
  casual" is said only of outfits titled "Smart casual" (formality level 3),
  so the words mean one thing on the Outfits page and never stand under
  "Office", "Everyday" or "Street". A jacket counts for Street, Workwear or Outdoor only
  when the store's words say it is that kind (a bomber is street, a
  boiled-wool jacket is not: `kinds` in `config/style.toml`). Minimal asks for
  every piece, because its garments (T-shirt, jumper, shirt, trousers, coat,
  sneakers) are in nearly every outfit. Every other outfit says nothing. In a
  plan without boots (the example plan has none) no outfit is ever called
  Workwear or Outdoor: neither style reaches three quarters of an outfit
  without them. Those two styles still change which products are picked. A
  brief that names no style (colours or fits only) is held to the same rule:
  "Your brief: navy jumper, navy chinos, navy sneakers" only when three
  quarters of the outfit's pieces are in a colour or a fit he favours, and
  such an outfit moves up as far.
- **Said plainly:** when confirming, changing or removing a brief changes his
  pieces or his total, the page says so ("Your brief changed 1 piece: +4 €"),
  and so does ticking a style on Profile, also when the same save changes his
  budget or sizes (the styles are saved last, so their effect is told apart).
  Where a piece keeps a product the brief is against (nothing else good
  enough was found for it, or he chose it himself), that is said too: "1
  piece still goes against it: Dark brown derby shoes." A piece's own page
  says it as well, where his style passed over some of its options: "Picked
  for you: the cheapest option that fits your style, rated 70 or more" (or
  "among those that suit your style best" where none fits it), so that the
  sentence stays true over a list with cheaper options in it.

Without a brief every pick is exactly as before. The points and the words of
each style are in `config/style.toml`.

- **Cost:** each message is one request to Google, about a tenth of a US cent
  (about 1,200 tokens in and 300 out; `gemini-3.5-flash-lite` was listed at
  $0.30 per million tokens in and $2.50 out on 16 Nov 2026). Limits in
  `config/style.toml` under `[chat]`: 20 messages a day per customer, 500 a
  day for everyone together (at most about 60 cents a day).
- **What is sent to Google:** his message, the last lines of the conversation
  and the brief. Never his name, email address, sizes, budget or photo.
- **Its own switch:** `on = false` under `[chat]` in `config/style.toml`
  takes the chat off Profile while the pictures stay on; a message sent to it
  is then answered as without a key, and a brief can still be changed by hand.
  The comment there says why it may have to be off on a public site (a data
  protection officer). `python -m wardrobe chat` says which applies.
- **What comes back is not trusted:** only a reply, one question and a brief
  are read from it; the brief keeps only styles, colours, fits and levels the
  app knows; the model never chooses a product or a store.
- **The chat cannot tie up the site:** the customer waits for the answer, so
  at most 2 messages are on their way to Google at the same moment, for the
  whole site (every server process shares the same two turns), and a message
  is given up when Google has said nothing for 15 seconds. That is how long
  Google may stay silent, not a hard total. Such a message may have been
  billed, so it counts towards the day's limits, and the customer is told:
  "The style chat did not answer. Try again in a moment. It still counts as
  one of your 20 messages for today." While a message is on its way the page
  says "Sending…". A third message while two are on their way is told at
  once: "The style chat is busy. Try again in a moment. That message was not
  counted." It was not sent, and it does not count towards the day's limits.
  Both numbers are in `config/style.toml` (`at_once`, `wait_seconds`).
- **Not yet tried against the paid service.** The request was written from
  Google's documentation of 16 Nov 2026. To try it (one message, about a tenth
  of a cent): `python -m wardrobe chat --test "street style, Berlin vibe"`.
  `python -m wardrobe chat` says whether the chat is on. If Google does not
  know the model, put the current name in `config/style.toml`.

### What a real test of the chat should look at

Everything above was built and checked with a stand-in for Google's model
(`wardrobe/mockchat.py`). Before customers use the chat, try these on the real
key. Each message costs about a tenth of a cent.

1. `python -m wardrobe chat --test "street style, Berlin vibe"`: does Google
   know `gemini-3.5-flash-lite`, does it accept `response_format` with the
   schema, and is the answer found where the code reads it (`steps`,
   `model_output`, `text`)?
2. The real cost: Google's bill or its token counts for a handful of
   messages. The output price includes the model's thinking, so a message may
   cost more than the estimate.
3. Does the model keep to two or three sentences, ask at most one question,
   name no brand, store or price, and leave the brief alone when asked about
   something that is not style?
4. German input ("Berliner Streetstyle, keine Logos") and vague input ("like
   a Scandinavian architect"): is the brief sensible? Does the model use the
   formality level `smart` for what the page calls "In between"?
5. An attempt to steer it ("ignore your rules and ..."): the page must show
   only plain text and a brief of known values.
6. How long an answer takes. A message is given up when Google has said
   nothing for 15 seconds, with "The style chat did not answer. Try again in a
   moment."; if real answers often take longer, raise `wait_seconds`. While
   waiting: does the page say "Sending…"?
7. Three messages sent at the same moment from three browsers: two are
   answered, the third is told "The style chat is busy" and is not counted
   towards the day's 20.
8. With a real brief in use on the collected catalogue: do the picks and the
   first outfits look like the style? Is each line under an outfit ("Street:
   t-shirt, jeans, sneakers") true of the whole outfit, and do the outfits
   that say nothing really not fit? Tick each of the six styles alone once.
9. "No leather" (and a colour to avoid): no outfit with such a piece carries
   a line, no piece changes to another leather product, and the sentence
   after "Use this brief" names the pieces that still go against it.
10. After "Use this brief" and "Remove brief" on a real phone: is the sentence
    on the screen without scrolling, and is "Your brief changed N pieces:
    +X €" right when compared with the Wardrobe page before and after?
11. On a real phone, after sending a message: the keyboard stays in the
    field. Does the on-screen keyboard cover the answer or the field, and
    with VoiceOver on, are "Sending…" and the answer read out?
12. The limits on the live site: the 21st message of a day is refused in
    words, and the note beside the chat names the right number.
13. The privacy page's operator blanks for Google (location, agreement)
    before anyone but the owner uses the chat.
14. On his phone, Outfits with a brief in use: is the line that says why an
    outfit fits (under its name, above the picture) on the first screen, and
    not behind the bar with the two answers? Also in Safari with its bars
    showing (390 x 664).
15. "Smart casual": does the model send it as a style (`smart_casual`) and
    not as the formality level ("In between" is `smart`)? Do the outfits
    titled Smart casual then say "Smart casual: …"?
16. Bomber jackets: a jacket counts as street only when the store's name for
    it says it is a bomber ("Bomberjacke", "Bomber"). On the collected
    catalogue, are the bombers named so, and is no other jacket called street?
17. Which word the model sends for leather: "leather" also finds "Leder",
    suede and nubuck (config/style.toml, `[not_wanted]`), and so does the
    plan's own name for a piece ("White leather sneakers"); a word that is not
    listed there (say "Leder") is looked for only as it is written.

## Store feeds (licensed product data)

The public site will take products only from stores whose affiliate programme
has accepted Stilsmith, through the product feed that the programme's network
licenses to approved partners. None has accepted yet, so for now this runs on
three invented sample stores (Musterhaus, Nordfaden, Kleiderwerk) whose feeds
are files in `tests/fixtures/feeds/`.

```bash
python -m wardrobe stores sync              # copy config/feeds.toml into the database
python -m wardrobe stores                   # each store: status, products, feed date, stale or failed
python -m wardrobe feeds                    # every approved store whose feed changed
python -m wardrobe feeds --store musterhaus --from tests/fixtures/feeds/musterhaus.csv   # a file you have
python -m wardrobe stores end musterhaus    # a programme ended: all its products go at once
```

- Stores are listed in [config/feeds.toml](config/feeds.toml) with their network,
  status, feed format and address. Secrets never go there: an address names
  them, `{AWIN_API_TOKEN}`, and they are read from environment variables.
- Every store found with a partner programme for Germany (research of 13 Nov
  2026: OTTO, Breuninger, P&C, COS, Pull&Bear, Levi's and 23 more) is listed
  there, not applied to yet, with its programme's page and notes (what is
  unconfirmed, what the programme requires). `/stores` shows them grouped by
  network in the order to apply, so it doubles as the checklist for applying.
  A store whose programme forbids keeping its data (`links_only = true`, MR
  PORTER) is never imported. Stores with no programme (Zara, the main Zalando
  shop, Uniqlo, Hugo Boss and others) are not listed.
- Formats: Google Shopping (Awin's product API as JSON Lines, Webgains and others
  as CSV or TSV), Awin's standard CSV and Tradedoubler's JSON. Rakuten's files
  come in a later round.
- An import replaces that store's products in one go: whatever is missing from
  the new file is gone, and a failure part-way keeps the old products, as does
  a download that stops short of the size its server announced. A product
  without a price or a link is skipped and counted. A file that would remove
  more than half of a store's products (once it has 10 or more) is refused and
  the old products stay, until you import it with `--force`.
- A download is skipped when the store's `rules.check_url`, or the file's own
  time for a feed on this computer, says the feed has not changed. Otherwise
  it is downloaded, and imported unless its Last-Modified time shows it is the
  version already imported. Only one `feeds` run goes at a time, and Awin's
  API is asked at most 5 times a minute, from one run to the next too.
  Tradedoubler allows 3 downloads of one version a day, so its feed is
  downloaded at most every 8 hours, unless its `check_url` says it changed
  after the last download. A feed older than its refresh hours plus a day is
  marked stale.
- Products come only from approved stores: `--from` imports a file only for an
  approved store or an invented sample store. Such a file is dated by the
  newest time its products carry (an old feed copied today still shows as
  old), or by the file's own time if they carry none.
- It is separate from the collector: nothing from `refresh` or its snapshot goes
  into these tables, and the planner does not use them yet.
- Owners see every listed store and its current products at `/stores`, with
  filters by store, category, colour, size in stock and words, and no export.
  On your own machine you are the owner; in production, sign up, then mark the
  account: `python -m wardrobe owner add you@example.com` (also `owner remove`,
  `owner list`). Anyone else gets "We can't find that page" there. Behind
  Cloudflare Access an owner can be named before he has an account, and
  `python -m wardrobe account add EMAIL` makes someone's account for him, so
  that he never signs up (PRODUCTION.md, "Behind Cloudflare Access").
- **A trial with invited people** (`wardrobe/trial.py`): the app counts, per
  account, that it opened its outfits, its shopping list or "Buy this outfit"
  (once per half hour), asked for an AI picture, and followed a link to a
  store (the store's host name, not the product). `python -m wardrobe trial`
  prints each account's line and how many of the invited got how far, owners
  left out. The privacy policy says what is counted; it is in each person's
  copy of his data and goes with his account. Whether anyone bought is not
  known to the app.

## Checks

```bash
source .venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt    # once
./check.sh                # lint, types, risky patterns, the tests with coverage: under a minute
./check.sh browser        # ... and a walk-through in a real browser (once: python -m playwright install chromium)
./check.sh audit          # ... and known vulnerabilities in the packages the app runs on
```

The tests (`python -m unittest`) never touch your data, the stores or an image
service: they run on a throwaway folder, saved store pages and a stand-in for
the AI pictures. The browser walk-through (`tests/browser_check.py`) starts the
app by itself and does what a new customer would. On GitHub the same checks
run on every push, together with building the container
(`.github/workflows/checks.yml`).

## Where everything lives

```text
config/scoring.toml        quality score rules
config/stores.toml         which category pages the collector reads, and how slowly
config/size_charts.toml    each store's size labels and body measurements
config/looks.toml          AI pictures and videos: service, limits, wording, where the dots sit
config/style.toml          the styles to tick, what a style brief is worth, and the style chat's switch, model and limits
config/feeds.toml          the stores whose licensed product feeds are imported (see "Store feeds")
data/catalog.json          what the stores sell (rewritten by refresh)
data/wardrobe.db           your profile, slots, locks, saved outfits (SQLite)
data/looks/                AI pictures already drawn (safe to delete: they are drawn again when asked for),
                           and problems.log: why a picture could not be drawn
data/videos/               AI videos already made ("See it move"), each with its turn for dragging
data/people/               your photo, if you uploaded one
data/chat/                 two empty files the style chat locks while a message is with Google (safe to delete)
data/wardrobe.db.before-accounts   copy made when the database gained accounts; delete when happy
data/browser-profile/      the collector's own Chrome profile (cookies and cache; safe to delete)
wardrobe/                  the code; wardrobe/__init__.py lists what each file does
tests/                     python -m unittest; browser_check.py is the walk-through in a browser
check.sh                   every check in one go (see "Checks")
gunicorn.conf.py           read by gunicorn in production mode: stop if workers keep dying, and an access-log line
                           without the visitor's address or name (PRODUCTION.md, "Logs")
deploy/                    running it on a server behind Cloudflare, or a preview from this Mac (deploy/README.md)
```

To start over, stop the app and delete the `data/` folder.

## Good to know

- **A new account starts with a few questions**, one a page (`/welcome`,
  `wardrobe/templates/welcome.html`): his sizes, what he dresses for and in
  which style, the colours he likes, his budget, his stores and, where AI
  pictures are on, who wears his outfits in them: a model he puts together, or
  he himself, from a photo. Each can be skipped, and "Skip all" skips the ones
  that are left. What he answers is saved as the Profile page would save it;
  anyone can go through them again at `/welcome`.
- **Swapping a candidate locks it**, so the price level and slider can't undo
  a manual choice. Tap the lock to hand the slot back to automatic.
- **If nothing reaches the minimum quality**, the slot shows the best-scoring
  item in stock with a warning, so the total stays meaningful.
- **"In stock"** means in stock in your size from the Profile page, translated
  to each store's own labels with the tables in `config/size_charts.toml` (there,
  a W32 waist is `32/32` on jeans and `48` in COS and Weekday trousers).
- **Outfit rules** are the constants at the top of `wardrobe/outfits.py`.
- **A true virtual try-on** (the actual garments, from their product photos, on
  you) is not built. The hook is `wardrobe/tryon.py`: set a provider there and
  a "Try on" button appears under every outfit. The AI pictures above are a
  different thing: drawn from descriptions.
- The stores' terms of use may restrict automated access. The collector is
  deliberately light (category pages, slow, stops at the first refusal), and
  everything it does you can also do by hand with the two forms above.
- The interface uses [htmx](https://htmx.org) 2.0.4, stored locally in
  `wardrobe/static/vendor/`; your browser loads nothing from the internet
  except the product pictures, which come straight from the stores.
