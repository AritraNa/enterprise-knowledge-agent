(() => {
const page = document.body.dataset.page;
const collection = document.body.dataset.collection;
const operation = document.body.dataset.operation;
const isComplianceChat = document.body.dataset.agent === "compliance";
const chatCollection = isComplianceChat ? "compliance" : collection;
const hasChatSession = operation === "ask";
const chatSessionStorageKey = hasChatSession ? `knowledge-agent:${chatCollection}:session` : null;
let chatSessionId = chatSessionStorageKey ? sessionStorage.getItem(chatSessionStorageKey) : null;
let complianceDocumentName = null;

if (chatSessionStorageKey && !chatSessionId) {
  chatSessionId = typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  sessionStorage.setItem(chatSessionStorageKey, chatSessionId);
}

function setupPageTransitions() {
  if (window.__knowledgeAgentTransitionsBound) return;
  window.__knowledgeAgentTransitionsBound = true;
  let navigationPending = false;
  document.addEventListener("click", (event) => {
    if (
      event.defaultPrevented
      || event.button !== 0
      || event.metaKey
      || event.ctrlKey
      || event.shiftKey
      || event.altKey
    ) return;
    const link = event.target instanceof Element
      ? event.target.closest("a[href]")
      : null;
    if (!link || link.closest(".nav, .brand") || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
    const destination = new URL(link.href, window.location.href);
    if (
      destination.origin !== window.location.origin
      || (destination.pathname === window.location.pathname
        && destination.search === window.location.search)
    ) return;
    event.preventDefault();
    if (navigationPending) return;
    navigationPending = true;
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const pageContent = document.querySelector("main.page");
    if (!reduceMotion) pageContent?.classList.add("page-transition-leaving");
    window.setTimeout(() => window.location.assign(destination.href), reduceMotion ? 0 : 120);
  });
}

setupPageTransitions();

function setupSidebar() {
  const nav = document.querySelector(".nav");
  if (!nav) return;
  const ingestMenu = nav.querySelector(".nav-group");
  if (!ingestMenu || ingestMenu.dataset.behaviorsBound === "true") return;
  ingestMenu.dataset.behaviorsBound = "true";
  ingestMenu.addEventListener("pointerenter", () => { ingestMenu.open = true; });
  ingestMenu.addEventListener("pointerleave", () => { ingestMenu.open = false; });
  ingestMenu.addEventListener("focusin", () => { ingestMenu.open = true; });
  ingestMenu.addEventListener("focusout", (event) => {
    if (!ingestMenu.contains(event.relatedTarget)) ingestMenu.open = false;
  });
}

setupSidebar();

class CitationTooltip {
  constructor() {
    this.anchor = null;
    this.hideTimer = null;
    this.text = null;
    this.headingText = null;
    this.expanded = false;
    this.element = document.createElement("div");
    this.element.className = "citation-tooltip";
    this.element.id = "citation-tooltip";
    this.element.setAttribute("role", "tooltip");
    this.element.setAttribute("aria-label", "Citation preview");
    this.element.hidden = true;
    this.toggle = document.createElement("button");
    this.toggle.type = "button";
    this.toggle.className = "citation-tooltip-toggle";
    for (const [name, pathData] of [
      ["expand", "M9 4H4v5 M4 4l6 6 M15 20h5v-5 M20 20l-6-6"],
      ["compact", "M4 10h6V4 M10 10L4 4 M20 14h-6v6 M14 14l6 6"],
    ]) {
      const icon = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      icon.classList.add(`citation-tooltip-icon-${name}`);
      icon.setAttribute("viewBox", "0 0 24 24");
      icon.setAttribute("aria-hidden", "true");
      const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
      path.setAttribute("d", pathData);
      icon.append(path);
      this.toggle.append(icon);
    }
    this.updateToggle();
    this.toggle.hidden = true;
    this.heading = document.createElement("strong");
    this.heading.className = "citation-tooltip-heading";
    this.header = document.createElement("div");
    this.header.className = "citation-tooltip-header";
    this.header.append(this.heading, this.toggle);
    this.content = document.createElement("div");
    this.content.className = "citation-tooltip-content";
    this.element.append(this.header, this.content);
    document.body.append(this.element);
    this.toggle.addEventListener("click", () => {
      this.expanded = !this.expanded;
      this.element.classList.toggle("is-expanded", this.expanded);
      this.element.setAttribute("role", this.expanded ? "dialog" : "tooltip");
      this.updateToggle();
      this.cancelHide();
      this.updateLayout();
    });
    this.element.addEventListener("pointerenter", () => this.cancelHide());
    this.element.addEventListener("pointerleave", () => this.scheduleHide());
    this.element.addEventListener("focusin", () => this.cancelHide());
    this.element.addEventListener("focusout", (event) => {
      if (!this.element.contains(event.relatedTarget) && !this.element.matches(":hover")) {
        this.scheduleHide();
      }
    });
    document.addEventListener("pointerover", (event) => {
      const citation = this.getCitation(event.target);
      if (citation) this.show(citation);
    });
    document.addEventListener("pointerout", (event) => {
      const citation = this.getCitation(event.target);
      if (citation && !citation.contains(event.relatedTarget)
        && !this.element.contains(event.relatedTarget)) this.scheduleHide();
    });
    document.addEventListener("focusin", (event) => {
      const citation = this.getCitation(event.target);
      if (citation) this.show(citation);
    });
    document.addEventListener("focusout", (event) => {
      const citation = this.getCitation(event.target);
      if (citation && !citation.contains(event.relatedTarget)
        && !this.element.contains(event.relatedTarget)
        && !this.element.matches(":hover")) this.scheduleHide();
    });
    document.addEventListener("pointerdown", (event) => {
      if (this.expanded && !this.element.contains(event.target)
        && !this.anchor?.contains(event.target)) this.hide();
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && !this.element.hidden) this.hide();
    });
    window.addEventListener("resize", () => this.updateLayout());
    window.addEventListener("scroll", (event) => {
      if (event.target !== this.element) this.reposition();
    }, true);
  }

  getCitation(target) {
    return target instanceof Element
      ? target.closest(".inline-citation[data-citation-text], .source-pill-number[data-citation-text]")
      : null;
  }

  updateToggle() {
    this.toggle.setAttribute("aria-label", this.expanded ? "Compact citation" : "Expand citation");
    this.toggle.setAttribute("aria-expanded", String(this.expanded));
  }

  updateLayout() {
    if (!this.anchor) return;
    this.toggle.hidden = !this.expanded;
    this.reposition();
    if (this.expanded) return;
    const verticalOverflow = this.content.scrollHeight > this.content.clientHeight + 1;
    const tableOverflow = [...this.content.querySelectorAll(".answer-table-scroll")]
      .some((table) => table.scrollWidth > table.clientWidth + 1);
    this.toggle.hidden = !(verticalOverflow || tableOverflow);
    if (!this.toggle.hidden) this.reposition();
  }

  cancelHide() {
    window.clearTimeout(this.hideTimer);
    this.hideTimer = null;
  }

  scheduleHide() {
    if (this.expanded) return;
    this.cancelHide();
    this.hideTimer = window.setTimeout(() => this.hide(), 250);
  }

  hide() {
    this.cancelHide();
    this.element.hidden = true;
    this.anchor?.removeAttribute("aria-describedby");
    this.anchor = null;
    this.expanded = false;
    this.element.classList.remove("is-expanded");
    this.element.setAttribute("role", "tooltip");
    this.updateToggle();
    this.toggle.hidden = true;
  }

  show(citation) {
    const text = citation.dataset.citationText?.trim();
    if (!text) return;
    const lines = text.split("\n");
    const firstLine = lines[0].trim();
    const section = citation.dataset.citationHeading?.trim();
    const tableTitle = lines[1]?.includes("|") && firstLine.length <= 140
      ? firstLine : null;
    const heading = tableTitle || section || `Citation ${citation.textContent.trim()}`;
    const body = tableTitle
      ? lines.slice(1).join("\n").trim()
      : text.startsWith(heading) ? text.slice(heading.length).trim() : text;
    this.cancelHide();
    this.anchor?.removeAttribute("aria-describedby");
    this.anchor = citation;
    if (this.text !== body || this.headingText !== heading) {
      this.text = body;
      this.headingText = heading;
      this.heading.textContent = heading;
      renderAnswerContent(this.content, body);
      this.content.scrollTop = 0;
    }
    this.element.hidden = false;
    citation.setAttribute("aria-describedby", this.element.id);
    this.updateLayout();
  }

  reposition() {
    if (!this.anchor) return;
    const rect = this.anchor.getBoundingClientRect();
    const hasTable = this.content.querySelector("table");
    this.element.style.width = `${Math.min(this.expanded ? 960 : hasTable ? 760 : 420, window.innerWidth - 32)}px`;
    const tooltipRect = this.element.getBoundingClientRect();
    const left = Math.max(16, Math.min(
      window.innerWidth - tooltipRect.width - 16,
      rect.left + (rect.width - tooltipRect.width) / 2,
    ));
    const top = rect.top - tooltipRect.height - 10 >= 16
      ? rect.top - tooltipRect.height - 10
      : Math.min(window.innerHeight - tooltipRect.height - 16, rect.bottom + 10);
    this.element.style.left = `${left}px`;
    this.element.style.top = `${Math.max(16, top)}px`;
  }
}

new CitationTooltip();

function setupSourcePicker() {
  const dialog = document.querySelector("#source-picker");
  const trigger = document.querySelector("#source-picker-trigger");
  if (!dialog || !trigger) return;
  trigger.addEventListener("click", () => dialog.showModal());
  dialog.querySelector("[data-close-source-picker]").addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (event) => {
    if (event.target === dialog) dialog.close();
  });
}

setupSourcePicker();

function appendChatMessage(content, sender = "assistant", type = "evidence", autoScroll = true) {
  const thread = document.querySelector(".chat-thread");
  if (!thread) return;
  const message = document.createElement("article");
  message.className = `chat-message chat-message-${sender}${type === "error" ? " chat-message-error" : ""}`;
  if (typeof content === "string") {
    message.textContent = content;
  } else {
    message.append(content);
  }
  thread.append(message);
  if (sender === "assistant" && autoScroll) {
    requestAnimationFrame(() => {
      message.scrollIntoView({ behavior: "smooth", block: "end" });
    });
  }
  return message;
}

function keepChatMessageInView(message) {
  if (!message) return;
  const composer = document.querySelector(".chat-composer");
  const visibleBottom = window.innerHeight - (composer?.getBoundingClientRect().height || 0);
  if (message.getBoundingClientRect().bottom > visibleBottom - 12) {
    message.scrollIntoView({ behavior: "auto", block: "end" });
  }
}

function renderComplianceRequest(documentName, instructions) {
  const request = document.createElement("div");
  request.className = "compliance-request";
  if (documentName) {
    const fileBadge = document.createElement("span");
    fileBadge.className = "compliance-file-badge";
    fileBadge.textContent = documentName;
    request.append(fileBadge);
  }
  if (instructions) {
    const focus = document.createElement("p");
    focus.textContent = instructions;
    request.append(focus);
  }
  return request;
}

function refreshComplianceAttachment() {
  if (!isComplianceChat) return;
  const form = document.querySelector("#operation-form");
  const file = form?.querySelector("input[type=file]")?.files[0];
  const status = form?.querySelector(".file-status");
  const attachmentButton = form?.querySelector(".attachment-button");
  const query = form?.querySelector("textarea");
  const name = file?.name || complianceDocumentName;
  if (status) status.textContent = file
    ? `${file.name} · ${(file.size / 1024 / 1024).toFixed(1)} MB ready to review`
    : name ? `${name} · available in this chat` : "No document attached.";
  attachmentButton?.classList.toggle("has-file", Boolean(name));
  attachmentButton?.setAttribute(
    "aria-label",
    name ? `Attached ${name}. Choose another document` : "Attach a document for compliance review",
  );
  if (query) query.placeholder = name
    ? "Ask a follow-up about this document…"
    : "Attach a document, then add a review focus (optional)…";
  if (name) form?.classList.remove("chat-composer-centered");
}

async function restoreChatSession() {
  if (!chatSessionId || !hasChatSession) return;
  const restoringSessionId = chatSessionId;
  try {
    const response = await fetch(
      `/v1/chat/sessions/${chatCollection}/${encodeURIComponent(restoringSessionId)}`,
    );
    if (!response.ok) return;
    const session = await response.json();
    if (chatSessionId !== restoringSessionId) return;
    if (isComplianceChat) {
      complianceDocumentName = session.document_name || null;
      refreshComplianceAttachment();
    }
    if (!session.turns?.length) return;
    document.querySelector("#operation-form")?.classList.remove("chat-composer-centered");
    session.turns.forEach((turn) => {
      appendChatMessage(
        isComplianceChat
          ? renderComplianceRequest(turn.document_name, turn.user)
          : turn.user,
        "user", "evidence", false,
      );
      appendChatMessage(
        isComplianceChat
          ? renderComplianceReview({
            assessment: turn.assistant, citations: turn.citations || [],
          })
          : renderAnswer({
            answer: turn.assistant,
            citations: turn.citations || [],
            chart: turn.chart || null,
          }),
        "assistant",
        "evidence",
        false,
      );
    });
  } catch {
    // A session can start normally even when restoration is unavailable.
  }
}

async function startNewChat() {
  if (!chatSessionStorageKey || !chatSessionId) return;
  const previousSessionId = chatSessionId;
  chatSessionId = typeof crypto.randomUUID === "function"
    ? crypto.randomUUID()
    : `${Date.now()}-${Math.random().toString(16).slice(2)}`;
  sessionStorage.setItem(chatSessionStorageKey, chatSessionId);
  fetch(
    `/v1/chat/sessions/${chatCollection}/${encodeURIComponent(previousSessionId)}`,
    { method: "DELETE" },
  ).catch(() => {});
  if (isComplianceChat) {
    complianceDocumentName = null;
    const input = document.querySelector("#operation-form input[type=file]");
    if (input) input.value = "";
    refreshComplianceAttachment();
  }
  const thread = document.querySelector(".chat-thread");
  thread?.querySelectorAll(".chat-message, .activity").forEach((element) => element.remove());
  const result = thread?.querySelector("#result");
  if (result) {
    result.className = "result";
    result.replaceChildren();
  }
  document.querySelector("#operation-form")?.classList.add("chat-composer-centered");
  document.querySelector("#query")?.focus();
}

function animateDisclosure(details) {
  const summary = details.querySelector("summary");
  if (!summary) return;
  summary.addEventListener("click", (event) => {
    event.preventDefault();
    if (details.dataset.animating === "true") return;
    const startWidth = details.getBoundingClientRect().width;
    const opening = !details.open;
    if (opening) details.open = true;
    let endWidth = details.getBoundingClientRect().width;
    if (!opening) {
      details.open = false;
      endWidth = details.getBoundingClientRect().width;
      details.open = true;
    }
    details.dataset.animating = "true";
    details.style.flexBasis = `${startWidth}px`;
    details.style.overflow = "hidden";
    const animation = details.animate(
      { flexBasis: [`${startWidth}px`, `${endWidth}px`] },
      { duration: 220, easing: "cubic-bezier(.2, .8, .2, 1)" },
    );
    animation.onfinish = () => {
      if (!opening) details.open = false;
      details.style.flexBasis = "";
      details.style.overflow = "";
      delete details.dataset.animating;
    };
  });
}

function setupChatRoom() {
  if (operation !== "ask") return;
  const main = document.querySelector("main.page");
  const panel = main?.querySelector(".panel");
  const form = panel?.querySelector("#operation-form");
  const result = panel?.querySelector("#result");
  if (!main || !panel || !form || !result) return;
  if (main.classList.contains("chat-page") && panel.classList.contains("chat-shell") && form.querySelector(".chat-input-row")) {
    main.querySelector(".new-chat-button")?.addEventListener("click", startNewChat);
    const chatHeader = main.querySelector(".chat-room-header");
    const updateChatHeader = () => chatHeader?.classList.toggle("is-scrolled", window.scrollY > 8);
    window.__knowledgeAgentChatHeaderAbort?.abort();
    const controller = new AbortController();
    window.__knowledgeAgentChatHeaderAbort = controller;
    window.addEventListener("scroll", updateChatHeader, { passive: true, signal: controller.signal });
    updateChatHeader();
    return;
  }
  form.querySelector(".inline")?.remove();
  const query = form.querySelector("textarea");
  const sendButton = form.querySelector("button");
  const isCompliance = document.body.dataset.agent === "compliance";
  query.placeholder = isCompliance
    ? "Attach a document, then add a review focus (optional)…"
    : collection === "employees"
      ? "Ask a question about the employee directory. I’ll answer using the indexed evidence and include citations."
      : "Ask a question about company policies. I’ll answer using the indexed evidence and include citations.";
  sendButton.setAttribute("aria-label", "Send question");
  sendButton.innerHTML = `<svg class="send-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m21 3-7.4 18-3.7-7.3L3 10.1 21 3Z"/><path d="m9.9 13.7 4.4-4.4"/></svg>`;
  const inputRow = document.createElement("div");
  inputRow.className = "chat-input-row";
  inputRow.append(query, sendButton);
  form.prepend(inputRow);
  const thread = document.createElement("div");
  thread.className = "chat-thread";
  thread.setAttribute("aria-live", "polite");
  thread.append(result);
  main.classList.add("chat-page");
  const chatHeader = document.createElement("div");
  chatHeader.className = "chat-room-header";
  const headerCopy = document.createElement("div");
  headerCopy.className = "chat-header-copy";
  const headerCopyContent = document.createElement("div");
  headerCopyContent.className = "chat-header-copy-content";
  [main.querySelector(".breadcrumbs"), main.querySelector("h1"), main.querySelector(".lead")]
    .filter(Boolean)
    .forEach((element) => headerCopyContent.append(element));
  headerCopy.append(headerCopyContent);
  chatHeader.append(headerCopy);
  if (hasChatSession) {
    const sessionActions = document.createElement("div");
    sessionActions.className = "chat-session-actions";
    const status = document.createElement("span");
    status.textContent = "Session memory active";
    const newChatButton = document.createElement("button");
    newChatButton.type = "button";
    newChatButton.className = "new-chat-button";
    newChatButton.textContent = "New chat";
    newChatButton.addEventListener("click", startNewChat);
    sessionActions.append(status, newChatButton);
    chatHeader.append(sessionActions);
  }
  main.insertBefore(chatHeader, panel);
  const updateChatHeader = () => {
    chatHeader.classList.toggle("is-scrolled", window.scrollY > 8);
  };
  window.__knowledgeAgentChatHeaderAbort?.abort();
  const controller = new AbortController();
  window.__knowledgeAgentChatHeaderAbort = controller;
  window.addEventListener("scroll", updateChatHeader, { passive: true, signal: controller.signal });
  updateChatHeader();
  panel.classList.add("chat-shell");
  form.classList.add("chat-composer", "chat-composer-centered");
  if (isCompliance) {
    const fileInput = form.querySelector("input[type=file]");
    const fileLabel = form.querySelector('label[for="document"]');
    const fileNote = form.querySelector(".form-note");
    if (fileInput && fileLabel) {
      fileInput.required = false;
      fileLabel.className = "attachment-button";
      fileLabel.setAttribute("aria-label", "Attach a document for compliance review");
      fileLabel.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>`;
      fileInput.className = "attachment-input";
      fileNote?.remove();
      inputRow.prepend(fileLabel, fileInput);
    }
  }
  panel.replaceChildren(thread, form);
}

setupChatRoom();
restoreChatSession();

function setupIngestionPage() {
  if (operation !== "upload") return;
  const main = document.querySelector("main.page");
  const panel = main?.querySelector(".panel");
  const form = panel?.querySelector("#operation-form");
  const fileInput = form?.querySelector("input[type=file]");
  const fileLabel = form?.querySelector('label[for="file"]');
  const submitButton = form?.querySelector("button");
  if (!main || !panel || !form || !fileInput || !fileLabel || !submitButton) return;
  main.classList.add("ingest-page");
  panel.classList.add("ingest-shell");
  form.classList.add("ingest-composer");
  const inputRow = document.createElement("div");
  inputRow.className = "ingest-input-row";
  inputRow.append(fileLabel, fileInput, submitButton);
  form.prepend(inputRow);
}

setupIngestionPage();

function showResult(content, type = "success") {
  if (operation === "ask" && document.querySelector(".chat-thread")) {
    appendChatMessage(content, "assistant", type);
    return;
  }
  const result = document.querySelector("#result");
  result.className = `result ${type}`;
  result.innerHTML = "";
  if (typeof content === "string") {
    result.textContent = content;
  } else {
    result.append(content);
  }
  requestAnimationFrame(() => result.classList.add("show"));
}

function setLoading(button, loading, activity) {
  button.disabled = loading;
  const newChatButton = document.querySelector(".new-chat-button");
  if (newChatButton) newChatButton.disabled = loading;
  if (button.classList.contains("composer-send-button")) {
    button.dataset.label ||= button.getAttribute("aria-label") || "Send question";
    button.setAttribute("aria-label", loading ? "Generating answer" : button.dataset.label);
    button.classList.toggle("is-busy", loading);
  } else {
    button.dataset.label ||= button.innerHTML;
    button.innerHTML = loading ? "Working…" : button.dataset.label;
  }
  const chatThread = operation === "ask" && document.querySelector(".chat-thread");
  if (chatThread) {
    activity.hidden = !loading;
    if (loading) {
      activity.className = "activity chat-typing";
      activity.textContent = "Finding supporting evidence…";
      chatThread.append(activity);
      requestAnimationFrame(() => { chatThread.scrollTop = chatThread.scrollHeight; });
    } else {
      activity.remove();
    }
    return;
  }
  activity.hidden = !loading;
  if (loading) {
    const action = operation === "upload" ? "Indexing your file" : operation === "ask" ? "Retrieving evidence and preparing an answer" : "Searching the knowledge base";
    activity.textContent = `${action}…`;
  }
}

function apiError(data) {
  if (typeof data?.detail === "string") return data.detail;
  if (Array.isArray(data?.detail)) return data.detail.map((item) => item.msg).join(", ");
  return "The request could not be completed.";
}

function renderSearch(data) {
  const wrapper = document.createElement("div");
  if (!data.results.length) {
    wrapper.textContent = "No matching records were found. Upload and ingest data first.";
    return wrapper;
  }
  data.results.forEach((item) => {
    const element = document.createElement("article");
    element.className = "result-item";
    const title = document.createElement("strong");
    title.textContent = item.section;
    const meta = document.createElement("div");
    meta.className = "meta";
    meta.textContent = `${item.source_document}${item.page ? ` · page ${item.page}` : ""} · similarity ${item.score.toFixed(3)}`;
    const content = document.createElement("div");
    content.className = "content";
    const fullContent = item.content.trim();
    const excerpt = fullContent.length > 520 ? `${fullContent.slice(0, 520).trimEnd()}…` : fullContent;
    content.textContent = excerpt;
    element.append(title, meta, content);
    if (fullContent.length > 520) {
      const toggle = document.createElement("button");
      toggle.className = "text-button";
      toggle.type = "button";
      toggle.textContent = "Show full evidence";
      toggle.addEventListener("click", () => {
        const expanded = toggle.dataset.expanded === "true";
        content.textContent = expanded ? excerpt : fullContent;
        toggle.dataset.expanded = String(!expanded);
        toggle.textContent = expanded ? "Show full evidence" : "Show less";
      });
      element.append(toggle);
    }
    wrapper.append(element);
  });
  return wrapper;
}

function displaySource(citation) {
  const employee = citation.section?.match(
    /^Employee record:\s*(.+?)(?:\s+\(([^)]+)\))?$/i,
  );
  if (employee) return employee[2] ? `${employee[1]} · ${employee[2]}` : employee[1];
  const documentName = (citation.source_document || "Source")
    .replace(/\.[^.]+$/, "")
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
  const section = citation.section?.replace(/^Page\s+\d+$/i, "").trim();
  return section ? `${documentName} · ${section}` : documentName;
}

function renderInlineCitations(container, text, citations = [], streaming = false) {
  const sources = new Map(citations.map((citation) => [citation.citation_id, citation]));
  const content = document.createDocumentFragment();
  let lastIndex = 0;
  let bold = null;
  const markerPattern = /\*\*|\[(\d+)\]|\[\s*pages?\s+((?:\d+\s*,\s*)*(?:pages?\s*)?\d+(?:\s+and\s+(?:pages?\s*)?\d+)?)\s*\]/gi;
  for (const match of text.matchAll(markerPattern)) {
    const parent = bold || content;
    parent.append(document.createTextNode(text.slice(lastIndex, match.index)));
    if (match[0] === "**") {
      if (bold) {
        bold = null;
      } else if (streaming || text.indexOf("**", match.index + 2) !== -1) {
        bold = document.createElement("strong");
        content.append(bold);
      } else {
        parent.append(document.createTextNode("**"));
      }
    } else if (match[1]) {
      const source = sources.get(Number(match[1]));
      const badge = document.createElement("sup");
      badge.className = "inline-citation";
      badge.textContent = match[1];
      badge.setAttribute("aria-label", `Citation ${match[1]}`);
      if (source) {
        const citationText = source.content?.trim();
        badge.title = citationText ? "" : displaySource(source);
        if (citationText) {
          badge.dataset.citationText = citationText;
          badge.dataset.citationHeading = source.section || displaySource(source);
          badge.setAttribute("aria-label", `Citation ${match[1]}: ${citationText}`);
          badge.tabIndex = 0;
        }
      }
      parent.append(badge);
    } else {
      const pages = match[2].match(/\d+/g) || [];
      pages.forEach((page) => {
        const badge = document.createElement("span");
        badge.className = "inline-citation inline-page-reference";
        badge.textContent = `Page ${page}`;
        badge.setAttribute("aria-label", `Page ${page}`);
        parent.append(badge);
      });
    }
    lastIndex = match.index + match[0].length;
  }
  (bold || content).append(document.createTextNode(text.slice(lastIndex)));
  container.replaceChildren(content);
}

class PipeTable {
  static cells(line, columns = null) {
    const values = line.trim().split("|").map((cell) => cell.trim());
    const hasOuterPipes = values[0] === "" && values.at(-1) === "";
    if (hasOuterPipes && (columns !== null
      ? values.length === columns + 2
      : values.slice(1, -1).every(Boolean))) {
      return values.slice(1, -1);
    }
    return values;
  }

  static parse(lines, start) {
    const separator = /^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|?\s*$/;
    const headers = this.cells(lines[start]);
    if (headers.length < 3) return null;
    const markdown = separator.test(lines[start + 1] || "");
    const firstRow = lines[start + 1] || "";
    const plain = firstRow.includes("|") && (
      this.cells(firstRow, headers.length).length >= headers.length
      || /^\s*\d+\s*\|/.test(firstRow)
    );
    if (!markdown && !plain) return null;
    const rows = [];
    let index = start + (markdown ? 2 : 1);
    while (index < lines.length && lines[index].trim()) {
      if (markdown && !lines[index].includes("|")) break;
      if (plain && !lines[index].includes("|")) break;
      let row = lines[index++];
      if (plain) {
        while (this.cells(row, headers.length).length < headers.length
          && index < lines.length && lines[index].trim()
          && !/^\s*\d+\s*\|/.test(lines[index])) {
          row += ` ${lines[index++].trim()}`;
        }
      }
      rows.push(this.cells(row, headers.length));
    }
    return rows.length ? { headers, rows, nextIndex: index } : null;
  }

  static render(parsed, citations, streaming) {
    const table = document.createElement("table");
    table.className = "answer-table";
    const thead = document.createElement("thead");
    const headerRow = document.createElement("tr");
    parsed.headers.forEach((value) => {
      const cell = document.createElement("th");
      cell.scope = "col";
      renderInlineCitations(cell, value, citations, streaming);
      headerRow.append(cell);
    });
    thead.append(headerRow);
    table.append(thead);
    const tbody = document.createElement("tbody");
    parsed.rows.forEach((values) => {
      const row = document.createElement("tr");
      parsed.headers.forEach((_, column) => {
        const cell = document.createElement("td");
        renderInlineCitations(cell, values[column] || "", citations, streaming);
        row.append(cell);
      });
      tbody.append(row);
    });
    table.append(tbody);
    const scrollRegion = document.createElement("div");
    scrollRegion.className = "answer-table-scroll";
    scrollRegion.setAttribute("role", "region");
    scrollRegion.setAttribute("aria-label", "Answer table");
    scrollRegion.tabIndex = 0;
    scrollRegion.append(table);
    return scrollRegion;
  }
}

function renderAnswerContent(container, text, citations = [], streaming = false) {
  const lines = text.split("\n");
  const content = document.createDocumentFragment();
  let paragraph = [];
  let list = null;
  const flushParagraph = () => {
    if (!paragraph.length) return;
    const block = document.createElement("p");
    block.className = "answer-paragraph";
    renderInlineCitations(block, paragraph.join("\n"), citations, streaming);
    content.append(block);
    paragraph = [];
  };

  for (let index = 0; index < lines.length;) {
    const line = lines[index];
    if (!line.trim()) {
      flushParagraph();
      list = null;
      index += 1;
      continue;
    }
    const parsedTable = lines[index].includes("|") ? PipeTable.parse(lines, index) : null;
    if (parsedTable) {
      flushParagraph();
      list = null;
      content.append(PipeTable.render(parsedTable, citations, streaming));
      index = parsedTable.nextIndex;
      continue;
    }
    const markdownHeading = line.match(/^\s{0,3}(#{1,3})\s+(.*)$/);
    const reviewHeading = line.match(/^(Overall assessment|Matches|Gaps or conflicts|Recommended follow-up)(?::\s*(.*))?$/i);
    if (markdownHeading || reviewHeading) {
      flushParagraph();
      list = null;
      const heading = document.createElement("h3");
      heading.className = "answer-heading";
      renderInlineCitations(
        heading,
        markdownHeading ? markdownHeading[2] : reviewHeading[1],
        citations,
        streaming,
      );
      content.append(heading);
      if (reviewHeading?.[2]) paragraph.push(reviewHeading[2]);
      index += 1;
      continue;
    }
    const bullet = line.match(/^\s*[-*]\s+(.*)$/);
    const numbered = line.match(/^\s*(\d+)[.)]\s+(.*)$/);
    if (bullet || numbered) {
      flushParagraph();
      const tag = numbered ? "ol" : "ul";
      if (!list || list.tagName.toLowerCase() !== tag) {
        list = document.createElement(tag);
        list.className = "answer-list";
        if (numbered && Number(numbered[1]) !== 1) list.start = Number(numbered[1]);
        content.append(list);
      }
      const item = document.createElement("li");
      renderInlineCitations(item, bullet ? bullet[1] : numbered[2], citations, streaming);
      list.append(item);
      index += 1;
      continue;
    }
    list = null;
    paragraph.push(line);
    index += 1;
  }
  flushParagraph();
  container.replaceChildren(content);
}

function renderSourcePills(citations, headingText = "Sources") {
  const sourceSection = document.createElement("section");
  sourceSection.className = "source-citations";
  const heading = document.createElement("strong");
  heading.className = "source-citations-heading";
  heading.textContent = headingText;
  const pills = document.createElement("div");
  pills.className = "source-pills";
  const labels = citations.map(displaySource);
  labels.forEach((label, index) => {
    const pill = document.createElement("span");
    pill.className = "source-pill";
    const number = document.createElement("span");
    number.className = "source-pill-number";
    number.textContent = citations[index].citation_id;
    const citationText = citations[index].content?.trim();
    if (citationText) {
      number.title = "";
      number.dataset.citationText = citationText;
      number.dataset.citationHeading = citations[index].section || label;
      number.tabIndex = 0;
      number.setAttribute(
        "aria-label",
        `Citation ${citations[index].citation_id}: ${citationText}`,
      );
    }
    pill.append(number, document.createTextNode(label));
    pill.hidden = index >= 5;
    pills.append(pill);
  });
  sourceSection.append(heading, pills);
  if (labels.length > 5) {
    const toggle = document.createElement("button");
    toggle.type = "button";
    toggle.className = "text-button source-pills-toggle";
    toggle.textContent = `Show ${labels.length - 5} more`;
    toggle.setAttribute("aria-expanded", "false");
    toggle.addEventListener("click", () => {
      const expanded = toggle.getAttribute("aria-expanded") === "true";
      pills.querySelectorAll(".source-pill").forEach((pill, index) => {
        pill.hidden = expanded && index >= 5;
      });
      toggle.setAttribute("aria-expanded", String(!expanded));
      toggle.textContent = expanded ? `Show ${labels.length - 5} more` : "Show less";
    });
    sourceSection.append(toggle);
  }
  return sourceSection;
}

function renderAnswer(data) {
  const wrapper = document.createElement("div");
  const hasBarChart = data.chart?.type === "bar" && data.chart.points?.length;
  const detailsMarker = "Additional oil details:";
  const detailsIndex = hasBarChart ? data.answer.indexOf(detailsMarker) : -1;
  const primaryAnswer = detailsIndex >= 0
    ? data.answer.slice(0, detailsIndex).trimEnd()
    : data.answer;
  const additionalDetails = detailsIndex >= 0
    ? data.answer.slice(detailsIndex).trim()
    : "";
  const answer = document.createElement("div");
  answer.className = "answer";
  renderAnswerContent(answer, primaryAnswer, data.citations);
  wrapper.append(answer);
  if (hasBarChart) {
    const chart = document.createElement("section");
    chart.className = "answer-chart";
    chart.setAttribute("aria-label", data.chart.title);
    const heading = document.createElement("h3");
    heading.textContent = data.chart.title;
    const plot = document.createElement("div");
    plot.className = "bar-chart";
    const decimals = data.chart.points.some((point) => !Number.isInteger(point.value)) ? 1 : 0;
    renderBarChart(
      plot,
      data.chart.points,
      { valueSuffix: data.chart.unit ? ` ${data.chart.unit}` : "", decimals },
    );
    const note = document.createElement("p");
    note.className = "answer-chart-note";
    const sourceIds = data.chart.citation_ids || [];
    const noteText = sourceIds.length
      ? `Chart values are grounded in source${sourceIds.length === 1 ? "" : "s"} ${sourceIds.map((id) => `[${id}]`).join(" ")}.`
      : "Chart values are grounded in the cited evidence below.";
    renderInlineCitations(note, noteText, data.citations);
    chart.append(heading, plot, note);
    wrapper.append(chart);
  }
  if (additionalDetails) {
    const details = document.createElement("section");
    details.className = "answer answer-details";
    details.setAttribute("aria-label", "Additional oil details");
    renderAnswerContent(details, additionalDetails, data.citations);
    wrapper.append(details);
  }
  if (data.citations?.length) wrapper.append(renderSourcePills(data.citations));
  wrapper.append(createCopyMessageButton(data.answer));
  return wrapper;
}

function createCopyMessageButton(text) {
  const copy = document.createElement("button");
  copy.className = "text-button copy-button";
  copy.type = "button";
  copy.textContent = "Copy message";
  copy.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      copy.textContent = "Copied";
      window.setTimeout(() => { copy.textContent = "Copy message"; }, 1600);
    } catch {
      copy.textContent = "Copy unavailable";
    }
  });
  return copy;
}

function createAnswerAnimator(answer) {
  let visibleGraphemes = [];
  let revealedCount = 0;
  let animationFrame = null;
  let resolveTyping = null;
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const segmenter = typeof Intl.Segmenter === "function"
    ? new Intl.Segmenter(undefined, { granularity: "grapheme" })
    : null;
  const paint = (text) => {
    renderInlineCitations(answer, text.replace(/\[\d*$/, ""));
    keepChatMessageInView(answer.closest(".chat-message"));
  };

  const drawNextLetters = () => {
    animationFrame = null;
    const remaining = visibleGraphemes.length - revealedCount;
    if (remaining > 0) {
      revealedCount += reducedMotion.matches || document.hidden
        ? remaining
        : revealedCount < 30 ? 1 : Math.max(1, Math.ceil(remaining / 45));
      paint(visibleGraphemes.slice(0, revealedCount).join(""));
    }
    if (revealedCount < visibleGraphemes.length) {
      animationFrame = requestAnimationFrame(drawNextLetters);
    } else if (resolveTyping) {
      resolveTyping();
      resolveTyping = null;
    }
  };

  const revealText = (text) => {
    const shownText = visibleGraphemes.slice(0, revealedCount).join("");
    if (!text.startsWith(shownText)) {
      revealedCount = 0;
      answer.textContent = "";
    }
    visibleGraphemes = segmenter
      ? Array.from(segmenter.segment(text), ({ segment }) => segment)
      : Array.from(text);
    if (revealedCount > visibleGraphemes.length) revealedCount = visibleGraphemes.length;
    if (reducedMotion.matches || document.hidden) {
      if (animationFrame !== null) cancelAnimationFrame(animationFrame);
      animationFrame = null;
      revealedCount = visibleGraphemes.length;
      paint(text);
      if (resolveTyping) {
        resolveTyping();
        resolveTyping = null;
      }
      return;
    }
    if (animationFrame === null) animationFrame = requestAnimationFrame(drawNextLetters);
  };

  const finish = async (text) => {
    revealText(text);
    if (revealedCount < visibleGraphemes.length) {
      await new Promise((resolve) => {
        const timeout = window.setTimeout(() => {
          if (animationFrame !== null) cancelAnimationFrame(animationFrame);
          animationFrame = null;
          resolveTyping = null;
          resolve();
        }, 2500);
        resolveTyping = () => {
          window.clearTimeout(timeout);
          resolve();
        };
      });
    }
    if (animationFrame !== null) cancelAnimationFrame(animationFrame);
    animationFrame = null;
    paint(text);
  };

  return { revealText, finish };
}

function createStreamPacer(answer) {
  let activeBlock = document.createElement("div");
  answer.append(activeBlock);
  const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const segmenter = typeof Intl.Segmenter === "function"
    ? new Intl.Segmenter(undefined, { granularity: "grapheme" })
    : null;
  let graphemes = [];
  let shown = 0;
  let frame = null;
  let scrollAt = 0;
  let resolveFinish = null;
  let visibleText = "";
  let activeText = "";

  const reset = () => {
    activeBlock = document.createElement("div");
    answer.replaceChildren(activeBlock);
    visibleText = "";
    activeText = "";
    shown = 0;
  };
  const appendGrapheme = (grapheme) => {
    visibleText += grapheme;
    activeText += grapheme;
    renderAnswerContent(activeBlock, activeText, [], true);
    if (activeText.endsWith("\n\n") || (grapheme === "\n" && activeText.length > 2400)) {
      activeBlock = document.createElement("div");
      answer.append(activeBlock);
      activeText = "";
    }
  };

  const settle = () => {
    if (resolveFinish && shown === graphemes.length) {
      resolveFinish();
      resolveFinish = null;
    }
  };
  const revealAll = () => {
    if (frame !== null) cancelAnimationFrame(frame);
    frame = null;
    shown = graphemes.length;
    visibleText = graphemes.join("");
    activeText = visibleText;
    renderAnswerContent(answer, visibleText, [], true);
    activeBlock = answer;
    keepChatMessageInView(answer.closest(".chat-message"));
    settle();
  };
  const draw = (now) => {
    frame = null;
    if (reducedMotion.matches || document.hidden) {
      revealAll();
      return;
    }
    if (shown < graphemes.length) {
      appendGrapheme(graphemes[shown]);
      shown += 1;
      if (now - scrollAt >= 100) {
        keepChatMessageInView(answer.closest(".chat-message"));
        scrollAt = now;
      }
    }
    if (shown < graphemes.length) frame = requestAnimationFrame(draw);
    else settle();
  };
  const onVisibilityChange = () => {
    if (document.hidden) revealAll();
  };
  document.addEventListener("visibilitychange", onVisibilityChange);

  const update = (text) => {
    if (!text.startsWith(visibleText)) reset();
    graphemes = segmenter
      ? Array.from(segmenter.segment(text), ({ segment }) => segment)
      : Array.from(text);
    if (reducedMotion.matches || document.hidden) {
      revealAll();
    } else if (frame === null && shown < graphemes.length) {
      frame = requestAnimationFrame(draw);
    }
  };
  const finish = () => {
    if (shown === graphemes.length) return Promise.resolve();
    return new Promise((resolve) => { resolveFinish = resolve; });
  };
  const stop = () => {
    if (frame !== null) cancelAnimationFrame(frame);
    document.removeEventListener("visibilitychange", onVisibilityChange);
  };
  return { update, finish, stop };
}

async function renderStreamingAnswer(response, activity, {
  renderFinal = renderAnswer,
  hideChartPayload = true,
} = {}) {
  if (!response.body) throw new Error("Streaming is unavailable in this browser.");
  const wrapper = document.createElement("div");
  const answer = document.createElement("div");
  answer.className = "answer";
  wrapper.append(answer);
  const pacer = createStreamPacer(answer);
  let message = null;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  let finalEvent = null;
  let streamedAnswer = "";

  const updateVisibleStream = () => {
    if (!hideChartPayload) {
      pacer.update(streamedAnswer);
      return;
    }
    const marker = "BAR_CHART_JSON:";
    const markerIndex = streamedAnswer.indexOf(marker);
    if (markerIndex >= 0) {
      pacer.update(streamedAnswer.slice(0, markerIndex).trimEnd());
      return;
    }
    let hiddenSuffixLength = 0;
    for (let length = 1; length < marker.length; length += 1) {
      if (streamedAnswer.endsWith(marker.slice(0, length))) hiddenSuffixLength = length;
    }
    pacer.update(hiddenSuffixLength
      ? streamedAnswer.slice(0, -hiddenSuffixLength)
      : streamedAnswer);
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      buffer += decoder.decode(value || new Uint8Array(), { stream: !done });
      const lines = buffer.split("\n");
      buffer = lines.pop() || "";
      for (const line of lines) {
        if (!line.trim()) continue;
        const event = JSON.parse(line);
        if (event.type === "error") {
          window.showApiToast(event.detail || "The API request failed.");
          throw new Error(event.detail);
        }
        if (event.type === "token") {
          if (!message) message = appendChatMessage(wrapper, "assistant", "evidence");
          streamedAnswer += event.content;
          updateVisibleStream();
          activity.remove();
        } else if (event.type === "done") {
          finalEvent = event;
        }
      }
      if (done) break;
    }
    if (buffer.trim()) {
      const event = JSON.parse(buffer);
      if (event.type === "error") {
        window.showApiToast(event.detail || "The API request failed.");
        throw new Error(event.detail);
      }
      if (event.type === "done") finalEvent = event;
    }
    if (!finalEvent) throw new Error("The answer stream ended unexpectedly.");
    if (finalEvent.session_id && chatSessionStorageKey) {
      chatSessionId = finalEvent.session_id;
      sessionStorage.setItem(chatSessionStorageKey, chatSessionId);
    }
    if (!message) message = appendChatMessage(wrapper, "assistant", "evidence");
    await pacer.finish();
    pacer.stop();
    wrapper.replaceChildren(...renderFinal(finalEvent).childNodes);
    keepChatMessageInView(message);
    return finalEvent;
  } catch (error) {
    pacer.stop();
    message?.remove();
    throw error;
  }
}

function renderComplianceReview(data) {
  const wrapper = document.createElement("div");
  const assessment = document.createElement("div");
  assessment.className = "answer";
  renderAnswerContent(assessment, data.assessment, data.citations);
  wrapper.append(assessment);
  if (data.citations.length) wrapper.append(renderSourcePills(data.citations));
  wrapper.append(createCopyMessageButton(data.assessment));
  return wrapper;
}

function addActivityMessage(form) {
  const activity = document.createElement("p");
  activity.className = "activity";
  activity.hidden = true;
  activity.setAttribute("aria-live", "polite");
  const inputRow = form.querySelector(".chat-input-row");
  if (inputRow) inputRow.after(activity);
  else form.querySelector("button").after(activity);
  return activity;
}

function enhanceFileInput(form) {
  const input = form.querySelector("input[type=file]");
  if (!input) return () => { };
  const isChatAttachment = form.classList.contains("chat-composer")
    && document.body.dataset.agent === "compliance";
  const attachmentButton = form.querySelector(".attachment-button");
  const status = document.createElement("p");
  status.className = "file-status";
  status.textContent = isChatAttachment ? "No document attached." : "Choose a file to begin.";
  const ingestRow = form.querySelector(".ingest-input-row");
  if (ingestRow && !isChatAttachment) ingestRow.after(status);
  else input.after(status);
  input.addEventListener("change", () => {
    const file = input.files[0];
    if (file && isChatAttachment) form.classList.remove("chat-composer-centered");
    if (isChatAttachment) {
      refreshComplianceAttachment();
      return;
    }
    status.textContent = file
      ? `${file.name} · ${(file.size / 1024 / 1024).toFixed(1)} MB ${isChatAttachment ? "ready to review" : "ready to index"}`
      : isChatAttachment ? "No document attached." : "Choose a file to begin.";
    attachmentButton?.classList.toggle("has-file", Boolean(file));
    if (file) attachmentButton?.setAttribute("aria-label", `Attached ${file.name}. Choose another PDF`);
    else attachmentButton?.setAttribute("aria-label", "Attach a document for compliance review");
  });
  return () => {
    input.value = "";
    if (isChatAttachment) {
      refreshComplianceAttachment();
      return;
    }
    status.textContent = isChatAttachment ? "No document attached." : "Choose a file to begin.";
    attachmentButton?.classList.remove("has-file");
    attachmentButton?.setAttribute("aria-label", "Attach a document for compliance review");
  };
}

function addQuerySuggestions(form) {
  if (operation === "upload" || document.body.dataset.agent === "compliance") return;
  const query = form.querySelector("textarea");
  const suggestions = document.body.dataset.agent === "compliance"
    ? ["Does our travel policy cover manager approval?", "What policy evidence supports cyber safety controls?", "Which policy defines procurement approval limits?"]
    : collection === "policies"
      ? ["What is the travel reimbursement policy?", "Who approves cyber safety policy?", "What is the leave policy?"]
      : ["Who works in Finance?", "Find people in Operations", "Who has Python experience?"];
  let group = form.querySelector(".suggestions");
  if (!group) {
    group = document.createElement("div");
    group.className = "suggestions";
    group.setAttribute("aria-label", "Example queries");
    suggestions.forEach((suggestion) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "suggestion";
      chip.textContent = suggestion;
      group.append(chip);
    });
    if (form.classList.contains("chat-composer")) form.append(group);
    else query.after(group);
  }
  group.querySelectorAll("button").forEach((chip) => {
    chip.addEventListener("click", () => {
      query.value = chip.textContent;
      query.focus();
    });
  });
}

async function loadUploadedFiles() {
  if (operation !== "upload") return;
  const list = document.querySelector("[data-upload-list]");
  const empty = document.querySelector("[data-upload-empty]");
  const count = document.querySelector("[data-upload-count]");
  const reindexButton = document.querySelector("[data-reindex-uploads]");
  if (!list || !empty || !count) return;
  try {
    const response = await fetch(`/v1/${collection}/uploads`);
    if (!response.ok) throw new Error("Unable to load uploads.");
    const uploads = await response.json();
    list.replaceChildren();
    uploads.forEach((upload) => {
      const item = document.createElement("li");
      const name = document.createElement("span");
      const id = document.createElement("code");
      name.textContent = upload.display_name;
      id.textContent = upload.upload_id;
      const metadata = document.createElement("div");
      metadata.className = "uploaded-file-meta";
      metadata.append(name, id);
      item.append(metadata);
      const actions = document.createElement("div");
      actions.className = "uploaded-file-actions";
      const downloadLink = document.createElement("a");
      downloadLink.className = "download-upload";
      downloadLink.href = `/v1/${collection}/uploads/${encodeURIComponent(upload.upload_id)}/download`;
      downloadLink.setAttribute("download", upload.display_name);
      downloadLink.textContent = "Download";
      downloadLink.setAttribute("aria-label", `Download ${upload.display_name}`);
      actions.append(downloadLink);
      if (collection === "policies") {
        const deleteButton = document.createElement("button");
        deleteButton.type = "button";
        deleteButton.className = "delete-upload";
        deleteButton.textContent = "Delete";
        deleteButton.setAttribute("aria-label", `Delete ${upload.display_name}`);
        deleteButton.addEventListener("click", async () => {
          const confirmed = window.confirm(
            `Delete ${upload.display_name}? This permanently removes its policy graph from Neo4j.`,
          );
          if (!confirmed) return;
          deleteButton.disabled = true;
          deleteButton.textContent = "Deleting…";
          try {
            const response = await fetch(`/v1/policies/uploads/${encodeURIComponent(upload.upload_id)}`, {
              method: "DELETE",
            });
            const data = await response.json().catch(() => ({}));
            if (!response.ok) throw new Error(apiError(data));
            loadUploadedFiles();
          } catch (error) {
            deleteButton.disabled = false;
            deleteButton.textContent = "Delete";
            window.alert(error.message || "Unable to delete this policy.");
          }
        });
        actions.append(deleteButton);
      }
      item.append(actions);
      list.append(item);
    });
    empty.hidden = uploads.length > 0;
    count.textContent = uploads.length ? `${uploads.length} file${uploads.length === 1 ? "" : "s"}` : "";
    if (reindexButton && reindexButton.dataset.running !== "true") {
      reindexButton.disabled = uploads.length === 0;
    }
  } catch {
    empty.textContent = "Uploaded files will appear here after indexing.";
    empty.hidden = false;
  }
}

function setupReindexUploads() {
  const button = document.querySelector("[data-reindex-uploads]");
  const status = document.querySelector("[data-reindex-status]");
  if (!button || !status) return;
  button.addEventListener("click", async () => {
    button.disabled = true;
    button.dataset.running = "true";
    button.textContent = "Reindexing…";
    try {
      const response = await fetch("/v1/policies/uploads");
      const uploads = await response.json().catch(() => []);
      if (!response.ok) throw new Error("Unable to load uploaded documents.");
      let completed = 0;
      const failures = [];
      for (const upload of uploads) {
        status.textContent = `Reindexing ${completed + failures.length + 1} of ${uploads.length}: ${upload.display_name}`;
        try {
          const result = await fetch(
            `/v1/policies/uploads/${encodeURIComponent(upload.upload_id)}/reindex`,
            { method: "POST" },
          );
          const data = await result.json().catch(() => ({}));
          if (!result.ok) throw new Error(apiError(data));
          completed += 1;
        } catch (error) {
          failures.push(`${upload.display_name}: ${error.message || "Failed"}`);
        }
      }
      status.textContent = failures.length
        ? `Reindexed ${completed} of ${uploads.length}. Failed: ${failures.join("; ")}`
        : `Reindexed ${completed} document${completed === 1 ? "" : "s"}.`;
    } catch (error) {
      status.textContent = error.message || "Unable to reindex documents.";
    } finally {
      button.dataset.running = "false";
      button.textContent = "Reindex all";
      loadUploadedFiles();
    }
  });
}

setupReindexUploads();

function renderBarChart(container, points, { valueSuffix = "", decimals = 0 } = {}) {
  container.replaceChildren();
  if (!points?.length) {
    const empty = document.createElement("p");
    empty.className = "chart-empty";
    empty.textContent = "No chartable values are available yet.";
    container.append(empty);
    return;
  }
  const maximum = Math.max(...points.map((point) => Number(point.value) || 0), 1);
  container.setAttribute("role", "img");
  container.setAttribute(
    "aria-label",
    points.map((point) => `${point.label}: ${Number(point.value).toFixed(decimals)}${valueSuffix}`).join(", "),
  );
  points.forEach((point) => {
    const row = document.createElement("div");
    row.className = "bar-row";
    const heading = document.createElement("div");
    heading.className = "bar-heading";
    const label = document.createElement("span");
    label.textContent = point.label;
    label.title = point.label;
    const value = document.createElement("strong");
    value.textContent = `${Number(point.value).toFixed(decimals)}${valueSuffix}`;
    heading.append(label, value);
    const track = document.createElement("div");
    track.className = "bar-track";
    const bar = document.createElement("div");
    bar.className = "bar-fill";
    bar.style.width = `${Math.max((Number(point.value) / maximum) * 100, 2)}%`;
    track.append(bar);
    row.append(heading, track);
    container.append(row);
  });
}

async function loadEmployeeAnalytics() {
  if (collection !== "employees" || operation !== "upload") return;
  const status = document.querySelector("[data-analytics-status]");
  const summary = document.querySelector("[data-analytics-summary]");
  const grid = document.querySelector("[data-analytics-grid]");
  const salaryStatus = document.querySelector("[data-salary-chart-status]");
  const salaryChart = document.querySelector('[data-chart="salary_by_department"]');
  if (!status || !summary || !grid) return;
  status.textContent = "Loading workforce data…";
  const headers = {};
  try {
    const response = await fetch("/v1/employees/analytics", { headers });
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(apiError(data));
    summary.replaceChildren(
      metricNode("Employees", data.total_employees || 0),
      metricNode("Departments", data.departments?.length || 0),
      metricNode("Locations", data.locations?.length || 0),
      metricNode("Recorded skills", data.skills?.length || 0),
    );
    for (const dimension of ["departments", "locations", "experience", "skills"]) {
      const chart = document.querySelector(`[data-chart="${dimension}"]`);
      if (chart) renderBarChart(chart, data[dimension]);
    }
    summary.hidden = false;
    grid.hidden = false;
    status.textContent = data.total_employees
      ? `Charts reflect ${data.total_employees} indexed employee record${data.total_employees === 1 ? "" : "s"}.`
      : "Upload employee data to populate the charts.";
    if (salaryChart && salaryStatus) {
      if (!data.salary_authorized) {
        salaryChart.hidden = true;
        salaryStatus.textContent = "Your role does not include compensation access.";
      } else {
        renderBarChart(
          salaryChart,
          data.salary_by_department,
          { valueSuffix: " LPA", decimals: 1 },
        );
        salaryChart.hidden = false;
        salaryStatus.textContent = data.salary_by_department?.length
          ? "Authorized aggregate view. Individual salaries remain hidden."
          : "No normalized salary values are available for this chart.";
      }
    }
  } catch (error) {
    status.textContent = error.message || "Workforce analytics could not be loaded.";
    if (salaryStatus) salaryStatus.textContent = status.textContent;
  }
}

function setupEmployeeAnalytics() {
  if (collection !== "employees" || operation !== "upload") return;
  document.querySelector("[data-analytics-refresh]")?.addEventListener("click", () => {
    loadEmployeeAnalytics();
  });
  loadEmployeeAnalytics();
}

setupEmployeeAnalytics();

if (page === "operation") {
  const form = document.querySelector("#operation-form");
  const button = form.querySelector("button");
  const activity = addActivityMessage(form);
  const clearFileInput = enhanceFileInput(form);
  addQuerySuggestions(form);
  loadUploadedFiles();
  form.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || !(event.target instanceof HTMLTextAreaElement)) return;
    if (event.shiftKey || event.ctrlKey || event.metaKey || event.altKey || event.isComposing || event.keyCode === 229) return;
    event.preventDefault();
    if (!button.disabled) form.requestSubmit(button);
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    try {
      let response;
      if (operation === "upload") {
        const file = form.querySelector("input[type=file]").files[0];
        if (!file) throw new Error("Choose a file before uploading.");
        setLoading(button, true, activity);
        const formData = new FormData(form);
        formData.set("file", file);
        response = await fetch(`/v1/${collection}/upload`, { method: "POST", body: formData });
      } else if (document.body.dataset.agent === "compliance") {
        const file = form.querySelector("input[type=file]").files[0];
        const instructions = form.querySelector("textarea").value.trim();
        if (!file && !complianceDocumentName) throw new Error("Attach a document to start this chat.");
        if (!file && !instructions) throw new Error("Enter a follow-up question about the attached document.");
        appendChatMessage(renderComplianceRequest(file?.name || complianceDocumentName, instructions), "user");
        setLoading(button, true, activity);
        const formData = new FormData();
        if (file) formData.append("file", file);
        formData.append("instructions", instructions);
        formData.append("session_id", chatSessionId);
        form.querySelector("textarea").value = "";
        response = await fetch("/v1/compliance/review/stream", { method: "POST", body: formData });
        if (!response.ok) {
          const errorData = await response.json().catch(() => ({}));
          throw new Error(apiError(errorData));
        }
        const data = await renderStreamingAnswer(response, activity, {
          renderFinal: renderComplianceReview,
          hideChartPayload: false,
        });
        complianceDocumentName = data.document_name;
        clearFileInput();
        return;
      } else {
        const query = form.querySelector("textarea").value.trim();
        const limitInput = form.querySelector("input[type=number]");
        const limit = limitInput ? Number(limitInput.value) : collection === "employees" ? 50 : 10;
        if (!query) throw new Error("Enter a question or search query.");
        if (operation === "ask") {
          form.classList.remove("chat-composer-centered");
          appendChatMessage(query, "user");
          form.querySelector("textarea").value = "";
        }
        setLoading(button, true, activity);
        const headers = { "Content-Type": "application/json" };
        const endpoint = operation === "ask" && collection === "policies"
          ? "/v1/policies/ask/stream"
          : `/v1/${collection}/${operation}`;
        response = await fetch(endpoint, {
          method: "POST",
          headers,
          body: JSON.stringify({
            query,
            limit,
            ...(operation === "ask" && chatSessionId ? { session_id: chatSessionId } : {}),
          }),
        });
        if (operation === "ask" && collection === "policies") {
          if (!response.ok) {
            const errorData = await response.json().catch(() => ({}));
            throw new Error(apiError(errorData));
          }
          await renderStreamingAnswer(response, activity);
          return;
        }
      }
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(apiError(data));
      if (data.session_id && chatSessionStorageKey) {
        chatSessionId = data.session_id;
        sessionStorage.setItem(chatSessionStorageKey, chatSessionId);
      }
      if (operation === "upload") {
        showResult(`Indexed ${data.records_indexed} ${collection === "policies" ? "policy chunks" : "employee records"} from ${data.filename}.`);
        loadUploadedFiles();
        loadEmployeeAnalytics();
        if (response.status === 201) clearFileInput();
      } else if (operation === "search") {
        showResult(renderSearch(data), "evidence");
      } else if (operation === "ask") {
        const rendered = renderAnswer(data);
        const answer = rendered.querySelector(".answer");
        const answerText = data.answer;
        answer.textContent = "";
        showResult(rendered, "evidence");
        activity.remove();
        await createAnswerAnimator(answer).finish(answerText);
        renderAnswerContent(answer, answerText, data.citations);
        keepChatMessageInView(answer.closest(".chat-message"));
      } else {
        showResult(renderAnswer(data), "evidence");
      }
    } catch (error) {
      showResult(error.message, "error");
      if (isComplianceChat && chatSessionId) {
        try {
          const sessionResponse = await fetch(
            `/v1/chat/sessions/compliance/${encodeURIComponent(chatSessionId)}`,
          );
          if (sessionResponse.ok) {
            const session = await sessionResponse.json();
            complianceDocumentName = session.document_name || null;
            clearFileInput();
          }
        } catch {
          // Keep the selected file available when session lookup fails.
        }
      }
    } finally {
      setLoading(button, false, activity);
    }
  });
}

function metricNode(label, value, tone = "") {
  const item = document.createElement("div");
  item.className = `metric-value ${tone}`.trim();
  const number = document.createElement("strong");
  number.textContent = value;
  const caption = document.createElement("span");
  caption.textContent = label;
  item.append(number, caption);
  return item;
}

async function setupPolicyComparison() {
  if (page !== "comparison") return;
  const form = document.querySelector("#comparison-form");
  const older = document.querySelector("#older-document");
  const newer = document.querySelector("#newer-document");
  const status = document.querySelector("#comparison-status");
  const results = document.querySelector("#comparison-results");
  const summary = document.querySelector("#comparison-summary");
  const list = document.querySelector("#clause-list");
  try {
    const response = await fetch("/v1/policies/uploads");
    if (!response.ok) throw new Error("Uploaded documents could not be loaded.");
    const uploads = await response.json();
    if (uploads.length < 2) {
      status.textContent = "Upload at least two document versions before comparing them.";
      form.querySelector("button").disabled = true;
      return;
    }
    for (const upload of uploads) {
      for (const select of [older, newer]) {
        const option = document.createElement("option");
        option.value = upload.upload_id;
        option.textContent = upload.display_name;
        select.append(option);
      }
    }
    newer.selectedIndex = 0;
    older.selectedIndex = 1;
  } catch (error) {
    status.textContent = error.message;
    return;
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (older.value === newer.value) {
      status.textContent = "Choose two different document versions.";
      return;
    }
    const button = form.querySelector("button");
    button.disabled = true;
    status.textContent = "Comparing clauses…";
    results.hidden = true;
    try {
      const response = await fetch("/v1/policies/compare", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          older_upload_id: older.value,
          newer_upload_id: newer.value,
          include_unchanged: document.querySelector("#include-unchanged").checked,
        }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(apiError(data));
      summary.replaceChildren(
        metricNode("Added", data.summary.added, "positive"),
        metricNode("Modified", data.summary.modified, "warning"),
        metricNode("Removed", data.summary.removed, "negative"),
        metricNode("Unchanged", data.summary.unchanged),
      );
      list.replaceChildren();
      for (const clause of data.clauses) {
        const article = document.createElement("article");
        article.className = `clause-change clause-${clause.status}`;
        const header = document.createElement("header");
        const badge = document.createElement("span");
        badge.className = "change-status";
        badge.textContent = clause.status;
        const heading = document.createElement("h2");
        heading.textContent = clause.new_section || clause.old_section || "Untitled clause";
        header.append(badge, heading);
        article.append(header);
        const columns = document.createElement("div");
        columns.className = "clause-columns";
        for (const [label, text] of [["Older", clause.old_text], ["Newer", clause.new_text]]) {
          const column = document.createElement("section");
          const title = document.createElement("h3");
          title.textContent = label;
          const content = document.createElement("pre");
          content.textContent = text || `No ${label.toLowerCase()} clause`;
          column.append(title, content);
          columns.append(column);
        }
        article.append(columns);
        if (clause.diff?.length) {
          const details = document.createElement("details");
          const disclosure = document.createElement("summary");
          disclosure.textContent = "Show line-level diff";
          const diff = document.createElement("pre");
          diff.className = "line-diff";
          diff.textContent = clause.diff.join("\n");
          details.append(disclosure, diff);
          article.append(details);
        }
        list.append(article);
      }
      status.textContent = `${data.clauses.length} clause result${data.clauses.length === 1 ? "" : "s"} from ${data.older_document} to ${data.newer_document}.`;
      results.hidden = false;
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

async function setupObservability() {
  if (page !== "observability") return;
  const form = document.querySelector("#observability-form");
  const status = document.querySelector("#metrics-status");
  const results = document.querySelector("#metrics-results");
  const summary = document.querySelector("#metrics-summary");
  const routes = document.querySelector("#route-metrics");
  const events = document.querySelector("#recent-events");
  const load = async () => {
    status.textContent = "Loading performance history…";
    results.hidden = true;
    const headers = {};
    try {
      const hours = document.querySelector("#metrics-hours").value;
      const [summaryResponse, eventsResponse] = await Promise.all([
        fetch(`/v1/observability/summary?hours=${hours}`, { headers }),
        fetch("/v1/observability/events?limit=60", { headers }),
      ]);
      const summaryData = await summaryResponse.json().catch(() => ({}));
      if (!summaryResponse.ok) throw new Error(apiError(summaryData));
      const eventData = await eventsResponse.json().catch(() => ([]));
      if (!eventsResponse.ok) throw new Error(apiError(eventData));
      const errorRate = summaryData.requests
        ? `${((summaryData.errors / summaryData.requests) * 100).toFixed(1)}%`
        : "0.0%";
      summary.replaceChildren(
        metricNode("Requests", summaryData.requests || 0),
        metricNode("Average latency", `${Math.round(summaryData.average_duration_ms || 0)} ms`),
        metricNode("Maximum latency", `${Math.round(summaryData.maximum_duration_ms || 0)} ms`),
        metricNode("Server error rate", errorRate, summaryData.errors ? "negative" : "positive"),
      );
      routes.replaceChildren();
      for (const route of summaryData.routes || []) {
        const row = document.createElement("div");
        row.className = "data-row";
        const name = document.createElement("strong");
        name.textContent = route.route;
        const detail = document.createElement("span");
        detail.textContent = `${route.requests} requests · ${Math.round(route.average_duration_ms)} ms avg · ${route.errors} errors`;
        row.append(name, detail);
        routes.append(row);
      }
      events.replaceChildren();
      for (const item of eventData) {
        const row = document.createElement("div");
        row.className = "data-row";
        const name = document.createElement("strong");
        name.textContent = `${item.method} ${item.route}`;
        const detail = document.createElement("span");
        detail.textContent = `${item.status_code} · ${Math.round(item.duration_ms)} ms · ${new Date(item.created_at * 1000).toLocaleString()}`;
        row.append(name, detail);
        events.append(row);
      }
      status.textContent = `Metrics retained in SQLite for the selected ${hours}-hour window.`;
      results.hidden = false;
    } catch (error) {
      status.textContent = error.message;
    }
  };
  form.addEventListener("submit", (event) => { event.preventDefault(); load(); });
  load();
}

setupPolicyComparison();
setupObservability();

function setupWebsiteIngestion() {
  const form = document.querySelector("#website-form");
  if (!form) return;
  const input = form.querySelector("#website-url");
  const button = form.querySelector("button");
  const status = form.querySelector("#website-status");
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    button.disabled = true;
    status.textContent = "Downloading and indexing the public page…";
    try {
      const response = await fetch("/v1/knowledge/websites", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: input.value.trim(), ...window.accessVisibility(form) }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(apiError(data));
      status.textContent = `Indexed ${data.records_indexed} chunks from ${data.filename}.`;
      input.value = "";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });
}

setupWebsiteIngestion();

async function setupSettings() {
  if (page !== "settings") return;
  const message = document.querySelector("#settings-status");
  const content = document.querySelector("#settings-content");
  const forms = {
    departments: document.querySelector("#department-settings"),
    roles: document.querySelector("#role-settings"),
    users: document.querySelector("#user-settings"),
    documents: document.querySelector("#document-settings"),
  };
  let settings = {};
  const checked = (form, name) => [...form.querySelectorAll(`input[name="${name}"]:checked`)].map((input) => input.value);
  const fillSelect = (select, items, placeholder) => {
    select.replaceChildren(new Option(placeholder, ""));
    items.forEach((item) => select.add(new Option(item.name || item.email || item.path.split("/").pop() || item.id, item.id)));
  };
  const fillChecks = (fieldset, items, name) => {
    fieldset.querySelectorAll("label").forEach((label) => label.remove());
    for (const item of items) {
      const label = document.createElement("label"); label.className = "check-option";
      const input = document.createElement("input"); input.type = "checkbox"; input.name = name; input.value = item.id;
      label.append(input, document.createTextNode(item.name)); fieldset.append(label);
    }
  };
  const load = async () => {
    const [response, documentsResponse] = await Promise.all([fetch("/v1/settings"), fetch("/v1/settings/documents")]);
    if (!response.ok || !documentsResponse.ok) throw new Error("Organization administrator access is required to manage settings.");
    settings = await response.json(); settings.documents = await documentsResponse.json();
    for (const [kind, form] of Object.entries(forms)) {
      form.reset();
      fillSelect(form.elements.id, settings[kind], kind === "documents" ? "Choose document" : `Add ${kind === "users" ? "person" : kind.slice(0, -1)}`);
    }
    fillSelect(forms.users.elements.department_id, settings.departments, "No department");
    fillSelect(forms.documents.elements.department_id, settings.departments, "Choose department");
    fillChecks(document.querySelector("#role-departments"), settings.departments, "department_ids");
    const labels = {upload_shared:"Publish shared documents", delete_shared:"Delete shared documents", review_feedback:"Approve feedback", view_compensation:"View compensation", manage_employees:"Import employee data", view_observability:"View performance metrics", approve_actions:"Approve agent actions"};
    fillChecks(document.querySelector("#role-capabilities"), settings.capabilities.filter((id) => id !== "manage_settings").map((id) => ({id, name: labels[id] || id})), "capabilities");
    fillChecks(document.querySelector("#user-roles"), settings.roles, "role_ids");
    forms.users.elements.password.required = true;
    forms.documents.elements.department_id.disabled = true;
    content.hidden = false;
  };
  for (const [kind, form] of Object.entries(forms)) {
    form.elements.id.addEventListener("change", () => {
      const item = settings[kind].find((record) => record.id === form.elements.id.value) || {};
      for (const input of form.querySelectorAll("input, select")) {
        if (input.name === "id") continue;
        if (input.type === "checkbox") input.checked = Array.isArray(item[input.name]) ? item[input.name].includes(input.value) : Boolean(item[input.name] ?? (input.name === "active"));
        else input.value = item[input.name] || (input.name === "visibility" ? "personal" : "");
      }
      if (kind === "users") form.elements.password.required = !item.id;
      if (kind === "documents") form.elements.department_id.disabled = form.elements.visibility.value !== "department";
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = form.querySelector("button"); button.disabled = true; message.textContent = "Saving…";
      try {
        let payload;
        if (kind === "departments") payload = {id:form.elements.id.value || null, name:form.elements.name.value};
        if (kind === "roles") payload = {id:form.elements.id.value || null, name:form.elements.name.value, department_ids:checked(form,"department_ids"), capabilities:checked(form,"capabilities")};
        if (kind === "users") payload = {id:form.elements.id.value || null, email:form.elements.email.value, department_id:form.elements.department_id.value || null, role_ids:checked(form,"role_ids"), password:form.elements.password.value || null, admin:form.elements.admin.checked, active:form.elements.active.checked};
        if (kind === "documents") payload = {visibility:form.elements.visibility.value, department_id:form.elements.visibility.value === "department" ? form.elements.department_id.value : null};
        const suffix = kind === "documents" ? `/${encodeURIComponent(form.elements.id.value)}` : "";
        const response = await fetch(`/v1/settings/${kind}${suffix}`, {method:"PUT", headers:{"Content-Type":"application/json"}, body:JSON.stringify(payload)});
        const data = await response.json();
        if (!response.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Check all required fields.");
        await load(); message.textContent = "Saved. Updated permissions apply to the next request.";
      } catch (error) { message.textContent = error.message; }
      finally { button.disabled = false; }
    });
  }
  forms.documents.elements.visibility.addEventListener("change", () => {
    forms.documents.elements.department_id.disabled = forms.documents.elements.visibility.value !== "department";
    forms.documents.elements.department_id.required = !forms.documents.elements.department_id.disabled;
  });
  try { await window.accessReady; await load(); }
  catch (error) { message.textContent = error.message; }
}
setupSettings();
})();
