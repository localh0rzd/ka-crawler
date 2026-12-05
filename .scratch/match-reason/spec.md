# Spec: show why an item matched

Status: done

Design agreed with the user on 2026-12-05. Vocabulary: `packages/watchconfig/CONTEXT.md` (**Match rule**, **Match reason**), `packages/tgpost/CONTEXT.md` (**Post**, **Hearted copy**, **Change notice**), `CONTEXT-MAP.md` (**Source**, **Watch**).

## Problem Statement

A Post shows the item: title, price, location, link and description. It does not show which parts of my Watch's Match rule the item hit. With several `any` terms and a `regex`, I have to read the whole description to see why it came up, and I can't tell whether a rule is too loose.

## Solution

Every Post ends its caption with a **Match reason**: one line listing what the item's text hit in its Watch's Match rule.

## Decisions

1. **Both Sources.** Kleinanzeigen and mydealz both show it. The Match rule lives in `watchconfig`, so the logic that finds the hits is written once there.
2. **What it lists.** Only Match rule hits: the `all` terms found, every `any` term found, and every distinct piece of text the `regex` found. `none` is never shown, because it is about absence. Other filters (price, private_only, shipping, categories, Temperature, groups, merchants, free_only, ...) are not part of it.
3. **Order and spelling.** `all` terms, then `any` terms, then regex finds, each list without duplicates (case-insensitively). Terms are shown as configured (`ovp`, even if the listing says "OVP"). Regex finds are shown as found in the text, in typographic quotes (`„54 cm"`). The line does not name the rule parts.
4. **Where.** The last line of the caption, after the link: on album slot 0, or on the header message of a Post without photos. In Comments mode it is in the channel post.
5. **Shape.** German, one line: `🎯 Treffer: unbenutzt · ovp · „54 cm"`.
6. **Empty Match rule.** A Watch without `all`, `any` and `regex` gets no line. The Kleinanzeigen search term is not shown instead.
7. **Caption limit.** Title, price, location, link and markers are never cut for the Match reason. If the caption would exceed 1024 characters, the Match reason line is shortened and ends with `…`. If no room is left at all, it is dropped.
8. **Kept current.** When the item's text changes and the Post is updated (as today, e.g. a Hearted item's re-check), the Match reason is computed again and edited in with the rest of the caption. A change of the Match reason alone never sends a Change notice.
9. **Hearted copy.** One line per Watch the item still matches: `🎯 <Watch>: ovp · „54 cm"`. A Watch the item no longer matches loses its line. A Watch with an empty Match rule has no line. With exactly one line, it looks like the original's (`🎯 Treffer: …`, no Watch name).
10. **Existing Posts.** No mass edit when this ships. A Post gets the line the next time it is edited. Since the caption differs from the stored one, a Hearted item's Post is edited once on its next re-check. This is accepted. It sends no Change notice.
11. **Always on.** No per-Watch or Source setting.
12. **Dry run.** `--once` prints the Match reason with each match.

## Docs to update during implementation

- `DESIGN.md` "Telegram notification format": the caption ends with the Match reason after the link.
- `README.md`: one example Post with its Match reason line, if the README shows a Post.

## Out of scope

- Explaining the other filters (price, seller, category, mydealz list rules).
- Showing where in the text a term was found (title or description, surrounding snippet).
- Explaining why an item did *not* match.
- A setting to switch it off.
