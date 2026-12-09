# 02: The chat list is cleaned up like the Menu

**What to build:** The messages `/chats` and Menu [Chats] send (one per Known chat) piled up in the Admin chat. Their ids are tracked in the shared prompt state (`Prompts.chat_list`) and retired (deleted, else keyboard stripped) when a new list is sent, a new Menu message is sent (`say(menu=True)`), or a Menu screen is edited in place (`show`). Buttons on a list entry (Set default, Remember, Ignore/Confirm/Cancel, Forget) edit that entry and keep the list. [Chats] on Home keeps Home as the live Menu message and sends the list below it. The Hearted chat / Change chat pickers (single Menu messages) and the `my_chat_member` reports (edited in place) have no such problem and are unchanged.

**Status:** done

- [x] Tests: `packages/watcher/tests/test_chat_list_cleanup.py`
- [x] Docs: `adminchat.py`, `prompts.py`, `menu.py` docstrings, DESIGN.md (Known chats), README Menu table
- [x] No deprecated libraries or APIs
