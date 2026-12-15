const draftPage = document.body.dataset.draftPage;
document.querySelectorAll(".draft-tabs a").forEach((link) => {
  if (new URL(link.href).pathname === location.pathname) link.setAttribute("aria-current", "page");
});
const accessKeyInput = document.querySelector("#access-key");
if (accessKeyInput) {
  accessKeyInput.value = sessionStorage.getItem("knowledge-agent:admin-key") || "";
  accessKeyInput.addEventListener("input", () => {
    sessionStorage.setItem("knowledge-agent:admin-key", accessKeyInput.value.trim());
  });
}

function requestHeaders(json = false) {
  const headers = {};
  const key = accessKeyInput?.value.trim();
  if (key) headers["X-Admin-Key"] = key;
  if (json) headers["Content-Type"] = "application/json";
  return headers;
}

async function apiRequest(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || `Request failed (${response.status})`);
  return data;
}

function status(element, message, error = false) {
  element.textContent = message;
  element.classList.toggle("error", error);
}

function setBusy(button, busy, label) {
  button.disabled = busy;
  button.textContent = busy ? "Working…" : label;
}

function fieldElement(name) {
  const wrapper = document.createElement("div");
  const label = document.createElement("label");
  const input = document.createElement("input");
  const id = `field-${name}`;
  label.htmlFor = id;
  label.textContent = name.replaceAll("_", " ");
  input.id = id;
  input.name = name;
  input.required = true;
  input.setAttribute("aria-required", "true");
  wrapper.append(label, input);
  return wrapper;
}

async function loadTemplates(selectedId = "") {
  const select = document.querySelector("#template-select");
  const state = document.querySelector("#template-state");
  const fields = document.querySelector("#template-fields");
  status(state, "Loading available templates.");
  try {
    const templates = await apiRequest("/v1/templates", { headers: requestHeaders() });
    select.replaceChildren();
    if (!templates.length) {
      const option = new Option("No templates yet", "");
      select.add(option);
      fields.replaceChildren();
      status(state, "Upload a DOCX template to begin.");
      return;
    }
    templates.forEach((item) => select.add(new Option(item.name, item.id)));
    if (selectedId) select.value = selectedId;
    const renderFields = () => {
      const template = templates.find((item) => item.id === select.value);
      fields.replaceChildren(...(template?.fields || []).map(fieldElement));
      status(state, template ? `${template.fields.length} required fields.` : "Choose a template.");
    };
    select.onchange = renderFields;
    renderFields();
  } catch (error) {
    status(state, `${error.message}. Check the access key and retry.`, true);
  }
}

function setupDocuments() {
  const upload = document.querySelector("#template-upload-form");
  const uploadButton = upload.querySelector("button");
  const select = document.querySelector("#template-select");
  const generate = document.querySelector("#generate-button");
  const state = document.querySelector("#document-status");
  document.querySelector("#document-download").addEventListener("click", async (event) => {
    event.preventDefault();
    const link = event.currentTarget;
    try {
      const response = await fetch(link.href, { headers: requestHeaders() });
      if (!response.ok) throw new Error(`Download failed (${response.status})`);
      const url = URL.createObjectURL(await response.blob());
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `draft-${link.href.split("/").at(-2)}.docx`;
      anchor.click();
      window.setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (error) { status(state, error.message, true); }
  });
  loadTemplates();
  upload.addEventListener("submit", async (event) => {
    event.preventDefault();
    setBusy(uploadButton, true, "Upload template");
    status(state, "Uploading template…");
    try {
      const body = new FormData();
      body.append("file", document.querySelector("#template-file").files[0]);
      const result = await apiRequest("/v1/templates/upload", {
        method: "POST", headers: requestHeaders(), body,
      });
      status(state, `Uploaded ${result.name}.`);
      await loadTemplates(result.id);
      upload.reset();
    } catch (error) {
      status(state, error.message, true);
    } finally { setBusy(uploadButton, false, "Upload template"); }
  });
  generate.addEventListener("click", async () => {
    if (!select.value) { status(state, "Choose a template first.", true); return; }
    const inputs = [...document.querySelectorAll("#template-fields input")];
    const invalid = inputs.find((input) => !input.value.trim());
    if (invalid) { invalid.focus(); status(state, "Complete every template field.", true); return; }
    const fields = Object.fromEntries(inputs.map((input) => [input.name, input.value.trim()]));
    setBusy(generate, true, "Create draft");
    status(state, "Creating document…");
    const resultPanel = document.querySelector("#document-result");
    const preview = document.querySelector("#document-preview");
    resultPanel.hidden = false;
    preview.textContent = "";
    try {
      const response = await fetch("/v1/documents/generate/stream", {
        method: "POST", headers: requestHeaders(true),
        body: JSON.stringify({ template_id: select.value, fields }),
      });
      let completed = false;
      await readNdjson(response, (eventData) => {
        if (eventData.type === "token") preview.textContent += eventData.text;
        else if (eventData.type === "done") {
          completed = true;
          const result = eventData.draft;
          preview.textContent = result.body;
          document.querySelector("#document-download").href = result.download_url;
          document.querySelector("#document-feedback").href = `/ui/feedback-review.html?draft_id=${encodeURIComponent(result.id)}`;
          status(state, "Draft ready for review.");
        } else if (eventData.type === "error") throw new Error(eventData.detail);
      });
      if (!completed) throw new Error("The document stream ended before the draft was saved.");
    } catch (error) { status(state, error.message, true); }
    finally { setBusy(generate, false, "Create draft"); }
  });
}

async function readNdjson(response, onEvent) {
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || `Request failed (${response.status})`);
  }
  if (!response.body) throw new Error("Streaming is unavailable in this browser.");
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let newline;
      while ((newline = buffer.indexOf("\n")) >= 0) {
        const line = buffer.slice(0, newline);
        buffer = buffer.slice(newline + 1);
        if (line.trim()) onEvent(JSON.parse(line));
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) onEvent(JSON.parse(buffer));
  } finally { reader.releaseLock(); }
}

