const VPA_REGEX = /^[a-zA-Z0-9._-]{2,256}@[a-zA-Z]{2,64}$/;

const PRESETS = {
  refund_pin: {
    message_text:
      "Dear Customer, your excess electricity bill refund of Rs. 4,850 is approved! Accept the UPI collect request from ebill-refund.desk@okicici and enter your UPI PIN within 15 minutes to receive the refund directly in your bank account.",
    upi_id: "ebill-refund.desk@okicici",
  },
  kyc_phish: {
    message_text:
      "URGENT: Your bank account & UPI will be BLOCKED within 2 hours due to pending PAN/KYC verification. Update immediately via https://bit.ly/kyc-verify-now-2026 or pay Rs. 1 verification charge to kyc-support.desk@ybl.",
    upi_id: "kyc-support.desk@ybl",
  },
  ambiguous_delivery: {
    message_text:
      "Hi, your parcel could not be delivered due to incomplete address. Please send Rs. 49 redelivery fee to fastdelivery.agent99@okhdfcbank so we can dispatch today.",
    upi_id: "fastdelivery.agent99@okhdfcbank",
  },
  local_store: {
    message_text:
      "Thanks for shopping at Sri Lakshmi Kirana Store, Indiranagar. Bill #412 total is Rs. 340 for groceries. Pay via UPI at the counter.",
    upi_id: "srilakshmikiranastore@okaxis",
  },
};

const els = {
  healthStatus: document.getElementById("healthStatus"),
  apiKeyBar: document.getElementById("apiKeyBar"),
  apiKeyInput: document.getElementById("apiKeyInput"),
  form: document.getElementById("inspectForm"),
  messageText: document.getElementById("messageText"),
  upiId: document.getElementById("upiId"),
  vpaHint: document.getElementById("vpaHint"),
  dropzone: document.getElementById("dropzone"),
  imageInput: document.getElementById("imageInput"),
  dropzonePrompt: document.getElementById("dropzonePrompt"),
  imagePreview: document.getElementById("imagePreview"),
  previewImg: document.getElementById("previewImg"),
  previewName: document.getElementById("previewName"),
  removeImgBtn: document.getElementById("removeImgBtn"),
  clearBtn: document.getElementById("clearBtn"),
  submitBtn: document.getElementById("submitBtn"),
  btnSpinner: document.getElementById("btnSpinner"),
  errorBanner: document.getElementById("errorBanner"),
  emptyState: document.getElementById("emptyState"),
  resultsContainer: document.getElementById("resultsContainer"),
  verdictCard: document.getElementById("verdictCard"),
  riskPill: document.getElementById("riskPill"),
  actionPill: document.getElementById("actionPill"),
  riskScore: document.getElementById("riskScore"),
  scoreFill: document.getElementById("scoreFill"),
  verdictHeadline: document.getElementById("verdictHeadline"),
  verdictSummary: document.getElementById("verdictSummary"),
  telemetryPills: document.getElementById("telemetryPills"),
  evidenceList: document.getElementById("evidenceList"),
  stepsList: document.getElementById("stepsList"),
  cyberGuidance: document.getElementById("cyberGuidance"),
  uncertaintyNote: document.getElementById("uncertaintyNote"),
  traceMeta: document.getElementById("traceMeta"),
  traceBody: document.getElementById("traceBody"),
};

let selectedFile = null;
let stageTimer = null;

async function checkHealth() {
  try {
    const res = await fetch("/health");
    if (res.ok) {
      const info = await res.json();
      if (info.gemini_configured) {
        els.healthStatus.classList.add("online");
        els.healthStatus.classList.remove("fallback");
        els.healthStatus.querySelector("span:last-child").textContent =
          `API Online • ${info.model || "Gemini"}`;
        els.apiKeyBar.classList.add("hidden");
      } else {
        els.healthStatus.classList.add("fallback");
        els.healthStatus.classList.remove("online");
        els.healthStatus.querySelector("span:last-child").textContent =
          "API Online • Local Mode";
        els.apiKeyBar.classList.remove("hidden");
      }
      return;
    }
  } catch (_) {}
  els.healthStatus.querySelector("span:last-child").textContent = "API Unreachable";
}
checkHealth();

function updateVpaHint() {
  const val = els.upiId.value.trim();
  if (!val) {
    els.vpaHint.textContent = "Live VPA syntax check runs as you type.";
    els.vpaHint.className = "vpa-hint";
  } else if (VPA_REGEX.test(val)) {
    els.vpaHint.textContent = "✓ Valid UPI VPA syntax";
    els.vpaHint.className = "vpa-hint valid";
  } else {
    els.vpaHint.textContent = "⚠ Unusual or invalid VPA format (expected name@handle)";
    els.vpaHint.className = "vpa-hint invalid";
  }
}
els.upiId.addEventListener("input", updateVpaHint);

document.querySelectorAll(".preset-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    const preset = PRESETS[btn.dataset.preset];
    if (!preset) return;
    els.messageText.value = preset.message_text;
    els.upiId.value = preset.upi_id;
    updateVpaHint();
    hideError();
  });
});

