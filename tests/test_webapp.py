import re
from pathlib import Path

import pytest

pytest.importorskip("flask")

from flask.testing import FlaskClient

from him_workbench import audit
from him_workbench.icd10 import ICD10Index
from him_workbench.hcpcs import HCPCSIndex
from him_workbench.matching import Patient
from him_workbench.webapp import create_app

PTS = [Patient("1", "Robert", "Alvarado", "1980-03-14", "M", "90210"),
       Patient("2", "Bob", "Alvarado", "1980-03-14", "M", "90210"),
       Patient("3", "Maria", "Okafor", "1991-11-02", "F", "60614")]
HDR = {"Host": "127.0.0.1:5050"}


class TokenClient(FlaskClient):
    """Test client that behaves like the app's own pages: it sends the per-run token on POSTs.
    Set `send_token = False` on an instance to act like some other site or program."""
    send_token = True

    def open(self, *args, **kwargs):
        if self.send_token and str(kwargs.get("method", "GET")).upper() == "POST":
            headers = dict(kwargs.get("headers") or {})
            headers.setdefault("X-HIM-Token", self.application.config["HIM_TOKEN"])
            kwargs["headers"] = headers
        return super().open(*args, **kwargs)


def scripted(*replies):
    it = iter(replies)
    return lambda messages, tools: next(it)


def make(tmp_path, replies=(), **kw):
    p = tmp_path / "icd10cm_codes_2099.txt"
    p.write_text("A000    Test condition alpha\nA001    Test condition beta\n")
    icd = ICD10Index.from_file(p)
    h = tmp_path / "hcpc2099_anweb.txt"
    h.write_text("E0100   Test cane, with tip\nK0001   Test wheelchair, standard\n")
    hcpcs = HCPCSIndex.from_file(h)
    app = create_app(icd=icd, hcpcs=hcpcs, patients=PTS, model="fake",
                     chat_factory=lambda m: scripted(*replies),
                     texture_dir=tmp_path / "tex", models_lister=lambda: ["fake"], **kw)
    app.test_client_class = TokenClient
    return app


@pytest.fixture(autouse=True)
def _tmp_log(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "LOG_PATH", tmp_path / "audit.jsonl")


@pytest.fixture
def client(tmp_path):
    return make(tmp_path).test_client()


@pytest.mark.parametrize("path", ["/patients", "/duplicates", "/quality", "/codes?q=alpha",
                                  "/hcpcs?q=cane", "/audit", "/models", "/sources", "/about"])
def test_pages_load_with_banner(client, path):
    r = client.get(path, headers=HDR)
    assert r.status_code == 200 and b"Synthetic data only" in r.data
    assert r.headers["Cache-Control"] == "no-store" and "default-src 'self'" in r.headers["Content-Security-Policy"]


def test_duplicates_page_shows_the_pair(client):
    assert b"Robert Alvarado and Bob Alvarado" in client.get("/duplicates", headers=HDR).data


def test_duplicates_page_rejects_a_bad_page_size(client):
    bad = client.get("/duplicates?n=abc", headers=HDR)
    assert bad.status_code == 400 and b"whole number" in bad.data
    assert client.get("/duplicates?n=12", headers=HDR).status_code == 200
    assert client.get("/duplicates?n=", headers=HDR).status_code == 200


def test_codes_page_finds_code(client):
    assert b"A00.0" in client.get("/codes?q=alpha", headers=HDR).data


def test_sources_page_says_where_patients_came_from(tmp_path):
    app = make(tmp_path, patient_source="FHIR files from data/synthea/fhir (3 patients from 5 files)")
    assert b"Read from: FHIR files from data/synthea/fhir" in app.test_client().get("/sources", headers=HDR).data


def test_foreign_host_is_refused(client):
    assert client.get("/patients", headers={"Host": "evil.example"}).status_code == 403


def test_post_must_be_json_and_same_origin(client):
    assert client.post("/api/ask", data="question=x", headers=HDR).status_code == 415
    assert client.post("/api/ask", json={"question": "x"},
                       headers={**HDR, "Origin": "http://evil.example"}).status_code == 403


def test_ask_returns_answer_and_raw_tool_lines(tmp_path):
    call = {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "search_icd10", "arguments": {"query": "alpha"}}}]}
    c = make(tmp_path, [call, {"role": "assistant", "content": "A00.0 is alpha."}]).test_client()
    r = c.post("/api/ask", json={"question": "alpha?"}, headers=HDR)
    j = r.get_json()
    assert r.status_code == 200 and j["answer"] == "A00.0 is alpha."
    assert j["calls"][0]["tool"] == "search_icd10" and any("A00.0" in l for l in j["calls"][0]["lines"])


def test_ask_rejects_empty_and_long(client):
    assert client.post("/api/ask", json={"question": " "}, headers=HDR).status_code == 400
    assert client.post("/api/ask", json={"question": "x" * 501}, headers=HDR).status_code == 400


def test_local_texture_is_used_only_when_present(tmp_path):
    app = make(tmp_path)
    assert b"/local-textures/" not in app.test_client().get("/patients", headers=HDR).data
    (tmp_path / "tex").mkdir()
    (tmp_path / "tex" / "patients.jpg").write_bytes(b"\xff\xd8\xff")
    html = app.test_client().get("/patients", headers=HDR).data
    assert b"/local-textures/patients.jpg" in html
    assert app.test_client().get("/local-textures/secret.jpg", headers=HDR).status_code == 404


def test_no_external_urls_in_ui_files():
    root = Path(__file__).parent.parent / "src" / "him_workbench"
    for f in list((root / "templates").glob("*.html")) + list((root / "static").glob("*")):
        text = f.read_text(encoding="utf-8")
        text = text.replace("http://www.w3.org/2000/svg", "")
        assert not re.search(r"https?://", text), f.name


def test_codes_page_finds_a_code_inside_a_sentence(client):
    html = client.get("/codes?q=what+disease+is+code+a00.0", headers=HDR).data
    assert b"A00.0" in html and b"Test condition alpha" in html


def test_hcpcs_page_finds_code_and_code_inside_a_sentence(client):
    assert b"E0100" in client.get("/hcpcs?q=cane", headers=HDR).data
    html = client.get("/hcpcs?q=what+is+e0100", headers=HDR).data
    assert b"E0100" in html and b"Test cane" in html


