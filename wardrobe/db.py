"""Accounts and everyone's decisions, in SQLite (data/wardrobe.db).

Every row of a customer's data carries their `user_id`, and every function
below that touches such rows reads the id from one place: `uid()`, the user of
the current request. There is no way to ask for another user's rows.

    local mode        one implicit user (id 1); no login
    production mode   uid() raises unless a logged-in user was set for the request

Look around with `sqlite3 data/wardrobe.db`:

    SELECT id, email, created_at FROM users;
    SELECT name, category, colour, qty, owned, locked, pick FROM slots WHERE user_id = 1 ORDER BY position;
    SELECT key, value FROM settings WHERE user_id = 1;
    SELECT key, status, last_import_at FROM stores;          -- the store feeds (feeds/)
    SELECT store, name, price, colour, sizes_in_stock FROM products LIMIT 20;
    SELECT u.email, o.added_at FROM owners o JOIN users u ON u.id = o.user_id;   -- who runs Stilsmith (owner.py)
    SELECT email, added_at FROM owners_to_be;       -- named as owners before they have an account (owner.py)
    SELECT u.email, p.added_at FROM pro p JOIN users u ON u.id = p.user_id;      -- Pro accounts (videos.py)
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime

from . import paths, settings

SCHEMA_VERSION = 15
LOCAL_USER_ID = 1

# SQLite 3.51.0 and 3.51.1 can deadlock when threads of one process open and close connections at the same moment,
# which the app does all the time (a connection for each step of a page, the AI pictures drawn in threads of their
# own): every page then waits for ever. 3.51.2 fixed it (2026-01-09, sqlite.org/releaselog/3_51_2.html, "an obscure
# deadlock in the new broken-posix-lock detection logic"). Which SQLite a Python has comes with that Python.
DEADLOCKING_SQLITE = {(3, 51, 0), (3, 51, 1)}


def sqlite_problem(version: tuple[int, ...] = sqlite3.sqlite_version_info) -> str:
    """Why this Python's SQLite may freeze the app, in words to act on, or "" if it will not."""
    if tuple(version[:3]) not in DEADLOCKING_SQLITE:
        return ""
    return (f"This Python uses SQLite {'.'.join(str(n) for n in version[:3])}, which can freeze every page of the app "
            "(a deadlock fixed in SQLite 3.51.2). Use a Python whose SQLite is 3.51.2 or newer, or 3.50 or older: "
            "python3 -c 'import sqlite3; print(sqlite3.sqlite_version)' says which it has.")

SCHEMA = """
CREATE TABLE users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    session_epoch INTEGER NOT NULL DEFAULT 0     -- raised to sign out every device
);
CREATE TABLE settings (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key     TEXT NOT NULL,
    value   TEXT NOT NULL,              -- JSON: profile, mode, threshold, …
    PRIMARY KEY (user_id, key)
);
CREATE TABLE slots (
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    id        TEXT NOT NULL,            -- stable slug, e.g. 'white-tee'
    position  INTEGER NOT NULL,
    name      TEXT NOT NULL,
    category  TEXT NOT NULL,            -- a key from garments.py
    colour    TEXT NOT NULL,            -- a key from colours.py
    keywords  TEXT NOT NULL DEFAULT '',
    qty       INTEGER NOT NULL DEFAULT 1,
    owned     INTEGER NOT NULL DEFAULT 0,   -- 1 = already own, costs nothing
    locked    INTEGER NOT NULL DEFAULT 0,   -- 1 = the price level must not change it
    pick      TEXT,                     -- candidate id, set while locked
    PRIMARY KEY (user_id, id)
);
CREATE TABLE saved_outfits (
    user_id   INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    key       TEXT NOT NULL,            -- fingerprint of the pieces
    saved_at  TEXT NOT NULL,
    label     TEXT NOT NULL,
    pieces    TEXT NOT NULL,            -- JSON snapshot, so a favourite survives a refresh
    sig       TEXT NOT NULL DEFAULT '', -- version 9: which pieces of the plan it combines (see SCHEMA_YES)
    PRIMARY KEY (user_id, key)
);
CREATE TABLE catalogs (                 -- production: each customer's candidates (JSON)
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    updated_at TEXT NOT NULL,
    data       TEXT NOT NULL
);
CREATE TABLE login_attempts (           -- failed logins, to slow down guessing
    email TEXT NOT NULL,
    ip    TEXT NOT NULL,
    at    REAL NOT NULL
);
CREATE INDEX login_attempts_at ON login_attempts (at);
CREATE TABLE signups (ip TEXT NOT NULL, at REAL NOT NULL);
CREATE TABLE reset_tokens (             -- only a hash of each emailed token is kept
    token_hash TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    expires_at REAL NOT NULL
);
"""

# Added in version 3: the AI pictures of outfits (looks.py). Version 4 changed look_requests:
# an entry now outlives its account (with no name on it), so that deleting an account and
# signing up again cannot be used to get round the day's total. Version 14 added its column
# by_itself, version 15 the columns quiet and for_owner of looks (_migrate adds them to tables from before).
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_PICTURES = """
CREATE TABLE IF NOT EXISTS looks (      -- one row per picture, the files are in <data>/looks/
    key        TEXT PRIMARY KEY,        -- fingerprint of what was sent to the image service
    user_id    INTEGER REFERENCES users(id) ON DELETE CASCADE,   -- only for a picture of someone's own photo
    status     TEXT NOT NULL,           -- waiting (its turn) | working | ready | failed
    started_at REAL NOT NULL,
    file       TEXT,                    -- the picture, once there is one
    error      TEXT,                    -- why the last attempt failed
    service    TEXT NOT NULL DEFAULT '',
    quiet      INTEGER NOT NULL DEFAULT 0,   -- 1: nobody tapped for the last attempt (an outfit he looked at, or
                                        -- one he just added), so if it failed nothing is said (looks._view)
    for_owner  TEXT                     -- where `error` tells customers nothing about the inside: what went wrong
                                        -- with the image service, for an owner to read in its place
);
CREATE TABLE IF NOT EXISTS look_requests (   -- when a picture was asked for: the daily limits
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    at      REAL NOT NULL,
    by_itself INTEGER NOT NULL DEFAULT 0     -- 1: of an outfit he looked at, drawn without a tap (so many a day)
);
CREATE INDEX IF NOT EXISTS look_requests_at ON look_requests (at);
"""

# Added in version 5: the store feeds (feeds/). These tables are shared, not per customer: the
# stores whose affiliate programmes may license Stilsmith a product feed, and the products from
# those feeds. A database from version 4 gains them and nothing else changes.
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_FEEDS = """
CREATE TABLE IF NOT EXISTS stores (     -- copied from config/feeds.toml by `python -m wardrobe stores sync`
    key              TEXT PRIMARY KEY,  -- short name for the command line, e.g. 'musterhaus'
    label            TEXT NOT NULL,     -- the store's name as people read it
    network          TEXT,              -- awin | rakuten | tradedoubler | partnerize | daisycon | webgains | impact
    programme_id     TEXT,              -- the store's id in its network, e.g. an Awin advertiser id
    status           TEXT NOT NULL DEFAULT 'none',   -- none | applied | approved | refused | ended
    feed_format      TEXT,              -- google | awin_csv | tradedoubler_json
    feed_location    TEXT,              -- address or file, {NAMES} in it are read from environment variables
    delivery_note    TEXT,              -- shown next to prices later, e.g. 'Versand 4,95 EUR'
    disclaimer       TEXT,              -- text the programme requires next to its name
    rules            TEXT NOT NULL DEFAULT '{}',     -- JSON: refresh hours, delete on exit, images, answers,
                                        -- links only, and for the owner its programme page and notes
    last_feed_update TEXT,              -- when the feed itself last changed
    last_import_at   TEXT,              -- when its products were last imported here
    last_download_at TEXT,              -- when its feed last began to download (Tradedoubler counts downloads)
    last_error       TEXT               -- why the last refresh failed, NULL after one that worked
);
CREATE TABLE IF NOT EXISTS products (   -- one row per product per store, replaced at each import of its feed
    store           TEXT NOT NULL REFERENCES stores(key),
    product_id      TEXT NOT NULL,      -- the feed's id for it (one size or colour of a garment)
    group_id        TEXT,               -- the same garment in other sizes or colours shares this
    name            TEXT NOT NULL,
    brand           TEXT,
    category        TEXT,               -- the feed's own words
    gender          TEXT,               -- the feed's own words
    colour          TEXT,               -- the feed's own words
    colour_key      TEXT,               -- Stilsmith's colour (colours.py), NULL when not recognised
    material        TEXT,               -- the feed's own words
    composition     TEXT NOT NULL DEFAULT '[]',      -- JSON [[fibre, percent], ...] from composition.py
    price           REAL NOT NULL,      -- Google format: the regular price. Awin CSV: search_price, the price now
    sale_price      REAL,               -- a reduced price below `price`, when the feed gives one. The price
                                        -- to show is COALESCE(sale_price, price), and no "was" price
                                        -- until a lawyer has said how one must be shown
    currency        TEXT NOT NULL,
    sizes           TEXT NOT NULL DEFAULT '[]',      -- JSON, every size the feed names (empty: it does not say)
    sizes_in_stock  TEXT NOT NULL DEFAULT '[]',      -- JSON, the sizes it says are in stock (empty: it does not say)
    available       INTEGER,            -- 1 can be bought now, 0 cannot, NULL the feed does not say
    image_url       TEXT,               -- the feed's photo address, exactly as given
    buy_link        TEXT NOT NULL,      -- the tracked link, exactly as given
    feed_updated_at TEXT,               -- the feed's time for this product (or for the whole feed)
    imported_at     TEXT NOT NULL,
    PRIMARY KEY (store, product_id)
);
CREATE INDEX IF NOT EXISTS products_by_group ON products (store, group_id);
"""

