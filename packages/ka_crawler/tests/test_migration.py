"""A database written by the version before tgpost opens in place and keeps working."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from ka_crawler.posting import GONE_PREFIX, SOURCE, make_poster, post_key
from ka_crawler.client import KaClient
from ka_crawler.store import Store
from tgpost import Post, Poster
from tgpost.testing import TOKEN, FakeClock, FakeTelegram

# The CREATE statements of the previous release, copied verbatim from `git show HEAD:store.py`
# (the commit before tgpost was extracted), plus the ALTERs it applied to older databases.
OLD_SCHEMA = """
CREATE TABLE IF NOT EXISTS searches (
    search_name TEXT PRIMARY KEY,
    seeded_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS listings (
    search_name TEXT NOT NULL,
    ad_id TEXT NOT NULL,
    teaser_hash TEXT NOT NULL,
    desc_hash TEXT,
    matched INTEGER,
    notified INTEGER NOT NULL DEFAULT 0,
    first_seen TEXT NOT NULL,
    last_seen TEXT NOT NULL,
    notified_at TEXT,
    PRIMARY KEY (search_name, ad_id)
);
CREATE TABLE IF NOT EXISTS forwards (
    channel_id INTEGER NOT NULL,
    channel_msg_id INTEGER NOT NULL,
    discussion_id INTEGER NOT NULL,
    discussion_msg_id INTEGER NOT NULL,
    PRIMARY KEY (channel_id, channel_msg_id)
);
CREATE TABLE IF NOT EXISTS messages (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    search_name TEXT NOT NULL,
    ad_id TEXT NOT NULL,
    role TEXT NOT NULL,
    pos INTEGER NOT NULL,
    photo_url TEXT,
    text TEXT,
    hearted INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, message_id)
);
CREATE TABLE IF NOT EXISTS heart_users (
    chat_id INTEGER NOT NULL,
    message_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    PRIMARY KEY (chat_id, message_id, user_id)
);
CREATE INDEX IF NOT EXISTS messages_by_listing ON messages (search_name, ad_id);
ALTER TABLE listings ADD COLUMN album_sent INTEGER NOT NULL DEFAULT 0;
ALTER TABLE listings ADD COLUMN chunks_sent INTEGER NOT NULL DEFAULT 0;
ALTER TABLE listings ADD COLUMN post_ids TEXT;
ALTER TABLE listings ADD COLUMN url TEXT;
ALTER TABLE listings ADD COLUMN watched INTEGER NOT NULL DEFAULT 0;
"""

CHAT = 111
PHOTOS = [f"https://img.example/p{i}" for i in range(3)]


@pytest.fixture
def old_db(tmp_path: Path) -> Path:
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(OLD_SCHEMA)
    db.executescript(
        """
        INSERT INTO searches VALUES ('rad', 'x');
        -- 42: fully posted and hearted (watched); 43: album sent, description missing
        INSERT INTO listings VALUES ('rad', '42', 'th', 'dh', 1, 1, 'a', 'b', 'c', 1, 1, '5', 'https://u/42', 1);
        INSERT INTO listings VALUES ('rad', '43', 'th', 'dh', 1, 0, 'a', 'b', NULL, 1, 0, '7,8', 'https://u/43', 0);
        INSERT INTO listings VALUES ('rad', '44', 'th', 'dh', 0, 0, 'a', 'b', NULL, 0, 0, NULL, NULL, 0);
        INSERT INTO messages VALUES (111, 501, 'rad', '42', 'album', 0, 'https://img.example/p0', 'Titel 42', 1);
        INSERT INTO messages VALUES (111, 502, 'rad', '42', 'album', 1, 'https://img.example/p1', NULL, 0);
        INSERT INTO messages VALUES (111, 503, 'rad', '42', 'desc', 0, NULL, 'Beschreibung', 0);
        INSERT INTO messages VALUES (111, 601, 'rad', '43', 'album', 0, 'https://img.example/p0', 'Titel 43', 0);
        INSERT INTO heart_users VALUES (111, 501, 7);
        INSERT INTO forwards VALUES (-1001, 5, -1002, 50);
        """
    )
    db.commit()
    db.close()
    return path


def poster(tg: FakeTelegram, clock: FakeClock, store: Store) -> Poster:
    ka = KaClient(tg.client, clock.sleep)
    return make_poster(tg.client, TOKEN, clock.sleep, ka, clock, store)


def test_map_progress_forwards_and_watched_survive(old_db: Path) -> None:
    store = Store(old_db)
    key42, key43 = post_key("rad", "42"), post_key("rad", "43")
    assert [(m.message_id, m.role, m.pos, m.photo_url, m.text) for m in store.posts.messages(key42)] == [
        (501, "album", 0, "https://img.example/p0", "Titel 42"),
        (502, "album", 1, "https://img.example/p1", None),
        (503, "desc", 0, None, "Beschreibung"),
    ]
    assert key42.source == SOURCE == "kleinanzeigen"
    assert store.posts.progress(key42).album_sent and store.posts.progress(key42).post_ids == (5,)
    assert store.posts.progress(key42).chunks_sent == 1
    p43 = store.posts.progress(key43)
    assert p43.album_sent and p43.chunks_sent == 0 and p43.post_ids == (7, 8)
    assert store.posts.progress(post_key("rad", "44")).album_sent is False
    assert store.posts.get_forward(-1001, 5) == (-1002, 50)
    assert store.posts.is_hearted(key42) and not store.posts.is_hearted(key43)
    rec = store.get("rad", "42")
    assert rec is not None and rec.notified and rec.watched and rec.url == "https://u/42"
    assert [r.ad_id for r in store.watched("rad")] == ["42"]
    assert store.is_seeded("rad")
    columns = {r[1] for r in store._db.execute("PRAGMA table_info(listings)")}
    assert not columns & {"album_sent", "chunks_sent", "post_ids"}
    store.close()


def test_opening_twice_changes_nothing(old_db: Path) -> None:
    Store(old_db).close()
    store = Store(old_db)
    assert len(store.posts.messages(post_key("rad", "42"))) == 3
    assert store.posts.progress(post_key("rad", "43")).post_ids == (7, 8)
    assert store.posts.get_forward(-1001, 5) == (-1002, 50)
    store.close()


def test_an_update_edits_the_migrated_messages(old_db: Path) -> None:
    store = Store(old_db)
    tg, clock = FakeTelegram(), FakeClock()
    p = poster(tg, clock, store)
    key = post_key("rad", "42")
    same_photos = tuple(PHOTOS[:2])
    p.update_post(key, CHAT, Post(same_photos, "Neuer Titel", "Neue Beschreibung", "https://u/42"), "–")
    edits = {(r.method, (r.json or {})["message_id"]) for r in tg.sent}
    assert edits == {("editMessageCaption", 501), ("editMessageText", 503)}
    assert store.posts.messages(key)[0].message_id == 501
    store.close()


def test_a_heart_still_makes_the_listing_watched_and_removal_unwatches_it(old_db: Path) -> None:
    store = Store(old_db)
    tg, clock = FakeTelegram(), FakeClock()
    tg.clock = clock
    p = poster(tg, clock, store)
    tg.heart(CHAT, 601)  # a message of the partly sent listing 43
    p.poll_reactions()
    assert store.get("rad", "43").watched  # type: ignore[union-attr]
    tg.heart(CHAT, 501, user=7, on=False)  # the only user hearting 42 takes the heart back
    p.poll_reactions()
    assert not store.get("rad", "42").watched  # type: ignore[union-attr]
    assert [r.ad_id for r in store.watched("rad")] == ["43"]
    store.close()


def test_a_partly_sent_post_resumes_from_the_migrated_progress(old_db: Path) -> None:
    store = Store(old_db)
    tg, clock = FakeTelegram(), FakeClock()
    p = poster(tg, clock, store)
    p.send_post(CHAT, post_key("rad", "43"), Post(tuple(PHOTOS), "Titel 43", "Beschreibung", "https://u/43"))
    assert [r.method for r in tg.sent] == ["sendMessage"]  # the album is not sent again
    store.close()


def test_gone_marker_is_passed_in_by_the_caller(old_db: Path) -> None:
    store = Store(old_db)
    tg, clock = FakeTelegram(), FakeClock()
    poster(tg, clock, store).mark_gone(post_key("rad", "42"), GONE_PREFIX)
    assert (tg.sent[0].json or {})["caption"].startswith("❌ Nicht mehr verfügbar")
    store.close()


@pytest.mark.parametrize("dropped", [("album_sent",), ("album_sent", "chunks_sent")])
def test_a_half_migrated_database_ends_in_the_clean_schema(old_db: Path, dropped: tuple[str, ...]) -> None:
    """A crash between the column drops (before they were atomic) left some columns behind."""
    db = sqlite3.connect(old_db)
    for column in dropped:
        db.execute(f"ALTER TABLE listings DROP COLUMN {column}")
    db.commit()
    db.close()
    store = Store(old_db)
    columns = {r[1] for r in store._db.execute("PRAGMA table_info(listings)")}
    assert not columns & {"album_sent", "chunks_sent", "post_ids"}
    assert store.posts.progress(post_key("rad", "43")).post_ids == (7, 8)  # what is left is moved
    assert not store._db.in_transaction
    store.close()
    Store(old_db).close()  # and a further open is a no-op


def test_per_search_watched_flags_merge_into_one_hearted_entry_per_item(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(OLD_SCHEMA)
    db.executescript(
        """
        INSERT INTO searches VALUES ('rad', 'x');
        INSERT INTO searches VALUES ('bike', 'x');
        -- 42 was hearted in both searches, 43 in one of them, 44 in none
        INSERT INTO listings VALUES ('rad', '42', 'th', 'dh', 1, 1, 'a', 'b', 'c', 1, 1, '5', 'https://u/42', 1);
        INSERT INTO listings VALUES ('bike', '42', 'th', 'dh', 1, 1, 'a', 'b', 'c', 1, 1, '6', 'https://u/42', 1);
        INSERT INTO listings VALUES ('rad', '43', 'th', 'dh', 1, 1, 'a', 'b', 'c', 1, 1, '7', 'https://u/43', 1);
        INSERT INTO listings VALUES ('bike', '43', 'th', 'dh', 1, 1, 'a', 'b', 'c', 1, 1, '8', 'https://u/43', 0);
        INSERT INTO listings VALUES ('rad', '44', 'th', 'dh', 1, 1, 'a', 'b', 'c', 1, 1, '9', 'https://u/44', 0);
        """
    )
    db.commit()
    db.close()
    store = Store(path)
    rows = store._db.execute("SELECT ad_id FROM ka_hearted ORDER BY ad_id").fetchall()
    assert [r[0] for r in rows] == ["42", "43"]  # one entry per item, nothing lost
    columns = [r[1] for r in store._db.execute("PRAGMA table_info(listings)")]
    assert "watched" not in columns
    assert [r.ad_id for r in store.watched("rad")] == ["42", "43"]
    assert [r.ad_id for r in store.watched("bike")] == ["42", "43"]  # both searches posted 43
    assert [r.search_name for r in store.followers("43")] == ["bike", "rad"]
    assert store.get("rad", "44") is not None and not store.is_watched("44")
    store.close()
    again = Store(path)  # opening it again changes nothing
    assert again._db.execute("SELECT COUNT(*) FROM ka_hearted").fetchone()[0] == 2
    again.close()
