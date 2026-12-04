"""Telegram posting: turns Posts into messages and keeps Hearted Posts up to date."""

from .alerts import WARNING_INTERVAL, AdminWarner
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
from .store import PostStore, forget_watch, rename_watch
from .telegram import (
    ChatLookupError,
    DiscussionAccessError,
    ForwardNotFound,
    TelegramError,
)

__all__ = [
    "ALBUM_LIMIT", "ALLOWED_UPDATES", "CAPTION_LIMIT", "MESSAGE_LIMIT", "WARNING_INTERVAL",
    "AdminWarner",
    "ChatLookupError", "ChatUse", "CommentTarget", "DiscussionAccessError", "ForwardNotFound",
    "Post", "PostKey", "PostSender", "PostStore", "forget_watch", "rename_watch", "Poster", "SendProgress", "SentMessage",
    "TelegramConfigError", "TelegramError", "check_telegram", "fit_caption", "split_text",
]
