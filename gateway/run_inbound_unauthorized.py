"""Copy and owner-side signalling for unauthorized inbound senders.

Two audiences, two rules:

* The **stranger** gets either a pairing code (behaviour ``pair``) or nothing at all (behaviour
  ``ignore``: an allowlist is configured, so any reply would leak that the bot exists).
* The **owner** is the one who can fix a mis-typed allowlist, so an ignored DM is logged at
  WARNING with the sender's ID and the allowlist / pairing-mode fix, and surfaced once per
  (platform, user) per gateway process in the platform's home channel when one is configured.
  No pairing request is minted for an ignored sender: strangers must not create server state
  when the owner has restricted access.
"""

from __future__ import annotations

import logging
from collections import OrderedDict

from agent.i18n import t
from gateway.pairing import CODE_TTL_SECONDS, _allowlist_env_for_platform

# Display names come from the stranger. Bound them and keep the mention/markdown surface small in
# the owner's channel: a name is never a reason to render a link, mention or new section.
_MAX_SENDER_NAME_CHARS = 64
# Distinct (platform, user_id) senders remembered per process; a bot rotating IDs evicts the oldest
# instead of growing the set without limit.
_MAX_SEEN_SENDERS = 2048

logger = logging.getLogger("gateway.run")


def pairing_profile_arg(pairing_store) -> str:
    """``-p <profile> `` when the store belongs to a non-default profile, else ``""``."""
    store_profile = getattr(pairing_store, "profile", None)
    if isinstance(store_profile, str) and store_profile and store_profile != "default":
        return f"-p {store_profile} "
    return ""


