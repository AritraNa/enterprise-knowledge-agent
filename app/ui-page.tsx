import { UiScripts } from "./ui-scripts";

export type UiDocument = {
  html: string;
  data: Record<string, string>;
  drafting: boolean;
  title: string;
};

export function renderUiPage(document: UiDocument) {
  return <>
    {document.drafting && <link rel="stylesheet" href="/app-assets/drafting.css" />}
    <UiScripts data={document.data} drafting={document.drafting} title={document.title} />
    <div id="ui-root" dangerouslySetInnerHTML={{ __html: document.html }} />
  </>;
}

export function bodyMarkup(source: string, data: Record<string, string> = {}): string {
  const match = source.match(/<body\b[^>]*>([\s\S]*?)<\/body>/i);
  if (!match) throw new Error("Legacy UI page has no body");
  return prepareInitialChatMarkup(
    match[1]
      .replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, "")
      .replace(/<header\b[^>]*class=["']topbar["'][^>]*>[\s\S]*?<\/header>/i, ""),
    data,
  );
}

export function prepareInitialChatMarkup(markup: string, data: Record<string, string>): string {
  if (data.page !== "operation" || data.operation !== "ask") return markup;

  const isCompliance = data.agent === "compliance";

  const main = markup.match(/<main\b([^>]*)>([\s\S]*?)<\/main>/i);
  if (!main) return markup;
  const content = main[2];
  const breadcrumbs = content.match(/<div\b[^>]*class=["']breadcrumbs["'][^>]*>[\s\S]*?<\/div>/i)?.[0];
  const heading = content.match(/<h1\b[^>]*>[\s\S]*?<\/h1>/i)?.[0];
  const lead = content.match(/<p\b[^>]*class=["']lead["'][^>]*>[\s\S]*?<\/p>/i)?.[0];
  const panel = content.match(/<section\b([^>]*)class=["']panel["']([^>]*)>([\s\S]*?)<\/section>/i);
  const form = panel?.[3].match(/<form\b([^>]*)>([\s\S]*?)<\/form>/i);
  const query = form?.[2].match(/<textarea\b[^>]*>[\s\S]*?<\/textarea>/i)?.[0];
  const queryLabel = form?.[2].match(/<label\b[^>]*for=["']query["'][^>]*>[\s\S]*?<\/label>/i)?.[0];
  const button = form?.[2].match(/<button\b([^>]*)>[\s\S]*?<\/button>/i);
  const result = panel?.[3].match(/<div\b[^>]*id=["']result["'][^>]*>[\s\S]*?<\/div>/i)?.[0]
    || '<div id="result" class="result"></div>';
  if (!breadcrumbs || !heading || !lead || !panel || !form || !query || !button) return markup;

  const fileLabel = isCompliance
    ? form[2].match(/<label\b[^>]*for=["']document["'][^>]*>[\s\S]*?<\/label>/i)?.[0]
    : undefined;
  const fileInput = isCompliance
    ? form[2].match(/<input\b(?=[^>]*type=["']file["'])[^>]*>/i)?.[0]
    : undefined;
  if (isCompliance && (!fileLabel || !fileInput)) return markup;

  const placeholder = isCompliance
    ? "Attach a document, then add a review focus (optional)…"
    : data.collection === "employees"
      ? "Ask a question about the employee directory. I’ll answer using the indexed evidence and include citations."
      : "Ask a question about company policies. I’ll answer using the indexed evidence and include citations.";
  const preparedQuery = query.replace(/placeholder=(["'])[^"']*\1/i, `placeholder="${placeholder}"`);
  const preparedFileLabel = fileLabel?.replace(/<label\b([^>]*)>[\s\S]*?<\/label>/i,
    '<label$1 class="attachment-button" aria-label="Attach a document for compliance review"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></label>');
  const preparedFileInput = fileInput?.replace(/\srequired(?:=["'][^"']*["'])?/i, "")
    .replace(/\sclass=["'][^"']*["']/i, "")
    .replace(/>$/, ' class="attachment-input">');
  const buttonAttributes = button[1].replace(/\saria-label=["'][^"']*["']/i, "");
  const sendButton = `<button${buttonAttributes} aria-label="Send question"><svg class="send-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m21 3-7.4 18-3.7-7.3L3 10.1 21 3Z"/><path d="m9.9 13.7 4.4-4.4"/></svg></button>`;
  const formAttributes = form[1].replace(/\sclass=["'][^"']*["']/i, "");
  const suggestions = isCompliance ? "" : `<div class="suggestions" aria-label="Example queries">${(data.collection === "employees"
    ? ["Who works in Finance?", "Find people in Operations", "Who has Python experience?"]
    : ["What is the travel reimbursement policy?", "Who approves cyber safety policy?", "What is the leave policy?"])
    .map((suggestion) => `<button type="button" class="suggestion">${suggestion}</button>`).join("")}</div>`;
  const preparedForm = `<form${formAttributes} class="chat-composer chat-composer-centered">${queryLabel || ""}<div class="chat-input-row">${preparedFileLabel || ""}${preparedFileInput || ""}${preparedQuery}${sendButton}</div>${suggestions}</form>`;
  const panelAttributes = `${panel[1]}class="panel chat-shell"${panel[2]}`;
  const chatPanel = `<section ${panelAttributes}><div class="chat-thread" aria-live="polite">${result}</div>${preparedForm}</section>`;
  const sessionActions = '<div class="chat-session-actions"><span>Session memory active</span><button type="button" class="new-chat-button">New chat</button></div>';
  const chatHeader = `<div class="chat-room-header"><div class="chat-header-copy"><div class="chat-header-copy-content">${breadcrumbs}${heading}${lead}</div></div>${sessionActions}</div>`;
  const remainder = content.replace(breadcrumbs, "").replace(heading, "").replace(lead, "").replace(panel[0], chatPanel);
  const mainAttributes = main[1].replace(/class=(["'])([^"']*)\1/i, (_all, quote: string, classes: string) => `class=${quote}${classes} chat-page${quote}`);
  return markup.replace(main[0], `<main${mainAttributes}>${chatHeader}${remainder}</main>`);
}

export function bodyData(source: string): Record<string, string> {
  const attributes = source.match(/<body\b([^>]*)>/i)?.[1] || "";
  const result: Record<string, string> = {};
  for (const match of attributes.matchAll(/(data-[\w-]+)=["']([^"']*)["']/g)) {
    result[match[1].slice(5).replace(/-([a-z])/g, (_all, letter: string) => letter.toUpperCase())] = match[2];
  }
  return result;
}

export function pageTitle(source: string): string {
  return source.match(/<title>([\s\S]*?)<\/title>/i)?.[1]?.trim() || "Enterprise Knowledge Agent";
}
