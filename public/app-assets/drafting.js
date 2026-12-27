(() => {
const draftPage = document.body.dataset.draftPage;
document.querySelectorAll(".draft-tabs a").forEach((link) => {
  if (new URL(link.href).pathname === location.pathname) link.setAttribute("aria-current", "page");
});
function requestHeaders(json = false) {
  return json ? {"Content-Type": "application/json"} : {};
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
  if (button.id === "generate-button") {
    button.setAttribute("aria-label", busy ? "Creating draft" : label);
    button.classList.toggle("is-busy", busy);
    return;
  }
  button.textContent = busy ? "Working…" : label;
}

function submitPromptOnEnter(prompt, button, submit) {
  prompt.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.shiftKey || event.ctrlKey || event.metaKey || event.altKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!button.disabled) submit();
  });
}

function fieldElement(name) {
  const wrapper = document.createElement("div");
  const label = document.createElement("label");
  const input = document.createElement("input");
  const id = `field-${name}`;
  label.htmlFor = id;
  label.textContent = `${name.replaceAll("_", " ")} (optional override)`;
  input.id = id;
  input.name = name;
  input.placeholder = "Leave blank for an AI suggestion";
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
    select.add(new Option("No template", ""));
    if (!templates.length) {
      fields.replaceChildren();
      status(state, "No templates available. You can still create a document from your prompt.");
      return;
    }
    templates.forEach((item) => select.add(new Option(item.name, item.id)));
    if (selectedId) select.value = selectedId;
    const renderFields = () => {
      const template = templates.find((item) => item.id === select.value);
      fields.replaceChildren(...(template?.fields || []).map(fieldElement));
      status(state, template
        ? template.fields.length
          ? `${template.fields.length} placeholder fields. Leave blank for AI suggestions.`
          : "No placeholders in this template. Use the prompt to edit its existing text."
        : "Choose a template.");
    };
    select.onchange = renderFields;
    renderFields();
  } catch (error) {
    status(state, `${error.message}. Check your account permissions and retry.`, true);
  }
}