function setupResponses() {
  const form = document.querySelector("#response-form");
  const button = form.querySelector("button");
  const result = document.querySelector("#response-result");
  const preview = document.querySelector("#response-preview");
  const citations = document.querySelector("#response-citations");
  const feedbackLink = document.querySelector("#response-feedback");
  const state = document.querySelector("#response-status");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    setBusy(button, true, "Draft response");
    result.hidden = false;
    preview.textContent = "";
    citations.replaceChildren();
    feedbackLink.hidden = true;
    status(state, "Retrieving policy evidence…");
    let completed = false;
    try {
      const response = await fetch("/v1/responses/draft/stream", {
        method: "POST", headers: requestHeaders(true),
        body: JSON.stringify({
          query: document.querySelector("#response-query").value.trim(),
          policy_type: document.querySelector("#policy-type").value.trim() || null,
          owner_department: document.querySelector("#owner-department").value.trim() || null,
        }),
      });
      await readNdjson(response, (eventData) => {
        if (eventData.type === "token") {
          preview.textContent += eventData.text;
          status(state, "Drafting response…");
        } else if (eventData.type === "done") {
          completed = true;
          const draft = eventData.draft;
          preview.textContent = draft.body;
          draft.citations.forEach((source) => {
            const item = document.createElement("li");
            item.textContent = `${source.source_document} — ${source.section}${source.page ? `, page ${source.page}` : ""}`;
            citations.append(item);
          });
          if (!draft.citations.length) {
            const item = document.createElement("li");
            item.textContent = "No cited policy evidence. Review before use.";
            citations.append(item);
          }
          feedbackLink.href = `/ui/feedback-review.html?draft_id=${encodeURIComponent(draft.id)}`;
          feedbackLink.hidden = false;
          status(state, "Draft ready for review.");
        } else if (eventData.type === "error") {
          throw new Error(eventData.detail || "Drafting failed");
        }
      });
      if (!completed) throw new Error("The stream ended before the draft was saved.");
    } catch (error) { status(state, error.message, true); }
    finally { setBusy(button, false, "Draft response"); }
  });
}

function feedbackItem(item) {
  const article = document.createElement("article");
  article.className = "feedback-item";
  const title = document.createElement("strong");
  title.textContent = `Draft ${item.draft_id}`;
  const correction = document.createElement("p");
  correction.textContent = item.correction;
  const reason = document.createElement("p");
  reason.textContent = `Reason: ${item.reason}`;
  const original = document.createElement("details");
  const summary = document.createElement("summary");
  summary.textContent = "Original draft";
  const body = document.createElement("pre");
  body.textContent = item.draft_body || "Original draft is unavailable.";
  original.append(summary, body);
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = "Approve correction";
  button.addEventListener("click", async () => {
    setBusy(button, true, "Approve correction");
    try {
      await apiRequest(`/v1/feedback/${encodeURIComponent(item.id)}/approve`, {
        method: "POST", headers: requestHeaders(),
      });
      await loadFeedback();
      status(document.querySelector("#feedback-status"), "Correction approved for future drafts.");
    } catch (error) {
      status(document.querySelector("#feedback-status"), error.message, true);
      setBusy(button, false, "Approve correction");
    }
  });
  article.append(title, correction, reason, original, button);
  return article;
}

async function loadFeedback() {
  const list = document.querySelector("#feedback-list");
  list.textContent = "Loading feedback…";
  try {
    const items = await apiRequest("/v1/feedback?status_filter=pending", { headers: requestHeaders() });
    list.replaceChildren();
    if (!items.length) {
      list.textContent = "No corrections are waiting for approval.";
    } else { list.append(...items.map(feedbackItem)); }
  } catch (error) { list.textContent = `${error.message}. Check the access key and retry.`; }
}

function setupFeedback() {
  const form = document.querySelector("#feedback-form");
  const button = form.querySelector("button");
  const state = document.querySelector("#feedback-status");
  const draftId = new URLSearchParams(location.search).get("draft_id");
  if (draftId) document.querySelector("#feedback-draft-id").value = draftId;
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    setBusy(button, true, "Submit for review");
    try {
      await apiRequest("/v1/feedback", {
        method: "POST", headers: requestHeaders(true),
        body: JSON.stringify({
          draft_id: document.querySelector("#feedback-draft-id").value.trim(),
          correction: document.querySelector("#feedback-correction").value.trim(),
          reason: document.querySelector("#feedback-reason").value.trim(),
        }),
      });
      status(state, "Correction submitted for approval.");
      form.reset();
      await loadFeedback();
    } catch (error) { status(state, error.message, true); }
    finally { setBusy(button, false, "Submit for review"); }
  });
  document.querySelector("#refresh-feedback").addEventListener("click", loadFeedback);
  loadFeedback();
}

if (draftPage === "documents") setupDocuments();
if (draftPage === "responses") setupResponses();
if (draftPage === "feedback") setupFeedback();