def test_ask_can_use_search_hcpcs(tmp_path):
    call = {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "search_hcpcs", "arguments": {"query": "wheelchair"}}}]}
    c = make(tmp_path, [call, {"role": "assistant", "content": "K0001 is a standard wheelchair."}]).test_client()
    r = c.post("/api/ask", json={"question": "wheelchair?"}, headers=HDR)
    j = r.get_json()
    assert r.status_code == 200 and j["calls"][0]["tool"] == "search_hcpcs"
    assert any("K0001" in l for l in j["calls"][0]["lines"])


def test_about_page_carries_nlm_attribution_only_when_drugs_are_on(tmp_path):
    from him_workbench.rxnorm import RxNormClient
    assert b"National Library of Medicine" not in make(tmp_path).test_client().get("/about", headers=HDR).data
    app = make(tmp_path, drugs=RxNormClient(fetch=lambda u: {}, cache_path=tmp_path / "rx.json"))
    html = app.test_client().get("/about", headers=HDR).data
    assert b"National Library of Medicine" in html and b"does not endorse" in html


def test_about_page_carries_medlineplus_attribution_only_when_education_is_on(tmp_path):
    from him_workbench.medlineplus import MedlinePlusClient
    assert b"MedlinePlus.gov" not in make(tmp_path).test_client().get("/about", headers=HDR).data
    app = make(tmp_path, education=MedlinePlusClient(fetch=lambda u: {}, cache_path=tmp_path / "m.json"))
    assert b"MedlinePlus.gov" in app.test_client().get("/about", headers=HDR).data


def _bundle(pid, name="Asthma (disorder)"):
    return {"resourceType": "Bundle", "entry": [
        {"resource": {"resourceType": "Patient", "id": pid}},
        {"resource": {"resourceType": "Condition", "clinicalStatus": {"coding": [{"code": "active"}]},
                      "code": {"coding": [{"code": "195967001", "display": name}]}, "onsetDateTime": "2020-01-05T00:00:00Z"}}]}


def test_chart_page_shows_the_patient_chart_and_patients_link_to_it(tmp_path):
    import json
    from him_workbench.chart import chart_files_from
    d = tmp_path / "fhir"
    d.mkdir()
    (d / "Maria_Okafor_3.json").write_text(json.dumps(_bundle("3")))
    app = make(tmp_path, chart_files=chart_files_from(d))
    c = app.test_client()
    page = c.get("/patients/3/chart", headers=HDR)
    assert page.status_code == 200 and b"Asthma" in page.data and b"(disorder)" not in page.data
    assert b'href="/patients/3/chart"' in c.get("/patients", headers=HDR).data
    assert b'href="/patients/1/chart"' not in c.get("/patients", headers=HDR).data


def test_chart_page_unknown_patient_is_404_and_no_file_is_explained(tmp_path):
    c = make(tmp_path).test_client()
    assert c.get("/patients/nope/chart", headers=HDR).status_code == 404
    assert b"start the page with --fhir" in c.get("/patients/1/chart", headers=HDR).data


def test_chart_page_refuses_a_file_holding_a_different_patient(tmp_path):
    import json
    f = tmp_path / "Maria_Okafor_3.json"
    f.write_text(json.dumps(_bundle("999")))
    c = make(tmp_path, chart_files={"3": f}).test_client()
    page = c.get("/patients/3/chart", headers=HDR)
    assert b"different patient" in page.data and b"Asthma" not in page.data


def test_chart_page_rejects_a_bad_host(tmp_path):
    assert make(tmp_path).test_client().get("/patients/1/chart", headers={"Host": "evil.example"}).status_code == 403


def _edu_client(tmp_path, calls):
    from him_workbench.medlineplus import MedlinePlusClient
    feed = {"feed": {"entry": [{"title": {"_value": "Sinusitis"}, "link": [{"href": "https://medlineplus.gov/sinusitis.html"}],
                                "summary": {"_value": "<p>Sinus swelling.</p>"}}]}}
    def fetch(url):
        calls.append(url)
        return feed
    return MedlinePlusClient(fetch=fetch, cache_path=tmp_path / "m.json")


def test_learn_page_shows_medlineplus_result_with_attribution_and_what_was_sent(tmp_path):
    calls = []
    app = make(tmp_path, education=_edu_client(tmp_path, calls))
    page = app.test_client().get("/patients/3/learn?kind=problem&code=444814009&name=Viral+sinusitis", headers=HDR)
    assert page.status_code == 200 and b"Sinusitis" in page.data and b"MedlinePlus.gov" in page.data
    assert b"No patient information was sent" in page.data and len(calls) == 1


def test_learn_page_is_off_without_education_and_makes_no_request(tmp_path):
    page = make(tmp_path).test_client().get("/patients/3/learn?kind=problem&code=444814009", headers=HDR)
    assert b"--education" in page.data


def test_learn_page_rejects_bad_input_and_unknown_patients_without_calling_nlm(tmp_path):
    calls = []
    c = make(tmp_path, education=_edu_client(tmp_path, calls)).test_client()
    assert c.get("/patients/nope/learn?kind=problem&code=444814009", headers=HDR).status_code == 404
    assert b"not a problem or drug code" in c.get("/patients/3/learn?kind=problem&code=abc;drop", headers=HDR).data
    assert b"not a problem or drug code" in c.get("/patients/3/learn?kind=lab&code=12345", headers=HDR).data
    assert calls == []


def test_chart_shows_about_links_only_when_education_is_on(tmp_path):
    import json
    f = tmp_path / "Maria_Okafor_3.json"
    f.write_text(json.dumps(_bundle("3")))
    on = make(tmp_path, chart_files={"3": f}, education=_edu_client(tmp_path, [])).test_client()
    off = make(tmp_path, chart_files={"3": f}).test_client()
    assert b"/patients/3/learn?" in on.get("/patients/3/chart", headers=HDR).data
    assert b"/learn?" not in off.get("/patients/3/chart", headers=HDR).data