els.clearBtn.addEventListener("click", () => {
  els.messageText.value = "";
  els.upiId.value = "";
  updateVpaHint();
  clearSelectedImage();
  hideError();
});

els.dropzone.addEventListener("click", (e) => {
  if (e.target === els.removeImgBtn) return;
  els.imageInput.click();
});

els.imageInput.addEventListener("change", () => {
  if (els.imageInput.files && els.imageInput.files[0]) {
    setSelectedImage(els.imageInput.files[0]);
  }
});

els.dropzone.addEventListener("dragover", (e) => {
  e.preventDefault();
  els.dropzone.classList.add("dragover");
});

els.dropzone.addEventListener("dragleave", () => {
  els.dropzone.classList.remove("dragover");
});

els.dropzone.addEventListener("drop", (e) => {
  e.preventDefault();
  els.dropzone.classList.remove("dragover");
  const file = e.dataTransfer.files && e.dataTransfer.files[0];
  if (file) setSelectedImage(file);
});

document.addEventListener("paste", (e) => {
  const items = e.clipboardData && e.clipboardData.items;
  if (!items) return;
  for (const item of items) {
    if (item.type && item.type.startsWith("image/")) {
      const file = item.getAsFile();
      if (file) {
        setSelectedImage(file);
        break;
      }
    }
  }
});

[els.messageText, els.upiId].forEach((el) => {
  el.addEventListener("keydown", (e) => {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") {
      e.preventDefault();
      els.form.requestSubmit();
    }
  });
});

els.removeImgBtn.addEventListener("click", (e) => {
  e.stopPropagation();
  clearSelectedImage();
});

function setSelectedImage(file) {
  selectedFile = file;
  const reader = new FileReader();
  reader.onload = () => {
    els.previewImg.src = reader.result;
    els.previewName.textContent = `${file.name || "pasted-image"} (${Math.max(1, Math.round(file.size / 1024))} KB)`;
    els.dropzonePrompt.classList.add("hidden");
    els.imagePreview.classList.remove("hidden");
  };
  reader.readAsDataURL(file);
}

function clearSelectedImage() {
  selectedFile = null;
  els.imageInput.value = "";
  els.previewImg.removeAttribute("src");
  els.imagePreview.classList.add("hidden");
  els.dropzonePrompt.classList.remove("hidden");
}

function showError(msg) {
  els.errorBanner.textContent = msg;
  els.errorBanner.classList.remove("hidden");
}

function hideError() {
  els.errorBanner.classList.add("hidden");
  els.errorBanner.textContent = "";
}

function startPipelineAnimation() {
  const chips = document.querySelectorAll(".stage-chip");
  chips.forEach((c) => c.classList.remove("active", "done"));
  let idx = 0;
  chips[0].classList.add("active");
  stageTimer = setInterval(() => {
    if (idx < chips.length - 1) {
      chips[idx].classList.remove("active");
      chips[idx].classList.add("done");
      idx += 1;
      chips[idx].classList.add("active");
    }
  }, 700);
}

function stopPipelineAnimation(trace) {
  if (stageTimer) {
    clearInterval(stageTimer);
    stageTimer = null;
  }
  const chips = document.querySelectorAll(".stage-chip");
  chips.forEach((c) => {
    c.classList.remove("active");
    if (trace) c.classList.add("done");
  });
  if (!trace || !trace.stages) return;

  const capture = trace.stages.find((s) => s.stage.startsWith("01"));
  const understand = trace.stages.find((s) => s.stage.startsWith("02"));
  const intent = trace.stages.find((s) => s.agent === "intent_agent");
  const verifier = trace.stages.find((s) => s.agent === "verifier_agent");
  const explain = trace.stages.find((s) => s.stage.startsWith("04"));

  if (capture) {
    document.getElementById("stageTime0").textContent = `${capture.duration_ms} ms`;
  }
  if (understand) {
    document.getElementById("stageTime1").textContent = `${understand.duration_ms} ms`;
  }
  if (intent && verifier) {
    document.getElementById("stageTime2").textContent = `${Math.max(intent.duration_ms, verifier.duration_ms)} ms (∥)`;
  }
  if (explain) {
    document.getElementById("stageTime3").textContent = `${explain.duration_ms} ms`;
  }
}

els.form.addEventListener("submit", async (e) => {
  e.preventDefault();
  hideError();

  const messageText = els.messageText.value.trim();
  const upiId = els.upiId.value.trim();
  if (!messageText && !upiId && !selectedFile) {
    showError("Provide at least one input: SMS/WhatsApp text, UPI ID, or an image.");
    return;
  }

  const formData = new FormData();
  formData.append("message_text", messageText);
  formData.append("upi_id", upiId);
  if (selectedFile) formData.append("image", selectedFile);

  const headers = {};
  const sessionKey = els.apiKeyInput ? els.apiKeyInput.value.trim() : "";
  if (sessionKey) {
    headers["X-Gemini-Api-Key"] = sessionKey;
  }

  els.submitBtn.disabled = true;
  els.btnSpinner.classList.remove("hidden");
  startPipelineAnimation();

  try {
    const resp = await fetch("/api/inspect", {
      method: "POST",
      headers,
      body: formData,
    });
    const data = await resp.json();
    if (!resp.ok) {
      stopPipelineAnimation(null);
      showError(data.detail || "Inspection failed. Please check your input or API configuration.");
      return;
    }
    stopPipelineAnimation(data.trace);
    renderResults(data);
  } catch (err) {
    stopPipelineAnimation(null);
    showError(`Network error: ${err.message}`);
  } finally {
    els.submitBtn.disabled = false;
    els.btnSpinner.classList.add("hidden");
  }
});

