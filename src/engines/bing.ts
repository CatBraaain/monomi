// This file ports the Bing result parser and search URL builder from openserp
// (https://github.com/karust/openserp) at commit 0f9eefd2691b47e5e77a8251aa8256b36ce869b2.
// openserp is Copyright (c) 2023 Rustem Kamalov and is distributed under the MIT License.
import * as cheerio from "cheerio";
import type { CheerioAPI } from "cheerio";
import { decodeUrlPath, normalizeWhitespace, parseUrl } from "./common.js";
import type { Engine, SearchResult } from "./types.js";

type Selection = ReturnType<CheerioAPI>;

const SELECTORS = {
  results: "#b_results > li.b_algo:not(.b_ad):has(h2 a)",
  title: "h2 a",
  titleFallbacks: ["h2", "a[aria-label]"],
  descPrimary: "div.b_caption p",
  descFallback: "div.b_caption div",
  descAny: "p",
};

const NO_RESULTS_MARKERS = ["there are no results for", "no results found for"];
const BLOCK_BOUNDARY_TAGS = new Set([
  "p",
  "br",
  "li",
  "tr",
  "pre",
  "h1",
  "h2",
  "h3",
  "h4",
  "h5",
  "h6",
  "blockquote",
]);
const LEADING_ASCII_WHITESPACE = /^[ \t\n\r\f\v]/;
const TRAILING_ASCII_WHITESPACE = /[ \t\n\r\f\v]$/;
const INVISIBLE_FORMAT_CHARS = /[\u00ad\u200b\u2060\ufeff]/g;

const BING_CLICK_PATH = "/ck/a";
const BING_CLICK_TOKEN_PREFIX = "a1";
const RAW_BASE64URL_PATTERN = /^[A-Za-z0-9_-]*$/;
const SECONDS_PER_DAY = 86_400;
const DATE_OPERATOR_PATTERN = /\b(after|before):(\d{4}-\d{2}-\d{2})\b/gi;

export const bingEngine: Engine = {
  name: "bing",

  buildSearchUrl(query) {
    const { text, dateInterval } = normalizeBingQueryText(query);
    if (text === "") {
      throw new Error("empty query built");
    }

    const params = new URLSearchParams();
    if (dateInterval !== "") {
      params.set("filters", buildBingDateFilter(dateInterval));
    }
    params.set("q", text);
    return `https://www.bing.com/search?${params.toString()}`;
  },

  parseResults(html, pageUrl) {
    const $ = cheerio.load(html);
    if (isNoResultsDocument($)) {
      return [];
    }

    const results: SearchResult[] = [];
    for (const row of $(SELECTORS.results).toArray()) {
      const item = $(row);
      const titleTag = item.find(SELECTORS.title).first();
      if (titleTag.length === 0) {
        continue;
      }

      const href = (titleTag.attr("href") ?? "").trim();
      if (href === "" || href === "#" || href.startsWith("javascript:")) {
        continue;
      }

      const title = extractBingTitle(item, titleTag);
      if (title === "") {
        continue;
      }

      const snippet = extractBingSnippet(item, title);
      const result: SearchResult = {
        rank: results.length + 1,
        url: unwrapBingResultUrl(href, pageUrl),
        title,
      };
      if (snippet !== "") {
        result.snippet = snippet;
      }
      results.push(result);
    }
    return results;
  },
};

function isNoResultsDocument($: CheerioAPI): boolean {
  const chunks: string[] = [];
  for (const node of $.root()) {
    appendBlockAwareText(node, chunks);
  }
  const text = normalizeWhitespace(
    chunks.join("").replace(INVISIBLE_FORMAT_CHARS, ""),
  ).toLowerCase();
  return NO_RESULTS_MARKERS.some((marker) => text.includes(marker));
}

function appendBlockAwareText(node: Selection[number], chunks: string[]): void {
  if (node.type === "text") {
    const text = normalizeWhitespace(node.data);
    if (text === "") {
      return;
    }
    const leadingSpace = LEADING_ASCII_WHITESPACE.test(node.data) ? " " : "";
    const trailingSpace = TRAILING_ASCII_WHITESPACE.test(node.data) ? " " : "";
    chunks.push(leadingSpace, text, trailingSpace);
    return;
  }

  if (node.type === "script" || node.type === "style" || !("children" in node)) {
    return;
  }
  const isBlock = node.type === "tag" && BLOCK_BOUNDARY_TAGS.has(node.name);
  if (isBlock) {
    chunks.push(" ");
  }
  for (const child of node.children) {
    appendBlockAwareText(child, chunks);
  }
  if (isBlock) {
    chunks.push(" ");
  }
}

