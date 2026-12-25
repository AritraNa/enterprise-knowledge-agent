"use client";

import { useEffect } from "react";

export function UiScripts({ data, drafting, title }: { data: Record<string, string>; drafting: boolean; title: string }) {
  useEffect(() => {
    document.title = title;
    for (const [key, value] of Object.entries(data)) {
      document.body.dataset[key] = value;
    }
    const sources = ["/app-assets/auth.js", drafting ? "/app-assets/drafting.js" : "/app-assets/app.js"];
    const scripts: HTMLScriptElement[] = [];
    let active = true;
    let index = 0;
    const loadNext = () => {
      if (!active || index >= sources.length) return;
      const script = document.createElement("script");
      script.src = sources[index++];
      script.async = false;
      scripts.push(script);
      script.onload = () => {
        if (!active) return;
        if (script.src.endsWith("/app-assets/auth.js")) {
          window.dispatchEvent(new Event("knowledge-agent:page-ready"));
        }
        loadNext();
      };
      script.onerror = () => console.error(`Unable to load ${script.src}`);
      document.body.append(script);
    };
    loadNext();
    return () => {
      active = false;
      (window as Window & { __knowledgeAgentChatHeaderAbort?: AbortController }).__knowledgeAgentChatHeaderAbort?.abort();
      for (const [key, value] of Object.entries(data)) {
        if ((document.body.dataset as Record<string, string>)[key] === value) {
          delete (document.body.dataset as Record<string, string>)[key];
        }
      }
      scripts.forEach((script) => script.remove());
    };
  }, [data, drafting, title]);
  return null;
}
