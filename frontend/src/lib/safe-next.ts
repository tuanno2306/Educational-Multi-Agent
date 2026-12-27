const INTERNAL_ORIGIN = "http://internal.invalid";
const CONTROL_CHAR_RE = /[\x00-\x1f\x7f]/;

export function safeNextPath(raw: string | null): string | null {
  if (!raw || !raw.startsWith("/") || raw.includes("\\") || CONTROL_CHAR_RE.test(raw)) {
    return null;
  }

  let parsed: URL;
  try {
    parsed = new URL(raw, INTERNAL_ORIGIN);
  } catch {
    return null;
  }

  if (parsed.origin !== INTERNAL_ORIGIN) {
    return null;
  }

  if (parsed.pathname === "/login" || parsed.pathname.startsWith("/login/")) {
    return null;
  }

  const normalized = `${parsed.pathname}${parsed.search}${parsed.hash}`;
  if (!normalized.startsWith("/") || normalized.startsWith("//")) {
    return null;
  }
  return normalized;
}