def test_ask_with_a_patient_passes_context_and_unknown_patient_is_refused(tmp_path):
    import json
    f = tmp_path / "Maria_Okafor_3.json"
    f.write_text(json.dumps(_bundle("3")))
    seen = []
    def chat(messages, tools):
        seen.append(([m["content"] for m in messages if m["role"] == "user"], [t["function"]["name"] for t in tools]))
        return {"role": "assistant", "content": "ok"}
    app = create_app(patients=PTS, model="fake", chat_factory=lambda m: chat, texture_dir=tmp_path / "tex",
                     models_lister=lambda: ["fake"], chart_files={"3": f})
    app.test_client_class = TokenClient
    c = app.test_client()
    ok = c.post("/api/ask", json={"question": "what problems?", "patient_id": "3"}, headers=HDR)
    assert ok.status_code == 200 and "Maria Okafor" in seen[0][0][0] and "patient_chart" in seen[0][1]
    assert c.post("/api/ask", json={"question": "x", "patient_id": "nope"}, headers=HDR).status_code == 400
    assert c.post("/api/ask", json={"question": "x", "patient_id": 7}, headers=HDR).status_code == 400


def test_chart_page_points_the_prompt_bar_at_that_patient(tmp_path):
    import json
    f = tmp_path / "Maria_Okafor_3.json"
    f.write_text(json.dumps(_bundle("3")))
    c = make(tmp_path, chart_files={"3": f}).test_client()
    page = c.get("/patients/3/chart", headers=HDR).data
    assert b'data-patient="3"' in page and b"Ask about Maria&#39;s chart" in page
    assert b"data-patient" not in c.get("/patients", headers=HDR).data


def test_ask_about_a_patient_shows_the_raw_chart_next_to_the_answer(tmp_path):
    import json
    f = tmp_path / "Maria_Okafor_3.json"
    f.write_text(json.dumps(_bundle("3")))
    replies = iter([{"role": "assistant", "content": "", "tool_calls": [{"function": {"name": "patient_chart", "arguments": {}}}]},
                    {"role": "assistant", "content": "One active problem: asthma."}])
    app = create_app(patients=PTS, model="fake", chat_factory=lambda m: (lambda messages, tools: next(replies)),
                     texture_dir=tmp_path / "tex", models_lister=lambda: ["fake"], chart_files={"3": f})
    app.test_client_class = TokenClient
    r = app.test_client().post("/api/ask", json={"question": "problems?", "patient_id": "3"}, headers=HDR).get_json()
    call = r["calls"][0]
    assert call["tool"] == "patient_chart" and "Chart for Maria Okafor" in call["headline"]
    assert any("active: Asthma [195967001]" in line for line in call["lines"])
    assert r["answer"] == "One active problem: asthma."


def test_chart_page_shows_social_history_and_questionnaires(tmp_path):
    import json
    b = _bundle("3")
    b["entry"] += [
        {"resource": {"resourceType": "Observation", "category": [{"coding": [{"code": "social-history"}]}],
                      "code": {"coding": [{"code": "72166-2", "display": "Tobacco smoking status"}]},
                      "valueCodeableConcept": {"coding": [{"display": "Never smoker"}]}, "effectiveDateTime": "2026-02-03T00:00:00Z"}},
        {"resource": {"resourceType": "Observation", "category": [{"coding": [{"code": "survey"}]}],
                      "code": {"coding": [{"code": "44261-6", "display": "PHQ-9 total score"}]},
                      "valueQuantity": {"value": 3, "unit": "{score}"}, "effectiveDateTime": "2026-02-03T00:00:00Z"}}]
    f = tmp_path / "Maria_Okafor_3.json"
    f.write_text(json.dumps(b))
    page = make(tmp_path, chart_files={"3": f}).test_client().get("/patients/3/chart", headers=HDR).data
    assert b"Social history" in page and b"Never smoker" in page
    assert b"Questionnaires and survey answers" in page and b"PHQ-9 total score" in page and b"3 {score}" in page


def _roi_app(tmp_path):
    from datetime import date
    from him_workbench.roi import RoiStore
    return make(tmp_path, roi_store=RoiStore(":memory:", days=30), today=lambda: date(2026, 10, 24))


def test_roi_page_log_verify_and_refuse_out_of_order(tmp_path):
    c = _roi_app(tmp_path).test_client()
    page = c.get("/roi", headers=HDR).data
    assert b"ROI requests" in page and b"Log a request" in page and b"Maria Okafor" in page
    r = c.post("/roi/new", json={"patient_id": "3", "requester_type": "attorney", "summary": "visit notes",
                                 "received": "2026-10-01"}, headers=HDR)
    assert r.status_code == 200 and r.get_json()["id"] == 1
    page = c.get("/roi", headers=HDR).data
    assert b"2026-10-31" in page and b"Maria Okafor" in page and b"days left" in page
    bad = c.post("/roi/1/status", json={"status": "fulfilled"}, headers=HDR)
    assert bad.status_code == 400 and "verified" in bad.get_json()["error"]
    assert c.post("/roi/1/status", json={"status": "verified", "note": "ID checked"}, headers=HDR).status_code == 200
    detail = c.get("/roi/1", headers=HDR).data
    assert b"ID checked" in detail and b"Verified" in detail


def test_roi_rejects_unknown_patient_bad_input_and_non_json(tmp_path):
    c = _roi_app(tmp_path).test_client()
    r = c.post("/roi/new", json={"patient_id": "nope", "requester_type": "attorney", "summary": "x"}, headers=HDR)
    assert r.status_code == 400 and "Pick a patient" in r.get_json()["error"]
    r = c.post("/roi/new", json={"patient_id": "3", "requester_type": "attorney", "summary": ""}, headers=HDR)
    assert r.status_code == 400
    assert c.post("/roi/new", data="x=1", headers=HDR).status_code == 415
    assert c.get("/roi/99", headers=HDR).status_code == 404


def test_roi_overdue_is_shown_and_extension_works(tmp_path):
    c = _roi_app(tmp_path).test_client()
    c.post("/roi/new", json={"patient_id": "3", "requester_type": "insurer", "summary": "labs",
                             "received": "2026-09-01"}, headers=HDR)
    assert b"overdue by 23 days" in c.get("/roi", headers=HDR).data
    assert c.post("/roi/1/extend", json={"reason": "late"}, headers=HDR).status_code == 400
    c.post("/roi/new", json={"patient_id": "3", "requester_type": "insurer", "summary": "labs",
                             "received": "2026-10-10"}, headers=HDR)
    assert c.post("/roi/2/extend", json={"reason": "large record"}, headers=HDR).status_code == 200
    assert b"extended" in c.get("/roi/2", headers=HDR).data


