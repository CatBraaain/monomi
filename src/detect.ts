import { type CheerioAPI, load } from "cheerio";
import { normalizeWhitespace } from "./engines/common.js";
import type { EngineName } from "./engines/types.js";

export type ChallengeRule = EngineName | "cloudflare";

interface PageHtml {
  readonly html: string;
  readonly lowercasedHtml: string;
  readonly $: CheerioAPI;
}

export function isChallengePage(input: {
  readonly html: string;
  readonly url: string;
  readonly rules: readonly ChallengeRule[];
}): boolean {
  const pathname = new URL(input.url).pathname;
  return input.rules.some((rule) => hasChallengePath(pathname, rule)) || hasChallengeHtml(input);
}

export function hasChallengeHtml(input: {
  readonly html: string;
  readonly rules: readonly ChallengeRule[];
}): boolean {
  const lowercasedHtml = input.html.toLowerCase();
  const page = { html: input.html, lowercasedHtml, $: load(lowercasedHtml) };
  return input.rules.some((rule) => HTML_RULE_MATCHERS[rule](page));
}

const HTML_RULE_MATCHERS: Record<ChallengeRule, (page: PageHtml) => boolean> = {
  cloudflare: isCloudflareChallenge,
  google: isGoogleChallenge,
  duck: isDuckDuckGoChallenge,
  bing: isBingChallenge,
};

const DUCK_DUCK_GO_CAPTCHA_PATH_WORDS = ["anomaly", "captcha", "challenge"];
const BING_CAPTCHA_PATH_WORDS = ["turing", "captcha"];

function hasChallengePath(pathname: string, rule: ChallengeRule): boolean {
  switch (rule) {
    case "cloudflare":
      return false;
    case "google":
      return pathname.startsWith("/sorry/");
    case "duck":
      return DUCK_DUCK_GO_CAPTCHA_PATH_WORDS.some((word) => pathname.includes(word));
    case "bing":
      return BING_CAPTCHA_PATH_WORDS.some((word) => pathname.includes(word));
  }
}

const CLOUDFLARE_HTML_MARKERS = [
  'id="challenge-running"',
  'id="challenge-form"',
  'id="challenge-stage"',
  'id="challenge-error-text"',
  "<title>just a moment...</title>",
];

function isCloudflareChallenge(page: PageHtml): boolean {
  return CLOUDFLARE_HTML_MARKERS.some((marker) => page.lowercasedHtml.includes(marker));
}

const GOOGLE_CAPTCHA_SELECTORS = ["form#captcha-form", "body[onload*='captcha']"];

function isGoogleChallenge(page: PageHtml): boolean {
  return (
    hasElement(page.$, GOOGLE_CAPTCHA_SELECTORS) ||
    hasSorryForm(page.$) ||
    hasEnableJsRetryWithoutResults(page.lowercasedHtml)
  );
}

function hasSorryForm($: CheerioAPI): boolean {
  return $("form").is((_, form) => {
    const formHtml = $.html(form);
    return formHtml.startsWith('<form action="') && formHtml.includes("/sorry/");
  });
}

function hasEnableJsRetryWithoutResults(lowercasedHtml: string): boolean {
  const hasResultsMarker =
    lowercasedHtml.includes("tf2cxc") || lowercasedHtml.includes("data-hveid=");
  return lowercasedHtml.includes("httpservice/retry/enablejs") && !hasResultsMarker;
}

const DUCK_DUCK_GO_CAPTCHA_SELECTORS = [
  'form[action*="anomaly"]',
  'input[name="challenge"]',
  'div[id*="anomaly"]',
  'div[class*="captcha"]',
];

function isDuckDuckGoChallenge(page: PageHtml): boolean {
  return (
    hasElement(page.$, DUCK_DUCK_GO_CAPTCHA_SELECTORS) ||
    toPageText(page.html).includes("bots use duckduckgo")
  );
}

function toPageText(html: string): string {
  const $ = load(html);
  $("script, style").remove();
  return normalizeWhitespace($.root().text()).toLowerCase();
}

const BING_CAPTCHA_SELECTORS = ["div.captcha", "div.captcha_header"];

function isBingChallenge(page: PageHtml): boolean {
  return hasElement(page.$, BING_CAPTCHA_SELECTORS);
}

function hasElement($: CheerioAPI, selectors: readonly string[]): boolean {
  return selectors.some((selector) => $(selector).length > 0);
}