# Added in version 6: who runs Stilsmith (owner.py). An owner's account sees the owner's pages, such as
# every store's catalogue at /stores. Marked with `python -m wardrobe owner add EMAIL`, straight in
# the database: no setting and no restart. Deleting the account deletes the mark with it.
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_OWNERS = """
CREATE TABLE IF NOT EXISTS owners (     -- `python -m wardrobe owner add | remove | list`
    user_id  INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL
);
"""


# Added in version 12: an owner named before he has an account (owner.py). Behind Cloudflare Access (access.py),
# `python -m wardrobe owner add EMAIL` for an address without an account is kept here, and the account that address
# makes through Cloudflare's check becomes an owner at once (owner_at_last). A database from before gains this
# table and nothing else changes.
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_OWNERS_TO_BE = """
CREATE TABLE IF NOT EXISTS owners_to_be (   -- `python -m wardrobe owner add EMAIL`, while EMAIL has no account
    email    TEXT PRIMARY KEY,
    added_at TEXT NOT NULL
);
"""


# Added in version 13: what an account did, counted for the owner while a trial runs (trial.py): that it opened its
# outfits, its shopping list or "Buy this outfit", that it asked for an AI picture, and that it followed a link to a
# store, with the store's host name. Nothing else: no page address, no product. The rows go with the account.
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_EVENTS = """
CREATE TABLE IF NOT EXISTS events (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind    TEXT NOT NULL,              -- one of EVENTS
    what    TEXT NOT NULL DEFAULT '',   -- for "store": the store's host name, such as "cos.com"
    at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_user ON events (user_id, kind, at);
"""


# Added in version 8: an outfit's further pictures (walking, turned, on a street …) are made from its front picture
# (looks.py). This says which front picture each was made from, so that they go when it is drawn again. A database
# of version 7 gains this table and nothing else changes: the pictures it has are front pictures.
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_PHOTOS = """
CREATE TABLE IF NOT EXISTS looks_made_from (
    key   TEXT PRIMARY KEY REFERENCES looks(key) ON DELETE CASCADE,   -- the picture that was made
    front TEXT NOT NULL                 -- the file of the front picture it was made from (looks.file)
);
CREATE INDEX IF NOT EXISTS looks_made_from_front ON looks_made_from (front);
"""

# Added in version 7: the AI videos of outfits ("See it move", videos.py), counted apart from the pictures, and the
# accounts marked Pro, which may ask for more videos a day (`python -m wardrobe pro add EMAIL`). A database from
# version 6 gains these tables and nothing else changes.
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_VIDEOS = """
CREATE TABLE IF NOT EXISTS videos (     -- one row per video, the files are in <data>/videos/
    key        TEXT PRIMARY KEY,        -- fingerprint of the picture it starts from and of what Google was told
    picture    TEXT NOT NULL,           -- the file of the AI picture it starts from (looks.file)
    user_id    INTEGER REFERENCES users(id) ON DELETE CASCADE,   -- only for a video of a picture of someone's photo
    status     TEXT NOT NULL,           -- working | ready | failed
    started_at REAL NOT NULL,
    file       TEXT,                    -- the clip, exactly as Google sent it
    turn       TEXT,                    -- its turn with every frame a keyframe, for dragging (NULL without ffmpeg)
    error      TEXT,                    -- why the last attempt failed
    service    TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS videos_picture ON videos (picture);
CREATE TABLE IF NOT EXISTS video_requests (  -- when a video was asked for: the daily limits, apart from the pictures'
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS video_requests_at ON video_requests (at);
CREATE TABLE IF NOT EXISTS pro (        -- `python -m wardrobe pro add | remove | list`
    user_id  INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    added_at TEXT NOT NULL
);
"""


# Added in version 9: the wardrobe is the outfits a customer said yes to (yes.py). A yes is a row of saved_outfits
# (the heart's "Saved" was the same thing), which gains the column `sig`: the ids of the pieces it combines, top to
# bottom, joined by "~". A no ("Not for me") is a row here, and that combination is not offered again.
# Whether a database has had this upgrade is not read from its number: it is read from the database itself, which
# has the column `sig` once it did (_migrate). The style chat was built at the same time on a branch of its own and
# also called its upgrade version 9 there. Joined, this one is version 9 and the chat is version 10 (SCHEMA_CHAT), so
# a database numbered 9 may hold either of the two: one that carries only the chat's table still gets this upgrade,
# once, and one that has had it never gets it twice.
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_YES = """
CREATE TABLE IF NOT EXISTS outfits_declined (
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    sig     TEXT NOT NULL,              -- the pieces combined, as in saved_outfits.sig
    at      TEXT NOT NULL,
    PRIMARY KEY (user_id, sig)
);
"""


# Added in version 10: the style chat (stylechat.py). When a message was sent to the text model, for the daily
# limits, as with the pictures: an entry outlives its account, with no name on it. A database from before gains this
# table and nothing else changes. (On its own branch this was called version 9: a database numbered 9 that already
# has the table keeps it as it is, and one that has only the wardrobe's version 9 gains it.)
# (No semicolons inside the comments: the statements are split on them.)
SCHEMA_CHAT = """
CREATE TABLE IF NOT EXISTS chat_requests (   -- when the style chat was asked: the daily limits
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    at      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS chat_requests_at ON chat_requests (at);
"""


# Version 11 adds no table: it decides the setting "plan_edited" once for the accounts from before it, from the
# setting they had instead ("slots_customised"): see _plan_edited_from_before.


def now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


