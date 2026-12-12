import { readFileSync } from "node:fs";
import { describe, expect, it } from "vite-plus/test";
import { type ChallengeRule, hasChallengeHtml, isChallengePage } from "./detect.js";

const ALL_RULES: readonly ChallengeRule[] = ["cloudflare", "google", "duck", "bing"];
const NEUTRAL_URL = "https://example.com/page";

function loadFixture(name: string): string {
  return readFileSync(new URL(`./fixtures/detect/${name}.html`, import.meta.url), "utf8");
}

function detect(html: string, url: string, rules: readonly ChallengeRule[]): boolean {
  return isChallengePage({ html, url, rules });
}

describe("isChallengePage", () => {
  it("does not detect a normal page with any rule", () => {
    const html = loadFixture("normal");
    const url = "https://example.com/article?q=captcha&mode=challenge";

    expect(detect(html, url, ALL_RULES)).toBe(false);
  });

  describe("cloudflare rule", () => {
    it("detects a Cloudflare interstitial", () => {
      expect(detect(loadFixture("cloudflare"), NEUTRAL_URL, ["cloudflare"])).toBe(true);
    });

    it.each`
      html                                    | scenario
      ${'<div id="challenge-running"></div>'} | ${"id challenge-running"}
      ${'<div id="challenge-form"></div>'}    | ${"id challenge-form"}
      ${'<div id="challenge-stage"></div>'}   | ${"id challenge-stage"}
      ${'<p id="challenge-error-text"></p>'}  | ${"id challenge-error-text"}
      ${"<title>Just a moment...</title>"}    | ${"the Just a moment title"}
    `("detects HTML that contains $scenario", ({ html }) => {
      expect(detect(html, NEUTRAL_URL, ["cloudflare"])).toBe(true);
    });
  });

  describe("google rule", () => {
    it.each`
      name                   | scenario
      ${"google-captcha"}    | ${"a Google captcha page"}
      ${"google-soft-block"} | ${"a Google soft block page"}
    `("detects $scenario", ({ name }) => {
      expect(detect(loadFixture(name), NEUTRAL_URL, ["google"])).toBe(true);
    });

    it.each`
      url                                     | scenario
      ${"https://www.google.com/sorry/index"} | ${"a path that starts with /sorry/"}
      ${"https://www.google.com/sorry/"}      | ${"the /sorry/ path itself"}
    `("detects $scenario even when the HTML has no marker", ({ url }) => {
      expect(detect("", url, ["google"])).toBe(true);
    });

    it.each`
      html                                                                                  | scenario
      ${'<form id="captcha-form"></form>'}                                                  | ${"a form#captcha-form element"}
      ${'<form id="captcha-form" action="/sorry/index"></form>'}                            | ${"a form#captcha-form element with additional attributes"}
      ${'<form method="post" id="captcha-form" action="/index"></form>'}                    | ${"a form#captcha-form element whose id is not the first attribute"}
      ${'<form action="/sorry/index" method="post"></form>'}                                | ${'a form that starts with <form action=" and contains /sorry/'}
      ${"<body onload=\"document.getElementById('captcha').focus()\"></body>"}              | ${"a body whose onload value contains captcha"}
      ${'<noscript><iframe src="/httpservice/retry/enablejs?sei=abc"></iframe></noscript>'} | ${"the enablejs retry marker"}
    `("detects HTML that contains $scenario", ({ html }) => {
      expect(detect(html, NEUTRAL_URL, ["google"])).toBe(true);
    });

    it.each`
      html                                                            | scenario
      ${'<div id="captcha-form"></div>'}                              | ${"a non-form element with id captcha-form"}
      ${'<p>&lt;form id="captcha-form"&gt;</p>'}                      | ${"escaped captcha-form markup in page text"}
      ${"<script>const tag = '<form id=\"captcha-form\">';</script>"} | ${"a captcha-form string inside a script element"}
      ${"<div data-html='<form id=\"captcha-form\">'></div>"}         | ${"a captcha-form string inside an attribute"}
      ${'<!-- <form id="captcha-form"></form> -->'}                   | ${"a captcha-form tag inside an HTML comment"}
    `("does not detect $scenario as a form#captcha-form element", ({ html }) => {
      expect(detect(html, NEUTRAL_URL, ["google"])).toBe(false);
    });

    it("does not detect a query string that contains /sorry/", () => {
      expect(detect("", "https://www.google.com/search?q=/sorry/", ["google"])).toBe(false);
    });

    it("does not detect a form whose action is not the first attribute", () => {
      const html = '<form method="post" action="/sorry/index"></form>';
      expect(detect(html, NEUTRAL_URL, ["google"])).toBe(false);
    });

    it.each`
      resultsMarker                   | scenario
      ${'<div class="tF2Cxc"></div>'} | ${"tF2Cxc"}
      ${'<div data-hveid="1"></div>'} | ${"data-hveid="}
    `(
      "does not detect the enablejs retry marker when the HTML also has $scenario",
      ({ resultsMarker }) => {
        const html = `${resultsMarker}<iframe src="/httpservice/retry/enablejs">`;
        expect(detect(html, NEUTRAL_URL, ["google"])).toBe(false);
      },
    );
  });

  describe("duckduckgo rule", () => {
    it("detects a DuckDuckGo anomaly page", () => {
      expect(detect(loadFixture("duck-anomaly"), NEUTRAL_URL, ["duck"])).toBe(true);
    });

    it.each`
      html                                                | scenario
      ${'<form action="/anomaly.js"></form>'}             | ${"a form whose action contains anomaly"}
      ${'<input name="challenge">'}                       | ${"an input named challenge"}
      ${'<div id="anomaly-modal"></div>'}                 | ${"a div whose id contains anomaly"}
      ${'<div class="captcha-box"></div>'}                | ${"a div whose class contains captcha"}
      ${"<p>Unfortunately, bots use DuckDuckGo too.</p>"} | ${"the bots use duckduckgo text"}
    `("detects a page with $scenario", ({ html }) => {
      expect(detect(html, NEUTRAL_URL, ["duck"])).toBe(true);
    });

    it.each`
      url                                    | scenario
      ${"https://duckduckgo.com/anomaly.js"} | ${"anomaly"}
      ${"https://duckduckgo.com/captcha"}    | ${"captcha"}
      ${"https://duckduckgo.com/challenge"}  | ${"challenge"}
    `("detects a path that contains $scenario", ({ url }) => {
      expect(detect("", url, ["duck"])).toBe(true);
    });

    it.each`
      html                                        | scenario
      ${"<p><b>bots</b> use DuckDuckGo too.</p>"} | ${"inline tags"}
      ${"<p>bots\n   use\tDuckDuckGo too.</p>"}   | ${"whitespace"}
    `("detects the challenge text across $scenario", ({ html }) => {
      expect(detect(html, NEUTRAL_URL, ["duck"])).toBe(true);
    });

    it.each`
      html                                                                 | location
      ${"<script>const message = 'bots use DuckDuckGo too';</script>"}     | ${"a script"}
      ${"<style>/* bots use DuckDuckGo too */ .a { color: red; }</style>"} | ${"a style element"}
      ${'<p title="bots use DuckDuckGo">Ordinary content</p>'}             | ${"an attribute"}
    `("does not detect challenge text inside $location", ({ html }) => {
      expect(detect(html, NEUTRAL_URL, ["duck"])).toBe(false);
    });
  });

  describe("bing rule", () => {
    it("detects a Bing captcha page", () => {
      expect(detect(loadFixture("bing-captcha"), NEUTRAL_URL, ["bing"])).toBe(true);
    });

    it.each`
      html                                    | scenario
      ${'<div class="captcha"></div>'}        | ${"a div.captcha element"}
      ${'<div class="captcha_header"></div>'} | ${"a div.captcha_header element"}
    `("detects a page with $scenario", ({ html }) => {
      expect(detect(html, NEUTRAL_URL, ["bing"])).toBe(true);
    });

    it.each`
      url                               | scenario
      ${"https://www.bing.com/turing"}  | ${"turing"}
      ${"https://www.bing.com/captcha"} | ${"captcha"}
    `("detects a path that contains $scenario", ({ url }) => {
      expect(detect("", url, ["bing"])).toBe(true);
    });
  });

  describe("matching rules", () => {
    it.each`
      html                                                 | rule            | scenario
      ${'<DIV ID="CHALLENGE-FORM"></DIV>'}                 | ${"cloudflare"} | ${"a Cloudflare marker"}
      ${"<TITLE>JUST A MOMENT...</TITLE>"}                 | ${"cloudflare"} | ${"the Just a moment title"}
      ${'<FORM ID="CAPTCHA-FORM"></FORM>'}                 | ${"google"}     | ${"a form#captcha-form element"}
      ${'<FORM ID="CAPTCHA-FORM" ACTION="/INDEX"></FORM>'} | ${"google"}     | ${"a form#captcha-form element with attributes"}
      ${'<FORM ACTION="/SORRY/INDEX"></FORM>'}             | ${"google"}     | ${'a form that starts with <form action=" and contains /sorry/'}
      ${'<BODY ONLOAD="solveCAPTCHA()"></BODY>'}           | ${"google"}     | ${"a body whose onload value contains captcha"}
      ${'<INPUT NAME="CHALLENGE">'}                        | ${"duck"}       | ${"an input named challenge"}
      ${"<P>BOTS USE DUCKDUCKGO TOO</P>"}                  | ${"duck"}       | ${"the bots use duckduckgo text"}
      ${'<DIV CLASS="CAPTCHA"></DIV>'}                     | ${"bing"}       | ${"a div.captcha element"}
    `("matches $scenario in upper-case HTML with the $rule rule", ({ html, rule }) => {
      expect(detect(html, NEUTRAL_URL, [rule])).toBe(true);
    });

    it("matches string markers inside script elements", () => {
      const html = "<script>const marker = 'id=\"challenge-form\"';</script>";
      expect(detect(html, NEUTRAL_URL, ["cloudflare"])).toBe(true);
    });

    it.each`
      html                                            | url                              | rule
      ${"<title>Just a moment...</title>"}            | ${NEUTRAL_URL}                   | ${"cloudflare"}
      ${'<iframe src="/httpservice/retry/enablejs">'} | ${NEUTRAL_URL}                   | ${"google"}
      ${'<input name="challenge">'}                   | ${NEUTRAL_URL}                   | ${"duck"}
      ${""}                                           | ${"https://www.bing.com/turing"} | ${"bing"}
    `("detects $rule-specific signals with the $rule rule alone", ({ html, url, rule }) => {
      const otherRules = ALL_RULES.filter((candidate) => candidate !== rule);

      expect(detect(html, url, [rule])).toBe(true);
      expect(detect(html, url, otherRules)).toBe(false);
    });

    it("does not detect anything without rules", () => {
      expect(detect(loadFixture("cloudflare"), NEUTRAL_URL, [])).toBe(false);
    });
  });
});

describe("hasChallengeHtml", () => {
  const rules = ["cloudflare", "google"] as const;

  it("ignores a challenge URL when the fetched HTML is normal", () => {
    const html = loadFixture("normal");
    const url = "https://example.com/sorry/about-the-outage";

    expect(hasChallengeHtml({ html, rules })).toBe(false);
    expect(isChallengePage({ html, url, rules })).toBe(true);
  });

  it.each`
    fixture             | rule
    ${"cloudflare"}     | ${"Cloudflare"}
    ${"google-captcha"} | ${"Google"}
  `("detects $rule challenge HTML during fetch", ({ fixture }) => {
    expect(hasChallengeHtml({ html: loadFixture(fixture), rules })).toBe(true);
  });
});
