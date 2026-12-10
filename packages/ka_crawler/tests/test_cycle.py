"""Primary seam: run_cycle over MockTransport-served fixtures, a temp SQLite file, fake clock."""

from __future__ import annotations

import random
import re
from dataclasses import replace
from pathlib import Path

import httpx
import pytest

from ka_crawler.client import KaClient
from ka_crawler.config import Config
from ka_crawler.cycle import RuntimeState, SearchReport, _hash, run_cycle
from ka_crawler.posting import make_poster, post_key
from tgpost import ChatLookupError, Poster
from ka_crawler.store import Store

from .conftest import (
    ADMIN, TOKEN, Item, CHAT, FakeClock, World, fixture_text, item, listing_html, listing_id,
    make_config, make_search, with_description, with_price,
)


def cycle(world: World, clock: FakeClock, store: Store, config: Config, **kw) -> list[SearchReport]:
    return run_cycle(
        config, store, world.client, clock=clock, sleep=clock.sleep,
        rng=random.Random(1), out=kw.pop("out", lambda s: None), **kw,
    )


def seeded(store: Store, *names: str) -> None:
    for n in names or ("rad",):
        store.mark_seeded(n)


def one_listing_world(name: str = "no_photos", description: str | None = None) -> World:
    w = World()
    w.set_search(item(name))
    page = listing_html(name)
    w.add_listing(name, with_description(page, description) if description is not None else page)
    return w


# ---- ticket 01: tracer bullet ---------------------------------------------------------
def test_matching_listing_sends_one_text_message(store: Store, clock: FakeClock):
    w = one_listing_world(description="Alles unbenutzt und neu.")
    seeded(store)
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    cycle(w, clock, store, cfg)
    assert [r.method for r in w.sent] == ["sendMessage"]
    msg = w.sent[0]
    assert msg.chat_id == CHAT
    assert "Nachhilfe für Schule" in msg.text
    assert "10 € VB" in msg.text
    assert "https://www.kleinanzeigen.de/s-anzeige/x/3587590928-217-4260" in msg.text
    assert "Alles unbenutzt und neu." in msg.text


def test_non_matching_listing_sends_nothing(store: Store, clock: FakeClock):
    w = one_listing_world(description="Gebraucht.")
    seeded(store)
    cycle(w, clock, store, make_config(make_search(match={"all": ["unbenutzt"]})))
    assert w.sent == []


