// This file ports the Google result parser and search URL builder from openserp
// (https://github.com/karust/openserp) at commit 0f9eefd2691b47e5e77a8251aa8256b36ce869b2.
// openserp is Copyright (c) 2023 Rustem Kamalov and is distributed under the MIT License.
import * as cheerio from "cheerio";
import type { CheerioAPI } from "cheerio";
import { decodeUrlPath, parseUrl } from "./common.js";
import type { Engine, SearchResult } from "./types.js";

type Selection = ReturnType<CheerioAPI>;

const SELECTORS = {
  results: "div.tF2Cxc:not(:has(div.tF2Cxc))",
  resultsBroad: "div[data-hveid][data-ved]",
  ad: "div[data-text-ad], [data-text-ad]",
  title: "h3",
  link: "a",
  descPrimary: "div[data-sncf='1'] div",
  descFallback: "div.VwiC3b",
  noResults: "#botstuff, #topstuff, .mnr-c",
  resultStats: "div#result-stats",
};

const ZERO_RESULTS_PATTERN = /\b0 results\b/;
const NO_RESULTS_MARKER = "did not match any documents";
const URL_SCHEME_PATTERN = /^[a-zA-Z][a-zA-Z0-9+.-]*:/;
const HTTP_ABSOLUTE_URL_PATTERN = /^https?:\/\/[^/?#\\]/i;
const GOOGLE_HOST_PATTERN =
  /^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)*google\.(?:com|cat|[a-z]{2}|(?:co|com)\.[a-z]{2})$/;
const GOOGLE_AD_HOSTS = new Set(["googleadservices.com", "www.googleadservices.com"]);
const GOOGLE_AD_PATHS = new Set(["/aclk", "/pagead/aclk"]);
const GOOGLE_REDIRECT_PATHS = new Set(["/url", "/goto"]);
const GOOGLE_REDIRECT_PARAMS = ["url", "q", "adurl"] as const;

export const googleEngine: Engine = {
  name: "google",
  buildSearchUrl(query) {
    if (query === "") {
      throw new Error("empty query");
    }
    const params = new URLSearchParams({
      ie: "UTF-8",
      oq: query,
      pws: "0",
      q: query,
      sourceid: "chrome",
    });
    return `https://www.google.com/search?${params.toString()}`;
  },

  parseResults(html, pageUrl) {
    const $ = cheerio.load(html);
    if (isNoResultsDocument($)) {
      return [];
    }

    const primaryRows = $(SELECTORS.results);
    const rows = primaryRows.length > 0 ? primaryRows : $(SELECTORS.resultsBroad);

    const results: SearchResult[] = [];
    for (const row of rows.toArray()) {
      const item = $(row);
      const titleTag = item.find(SELECTORS.title).first();
      if (titleTag.length === 0) {
        continue;
      }

      const href = (titleTag.closest(SELECTORS.link).attr("href") ?? "").trim();
      if (href === "" || href === "#") {
        continue;
      }

      const isAd =
        item.is(SELECTORS.ad) ||
        item.find(SELECTORS.ad).length > 0 ||
        isGoogleAdRedirect(href, pageUrl);
      if (isAd) {
        continue;
      }

      const title = titleTag.text();
      const snippet = extractDescription(item, titleTag);

      const result: SearchResult = {
        rank: results.length + 1,
        url: resolveResultUrl(href, pageUrl),
      };
      if (title.trim() !== "") {
        result.title = title;
      }
      if (snippet.trim() !== "") {
        result.snippet = snippet;
      }
      results.push(result);
    }
    return results;
  },
};

function isNoResultsDocument($: CheerioAPI): boolean {
  if (ZERO_RESULTS_PATTERN.test($(SELECTORS.resultStats).text().toLowerCase())) {
    return true;
  }

  let text = $(SELECTORS.noResults).text().toLowerCase();
  if (text === "") {
    text = $.root().text().toLowerCase();
  }
  return text.includes(NO_RESULTS_MARKER) || ZERO_RESULTS_PATTERN.test(text);
}

function extractDescription(item: Selection, titleTag: Selection): string {
  const primary = item.find(SELECTORS.descPrimary).first();
  if (primary.length > 0) {
    return primary.text();
  }

  const fallback = item.find(SELECTORS.descFallback);
  if (fallback.length > 0) {
    return fallback.text();
  }

  let titleParent = titleTag.parent();
  if (titleParent.is("a")) {
    titleParent = titleParent.parent().parent();
  }
  return titleParent.nextAll().first().find("div").first().text();
}

function isGoogleAdRedirect(href: string, pageUrl: string): boolean {
  const parsed = parseUrl(href, pageUrl);
  if (parsed === null || !isHttpProtocol(parsed.protocol)) {
    return false;
  }

  const hostname = normalizeHostname(parsed.hostname);
  const pathname = normalizePath(parsed.pathname);
  if (pathname === null) {
    return false;
  }
  if (GOOGLE_AD_HOSTS.has(hostname) && pathname === "/pagead/aclk") {
    return true;
  }

  return (isHostlessRelativeHref(href) || isGoogleHost(hostname)) && GOOGLE_AD_PATHS.has(pathname);
}

function resolveResultUrl(href: string, pageUrl: string): string {
  const parsed = parseUrl(href, pageUrl);
  if (parsed === null) {
    return href;
  }

  if (isGoogleResultRedirect(href, parsed)) {
    const unwrapped = unwrapGoogleRedirectTarget(parsed);
    if (unwrapped !== null) {
      return unwrapped;
    }
  }
  if (URL_SCHEME_PATTERN.test(href)) {
    return href;
  }
  return parsed.toString();
}

function isGoogleResultRedirect(href: string, parsed: URL): boolean {
  if (!isHttpProtocol(parsed.protocol)) {
    return false;
  }
  const pathname = normalizePath(parsed.pathname);
  if (pathname === null || !GOOGLE_REDIRECT_PATHS.has(pathname)) {
    return false;
  }
  return isHostlessRelativeHref(href) || isGoogleHost(normalizeHostname(parsed.hostname));
}

function unwrapGoogleRedirectTarget(parsed: URL): string | null {
  for (const param of GOOGLE_REDIRECT_PARAMS) {
    const candidate = parsed.searchParams.get(param)?.trim() ?? "";
    if (isHttpAbsoluteUrl(candidate)) {
      return candidate;
    }
  }
  return null;
}

function isHttpAbsoluteUrl(candidate: string): boolean {
  if (!HTTP_ABSOLUTE_URL_PATTERN.test(candidate)) {
    return false;
  }
  const parsed = parseUrl(candidate);
  return parsed !== null && isHttpProtocol(parsed.protocol) && parsed.hostname !== "";
}

function isHttpProtocol(protocol: string): boolean {
  return protocol === "http:" || protocol === "https:";
}

function isHostlessRelativeHref(href: string): boolean {
  return !URL_SCHEME_PATTERN.test(href) && !href.startsWith("//");
}

function isGoogleHost(hostname: string): boolean {
  return GOOGLE_HOST_PATTERN.test(hostname);
}

function normalizeHostname(hostname: string): string {
  return hostname.toLowerCase().replace(/\.$/, "");
}

function normalizePath(pathname: string): string | null {
  const decoded = decodeUrlPath(pathname);
  if (decoded === null) {
    return null;
  }
  return decoded.toLowerCase().replace(/\/$/, "");
}