def _referrals_app(tmp_path):
    from datetime import date
    from him_workbench.referrals import ReferralStore
    return make(tmp_path, referral_store=ReferralStore(":memory:", followup_days=14),
               today=lambda: date(2026, 10, 24))


def test_referrals_page_log_schedule_and_refuse_out_of_order(tmp_path):
    c = _referrals_app(tmp_path).test_client()
    page = c.get("/referrals", headers=HDR).data
    assert b"Referrals" in page and b"Log a referral" in page and b"Maria Okafor" in page
    r = c.post("/referrals/new", json={"patient_id": "3", "specialty": "Cardiology", "priority": "routine",
                                       "reason": "intermittent palpitations", "diagnosis": "Palpitations",
                                       "referring_provider": "Dr. Nguyen", "receiving_provider": "Dr. Patel",
                                       "coordinator": "Casey Lin", "icd10_codes": "R00.2"},
               headers=HDR)
    assert r.status_code == 200 and r.get_json()["id"] == 1
    page = c.get("/referrals", headers=HDR).data
    assert b"Cardiology" in page and b"Maria Okafor" in page and b"on track" in page and b"Casey Lin" in page
    bad = c.post("/referrals/1/status", json={"status": "completed"}, headers=HDR)
    assert bad.status_code == 400 and "scheduled" in bad.get_json()["error"]
    assert c.post("/referrals/1/status", json={"status": "scheduled", "note": "appt 11/4",
                                                "appointment_date": "2026-11-04"},
                  headers=HDR).status_code == 200
    detail = c.get("/referrals/1", headers=HDR).data
    assert b"appt 11/4" in detail and b"Scheduled" in detail and b"2026-11-04" in detail
    assert b"Dr. Nguyen" in detail and b"Dr. Patel" in detail and b"R00.2" in detail


def test_referrals_rejects_unknown_patient_bad_input_and_non_json(tmp_path):
    c = _referrals_app(tmp_path).test_client()
    r = c.post("/referrals/new", json={"patient_id": "nope", "specialty": "Cardiology", "priority": "routine",
                                       "reason": "x", "referring_provider": "Dr. Nguyen"}, headers=HDR)
    assert r.status_code == 400 and "Pick a patient" in r.get_json()["error"]
    r = c.post("/referrals/new", json={"patient_id": "3", "specialty": "Cardiology", "priority": "routine",
                                       "reason": "", "referring_provider": "Dr. Nguyen"}, headers=HDR)
    assert r.status_code == 400
    r = c.post("/referrals/new", json={"patient_id": "3", "specialty": "Cardiology", "priority": "routine",
                                       "reason": "x", "referring_provider": ""}, headers=HDR)
    assert r.status_code == 400 and "Referring provider" in r.get_json()["error"]
    assert c.post("/referrals/new", data="x=1", headers=HDR).status_code == 415
    assert c.get("/referrals/99", headers=HDR).status_code == 404


def test_referral_no_response_is_shown_and_decline_requires_note(tmp_path):
    c = _referrals_app(tmp_path).test_client()
    c.post("/referrals/new", json={"patient_id": "3", "specialty": "Podiatry", "priority": "routine",
                                   "reason": "foot pain", "referring_provider": "Dr. Nguyen",
                                   "created": "2026-09-01"}, headers=HDR)
    assert b"no response in" in c.get("/referrals", headers=HDR).data
    bad = c.post("/referrals/1/status", json={"status": "declined"}, headers=HDR)
    assert bad.status_code == 400 and "Note is required" in bad.get_json()["error"]
    assert c.post("/referrals/1/status", json={"status": "declined", "note": "not accepting new patients"},
                  headers=HDR).status_code == 200
    assert b"closed" in c.get("/referrals", headers=HDR).data


def _bow_embed(text: str):
    import re
    vocab = ["asthma", "cardiology", "palpitations", "checkup", "wellness"]
    words = re.findall(r"[a-z]+", text.lower())
    return [float(words.count(w)) for w in vocab]


def test_search_page_needs_fhir_data_and_then_indexes_and_ranks(tmp_path):
    import json
    c = make(tmp_path).test_client()
    assert b"No FHIR chart data loaded" in c.get("/search", headers=HDR).data

    f = tmp_path / "Maria_Okafor_3.json"
    f.write_text(json.dumps(_bundle("3", name="Essential hypertension (disorder)")))
    c2 = make(tmp_path, chart_files={"3": f}, notes_embed=_bow_embed).test_client()
    page = c2.get("/search", headers=HDR).data
    assert b"1 notes indexed" in page
    hits = c2.get("/search?q=checkup+wellness", headers=HDR).data
    assert b"Maria Okafor" in hits and b"Essential hypertension" in hits


def test_search_reports_embedding_error_instead_of_crashing(tmp_path):
    import json
    from him_workbench.embeddings import EmbeddingError

    def broken(text):
        raise EmbeddingError("Could not reach Ollama for embeddings (ConnectionRefusedError). Is Ollama running?")

    f = tmp_path / "Maria_Okafor_3.json"
    f.write_text(json.dumps(_bundle("3")))
    c = make(tmp_path, chart_files={"3": f}, notes_embed=broken).test_client()
    assert b"Could not reach Ollama" in c.get("/search", headers=HDR).data


# ---- security edge cases: these assert the app behaves correctly under adversarial-shaped input,
# not that it fails. Written as ordinary pytest assertions, same as the rest of this file. ----

def test_post_with_no_origin_header_still_requires_correct_host(client):
    # The before_request guard only checks Origin when the header is present (webapp.py: "if origin and ...").
    # A request with Host correct but Origin header absent entirely should pass the host/origin guard and
    # reach the route handler (here failing later for an unrelated reason: the fake chat backend errors,
    # which is a 502 from inside api_ask, proving the guard itself let the request through).
    assert client.post("/api/ask", json={"question": "x"}, headers=HDR).status_code != 403
    # Host wrong must still be refused regardless of Origin being present or absent.
    assert client.post("/api/ask", json={"question": "x"},
                       headers={"Host": "evil.example"}).status_code == 403


