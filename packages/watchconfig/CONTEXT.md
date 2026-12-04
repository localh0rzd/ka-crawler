# Watch config

Shared by every Source: the parts of a Watch's config that mean the same everywhere, so Sources never depend on each other. Nothing here knows about Kleinanzeigen or mydealz.

## Language

**Match rule**:
The text filter of a Watch (`match:` block): `all` terms must all appear, `any` needs at least one, `none` must not appear (case-insensitive substrings), and `regex` (compiled case-insensitively) must find something. A Source decides which text it is applied to.
_Avoid_: filter (a Watch has other filters too, such as price)

**Config error**:
An invalid config. Its message is meant for the user and names the offending key. Every Source raises this one class so the Orchestrator can handle them all alike.