function extractBingTitle(item: Selection, titleTag: Selection): string {
  const attributeTitle = firstNonEmptyAttr(titleTag, "aria-label", "title");
  if (attributeTitle !== "") {
    return attributeTitle;
  }
  const textTitle = normalizeWhitespace(titleTag.text());
  if (textTitle !== "") {
    return textTitle;
  }
  for (const selector of SELECTORS.titleFallbacks) {
    const tag = item.find(selector).first();
    if (tag.length === 0) {
      continue;
    }
    const fallbackText = normalizeWhitespace(tag.text());
    if (fallbackText !== "") {
      return fallbackText;
    }
    const fallbackAttr = firstNonEmptyAttr(tag, "aria-label", "title");
    if (fallbackAttr !== "") {
      return fallbackAttr;
    }
  }
  return "";
}

function extractBingSnippet(item: Selection, title: string): string {
  for (const selector of [SELECTORS.descPrimary, SELECTORS.descFallback, SELECTORS.descAny]) {
    const tag = item.find(selector).first();
    if (tag.length === 0) {
      continue;
    }
    const text = normalizeWhitespace(tag.text());
    if (text !== "") {
      return text;
    }
  }
  return normalizeWhitespace(item.text().replace(title, ""));
}

function firstNonEmptyAttr(item: Selection, ...attrs: string[]): string {
  for (const attr of attrs) {
    const value = item.attr(attr);
    if (value === undefined) {
      continue;
    }
    const normalized = normalizeWhitespace(value);
    if (normalized !== "") {
      return normalized;
    }
  }
  return "";
}

function unwrapBingResultUrl(href: string, pageUrl: string): string {
  const wrapper = parseHref(href, pageUrl);
  if (wrapper === null || !isBingClickUrl(wrapper)) {
    return href;
  }

  const token = wrapper.searchParams.get("u") ?? "";
  if (!token.startsWith(BING_CLICK_TOKEN_PREFIX)) {
    return href;
  }
  const encoded = token.slice(BING_CLICK_TOKEN_PREFIX.length).replace(/=+$/, "");
  if (!RAW_BASE64URL_PATTERN.test(encoded) || encoded.length % 4 === 1) {
    return href;
  }

  const publisher = Buffer.from(encoded, "base64url").toString("utf8").trim();
  const target = parseUrl(publisher);
  if (target === null) {
    return href;
  }
  const isHttp = target.protocol === "http:" || target.protocol === "https:";
  if (!isHttp || target.hostname === "") {
    return href;
  }
  return publisher;
}

function parseHref(href: string, pageUrl: string): URL | null {
  return parseUrl(href) ?? parseUrl(href, pageUrl);
}

function isBingClickUrl(url: URL): boolean {
  return (
    decodeUrlPath(url.pathname) === BING_CLICK_PATH &&
    (url.hostname === "" || isBingHost(url.hostname))
  );
}

function isBingHost(hostname: string): boolean {
  const host = hostname.toLowerCase().replace(/\.$/, "");
  return host === "bing.com" || host.endsWith(".bing.com");
}

function normalizeBingQueryText(query: string): { text: string; dateInterval: string } {
  const matches = [...query.matchAll(DATE_OPERATOR_PATTERN)];
  if (matches.length === 0) {
    return { text: query, dateInterval: "" };
  }

  let after = "";
  let before = "";
  for (const match of matches) {
    const date = match[2].replaceAll("-", "");
    if (match[1].toLowerCase() === "after") {
      after = date;
    } else {
      before = date;
    }
  }

  const cleaned = normalizeWhitespace(query.replaceAll(DATE_OPERATOR_PATTERN, ""));
  if (after === "" || before === "") {
    return { text: cleaned, dateInterval: "" };
  }
  return { text: cleaned, dateInterval: `${after}..${before}` };
}

function buildBingDateFilter(dateInterval: string): string {
  const [startDateText, endDateText] = dateInterval.split("..");
  if (startDateText === undefined || endDateText === undefined) {
    throw new Error("incorrect date interval provided, expected format: YYYYMMDD..YYYYMMDD");
  }
  const startDay = utcDayNumber(startDateText);
  const endDay = utcDayNumber(endDateText);
  if (startDay > endDay) {
    throw new Error("start date must not be after end date");
  }
  return `ex1:"ez5_${startDay}_${endDay}"`;
}

function utcDayNumber(dateText: string): number {
  const year = Number(dateText.slice(0, 4));
  const month = Number(dateText.slice(4, 6));
  const day = Number(dateText.slice(6, 8));
  const date = new Date(0);
  date.setUTCFullYear(year, month - 1, day);
  date.setUTCHours(0, 0, 0, 0);
  const isCalendarDate =
    date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day;
  if (!isCalendarDate) {
    throw new Error("invalid date format, expected YYYYMMDD");
  }
  return Math.trunc(date.getTime() / 1000 / SECONDS_PER_DAY);
}
