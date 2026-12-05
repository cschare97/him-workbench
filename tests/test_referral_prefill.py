import json
import urllib.error

import pytest

from him_workbench import audit, referral_prefill as rp

# What the referral-lora extractor (serve.py) sent back for a real run of
# "pt needs endo, uncontrolled DM, dx E11.99, Dr. Lee, BCBS" (synthetic note).
ANSWER = {
    "result": {"specialty": "Endocrinology", "reason": "Uncontrolled diabetes per provider", "urgency": None,
               "referring_provider": "Dr. Lee", "insurance": "BCBS", "icd10": None},
    "review": [
        {"field": "specialty", "value": "Endocrinology", "status": "please_review", "why": "model's reading of the note"},
        {"field": "reason", "value": "Uncontrolled diabetes per provider", "status": "please_review",
         "why": "model's reading of the note"},
        {"field": "urgency", "value": None, "status": "missing", "why": "not in the note"},
        {"field": "referring_provider", "value": "Dr. Lee", "status": "verified", "why": "copied as written in the note"},
        {"field": "insurance", "value": "BCBS", "status": "verified", "why": "matched the payer list"},
        {"field": "icd10", "value": None, "status": "missing", "why": "note says E11.99, not a code in CMS FY2027"},
    ],
}


@pytest.fixture(autouse=True)
def _log(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "LOG_PATH", tmp_path / "audit.jsonl")


@pytest.mark.parametrize("value,expected", [
    ("http://127.0.0.1:8765", "http://127.0.0.1:8765"),
    ("127.0.0.1:8765/", "http://127.0.0.1:8765"),
    ("http://localhost:8765/extract", "http://localhost:8765"),
])
def test_local_http_addresses_are_accepted(value, expected):
    assert rp.extractor_url(value) == expected


@pytest.mark.parametrize("bad", ["http://10.0.0.5:8765", "http://example.com:8765", "https://127.0.0.1:8765",
                                 "file:///etc/passwd", "ftp://127.0.0.1:21", "http://127.0.0.1",
                                 "http://127.0.0.1.example.com:8765"])
def test_anything_off_this_computer_or_not_http_is_refused(bad):
    with pytest.raises(ValueError):
        rp.extractor_url(bad)


def test_from_env_is_off_unless_set(monkeypatch):
    monkeypatch.delenv("HIM_REFERRAL_EXTRACTOR_URL", raising=False)
    assert rp.from_env() is None
    monkeypatch.setenv("HIM_REFERRAL_EXTRACTOR_URL", "http://10.0.0.5:8765")
    with pytest.raises(ValueError):
        rp.from_env()


def test_to_form_maps_fields_and_keeps_statuses():
    out = rp.to_form(ANSWER)
    assert out["fields"] == {"specialty": "Endocrinology", "reason": "Uncontrolled diabetes per provider",
                             "priority": "", "referring_provider": "Dr. Lee", "notes": "Insurance: BCBS",
                             "icd10_codes": ""}
    status = {r["field"]: r["status"] for r in out["review"]}
    assert status == {"specialty": "please_review", "reason": "please_review", "priority": "missing",
                      "referring_provider": "verified", "notes": "verified", "icd10_codes": "missing"}
    icd = next(r for r in out["review"] if r["field"] == "icd10_codes")
    assert "E11.99" in icd["why"]


def test_to_form_lowercases_urgency_and_drops_anything_unexpected():
    answer = {"review": [
        {"field": "urgency", "value": "Urgent", "status": "please_review", "why": "x"},
        {"field": "patient_ssn", "value": "123", "status": "verified", "why": "x"},     # unknown field
        {"field": "specialty", "value": "Cardiology", "status": "approved", "why": "x"},  # unknown status
        {"field": "reason", "value": "a" * 900, "status": "please_review", "why": "x"},
        "not a row",
    ]}
    out = rp.to_form(answer)
    assert out["fields"]["priority"] == "urgent"
    assert "patient_ssn" not in out["fields"] and "specialty" not in out["fields"]
    assert len(out["fields"]["reason"]) == rp.MAX_TEXT


def test_to_form_odd_urgency_becomes_missing():
    out = rp.to_form({"review": [{"field": "urgency", "value": "Whenever", "status": "please_review", "why": "x"}]})
    assert out["fields"]["priority"] == "" and out["review"][0]["status"] == "missing"


def test_to_form_rejects_an_answer_with_no_review_rows():
    with pytest.raises(rp.PrefillError):
        rp.to_form({"result": {}})


def test_prefill_checks_the_note_before_calling_the_extractor():
    calls = []
    fake = lambda note: calls.append(note) or ANSWER
    with pytest.raises(ValueError, match="Paste"):
        rp.prefill("   ", fake)
    with pytest.raises(ValueError, match="too long"):
        rp.prefill("a" * (rp.MAX_NOTE + 1), fake)
    assert calls == []
    rp.prefill("pt  needs\nendo", fake)
    assert calls == ["pt needs endo"]


def test_audit_log_has_note_length_but_never_the_note(tmp_path):
    note = "pt needs endo, uncontrolled DM, dx E11.99, Dr. Lee, BCBS"
    rp.prefill(note, lambda n: ANSWER)
    log = (tmp_path / "audit.jsonl").read_text()
    assert "referral_prefill" in log and str(len(note)) in log
    assert "Dr. Lee" not in log and "E11.99" not in log and "endo" not in log


def test_http_extractor_explains_when_the_extractor_is_not_running(monkeypatch):
    def refuse(*a, **k):
        raise urllib.error.URLError("connection refused")
    monkeypatch.setattr(rp.urllib.request, "urlopen", refuse)
    with pytest.raises(rp.PrefillError, match="not running"):
        rp.http_extractor("http://127.0.0.1:8765")("pt needs endo")


def test_http_extractor_sends_json_to_extract(monkeypatch):
    seen = {}

    class Resp:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self, *a):
            return json.dumps(ANSWER).encode()

    def fake_open(req, timeout):
        seen.update(url=req.full_url, ctype=req.get_header("Content-type"), body=json.loads(req.data))
        return Resp()
    monkeypatch.setattr(rp.urllib.request, "urlopen", fake_open)
    assert rp.http_extractor("localhost:8765")("pt needs endo") == ANSWER
    assert seen == {"url": "http://localhost:8765/extract", "ctype": "application/json", "body": {"note": "pt needs endo"}}
