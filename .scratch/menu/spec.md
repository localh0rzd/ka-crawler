# Spec: the Menu, editing everything from buttons

Status: ready-for-agent

Design agreed with the user on 2026-12-05 (grilling, Q1–Q12; UX pass after the mockups: flat Watches screen, location keeps its radius, plain answers in a private Admin chat, More ▸ on the card). Vocabulary: `CONTEXT-MAP.md` (**Menu**, **Admin chat**, **Watch**, **Source**, **Known chat**). Builds on `.scratch/admin-chat/spec.md` and `.scratch/onboarding/spec.md`. No ADR: none of these choices is hard to reverse.

## Problem Statement

Changing a Watch from the Admin chat means sending its complete YAML with `/edit <name>`; adding one means writing YAML by hand; Source settings work the same way with `/settings`. Only pause/resume, remove and change chat have buttons. `/edit` without a name only prints usage. I want to change every parameter of a Watch, required and optional, and the Source settings, by pressing buttons and answering short prompts, without ever writing YAML.

## Solution

A **Menu**: one Admin chat message whose inline buttons lead Home → Watch → field, rewritten in place on every press. Free-text values are given by replying to the bot's ForceReply prompt. Every field has a fitting control (toggle, choice buttons, reply prompt, term-list screen, location and category pickers). The YAML commands keep working as a power-user path.

## Decisions

1. **Scope (Q1).** Every Watch field of every Source and the Source settings (mydealz `interval`, `recheck_interval`, `expired_watch_days`) are editable from the Menu. Import and export stay commands; Home links to them only through `/help`.
2. **One message, edited in place (Q2).** `/menu` and `/start` send Home: [Watches] [Add Watch] [Chats] [Settings]. Each press edits that message (`editMessageText` + new keyboard). Every screen below Home has ⬅ Back to its parent. [Chats] opens the existing `/chats` report.
3. **Command list (Q2, Q12).** At start the bot calls `setMyCommands` with scope `BotCommandScopeChat` for the Admin chat (and again when the Admin chat moves; the old chat's list is deleted), in this order: `menu`, `list`, `add`, `edit`, `chats`, `addchat`, `settings`, `import`, `export`, `cancel`, `help`. Other chats see no admin commands.
4. **Free-text input by ForceReply (Q3).** A field needing text sends a prompt ("Send the new term for 'Bike'", with the current value) with an inline [Cancel] keyboard (and [Clear] for an optional field) instead of `force_reply`: Telegram allows one reply markup per message, so the inline keyboard wins. In a group the answer is Telegram's Reply on the prompt. The reply to that prompt is the value, whoever in the Admin chat sends it: privacy mode in a group lets the bot see replies to its messages but not plain text. Pending prompts are kept in memory, keyed by the prompt's message id, and expire after 1 hour or on restart; a reply to an expired or unknown prompt gets "That prompt expired; open the field again from /menu." `/cancel` cancels every pending prompt in the Admin chat. In a **private** Admin chat (privacy mode does not apply there) a plain message that is not a command also answers the newest pending prompt, so losing the reply box does not matter; in a group only replies count. Plain messages that are neither commands nor answers to a pending prompt stay ignored.
5. **Changes apply at once (Q4).** Each field change is validated with the Source's own check (`check_section`, exactly as `/edit` does), saved, and the Source told (`control.changed`). A change to one of the Source's `fetch_keys` (e.g. `term`, `location`) reseeds the Watch silently, as `/edit` does. A paused Watch stays paused. Invalid input saves nothing.
6. **After a reply (Q10).** When a reply is accepted, the bot deletes its prompt and the old card, and sends the updated card fresh at the bottom with a one-line note (e.g. "term changed; seeded again silently, nothing posted for what is online now"). It also deletes the user's reply if it may (a private chat or a group where it has delete rights; failure is ignored). An invalid reply gets the error (the Source's `ConfigError` text) and a fresh prompt for the same field; the old prompt is deleted.
7. **Stale presses (Q11).** Every press re-reads the Watch from the store. A Watch that was removed or renamed meanwhile turns the screen into "This Watch no longer exists." with [⬅ Watches]. Callback data stays within 64 bytes: Source name, `watch_token`, a short field code.
8. **Watches screen.** One flat list of every Watch of every Source, one button each, labelled with a short Source tag and the name (`KA · Rennrad`, `md · Kaffee`), grouped by Source, paused Watches marked ⏸. No Source-picking step. With more than 20 Watches the list pages (◀ ▶, 20 per page). `/list` opens this screen as a new Menu message. `/edit` without a name opens it too; `/edit <name>` (one line, no YAML) opens that Watch's card.
9. **Watch card (Q9).** The card text lists every field of the Watch's Source with its current value, "—" for unset, or the default in brackets (e.g. `types: deal, voucher (default)`), plus the target chat's title and paused state. Buttons, in sections:
   - **Search** (Kleinanzeigen): Term, Location, Radius (only when a location is set), Categories ▸
   - **Filters**: Match ▸ (opens a screen with All ▸, Any ▸, None ▸, Regex, Price min, Price max); Kleinanzeigen: Private only toggle; mydealz: Types ▸, Min temperature, Groups ▸, Merchants ▸, Free only toggle, Exclude local toggle
   - **Delivery**: Backfill toggle and Chat (the existing [Change chat] list, labelled "Chat") in one row
   - **Actions**: Name, Pause/Resume (▶ Start for a Watch that never ran), Post current matches, More ▸
   - **More ▸** (a screen of its own, ⬅ back to the card): Edit as YAML, Remove (with its existing Confirm/Cancel)