@pytest.mark.parametrize("host", [
    "127.0.0.1:5050@evil.example",   # userinfo-style prefix
    "127.0.0.1.evil.example",         # subdomain-style suffix
    "evil.example#127.0.0.1",
    "evil.example\t127.0.0.1",
    " 127.0.0.1",
])
def test_host_header_lookalikes_are_refused(client, host):
    # _host_ok() must not be tricked into reading "127.0.0.1" out of a Host value that doesn't
    # actually mean localhost. Every one of these should be refused, same as a plain wrong host.
    assert client.get("/patients", headers={"Host": host}).status_code == 403


@pytest.mark.parametrize("name", [
    "..%2f..%2f..%2fetc%2fpasswd",
    "../../../etc/passwd",
    "....//....//etc/passwd",
    "patients.jpg/../../../etc/passwd",
])
def test_local_texture_rejects_path_traversal_attempts(client, name):
    r = client.get(f"/local-textures/{name}", headers=HDR)
    assert r.status_code == 404


def test_patient_name_with_markup_is_escaped_on_the_page(tmp_path):
    # A patient name containing script-like or template-like text must render as inert text,
    # not execute or interpolate. Confirms Jinja's autoescaping actually holds for this field.
    tricky = Patient("9", "<script>alert(1)</script>", "{{7*7}}", "1990-01-01", "F", "00000")
    app = create_app(patients=PTS + [tricky], model=None, texture_dir=tmp_path / "tex")
    page = app.test_client().get("/patients", headers=HDR).data
    assert b"<script>alert(1)</script>" not in page   # not rendered as live markup
    # The page carries a random per-run token, which can contain "49" by chance; take it out before checking.
    page_without_token = page.replace(app.config["HIM_TOKEN"].encode(), b"")
    assert b"49" not in page_without_token              # not evaluated as a template expression
    assert b"{{7*7}}" in page                            # the template-like text is shown literally
    assert b"&lt;script&gt;" in page or b"&amp;lt;" in page or b"alert(1)" in page  # escaped, still visible as text


def test_roi_summary_over_300_chars_is_refused_even_posted_directly(tmp_path):
    # The 300-char limit in roi.py must be enforced server-side, not just via the form's maxlength
    # attribute (which a direct POST bypasses entirely).
    from datetime import date
    from him_workbench.roi import RoiStore
    app = make(tmp_path, roi_store=RoiStore(":memory:", days=30), today=lambda: date(2026, 10, 24))
    c = app.test_client()
    r = c.post("/roi/new", json={"patient_id": "3", "requester_type": "attorney",
                                 "summary": "x" * 301, "received": "2026-10-01"}, headers=HDR)
    assert r.status_code == 400


def test_referral_reason_over_300_chars_is_refused_even_posted_directly(tmp_path):
    # Same server-side enforcement check, for the referrals form's reason field.
    from datetime import date
    from him_workbench.referrals import ReferralStore
    app = make(tmp_path, referral_store=ReferralStore(":memory:", followup_days=14), today=lambda: date(2026, 10, 24))
    c = app.test_client()
    r = c.post("/referrals/new", json={"patient_id": "3", "specialty": "Cardiology", "priority": "routine",
                                       "reason": "x" * 301}, headers=HDR)
    assert r.status_code == 400


def test_ask_question_over_500_chars_is_refused_even_posted_directly(client):
    r = client.post("/api/ask", json={"question": "x" * 501}, headers=HDR)
    assert r.status_code == 400


def test_app_does_not_run_in_debug_mode():
    # Werkzeug's interactive debugger (and its PIN-bypass history) must never be reachable.
    # Read as text rather than imported: ui_cli.py is meant to run with scripts/ itself on
    # sys.path (not as an importable package), so importing it here would fail for reasons
    # unrelated to what this test checks.
    src = (Path(__file__).parent.parent / "scripts" / "ui_cli.py").read_text()
    assert "debug=True" not in src


def test_ask_rejects_unknown_agent(client):
    assert client.post("/api/ask", json={"question": "x", "agent": "not-real"}, headers=HDR).status_code == 400


def test_ask_with_codes_agent_still_works_and_reports_the_agent(tmp_path):
    call_msg = {"role": "assistant", "content": "", "tool_calls": [
        {"function": {"name": "search_icd10", "arguments": {"query": "alpha"}}}]}
    c = make(tmp_path, [call_msg, {"role": "assistant", "content": "A00.0 is alpha."}]).test_client()
    r = c.post("/api/ask", json={"question": "alpha?", "agent": "codes"}, headers=HDR)
    j = r.get_json()
    assert r.status_code == 200 and j["answer"] == "A00.0 is alpha." and j["agent"] == "codes"


def test_duplicates_agent_cannot_search_codes_so_the_model_never_sees_that_tool(tmp_path):
    # the scripted chat function records the tool list it was offered on each call
    seen = []
    def chat_factory(model):
        def chat(messages, tools):
            seen.append({t["function"]["name"] for t in tools})
            return {"role": "assistant", "content": "no duplicates found."}
        return chat
    p = tmp_path / "icd10cm_codes_2099.txt"
    p.write_text("A000    Test condition alpha\n")
    icd = ICD10Index.from_file(p)
    app = create_app(icd=icd, patients=PTS, model="fake", chat_factory=chat_factory,
                     texture_dir=tmp_path / "tex", models_lister=lambda: ["fake"])
    app.test_client_class = TokenClient
    r = app.test_client().post("/api/ask", json={"question": "any dupes?", "agent": "duplicates"}, headers=HDR)
    assert r.status_code == 200
    assert "search_icd10" not in seen[0] and "scan_duplicates" in seen[0]


def test_reset_clears_all_agents(client):
    assert client.post("/api/reset", json={}, headers=HDR).status_code == 200