function setupDocuments() {
  document.querySelector("#document-new-chat").addEventListener("click", () => {
    document.querySelector("#draft-prompt").value = "";
    document.querySelector("#draft-attachment").value = "";
    document.querySelector("#template-select").value = "";
    document.querySelectorAll("#template-fields input, #document-question-list input")
      .forEach((input) => { input.value = ""; });
    document.querySelector("#template-upload-form").reset();
    document.querySelector(".draft-template-upload").open = false;
    window.location.reload();
  });
  const upload = document.querySelector("#template-upload-form");
  const uploadButton = upload.querySelector("button");
  const select = document.querySelector("#template-select");
  const generate = document.querySelector("#generate-button");
  const state = document.querySelector("#document-status");
  const prompt = document.querySelector("#draft-prompt");
  submitPromptOnEnter(prompt, generate, () => generate.click());
  const attachment = document.querySelector("#draft-attachment");
  const attachmentStatus = document.querySelector("#draft-attachment-status");
  const questionsPanel = document.querySelector("#document-questions");
  const questionList = document.querySelector("#document-question-list");
  let attachedFile = null;
  let pendingPrompt = "";
  let pendingQuestions = [];
  let pendingValues = {};

  select.addEventListener("change", () => {
    pendingPrompt = "";
    pendingQuestions = [];
    pendingValues = {};
    questionList.replaceChildren();
    questionsPanel.hidden = true;
  });

  attachment.addEventListener("change", () => {
    attachedFile = attachment.files[0] || null;
    document.querySelector('.draft-composer .attachment-button')?.classList.toggle("has-file", Boolean(attachedFile));
    attachmentStatus.replaceChildren();
    if (!attachedFile) return;
    const name = document.createElement("span");
    name.textContent = `${attachedFile.name} will be used for this draft only.`;
    const remove = document.createElement("button");
    remove.type = "button";
    remove.className = "draft-remove-attachment";
    remove.textContent = "Remove";
    remove.addEventListener("click", () => {
      attachment.value = "";
      attachedFile = null;
      document.querySelector('.draft-composer .attachment-button')?.classList.remove("has-file");
      attachmentStatus.replaceChildren();
    });
    attachmentStatus.append(name, remove);
  });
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
      const body = new FormData(document.querySelector("#template-upload-form"));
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
    const answer = prompt.value.trim();
    if (!answer && !pendingPrompt) {
      status(state, "Describe what you want to create or change.", true);
      prompt.focus();
      return;
    }
    const fields = {
      ...pendingValues,
      ...Object.fromEntries(
        [...document.querySelectorAll("#template-fields input, #document-question-list input")]
          .filter((input) => input.value.trim())
          .map((input) => [input.name, input.value.trim()]),
      ),
    };
    if (pendingPrompt && !answer && pendingQuestions.some((item) => !item.field || !fields[item.field])) {
      status(state, "Answer the requested details before continuing.", true);
      prompt.focus();
      return;
    }
    const requestPrompt = pendingPrompt
      ? `${pendingPrompt}${answer ? `\n\nAdditional details from the user:\n${answer}` : ""}`
      : answer;
    if (requestPrompt.length > 5000) {
      status(state, "The request is too long. Shorten your answer and try again.", true);
      prompt.focus();
      return;
    }
    document.querySelector(".draft-composer")?.classList.remove("chat-composer-centered");
    setBusy(generate, true, "Create draft");
    status(state, "Finding authorized context…");
    const resultPanel = document.querySelector("#document-result");
    const preview = document.querySelector("#document-preview");
    const sourcesPanel = document.querySelector("#document-sources");
    const sourceList = document.querySelector("#document-source-list");
    const download = document.querySelector("#document-download");
    const feedback = document.querySelector("#document-feedback");
    resultPanel.hidden = false;
    questionsPanel.hidden = true;
    download.hidden = true;
    feedback.hidden = true;
    preview.textContent = "";
    sourcesPanel.hidden = true;
    sourceList.replaceChildren();
    resultPanel.scrollIntoView({ behavior: "smooth", block: "end" });
    try {
      const body = new FormData();
      body.set("prompt", requestPrompt);
      if (select.value) body.set("template_id", select.value);
      body.set("fields_json", JSON.stringify(fields));
      if (attachedFile) body.set("file", attachedFile);
      const response = await fetch("/v1/documents/draft/stream", { method: "POST", body });
      let completed = false;
      await readNdjson(response, (eventData) => {
        if (eventData.type === "status") status(state, eventData.text);
        else if (eventData.type === "token") preview.textContent += eventData.text;
        else if (eventData.type === "questions") {
          completed = true;
          pendingPrompt = requestPrompt;
          pendingQuestions = eventData.questions || [];
          pendingValues = eventData.field_values || {};
          for (const [name, value] of Object.entries(eventData.field_values || {})) {
            const input = [...document.querySelectorAll("#template-fields input")].find((item) => item.name === name);
            if (input && !input.value.trim()) input.value = value;
          }
          questionList.replaceChildren(...pendingQuestions.map((item, index) => {
            const question = document.createElement("li");
            const hasTemplateInput = [...document.querySelectorAll("#template-fields input")]
              .some((input) => input.name === item.field);
            const needsInput = item.field && !hasTemplateInput;
            const text = document.createElement(needsInput ? "label" : "span");
            text.textContent = item.question;
            question.append(text);
            if (needsInput) {
              const input = document.createElement("input");
              input.type = "text";
              input.name = item.field;
              input.id = `missing-field-${index}`;
              text.htmlFor = input.id;
              question.append(input);
            }
            return question;
          }));
          questionsPanel.hidden = false;
          resultPanel.hidden = true;
          prompt.value = "";
          prompt.placeholder = "Your answers…";
          status(state, "Answer the missing details to continue.");
          questionsPanel.scrollIntoView({ behavior: "smooth", block: "end" });
        }
        else if (eventData.type === "done") {
          completed = true;
          pendingPrompt = "";
          pendingQuestions = [];
          pendingValues = {};
          questionList.replaceChildren();
          questionsPanel.hidden = true;
          prompt.value = "";
          prompt.placeholder = "Describe it here...";
          const result = eventData.draft;
          preview.textContent = result.body;
          download.href = result.download_url || `/v1/documents/${encodeURIComponent(result.id)}/download`;
          download.hidden = false;
          feedback.href = `/ui/feedback-review.html?draft_id=${encodeURIComponent(result.id)}`;
          feedback.hidden = false;
          sourceList.replaceChildren(...(result.citations || []).map((citation) => {
            const item = document.createElement("li");
            const title = document.createElement("strong");
            title.textContent = citation.source_document;
            const detail = document.createTextNode(` — ${citation.section}${citation.page ? `, page ${citation.page}` : ""}`);
            item.append(title, detail);
            return item;
          }));
          sourcesPanel.hidden = !(result.citations || []).length;
          attachment.value = "";
          attachedFile = null;
          document.querySelector('.draft-composer .attachment-button')?.classList.remove("has-file");
          attachmentStatus.replaceChildren();
          status(state, "Draft ready for review.");
        } else if (eventData.type === "error") {
          window.showApiToast(eventData.detail || "Document drafting failed.");
          throw new Error(eventData.detail);
        }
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
  submitPromptOnEnter(form.querySelector("#response-query"), button, () => form.requestSubmit(button));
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
          window.showApiToast(eventData.detail || "Response drafting failed.");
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
  } catch (error) { list.textContent = `${error.message}. Check your account permissions and retry.`; }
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
})();