10. **Controls per field kind (Q7).**
    - On/off (`private_only`, `backfill`, `free_only`, `exclude_local`): a toggle showing ✅/⬜, one press flips and saves.
    - `radius_km`: [Radius] on the card opens buttons 5 10 20 30 50 100 150 200, the current one marked. Shown only when a location is set.
    - `types`: multi-select toggles Deal / Voucher / Discussion; unticking the last one is refused with a toast. [Default] clears the key.
    - Single values (`term`, `match.regex`, `min_temperature`, `match.price.min`, `match.price.max`, the mydealz intervals): reply prompt.
    - Term lists (`match.all`, `match.any`, `match.none`, `groups.include/exclude`, `merchants.include/exclude`): a screen listing each term as a [❌ term] button (removes it), [Add] (reply prompt, comma-separated terms, duplicates ignored) and [Clear all].
    - Name: reply prompt; renames with the same semantics as `/rename` (state kept, name must be unique in its Source).
    - Every optional field has [Clear], which removes the key (back to unset/default). An empty match block, price block or include/exclude block is removed altogether. Required fields (`name`, Kleinanzeigen `term`) have no [Clear].
11. **Location (Q7).** [Location] → reply prompt for a city → the bot asks Kleinanzeigen for suggestions (the same `s-ort-empfehlungen.json` lookup as today) and shows up to 8 as buttons → choosing one stores `location` (the chosen label) and `location_id` at once, keeping the current `radius_km`, and the card opens with the note and its [Radius] button. Only when no radius is set yet (the Watch was nationwide) do the radius buttons follow, and one must be picked before the location is saved. [Nationwide] removes `location`, `location_id` and `radius_km` together. No suggestion: the error and a fresh prompt. A blocked or failed lookup: the error, nothing saved.
12. **Categories (Q8).** [Categories ▸] shows the configured include and exclude ids with their names, each as a [❌] button, plus [Browse] and [Add by id]. [Browse] walks Kleinanzeigen's category tree (fetched as for validation today, cached in memory for the process's life): a level shows its subcategories as buttons and, for the current category, [Include] / [Exclude]. [Add by id] is a reply prompt for comma-separated ids, include by default. The result is checked like any edit (unknown id, include/exclude overlap, exclude leaving nothing).
13. **Adding a Watch (Q6).** [Add Watch] (and `/add` without arguments) → Source buttons → reply prompt for the name (unique in that Source) → for Kleinanzeigen a reply prompt for the term → the Watch is stored **paused** with only those fields (chat: default) and its card opens with a note "Paused until you start it." The card of a paused Watch its Source has not seeded yet (no seen items recorded) shows [▶ Start] instead of Resume, which asks [Post current matches] / [Start silently]: it resumes the Watch with `backfill` set accordingly, so the first run behaves as `/add` with or without backfill does today. `/add <source>` with YAML keeps working unchanged.
14. **Settings screen.** [Settings] → Source buttons (only Sources that have settings) → a card listing each setting with its value or default, each a reply-prompt button with [Clear]. Saved and applied as `/settings` does ("at its next cycle" / "when it starts"). `/settings` without arguments opens this screen; `/settings <source> <YAML>` keeps working.
15. **YAML stays (Q5).** [Edit as YAML] on the card sends the Watch's YAML and the `/edit <name>` instruction, as `/edit <name>` does today without a block. `/edit <name>` + YAML, `/add <source>` + YAML, `/settings <source>` + YAML, `/rename`, `/import`, `/export` are unchanged.

## Docs to update during implementation

- `README.md`: the Menu (`/menu`, Watch card, fields, adding a paused Watch, Settings screen, replies to prompts, `/cancel`); YAML commands described as the alternative path.
- `DESIGN.md` where it describes the Admin chat commands.
- `CONTEXT-MAP.md`: **Menu** is already added; update it if a term changes during implementation.

## Out of scope

- Browsing mydealz groups or merchants (no list of them is available); they are typed.
- Editing several fields as one draft with Save/Discard.
- Per-user permissions in a group Admin chat.
- Changing how import/export work.
