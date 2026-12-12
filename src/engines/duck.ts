// This file ports the DuckDuckGo result parser and search URL builder from openserp
// (https://github.com/karust/openserp) at commit 0f9eefd2691b47e5e77a8251aa8256b36ce869b2.
// openserp is Copyright (c) 2023 Rustem Kamalov and is distributed under the MIT License.
import * as cheerio from "cheerio";
import type { CheerioAPI } from "cheerio";
import { decodeUrlPath, normalizeWhitespace, parseUrl } from "./common.js";
import type { Engine, SearchResult } from "./types.js";

type Selection = ReturnType<CheerioAPI>;

const SELECTORS = {
  noResults: [
    "div[class*='no-results']",
    "[data-testid='no-results']",
    "div[data-result='no-results']",
  ],
  results: [
    "article[data-testid='result'], article[data-testid='ad'], div[data-testid='result'], div[data-testid='ad']",
    "article[data-testid='result']",
    "article[data-testid='ad']",
    "div[data-testid='result']",
    "div[data-testid='ad']",
    "li[data-layout='organic'], li[data-layout='ad']",
    "li[data-layout='organic']",
    "li[data-layout='ad']",
    "div.result",
  ],
  title: ["h2", ".result__title", ".result__a"],
  desc: ["div[data-result='snippet']", ".result__snippet", ".result__body"],
  link: ["a[data-testid='result-title-a']", "a.result__a", "h2 a", "h3 a"],
  adBadge: [
    "article[data-testid='ad']",
    "li[data-layout='ad']",
    "div[data-testid='ad']",
    "[data-testid='ad-badge']",
    ".ad-badge",
    ".result--ad",
  ],
};

const AD_CLICK_PATH = "/y.js";
const REDIRECT_PATH = "/l/";
const JAVASCRIPT_PREFIX = "javascript:";

export const duckEngine: Engine = {
  name: "duck",
  buildSearchUrl(query) {
    if (query === "") {
      throw new Error("empty query");
    }
    const params = new URLSearchParams({ ia: "web", q: query, t: "h" });
    return `https://duckduckgo.com/?${params.toString()}`;
  },

  parseResults(html, pageUrl) {
    const $ = cheerio.load(html);
    if (SELECTORS.noResults.some((selector) => $(selector).length > 0)) {
      return [];
    }

    const resultSelector = firstMatchingSelector($, SELECTORS.results);
    if (resultSelector === null) {
      return [];
    }

    const results: SearchResult[] = [];
    for (const row of $(resultSelector).toArray()) {
      const item = $(row);
      const href = extractHref(item);
      if (href === "" || href === "#" || href.startsWith(JAVASCRIPT_PREFIX)) {
        continue;
      }

      const title = firstText(item, SELECTORS.title);
      if (title === "") {
        continue;
      }

      const isAd = hasAdMarker(item) || isAdClickUrl(href);
      if (isAd) {
        continue;
      }

      const snippet = firstText(item, SELECTORS.desc);
      const result: SearchResult = {
        rank: results.length + 1,
        title,
        url: unwrapRedirectUrl(href, pageUrl),
      };
      if (snippet !== "") {
        result.snippet = snippet;
      }
      results.push(result);
    }
    return results;
  },
};

function firstMatchingSelector($: CheerioAPI, selectors: string[]): string | null {
  for (const selector of selectors) {
    if ($(selector).length > 0) {
      return selector;
    }
  }
  return null;
}

function firstText(item: Selection, selectors: string[]): string {
  for (const selector of selectors) {
    const tag = item.find(selector).first();
    if (tag.length > 0) {
      const text = normalizeWhitespace(tag.text());
      if (text !== "") {
        return text;
      }
    }
  }
  return "";
}

function extractHref(item: Selection): string {
  for (const selector of SELECTORS.link) {
    const tag = item.find(selector).first();
    if (tag.length === 0) {
      continue;
    }
    const href = tag.attr("href");
    if (href !== undefined && href !== "") {
      return href.trim();
    }
  }
  return "";
}

function hasAdMarker(item: Selection): boolean {
  return SELECTORS.adBadge.some((selector) => item.is(selector) || item.find(selector).length > 0);
}

function isAdClickUrl(href: string): boolean {
  const parsed = parseUrl(href, "https://duckduckgo.com");
  return (
    parsed !== null &&
    isDuckHostname(parsed.hostname.toLowerCase()) &&
    decodeUrlPath(parsed.pathname) === AD_CLICK_PATH
  );
}

function unwrapRedirectUrl(href: string, pageUrl: string): string {
  const parsed = parseUrl(href, pageUrl);
  if (parsed === null) {
    return href;
  }
  return getRedirectTarget(parsed) ?? href;
}

function getRedirectTarget(parsed: URL): string | null {
  if (
    !isDuckHostname(parsed.hostname.toLowerCase()) ||
    decodeUrlPath(parsed.pathname) !== REDIRECT_PATH
  ) {
    return null;
  }
  const target = parsed.searchParams.get("uddg");
  return target === null || target === "" ? null : target;
}

function isDuckHostname(hostname: string): boolean {
  return hostname === "duckduckgo.com" || hostname.endsWith(".duckduckgo.com");
}