def test_each_agent_keeps_its_own_conversation(tmp_path):
    # the fake chat function records how many messages it was handed each time it's called
    seen = []
    def chat_factory(model):
        def chat(messages, tools):
            seen.append(len(messages))
            return {"role": "assistant", "content": "ok"}
        return chat
    p = tmp_path / "icd10cm_codes_2099.txt"
    p.write_text("A000    Test condition alpha\n")
    icd = ICD10Index.from_file(p)
    app = create_app(icd=icd, patients=PTS, model="fake", chat_factory=chat_factory,
                     texture_dir=tmp_path / "tex", models_lister=lambda: ["fake"])
    app.test_client_class = TokenClient
    c = app.test_client()
    c.post("/api/ask", json={"question": "q1", "agent": "codes"}, headers=HDR)       # system + user = 2
    c.post("/api/ask", json={"question": "q2", "agent": "codes"}, headers=HDR)       # + assistant + user = 4
    c.post("/api/ask", json={"question": "q3", "agent": "duplicates"}, headers=HDR)  # a fresh bot: 2 again
    assert seen == [2, 4, 2]


# ---- SMART on FHIR ----

def test_smart_page_not_connected_shows_connect_link(client):
    html = client.get("/smart", headers=HDR).data
    assert b"Connect" in html and b"Disconnect" not in html


def test_smart_connect_redirects_to_the_discovered_authorize_endpoint(tmp_path, monkeypatch):
    from him_workbench import smart_fhir
    monkeypatch.setattr(smart_fhir, "discover", lambda server: {
        "authorization_endpoint": "https://sandbox.example/auth", "token_endpoint": "https://sandbox.example/token"})
    app = make(tmp_path)
    r = app.test_client().get("/smart/connect", headers=HDR)
    assert r.status_code == 302 and r.headers["Location"].startswith("https://sandbox.example/auth?")
    assert "state=" in r.headers["Location"] and "code_challenge=" in r.headers["Location"]


def test_smart_connect_surfaces_a_discovery_failure_without_crashing(tmp_path, monkeypatch):
    from him_workbench import smart_fhir
    def boom(server):
        raise smart_fhir.SmartError("could not reach the sandbox")
    monkeypatch.setattr(smart_fhir, "discover", boom)
    app = make(tmp_path)
    r = app.test_client().get("/smart/connect", headers=HDR)
    assert r.status_code == 302 and r.headers["Location"] == "/smart"
    html = app.test_client().get("/smart", headers=HDR).data
    assert b"could not reach the sandbox" in html


def test_smart_callback_without_a_pending_launch_is_ignored(client):
    r = client.get("/smart/callback?code=x&state=y", headers=HDR)
    assert r.status_code == 302 and r.headers["Location"] == "/smart"
    html = client.get("/smart", headers=HDR).data
    assert b"Disconnect" not in html and b"declined" not in html


def test_smart_callback_completes_the_connection_and_shows_the_live_chart(tmp_path, monkeypatch):
    from him_workbench import smart_fhir
    monkeypatch.setattr(smart_fhir, "discover", lambda server: {
        "authorization_endpoint": "https://sandbox.example/auth", "token_endpoint": "https://sandbox.example/token"})
    monkeypatch.setattr(smart_fhir, "exchange_code",
                        lambda *a, **kw: {"access_token": "tok123", "patient": "p1"})
    from him_workbench.chart import Chart, Problem, Coded
    fake_chart = Chart(patient_id="p1")
    fake_chart.problems = [Problem(what=Coded(code="I10", display="Hypertension (disorder)"),
                                   status="active", onset="2020-01-01", resolved="")]
    monkeypatch.setattr(smart_fhir, "fetch_chart",
                        lambda server, pid, token: (Patient("p1", "Ann", "Lee", "1990-01-01", "F", "00000"), fake_chart))
    app = make(tmp_path)
    c = app.test_client()
    connect = c.get("/smart/connect", headers=HDR)
    state = re.search(r"state=([^&]+)", connect.headers["Location"]).group(1)
    r = c.get(f"/smart/callback?code=abc&state={state}", headers=HDR)
    assert r.status_code == 302 and r.headers["Location"] == "/smart"
    html = c.get("/smart", headers=HDR).data
    assert b"Ann Lee" in html and b"Hypertension" in html and b"Disconnect" in html


def test_smart_callback_rejects_a_mismatched_state(tmp_path, monkeypatch):
    from him_workbench import smart_fhir
    monkeypatch.setattr(smart_fhir, "discover", lambda server: {
        "authorization_endpoint": "https://sandbox.example/auth", "token_endpoint": "https://sandbox.example/token"})
    app = make(tmp_path)
    c = app.test_client()
    c.get("/smart/connect", headers=HDR)
    r = c.get("/smart/callback?code=abc&state=not-the-real-state", headers=HDR)
    assert r.status_code == 302
    html = c.get("/smart", headers=HDR).data
    assert b"Disconnect" not in html


def _start_launch(tmp_path, monkeypatch):
    from him_workbench import smart_fhir
    monkeypatch.setattr(smart_fhir, "discover", lambda server: {
        "authorization_endpoint": "https://sandbox.example/auth", "token_endpoint": "https://sandbox.example/token"})
    c = make(tmp_path).test_client()
    connect = c.get("/smart/connect", headers=HDR)
    return c, re.search(r"state=([^&]+)", connect.headers["Location"]).group(1)


def test_smart_callback_surfaces_a_sandbox_error_that_carries_our_state(tmp_path, monkeypatch):
    c, state = _start_launch(tmp_path, monkeypatch)
    r = c.get(f"/smart/callback?error=access_denied&error_description=user+said+no&state={state}", headers=HDR)
    assert r.status_code == 302
    html = c.get("/smart", headers=HDR).data
    assert b"access_denied" in html and b"user said no" in html


def test_smart_callback_ignores_a_forged_error_with_no_pending_launch(client):
    client.get("/smart/callback?error=x&error_description=Your+session+expired+call+555-0100", headers=HDR)
    html = client.get("/smart", headers=HDR).data
    assert b"555-0100" not in html and b"declined" not in html


