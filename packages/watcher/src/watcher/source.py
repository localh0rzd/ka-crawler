"""What the Orchestrator asks of a Source, and what it gives a Source in return."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from tgpost import ChatUse, PostKey, PostSender


@dataclass(frozen=True)
class Heart:
    """A reaction on a Post of an item. `hearted`: whether the item is Hearted now, i.e. a ❤ is
    left on a message of any Post of it (Hearted belongs to the item within its Source). `key` is
    the Post that was reacted on; a Source needs only its item id."""

    key: PostKey
    hearted: bool


@dataclass(frozen=True)
class SourceContext:
    """What a running Source gets from the Orchestrator, once per start of its thread.

    `telegram` is the only way to reach Telegram: calls of all Sources are serialised onto the
    one bot and paced together. `db_path` is the shared state file: a Source opens its own
    SQLite connection to it (WAL) in the thread that uses it. `clock` / `sleep` /
    `should_stop` are the Orchestrator's, so tests and shutdown reach every Source alike
    (`sleep` returns early on stop). `should_stop` is true at shutdown and also while a change
    (a new section, a `Change`, a switch-off) waits for this Source: a cycle checks it at its
    checkpoints (between searches / items, never mid-send), stops there and leaves what is not
    done pending, so the change is applied before the next cycle starts. `stop_reason` says
    which of the two it is, in words for the user. `hearted_chat` says where Hearted items are
    copied to (the Hearted chat), read when a cycle starts.
    """

    db_path: Path
    telegram: PostSender
    clock: Callable[[], float]
    sleep: Callable[[float], None]
    should_stop: Callable[[], bool]
    stop_reason: Callable[[], str] = lambda: "shutting down"
    # the id of the Hearted chat as it is now (None: not set), read fresh: a Hearted item is
    # copied there and the copy is the Post that is kept up to date
    hearted_chat: Callable[[], int | None] = lambda: None


@dataclass(frozen=True)
class Reseed:
    """The fetch parameters of this Watch changed: forget what it has seen and seed it silently
    again, like a first run (tickets 05)."""

    watch: str


@dataclass(frozen=True)
class Forget:
    """Remove this Watch: the Orchestrator deletes it from the store and all its state (seen
    items, Message map, hearts), between two cycles of the Source; the session only drops what it
    keeps in memory for the Watch (a pending `Reseed` / `PostCurrent`, its schedule)."""

    watch: str


@dataclass(frozen=True)
class Rename:
    """Rename a Watch: the Orchestrator moves it and all its state to the new name in one
    transaction, between two cycles of the Source; the session moves what it keeps in memory
    (a pending `Reseed` / `PostCurrent`, its schedule). Reaches the session with the section
    already carrying the new name."""

    old: str
    new: str


@dataclass(frozen=True)
class StatusMessage:
    """Where the progress of a "Post current matches" request is shown: a message of the Admin
    chat that is edited in place."""

    chat_id: int | str
    message_id: int


@dataclass(frozen=True)
class PostCurrent:
    """Post what is online now and has no Post yet, at the Watch's next cycle, through the
    normal send path (the "Post current matches" button; ticket 09). Doing it twice is the
    same as doing it once. `status` is the message the progress is shown in (ticket 10); it is
    not part of the request's identity, and the newest one wins."""

    watch: str
    status: StatusMessage | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Place:
    """A location a Source offers for a city name: its id and its label ("Leipzig - Sachsen")."""

    id: int
    label: str


@dataclass(frozen=True)
class CategoryNode:
    """A category a Source offers: its id, name and parent id (None at the top)."""

    id: int
    name: str
    parent: int | None


@dataclass(frozen=True)
class Backfill:
    """The Hearted chat was set or changed: copy every Hearted item of this Source into it, at
    the next turn instead of at the schedule (the items already Hearted have no copy there yet).
    Doing it twice is the same as doing it once."""


Change = Reseed | Forget | PostCurrent | Rename | Backfill
"""A one-shot instruction to a running Source, on top of the new section it reloads. Add new
kinds here and handle them in the sessions' `apply_changes`."""