@contextmanager
def connect():
    paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(paths.DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if _read_only.get():        # a visitor without an account: SQLite itself refuses every write (set_read_only)
        con.execute("PRAGMA query_only = ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


@contextmanager
def exclusive():
    """Like connect(), but holding the write lock from the start: what is read inside cannot
    have changed by the time it is written. Other writers wait their turn (up to ten seconds)."""
    paths.DATA_DIR.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(paths.DB_PATH, timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    if _read_only.get():
        con.execute("PRAGMA query_only = ON")
    try:
        con.execute("BEGIN IMMEDIATE")
        yield con
        con.execute("COMMIT")
    except BaseException:
        if con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def init() -> None:
    """Create the tables, or bring an older database up to date. Safe to call often."""
    with connect() as con:
        version = con.execute("PRAGMA user_version").fetchone()[0]
    if version < SCHEMA_VERSION:
        _migrate()
    if not settings.PRODUCTION:
        ensure_local_user()


def _migrate() -> None:
    """Bring the database up to date. Several server processes may start at the same moment:
    whichever gets the write lock first does the work, and the others then find it done."""
    for attempt in range(100):                         # switching to WAL needs the file to itself for a moment
        try:
            with connect() as con:
                con.execute("PRAGMA journal_mode = WAL")   # readers don't block the writer
                _copy_before_accounts(con)
            break
        except sqlite3.OperationalError:
            if attempt == 99:
                raise
            time.sleep(0.05)
    with exclusive() as con:
        version = con.execute("PRAGMA user_version").fetchone()[0]    # read again, now that nobody else can write
        if version >= SCHEMA_VERSION:
            return
        # Whether the people in this database still need the start version 9 gives them (_wardrobe_from_yes): they
        # do if it holds saved outfits without the column `sig`. Asked of the database, not of its number, and
        # before anything below adds that column.
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        before_yes = "saved_outfits" in tables and "sig" not in {
            row[1] for row in con.execute("PRAGMA table_info(saved_outfits)")}
        if version < 2:                                # a new database, or the single-user layout of version 1
            _add_accounts(con)
        if version == 3:                               # look_requests in its first shape: set it aside
            con.execute("ALTER TABLE look_requests RENAME TO look_requests_v3")
            con.execute("DROP INDEX IF EXISTS look_requests_at")
        for statement in SCHEMA_PICTURES.split(";"):   # safe to repeat
            if statement.strip():
                con.execute(statement)
        if version == 3:
            con.execute("INSERT INTO look_requests (user_id, at) SELECT user_id, at FROM look_requests_v3")
            con.execute("DROP TABLE look_requests_v3")
        # New in version 14: which pictures were drawn without a tap, of an outfit he looked at (looks.request).
        # Every picture counted before was asked for, or drawn as its outfit was added: 0.
        if "by_itself" not in {row[1] for row in con.execute("PRAGMA table_info(look_requests)")}:
            con.execute("ALTER TABLE look_requests ADD COLUMN by_itself INTEGER NOT NULL DEFAULT 0")
        # New in version 15: whether anybody tapped for a picture's last attempt, and what an owner reads where
        # customers are told nothing about the inside (looks._view). Every attempt from before says what it said: 0.
        there = {row[1] for row in con.execute("PRAGMA table_info(looks)")}
        if "quiet" not in there:
            con.execute("ALTER TABLE looks ADD COLUMN quiet INTEGER NOT NULL DEFAULT 0")
        if "for_owner" not in there:
            con.execute("ALTER TABLE looks ADD COLUMN for_owner TEXT")
        for statement in SCHEMA_PHOTOS.split(";"):     # new in version 8, safe to repeat
            if statement.strip():
                con.execute(statement)
        for statement in SCHEMA_FEEDS.split(";"):      # new in version 5, safe to repeat
            if statement.strip():
                con.execute(statement)
        for statement in SCHEMA_OWNERS.split(";"):     # new in version 6, safe to repeat
            if statement.strip():
                con.execute(statement)
        for statement in SCHEMA_VIDEOS.split(";"):     # new in version 7, safe to repeat
            if statement.strip():
                con.execute(statement)
        for statement in SCHEMA_YES.split(";"):        # new in version 9, safe to repeat
            if statement.strip():
                con.execute(statement)
        if before_yes:                                 # once: never again for a database that has had it
            _wardrobe_from_yes(con)
        for statement in SCHEMA_CHAT.split(";"):       # new in version 10, safe to repeat
            if statement.strip():
                con.execute(statement)
        if version < 11:                               # once, as the settings it reads are never written again
            _plan_edited_from_before(con)
        for statement in SCHEMA_OWNERS_TO_BE.split(";"):   # new in version 12, safe to repeat
            if statement.strip():
                con.execute(statement)
        for statement in SCHEMA_EVENTS.split(";"):         # new in version 13, safe to repeat
            if statement.strip():
                con.execute(statement)
        con.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")


def _wardrobe_from_yes(con: sqlite3.Connection) -> None:
    """Version 9, for everyone who was a customer before it: what they had becomes a truthful start (yes.py).
    Run once for a database (_migrate): a second run would put back pieces a customer has taken out since.

    * Every saved outfit is an outfit they said yes to: it gets its `sig` from the pieces it was saved with.
    * Every piece whose product they chose or locked by hand is in their wardrobe on its own account: its id goes
      into their setting "kept_pieces". (Pieces they own are in the wardrobe as they are.)
    * A piece the plan has twice (two white tees) counted twice in what they had. Where it is in their wardrobe
      now it still does: its id goes into their setting "spares", and the piece's card says "One of the 2 is a
      spare", with "Take the spare out" (yes.spare).
    * The setting "wardrobe_news" notes that the pages should say so once (app.py, wardrobe_news).
    * Whoever is on "Best for budget" keeps it as it was fitted: for the whole plan, to the budget shown to him, also
      where that is the budget his account started with (the setting "budget_as_before", selection.build). From now
      on that level waits for a budget the customer gave himself, and would otherwise fall back to the cheapest
      products for him.
    Nothing is deleted: the other pieces of the plan stay what outfits are made from, with the same products.
    """
    columns = {row[1] for row in con.execute("PRAGMA table_info(saved_outfits)")}
    if "sig" not in columns:
        con.execute("ALTER TABLE saved_outfits ADD COLUMN sig TEXT NOT NULL DEFAULT ''")
    for row in con.execute("SELECT user_id, key, pieces FROM saved_outfits WHERE sig = ''").fetchall():
        try:
            pieces = json.loads(row[2])
            sig = "~".join(str(piece["slot_id"]) for piece in pieces)
        except (ValueError, TypeError, KeyError):
            continue                                   # a row that cannot be read stays as it is, shown as saved
        con.execute("UPDATE saved_outfits SET sig = ? WHERE user_id = ? AND key = ?", (sig, row[0], row[1]))
    put = ("INSERT INTO settings (user_id, key, value) VALUES (?, ?, ?) "
           "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value")
    for (user_id,) in con.execute("SELECT DISTINCT user_id FROM slots").fetchall():
        kept = [r[0] for r in con.execute(
            "SELECT id FROM slots WHERE user_id = ? AND locked = 1 AND pick IS NOT NULL AND owned = 0 "
            "ORDER BY position", (user_id,))]
        worn = {slot_id for (sig,) in con.execute("SELECT sig FROM saved_outfits WHERE user_id = ?", (user_id,))
                for slot_id in sig.split("~")}
        spares = [r[0] for r in con.execute(
            "SELECT id FROM slots WHERE user_id = ? AND qty > 1 AND owned = 0 ORDER BY position", (user_id,))
            if r[0] in worn or r[0] in kept]
        con.execute(put, (user_id, "kept_pieces", json.dumps(kept)))
        con.execute(put, (user_id, "spares", json.dumps(spares)))
        con.execute(put, (user_id, "wardrobe_news", json.dumps(True)))
        level = con.execute("SELECT value FROM settings WHERE user_id = ? AND key = 'mode'", (user_id,)).fetchone()
        if level and level[0] == json.dumps("budget"):
            con.execute(put, (user_id, "budget_as_before", json.dumps(True)))


def _plan_edited_from_before(con: sqlite3.Connection) -> None:
    """Version 11: every account from before the setting "plan_edited" gets it, decided once from the one setting
    such an account has instead, "slots_customised". That was set by any change made by hand (a piece added,
    renamed, recoloured or removed, and also a product locked or chosen) and cleared by "Start over from my profile".
    Until now it was worked out on the account's next Profile save, by comparing his plan with the plan his answers
    propose (capsule.propose). Since the plan follows the budget (config/budget.toml) that comparison can no longer
    tell an old plan apart from an edited one, so it is decided here, and a plan is never rebuilt without asking:
      * "slots_customised" false: the plan is the one proposed and was not changed since: not edited.
      * true: edited, or only a product locked or chosen, which can no longer be told apart: counted as edited.
        So is a value that cannot be read. (The plan stays; "Start over from my profile" rebuilds it.)
      * An account with neither setting is left as it is, not edited: every change of a piece wrote one of the two.
    """
    put = ("INSERT INTO settings (user_id, key, value) VALUES (?, ?, ?) "
           "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value")
    before = con.execute("SELECT user_id, value FROM settings WHERE key = 'slots_customised' AND user_id NOT IN "
                         "(SELECT user_id FROM settings WHERE key = 'plan_edited')").fetchall()
    for user_id, value in before:
        try:
            customised = json.loads(value)
        except (TypeError, ValueError):
            customised = None                          # cannot be read: cannot tell
        con.execute(put, (user_id, "plan_edited", json.dumps(customised is not False)))


def _copy_before_accounts(con: sqlite3.Connection) -> None:
    """Keep an untouched copy of a database from before accounts existed (the single-user layout)."""
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if "users" not in tables and any(t in tables for t in ("settings", "slots", "saved_outfits")):
        backup = paths.DB_PATH.with_name(paths.DB_PATH.name + ".before-accounts")
        if not backup.exists():
            con.execute("VACUUM INTO ?", (str(backup),))


def _add_accounts(con: sqlite3.Connection) -> None:
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    old = [t for t in ("settings", "slots", "saved_outfits") if t in tables]   # the single-user layout
    for table in old:
        con.execute(f"ALTER TABLE {table} RENAME TO {table}_v1")
    for statement in SCHEMA.split(";"):
        if statement.strip():
            con.execute(statement)
    if old:   # everything that existed belonged to the one local user
        con.execute("INSERT INTO users (id, email, password_hash, created_at) VALUES (?, ?, '', ?)",
                    (LOCAL_USER_ID, "local@localhost", now_iso()))
        if "settings" in old:
            con.execute("INSERT INTO settings SELECT ?, key, value FROM settings_v1", (LOCAL_USER_ID,))
        if "slots" in old:
            con.execute("INSERT INTO slots SELECT ?, id, position, name, category, colour, keywords, "
                        "qty, owned, locked, pick FROM slots_v1", (LOCAL_USER_ID,))
        if "saved_outfits" in old:
            con.execute("INSERT INTO saved_outfits (user_id, key, saved_at, label, pieces) "
                        "SELECT ?, key, saved_at, label, pieces FROM saved_outfits_v1", (LOCAL_USER_ID,))
        for table in old:
            con.execute(f"DROP TABLE {table}_v1")


# ── whose data: the user of the current request ───────────────────────────────

_current: ContextVar[int | None] = ContextVar("capsule_user", default=None)


def uid() -> int:
    user_id = _current.get()
    if user_id is not None:
        return user_id
    if settings.PRODUCTION:
        raise RuntimeError("No user is signed in for this request.")   # fail closed
    return LOCAL_USER_ID


def set_user(user_id: int | None):
    return _current.set(user_id)


def reset_user(token) -> None:
    _current.reset(token)


# A visitor without an account looks at the example wardrobe (guests.py) through the same functions as a customer,
# but may change nothing: while this is set, every connection is opened with SQLite's "query_only", so any write
# (INSERT, UPDATE, DELETE) fails with an error instead of changing the example every visitor sees.
_read_only: ContextVar[bool] = ContextVar("capsule_read_only", default=False)


def set_read_only(on: bool = True):
    """Make the rest of this request read-only (or not). Returns the token for reset_read_only."""
    return _read_only.set(on)


def reset_read_only(token) -> None:
    _read_only.reset(token)


def is_read_only() -> bool:
    return _read_only.get()


@contextmanager
def as_user(user_id: int):
    """Run a block as one user (used by tests and command-line tools)."""
    token = _current.set(user_id)
    try:
        yield
    finally:
        _current.reset(token)


def ensure_local_user() -> None:
    with connect() as con:
        con.execute("INSERT OR IGNORE INTO users (id, email, password_hash, created_at) VALUES (?, ?, '', ?)",
                    (LOCAL_USER_ID, "local@localhost", now_iso()))


# ── accounts ──────────────────────────────────────────────────────────────────

def create_user(email: str, password_hash: str) -> int | None:
    """The new user's id, or None if the address is already registered."""
    try:
        with connect() as con:
            cur = con.execute("INSERT INTO users (email, password_hash, created_at) VALUES (?, ?, ?)",
                              (email, password_hash, now_iso()))
            return cur.lastrowid
    except sqlite3.IntegrityError:
        return None


def internal_account(email: str, make: bool = False) -> int | None:
    """The id of an account Stilsmith keeps for itself (the example wardrobe that visitors look through: guests.py),
    or None. `make`: create it first if it is not there. It has no password, so nobody can log in to it or ask for a
    reset link. An address that belongs to an account with a password is a customer's: then None, never his id."""
    with connect() as con:
        row = con.execute("SELECT id, password_hash FROM users WHERE email = ?", (email,)).fetchone()
        if row is None and make:        # (asked first: a start-up that finds it there writes nothing at all)
            con.execute("INSERT OR IGNORE INTO users (email, password_hash, created_at) VALUES (?, '', ?)",
                        (email, now_iso()))
            row = con.execute("SELECT id, password_hash FROM users WHERE email = ?", (email,)).fetchone()
    return row["id"] if row and not row["password_hash"] else None


def get_user(user_id: int) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def get_user_by_email(email: str) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
    return dict(row) if row else None


def set_password(user_id: int, password_hash: str) -> None:
    """Change the password and sign the account out everywhere."""
    with connect() as con:
        con.execute("UPDATE users SET password_hash = ?, session_epoch = session_epoch + 1 WHERE id = ?",
                    (password_hash, user_id))
        con.execute("DELETE FROM reset_tokens WHERE user_id = ?", (user_id,))


def delete_user(user_id: int) -> None:
    """Remove the account and, through the foreign keys, every row that belongs to it."""
    with connect() as con:
        email = con.execute("SELECT email FROM users WHERE id = ?", (user_id,)).fetchone()
        con.execute("DELETE FROM users WHERE id = ?", (user_id,))
        if email:
            con.execute("DELETE FROM login_attempts WHERE email = ?", (email["email"],))


# ── owners: the accounts that run Stilsmith (owner.py) ────────────────────────

def add_owner(email: str) -> str:
    """Mark the account with this address as an owner. Returns 'added', 'already' or 'no account'."""
    with connect() as con:
        user = con.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if user is None:
            return "no account"
        cur = con.execute("INSERT OR IGNORE INTO owners (user_id, added_at) VALUES (?, ?)", (user["id"], now_iso()))
    return "added" if cur.rowcount == 1 else "already"


def remove_owner(email: str) -> bool:
    """The account with this address is no longer an owner. False if it was not one."""
    with connect() as con:
        cur = con.execute("DELETE FROM owners WHERE user_id = (SELECT id FROM users WHERE email = ?)", (email,))
    return cur.rowcount == 1


def list_owners() -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT u.email, o.added_at FROM owners o JOIN users u ON u.id = o.user_id "
                           "ORDER BY u.email").fetchall()
    return [dict(r) for r in rows]


def is_owner(user_id: int) -> bool:
    with connect() as con:
        return con.execute("SELECT 1 FROM owners WHERE user_id = ?", (user_id,)).fetchone() is not None


def expect_owner(email: str) -> bool:
    """Note that this address, which has no account yet, is to be an owner (owner_at_last makes it one).
    False if it was noted already."""
    with connect() as con:
        cur = con.execute("INSERT OR IGNORE INTO owners_to_be (email, added_at) VALUES (?, ?)", (email, now_iso()))
    return cur.rowcount == 1


def owner_at_last(user_id: int, email: str) -> bool:
    """The account just made for this address becomes an owner if the address was noted for it (expect_owner), and
    the note goes. Only for an account that nothing but Cloudflare's check of that very address opens: one made with
    the one button under that check (auth.checked), or made for him by the owner (owner.py, `account add`). The
    sign-up form checks no address, so an account made there never takes a note up. True if it became one."""
    with connect() as con:
        if con.execute("DELETE FROM owners_to_be WHERE email = ?", (email,)).rowcount != 1:
            return False
        con.execute("INSERT OR IGNORE INTO owners (user_id, added_at) VALUES (?, ?)", (user_id, now_iso()))
    return True


def forget_owner_to_be(email: str) -> bool:
    """This address is no longer to become an owner. False if it was not noted."""
    with connect() as con:
        return con.execute("DELETE FROM owners_to_be WHERE email = ?", (email,)).rowcount == 1


def owners_to_be() -> list[dict]:
    with connect() as con:
        return [dict(r) for r in con.execute("SELECT email, added_at FROM owners_to_be ORDER BY email")]


def accounts_with(password_hash: str) -> list[dict]:
    """The accounts that hold exactly this in place of a password's hash (access.NO_PASSWORD: the accounts that
    Cloudflare's check opens), with whether each has been opened yet: its plan is made at its first page."""
    with connect() as con:
        rows = con.execute(
            "SELECT u.email, u.created_at, EXISTS (SELECT 1 FROM settings s WHERE s.user_id = u.id "
            "AND s.key = 'slots_initialised') AS opened FROM users u WHERE u.password_hash = ? ORDER BY u.email",
            (password_hash,)).fetchall()
    return [dict(r) for r in rows]


def export_user() -> dict:
    """Everything stored about the current user, as plain data (their GDPR copy)."""
    user_id = uid()
    with connect() as con:
        user = con.execute("SELECT email, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
        prefs = con.execute("SELECT key, value FROM settings WHERE user_id = ?", (user_id,)).fetchall()
        catalogue = con.execute("SELECT data FROM catalogs WHERE user_id = ?", (user_id,)).fetchone()
        asked = con.execute("SELECT at, by_itself FROM look_requests WHERE user_id = ? ORDER BY at",
                            (user_id,)).fetchall()
        owner = con.execute("SELECT added_at FROM owners WHERE user_id = ?", (user_id,)).fetchone()
        videos = con.execute("SELECT at FROM video_requests WHERE user_id = ? ORDER BY at", (user_id,)).fetchall()
        pro = con.execute("SELECT added_at FROM pro WHERE user_id = ?", (user_id,)).fetchone()
        chats = con.execute("SELECT at FROM chat_requests WHERE user_id = ? ORDER BY at", (user_id,)).fetchall()
        did = con.execute("SELECT kind, what, at FROM events WHERE user_id = ? ORDER BY at", (user_id,)).fetchall()
    account = dict(user) if user else {}
    if owner:       # only on the copy of someone who runs Stilsmith (owner.py)
        account["owner_since"] = owner["added_at"]
    if pro:         # only on the copy of a Pro account (videos.py)
        account["pro_since"] = pro["added_at"]
    return {
        "account": account,
        "settings": {r["key"]: json.loads(r["value"]) for r in prefs},
        "slots": list_slots(),
        "saved_outfits": list_saved(),
        "outfits_you_said_no_to": sorted(declined_sigs()),
        "items_you_added": [c for c in json.loads(catalogue["data"]).get("candidates", [])
                            if c.get("source") == "manual" or c.get("manual")] if catalogue else [],
        "ai_pictures_asked_for_at": [datetime.fromtimestamp(r["at"]).astimezone().isoformat(timespec="seconds")
                                     for r in asked if not r["by_itself"]],
        # … and the ones drawn without a tap, of an outfit he looked at (config/looks.toml, by_itself_per_day).
        "ai_pictures_drawn_by_themselves_at": [
            datetime.fromtimestamp(r["at"]).astimezone().isoformat(timespec="seconds") for r in asked if r["by_itself"]],
        "ai_videos_asked_for_at": [datetime.fromtimestamp(r["at"]).astimezone().isoformat(timespec="seconds")
                                   for r in videos],
        "style_chat_asked_at": [datetime.fromtimestamp(r["at"]).astimezone().isoformat(timespec="seconds")
                                for r in chats],
        "what_you_opened": [{"what": r["kind"], **({"store": r["what"]} if r["what"] else {}),
                             "at": datetime.fromtimestamp(r["at"]).astimezone().isoformat(timespec="seconds")}
                            for r in did],
    }


# ── what an account did, for the owner's count of a trial (trial.py) ──────────

EVENTS = ("outfits", "list", "buy", "picture", "store")
SITTING = 30 * 60       # seconds: a page opened again within this long is the same sitting, counted once


def note_event(kind: str, what: str = "", once_in: float = 0) -> None:
    """Count that the current user did this (one of EVENTS). `once_in`: not again within so many seconds (a page
    that is opened over and over in one sitting). A visitor without an account is not counted: nothing is written
    for him (set_read_only)."""
    if kind not in EVENTS:
        raise ValueError(f"not an event: {kind!r}")
    if is_read_only():
        return
    user_id, now = uid(), time.time()
    with exclusive() as con:
        if once_in and con.execute("SELECT 1 FROM events WHERE user_id = ? AND kind = ? AND at > ? LIMIT 1",
                                   (user_id, kind, now - once_in)).fetchone():
            return
        con.execute("INSERT INTO events (user_id, kind, what, at) VALUES (?, ?, ?, ?)", (user_id, kind, what, now))


def trial_accounts() -> list[dict]:
    """Every customer's account (not Stilsmith's own, internal_account) with what it did: whether it is an owner's,
    whether it was opened (its plan is made at its first page), how many outfits it said yes to, and its events
    oldest first as (kind, what, at)."""
    with connect() as con:
        users = con.execute(
            "SELECT u.id, u.email, u.created_at, "
            "EXISTS (SELECT 1 FROM owners o WHERE o.user_id = u.id) AS owner, "
            "EXISTS (SELECT 1 FROM settings s WHERE s.user_id = u.id AND s.key = 'slots_initialised') AS opened, "
            "(SELECT COUNT(*) FROM saved_outfits y WHERE y.user_id = u.id) AS yes "
            "FROM users u WHERE u.password_hash != '' ORDER BY u.created_at, u.id").fetchall()
        did = con.execute("SELECT user_id, kind, what, at FROM events ORDER BY at").fetchall()
    accounts = {u["id"]: {**dict(u), "events": []} for u in users}
    for row in did:
        if row["user_id"] in accounts:
            accounts[row["user_id"]]["events"].append((row["kind"], row["what"], row["at"]))
    return list(accounts.values())


# ── slowing down password guessing ────────────────────────────────────────────

def note_failed_login(email: str, ip: str) -> None:
    with connect() as con:
        con.execute("INSERT INTO login_attempts (email, ip, at) VALUES (?, ?, ?)", (email, ip, time.time()))
        con.execute("DELETE FROM login_attempts WHERE at < ?", (time.time() - 24 * 3600,))


def failed_logins(email: str, ip: str, window: float) -> tuple[int, int]:
    """(failures for this address, failures from this network address) inside the window."""
    since = time.time() - window
    with connect() as con:
        by_email = con.execute("SELECT COUNT(*) FROM login_attempts WHERE email = ? AND at > ?",
                               (email, since)).fetchone()[0]
        by_ip = con.execute("SELECT COUNT(*) FROM login_attempts WHERE ip = ? AND at > ?",
                            (ip, since)).fetchone()[0]
    return by_email, by_ip


def clear_failed_logins(email: str) -> None:
    with connect() as con:
        con.execute("DELETE FROM login_attempts WHERE email = ?", (email,))


def note_signup(ip: str) -> int:
    """Record a sign-up from this address; returns how many it made in the last hour."""
    now = time.time()
    with connect() as con:
        con.execute("DELETE FROM signups WHERE at < ?", (now - 3600,))
        con.execute("INSERT INTO signups (ip, at) VALUES (?, ?)", (ip, now))
        return con.execute("SELECT COUNT(*) FROM signups WHERE ip = ?", (ip,)).fetchone()[0]


# ── password reset tokens ─────────────────────────────────────────────────────

def _hash_token(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def add_reset_token(user_id: int, token: str, minutes: int) -> None:
    with connect() as con:
        con.execute("DELETE FROM reset_tokens WHERE user_id = ? OR expires_at < ?", (user_id, time.time()))
        con.execute("INSERT INTO reset_tokens (token_hash, user_id, expires_at) VALUES (?, ?, ?)",
                    (_hash_token(token), user_id, time.time() + minutes * 60))


def reset_token_user(token: str) -> int | None:
    """The user a still-valid reset token belongs to."""
    with connect() as con:
        row = con.execute("SELECT user_id FROM reset_tokens WHERE token_hash = ? AND expires_at > ?",
                          (_hash_token(token), time.time())).fetchone()
    return row["user_id"] if row else None


# ── settings ──────────────────────────────────────────────────────────────────

def get_setting(key: str, default=None):
    with connect() as con:
        row = con.execute("SELECT value FROM settings WHERE user_id = ? AND key = ?", (uid(), key)).fetchone()
    return json.loads(row["value"]) if row else default


def set_setting(key: str, value) -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO settings (user_id, key, value) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value",
            (uid(), key, json.dumps(value)),
        )


def delete_setting(key: str) -> None:
    """Forget a setting altogether: its row goes, so nothing is kept of it and get_setting gives the default."""
    with connect() as con:
        con.execute("DELETE FROM settings WHERE user_id = ? AND key = ?", (uid(), key))


# ── slots ─────────────────────────────────────────────────────────────────────

def _slot(row: sqlite3.Row) -> dict:
    d = dict(row)
    d.pop("user_id", None)
    d["owned"] = bool(d["owned"])
    d["locked"] = bool(d["locked"])
    return d


def list_slots() -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT * FROM slots WHERE user_id = ? ORDER BY position, name", (uid(),)).fetchall()
    return [_slot(r) for r in rows]


def get_slot(slot_id: str) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT * FROM slots WHERE user_id = ? AND id = ?", (uid(), slot_id)).fetchone()
    return _slot(row) if row else None


def replace_slots(slots: list[dict]) -> None:
    """Swap in a whole new slot list: a fresh proposal, or one rebuilt from the profile that keeps
    the products picked by hand (their pick and lock are written too)."""
    user_id = uid()
    with connect() as con:
        con.execute("DELETE FROM slots WHERE user_id = ?", (user_id,))
        for i, s in enumerate(slots):
            locked = bool(s.get("locked") and s.get("pick"))
            con.execute(
                "INSERT INTO slots (user_id, id, position, name, category, colour, keywords, qty, owned, locked, pick) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (user_id, s["id"], i, s["name"], s["category"], s["colour"], s.get("keywords", ""),
                 int(s.get("qty", 1)), int(bool(s.get("owned"))), int(locked), s["pick"] if locked else None),
            )


def add_slot(slot: dict) -> None:
    user_id = uid()
    with connect() as con:
        pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM slots WHERE user_id = ?",
                          (user_id,)).fetchone()[0]
        con.execute(
            "INSERT INTO slots (user_id, id, position, name, category, colour, keywords, qty) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id, slot["id"], pos, slot["name"], slot["category"], slot["colour"],
             slot.get("keywords", ""), int(slot.get("qty", 1))),
        )