function escapeHtml(str) {
  return String(str ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function renderResults(data) {
  els.emptyState.classList.add("hidden");
  els.resultsContainer.classList.remove("hidden");

  els.verdictCard.className = `verdict-card risk-${data.risk_level}`;
  els.riskPill.className = `risk-pill ${data.risk_level}`;
  els.riskPill.textContent = `${data.risk_level} RISK`;
  els.actionPill.textContent = data.primary_action;
  els.riskScore.textContent = data.risk_score;

  const colorMap = { LOW: "#10b981", MEDIUM: "#f59e0b", HIGH: "#ef4444" };
  els.scoreFill.style.width = `${data.risk_score}%`;
  els.scoreFill.style.background = colorMap[data.risk_level] || "#38bdf8";

  els.verdictHeadline.textContent = data.headline;
  els.verdictSummary.textContent = data.plain_language_summary;

  const t = data.telemetry;
  const pills = [];
  const sbClass =
    t.safe_browsing.status === "threat_found"
      ? "danger"
      : t.safe_browsing.status === "clean"
      ? "ok"
      : "muted";
  pills.push(
    `<span class="t-pill ${sbClass}">Safe Browsing: ${escapeHtml(t.safe_browsing.status)}</span>`
  );

  const dohClass =
    t.dns_doh.status === "anomalies_found"
      ? "warn"
      : t.dns_doh.status === "ok"
      ? "ok"
      : "muted";
  pills.push(
    `<span class="t-pill ${dohClass}">Google DoH: ${escapeHtml(t.dns_doh.status)}</span>`
  );

  const upiClass =
    t.external_upi_check.status === "flagged"
      ? "danger"
      : t.external_upi_check.status === "ok"
      ? "ok"
      : "muted";
  pills.push(
    `<span class="t-pill ${upiClass}">UPI Check API: ${escapeHtml(t.external_upi_check.status)}</span>`
  );

  if (t.vpa_lure_keywords && t.vpa_lure_keywords.length) {
    pills.push(
      `<span class="t-pill warn">VPA Lure Terms: ${escapeHtml(t.vpa_lure_keywords.join(", "))}</span>`
    );
  }
  if (t.handle_mismatch_detected) {
    pills.push(`<span class="t-pill danger">Handle Mismatch Detected</span>`);
  }
  if (t.shortened_urls && t.shortened_urls.length) {
    pills.push(
      `<span class="t-pill warn">Shortened URLs: ${t.shortened_urls.length}</span>`
    );
  }
  if (t.ip_literal_urls && t.ip_literal_urls.length) {
    pills.push(
      `<span class="t-pill danger">IP-Literal URLs: ${t.ip_literal_urls.length}</span>`
    );
  }
  if (t.pin_or_qr_trap_signals && t.pin_or_qr_trap_signals.length) {
    pills.push(
      `<span class="t-pill danger">PIN/QR Trap Signals: ${t.pin_or_qr_trap_signals.length}</span>`
    );
  }
  els.telemetryPills.innerHTML = pills.join("");

  els.evidenceList.innerHTML = (data.evidence || [])
    .map(
      (item) => `
      <div class="evidence-item sev-${escapeHtml(item.severity)}">
        <div class="evidence-head">
          <strong>${escapeHtml(item.tag)} (${escapeHtml(item.severity)})</strong>
          <span class="evidence-source">${escapeHtml(item.source)}</span>
        </div>
        <div>${escapeHtml(item.detail)}</div>
      </div>`
    )
    .join("");

  els.stepsList.innerHTML = (data.recommended_next_steps || [])
    .map((s) => `<li>${escapeHtml(s)}</li>`)
    .join("");
  els.cyberGuidance.textContent = data.cyber_safety_guidance;
  els.uncertaintyNote.textContent = data.uncertainty_note
    ? `Transparency note: ${data.uncertainty_note}`
    : "";

  els.traceMeta.textContent = `${data.trace.model} • ${data.trace.total_duration_ms} ms total`;
  const stageRows = (data.trace.stages || [])
    .map(
      (st) => `
      <div class="trace-row">
        <div class="trace-row-top">
          <strong>${escapeHtml(st.stage)} — ${escapeHtml(st.agent)}</strong>
          <span>${st.duration_ms} ms</span>
        </div>
        <div>${escapeHtml(st.summary)}</div>
      </div>`
    )
    .join("");

  els.traceBody.innerHTML = `${stageRows}<pre class="trace-json">${escapeHtml(
    JSON.stringify(data.trace, null, 2)
  )}</pre>`;
}
