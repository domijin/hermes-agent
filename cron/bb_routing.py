"""BlueBubbles cron routing: fail-closed target checks and keyed display labels.

Why this exists: tool output masks E.164 numbers (``+155****1111``). When ``cronjob list/get``
echoed a stored phone or a phone-bearing chat GUID, the model copied the masked form back into
``cronjob update`` and the scheduler then tried to deliver to the stars (or a loose address match
created a new chat). This module closes that loop:

* Writes: a BlueBubbles ``deliver`` must be ``origin``, ``local``, ``bluebubbles`` (bare),
  ``bluebubbles:__HOME__`` or ``bluebubbles:<service;kind;address>``. Redacted (``****``),
  bare-phone/email and display-only tokens are rejected.
* Fire time: a redacted or malformed target resolves to nothing — never repaired to the home
  channel or the origin chat — and the refusal is reported with an opaque message.
* Model boundary: ``cronjob`` output projects BlueBubbles destinations as ``pinned`` / ``origin``
  / ``home`` plus a keyed label ``id-v1-…`` (HMAC-SHA256 under ``CRON_BB_LABEL_KEY_B64``, a
  base64 32-byte key). The stored GUID / phone is never echoed. A missing or invalid key yields
  ``label_unavailable``; there is no unkeyed-hash or raw-GUID fallback.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import os
import re
from typing import Any, Optional

# Complete BB chat GUID: service;kind;address — kind "-" = DM, "+" = group.
BB_GUID_RE = re.compile(r"^[A-Za-z0-9]+;[+-];[^;]+$")

_PLATFORM = "bluebubbles"
_LABEL_DOMAIN = b"hermes/cron/bluebubbles/chat-ref/v1"
_LABEL_KEY_ENV = "CRON_BB_LABEL_KEY_B64"
_HOME_SUFFIX = "__HOME__"
_UNCHANGED_SUFFIX = "__UNCHANGED__"
_LABEL_UNAVAILABLE = "Chat · label_unavailable"
_E164_RE = re.compile(r"\+[1-9]\d{6,14}")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_GUID_IN_TEXT_RE = re.compile(r"\b[A-Za-z0-9]+;[+-];[^,\s;]+")
_EMPTY_DELIVER_ERROR = (
    "deliver cannot be empty; omit the field to leave unchanged, "
    "or set origin/local/bluebubbles:__HOME__/bluebubbles:<guid>")


def looks_redacted(value: Any) -> bool:
    """True when a routing id carries the redaction mask (``+155****1111``)."""
    return bool(value) and "****" in str(value)


def validate_bb_guid(guid: Optional[str]) -> Optional[str]:
    """Return an error string if ``guid`` is not a usable BB chat GUID, else None."""
    text = "" if guid is None else str(guid).strip()
    if not text:
        return "BlueBubbles chat GUID is required"
    if looks_redacted(text):
        return "BlueBubbles chat GUID looks redacted (contains ****)"
    if not BB_GUID_RE.match(text):
        return ("BlueBubbles chat GUID must match service;kind;address "
                "(e.g. any;-;<handle> or any;+;<group-id>)")
    return None


def bb_kind_label(guid: str) -> str:
    """DM vs Group from a validated GUID's kind marker only."""
    if ";-;" in guid:
        return "DM"
    if ";+;" in guid:
        return "Group"
    return "Chat"


def _load_label_key() -> Optional[bytes]:
    raw = (os.environ.get(_LABEL_KEY_ENV) or "").strip()
    if not raw:
        return None
    try:
        key = base64.b64decode(raw, validate=True)
    except Exception:
        return None
    return key if len(key) == 32 else None


def chat_ref_token(guid: str, *, key: Optional[bytes] = None) -> Optional[str]:
    """``v1-<26 base32 chars>`` for a valid GUID, or None when the key is unavailable."""
    k = key if key is not None else _load_label_key()
    if k is None or validate_bb_guid(guid) is not None:
        return None
    digest = hmac.new(k, _LABEL_DOMAIN + b"\x00" + guid.encode("utf-8"), hashlib.sha256).digest()
    # 16 bytes -> 26 chars of lowercase RFC 4648 base32 (no padding).
    return "v1-" + base64.b32encode(digest[:16]).decode("ascii").rstrip("=").lower()


def safe_chat_description(guid: str, *, key: Optional[bytes] = None) -> str:
    """Display-only label: ``DM · id-v1-…`` / ``Group · id-v1-…`` / ``Chat · label_unavailable``."""
    ref = chat_ref_token(guid, key=key)
    return _LABEL_UNAVAILABLE if ref is None else f"{bb_kind_label(guid)} · id-{ref}"