def update_slot(slot_id: str, **fields) -> None:
    allowed = {"name", "category", "colour", "keywords", "qty", "owned", "locked", "pick", "position"}
    cols = [k for k in fields if k in allowed]
    if not cols:
        return
    values = [int(fields[k]) if isinstance(fields[k], bool) else fields[k] for k in cols]
    # The column names in the statement come from the fixed list above, never from the request.
    statement = f"UPDATE slots SET {', '.join(c + ' = ?' for c in cols)} WHERE user_id = ? AND id = ?"  # nosec
    with connect() as con:
        con.execute(statement, (*values, uid(), slot_id))


def delete_slot(slot_id: str) -> None:
    with connect() as con:
        con.execute("DELETE FROM slots WHERE user_id = ? AND id = ?", (uid(), slot_id))


# ── saved outfits ─────────────────────────────────────────────────────────────

def list_saved() -> list[dict]:
    """The outfits the customer said yes to, newest first: the pieces as they were then, and `sig`, which pieces of
    the plan it combines ("" only for a row that could not be read when version 9 arrived)."""
    with connect() as con:
        rows = con.execute("SELECT key, saved_at, label, pieces, sig FROM saved_outfits WHERE user_id = ? "
                           "ORDER BY saved_at DESC", (uid(),)).fetchall()
    return [{**dict(r), "pieces": json.loads(r["pieces"])} for r in rows]


