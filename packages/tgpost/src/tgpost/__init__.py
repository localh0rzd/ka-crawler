"""Telegram posting: turns Posts into messages and keeps Hearted Posts up to date."""

from .alerts import (
    BACKOFF_BASE,
    BACKOFF_MAX,
    WARNING_INTERVAL,
    AdminWarner,
    backoff_delay,
)
from .check import ChatUse, TelegramConfigError, check_telegram
from .poster import ALLOWED_UPDATES, CommentTarget, PostSender, Poster
from .post import (
    ALBUM_LIMIT,
    CAPTION_LIMIT,
    MESSAGE_LIMIT,
    Post,
    PostKey,
    SendProgress,
    SentMessage,
    fit_caption,
    split_text,
)
from .store import PostStore
from .telegram import (
    ChatLookupError,
    DiscussionAccessError,
    ForwardNotFound,
    TelegramError,
)

__all__ = [
    "ALBUM_LIMIT", "ALLOWED_UPDATES", "BACKOFF_BASE", "BACKOFF_MAX", "CAPTION_LIMIT",
    "MESSAGE_LIMIT", "WARNING_INTERVAL", "AdminWarner", "backoff_delay",
    "ChatLookupError", "ChatUse", "CommentTarget", "DiscussionAccessError", "ForwardNotFound",
    "Post", "PostKey", "PostSender", "PostStore", "Poster", "SendProgress", "SentMessage",
    "TelegramConfigError", "TelegramError", "check_telegram", "fit_caption", "split_text",
]