def pin_display_ref(guid: str, *, key: Optional[bytes] = None) -> str:
    ref = chat_ref_token(guid, key=key)
    return "pin:label_unavailable" if ref is None else f"pin:{ref}"


def _looks_bare_phone_or_email(target: str) -> bool:
    t = target.strip()
    if validate_bb_guid(t) is None:  # complete GUIDs may embed an address — those are valid
        return False
    if _E164_RE.fullmatch(t):
        return True
    if ";" not in t and _EMAIL_RE.match(t):
        return True
    return t.startswith("+") and ";" not in t


def _parts(value: Optional[str]) -> list[str]:
    return [p.strip() for p in str(value or "").split(",") if p.strip()]


def _is_bb_part(part: str) -> bool:
    return part.split(":", 1)[0].strip().lower() == _PLATFORM


def canonicalize_bb_deliver(value: Optional[str]) -> Optional[str]:
    """Normalize the BB home sentinel's casing; other parts are left unchanged."""
    if value is None or not str(value).strip():
        return value
    out = []
    for part in _parts(value):
        if ":" in part and _is_bb_part(part) and part.split(":", 1)[1].strip().upper() == _HOME_SUFFIX:
            out.append(f"{_PLATFORM}:{_HOME_SUFFIX}")
        else:
            out.append(part)
    return ",".join(out)


def validate_bb_deliver_write(value: Optional[str]) -> Optional[str]:
    """Error string for a ``deliver`` write that would store an unusable BB target, else None.

    Redacted parts are rejected for every platform; other non-BB parts are left to their own
    validators."""
    if value is None:
        return None
    if not str(value).strip():
        return _EMPTY_DELIVER_ERROR
    for part in _parts(value):
        lower = part.lower()
        if lower in {"origin", "local", "all"}:
            continue
        if lower.startswith("pin:") or lower == "pinned":
            return ("deliver 'pin:…' / 'pinned' is display-only. Write 'origin', 'local', "
                    "'bluebubbles:__HOME__', or 'bluebubbles:<guid>'.")
        if looks_redacted(part):
            return ("deliver target looks redacted (contains ****). Use 'origin', "
                    "'<platform>:__HOME__', or a full unredacted chat id — do not copy masked "
                    "phone numbers from earlier tool output.")
        if ":" not in part:
            continue
        platform, rest = (s.strip() for s in part.split(":", 1))
        if rest.upper() == _UNCHANGED_SUFFIX:
            return (f"deliver '{platform}:__UNCHANGED__' is display-only. Omit deliver on update "
                    "to keep the stored target.")
        if platform.lower() != _PLATFORM or rest.upper() == _HOME_SUFFIX:
            continue
        if rest.lower().startswith("pin:") or rest.lower() == "pinned":
            return "deliver pin refs are display-only and cannot be written as routing targets"
        if _looks_bare_phone_or_email(rest):
            return ("bare phone/email is not a valid BlueBubbles deliver target. Use a full chat "
                    "GUID (any;-;… / any;+;…) or 'origin' / 'bluebubbles:__HOME__'.")
        err = validate_bb_guid(rest)
        if err:
            return err
    return None


def validate_deliver_param(value: Optional[str]) -> Optional[str]:
    """Model-boundary check for ``cronjob`` deliver (after list/str normalization)."""
    if value is None:
        return None
    return validate_bb_deliver_write(canonicalize_bb_deliver(value) or value)


def sanitize_bb_origin(origin: Any) -> Optional[dict[str, Any]]:
    """Frozen creation origin: an invalid BlueBubbles origin is dropped (fail toward local)."""
    if not isinstance(origin, dict):
        return None
    if str(origin.get("platform") or "").lower() != _PLATFORM:
        return origin
    chat_id = origin.get("chat_id")
    if validate_bb_guid(None if chat_id is None else str(chat_id)) is not None:
        return None
    frozen = {"platform": _PLATFORM, "chat_id": str(chat_id).strip(),
              "thread_id": origin.get("thread_id") or None}
    if origin.get("chat_name"):
        frozen["chat_name"] = origin.get("chat_name")
    return frozen


def _origin_usable(origin: Any) -> bool:
    if not isinstance(origin, dict) or not origin.get("chat_id"):
        return False
    if str(origin.get("platform") or "").lower() == _PLATFORM:
        return validate_bb_guid(str(origin["chat_id"])) is None
    return not looks_redacted(origin["chat_id"])


