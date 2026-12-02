"""Long-running loop."""

from __future__ import annotations

import logging
import random
import time
from collections.abc import Callable

import httpx

from .client import KaClient
from .config import Config
from .cycle import RuntimeState, run_cycle
from .notifier import Notifier
from .store import Store

log = logging.getLogger(__name__)
IDLE_TICK = 5.0


def run_forever(
    config: Config,
    store: Store,
    client: httpx.Client,
    *,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    rng: random.Random | None = None,
    should_stop: Callable[[], bool] = lambda: False,
    ka: KaClient | None = None,
) -> None:
    """Poll forever; each search keeps its own next-due time.

    `should_stop` is checked between cycles, searches and listings, never mid-send; pass a
    `sleep` that returns early on stop (e.g. `Event.wait`) for a prompt shutdown.
    `ka` is the shared client whose politeness state carries over from startup.
    Before polling, every target chat is looked up once (getChat) to find out which are
    channels with a linked discussion group; a failure raises ChatLookupError.
    """
    state = RuntimeState()
    rng = rng or random.Random()
    ka = ka if ka is not None else KaClient(client, sleep, rng)
    notifier = Notifier(client, config.bot_token or "", sleep, ka, clock, store)
    targets = [config.default_chat_id, *(s.chat_id for s in config.searches)]
    notifier.discover(c for c in targets if c is not None)
    while not should_stop():
        try:
            run_cycle(config, store, client, clock=clock, sleep=sleep, state=state, rng=rng,
                      ka=ka, should_stop=should_stop, notifier=notifier)
        except Exception:  # noqa: BLE001 - the loop must survive anything
            log.exception("poll cycle crashed; continuing")
        sleep(IDLE_TICK)
