// Sends the referral forms as JSON (the app only accepts JSON posts), then reloads. Runs offline.
(function () {
  "use strict";
  document.querySelectorAll("form[data-ref]").forEach(function (form) {
    form.addEventListener("submit", function (e) {
      e.preventDefault();
      var msg = form.querySelector(".ref-msg");
      var body = {};
      new FormData(form).forEach(function (v, k) { body[k] = v; });
      var token = (document.querySelector('meta[name="him-token"]') || {}).content || "";
      fetch(form.dataset.ref, {
        method: "POST", headers: { "Content-Type": "application/json", "X-HIM-Token": token }, body: JSON.stringify(body)
      }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
        .then(function (res) {
          if (res.ok) { window.location.reload(); }
          else if (msg) { msg.textContent = res.body.error || "Could not save."; }
        })
        .catch(function () { if (msg) msg.textContent = "Could not reach the app."; });
    });
  });

  // Prefill from a pasted note (only on the page when the local referral extractor is turned on).
  // Suggests values only: model fields need a "checked" tick before the form will submit. Text is set with
  // .value / .textContent only, never as HTML.
  var btn = document.getElementById("ref-prefill-btn");
  var form = document.querySelector("form.ref-form");
  if (!btn || !form) { return; }
  var pmsg = document.querySelector(".ref-prefill-msg");
  var NAMES = { specialty: "specialty", reason: "reason", priority: "priority",
                referring_provider: "referring provider", icd10_codes: "ICD-10 codes", notes: "notes" };
  var TAG = { verified: "verified", please_review: "please review", missing: "missing" };

  function apply(out) {
    form.querySelectorAll(".ref-tag").forEach(function (t) { t.textContent = ""; t.className = "ref-tag"; t.title = ""; });
    var checks = form.querySelector(".ref-checks");
    checks.textContent = "";
    checks.hidden = true;
    var pr = form.elements.priority;
    var old = pr.querySelector("option[data-blank]");
    if (old) { old.remove(); }
    out.review.forEach(function (row) {
      var el = form.elements[row.field];
      if (!el || !NAMES[row.field]) { return; }
      var value = out.fields[row.field] || "";
      if (row.field === "priority" && !value) {
        var blank = document.createElement("option");
        blank.value = ""; blank.textContent = "pick one"; blank.setAttribute("data-blank", "");
        pr.insertBefore(blank, pr.firstChild);
      }
      el.value = value;
      var tag = form.querySelector('.ref-tag[data-tag="' + row.field + '"]');
      if (tag) {
        tag.className = "ref-tag " + row.status;
        tag.textContent = row.status === "missing" ? "missing: " + row.why : TAG[row.status];
        tag.title = row.why;
      }
      if (row.status === "please_review") {
        var lab = document.createElement("label");
        var box = document.createElement("input");
        box.type = "checkbox"; box.required = true;
        lab.appendChild(box);
        lab.appendChild(document.createTextNode("I checked the " + NAMES[row.field]));
        checks.appendChild(lab);
        checks.hidden = false;
      }
    });
  }

  btn.addEventListener("click", function () {
    var token = (document.querySelector('meta[name="him-token"]') || {}).content || "";
    var note = document.getElementById("ref-note").value;
    pmsg.textContent = "Asking the extractor...";
    btn.disabled = true;
    fetch("/referrals/prefill", {
      method: "POST", headers: { "Content-Type": "application/json", "X-HIM-Token": token }, body: JSON.stringify({ note: note })
    }).then(function (r) { return r.json().then(function (j) { return { ok: r.ok, body: j }; }); })
      .then(function (res) {
        btn.disabled = false;
        if (!res.ok) { pmsg.textContent = res.body.error || "Could not fill in the form."; return; }
        apply(res.body);
        pmsg.textContent = "Filled in. Check every field, tick the boxes, then log the referral.";
      })
      .catch(function () { btn.disabled = false; pmsg.textContent = "Could not reach the app."; });
  });
})();
