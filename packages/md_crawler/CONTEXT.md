# mydealz watcher

Watches new threads on mydealz.de and posts the ones matching a Watch to Telegram.

## Language

**Thread**:
One mydealz entry, identified by its thread id. Has a type: Deal, Voucher or Discussion.
_Avoid_: listing, item, offer

**Deal**:
A Thread of type Deal: a product at a price from a merchant. Only use "deal" for this type, not for Threads in general.

**Watch**:
A named set of filter rules (text match, price, temperature, groups, merchants, types) plus a target chat. A Thread matching several Watches gets one Post per Watch, but only one per chat: Watches that share a chat show it once.
_Avoid_: search (that is the Kleinanzeigen term), alert, filter

**Temperature**:
mydealz's community vote score for a Thread, in degrees. Rises and falls over the Thread's lifetime.

**Group**:
mydealz's own category of a Thread (e.g. "Lebensmittel & Haushalt", url name `food`).
_Avoid_: category (the Kleinanzeigen term)

**Expired**:
A Thread its poster or moderators marked as no longer available. Expired Threads can be reactivated.
_Avoid_: gone, deleted (a deleted Thread no longer exists at all)

**Description**:
A Thread's full text, shown as the Post's body. mydealz ellipsizes link texts (`store.steampowered.com/app…00/`); such a link shows the URL it finally leads to after all redirections instead. Links are resolved only for a Thread that matches a Watch (the match rule sees the description as read, links unresolved), so a non-matching Thread costs no link request. That resolution is stored per link and never repeated (final URLs carry per-request affiliate parameters, which would look like a changed description); when it fails, the link's own mydealz URL is shown.

**Streichpreis**:
The old price of a Thread (mydealz's `nextBestPrice`; 0 or missing means none), shown struck through after the price in the Post: `19,99 € ~~29,99 €~~ -33 %`. Change notices do not show it.
