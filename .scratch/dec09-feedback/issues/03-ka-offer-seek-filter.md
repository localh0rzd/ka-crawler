# 03: Kleinanzeigen Watches can filter offers (Angebote) and wanted ads (Gesuche)

**What to build:** A tri-state `ad_type` key on a Kleinanzeigen Watch: `any` (default, key absent), `offer`, `seek`. The site filters it: `search_url` adds `anzeige:angebote` / `anzeige:gesuche` after the city slug and before `seite:n` (`/s-leipzig/anzeige:gesuche/seite:2/rennrad/k0l4233r10`; without a city `/s-anzeige:gesuche/seite:2/rennrad/k0`). Invalid values are a ConfigError naming the choices. `ad_type` is a fetch key, so changing it reseeds the Watch. The Watch card has an `Ad type: any` cycle button (a second `ChoiceField`, any -> offer -> seek -> any; `any` removes the key) and an `Ad type` card line. `/edit`, `/export` and `/import` carry the key unchanged.

**Status:** done

- [x] Tests: `search_url` forms (city/no city, page 1/2, any/offer/seek, with category `url_id`) in `test_cycle.py` and `test_categories.py`; `test_config.py`; Menu button, reseed and the mydealz card in `test_menu_toggles.py`; `/edit` reseed in `test_add_edit.py`; import/export in `test_import.py`
- [x] Docs: DESIGN.md (config example, filter notes), README (Watch card, YAML keys), `config.py` and `search_url` docstrings
- [x] URL order checked live: no-city page-2 link on `/s-anzeige:gesuche/rennrad/k0` is `/s-anzeige:gesuche/seite:2/rennrad/k0`; the city form is inferred from it and from the site's category links (`/s-<cat>/leipzig/anzeige:gesuche/<term>/k0c..`)
- [x] No deprecated libraries or APIs
