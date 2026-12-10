# 01: Where each matcher of the Match rule looks (`match.in`)

**What to build:** The Match rule no longer reads one concatenated `title\ndescription`: title and description are searched separately, and each matcher (`all` / `any` / `none` / `regex`) has a scope saying where it looks: `title`, `description`, `both` or `either` (default, today's behaviour). Configurable in YAML and in the Menu.

**Status:** done

## Design

- **Config.** `match.in: {all: title, none: either, regex: description}`, each key optional, values `title` / `description` / `both` / `either`; unknown keys or values raise a `ConfigError` naming the key (`searches[0].match.in.all: expected one of title, description, both, either`). `watchconfig.MatchIn` is a `StrEnum`; `MatchRule` has `all_in` / `any_in` / `none_in` / `regex_in` (default `either`).
- **Semantics.** A term or the regex "appears" in the title (`title`), the description (`description`), in either (`either`) or in both (`both`). `all`: every term appears; `any`: at least one appears; `none`: no term appears (so `none: title` does not reject a term only in the description, and `none: both` rejects only a term in both); `regex`: the regex appears. Case-insensitive, texts searched separately.
- **API.** `MatchRule.matches(title, description)` and `hits(title, description, bold)`; `match_text` is gone. Kleinanzeigen passes `listing.title` / `listing.description`, mydealz the Thread's title and the full Thread-page description.
- **Match reason.** A term or regex find counts only in the texts its scope allows (`both`: only when it appears in each); title before description; ordering, dedup and the whole-word / widening rules are unchanged (a term found as a whole word in any counted text shows as configured, else as the first word containing it). `describe()` appends `in=all:title,regex:description` for non-default scopes only.
- **Menu.** Match screen: a cycling button per matcher (`All in: either` ...) at `("match", "in", <matcher>)`, either -> title -> description -> both; the default removes the key and an emptied `in` block (`with_value`). `ChoiceField.group` also takes `"match"`; those buttons use their own action (`cm`) that stays on the Match screen. The card and the Match screen list `All in: title` etc. only when set (`CardField.only_set`). Export / import / Edit as YAML keep `in` as it is part of the raw Watch.

## Checklist

- [x] watchconfig: `MatchIn`, parsing and errors, each scope for all / any / none / regex (incl. `both`, and `none: title` with a term only in the description), hits respect scope, `describe`
- [x] Sources: `matcher.py` of both pass title and description; one end-to-end test per Source (term only in the description with `all` scoped to the title is not posted); config tests for `in`
- [x] Menu: scope buttons cycle, save and remove the key and the emptied block, card shows non-default scopes only, export / import round-trip (`packages/watcher/tests/test_menu_match_scope.py`)
- [x] Docs: README, DESIGN.md, watchconfig CONTEXT.md
- [x] No deprecated libraries or APIs
