/** Server-side service URLs. Keep these values out of client bundles. */
export function backendBaseUrl(): string | undefined {
  const value = process.env.BACKEND_PORT || process.env.PYTHON_SERVICE_URL;
  return value?.replace(/\/+$/, "");
}

export function frontendOrigin(): string | undefined {
  const value = process.env.FRONTEND_PORT;
  if (!value) return undefined;
  try {
    return new URL(value).origin;
  } catch {
    return undefined;
  }
}

export function localDemoMode(): boolean {
  return ["1", "true", "yes", "on"].includes(
    process.env.LOCAL_DEMO_MODE?.trim().toLowerCase() || "",
  );
}