def yes_sigs() -> list[str]:
    """Which pieces each outfit he said yes to combines ("coat~tee~jeans~sneakers"), one for each outfit, newest
    first. (The same combination is there twice only for someone who saved it twice before version 9, with
    different products: those are two outfits under My outfits, and are counted as two everywhere.)"""
    with connect() as con:
        rows = con.execute("SELECT sig FROM saved_outfits WHERE user_id = ? AND sig != '' ORDER BY saved_at DESC, key",
                           (uid(),))
        return [r["sig"] for r in rows]


def count_saved() -> int:
    """How many outfits he said yes to: what the "My outfits" chip, the bar and the Wardrobe page all say."""
    with connect() as con:
        return con.execute("SELECT COUNT(*) FROM saved_outfits WHERE user_id = ?", (uid(),)).fetchone()[0]


def saved_keys() -> set[str]:
    with connect() as con:
        return {r["key"] for r in con.execute("SELECT key FROM saved_outfits WHERE user_id = ?", (uid(),))}


def save_outfit(key: str, saved_at: str, label: str, pieces: list[dict], sig: str | None = None) -> None:
    """Say yes to an outfit. Without `sig` it is read from the pieces, top to bottom."""
    if sig is None:
        sig = "~".join(str(piece.get("slot_id", "")) for piece in pieces)
    with connect() as con:
        con.execute(
            "INSERT INTO saved_outfits (user_id, key, saved_at, label, pieces, sig) VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(user_id, key) DO UPDATE SET saved_at = excluded.saved_at, label = excluded.label, "
            "pieces = excluded.pieces, sig = excluded.sig",
            (uid(), key, saved_at, label, json.dumps(pieces, ensure_ascii=False), sig),
        )


