"""Prefill a new referral from a pasted note, using the local referral extractor (optional, off by default).

The extractor is a separate program on this computer (the referral-lora project's serve.py): a small fine-tuned
model for specialty / reason / urgency, plus fixed rules for provider, payer and ICD-10 (codes checked against the
CMS code file). This module only talks to it and turns its answer into form fields. Synthetic notes only.

What it enforces:
- Off unless HIM_REFERRAL_EXTRACTOR_URL is set, and always off in public mode (the caller checks that).
- The address must be http on 127.0.0.1 or localhost: the note never leaves this computer.
- Every field comes back with a status the page shows next to it:
    verified       copied by a fixed rule (provider as written, payer from a list, ICD-10 billable in CMS)
    please_review  the model's reading of the note; the person has to tick "checked" before saving
    missing        not in the note, or blanked on purpose (with the reason)
- It only suggests. Nothing is saved until the person submits the form, and the usual referral checks still apply.

The audit log records that a prefill was asked for and how long the note was, never the note itself.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request

from . import audit

MAX_NOTE = 2000
MAX_TEXT = 300  # same limit as the referral form fields
LOCAL_HOSTS = {"127.0.0.1", "localhost"}
STATUSES = {"verified", "please_review", "missing"}
# extractor field -> referral form field
FORM_FIELD = {
    "specialty": "specialty",
    "reason": "reason",
    "urgency": "priority",
    "referring_provider": "referring_provider",
    "icd10": "icd10_codes",
    "insurance": "notes",  # the tracker has no insurance field; it goes into Notes as "Insurance: X"
}


class PrefillError(RuntimeError):
    """The extractor could not be used. The message says why, in plain words."""


def extractor_url(value: str) -> str:
    """Check and normalize the extractor address. Only http on this computer is accepted."""
    v = (value or "").strip()
    if "://" not in v:
        v = "http://" + v
    parts = urllib.parse.urlsplit(v)
    if parts.scheme != "http":
        raise ValueError(f"The referral extractor must use http:// on this computer, got {value!r}")
    if parts.hostname not in LOCAL_HOSTS:
        raise ValueError(f"The referral extractor must run on this computer (127.0.0.1 or localhost), got {value!r}")
    if not parts.port:
        raise ValueError(f"Give the extractor's port, e.g. http://127.0.0.1:8765, got {value!r}")
    return f"http://{parts.hostname}:{parts.port}"


def http_extractor(base: str, timeout: int = 60):
    """A function note -> the extractor's JSON answer, sent to <base>/extract."""
    url = extractor_url(base) + "/extract"

    def extract(note: str) -> dict:
        body = json.dumps({"note": note}).encode()
        req = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:  # nosec B310 - extractor_url allows local http only
                return json.load(r)
        except urllib.error.HTTPError as e:
            raise PrefillError(f"The referral extractor refused the note (HTTP {e.code}).") from None
        except (urllib.error.URLError, TimeoutError, ConnectionError):
            raise PrefillError("The referral extractor is not running. Start serve.py in the referral-lora "
                               "folder, then try again.") from None
        except ValueError:
            raise PrefillError("The referral extractor sent back something that is not JSON.") from None

    return extract


def from_env():
    """The extractor named by HIM_REFERRAL_EXTRACTOR_URL, or None when it is not set."""
    value = os.environ.get("HIM_REFERRAL_EXTRACTOR_URL", "").strip()
    return http_extractor(value) if value else None


def _short(value) -> str:
    return " ".join(str(value).split())[:MAX_TEXT] if value not in (None, "") else ""


def to_form(answer: dict) -> dict:
    """Turn the extractor's answer into {"fields": {form field: value}, "review": [rows]}.
    Treats the answer as untrusted: unknown fields and statuses are dropped, text is trimmed."""
    if not isinstance(answer, dict) or not isinstance(answer.get("review"), list):
        raise PrefillError("The referral extractor's answer is missing its review rows.")
    fields, review = {}, []
    for row in answer["review"]:
        if not isinstance(row, dict) or row.get("field") not in FORM_FIELD or row.get("status") not in STATUSES:
            continue
        name, status = row["field"], row["status"]
        value = _short(row.get("value"))
        if name == "urgency":
            value = value.lower() if value.lower() in ("routine", "urgent") else ""
        if name == "insurance" and value:
            value = f"Insurance: {value}"
        if not value:
            status = "missing"
        fields[FORM_FIELD[name]] = value
        review.append({"field": FORM_FIELD[name], "from": name, "status": status, "why": _short(row.get("why"))})
    return {"fields": fields, "review": review}


def prefill(note, extract) -> dict:
    """Check the note, ask the extractor, return form fields. Raises ValueError for a bad note, PrefillError
    when the extractor cannot be used."""
    text = " ".join(str(note or "").split())
    if not text:
        raise ValueError("Paste a referral note first.")
    if len(text) > MAX_NOTE:
        raise ValueError(f"The note is too long (limit {MAX_NOTE} characters).")
    try:
        out = to_form(extract(text))
    except PrefillError as e:
        audit.log_call("referral_prefill", {"note_chars": len(text)}, "error")
        raise e
    audit.log_call("referral_prefill", {"note_chars": len(text)},
                   f"{sum(r['status'] == 'please_review' for r in out['review'])} to review")
    return out