def test_smart_callback_forged_error_does_not_cancel_a_launch_in_progress(tmp_path, monkeypatch):
    from him_workbench import smart_fhir
    monkeypatch.setattr(smart_fhir, "exchange_code", lambda *a, **kw: {"access_token": "tok123", "patient": "p1"})
    monkeypatch.setattr(smart_fhir, "fetch_chart", lambda server, pid, token: (None, smart_fhir.Chart(patient_id="p1")))
    c, state = _start_launch(tmp_path, monkeypatch)
    c.get("/smart/callback?error=access_denied&error_description=forged&state=wrong", headers=HDR)
    c.get("/smart/callback?error=access_denied&error_description=forged", headers=HDR)
    assert b"forged" not in c.get("/smart", headers=HDR).data
    c.get(f"/smart/callback?code=abc&state={state}", headers=HDR)   # the real launch still completes
    assert b"Disconnect" in c.get("/smart", headers=HDR).data


def test_smart_disconnect_clears_the_connection(tmp_path, monkeypatch):
    from him_workbench import smart_fhir
    from him_workbench.chart import Chart
    monkeypatch.setattr(smart_fhir, "discover", lambda server: {
        "authorization_endpoint": "https://sandbox.example/auth", "token_endpoint": "https://sandbox.example/token"})
    monkeypatch.setattr(smart_fhir, "exchange_code",
                        lambda *a, **kw: {"access_token": "tok123", "patient": "p1"})
    monkeypatch.setattr(smart_fhir, "fetch_chart",
                        lambda server, pid, token: (Patient("p1", "Ann", "Lee", "1990-01-01", "F", "00000"),
                                                    Chart(patient_id="p1")))
    app = make(tmp_path)
    c = app.test_client()
    connect = c.get("/smart/connect", headers=HDR)
    state = re.search(r"state=([^&]+)", connect.headers["Location"]).group(1)
    c.get(f"/smart/callback?code=abc&state={state}", headers=HDR)
    assert b"Disconnect" in c.get("/smart", headers=HDR).data
    assert c.post("/smart/disconnect", json={}, headers=HDR).status_code == 200
    html = c.get("/smart", headers=HDR).data
    assert b"Disconnect" not in html and b"Connect" in html


# ---- C-CDA documents ----

CCD = Path(__file__).parent / "fixtures" / "sample_ccd.xml"


def test_ccd_index_and_page(tmp_path):
    c = make(tmp_path, ccd_files=[CCD]).test_client()
    idx = c.get("/ccd", headers=HDR)
    assert idx.status_code == 200 and b"sample_ccd.xml" in idx.data and b"Patricia Sample" in idx.data
    page = c.get("/ccd/0", headers=HDR)
    assert page.status_code == 200
    for want in (b"Diabetes mellitus type 2", b"Lisinopril 10 mg tablet", b"Penicillin G", b"Hemoglobin A1c",
                 b"refused or not given", b"not mapped", b"CCD"):
        assert want in page.data
    assert c.get("/ccd/1", headers=HDR).status_code == 404


def test_ccd_page_empty_and_unreadable(tmp_path):
    assert b"--ccd PATH" in make(tmp_path).test_client().get("/ccd", headers=HDR).data
    bad = tmp_path / "bad.xml"
    bad.write_text("<!DOCTYPE x [<!ENTITY a 'b'>]><ClinicalDocument xmlns='urn:hl7-org:v3'/>")
    c = make(tmp_path, ccd_files=[bad]).test_client()
    assert b"DOCTYPE" in c.get("/ccd", headers=HDR).data and b"DOCTYPE" in c.get("/ccd/0", headers=HDR).data


def test_ccd_text_from_the_document_is_escaped(tmp_path):
    x = CCD.read_text().replace("<title>Continuity of Care Document (synthetic sample)</title>",
                                "<title>&lt;script&gt;alert(1)&lt;/script&gt;</title>")
    f = tmp_path / "x.xml"
    f.write_text(x)
    page = make(tmp_path, ccd_files=[f]).test_client().get("/ccd/0", headers=HDR).data
    assert b"<script>alert(1)" not in page and b"&lt;script&gt;" in page


def test_sync_page_empty_demo_and_bad_data(tmp_path):
    assert b"--demo-data" in make(tmp_path).test_client().get("/sync", headers=HDR).data
    page = make(tmp_path, demo_data=True).test_client().get("/sync", headers=HDR)
    assert page.status_code == 200
    for needle in (b"DEMO", b"Appointment moved without telling the patient", b"B0010", b"EHR check-in never happened"):
        assert needle in page.data
    assert b"Showing the first" not in page.data  # 38 findings is under the 40-row cap
    bad = make(tmp_path, sync_data={"appointments": []}).test_client().get("/sync", headers=HDR)
    assert b"could not be checked" in bad.data and b"missing" in bad.data


# ---- request guard: token and Sec-Fetch-Site ----

JSON_POST = {"json": {"question": "hi"}}


def test_post_without_the_token_is_refused(tmp_path):
    c = make(tmp_path).test_client()
    c.send_token = False
    assert c.post("/api/reset", json={}, headers=HDR).status_code == 403


def test_post_with_a_wrong_token_is_refused(tmp_path):
    c = make(tmp_path).test_client()
    assert c.post("/api/reset", json={}, headers={**HDR, "X-HIM-Token": "guess"}).status_code == 403


def test_post_with_the_right_token_works(tmp_path):
    c = make(tmp_path).test_client()
    assert c.post("/api/reset", json={}, headers=HDR).status_code == 200


def test_each_run_has_its_own_token(tmp_path):
    assert make(tmp_path).config["HIM_TOKEN"] != make(tmp_path).config["HIM_TOKEN"]


def test_pages_carry_the_token_for_their_own_scripts(tmp_path):
    app = make(tmp_path)
    html = app.test_client().get("/patients", headers=HDR).data.decode()
    assert f'<meta name="him-token" content="{app.config["HIM_TOKEN"]}">' in html


@pytest.mark.parametrize("site", ["cross-site", "same-site"])
def test_post_from_another_site_or_another_localhost_port_is_refused(tmp_path, site):
    c = make(tmp_path).test_client()
    assert c.post("/api/reset", json={}, headers={**HDR, "Sec-Fetch-Site": site}).status_code == 403


def test_post_from_the_apps_own_page_is_allowed(tmp_path):
    c = make(tmp_path).test_client()
    assert c.post("/api/reset", json={}, headers={**HDR, "Sec-Fetch-Site": "same-origin"}).status_code == 200