def unsave_outfit(key: str) -> None:
    with connect() as con:
        con.execute("DELETE FROM saved_outfits WHERE user_id = ? AND key = ?", (uid(), key))


# ── outfits answered with "Not for me" ───────────────────────────────────────

def declined_sigs() -> set[str]:
    with connect() as con:
        return {r["sig"] for r in con.execute("SELECT sig FROM outfits_declined WHERE user_id = ?", (uid(),))}


def decline_outfit(sig: str) -> None:
    with connect() as con:
        con.execute("INSERT OR IGNORE INTO outfits_declined (user_id, sig, at) VALUES (?, ?, ?)",
                    (uid(), sig, now_iso()))


def undecline_outfit(sig: str | None = None) -> int:
    """Offer one combination again, or with no `sig` all of them. Returns how many."""
    with connect() as con:
        if sig is None:
            return con.execute("DELETE FROM outfits_declined WHERE user_id = ?", (uid(),)).rowcount
        return con.execute("DELETE FROM outfits_declined WHERE user_id = ? AND sig = ?", (uid(), sig)).rowcount


# ── each customer's catalogue (production) ────────────────────────────────────

def get_catalog() -> dict | None:
    with connect() as con:
        row = con.execute("SELECT data FROM catalogs WHERE user_id = ?", (uid(),)).fetchone()
    return json.loads(row["data"]) if row else None


def put_catalog(data: dict) -> None:
    with connect() as con:
        con.execute(
            "INSERT INTO catalogs (user_id, updated_at, data) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO UPDATE SET updated_at = excluded.updated_at, data = excluded.data",
            (uid(), now_iso(), json.dumps(data, ensure_ascii=False)),
        )


# ── AI pictures of outfits (looks.py) ─────────────────────────────────────────
# The pictures are not scoped by uid(): one drawn from product descriptions alone
# is the same for everybody, so everybody shares it. One drawn from a person's own
# photo carries that person's user_id; looks.py shows it to nobody else.

def look_rows(keys: list[str]) -> dict[str, dict]:
    if not keys:
        return {}
    marks = ", ".join("?" * len(keys))        # only question marks go into the statement
    statement = f"SELECT * FROM looks WHERE key IN ({marks})"  # nosec
    with connect() as con:
        rows = con.execute(statement, keys).fetchall()
    return {r["key"]: dict(r) for r in rows}


def look_made_from(key: str) -> str | None:
    """The file of the front picture a picture was made from, or None for a front picture (videos.shot_of)."""
    with connect() as con:
        row = con.execute("SELECT front FROM looks_made_from WHERE key = ?", (key,)).fetchone()
    return row["front"] if row else None


def start_look(key: str, service: str, stale_before: float, waiting_before: float,
               again: bool = False, owner: int | None = None, made_from: str | None = None,
               quiet: bool = False) -> bool:
    """Claim the drawing of one picture. True for exactly one caller: a new picture, another try
    after a failure or after an attempt that died (drawing since before `stale_before`, or waiting
    its turn since before `waiting_before`), or with `again` a fresh version of a finished one.
    `made_from`: the file of the front picture it is made from (looks.py), for one of an outfit's further pictures.
    `quiet`: nobody tapped for this attempt, so if it fails nothing is said. Written with every attempt, as is
    what the one before left to say: a tap after a quiet failure says what went wrong, and the other way round."""
    now = time.time()
    with connect() as con:
        cur = con.execute("INSERT OR IGNORE INTO looks (key, user_id, status, started_at, service, quiet) "
                          "VALUES (?, ?, 'waiting', ?, ?, ?)", (key, owner, now, service, int(quiet)))
        if cur.rowcount == 1:
            if made_from:
                con.execute("INSERT OR REPLACE INTO looks_made_from (key, front) VALUES (?, ?)", (key, made_from))
            return True
        cur = con.execute(
            "UPDATE looks SET status = 'waiting', started_at = ?, error = NULL, for_owner = NULL, quiet = ?, "
            "service = ? WHERE key = ? AND "
            "(status = 'failed' OR (status = 'working' AND started_at < ?) "
            " OR (status = 'waiting' AND started_at < ?) OR (status = 'ready' AND ?))",
            (now, int(quiet), service, key, stale_before, waiting_before, int(again)))
        return cur.rowcount == 1


def touch_look(key: str) -> bool:
    """Its turn has come: the drawing starts now. False if it is no longer wanted (the row is
    gone with its account, or somebody started it afresh in the meantime)."""
    with connect() as con:
        cur = con.execute("UPDATE looks SET status = 'working', started_at = ? WHERE key = ? AND status = 'waiting'",
                          (time.time(), key))
        return cur.rowcount == 1


def finish_look(key: str, file: str) -> str | None:
    """Record the finished picture. Returns the file it replaces, if any; LookupError if the row is gone."""
    with exclusive() as con:
        row = con.execute("SELECT file FROM looks WHERE key = ?", (key,)).fetchone()
        if row is None:
            raise LookupError(key)
        con.execute("UPDATE looks SET status = 'ready', file = ?, error = NULL, for_owner = NULL WHERE key = ?",
                    (file, key))
    return row["file"]


def fail_look(key: str, error: str, for_owner: str | None = None) -> None:
    """The attempt failed. A picture that existed before the attempt stays. `for_owner`: what an owner reads in
    place of `error`, where that tells customers nothing about the inside (looks._view)."""
    with connect() as con:
        con.execute("UPDATE looks SET status = CASE WHEN file IS NULL THEN 'failed' ELSE 'ready' END, error = ?, "
                    "for_owner = ? WHERE key = ?", (error, for_owner, key))


def drop_personal_looks(user_id: int) -> list[str]:
    """Forget the pictures drawn from this user's photo. Returns their files, for deleting."""
    with exclusive() as con:
        files = [r["file"] for r in con.execute("SELECT file FROM looks WHERE user_id = ? AND file IS NOT NULL",
                                                (user_id,))]
        con.execute("DELETE FROM looks WHERE user_id = ?", (user_id,))
    return files


def drop_looks_made_from(file: str) -> list[str]:
    """Forget the pictures made from a front picture that is gone (drawn again). Returns their files, for deleting."""
    with exclusive() as con:
        files = [r["file"] for r in con.execute(
            "SELECT file FROM looks WHERE file IS NOT NULL AND key IN (SELECT key FROM looks_made_from WHERE front = ?)",
            (file,))]
        con.execute("DELETE FROM looks WHERE key IN (SELECT key FROM looks_made_from WHERE front = ?)", (file,))
        con.execute("DELETE FROM looks_made_from WHERE front = ?", (file,))
    return files


def take_look_ticket(since: float, per_day: int, per_user: int | None,
                     by_itself: tuple[float, int] | None = None) -> tuple[int, str]:
    """Count one picture for the current user, if the limits leave room for it.

    Returns (ticket, "") when it was counted, or (0, "mine") / (0, "all") naming the limit that
    is used up: `per_user` for this user (None: no such limit), `per_day` for everyone together.
    Looking and counting happen in one step, so requests arriving together cannot all slip under.

    `by_itself`: the picture is drawn without a tap, of an outfit he is looking at. He has only so many of those
    a day: (since when today's are counted, how many). With them used up nothing is counted: (0, "itself").
    A ticket taken this way is marked, and so counts among them until it is given back (drop_look_request).
    """
    return _take_ticket("look_requests", since, per_day, per_user, by_itself)


# The statements of _take_ticket for the pictures' count and the videos', written out: nothing is put together.
_TICKETS = {
    "look_requests": ("DELETE FROM look_requests WHERE at < ?",
                      "SELECT COUNT(*) FROM look_requests WHERE user_id = ? AND at > ?",
                      "SELECT COUNT(*) FROM look_requests WHERE at > ?",
                      "INSERT INTO look_requests (user_id, at) VALUES (?, ?)"),
    "video_requests": ("DELETE FROM video_requests WHERE at < ?",
                       "SELECT COUNT(*) FROM video_requests WHERE user_id = ? AND at > ?",
                       "SELECT COUNT(*) FROM video_requests WHERE at > ?",
                       "INSERT INTO video_requests (user_id, at) VALUES (?, ?)"),
    "chat_requests": ("DELETE FROM chat_requests WHERE at < ?",
                      "SELECT COUNT(*) FROM chat_requests WHERE user_id = ? AND at > ?",
                      "SELECT COUNT(*) FROM chat_requests WHERE at > ?",
                      "INSERT INTO chat_requests (user_id, at) VALUES (?, ?)"),
}