def prepare_create(deliver: Optional[str], origin: Any) -> tuple[Optional[str], Any]:
    """``(deliver, origin)`` for ``create_job``; raises ValueError for unusable BB routing.

    An invalid BlueBubbles origin is dropped. A deliver that depends on that dropped origin
    (``origin``, or bare ``bluebubbles``) is refused rather than silently redirected."""
    dropped = (isinstance(origin, dict) and str(origin.get("platform") or "").lower() == _PLATFORM
               and sanitize_bb_origin(origin) is None)
    origin = sanitize_bb_origin(origin) if isinstance(origin, dict) else origin
    if deliver is None or not isinstance(deliver, str):
        return deliver, origin
    deliver = canonicalize_bb_deliver(deliver)
    err = validate_bb_deliver_write(deliver) if deliver.strip() else None
    if err:
        raise ValueError(err)
    tokens = [p.lower() for p in _parts(deliver)]
    if dropped and "origin" in tokens:
        raise ValueError("deliver contains 'origin' but the creation origin is missing/invalid; "
                         "omit deliver (defaults to local) or set a concrete target")
    if dropped and _PLATFORM in tokens:
        raise ValueError("deliver='bluebubbles' requires a valid BlueBubbles creation origin; use "
                         "'local', 'bluebubbles:__HOME__', or 'bluebubbles:<guid>'")
    return deliver, origin


def prepare_update_deliver(value: Any) -> Any:
    """Canonicalize + validate a ``deliver`` update for ``update_job``; raises ValueError."""
    if not isinstance(value, str) or not value.strip():
        return value
    value = canonicalize_bb_deliver(value)
    err = validate_bb_deliver_write(value)
    if err:
        raise ValueError(err)
    return value


def origin_update_error(deliver: Optional[str], job: dict[str, Any]) -> Optional[str]:
    """Model-boundary refusal: switching to ``origin`` when the saved origin is unusable
    (redacted / malformed BlueBubbles chat). A job with no origin at all keeps the upstream
    meaning of ``origin`` (home-channel fallback at fire time)."""
    origin = job.get("origin")
    if ("origin" not in [p.lower() for p in _parts(deliver)] or not isinstance(origin, dict)
            or _origin_usable(origin)):
        return None
    return ("cannot set deliver to origin: the job's saved creation origin is invalid; "
            "use 'local', '<platform>:__HOME__', or a concrete target")


# --- fire time -----------------------------------------------------------------------------

def refusal_for_token(deliver_value: str) -> Optional[str]:
    """Opaque refusal for a ``platform:<rest>`` token that must never be resolved, else None."""
    if ":" not in deliver_value:
        return None
    platform, rest = (s.strip() for s in deliver_value.split(":", 1))
    if looks_redacted(rest):
        return f"delivery target for platform '{platform.lower()}' refused: looks redacted"
    if rest.upper() == _UNCHANGED_SUFFIX or (
            platform.lower() == _PLATFORM and (rest.lower() == "pinned" or rest.lower().startswith("pin:"))):
        return f"delivery target for platform '{platform.lower()}' refused: display-only token"
    return None


def home_token_platform(deliver_value: str) -> Optional[str]:
    """``platform`` for a ``platform:__HOME__`` token, else None."""
    if ":" not in deliver_value:
        return None
    platform, rest = (s.strip() for s in deliver_value.split(":", 1))
    return platform if rest.upper() == _HOME_SUFFIX else None


def refusal_for_target(target: Optional[dict]) -> Optional[str]:
    """Opaque refusal for a resolved target that must not be sent to, else None."""
    if not target:
        return None
    platform = str(target.get("platform") or "").lower()
    chat_id = target.get("chat_id")
    if looks_redacted(chat_id):
        return f"delivery target for platform '{platform}' refused: looks redacted"
    if platform == _PLATFORM and validate_bb_guid(None if chat_id is None else str(chat_id)) is not None:
        return f"delivery target for platform '{platform}' refused: not a valid chat GUID"
    return None


# --- model-facing projection ---------------------------------------------------------------

def resolve_bb_home_guid() -> tuple[Optional[str], Optional[str]]:
    """``(guid, error)`` for the BlueBubbles home channel (env first, then config)."""
    from cron.scheduler_delivery import _get_home_target_chat_id
    home = (_get_home_target_chat_id(_PLATFORM) or "").strip()
    if not home:
        return None, "BlueBubbles home channel is not configured"
    err = validate_bb_guid(home)
    return (None, err) if err else (home, None)


def _home_projection(key: Optional[bytes]) -> dict[str, Any]:
    home, _err = resolve_bb_home_guid()
    if not home:
        return {"deliver": "local", "deliver_policy": "unresolved", "deliver_description": _LABEL_UNAVAILABLE}
    return {"deliver": f"{_PLATFORM}:{_HOME_SUFFIX}", "deliver_policy": "home",
            "deliver_description": safe_chat_description(home, key=key)}


