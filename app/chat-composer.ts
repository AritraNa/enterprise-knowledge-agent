type ComposerInput = {
  promptId: string;
  promptLabel: string;
  placeholder: string;
  required?: boolean;
  maxLength?: number;
  buttonId?: string;
  buttonType: "button" | "submit";
  buttonLabel: string;
  showUpload: boolean;
  uploadId?: string;
  uploadLabel?: string;
};

const fileTypes = ".pdf,.docx,.txt,.md,.html,.htm,.eml,.csv,.xlsx,.db,.sqlite,.sqlite3";

function escapeAttribute(value: string): string {
  return value.replaceAll("&", "&amp;").replaceAll('"', "&quot;").replaceAll("<", "&lt;");
}

/** Shared input row for knowledge, compliance, and document drafting. */
export function chatComposerInput(options: ComposerInput): string {
  const upload = options.showUpload && options.uploadId
    ? `<label for="${escapeAttribute(options.uploadId)}" class="attachment-button" aria-label="${escapeAttribute(options.uploadLabel || "Attach a file")}"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg></label><input id="${escapeAttribute(options.uploadId)}" class="attachment-input" type="file" accept="${fileTypes}">`
    : "";
  const buttonId = options.buttonId ? ` id="${escapeAttribute(options.buttonId)}"` : "";
  return `<label class="composer-prompt-label" for="${escapeAttribute(options.promptId)}">${escapeAttribute(options.promptLabel)}</label><div class="chat-input-row">${upload}<textarea id="${escapeAttribute(options.promptId)}" rows="2" placeholder="${escapeAttribute(options.placeholder)}"${options.required ? " required" : ""}${options.maxLength ? ` maxlength="${options.maxLength}"` : ""}></textarea><button${buttonId} class="composer-send-button" type="${options.buttonType}" aria-label="${escapeAttribute(options.buttonLabel)}"><svg class="send-icon" viewBox="0 0 24 24" aria-hidden="true"><path d="m21 3-7.4 18-3.7-7.3L3 10.1 21 3Z"/><path d="m9.9 13.7 4.4-4.4"/></svg></button></div>`;
}