def _take_ticket(table: str, since: float, per_day: int, per_user: int | None,
                 by_itself: tuple[float, int] | None = None) -> tuple[int, str]:
    """take_look_ticket, for the pictures' count (look_requests) or the videos' (video_requests). `by_itself`:
    for pictures only."""
    forget, count_mine, count_all, add = _TICKETS[table]
    user_id, now = uid(), time.time()
    with exclusive() as con:
        con.execute(forget, (now - 48 * 3600,))
        if by_itself is not None:
            today, most = by_itself
            if con.execute("SELECT COUNT(*) FROM look_requests WHERE user_id = ? AND at > ? AND by_itself = 1",
                           (user_id, today)).fetchone()[0] >= most:
                return 0, "itself"
        if per_user is not None:
            if con.execute(count_mine, (user_id, since)).fetchone()[0] >= per_user:
                return 0, "mine"
        if con.execute(count_all, (since,)).fetchone()[0] >= per_day:
            return 0, "all"
        cur = con.execute(add, (user_id, now))
        if by_itself is not None:
            con.execute("UPDATE look_requests SET by_itself = 1 WHERE id = ?", (cur.lastrowid,))
        return int(cur.lastrowid or 0), ""


def drop_look_request(ticket: int) -> None:
    """Give a ticket back: a request that certainly cost nothing does not count towards the day's limits."""
    with connect() as con:
        con.execute("DELETE FROM look_requests WHERE id = ?", (ticket,))


def look_requests(since: float, mine: bool = False) -> int:
    """How many pictures were counted since then: for the current user, or for everyone."""
    with connect() as con:
        if mine:
            return con.execute("SELECT COUNT(*) FROM look_requests WHERE user_id = ? AND at > ?",
                               (uid(), since)).fetchone()[0]
        return con.execute("SELECT COUNT(*) FROM look_requests WHERE at > ?", (since,)).fetchone()[0]


def looks_by_themselves(since: float) -> int:
    """How many of the current user's pictures counted since then were drawn without a tap (take_look_ticket)."""
    with connect() as con:
        return con.execute("SELECT COUNT(*) FROM look_requests WHERE user_id = ? AND at > ? AND by_itself = 1",
                           (uid(), since)).fetchone()[0]


# ── the style chat (stylechat.py) ─────────────────────────────────────────────

def take_chat_ticket(since: float, per_day: int, per_user: int | None) -> tuple[int, str]:
    """Count one message to the style chat for the current user, if the limits leave room (see take_look_ticket)."""
    return _take_ticket("chat_requests", since, per_day, per_user)


def drop_chat_request(ticket: int) -> None:
    """Give a ticket back: a message that certainly cost nothing does not count towards the day's limits."""
    with connect() as con:
        con.execute("DELETE FROM chat_requests WHERE id = ?", (ticket,))


def chat_requests(since: float, mine: bool = False) -> int:
    """How many messages to the style chat were counted since then: the current user's, or everyone's."""
    with connect() as con:
        if mine:
            return con.execute("SELECT COUNT(*) FROM chat_requests WHERE user_id = ? AND at > ?",
                               (uid(), since)).fetchone()[0]
        return con.execute("SELECT COUNT(*) FROM chat_requests WHERE at > ?", (since,)).fetchone()[0]


# ── AI videos of outfits (videos.py) ──────────────────────────────────────────
# Like the pictures: one made from a picture that shows no real person is shared by everybody who
# looks at that picture; one made from a picture of someone's own photo carries their user_id.

def video_rows(keys: list[str]) -> dict[str, dict]:
    if not keys:
        return {}
    marks = ", ".join("?" * len(keys))        # only question marks go into the statement
    statement = f"SELECT * FROM videos WHERE key IN ({marks})"  # nosec
    with connect() as con:
        rows = con.execute(statement, keys).fetchall()
    return {r["key"]: dict(r) for r in rows}


def start_video(key: str, picture: str, service: str, owner: int | None, stale_before: float,
                lost: str | None = None) -> bool:
    """Claim the making of one video. True for exactly one caller: a new video, or another try after a
    failure or after an attempt that died (making since before `stale_before`), or a video made again whose
    file `lost` has gone (only the first caller still finds that name in its row)."""
    now = time.time()
    with connect() as con:
        cur = con.execute("INSERT OR IGNORE INTO videos (key, picture, user_id, status, started_at, service) "
                          "VALUES (?, ?, ?, 'working', ?, ?)", (key, picture, owner, now, service))
        if cur.rowcount == 1:
            return True
        cur = con.execute("UPDATE videos SET status = 'working', started_at = ?, error = NULL, service = ?, "
                          "file = NULL, turn = NULL "
                          "WHERE key = ? AND ((file IS NULL AND (status = 'failed' OR started_at < ?)) OR file = ?)",
                          (now, service, key, stale_before, lost))
        return cur.rowcount == 1


def finish_video(key: str, file: str, turn: str | None) -> None:
    """Record the finished clip (and its turn for dragging). LookupError if the row is gone with its account."""
    with connect() as con:
        cur = con.execute("UPDATE videos SET status = 'ready', file = ?, turn = ?, error = NULL WHERE key = ?",
                          (file, turn, key))
        if cur.rowcount != 1:
            raise LookupError(key)


def fail_video(key: str, error: str) -> None:
    with connect() as con:
        con.execute("UPDATE videos SET status = 'failed', error = ? WHERE key = ? AND file IS NULL", (error, key))


_DROP_VIDEOS = {"user_id": ("SELECT file, turn FROM videos WHERE user_id = ?", "DELETE FROM videos WHERE user_id = ?"),
                "picture": ("SELECT file, turn FROM videos WHERE picture = ?", "DELETE FROM videos WHERE picture = ?")}


def _drop_videos(column: str, value: object) -> list[str]:
    find, forget = _DROP_VIDEOS[column]
    with exclusive() as con:
        rows = con.execute(find, (value,)).fetchall()
        con.execute(forget, (value,))
    return [name for row in rows for name in (row["file"], row["turn"]) if name]


def drop_personal_videos(user_id: int) -> list[str]:
    """Forget the videos made from pictures of this user's photo. Returns their files, for deleting."""
    return _drop_videos("user_id", user_id)


def drop_videos_of(picture: str) -> list[str]:
    """Forget the videos made from a picture that is gone (drawn again). Returns their files, for deleting."""
    return _drop_videos("picture", picture)


def take_video_ticket(since: float, per_day: int, per_user: int | None) -> tuple[int, str]:
    """Count one video for the current user, if the limits leave room for it: as take_look_ticket."""
    return _take_ticket("video_requests", since, per_day, per_user)


def drop_video_request(ticket: int) -> None:
    """Give a ticket back: a video that certainly cost nothing does not count towards the day's limits."""
    with connect() as con:
        con.execute("DELETE FROM video_requests WHERE id = ?", (ticket,))


def video_requests(since: float, mine: bool = False) -> int:
    """How many videos were counted since then: for the current user, or for everyone."""
    with connect() as con:
        if mine:
            return con.execute("SELECT COUNT(*) FROM video_requests WHERE user_id = ? AND at > ?",
                               (uid(), since)).fetchone()[0]
        return con.execute("SELECT COUNT(*) FROM video_requests WHERE at > ?", (since,)).fetchone()[0]


# ── Pro: accounts that may ask for more videos a day (videos.py) ──────────────

def add_pro(email: str) -> str:
    """Mark the account with this address as Pro. Returns 'added', 'already' or 'no account'."""
    with connect() as con:
        user = con.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if user is None:
            return "no account"
        cur = con.execute("INSERT OR IGNORE INTO pro (user_id, added_at) VALUES (?, ?)", (user["id"], now_iso()))
    return "added" if cur.rowcount == 1 else "already"


def remove_pro(email: str) -> bool:
    """The account with this address is no longer Pro. False if it was not."""
    with connect() as con:
        cur = con.execute("DELETE FROM pro WHERE user_id = (SELECT id FROM users WHERE email = ?)", (email,))
    return cur.rowcount == 1


def list_pro() -> list[dict]:
    with connect() as con:
        rows = con.execute("SELECT u.email, p.added_at FROM pro p JOIN users u ON u.id = p.user_id "
                           "ORDER BY u.email").fetchall()
    return [dict(r) for r in rows]


def is_pro(user_id: int) -> bool:
    with connect() as con:
        return con.execute("SELECT 1 FROM pro WHERE user_id = ?", (user_id,)).fetchone() is not None


# ── store feeds (feeds/) ──────────────────────────────────────────────────────
# Shared by everybody, not scoped by uid(): which stores Stilsmith may take products
# from, and the products their feeds carry.

