# Watch config

Shared by every Source: the parts of a Watch's config that mean the same everywhere, so Sources never depend on each other. Nothing here knows about Kleinanzeigen or mydealz.

## Language

**Match rule**:
The text filter of a Watch (`match:` block): `all` terms must all appear, `any` needs at least one, `none` must not appear (case-insensitive substrings), and `regex` (compiled case-insensitively) must find something. Applied to a title and a description, searched separately; `in:` sets per matcher where it looks (`title`, `description`, `both`, or `either`, the default): a term or the regex "appears" there, so `none: title` rejects only a term in the title. A Source decides which title and description it applies it to.
_Avoid_: filter (a Watch has other filters too, such as price)

**Match reason**:
What an item's text hit in its Watch's Match rule: the `all` and `any` terms found and the text the `regex` matched (never `none`, which is about absence). Shown as the last line of the Post's caption, after the link, and kept current when the item's text changes. A Hearted copy shows one per Watch it still matches. A Watch with an empty Match rule has none. Other filters (price, seller, category, ...) are not part of it.
_Avoid_: explanation, why, hit list

**Config error**:
An invalid config. Its message is meant for the user and names the offending key. Every Source raises this one class so the Orchestrator can handle them all alike.