def _origin_projection(origin_chat: str, key: Optional[bytes]) -> dict[str, Any]:
    return {"deliver": "origin", "deliver_policy": "origin",
            "deliver_description": f"{safe_chat_description(origin_chat, key=key)} (creation chat)"}


def _pinned(guid: Optional[str], key: Optional[bytes]) -> dict[str, Any]:
    if guid is None or validate_bb_guid(guid) is not None:
        return {"deliver": "pinned", "deliver_policy": "pinned",
                "deliver_description": _LABEL_UNAVAILABLE, "pin_ref": "pin:label_unavailable"}
    return {"deliver": "pinned", "deliver_policy": "pinned",
            "deliver_description": safe_chat_description(guid, key=key),
            "pin_ref": pin_display_ref(guid, key=key)}


def _project_single_deliver(part: str, origin_platform: str, origin_chat: str,
                            key: Optional[bytes]) -> dict[str, Any]:
    lower = part.lower()
    if lower == "origin":
        if origin_platform != _PLATFORM:
            return {"deliver": "origin", "deliver_policy": "origin"}
        if validate_bb_guid(origin_chat) is None:
            return _origin_projection(origin_chat, key)
        return {"deliver": "local", "deliver_policy": "unresolved", "deliver_description": _LABEL_UNAVAILABLE}
    if ":" not in part:
        if lower != _PLATFORM:
            return {"deliver": part}
        # Mirrors the scheduler: a bare platform token is the home channel; with a matching
        # origin and no home configured it is the origin chat. Never repaired otherwise.
        home, _err = resolve_bb_home_guid()
        if home:
            return _home_projection(key)
        if origin_platform == _PLATFORM and validate_bb_guid(origin_chat) is None:
            return _origin_projection(origin_chat, key)
        return {"deliver": "local", "deliver_policy": "unresolved", "deliver_description": _LABEL_UNAVAILABLE}
    platform, rest = (s.strip() for s in part.split(":", 1))
    if platform.lower() != _PLATFORM:
        if _E164_RE.search(rest) or looks_redacted(rest):
            return {"deliver": f"{platform.lower()}:{_UNCHANGED_SUFFIX}", "deliver_policy": "pinned"}
        return {"deliver": part}
    if rest.upper() == _HOME_SUFFIX:
        return _home_projection(key)
    return _pinned(rest, key)


def _needs_projection(deliver_text: str, origin_platform: str) -> bool:
    return (origin_platform == _PLATFORM or _E164_RE.search(deliver_text) is not None
            or looks_redacted(deliver_text) or any(_is_bb_part(p) for p in _parts(deliver_text)))


def project_job_routing_for_model(job: dict[str, Any]) -> dict[str, Any]:
    """Allowlisted routing fields for ``cronjob`` JSON. Empty when the job has no BlueBubbles or
    phone-bearing routing, so other jobs keep the upstream output unchanged."""
    deliver_raw = job.get("deliver", "local")
    if isinstance(deliver_raw, (list, tuple)):
        deliver_text = ",".join(str(p).strip() for p in deliver_raw if str(p).strip()) or "local"
    else:
        deliver_text = str(deliver_raw or "local").strip() or "local"
    origin = job.get("origin") if isinstance(job.get("origin"), dict) else None
    origin_platform = str((origin or {}).get("platform") or "").lower()
    origin_chat = str((origin or {}).get("chat_id") or "")
    if not _needs_projection(deliver_text, origin_platform):
        return {}

    key = _load_label_key()
    out: dict[str, Any] = {}
    if origin_platform == _PLATFORM:
        out["origin_platform"] = _PLATFORM
        out["origin_description"] = (safe_chat_description(origin_chat, key=key)
                                     if validate_bb_guid(origin_chat) is None else _LABEL_UNAVAILABLE)

    projected = [_project_single_deliver(p, origin_platform, origin_chat, key) for p in _parts(deliver_text)]
    if len(projected) == 1:
        return {**out, **projected[0]}
    out["deliver"] = ",".join(str(p["deliver"]) for p in projected)
    policies = [str(p["deliver_policy"]) for p in projected if p.get("deliver_policy")]
    descriptions = [str(p["deliver_description"]) for p in projected if p.get("deliver_description")]
    if policies:
        out["deliver_policy"] = ",".join(policies)
    if descriptions:
        out["deliver_description"] = " · ".join(descriptions)
    return out


def sanitize_routing_error_for_model(message: Optional[str]) -> Optional[str]:
    """Strip phone numbers, chat GUIDs and redaction masks from a delivery error."""
    if message is None:
        return None
    text = _GUID_IN_TEXT_RE.sub("<bb-chat>", str(message))
    text = _E164_RE.sub("<phone>", text)
    return re.sub(r"\+?\d*\*{4}\d*", "<redacted>", text)