STORE_SETTINGS = ("label", "network", "programme_id", "status", "feed_format", "feed_location",
                  "delivery_note", "disclaimer", "rules")
PRODUCT_COLUMNS = ("store", "product_id", "group_id", "name", "brand", "category", "gender", "colour",
                   "colour_key", "material", "composition", "price", "sale_price", "currency", "sizes",
                   "sizes_in_stock", "available", "image_url", "buy_link", "feed_updated_at", "imported_at")


def _store(row: sqlite3.Row) -> dict:
    d = dict(row)
    d["rules"] = json.loads(d.get("rules") or "{}")
    return d


def list_stores() -> list[dict]:
    """Every store in the registry, with how many products it has now."""
    with connect() as con:
        rows = con.execute("SELECT s.*, (SELECT COUNT(*) FROM products p WHERE p.store = s.key) AS products "
                           "FROM stores s ORDER BY s.key").fetchall()
    return [_store(r) for r in rows]


def get_store(key: str) -> dict | None:
    with connect() as con:
        row = con.execute("SELECT s.*, (SELECT COUNT(*) FROM products p WHERE p.store = s.key) AS products "
                          "FROM stores s WHERE s.key = ?", (key,)).fetchone()
    return _store(row) if row else None


def save_store(key: str, values: dict) -> str:
    """Add a store or update its settings. Returns 'added', 'updated' or 'unchanged'.
    Its products and its import history are left as they are."""
    values = {**values, "rules": json.dumps(values.get("rules") or {}, ensure_ascii=False, sort_keys=True)}
    row = [values.get(name) for name in STORE_SETTINGS]
    with exclusive() as con:
        old = con.execute("SELECT * FROM stores WHERE key = ?", (key,)).fetchone()
        if old is None:
            con.execute("INSERT INTO stores (key, label, network, programme_id, status, feed_format, feed_location, "
                        "delivery_note, disclaimer, rules) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (key, *row))
            return "added"
        if [old[name] for name in STORE_SETTINGS] == row:
            return "unchanged"
        con.execute("UPDATE stores SET label = ?, network = ?, programme_id = ?, status = ?, feed_format = ?, "
                    "feed_location = ?, delivery_note = ?, disclaimer = ?, rules = ? WHERE key = ?", (*row, key))
        return "updated"


def note_store(key: str, *, error: str | None, feed_update: str | None = None, imported_at: str | None = None) -> None:
    """Record how a refresh went: the error (None: it worked), and the feed's time and the import's when known."""
    with connect() as con:
        con.execute("UPDATE stores SET last_error = ?, last_feed_update = COALESCE(?, last_feed_update), "
                    "last_import_at = COALESCE(?, last_import_at) WHERE key = ?",
                    (error, feed_update, imported_at, key))


def note_download(key: str, when: str) -> None:
    """Record that a store's feed began to download at `when`, whether or not it is then imported:
    a network that limits downloads (Tradedoubler) counts every one."""
    with connect() as con:
        con.execute("UPDATE stores SET last_download_at = ? WHERE key = ?", (when, key))


def replace_products(store: str, rows: list[dict],
                     check: Callable[[int, int], None] | None = None) -> tuple[int, int]:
    """Swap one store's products for these, in one transaction: if anything fails part-way, the old
    rows stay exactly as they were. Products missing from `rows` are gone afterwards.
    `check`, if given, is told how many products the store has and how many of them the swap would
    remove, inside the same transaction and before anything changes; it raises to stop the swap.
    Returns (products now, products that were there before and are gone)."""
    marks = ", ".join("?" * len(PRODUCT_COLUMNS))      # only the fixed column names go into the statement
    statement = f"INSERT INTO products ({', '.join(PRODUCT_COLUMNS)}) VALUES ({marks})"  # nosec
    with exclusive() as con:
        before = {r[0] for r in con.execute("SELECT product_id FROM products WHERE store = ?", (store,))}
        gone = len(before - {row["product_id"] for row in rows})
        if check is not None:
            check(len(before), gone)
        con.execute("DELETE FROM products WHERE store = ?", (store,))
        for row in rows:
            con.execute(statement, _product_values(store, row))
    return len(rows), gone


def _product_values(store: str, row: dict) -> list:
    """A product row in the order of PRODUCT_COLUMNS, its lists written as JSON."""
    values = []
    for name in PRODUCT_COLUMNS:
        value = store if name == "store" else row.get(name)
        if name in ("composition", "sizes", "sizes_in_stock"):
            value = json.dumps(value or [], ensure_ascii=False)
        elif name == "available" and value is not None:
            value = int(bool(value))
        values.append(value)
    return values


def end_store(key: str) -> int:
    """A programme ended, or the store asked: all of its products go at once and it is marked ended.
    Returns how many products were deleted."""
    with exclusive() as con:
        gone = con.execute("DELETE FROM products WHERE store = ?", (key,)).rowcount
        con.execute("UPDATE stores SET status = 'ended' WHERE key = ?", (key,))
    return gone


def store_products(store: str) -> list[dict]:
    """One store's products, with the JSON columns read back into lists."""
    with connect() as con:
        rows = con.execute("SELECT * FROM products WHERE store = ? ORDER BY product_id", (store,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for name in ("composition", "sizes", "sizes_in_stock"):
            d[name] = json.loads(d[name])
        if d["available"] is not None:
            d["available"] = bool(d["available"])
        out.append(d)
    return out


# ── the owner's view of every store's catalogue (owner.py) ────────────────────

def _has_words(text: str | None, words: str) -> bool:
    """Whether every word of a search is in the text, whatever their case: 'WEISS merino' finds
    'Weiß ... Merinowolle' ('ß' folds to 'ss'). `words` comes folded already."""
    folded = (text or "").casefold()
    return all(word in folded for word in words.split())


# Which products a search finds. Every filter is given, as NULL when it is not used, so the statement is
# fixed text: nothing from the request is ever written into it. Colour 'unknown' finds the products whose
# colour Stilsmith did not recognise. A size is one the feed says is in stock. The words are looked for in the
# name, brand, category, colour (the feed's and Stilsmith's: 'navy' finds 'Marineblau'), fabric, id and store.
_FOUND = """
    FROM products p JOIN stores s ON s.key = p.store
    WHERE (:store IS NULL OR p.store = :store)
      AND (:category IS NULL OR p.category = :category)
      AND (:colour IS NULL OR p.colour_key = :colour OR (:colour = 'unknown' AND p.colour_key IS NULL))
      AND (:size IS NULL OR EXISTS (SELECT 1 FROM json_each(p.sizes_in_stock) j WHERE j.value = :size))
      AND (:words IS NULL OR has_words(p.name || ' ' || COALESCE(p.brand, '') || ' ' || COALESCE(p.category, '')
                                       || ' ' || COALESCE(p.colour, '') || ' ' || replace(COALESCE(p.colour_key, ''), '-', ' ')
                                       || ' ' || COALESCE(p.material, '') || ' ' || p.product_id || ' ' || s.label, :words))
"""
# Fixed text only (see _FOUND): nothing from a request is written into these two statements. Bandit's
# check for SQL built from strings (B608) does not flag them, so they carry no nosec.
_COUNT_FOUND = "SELECT COUNT(*)" + _FOUND
_LIST_FOUND = ("SELECT p.*, s.label AS store_label" + _FOUND
               + " ORDER BY s.label, p.name, p.group_id, p.product_id LIMIT :limit OFFSET :offset")


def find_products(store: str | None = None, category: str | None = None, colour: str | None = None,
                  size: str | None = None, words: str | None = None, limit: int = 100,
                  offset: int = 0) -> tuple[int, list[dict]]:
    """Every store's products that match, a page at a time: (how many match in all, this page's rows),
    with the JSON columns read back into lists and the store's label as store_label."""
    asked = {"store": store, "category": category, "colour": colour, "size": size,
             "words": " ".join(words.casefold().split()) or None if words else None,
             "limit": limit, "offset": offset}
    with connect() as con:
        con.create_function("has_words", 2, _has_words, deterministic=True)
        total = con.execute(_COUNT_FOUND, asked).fetchone()[0]
        rows = con.execute(_LIST_FOUND, asked).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        for name in ("composition", "sizes", "sizes_in_stock"):
            d[name] = json.loads(d[name])
        out.append(d)
    return total, out


def product_choices() -> dict[str, list[tuple[str | None, int]]]:
    """What the filters on the owner's catalogue offer, each with how many products have it: the feeds'
    own categories, Stilsmith's colours (None: not recognised) and the sizes the feeds say are in stock."""
    with connect() as con:
        return {
            "categories": [tuple(r) for r in con.execute(
                "SELECT category, COUNT(*) FROM products WHERE category IS NOT NULL GROUP BY category ORDER BY category")],
            "colours": [tuple(r) for r in con.execute("SELECT colour_key, COUNT(*) FROM products GROUP BY colour_key")],
            "sizes": [tuple(r) for r in con.execute(
                "SELECT j.value, COUNT(*) FROM products p, json_each(p.sizes_in_stock) j GROUP BY j.value")],
        }
