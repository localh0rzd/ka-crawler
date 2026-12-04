# 02: Admin chat listener with `/list` and show buttons (tracer bullet)

**What to build:** A dedicated Orchestrator thread long-polls `getUpdates` (adding `callback_query` to `allowed_updates`) and replaces the drain each Source cycle does today: hearts and automatic forwards are still queued for their Source, and Sources take them at the start of a cycle as now. Messages and button presses in the Admin chat are dispatched to commands. Everything from other chats is ignored silently (debug log). First commands: `/list` answers with the Watches per Source, each with a button; pressing it shows that Watch as YAML (same layout as its config entry). `/help` lists commands. All calls still go through the hub's lock. If no `admin_chat_id` is configured the listener only reads hearts. Spec decisions 3, 4 and 12.

**Blocked by:** 01

**Status:** ready-for-agent

- [ ] Commands answered within seconds, independent of Source intervals
- [ ] Hearts still reach the right Source; an update is confirmed only after it was recorded (as today)
- [ ] Callback queries answered (`answerCallbackQuery`) so the button stops spinning
- [ ] Tests: command from Admin chat answered; same command from another chat ignored; heart still queued; listener survives a Telegram error
- [ ] README: the Admin chat section (who may use it: anyone in it; use a private chat or trusted group), `/list`, `/help`
- [ ] No deprecated libraries or APIs