class SourceControl(Protocol):
    """What an Admin chat command may ask of the Orchestrator after it changed the store."""

    def changed(self, source: str, *changes: Change) -> None:
        """The enabled flag, settings or Watches of `source` changed in the store (write them
        first). The Orchestrator starts the Source if it should run now and does not, stops it
        if it should not, and otherwise hands the new section and `changes` to its session
        between two cycles. A cycle that is running stops early for it (at the next checkpoint
        of `SourceContext.should_stop`), so it does not go on with the old settings."""
        ...

    def chats_changed(self) -> None:
        """The Admin chat or the default chat changed in the store (write it first). Warnings
        go to the new Admin chat at once; running Sources reload, so Watches without a
        `chat_id` post to the new chats from their next cycle."""
        ...

    def copy_hearted(self) -> None:
        """The Hearted chat was set or changed (write it first): every Source copies the Hearted
        items it follows into it at its next turn, paced like any other send."""
        ...

    def is_running(self, source: str) -> bool: ...

    def check_section(self, source: str, section: Mapping[str, Any]) -> None:
        """Validate a whole Source section with the parser of the config file; raises
        `ConfigError`."""
        ...

    def check_watch(self, source: str, section: Mapping[str, Any], name: str) -> list[str]:
        """Everything startup checks about the Watch `name` of `section` (a section that holds
        it, validated or not): the parser, then the network checks that apply (places and
        categories through the Source's own client, the bot's rights in a chat not in use yet).
        Runs in the caller's thread, holds the Telegram lock only for a moment. Raises
        `ConfigError` with a message for the user; returns what to tell them about the result
        (e.g. `Leipzig → 4233 (Leipzig - Sachsen)`, `chat -100123 OK`)."""
        ...

    def suggest_places(self, source: str, query: str) -> list[Place]:
        """The places `source` knows for a city name, best first (empty: none), through the
        running Source's client and back-off like `check_watch`. Raises `ConfigError` when the
        lookup is blocked or fails, or the Source has no places."""
        ...


    def category_tree(self, source: str) -> dict[int, CategoryNode]:
        """The categories `source` knows by id, through the running Source's client and
        back-off like `suggest_places`. Raises `ConfigError` when the lookup is blocked or
        fails, or the Source has no categories."""
        ...


class SourceSession(Protocol):
    """One run of a Source inside its thread (a restart after a crash opens a new one)."""

    def due_at(self) -> float:
        """Clock time at which `poll` has work next. The thread sleeps until then; a `poll`
        must move it into the future."""
        ...

    def apply_hearts(self, hearts: Sequence[Heart]) -> None:
        """The Orchestrator read these hearts (any Source's; keep your own by `key.source`)
        since the last cycle."""
        ...

    def apply_changes(self, section: Mapping[str, Any], changes: Sequence[Change]) -> None:
        """Between two cycles, never inside one (a running cycle is stopped early for it, see
        `SourceContext.should_stop`): the Source's section in the store changed
        (`section`, in the layout of the config: settings and the Watch list; the Source is
        enabled). Replace the Watches and settings you work with, then carry out `changes`, in
        order. A `ConfigError` keeps the old configuration (the Orchestrator reports it); any
        other error restarts the session, which gets the changes again."""
        ...

    def poll(self) -> None:
        """Run the work that is due: read the site, match, send Posts. Never talks to Telegram
        except through `SourceContext.telegram`. May raise; the Orchestrator restarts the
        Source after a pause. It checks `SourceContext.should_stop` at its checkpoints and
        returns early; what it did not finish stays pending (an unfinished first run is not
        seeded) and `due_at` stays due, so the next cycle continues."""
        ...

    def recheck(self) -> None:
        """Re-check the Hearted items that are due and bring their Posts up to date. Called
        after every `poll`."""
        ...

    def download(self, url: str) -> bytes:
        """Fetch a Post photo through this Source's own HTTP client (and politeness rules)."""
        ...

    def close(self) -> None: ...


class Source(Protocol):
    """One watched website, as the Orchestrator sees it. Built from the config, holds no
    thread-bound resources: those belong to the `SourceSession`."""

    name: str

    def chat_uses(self) -> Sequence[ChatUse]:
        """Every chat the config names for this Source (for the startup check)."""
        ...

    def prepare(self, db_path: Path, sleep: Callable[[float], None]) -> None:
        """Startup, once, in the main thread, after the Telegram check: create / migrate this
        Source's tables in the state file and check the config against the live site (e.g.
        resolve places). Raises `ConfigError` for a problem the user must fix. Runs before the
        Orchestrator opens the Telegram tables, so a state file from before them can be
        migrated first."""
        ...

    def check_watch(
        self, section: Mapping[str, Any], name: str, sleep: Callable[[float], None]
    ) -> list[str]:
        """The Source's own checks of one Watch of `section`: parse it, resolve what needs the
        site. Called from the Admin chat's thread, on the running Source when there is one
        (then the check shares its client and its back-off: a Source the site blocks refuses),
        else on a Source built for the purpose (then closed). Raises `ConfigError`; returns the
        result lines."""
        ...

    def suggest_places(
        self, query: str, sleep: Callable[[float], None]
    ) -> list[Place]:
        """The Source's places for a city name, best first; same rules as `check_watch`
        (its client, its back-off). Raises `ConfigError` when the lookup is blocked or fails,
        or the Source has no places."""
        ...

    def category_tree(self, sleep: Callable[[float], None]) -> dict[int, CategoryNode]:
        """The Source's categories by id; same rules as `suggest_places`."""
        ...

    def open(self, ctx: SourceContext) -> SourceSession:
        """Start running; called inside the Source's thread."""
        ...

    def close(self) -> None:
        """Release what `prepare` opened (at shutdown)."""
        ...

    def dry_run(
        self, *, sleep: Callable[[float], None], out: Callable[[str], None]
    ) -> None:
        """One cycle against the live site, matches printed through `out`; nothing sent, no
        state written."""
        ...


SourceBuilder = Callable[[str, Mapping[str, Any]], Source]
"""Builds a Source (not yet prepared) from its name and its section of the store; raises
`ConfigError` when the section is invalid. Lets the Orchestrator start a Source that was off
and validate a section before it is saved."""