def pairing_code_reply(platform_name: str, code: str, profile_arg: str = "") -> str:
    """The DM a first-time sender receives: what happened, how long the code lives, what to do
    whether they are the owner or a guest, and that they must message again after approval."""
    hours = max(1, CODE_TTL_SECONDS // 3600)
    validity = t("gateway.pairing.validity_hour" if hours == 1 else "gateway.pairing.validity_hours", hours=hours)
    approve_cmd = f"hermes {profile_arg}pairing approve {platform_name} {code}"
    return t("gateway.pairing.code_reply", code=code, validity=validity, approve_cmd=approve_cmd)


def pairing_rate_limited_reply() -> str:
    return t("gateway.pairing.rate_limited")


_MASK_CHAR = "\u2022"
_MASK_KEEP_TAIL = 4


def mask_sender_id(user_id: str) -> str:
    """Mask a sender ID for the home channel: keep the last 4 characters and replace the rest with
    ``\u2022`` (IDs of 4 or fewer characters are fully masked). An email keeps its domain and the
    first character of the local part. The owner-only log keeps the full ID."""
    raw = str(user_id or "")
    local, at, domain = raw.rpartition("@")
    if at and local:
        keep = local[0] if len(local) > 1 else _MASK_CHAR
        return keep + _MASK_CHAR * (len(local) - 1) + at + domain
    if len(raw) <= _MASK_KEEP_TAIL:
        return _MASK_CHAR * len(raw)
    return _MASK_CHAR * (len(raw) - _MASK_KEEP_TAIL) + raw[-_MASK_KEEP_TAIL:]


_ALLOWLIST_SUFFIX = "_ALLOWED_USERS"
_SIBLING_SUFFIX = "_SIBLING_USERS"


def sibling_env_for_platform(platform_name: str) -> str | None:
    """Env var naming senders that belong to a *sibling* gateway on the same account (e.g.
    ``BLUEBUBBLES_SIBLING_USERS``), derived from the platform's allowlist env var name; None when the
    platform has no ``*_ALLOWED_USERS`` allowlist."""
    allow_env = _allowlist_env_for_platform(platform_name)
    if not allow_env or not allow_env.endswith(_ALLOWLIST_SUFFIX):
        return None
    return allow_env[: -len(_ALLOWLIST_SUFFIX)] + _SIBLING_SUFFIX


def is_sibling_sender(platform_name: str, user_id: str) -> bool:
    """True when ``user_id`` is listed in the platform's sibling-users env var.

    Read and parsed exactly like the allowlist (``platform_gate_env`` + ``_coerce_allow_set``: profile
    scope aware, comma-separated, stripped, empty entries ignored). Reporting only: a sibling sender is
    NOT authorized, and ``*`` is not a wildcard here."""
    env_var = sibling_env_for_platform(platform_name)
    uid = str(user_id or "").strip()
    if not env_var or not uid:
        return False
    from gateway.authz_mixin import _coerce_allow_set
    from gateway.pairing import _user_ids_match
    from gateway.platforms._shared import platform_gate_env

    return any(_user_ids_match(platform_name, entry, uid) for entry in _coerce_allow_set(platform_gate_env(env_var)) - {"*"})


_NAME_SIGILS = "@<>[]()`*_~#"


def _name_encodes_id(name: str, user_id: str) -> bool:
    """True when a display name is (or contains) the sender ID, as BlueBubbles builds it (name == ID).
    Compared with sigils, case and spacing removed, so ``foo@example.com`` matches ``fooexample.com``;
    phone-shaped names (digits and ``+-() `` only) and names holding an email's local part (3+ chars)
    count too."""
    def norm(text: str) -> str:
        return "".join(ch for ch in str(text).lower() if ch not in _NAME_SIGILS and not ch.isspace())
    n, uid = norm(name), norm(user_id)
    if not n:
        return False
    if uid and (uid in n or n in uid):
        return True
    if n.lstrip("+").replace("-", "").isdigit():
        return True
    local = str(user_id).rpartition("@")[0].lower()
    return len(local) >= 3 and local in n


def unauthorized_owner_hint(
    platform_name: str, user_id: str, user_name: str = "", *, hermes_home: str, mask_id: bool = False,
) -> str:
    """One-line hint for the owner (log + home channel): who was dropped and how to let them in.
    No pairing request is minted for an ignored sender (a configured allowlist means the owner chose
    to restrict access), so the ways in are the allowlist itself or switching the platform to
    pairing mode. ``mask_id`` masks the ID for the home channel (the log keeps it in full)."""
    from gateway.session import neutralize_untrusted_inline_text

    safe_name = neutralize_untrusted_inline_text(user_name or "", max_chars=_MAX_SENDER_NAME_CHARS)
    # Mention and link sigils are stripped so a hostile display name cannot ping the channel or
    # smuggle a link; the ID next to it is the value the owner actually acts on.
    safe_name = "".join(ch for ch in safe_name if ch not in "@<>[]()`*_~#").strip()
    if mask_id and _name_encodes_id(safe_name, user_id):
        safe_name = ""
    shown_id = mask_sender_id(user_id) if mask_id else str(user_id)
    who = f"{safe_name} ({shown_id})" if safe_name else shown_id
    env_var = _allowlist_env_for_platform(platform_name)
    allowlist = (
        t("gateway.unauthorized.owner_hint_env", env_var=env_var, home=hermes_home)
        if env_var else t("gateway.unauthorized.owner_hint_generic")
    )
    return t("gateway.unauthorized.owner_notice", platform=platform_name, who=who, allowlist=allowlist, home=hermes_home)


class UnauthorizedOwnerNotifier:
    """Tells the owner's home channel about the first drop of each unrecognized DM sender.

    One notice per (platform, user_id) per gateway process: the first drop is the useful signal (an
    owner who typo'd their own ID); repeats would only let a stranger spam the home channel.
    """

    def __init__(self, max_seen: int = _MAX_SEEN_SENDERS) -> None:
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._max_seen = max(1, int(max_seen))

    def first_time(self, platform_name: str, user_id: str) -> bool:
        key = (platform_name, str(user_id))
        if key in self._seen:
            self._seen.move_to_end(key)
            return False
        self._seen[key] = None
        while len(self._seen) > self._max_seen:
            self._seen.popitem(last=False)
        return True

    async def notify(self, runner, source, hint: str) -> None:
        """Best-effort post to the source platform's home channel; silent when none is configured."""
        for platform, _cfg, home, transport in runner._home_channel_transports():
            if platform != source.platform:
                continue
            if str(home.chat_id) == str(source.chat_id):
                # The stranger's DM *is* the home channel (misconfiguration); posting there would
                # answer the unauthorized user, which the ignore behaviour exists to prevent.
                return
            # Automatic operator diagnostic on the home channel; same boundary as the state.db warning.
            from gateway.warning_notifications import present_notification
            await present_notification(
                lambda: runner._send_home_channel_message(
                    platform, home, transport, f"⚠️ {hint}", "unauthorized-sender notice failed for %s:%s: %s",
                ),
                platform=platform,
            )
            return