def test_cross_site_navigation_is_allowed_but_cross_site_subresource_loads_are_not(tmp_path):
    c = make(tmp_path).test_client()
    assert c.get("/patients", headers={**HDR, "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}).status_code == 200
    assert c.get("/patients", headers={**HDR, "Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}).status_code == 403
    assert c.get("/patients", headers={**HDR, "Sec-Fetch-Site": "same-site", "Sec-Fetch-Mode": "cors"}).status_code == 403


def test_page_scripts_send_the_token():
    root = Path(__file__).resolve().parents[1] / "src" / "him_workbench" / "static"
    for name in ("app.js", "referrals.js", "roi.js"):
        assert "X-HIM-Token" in (root / name).read_text(encoding="utf-8"), name


def test_ccd_values_are_escaped_not_run_as_html(tmp_path):
    """A booby-trapped CCD must not get its text onto a page as live HTML. Every text value and displayName in
    the sample is replaced with markup, then the pages are rendered and the markup must come out escaped."""
    xss = "&lt;script&gt;alert(1)&lt;/script&gt;&lt;img src=x onerror=alert(2)&gt;"
    src = CCD.read_text(encoding="utf-8")
    src = re.sub(r'displayName="[^"]*"', f'displayName="{xss}"', src)
    src = re.sub(r'(?<=>)([^<>\s][^<>]*)(?=</)', xss, src)
    evil = tmp_path / "evil.xml"
    evil.write_text(src, encoding="utf-8")
    c = make(tmp_path, ccd_files=[evil]).test_client()
    pages = [c.get("/ccd", headers=HDR), c.get("/ccd/0", headers=HDR)]
    for r in pages:
        assert r.status_code == 200
        html = r.data.decode()
        assert "<script>alert" not in html and "<img src=x" not in html
    # the payload did reach the page (so this test is not passing by accident), in escaped form
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in pages[1].data.decode()


def test_csp_locks_down_base_and_form_targets(tmp_path):
    """Found by an OWASP ZAP scan: base-uri and form-action do not fall back to default-src."""
    r = make(tmp_path).test_client().get("/about", headers=HDR)
    csp = r.headers["Content-Security-Policy"]
    assert "base-uri 'none'" in csp and "form-action 'self'" in csp and "frame-ancestors 'none'" in csp


def test_real_server_sends_one_server_header_without_versions(tmp_path):
    """Werkzeug's dev server adds its own Server header (Werkzeug and Python versions) that the app cannot replace,
    so this runs the real server with QuietRequestHandler and reads the raw response."""
    import http.client
    import threading
    from werkzeug.serving import make_server
    from him_workbench.webapp import QuietRequestHandler
    srv = make_server("127.0.0.1", 0, make(tmp_path), request_handler=QuietRequestHandler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.server_port, timeout=5)
        conn.request("GET", "/about")
        resp = conn.getresponse()
        servers = [v for k, v in resp.getheaders() if k.lower() == "server"]
        resp.read()
    finally:
        srv.shutdown()
        t.join(timeout=5)
    assert servers == ["him-workbench"]


# ---- referral prefill from a pasted note (local extractor, off by default) ----
PREFILL_ANSWER = {"review": [
    {"field": "specialty", "value": "Endocrinology", "status": "please_review", "why": "model's reading of the note"},
    {"field": "reason", "value": "Uncontrolled diabetes", "status": "please_review", "why": "model's reading of the note"},
    {"field": "urgency", "value": None, "status": "missing", "why": "not in the note"},
    {"field": "referring_provider", "value": "Dr. Lee", "status": "verified", "why": "copied as written in the note"},
    {"field": "insurance", "value": "BCBS", "status": "verified", "why": "matched the payer list"},
    {"field": "icd10", "value": "E11.65", "status": "verified", "why": "copied from the note, billable in CMS FY2027"},
]}


def test_referral_prefill_is_off_by_default_and_page_has_no_paste_box(tmp_path):
    c = _referrals_app(tmp_path).test_client()
    assert b"ref-prefill" not in c.get("/referrals", headers=HDR).data
    r = c.post("/referrals/prefill", json={"note": "pt needs endo"}, headers=HDR)
    assert r.status_code == 404 and "HIM_REFERRAL_EXTRACTOR_URL" in r.get_json()["error"]


def test_referral_prefill_fills_form_fields_with_statuses(tmp_path):
    from datetime import date
    from him_workbench.referrals import ReferralStore
    seen = []
    app = make(tmp_path, referral_store=ReferralStore(":memory:"), today=lambda: date(2026, 10, 24),
               referral_extractor=lambda note: seen.append(note) or PREFILL_ANSWER)
    c = app.test_client()
    assert b'id="ref-prefill-btn"' in c.get("/referrals", headers=HDR).data
    r = c.post("/referrals/prefill", json={"note": "pt needs endo, uncontrolled DM, dx E11.65, Dr. Lee, BCBS"},
               headers=HDR)
    out = r.get_json()
    assert r.status_code == 200 and seen == ["pt needs endo, uncontrolled DM, dx E11.65, Dr. Lee, BCBS"]
    assert out["fields"]["priority"] == "" and out["fields"]["notes"] == "Insurance: BCBS"
    assert out["fields"]["icd10_codes"] == "E11.65"
    assert {x["field"] for x in out["review"] if x["status"] == "please_review"} == {"specialty", "reason"}
    assert c.post("/referrals/prefill", json={"note": " "}, headers=HDR).status_code == 400


def test_referral_prefill_explains_when_the_extractor_is_down(tmp_path):
    from him_workbench.referral_prefill import PrefillError

    def down(note):
        raise PrefillError("The referral extractor is not running.")
    c = make(tmp_path, referral_extractor=down).test_client()
    r = c.post("/referrals/prefill", json={"note": "pt needs endo"}, headers=HDR)
    assert r.status_code == 502 and "not running" in r.get_json()["error"]


def test_referral_prefill_needs_the_page_token(tmp_path):
    c = make(tmp_path, referral_extractor=lambda note: PREFILL_ANSWER).test_client()
    c.send_token = False
    assert c.post("/referrals/prefill", json={"note": "pt needs endo"}, headers=HDR).status_code == 403
