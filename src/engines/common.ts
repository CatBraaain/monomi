const UNICODE_WHITESPACE = /\p{White_Space}+/u;

export function normalizeWhitespace(text: string): string {
  return text.split(UNICODE_WHITESPACE).filter(Boolean).join(" ");
}

export function decodeUrlPath(pathname: string): string | null {
  try {
    return decodeURIComponent(pathname);
  } catch {
    return null;
  }
}

export function parseUrl(href: string, base?: string): URL | null {
  try {
    return new URL(href, base);
  } catch {
    return null;
  }
}
