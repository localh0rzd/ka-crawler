# Spec: manage Watches and Source settings from the Admin chat

Status: ready-for-agent

Design agreed with the user on 2026-12-04. Vocabulary: `CONTEXT-MAP.md` (**Watch**, **Admin chat**, **Source**, **Orchestrator**), `packages/tgpost/CONTEXT.md`. Architecture decision: `docs/adr/0002-watches-live-in-sqlite.md`.

## Problem Statement

Every change to a Watch means editing `config.yaml` on the home server and restarting the process. I want to add, edit, remove, pause and inspect Watches, and change Source settings, from the Telegram Admin chat, with the change taking effect without a restart.

## Solution

Watches (Kleinanzeigen and mydealz) and Source settings move into the SQLite state file. The Orchestrator gets a dedicated listener that long-polls `getUpdates` and answers commands in the Admin chat within seconds. It also queues hearts for the Sources, as before. Changes apply live: the affected Source picks them up between cycles.

## Decisions

1. **Scope.** Can change: Watches of every Source (add, edit, remove, pause/resume, rename), Source-level settings (mydealz `interval`, `recheck_interval`, `expired_watch_days`) and each Source's on/off switch. Cannot change: the `telegram:` chat ids (`default_chat_id`, `admin_chat_id`) and the bot token. Those stay in the file and env.
2. **Source of truth.** SQLite. `config.yaml` holds `telegram:` only. On startup, if the database has no Watches and no Source settings yet, the YAML Source sections are imported once. Afterwards any YAML Source section is ignored, with a log warning on every start and one warning in the Admin chat. `--once` reads Watches from the database, read-only. It needs `--db`, and with an empty database it falls back to the YAML sections.
3. **Who.** Only messages and button presses in the Admin chat are handled. Anyone in that chat may change things. Commands from any other chat are ignored silently and logged at debug level. The README advises a private chat or a group of trusted people.
4. **Interaction.** Mixed:
   - Inline buttons where they are cheap: list Watches (per Source), show one, pause/resume, remove (with a Confirm step), Source on/off.
   - YAML where a Watch has many fields: `/add <source>` and `/edit <name>` take a Watch as a YAML block (or an attached `.yaml` file) in exactly the format of one entry of the config's `searches:` / `watches:` list. `/edit` replies first with the current YAML for copy-paste.
   - Source settings via `/settings <source>` with YAML of that Source's settings keys.
5. **Validation.** The same parser and `ConfigError` messages as startup. Checks that need the network run at once, and the change is accepted only if they pass: Kleinanzeigen location lookup, category ids against the tree, and the Telegram rights check for a new target chat. The reply states the result, e.g. `Leipzig → 4233 (Leipzig - Sachsen)`, chat OK.
6. **Import/export.** `/export` sends one YAML file with every Source section, in the same layout as the old config, so it can be imported again unchanged. `/import` (merge: Watches matched by name are replaced, new ones added, others untouched) and `/import replace` (Watches not in the file are removed). Both take an attached file or a YAML block, validate everything first, then show a summary ("Kleinanzeigen: adds 2, changes 1, removes 0") with Confirm / Cancel. Nothing changes before Confirm. A file with any error changes nothing.
7. **Live apply.** A change takes effect at the next cycle of the affected Source, never mid-cycle and never mid-send. Turning a Source on starts its thread; turning it off stops the thread after its current cycle. Zero enabled Sources is allowed: the process stays up and only listens to the Admin chat (fresh install: add Watches from the chat).
8. **Editing a Watch.**
   - Filter changes (match rule, price, private_only, temperature, groups, merchants, types, …) apply to new items only. Items already seen are not judged again unless their content changes, as today.
   - Changes to *what is fetched* (Kleinanzeigen `term`, `location`, `location_id`, `radius_km`, `categories`) re-seed the Watch silently, like a first run.
   - Hearted Posts are re-checked against the new rule as usual. A Post that no longer matches is deleted and stays watched, as today.
   - The reply to an edit offers a "Post current matches" button: an on-demand backfill of the matches currently online.
9. **Rename.** `/rename <old> <new>` moves all state of the Watch to the new name: seen items, Posts / Message map keys, hearts. A name is unique per Source. Edits cannot change the name.
10. **Remove.** Asks for confirmation. Posts stay in their chats untouched, Hearted Posts stop being re-checked, and the Watch's state is deleted. A later Watch with the same name counts as a first run.
11. **Pause.** A paused Watch is not polled and its Hearted Posts are not re-checked. Its state is kept. Resume continues where it left off, without re-seeding.
12. **Listener.** A dedicated Orchestrator thread long-polls `getUpdates`, adding `callback_query` to `allowed_updates`. It dispatches Admin chat commands and button presses and queues hearts and automatic forwards for the Sources as today. Sources no longer drain `getUpdates` at the start of their cycle. All Telegram calls still go through the hub's lock, so send pacing stays global.

## Docs to update during implementation

- `README.md`: configuration section (`telegram:` only, plus one-time import), the Admin chat commands, the trust note from decision 3, and the Docker note: the state volume now holds the Watches, so back it up or use `/export`.
- `config.example.yaml`: the Source sections become "imported once into the database".
- `DESIGN.md`: "Config changes require a restart" now applies only to `telegram:`.

## Out of scope

- Changing chat ids or the token from the chat.
- Per-user permissions inside the Admin chat.
- Change history or undo (use `/export` as a backup).
- A field-by-field wizard for Watches.