def test_each_matching_listing_gets_one_message(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"), item("private_vb"))
    w.add_listing("no_photos")
    w.add_listing("private_vb")
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    texts = [r for r in w.sent if r.method == "sendMessage"]
    assert len(texts) == 2  # one description message per listing (+ album for the one with photos)


def test_dry_run_prints_matches_and_makes_no_telegram_calls(clock: FakeClock):
    w = one_listing_world(description="unbenutzt")
    printed: list[str] = []
    mem = Store(":memory:")
    cycle(w, clock, mem, make_config(make_search(match={"all": ["unbenutzt"]})),
          dry_run=True, out=printed.append)
    assert w.tg_calls == 0
    assert any("Nachhilfe für Schule" in line for line in printed)
    assert any("3587590928" in line for line in printed)


def test_dry_run_does_not_need_prior_seeding(clock: FakeClock):
    w = one_listing_world()
    printed: list[str] = []
    cycle(w, clock, Store(":memory:"), make_config(make_search()), dry_run=True, out=printed.append)
    assert printed  # matches shown even though the search was never seeded


def test_run_cycle_uses_only_the_given_client(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    hosts = {r.url.host for r in w.ka_requests}
    assert hosts == {"www.kleinanzeigen.de"}
    first = w.ka_requests[0]
    assert "/k0l4233r10" in first.url.path
    assert "SORTING_DATE" in str(first.url)
    assert "Mozilla" in first.headers["user-agent"]


def test_temp_files_not_created_in_repo(store: Store, clock: FakeClock, tmp_path: Path, monkeypatch):
    repo = Path(__file__).resolve().parents[3]
    before = {p for p in repo.rglob("*") if ".venv" not in p.parts and ".git" not in p.parts
              and "__pycache__" not in p.parts and ".mypy_cache" not in p.parts
              and ".pytest_cache" not in p.parts}
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    after = {p for p in repo.rglob("*") if ".venv" not in p.parts and ".git" not in p.parts
             and "__pycache__" not in p.parts and ".mypy_cache" not in p.parts
             and ".pytest_cache" not in p.parts}
    assert after == before


# ---- ticket 02: seen-listing memory ---------------------------------------------------
def test_second_cycle_sends_nothing(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)
    cfg = make_config(make_search())
    cycle(w, clock, store, cfg)
    sent = len(w.sent)
    assert sent >= 1
    clock.advance(10_000)
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) == sent


def test_state_survives_restart(db_path: Path, clock: FakeClock):
    w = one_listing_world()
    cfg = make_config(make_search())
    s1 = Store(db_path)
    s1.mark_seeded("rad")
    cycle(w, clock, s1, cfg)
    s1.close()
    sent = len(w.sent)
    s2 = Store(db_path)
    cycle(w, clock, s2, cfg)
    s2.close()
    assert len(w.sent) == sent


def test_seen_listings_are_not_reopened(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)
    cfg = make_config(make_search())
    cycle(w, clock, store, cfg)
    n = sum(r.url.path.startswith("/s-anzeige/") for r in w.ka_requests)
    cycle(w, clock, store, cfg)
    assert sum(r.url.path.startswith("/s-anzeige/") for r in w.ka_requests) == n


def test_first_run_seeds_silently(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"), item("private_vb"))
    w.add_listing("no_photos")
    w.add_listing("private_vb")
    cfg = make_config(make_search())
    cycle(w, clock, store, cfg)
    assert w.nothing_sent()
    assert not any(r.url.path.startswith("/s-anzeige/") for r in w.ka_requests)
    # now a new listing shows up on the next poll -> notified; the old ones stay quiet
    w.set_search(item("commercial"), item("no_photos"), item("private_vb"))
    w.add_listing("commercial")
    cycle(w, clock, store, cfg, state=RuntimeState())
    descr = [r for r in w.sent if r.method == "sendMessage"]
    assert len(descr) == 1


def test_first_run_fetches_a_few_result_pages(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.set_search(item("private_vb"), page=2)
    cycle(w, clock, store, make_config(make_search()))
    pages = [r.url.path for r in w.ka_requests if not r.url.path.startswith("/s-anzeige/")]
    assert any("/seite:2/" in p for p in pages)
    assert len(pages) <= 4
    # listings from page 2 were seeded too: they are not notified later
    w.add_listing("private_vb")
    cycle(w, clock, store, make_config(make_search()), state=RuntimeState())
    assert w.nothing_sent()


def test_first_run_with_backfill_notifies_matches(store: Store, clock: FakeClock):
    w = one_listing_world(description="unbenutzt")
    cfg = make_config(make_search(backfill=True, match={"all": ["unbenutzt"]}))
    cycle(w, clock, store, cfg)
    assert [r.method for r in w.sent] == ["sendMessage"]
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) == 1


def test_empty_first_run_still_counts_as_seeded(store: Store, clock: FakeClock):
    w = World()
    w.search_override = fixture_text("search_empty.html")
    cycle(w, clock, store, make_config(make_search()))
    assert store.is_seeded("rad")


def test_edited_description_that_now_matches_is_notified_once(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos", teaser="old teaser"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "Gebraucht."))
    seeded(store)
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    cycle(w, clock, store, cfg)
    assert w.sent == []
    # seller edits the ad: teaser on the search page and the description both change
    # (the combined trigger; each trigger on its own is covered further down)
    w.set_search(item("no_photos", teaser="new teaser"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "Jetzt unbenutzt!"))
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert [r.method for r in w.sent] == ["sendMessage"]
    assert "Jetzt unbenutzt!" in w.sent[0].text
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) == 1


def test_seeded_listing_is_evaluated_when_it_changes(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos", teaser="old"))
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    cycle(w, clock, store, cfg)  # silent seeding
    w.set_search(item("no_photos", teaser="changed"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "unbenutzt"))
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) == 1


def test_telegram_failure_leaves_listing_unnotified_and_retries(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)
    cfg = make_config(make_search())
    w.tg_script = lambda r, n: httpx.Response(400, json={"ok": False})
    reports = cycle(w, clock, store, cfg)
    assert reports[0].errors
    assert w.sent == []
    rec = store.get("rad", listing_id("no_photos"))
    assert rec is not None and rec.matched is True and not rec.notified
    # Telegram recovers; the next cycle retries the same listing
    w.tg_script = lambda r, n: None
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert [r.method for r in w.sent] == ["sendMessage"]
    rec = store.get("rad", listing_id("no_photos"))
    assert rec is not None and rec.notified
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) == 1


def test_store_records_hash_flags_and_timestamps(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    rec = store.get("rad", listing_id("no_photos"))
    assert rec is not None
    assert rec.desc_hash and rec.matched and rec.notified
    row = store._db.execute(
        "SELECT first_seen, last_seen, notified_at FROM listings"
    ).fetchone()
    assert all(row)


def test_same_listing_in_two_searches_of_one_chat_is_posted_once(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store, "a", "b")
    cfg = make_config(make_search(name="a"), make_search(name="b"))
    cycle(w, clock, store, cfg)
    assert len(w.sent) == 1
    cycle(w, clock, store, cfg)
    assert len(w.sent) == 1  # not posted by search b later either


def test_same_listing_in_two_searches_of_two_chats_is_posted_in_each(
    store: Store, clock: FakeClock
):
    w = one_listing_world()
    seeded(store, "a", "b")
    cfg = make_config(make_search(name="a"), make_search(name="b", chat_id=-200))
    cycle(w, clock, store, cfg)
    assert len(w.sent) == 2


# ---- ticket 03: full match rule -------------------------------------------------------
def matched(match=None, *, name="no_photos", description=None, price=None, **search_kw) -> bool:
    store = Store(":memory:")
    store.mark_seeded("rad")
    w = World()
    w.set_search(item(name))
    page = listing_html(name)
    if description is not None:
        page = with_description(page, description)
    if price is not None:
        page = with_price(page, price)
    w.add_listing(name, page)
    cycle(w, FakeClock(), store, make_config(make_search(match=match or {}, **search_kw)))
    return bool(w.sent)


def test_empty_rule_matches_everything():
    assert matched()
    assert matched({})


def test_all_requires_every_term():
    assert matched({"all": ["unbenutzt", "neu"]}, description="unbenutzt und neu")
    assert not matched({"all": ["unbenutzt", "neu"]}, description="nur unbenutzt")


def test_any_requires_one_term():
    assert matched({"any": ["OVP", "originalverpackt"]}, description="Rad, originalverpackt")
    assert not matched({"any": ["OVP", "originalverpackt"]}, description="Rad, gebraucht")


def test_none_excludes():
    assert not matched({"none": ["defekt", "bastler"]}, description="Für Bastler")
    assert matched({"none": ["defekt", "bastler"]}, description="Top Zustand")


def test_regex():
    rule = {"regex": r"\b(52|54) ?cm\b"}
    assert matched(rule, description="Rahmen 54cm")
    assert matched(rule, description="Rahmen 52 cm")
    assert not matched(rule, description="Rahmen 56 cm")


def test_matching_is_case_insensitive():
    assert matched({"all": ["UNBENUTZT"]}, description="unbenutzt")
    assert matched({"any": ["ovp"]}, description="Mit OVP")
    assert not matched({"none": ["DEFEKT"]}, description="leider defekt")
    assert matched({"regex": r"rahmen 54 CM"}, description="Rahmen 54 cm")


def test_title_is_searched_too():
    assert matched({"all": ["nachhilfe für schule"]}, description="nichts relevantes")


def test_price_boundaries_are_inclusive():
    rule = {"price": {"min": 50, "max": 300}}
    assert matched(rule, price="50 €")
    assert matched(rule, price="300 €")
    assert matched(rule, price="175 € VB")
    assert not matched(rule, price="49 €")
    assert not matched(rule, price="301 €")
    assert matched({"price": {"max": 300}}, price="5 €")
    assert matched({"price": {"min": 50}}, price="9.999 €")


def test_non_numeric_price_passes_price_filter():
    rule = {"price": {"min": 50, "max": 300}}
    assert matched(rule, name="zu_verschenken")
    assert matched(rule, name="free")
    assert matched(rule, price="VB")


def test_private_only_excludes_commercial_seller():
    assert not matched(name="commercial", private_only=True)
    assert matched(name="commercial", private_only=False)
    assert matched(name="private_vb", private_only=True)


def test_price_required_drops_listings_without_an_amount():
    assert not matched(name="private_vb", price="VB", price_required=True)
    assert not matched(name="private_vb", price="", price_required=True)
    assert matched(name="private_vb", price="150 € VB", price_required=True)
    assert matched(name="private_vb", price="VB", price_required=False)


def test_price_required_counts_a_giveaway_as_a_price():
    assert matched(name="zu_verschenken", price_required=True)
    assert matched(name="zu_verschenken", price="zu verschenken", price_required=True)


def test_shippable_drops_pickup_only_listings_but_keeps_blank_ones():
    assert matched(name="commercial", shipping="shippable")  # Versand möglich
    assert matched(name="top", shipping="shippable")  # blank marker
    assert matched(name="free", shipping="shippable")  # no marker
    assert not matched(name="private_vb", shipping="shippable")  # Nur Abholung
    assert not matched(name="zu_verschenken", shipping="shippable")


def test_pickup_only_keeps_only_listings_that_say_so():
    assert matched(name="private_vb", shipping="pickup_only")
    assert matched(name="zu_verschenken", shipping="pickup_only")
    assert not matched(name="commercial", shipping="pickup_only")
    assert not matched(name="top", shipping="pickup_only")
    assert not matched(name="free", shipping="pickup_only")


def test_shipping_any_keeps_everything():
    for name in ("commercial", "private_vb", "top", "free"):
        assert matched(name=name, shipping="any")
        assert matched(name=name)


def test_top_listing_is_matched_like_any_other():
    store = Store(":memory:")
    store.mark_seeded("rad")
    w = World()
    w.set_search(item("top", top=True))
    w.add_listing("top")
    cfg = make_config(make_search(match={"all": ["rennräder"]}))
    cycle(w, FakeClock(), store, cfg)
    assert w.sent
    n = len(w.sent)
    cycle(w, FakeClock(), store, cfg)  # repeatedly shown TOP ad is not notified again
    assert len(w.sent) == n


def test_top_listing_is_excluded_by_rule_like_any_other():
    w = World()
    w.set_search(item("top", top=True))
    w.add_listing("top")
    store = Store(":memory:")
    store.mark_seeded("rad")
    cycle(w, FakeClock(), store, make_config(make_search(match={"none": ["rennräder"]})))
    assert w.sent == []


# ---- ticket 05: rich notification -----------------------------------------------------
def test_listing_with_photos_sends_album_then_description(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage"]
    album, desc = w.sent
    assert album.chat_id == str(CHAT)
    media = album.media
    assert len(media) == 3 == len(album.files)
    assert all(m["type"] == "photo" and m["media"].startswith("attach://") for m in media)
    assert all(m["media"].removeprefix("attach://") in album.files for m in media)
    assert all(body.startswith(b"\xff\xd8JPEG") for body in album.files.values())
    caption = media[0]["caption"]
    assert len(caption) <= 1024
    assert "Triban RC 100 Rennrad silber" in caption
    assert "175 € VB" in caption
    assert "Leipzig, Zentrum" in caption
    assert "https://www.kleinanzeigen.de/s-anzeige/" in caption
    assert all("caption" not in m for m in media[1:])
    assert desc.text.startswith("Ich verkaufe hier mein Triban RC 100")
    assert "- Modell: Triban RC 100" in desc.text


def test_photos_are_downloaded_by_the_crawler(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    assert len(w.image_requests) == 3


def test_album_is_capped_at_ten_photos(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("top", top=True))
    w.add_listing("top")  # 20 photos
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    album = w.sent[0]
    assert album.method == "sendMediaGroup"
    assert len(album.media) == 10


def test_long_title_caption_is_trimmed_but_keeps_link(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("private_vb"))
    long_title = "Rennrad " * 200
    page = listing_html("private_vb").replace(
        'id="viewad-title">', f'id="viewad-title">{long_title}', 1
    )
    w.add_listing("private_vb", page)
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    caption = w.sent[0].media[0]["caption"]
    assert len(caption) <= 1024
    assert "kleinanzeigen.de/s-anzeige/" in caption
    assert "175 € VB" in caption


def test_long_description_is_split_in_order_without_loss(store: Store, clock: FakeClock):
    words = [f"wort{i}" for i in range(2500)]
    long_desc = " ".join(words[:1250]) + "\n\n" + " ".join(words[1250:])
    assert len(long_desc) > 8192
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), long_desc))
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    msgs = [r.text for r in w.sent]
    assert len(msgs) >= 3
    assert all(len(m) <= 4096 for m in msgs)
    body = "".join(msgs)
    for word in words:
        assert word in body
    assert [m for m in "".join(msgs).split() if m.startswith("wort")] == words


def test_photo_listing_description_is_split_too(store: Store, clock: FakeClock):
    long_desc = "abc def " * 1500
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb", with_description(listing_html("private_vb"), long_desc))
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage", "sendMessage", "sendMessage"]
    assert "".join(r.text for r in w.sent[1:]).replace(" ", "") == long_desc.strip().replace(" ", "")


def test_listing_without_photos_is_text_only_with_header(store: Store, clock: FakeClock):
    w = one_listing_world(description="Beschreibung hier")
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    assert [r.method for r in w.sent] == ["sendMessage"]
    text = w.sent[0].text
    assert text.index("Nachhilfe") < text.index("Beschreibung hier")
    assert "10 € VB" in text and "Leipzig" in text and "kleinanzeigen.de" in text
    assert w.image_requests == []


def test_failed_photo_download_falls_back_but_still_notifies(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    orig = w._handle

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "img.kleinanzeigen.de":
            return httpx.Response(500)
        return orig(req)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seeded(store)
    run_cycle(make_config(make_search()), store, client, clock=clock, sleep=clock.sleep)
    assert [r.method for r in w.sent] == ["sendMessage"]


def test_photos_are_uploaded_from_os_temp_dir_and_cleaned_up(
    store: Store, clock: FakeClock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    import tempfile

    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "os-tmp"))
    (tmp_path / "os-tmp").mkdir()
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    assert w.sent[0].method == "sendMediaGroup"
    assert list((tmp_path / "os-tmp").iterdir()) == []


def test_telegram_429_waits_retry_after_and_retries(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)

    def script(req, n):
        if n == 1:
            return httpx.Response(
                429, json={"ok": False, "parameters": {"retry_after": 7}}
            )
        return None

    w.tg_script = script
    cycle(w, clock, store, make_config(make_search()))
    assert 7 in clock.sleeps or 7.0 in clock.sleeps
    assert [r.method for r in w.sent] == ["sendMessage"]
    assert store.get("rad", listing_id("no_photos")).notified  # type: ignore[union-attr]


def test_persistent_telegram_429_gives_up_without_marking_notified(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)
    w.tg_script = lambda r, n: httpx.Response(429, json={"parameters": {"retry_after": 1}})
    cycle(w, clock, store, make_config(make_search()))
    assert not store.get("rad", listing_id("no_photos")).notified  # type: ignore[union-attr]


def test_failure_after_album_does_not_mark_notified(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    seeded(store)
    w.tg_script = lambda r, n: httpx.Response(400) if r.method == "sendMessage" else None
    cycle(w, clock, store, make_config(make_search()))
    assert not store.get("rad", listing_id("private_vb")).notified  # type: ignore[union-attr]


def test_chat_routing_per_search(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)
    cycle(w, clock, store, make_config(make_search(chat_id=424242)))
    assert w.sent[0].chat_id == 424242


# ---- ticket 06: blocks and layout changes --------------------------------------------
def test_blocked_statuses_trigger_backoff_and_admin_warning(store: Store, clock: FakeClock):
    for status in (403, 429):
        w = World()
        w.search_status = status
        st = RuntimeState()
        cfg = make_config(make_search())
        seeded(store)
        reports = cycle(w, FakeClock(), store, cfg, state=st)
        assert reports[0].errors and "blocked" in reports[0].errors[0]
        assert [str(r.chat_id) for r in w.sent] == [str(ADMIN)]
        assert "block" in w.sent[0].text.lower()


def test_captcha_page_is_classified_as_blocked(store: Store, clock: FakeClock):
    w = World()
    w.search_override = fixture_text("captcha.html")
    reports = cycle(w, clock, store, make_config(make_search()))
    assert "blocked" in reports[0].errors[0]
    assert len(w.sent_to_admin()) == 1


def test_captcha_on_listing_page_is_blocked(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos", fixture_text("captcha.html"))
    seeded(store)
    reports = cycle(w, clock, store, make_config(make_search()))
    assert "blocked" in reports[0].errors[0]


def test_backoff_stops_growing_at_the_configured_maximum(store: Store, clock: FakeClock):
    w = World()
    w.search_status = 429
    state = RuntimeState()
    cfg = replace(make_config(make_search()), backoff_max=500.0)
    seeded(store)
    delays = []
    for _ in range(3):
        t0 = clock()
        cycle(w, clock, store, cfg, state=state)
        delays.append(state.searches["rad"].next_due - t0)
        clock.now = state.searches["rad"].next_due
    assert delays == [pytest.approx(300.0), pytest.approx(500.0), pytest.approx(500.0)]


def test_backoff_is_exponential_and_resets_after_success(store: Store, clock: FakeClock):
    w = World()
    w.search_status = 429
    state = RuntimeState()
    cfg = make_config(make_search())
    seeded(store)
    delays = []
    for _ in range(3):
        t0 = clock()
        cycle(w, clock, store, cfg, state=state)
        delays.append(state.searches["rad"].next_due - t0)
        clock.now = state.searches["rad"].next_due
    assert delays[1] == pytest.approx(delays[0] * 2)
    assert delays[2] == pytest.approx(delays[0] * 4)
    # recovery
    w.search_status = None
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    cycle(w, clock, store, cfg, state=state)
    assert state.searches["rad"].failures == 0
    t0 = clock()
    w.search_status = 429
    clock.now = state.searches["rad"].next_due
    t1 = clock()
    cycle(w, clock, store, cfg, state=state)
    assert state.searches["rad"].next_due - t1 == pytest.approx(delays[0])


def test_search_in_backoff_is_skipped_until_due(store: Store, clock: FakeClock):
    w = World()
    w.search_status = 403
    state = RuntimeState()
    cfg = make_config(make_search())
    seeded(store)
    cycle(w, clock, store, cfg, state=state)
    n = len(w.ka_requests)
    clock.advance(10)
    assert cycle(w, clock, store, cfg, state=state) == []
    assert len(w.ka_requests) == n
    clock.now = state.searches["rad"].next_due
    cycle(w, clock, store, cfg, state=state)
    assert len(w.ka_requests) > n


def test_zero_listings_without_marker_is_layout_change(store: Store, clock: FakeClock):
    w = World()
    w.search_override = "<html><body><main>Ganz andere Seite</main></body></html>"
    seeded(store)
    reports = cycle(w, clock, store, make_config(make_search()))
    assert "layout" in reports[0].errors[0]
    admin = w.sent_to_admin()
    assert len(admin) == 1 and "layout" in admin[0].text.lower()


def test_genuinely_empty_result_is_silent(store: Store, clock: FakeClock):
    w = World()
    w.search_override = fixture_text("search_empty.html")
    seeded(store)
    reports = cycle(w, clock, store, make_config(make_search()))
    assert reports[0].errors == []
    assert w.nothing_sent()


def test_layout_change_on_first_run_does_not_seed(store: Store, clock: FakeClock):
    w = World()
    w.search_override = "<html><body>nope</body></html>"
    cycle(w, clock, store, make_config(make_search()))
    assert not store.is_seeded("rad")


def test_admin_warnings_rate_limited_to_once_per_hour(store: Store, clock: FakeClock):
    w = World()
    w.search_status = 429
    state = RuntimeState()
    cfg = make_config(make_search())
    seeded(store)
    for _ in range(4):  # several backoff expiries inside the hour
        cycle(w, clock, store, cfg, state=state)
        clock.now = max(state.searches["rad"].next_due, clock.now)
        if clock.now - 1000.0 > 3000:
            break
    assert len(w.sent_to_admin()) == 1
    clock.now = state.last_warning["blocked"] + 3601
    state.searches["rad"].next_due = 0
    cycle(w, clock, store, cfg, state=state)
    assert len(w.sent_to_admin()) == 2


def test_warning_rate_limit_is_per_kind(store: Store, clock: FakeClock):
    w = World()
    state = RuntimeState()
    cfg = make_config(make_search())
    seeded(store)
    w.search_status = 429
    cycle(w, clock, store, cfg, state=state)
    w.search_status = None
    w.search_override = "<html><body>x</body></html>"
    state.searches["rad"].next_due = 0
    cycle(w, clock, store, cfg, state=state)
    assert len(w.sent_to_admin()) == 2


def test_no_admin_chat_means_warning_is_only_logged(store: Store, clock: FakeClock):
    w = World()
    w.search_status = 403
    seeded(store)
    cycle(w, clock, store, make_config(make_search(), admin=False))
    assert w.nothing_sent()


def test_problem_in_one_search_does_not_stop_others(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    orig = w._handle

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "www.kleinanzeigen.de" and "/s-broken/" in req.url.path:
            return httpx.Response(403)
        return orig(req)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seeded(store, "bad", "good")
    cfg = make_config(make_search(name="bad", location="Broken", location_id=1),
                      make_search(name="good"))
    reports = run_cycle(cfg, store, client, clock=clock, sleep=clock.sleep)
    assert [r.name for r in reports] == ["bad", "good"]
    assert reports[0].errors and not reports[1].errors
    assert any(r.method == "sendMessage" and "Nachhilfe" in r.text for r in w.sent)


def test_unexpected_exception_in_one_search_is_isolated(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    orig = w._handle

    def handler(req: httpx.Request) -> httpx.Response:
        if "/s-broken/" in req.url.path:
            raise RuntimeError("boom")
        return orig(req)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seeded(store, "bad", "good")
    cfg = make_config(make_search(name="bad", location="Broken", location_id=1),
                      make_search(name="good"))
    reports = run_cycle(cfg, store, client, clock=clock, sleep=clock.sleep)
    assert reports[0].errors and not reports[1].errors
    assert w.sent


def test_listing_404_is_skipped_and_retried_next_cycle(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"), item("private_vb"))
    w.add_listing("private_vb")  # no_photos missing -> 404
    seeded(store)
    cfg = make_config(make_search())
    reports = cycle(w, clock, store, cfg)
    assert reports[0].errors
    assert any(r.method == "sendMediaGroup" for r in w.sent)
    w.add_listing("no_photos")
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert any("Nachhilfe" in (r.json or {}).get("text", "") for r in w.sent)


# ---- ticket 07: pacing and scheduling -------------------------------------------------
def test_random_2_to_5_second_pauses_between_kleinanzeigen_requests(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"), item("private_vb"), item("commercial"))
    for n in ("no_photos", "private_vb", "commercial"):
        w.add_listing(n)
    seeded(store)
    # dry run: no Telegram sends, so only Kleinanzeigen pacing sleeps are recorded
    cycle(w, clock, store, make_config(make_search()), dry_run=True)
    n_requests = len(w.ka_requests)
    assert n_requests == 4
    assert len(clock.sleeps) == n_requests - 1
    assert all(2.0 <= s <= 5.0 for s in clock.sleeps)
    assert len(set(clock.sleeps)) > 1


def test_next_due_is_about_five_minutes_with_jitter(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    seeded(store)
    cfg = make_config(make_search())
    intervals = set()
    for seed in range(30):
        st = RuntimeState()
        t0 = clock()
        run_cycle(cfg, store, w.client, clock=clock, sleep=lambda s: None,
                  state=st, rng=random.Random(seed))
        intervals.add(round(st.searches["rad"].next_due - t0))
    assert min(intervals) >= 210 and max(intervals) <= 390
    assert max(intervals) - min(intervals) > 50  # actually randomised


def test_next_due_uses_the_configured_interval(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    seeded(store)
    cfg = replace(make_config(make_search()), interval=1000.0)
    intervals = set()
    for seed in range(30):
        st = RuntimeState()
        t0 = clock()
        run_cycle(cfg, store, w.client, clock=clock, sleep=lambda s: None,
                  state=st, rng=random.Random(seed))
        intervals.add(round(st.searches["rad"].next_due - t0))
    assert min(intervals) >= 700 and max(intervals) <= 1300
    assert max(intervals) > 390  # not the default 300 s


def test_search_not_polled_before_due(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    seeded(store)
    st = RuntimeState()
    cfg = make_config(make_search())
    assert len(cycle(w, clock, store, cfg, state=st)) == 1
    clock.advance(100)
    assert cycle(w, clock, store, cfg, state=st) == []
    clock.advance(300)
    assert len(cycle(w, clock, store, cfg, state=st)) == 1


def test_searches_are_scheduled_independently(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    seeded(store, "a", "b")
    st = RuntimeState()
    cfg = make_config(make_search(name="a"), make_search(name="b"))
    cycle(w, clock, store, cfg, state=st)
    st.searches["a"].next_due = clock() + 5000
    clock.advance(10_000)
    st.searches["a"].next_due = clock() + 1
    assert [r.name for r in cycle(w, clock, store, cfg, state=st)] == ["b"]


def test_cookies_set_by_the_site_are_not_replayed(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    orig = w._handle
    seen_cookie: list[bool] = []

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.host == "www.kleinanzeigen.de":
            seen_cookie.append("cookie" in req.headers)
            resp = orig(req)
            resp.headers["set-cookie"] = "__ka_vip-astro-v1=enabled; Path=/"
            return resp
        return orig(req)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    seeded(store)
    run_cycle(make_config(make_search()), store, client, clock=clock, sleep=clock.sleep)
    # search page 1, its (empty) page 2 because the new listing was not known, the listing
    assert len(seen_cookie) == 3 and not any(seen_cookie)


# ---- review fixes ---------------------------------------------------------------------
def test_messages_disable_link_previews_with_current_parameter(store: Store, clock: FakeClock):
    w = one_listing_world()
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    assert w.sent[0].json is not None
    assert w.sent[0].json["link_preview_options"] == {"is_disabled": True}
    assert "disable_web_page_preview" not in w.sent[0].json


def _album_ok_description_fails(w: World) -> None:
    w.tg_script = lambda r, n: httpx.Response(400) if r.method == "sendMessage" else None


def test_partial_send_resumes_with_only_the_description(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    seeded(store)
    cfg = make_config(make_search())
    _album_ok_description_fails(w)
    cycle(w, clock, store, cfg)
    assert [r.method for r in w.sent] == ["sendMediaGroup"]
    rec = store.get("rad", listing_id("private_vb"))
    prog = store.posts.progress(post_key("rad", listing_id("private_vb")))
    assert rec is not None and not rec.notified and prog.album_sent and prog.chunks_sent == 0
    w.tg_script = lambda r, n: None
    photo_downloads = len(w.image_requests)
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage"]
    assert len(w.image_requests) == photo_downloads  # album is not rebuilt either
    rec = store.get("rad", listing_id("private_vb"))
    assert rec is not None and rec.notified
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) == 2


def test_partial_send_resumes_after_the_chunks_already_sent(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    long_text = "\n".join(f"Zeile {i:04d} " + "x" * 80 for i in range(120))  # > 2 chunks
    w.add_listing("no_photos", with_description(listing_html("no_photos"), long_text))
    seeded(store)
    cfg = make_config(make_search())
    w.tg_script = lambda r, n: httpx.Response(400) if n == 3 else None  # call 1 drains updates
    cycle(w, clock, store, cfg)
    assert len(w.sent) == 1
    w.tg_script = lambda r, n: None
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) >= 3
    joined = "".join(r.text for r in w.sent)
    assert joined.count("Zeile 0000") == 1 and joined.count("Zeile 0119") == 1
    assert "".join(r.text for r in w.sent[1:]).startswith(w.sent[1].text)
    rec = store.get("rad", listing_id("no_photos"))
    assert rec is not None and rec.notified


# description / title / teaser / price triggers
def _changed_world(teaser: str, description: str, price: str | None = None) -> World:
    w = World()
    w.set_search(item("no_photos", teaser=teaser))
    page = with_description(listing_html("no_photos"), description)
    w.add_listing("no_photos", with_price(page, price) if price is not None else page)
    return w


def _listing_opens(w: World) -> int:
    return sum(r.url.path.startswith("/s-anzeige/") for r in w.ka_requests)


def test_changed_teaser_alone_reopens_but_does_not_notify_unchanged_listing(
    store: Store, clock: FakeClock
):
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    seeded(store)
    w = _changed_world("old", "Gebraucht.")
    cycle(w, clock, store, cfg)
    assert _listing_opens(w) == 1
    w.set_search(item("no_photos", teaser="new"))
    reports = cycle(w, clock, store, cfg, state=RuntimeState())
    assert _listing_opens(w) == 2 and reports[0].opened == 1
    assert w.sent == []
    cycle(w, clock, store, cfg, state=RuntimeState())  # new teaser is remembered
    assert _listing_opens(w) == 2


def test_changed_description_alone_is_not_noticed_without_teaser_change(
    store: Store, clock: FakeClock
):
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    seeded(store)
    w = _changed_world("same", "Gebraucht.")
    cycle(w, clock, store, cfg)
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "Jetzt unbenutzt!"))
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert _listing_opens(w) == 1 and w.sent == []


def test_reopened_listing_with_changed_title_is_rematched(store: Store, clock: FakeClock):
    import re

    cfg = make_config(make_search(match={"all": ["neuwertig"]}))
    seeded(store)
    w = _changed_world("same", "Gebraucht.")
    cycle(w, clock, store, cfg)
    w.set_search(Item(listing_id("no_photos"), title="Rad neuwertig", teaser="same"))
    page = re.sub(r'(id="viewad-title"[^>]*>)(.*?)(</h1>)',
                  lambda m: m.group(1) + "Rad neuwertig" + m.group(3),
                  w.listings[listing_id("no_photos")], count=1, flags=re.DOTALL)
    w.add_listing("no_photos", page)
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) == 1


def test_reopened_listing_with_changed_price_is_rematched(store: Store, clock: FakeClock):
    cfg = make_config(make_search(match={"price": {"max": 50}}))
    seeded(store)
    w = _changed_world("old", "Gebraucht.", price="99 €")
    cycle(w, clock, store, cfg)
    assert w.sent == []
    w.set_search(item("no_photos", teaser="new"))
    w.add_listing(
        "no_photos",
        with_price(with_description(listing_html("no_photos"), "Gebraucht."), "40 €"),
    )
    cycle(w, clock, store, cfg, state=RuntimeState())
    assert len(w.sent) == 1


def test_warning_send_failure_does_not_silence_the_warning(store: Store, clock: FakeClock):
    w = World()
    w.search_status = 429
    state = RuntimeState()
    cfg = make_config(make_search())
    seeded(store)
    w.tg_script = lambda r, n: httpx.Response(400)
    reports = cycle(w, clock, store, cfg, state=state)  # must not raise
    assert "blocked" in reports[0].errors[0]
    assert "blocked" not in state.last_warning
    w.tg_script = lambda r, n: None
    clock.now = state.searches["rad"].next_due
    cycle(w, clock, store, cfg, state=state)
    assert len(w.sent_to_admin()) == 1
    assert "blocked" in state.last_warning


def test_stop_request_finishes_current_search_and_skips_the_rest(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("no_photos"))
    w.add_listing("no_photos")
    seeded(store, "a", "b")
    stop = {"now": False}

    def script(r, n):
        if r.method == "getUpdates":
            return None
        stop["now"] = True  # "SIGTERM" arrives while the first notification is in flight
        return None

    w.tg_script = script
    cfg = make_config(make_search(name="a"), make_search(name="b"))
    cycle(w, clock, store, cfg, should_stop=lambda: stop["now"])
    rec = store.get("a", listing_id("no_photos"))
    assert rec is not None and rec.notified
    assert store.get("b", listing_id("no_photos")) is None
    assert len(w.sent) == 1


def test_listing_description_mentioning_captcha_still_matches(store: Store, clock: FakeClock):
    w = one_listing_world(description="Kein Captcha, Access denied? Unbenutzt.")
    seeded(store)
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    reports = cycle(w, clock, store, cfg)
    assert reports[0].errors == []
    assert [r.method for r in w.sent] == ["sendMessage"]
    assert w.sent_to_admin() == []


# ---- Telegram pacing: >= 2 s between consecutive sends ----------------------------------
def test_telegram_sends_are_at_least_two_seconds_apart(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("private_vb"), item("top"))
    long_text = "\n".join(f"Zeile {i:04d} " + "x" * 80 for i in range(120))  # several chunks
    for name in ("private_vb", "top"):
        w.add_listing(name, with_description(listing_html(name), long_text))
    stamps: list[float] = []

    def script(req, n):  # records fake-clock time of every Telegram send
        if req.method != "getUpdates":
            stamps.append(clock.now)
        return None

    w.tg_script = script
    seeded(store)
    cycle(w, clock, store, make_config(make_search()))
    methods = [r.method for r in w.sent]
    assert methods.count("sendMediaGroup") == 2
    assert methods.count("sendMessage") >= 4
    assert len(stamps) == len(w.sent)
    assert all(b - a >= 2.0 for a, b in zip(stamps, stamps[1:]))


# ---- channel posts with the description as comments --------------------------------------
CHANNEL = -1001111111111
GROUP = -1002222222222
LONG_TEXT = "\n".join(f"Zeile {i:04d} " + "x" * 80 for i in range(120))  # several chunks


class Comments:
    """A long-running poster (startup discovery done once) driven through run_cycle."""

    def __init__(self, w: World, clock: FakeClock, store: Store, cfg: Config) -> None:
        w.clock = clock
        self.w, self.clock, self.store, self.cfg = w, clock, store, cfg
        self.ka = KaClient(w.client, clock.sleep, random.Random(1))
        self.poster = make_poster(w.client, TOKEN, clock.sleep, self.ka, clock, store)
        self.poster.discover([cfg.default_chat_id, *(s.chat_id for s in cfg.searches)])

    def cycle(self, **kw) -> list[SearchReport]:
        return run_cycle(
            self.cfg, self.store, self.w.client, clock=self.clock, sleep=self.clock.sleep,
            rng=random.Random(1), out=lambda s: None, ka=self.ka, poster=self.poster,
            state=kw.pop("state", RuntimeState()), **kw,
        )


def channel_world(name: str = "private_vb", description: str | None = None) -> World:
    w = World()
    w.set_search(item(name))
    page = listing_html(name)
    w.add_listing(name, with_description(page, description) if description is not None else page)
    w.add_channel(CHANNEL, GROUP)
    return w


def channel_cfg() -> Config:
    return make_config(make_search(chat_id=CHANNEL))


def first_forward(w: World) -> int:
    """Forward id of the first post (the album's first photo) Telegram forwarded."""
    return w.forwards[min(w.forwards)]


def test_comments_mode_posts_album_to_channel_and_description_as_comment(
    store: Store, clock: FakeClock
):
    w = channel_world(description="Alles unbenutzt und neu.")
    seeded(store)
    c = Comments(w, clock, store, channel_cfg())
    reports = c.cycle()
    assert reports[0].errors == []
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage"]
    album, comment = w.sent
    assert album.chat_id == str(CHANNEL)
    assert comment.chat_id == GROUP
    assert comment.json is not None
    assert comment.json["reply_parameters"] == {"message_id": first_forward(w)}
    assert "Alles unbenutzt und neu." in comment.text
    assert "reply_to_message_id" not in comment.json
    updates = w.waits()
    assert len(updates) == 1 and updates[0].json is not None
    assert updates[0].json["allowed_updates"] == [
        "message", "message_reaction", "message_reaction_count", "callback_query",
        "my_chat_member"]
    assert updates[0].json["timeout"] == 5
    rec = store.get("rad", listing_id("private_vb"))
    assert rec is not None and rec.notified and store.posts.progress(post_key("rad", listing_id("private_vb"))).post_ids == tuple(
        sorted(m for (_, m) in w.forwards)
    )


def test_comments_mode_text_only_listing_posts_header_then_comment(
    store: Store, clock: FakeClock
):
    w = channel_world("no_photos", description="Beschreibung hier.")
    seeded(store)
    Comments(w, clock, store, channel_cfg()).cycle()
    assert [r.method for r in w.sent] == ["sendMessage", "sendMessage"]
    header, comment = w.sent
    assert header.chat_id == CHANNEL and "Beschreibung hier." not in header.text
    assert "Nachhilfe für Schule" in header.text
    assert comment.chat_id == GROUP and comment.text.startswith("Beschreibung hier.")
    assert comment.json is not None
    assert comment.json["reply_parameters"] == {"message_id": first_forward(w)}


def test_comments_mode_text_only_without_description_sends_just_the_header(
    store: Store, clock: FakeClock
):
    w = channel_world("no_photos", description="")
    seeded(store)
    Comments(w, clock, store, channel_cfg()).cycle()
    assert [r.method for r in w.sent] == ["sendMessage"]
    assert w.sent[0].chat_id == CHANNEL
    assert not w.waits()  # nothing to wait for


def test_every_description_chunk_replies_to_the_forward(store: Store, clock: FakeClock):
    w = channel_world(description=LONG_TEXT)
    seeded(store)
    Comments(w, clock, store, channel_cfg()).cycle()
    comments = [r for r in w.sent if r.method == "sendMessage"]
    assert len(comments) == 3
    assert all(r.chat_id == GROUP for r in comments)
    assert {json_of(r)["reply_parameters"]["message_id"] for r in comments} == {first_forward(w)}


def json_of(req) -> dict:
    assert req.json is not None
    return req.json


def test_forward_that_arrives_on_a_later_poll_is_waited_for(store: Store, clock: FakeClock):
    w = channel_world()
    w.forward_delay_polls = 2
    seeded(store)
    stamps: dict[str, float] = {}

    def script(req, n):
        stamps.setdefault(req.method, clock.now)
        return None

    w.tg_script = script
    Comments(w, clock, store, channel_cfg()).cycle()
    assert len(w.waits()) == 3
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage"]
    assert w.sent[1].json is not None
    assert w.sent[1].json["reply_parameters"] == {"message_id": first_forward(w)}
    assert stamps["sendMessage"] - stamps["sendMediaGroup"] == 10.0  # two empty 5 s long polls


def test_all_updates_are_confirmed_by_advancing_the_offset(store: Store, clock: FakeClock):
    w = channel_world()
    w.forward_delay_polls = 1
    seeded(store)
    Comments(w, clock, store, channel_cfg()).cycle()
    offsets = [json_of(q)["offset"] for q in w.waits()]
    assert offsets == [0, 0]  # the update is delivered on the second poll
    c = Comments(w, clock, store, channel_cfg())
    c.w.forward_delay_polls = 0
    c.w._posted(CHANNEL, 1)
    c.poster._poll_updates()
    assert w.last_offset == 0
    c.poster._poll_updates()
    assert w.last_offset > 100  # beyond every update id seen


def test_forward_that_never_arrives_leaves_listing_unnotified_then_recovers_without_new_album(
    store: Store, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    w = channel_world()
    w.forward_delay_polls = 10**6
    seeded(store)
    c = Comments(w, clock, store, channel_cfg())
    t0 = clock.now
    reports = c.cycle()
    assert reports[0].errors
    assert [r.method for r in w.sent] == ["sendMediaGroup"]
    polls = [q for q in w.queries if q.method == "getUpdates"]
    assert 11 <= len(polls) <= 13 and 60 <= clock.now - t0 <= 75  # ~60 s on the injected clock
    rec = store.get("rad", listing_id("private_vb"))
    prog = store.posts.progress(post_key("rad", listing_id("private_vb")))
    assert rec is not None and rec.matched and not rec.notified and prog.album_sent
    assert prog.post_ids

    w.release_forwards()
    c.cycle()
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage"]  # no second album
    assert json_of(w.sent[1])["reply_parameters"] == {"message_id": first_forward(w)}
    rec = store.get("rad", listing_id("private_vb"))
    assert rec is not None and rec.notified


def test_mapping_seen_earlier_is_reused_from_the_store(store: Store, clock: FakeClock):
    w = channel_world(description=LONG_TEXT)
    seeded(store)
    c = Comments(w, clock, store, channel_cfg())
    sent_chunks = []

    def fail_second_chunk(r, n):  # forward found, first chunk delivered, the second one fails
        if r.method == "sendMessage":
            sent_chunks.append(r)
            return httpx.Response(400) if len(sent_chunks) == 2 else None
        return None

    w.tg_script = fail_second_chunk
    c.cycle()
    assert [r.method for r in w.sent].count("sendMessage") == 1
    polls_before = len(w.waits())
    assert polls_before == 1
    w.tg_script = lambda r, n: None
    w.forward_delay_polls = 10**6  # an update could not be fetched again anyway
    w._updates.clear()
    c.cycle()
    assert len(w.waits()) == polls_before
    comments = [r for r in w.sent if r.method == "sendMessage"]
    assert len(comments) == 3  # the failed second chunk was retried, none repeated
    assert {json_of(r)["reply_parameters"]["message_id"] for r in comments} == {first_forward(w)}
    assert [r.method for r in w.sent].count("sendMediaGroup") == 1
    rec = store.get("rad", listing_id("private_vb"))
    assert rec is not None and rec.notified


def test_every_forward_seen_is_recorded_not_only_the_awaited_one(store: Store, clock: FakeClock):
    w = channel_world()
    seeded(store)
    foreign = w._posted(CHANNEL, 1)[0]["message_id"]  # someone else's channel post
    Comments(w, clock, store, channel_cfg()).cycle()
    assert store.posts.get_forward(CHANNEL, foreign) == (GROUP, w.forwards[(CHANNEL, foreign)])


def test_non_channel_targets_behave_as_before_and_never_poll(store: Store, clock: FakeClock):
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    w.add_channel(CHANNEL, GROUP)  # exists, but is not the target
    seeded(store)
    c = Comments(w, clock, store, make_config(make_search(chat_id=CHAT)))
    c.cycle()
    assert [q.method for q in w.queries if q not in w.waits()
            and json_of(q).get("timeout") != 0] == ["getChat"]  # one getChat, nothing awaited
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage"]
    assert all(str(r.chat_id) == str(CHAT) for r in w.sent)
    assert "reply_parameters" not in json_of(w.sent[1])


def test_channel_without_linked_group_posts_description_in_the_channel(
    store: Store, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    caplog.set_level("INFO")
    w = World()
    w.set_search(item("private_vb"))
    w.add_listing("private_vb")
    w.chats[CHANNEL] = {"id": CHANNEL, "type": "channel"}
    seeded(store)
    Comments(w, clock, store, make_config(make_search(chat_id=CHANNEL))).cycle()
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage"]
    assert w.sent[1].chat_id == CHANNEL and "reply_parameters" not in json_of(w.sent[1])
    assert not w.waits()
    assert "without a linked discussion group" in caplog.text


def test_discovery_logs_channel_with_comments_and_asks_once_per_distinct_chat(
    store: Store, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    caplog.set_level("INFO")
    w = channel_world()
    cfg = Config(
        (make_search(name="a", chat_id=CHANNEL), make_search(name="b", chat_id=CHANNEL)),
        TOKEN, ADMIN, CHANNEL,
    )
    Comments(w, clock, store, cfg)
    assert [json_of(q)["chat_id"] for q in w.queries] == [CHANNEL]
    assert f"chat {CHANNEL} is a channel; descriptions go to its comment thread in {GROUP}" in (
        caplog.text
    )


def test_getchat_failure_is_a_clear_startup_error(store: Store, clock: FakeClock):
    w = World()
    w.chat_errors[CHANNEL] = (403, "Forbidden: bot is not a member of the channel chat")
    ka = KaClient(w.client, clock.sleep, random.Random(1))
    n = make_poster(w.client, TOKEN, clock.sleep, ka, clock, store)
    with pytest.raises(ChatLookupError, match=str(CHANNEL)):
        n.discover([CHANNEL])


def test_getupdates_is_not_delayed_by_the_gap_and_sends_stay_two_seconds_apart(
    store: Store, clock: FakeClock
):
    w = channel_world(description=LONG_TEXT)
    seeded(store)
    log: list[tuple[str, float]] = []

    def script(req, n):
        log.append((req.method, clock.now))
        return None

    w.tg_script = script
    c = Comments(w, clock, store, channel_cfg())
    log.clear()
    c.cycle()
    assert log[0][0] == "getUpdates"  # the start-of-cycle drain
    log = log[1:]
    methods = [m for m, _ in log]
    assert methods[:2] == ["sendMediaGroup", "getUpdates"]
    assert log[1][1] == log[0][1]  # the long poll starts right after the album, no gap
    sends = [t for m, t in log if m != "getUpdates"]
    assert len(sends) == 4  # album + three description chunks
    assert all(b - a >= 2.0 for a, b in zip(sends, sends[1:]))


def test_a_long_poll_counts_towards_the_gap_instead_of_adding_to_it(
    store: Store, clock: FakeClock
):
    w = channel_world()
    w.forward_delay_polls = 1  # one empty 5 s long poll, then the forward
    seeded(store)
    log: list[tuple[str, float]] = []
    w.tg_script = lambda r, n: log.append((r.method, clock.now)) or None
    Comments(w, clock, store, channel_cfg()).cycle()
    by = {m: t for m, t in log if m != "getUpdates"}
    last_poll = [t for m, t in log if m == "getUpdates"][-1]
    assert by["sendMessage"] == last_poll  # no pacing sleep on top of the poll time
    assert by["sendMessage"] - by["sendMediaGroup"] == 5.0


def test_403_in_discussion_group_logs_how_to_fix_and_does_not_resend_album(
    store: Store, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    w = channel_world()
    seeded(store)
    c = Comments(w, clock, store, channel_cfg())
    w.tg_script = lambda r, n: (
        httpx.Response(403, json={"ok": False, "description": "Forbidden: bot is not a member"})
        if r.method == "sendMessage" else None
    )
    reports = c.cycle()
    assert reports[0].errors
    assert "discussion group as an admin" in caplog.text and str(GROUP) in caplog.text
    rec = store.get("rad", listing_id("private_vb"))
    assert rec is not None and not rec.notified and store.posts.progress(post_key("rad", listing_id("private_vb"))).album_sent
    w.tg_script = lambda r, n: None
    c.cycle()
    assert [r.method for r in w.sent] == ["sendMediaGroup", "sendMessage"]
    rec = store.get("rad", listing_id("private_vb"))
    assert rec is not None and rec.notified


def test_webhook_conflict_on_getupdates_is_explained(store: Store, clock: FakeClock):
    w = channel_world()
    seeded(store)
    c = Comments(w, clock, store, channel_cfg())
    w.tg_script = lambda r, n: httpx.Response(409) if r.method == "getUpdates" else None
    reports = c.cycle()
    assert any("webhook" in e for e in reports[0].errors)
    assert [r.method for r in w.sent] == ["sendMediaGroup"]


def test_admin_warnings_stay_plain_messages_with_comments_mode(store: Store, clock: FakeClock):
    w = World()
    w.add_channel(CHANNEL, GROUP)
    w.search_status = 429
    seeded(store)
    Comments(w, clock, store, channel_cfg()).cycle()
    warnings = w.sent_to_admin()
    assert warnings and all(r.method == "sendMessage" for r in warnings)
    assert all("reply_parameters" not in json_of(r) for r in warnings)
    assert not w.waits()


def _paths(w: World) -> list[str]:
    return [r.url.path for r in w.ka_requests if not r.url.path.startswith("/s-anzeige/")]


def test_nationwide_search_polls_the_country_wide_url_and_notifies(
    store: Store, clock: FakeClock
):
    w = one_listing_world()
    seeded(store)
    cycle(w, clock, store, make_config(make_search(location=None, location_id=None,
                                                   radius_km=None, term="Rennrad Damen")))
    # page 2 is read too: the one listing is new, so the page does not end in a known one
    assert _paths(w) == ["/s-rennrad-damen/k0", "/s-seite:2/rennrad-damen/k0"]
    assert [r.method for r in w.sent] == ["sendMessage"]


def test_search_with_only_a_location_id_polls_without_a_city_slug(
    store: Store, clock: FakeClock
):
    w = one_listing_world()
    cycle(w, clock, store, make_config(make_search(location=None)))  # first run: seeds pages
    assert _paths(w)[:2] == ["/s-rennrad/k0l4233r10", "/s-seite:2/rennrad/k0l4233r10"]
    assert not any(p.startswith("/s-anzeigen/") for p in _paths(w))
    assert w.sent == []


@pytest.mark.parametrize(("kw", "page", "path"), [
    ({"location": None, "location_id": None, "radius_km": None}, 1, "/s-rennrad/k0"),
    ({"location": None, "location_id": None, "radius_km": None}, 2, "/s-seite:2/rennrad/k0"),
    ({"location": None, "location_id": None, "radius_km": None, "term": "Rennrad  Damen"}, 1,
     "/s-rennrad-damen/k0"),
    ({"location": None}, 1, "/s-rennrad/k0l4233r10"),
    ({"location": None}, 2, "/s-seite:2/rennrad/k0l4233r10"),
    ({"location": None, "term": "rennrad damen"}, 2, "/s-seite:2/rennrad-damen/k0l4233r10"),
    ({}, 1, "/s-leipzig/rennrad/k0l4233r10"),
    ({}, 2, "/s-leipzig/seite:2/rennrad/k0l4233r10"),
    ({"location": None, "location_label": "Köln - NRW"}, 1, "/s-koeln-nrw/rennrad/k0l4233r10"),
    ({"location": "!!!"}, 1, "/s-rennrad/k0l4233r10"),  # slugs to nothing: segment omitted
])
def test_search_url_forms(kw: dict, page: int, path: str):
    from ka_crawler.client import search_url

    assert search_url(make_search(**kw), page) == (
        f"https://www.kleinanzeigen.de{path}?sortingField=SORTING_DATE"
    )


@pytest.mark.parametrize(("kw", "page", "path"), [
    ({"ad_type": "offer"}, 1, "/s-leipzig/anzeige:angebote/rennrad/k0l4233r10"),
    ({"ad_type": "seek"}, 1, "/s-leipzig/anzeige:gesuche/rennrad/k0l4233r10"),
    ({"ad_type": "seek"}, 2, "/s-leipzig/anzeige:gesuche/seite:2/rennrad/k0l4233r10"),
    ({"ad_type": "any"}, 2, "/s-leipzig/seite:2/rennrad/k0l4233r10"),
    ({"ad_type": "seek", "location": None}, 1, "/s-anzeige:gesuche/rennrad/k0l4233r10"),
    ({"ad_type": "offer", "location": None}, 2,
     "/s-anzeige:angebote/seite:2/rennrad/k0l4233r10"),
    ({"ad_type": "seek", "location": None, "location_id": None, "radius_km": None}, 1,
     "/s-anzeige:gesuche/rennrad/k0"),
    ({"ad_type": "seek", "location": None, "location_id": None, "radius_km": None}, 2,
     "/s-anzeige:gesuche/seite:2/rennrad/k0"),
])
def test_search_url_with_an_ad_type(kw: dict, page: int, path: str):
    from ka_crawler.client import search_url

    assert search_url(make_search(**kw), page) == (
        f"https://www.kleinanzeigen.de{path}?sortingField=SORTING_DATE"
    )


# ---- paging down to known listings ------------------------------------------------------
def ads(*ids: int, top: bool = False) -> list[Item]:
    return [Item(str(i), f"title {i}", f"teaser {i}", top) for i in ids]


def paged_world(*pages: list[Item]) -> World:
    w = World()
    for n, items in enumerate(pages, 1):
        w.set_search(*items, page=n)
        for it in items:
            w.listings[it.ad_id] = listing_html("no_photos")
    return w


def know(store: Store, *ids: int) -> None:
    seeded(store)
    for i in ids:
        store.save("rad", str(i), teaser_hash=_hash(f"title {i}", f"teaser {i}"),
                   desc_hash=None, matched=False, notified=False)


def pages_read(w: World) -> list[int]:
    return [int(m.group(1)) if (m := re.search(r"seite:(\d+)/", r.url.path)) else 1
            for r in w.ka_requests if not r.url.path.startswith("/s-anzeige/")]


def opened(w: World) -> list[int]:
    return [int(r.url.path.rsplit("/", 1)[1].split("-")[0])
            for r in w.ka_requests if r.url.path.startswith("/s-anzeige/")]


def poll(w: World | httpx.Client, clock: FakeClock, store: Store, **kw) -> list[SearchReport]:
    client = w if isinstance(w, httpx.Client) else w.client
    return run_cycle(make_config(make_search()), store, client, clock=clock, sleep=clock.sleep,
                     rng=random.Random(1), out=lambda s: None, **kw)


def failing_pages(w: World, status: int, page: int = 2) -> httpx.Client:
    def handler(req: httpx.Request) -> httpx.Response:
        if f"/seite:{page}/" in req.url.path:
            w.ka_requests.append(req)
            return httpx.Response(status, text="no")
        return w._handle(req)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_one_page_is_enough_when_its_last_listing_is_known(store: Store, clock: FakeClock):
    w = paged_world(ads(1, 2, 3), ads(4, 5))
    know(store, 3)
    poll(w, clock, store)
    assert pages_read(w) == [1] and opened(w) == [1, 2]  # one page: page order


def test_next_page_is_read_when_the_last_listing_is_unknown_and_new_ones_there_are_sent(
    store: Store, clock: FakeClock
):
    w = paged_world(ads(1, 2), ads(3, 4))
    know(store, 4)
    poll(w, clock, store)
    assert pages_read(w) == [1, 2]
    assert opened(w) == [3, 2, 1]  # oldest first
    assert len(w.sent) == 3


def test_a_known_bumped_listing_high_on_the_page_does_not_stop_paging(
    store: Store, clock: FakeClock
):
    w = paged_world(ads(9, 1, 2), ads(3, 4))
    know(store, 9, 4)
    poll(w, clock, store)
    assert pages_read(w) == [1, 2] and opened(w) == [3, 2, 1]


def test_a_trailing_top_listing_is_ignored_by_the_stop_rule(store: Store, clock: FakeClock):
    w = paged_world(ads(1, 2) + ads(7, top=True), ads(3))
    know(store, 2)  # the last organic listing is known; the TOP ad after it is not
    poll(w, clock, store)
    assert pages_read(w) == [1] and opened(w) == [1, 7]


def test_a_page_of_only_top_listings_stops_paging(store: Store, clock: FakeClock):
    w = paged_world(ads(1, 2, top=True), ads(3))
    seeded(store)
    poll(w, clock, store)
    assert pages_read(w) == [1]


def test_the_page_limit_of_a_poll_is_configurable(store: Store, clock: FakeClock):
    w = paged_world(*(ads(10 * n + 1, 10 * n + 2) for n in range(7)))
    seeded(store)
    cfg = replace(make_config(make_search()), max_pages=2)
    run_cycle(cfg, store, w.client, clock=clock, sleep=clock.sleep, rng=random.Random(1),
              out=lambda s: None)
    assert pages_read(w) == [1, 2]


def test_the_first_run_reads_the_configured_number_of_seed_pages(
    store: Store, clock: FakeClock
):
    w = paged_world(*(ads(10 * n + 1, 10 * n + 2) for n in range(7)))
    cfg = replace(make_config(make_search()), seed_pages=1)
    run_cycle(cfg, store, w.client, clock=clock, sleep=clock.sleep, rng=random.Random(1),
              out=lambda s: None)
    assert pages_read(w) == [1]


def test_paging_stops_at_five_pages_with_a_warning(
    store: Store, clock: FakeClock, caplog: pytest.LogCaptureFixture
):
    w = paged_world(*(ads(10 * n + 1, 10 * n + 2) for n in range(7)))
    seeded(store)
    reports = poll(w, clock, store)
    assert pages_read(w) == [1, 2, 3, 4, 5]
    assert reports[0].seen == 10 and len(opened(w)) == 10
    assert caplog.text.count("listings may have been missed") == 1


def test_a_repeated_last_page_stops_paging(store: Store, clock: FakeClock):
    w = paged_world(ads(1), ads(2), ads(2))
    seeded(store)
    reports = poll(w, clock, store)
    assert pages_read(w) == [1, 2, 3] and opened(w) == [2, 1] and reports[0].seen == 2


def test_an_empty_further_page_is_no_layout_problem(store: Store, clock: FakeClock):
    w = paged_world(ads(1))
    seeded(store)
    poll(w, clock, store)
    assert pages_read(w) == [1, 2] and opened(w) == [1]
    assert w.sent_to_admin() == []


def test_failed_second_page_still_handles_the_first(store: Store, clock: FakeClock):
    w = paged_world(ads(1, 2), ads(3))
    seeded(store)
    reports = poll(failing_pages(w, 500), clock, store)
    assert opened(w) == [1, 2] and len(w.sent) == 2  # one page only: today's order
    assert any("seite:2" in e for e in reports[0].errors)


def test_blocked_second_page_handles_nothing_and_the_next_poll_catches_up(
    store: Store, clock: FakeClock
):
    w = paged_world(ads(1, 2), ads(3))
    seeded(store)
    poll(failing_pages(w, 429), clock, store)
    assert opened(w) == [] and [r for r in w.sent if r.chat_id == CHAT] == []
    assert store.get("rad", "1") is None
    poll(w, clock, store, state=RuntimeState())
    assert sorted(opened(w)) == [1, 2, 3]
    assert len([r for r in w.sent if r.chat_id == CHAT]) == 3


def test_interrupted_multi_page_cycle_is_completed_without_gaps_or_repeats(
    store: Store, clock: FakeClock
):
    w = paged_world(ads(1, 2), ads(3, 4))
    know(store, 4)
    poll(w, clock, store, should_stop=lambda: len(opened(w)) >= 1)
    assert opened(w) == [3] and len(w.sent) == 1  # the oldest unknown one first
    poll(w, clock, store, state=RuntimeState())
    assert sorted(opened(w)) == [1, 2, 3] and len(w.sent) == 3
    assert len({r.text for r in w.sent}) == 3  # each listing exactly once


def test_telegram_failure_midway_is_completed_next_cycle(store: Store, clock: FakeClock):
    w = paged_world(ads(1, 2), ads(3, 4))
    know(store, 4)
    sends = []

    def script(r: object, n: int) -> httpx.Response | None:
        if getattr(r, "method") == "sendMessage":
            sends.append(1)
            return httpx.Response(400) if len(sends) >= 2 else None
        return None

    w.tg_script = script
    poll(w, clock, store)
    assert len(w.sent) == 1  # listing 3 went out, listing 2 failed
    w.tg_script = lambda r, n: None
    poll(w, clock, store, state=RuntimeState())
    assert len(w.sent) == 3
    assert store.get("rad", "1") is not None and store.get("rad", "3").notified  # type: ignore[union-attr]


def test_dry_run_reads_page_one_only(store: Store, clock: FakeClock):
    w = paged_world(ads(1, 2), ads(3, 4))
    poll(w, clock, store, dry_run=True)
    assert pages_read(w) == [1]


# ---- ticket 05 of the Admin chat: re-seeding a Watch -----------------------------------------
def test_reseed_forgets_the_listings_and_seeds_silently_again_even_with_backfill(
    store: Store, clock: FakeClock
):
    w = one_listing_world(description="unbenutzt")
    cfg = make_config(make_search(backfill=True, match={"all": ["unbenutzt"]}))
    cycle(w, clock, store, cfg)
    assert len(w.sent) == 1
    w.set_search(item("no_photos"), item("private_vb"))
    w.add_listing("private_vb", with_description(listing_html("private_vb"), "unbenutzt"))
    store.reseed("rad")
    assert store.is_quiet("rad")
    state = RuntimeState()
    cycle(w, clock, store, cfg, state=state)
    assert len(w.sent) == 1  # nothing new was posted, not even the unseen matching one
    assert store.is_seeded("rad") and not store.is_quiet("rad")
    assert store.get("rad", listing_id("private_vb")) is not None
    cycle(w, clock, store, cfg, state=state)  # the next poll is an ordinary one
    assert len(w.sent) == 1


def test_a_reseed_keeps_the_record_of_a_hearted_listing(store: Store, clock: FakeClock):
    w = one_listing_world(description="unbenutzt")
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    seeded(store)
    cycle(w, clock, store, cfg)
    ad = listing_id("no_photos")
    store.set_watched(ad, True)
    store.reseed("rad")
    assert not store.is_seeded("rad") and store.get("rad", ad) is not None
    state = RuntimeState()
    cycle(w, clock, store, cfg, state=state)
    rec = store.get("rad", ad)
    assert rec is not None and rec.notified and rec.watched  # not reset to a stub
    assert len(w.sent) == 1  # and not posted a second time


def test_two_threads_share_one_client_one_request_at_a_time():
    import threading
    import time

    inside = 0
    overlapped = False

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal inside, overlapped
        inside += 1
        overlapped = overlapped or inside > 1
        time.sleep(0.01)
        inside -= 1
        return httpx.Response(200, json={})

    ka = KaClient(httpx.Client(transport=httpx.MockTransport(handler)), lambda s: None,
                  random.Random(1))
    threads = [threading.Thread(target=lambda: [ka.get_json("https://x/y") for _ in range(5)])
               for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not overlapped


# ---- "Post current matches" -------------------------------------------------------------------
def _post_now_world() -> World:
    w = World()
    w.set_search(item("no_photos"), item("private_vb"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "unbenutzt"))
    w.add_listing("private_vb", with_description(listing_html("private_vb"), "unbenutzt"))
    return w


def test_post_current_posts_the_matches_that_have_no_post_once(store: Store, clock: FakeClock):
    w = _post_now_world()
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    state = RuntimeState()
    cycle(w, clock, store, cfg, state=state)  # the first run records them silently
    assert w.nothing_sent()
    state.post_current.add("rad")
    state.for_search("rad").next_due = 0
    cycle(w, clock, store, cfg, state=state)
    assert len([r for r in w.sent if r.method == "sendMessage"]) == 2
    assert "rad" not in state.post_current
    # pressing again: what has a Post is not posted again
    state.post_current.add("rad")
    state.for_search("rad").next_due = 0
    cycle(w, clock, store, cfg, state=state)
    assert len([r for r in w.sent if r.method == "sendMessage"]) == 2


def test_post_current_judges_by_the_new_rule_what_was_turned_down_before(
    store: Store, clock: FakeClock
):
    w = _post_now_world()
    state = RuntimeState()
    cycle(w, clock, store, make_config(make_search(match={"all": ["nichtda"]})), state=state)
    state.for_search("rad").next_due = 0
    cycle(w, clock, store, make_config(make_search(match={"all": ["nichtda"]})), state=state)
    assert w.nothing_sent()  # judged and turned down
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))  # the edited rule
    state.post_current.add("rad")
    state.for_search("rad").next_due = 0
    cycle(w, clock, store, cfg, state=state)
    assert len([r for r in w.sent if r.method == "sendMessage"]) == 2


def test_an_interrupted_post_current_stays_pending(store: Store, clock: FakeClock):
    w = _post_now_world()
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    state = RuntimeState()
    cycle(w, clock, store, cfg, state=state)
    state.post_current.add("rad")
    state.for_search("rad").next_due = 0
    w.search_status = 429
    cycle(w, clock, store, cfg, state=state)
    assert "rad" in state.post_current
    assert [r for r in w.sent if str(r.chat_id) == str(CHAT)] == []  # (the admin got a warning)


# ---- "Post current matches": progress ---------------------------------------------------------
class Progress:
    """Records what a pass tells its listener, as tuples."""

    def __init__(self) -> None:
        self.events: list[tuple] = []

    def reading(self, watch: str, page: int | None = None, pages: int | None = None) -> None:
        self.events.append(("reading", watch, page, pages))

    def checking(self, watch: str, done: int, total: int, posted: int) -> None:
        self.events.append(("checking", watch, done, total, posted))

    def finished(self, watch: str, checked: int, posted: int) -> None:
        self.events.append(("finished", watch, checked, posted))

    def interrupted(self, watch: str, done: int, total: int | None, posted: int,
                    reason: str | None) -> None:
        self.events.append(("interrupted", watch, done, total, posted, reason))


def _pending_post_now(store: Store, clock: FakeClock) -> tuple[World, Config, RuntimeState]:
    w = _post_now_world()
    cfg = make_config(make_search(match={"all": ["unbenutzt"]}))
    state = RuntimeState()
    cycle(w, clock, store, cfg, state=state)  # the first run records them silently
    state.post_current.add("rad")
    state.for_search("rad").next_due = 0
    return w, cfg, state


def test_post_current_reports_reading_checking_and_the_end(store: Store, clock: FakeClock):
    w, cfg, state = _pending_post_now(store, clock)
    progress = Progress()
    cycle(w, clock, store, cfg, state=state, progress=progress)
    pages = cfg.seed_pages
    assert progress.events[0] == ("reading", "rad", 1, pages)
    assert [e for e in progress.events if e[0] == "reading"][-1][2] <= pages
    assert progress.events[progress.events.index(("checking", "rad", 0, 2, 0)):] == [
        ("checking", "rad", 0, 2, 0), ("checking", "rad", 1, 2, 1),
        ("checking", "rad", 2, 2, 2), ("finished", "rad", 2, 2),
    ]


def test_post_current_counts_only_what_it_posted(store: Store, clock: FakeClock):
    w, cfg, state = _pending_post_now(store, clock)
    cycle(w, clock, store, cfg, state=state)  # posts both
    state.post_current.add("rad")
    state.for_search("rad").next_due = 0
    progress = Progress()
    cycle(w, clock, store, cfg, state=state, progress=progress)  # pressed again: nothing new
    assert progress.events[-1] == ("finished", "rad", 2, 0)


def test_post_current_with_nothing_online_is_finished_with_nothing_checked(
    store: Store, clock: FakeClock
):
    w = World()
    w.search_override = fixture_text("search_empty.html")
    cfg = make_config(make_search())
    state = RuntimeState()
    seeded(store)
    state.post_current.add("rad")
    progress = Progress()
    cycle(w, clock, store, cfg, state=state, progress=progress)
    assert progress.events[-1] == ("finished", "rad", 0, 0) and not state.post_current


def test_an_interrupted_post_current_reports_where_it_stopped(store: Store, clock: FakeClock):
    w, cfg, state = _pending_post_now(store, clock)
    progress = Progress()
    w.search_status = 429
    cycle(w, clock, store, cfg, state=state, progress=progress)
    [last] = [e for e in progress.events if e[0] == "interrupted"]
    assert last[:5] == ("interrupted", "rad", 0, None, 0) and "blocked" in last[5]
    assert "rad" in state.post_current


def test_a_failed_send_interrupts_the_post_current_after_what_was_done(
    store: Store, clock: FakeClock
):
    w, cfg, state = _pending_post_now(store, clock)
    progress = Progress()
    w.tg_script = lambda req, n: httpx.Response(400, json={"ok": False, "description": "no"})
    cycle(w, clock, store, cfg, state=state, progress=progress)
    kind, _, done, total, posted, reason = progress.events[-1]
    assert (kind, done, total, posted) == ("interrupted", 0, 2, 0) and "telegram" in reason
    assert "rad" in state.post_current
    w.tg_script = lambda req, n: None
    state.for_search("rad").next_due = 0
    cycle(w, clock, store, cfg, state=state, progress=progress)  # the next cycle goes on
    assert progress.events[-1] == ("finished", "rad", 2, 2)


def test_a_stop_request_interrupts_the_post_current(store: Store, clock: FakeClock):
    w, cfg, state = _pending_post_now(store, clock)
    progress = Progress()
    calls = iter([False, False, False, True])
    cycle(w, clock, store, cfg, state=state, progress=progress,
          should_stop=lambda: next(calls, True))
    assert progress.events[-1][0] == "interrupted" and "rad" in state.post_current


def test_progress_is_not_told_about_a_normal_poll_or_a_dry_run(store: Store, clock: FakeClock):
    w, cfg, state = _pending_post_now(store, clock)
    progress = Progress()
    state.post_current.clear()
    cycle(w, clock, store, cfg, state=state, progress=progress)
    state.post_current.add("rad")
    state.for_search("rad").next_due = 0
    cycle(w, clock, Store(":memory:"), cfg, state=state, progress=progress, dry_run=True)
    assert progress.events == [] and "rad" in state.post_current


# ---- a cycle cut short by a pending change ---------------------------------------------
def _backfill_world() -> World:
    w = World()
    w.set_search(item("no_photos"), item("private_vb"))
    w.add_listing("no_photos", with_description(listing_html("no_photos"), "unbenutzt"))
    w.add_listing("private_vb", with_description(listing_html("private_vb"), "unbenutzt"))
    return w


def _backfill_messages(clock: FakeClock) -> int:
    """How many messages the whole backfill of `_backfill_world` sends (a Post is several)."""
    w = _backfill_world()
    cycle(w, clock, Store(":memory:"),
          make_config(make_search(backfill=True, match={"all": ["unbenutzt"]})))
    return len(w.sent)


def _cut_backfill(store: Store, clock: FakeClock) -> tuple[World, RuntimeState]:
    """A first run with backfill, stopped after its first Post."""
    w = _backfill_world()
    state = RuntimeState()
    cfg = make_config(make_search(backfill=True, match={"all": ["unbenutzt"]}))
    cycle(w, clock, store, cfg, state=state, should_stop=lambda: len(w.sent) >= 1)
    assert 0 < len(w.sent) < _backfill_messages(clock)
    return w, state


def test_a_cut_backfill_is_not_seeded_nor_polled_and_resumes_without_repeats(
    store: Store, clock: FakeClock
):
    w, state = _cut_backfill(store, clock)
    assert not store.is_seeded("rad")
    assert state.for_search("rad").next_due == 0.0  # still due: the next cycle goes on at once
    cfg = make_config(make_search(backfill=True, match={"all": ["unbenutzt"]}))
    cycle(w, clock, store, cfg, state=state)
    assert store.is_seeded("rad")
    assert len(w.sent) == _backfill_messages(clock)  # each listing exactly once


def test_backfill_switched_off_mid_first_run_seeds_the_rest_silently(
    store: Store, clock: FakeClock
):
    w, state = _cut_backfill(store, clock)
    cfg = make_config(make_search(backfill=False, match={"all": ["unbenutzt"]}))
    sent = len(w.sent)
    cycle(w, clock, store, cfg, state=state)
    assert len(w.sent) == sent and store.is_seeded("rad")
    rest = store.get("rad", listing_id("private_vb"))
    assert rest is not None and not rest.notified


def test_a_filter_changed_mid_backfill_applies_to_the_rest(store: Store, clock: FakeClock):
    w, state = _cut_backfill(store, clock)
    cfg = make_config(make_search(backfill=True, match={"none": ["unbenutzt"]}))
    sent = len(w.sent)
    cycle(w, clock, store, cfg, state=state)
    assert len(w.sent) == sent and store.is_seeded("rad")  # the rest no longer matches


def test_reseed_of_an_unfinished_backfill_keeps_the_backfill_and_what_was_posted(
    store: Store, clock: FakeClock
):
    w, state = _cut_backfill(store, clock)
    store.reseed("rad")
    assert not store.is_quiet("rad")
    posted = [i for i in (listing_id("no_photos"), listing_id("private_vb"))
              if (r := store.get("rad", i)) is not None and r.notified]
    assert len(posted) == 1  # remembered: not posted again
    cfg = make_config(make_search(backfill=True, match={"all": ["unbenutzt"]}))
    cycle(w, clock, store, cfg, state=state)
    assert len(w.sent) == _backfill_messages(clock)


def test_reseed_of_a_seeded_search_still_makes_the_next_seeding_silent(
    store: Store, clock: FakeClock
):
    seeded(store)
    store.reseed("rad")
    assert store.is_quiet("rad") and not store.is_seeded("rad")


def test_a_stop_while_reading_the_pages_does_not_seed(store: Store, clock: FakeClock):
    w = _backfill_world()
    calls = iter([False, True])  # the search loop passes, the page reading is cut
    cycle(w, clock, store, make_config(make_search(backfill=False)),
          should_stop=lambda: next(calls, True))
    assert not store.is_seeded("rad") and w.nothing_sent()


def test_the_pass_says_why_it_was_cut(store: Store, clock: FakeClock):
    w, cfg, state = _pending_post_now(store, clock)
    progress = Progress()
    calls = iter([False, False, False, True])
    cycle(w, clock, store, cfg, state=state, progress=progress,
          should_stop=lambda: next(calls, True), stop_reason=lambda: "settings changed")
    assert progress.events[-1][0] == "interrupted"
    assert progress.events[-1][5] == "settings changed"
    assert "rad" in state.post_current
