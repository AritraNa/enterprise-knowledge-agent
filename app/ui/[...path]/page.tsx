import { readFile } from "node:fs/promises";
import nodePath from "node:path";
import { notFound, redirect } from "next/navigation";
import { bodyData, bodyMarkup, pageTitle, renderUiPage } from "../../ui-page";
import { backendBaseUrl } from "../../runtime-config";

export const dynamic = "force-dynamic";
export const runtime = "nodejs";

const pages = new Set([
  "login.html", "settings.html", "index.html", "policies-ask.html",
  "policies-upload.html", "policies-compare.html",
  "employees-ask.html", "employees-search.html", "employees-upload.html",
  "compliance.html", "observability.html", "documents-create.html",
  "responses-draft.html", "feedback-review.html",
]);

const publicPages = new Set(["login.html"]);

async function authenticate(cookie: string): Promise<boolean> {
  const backend = backendBaseUrl();
  if (!backend) return false;
  try {
    const response = await fetch(`${backend}/v1/auth/me`, {
      headers: { cookie }, cache: "no-store", signal: AbortSignal.timeout(5_000),
    });
    return response.ok;
  } catch {
    return false;
  }
}

export default async function LegacyUiPage({ params }: { params: Promise<{ path: string[] }> }) {
  const { path: segments } = await params;
  const page = segments.join("/");
  if (page === "index.html") redirect("/ui/policies-ask.html");
  if (page.includes("/") || !pages.has(page)) notFound();
  const cookie = (await import("next/headers")).cookies;
  const requestCookies = await cookie();
  const signedIn = await authenticate(requestCookies.toString());
  if (page === "login.html" && signedIn) redirect("/ui/policies-ask.html");
  if (!publicPages.has(page) && !signedIn) {
    redirect(`/ui/login.html?next=${encodeURIComponent(`/ui/${page}`)}`);
  }
  const source = await readFile(nodePath.join(process.cwd(), "app", "ui-pages", page), "utf8");
  const data = bodyData(source);
  return <>{renderUiPage({ html: bodyMarkup(source, data), data, drafting: page.includes("draft") || page === "documents-create.html", title: pageTitle(source) })}</>;
}
