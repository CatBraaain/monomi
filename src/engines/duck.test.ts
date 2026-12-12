import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vite-plus/test";
import { duckEngine } from "./duck.js";

const PAGE_URL = "https://duckduckgo.com/?q=test&ia=web";

function loadFixture(name: string): string {
  return readFileSync(fileURLToPath(new URL(`../fixtures/duck/${name}`, import.meta.url)), "utf8");
}

describe("duckEngine.parseResults", () => {
  it("extracts rank, title, url and snippet from organic rows in output order", () => {
    const results = duckEngine.parseResults(loadFixture("results.html"), PAGE_URL);

    expect(results).toHaveLength(3);
    expect(results[0]).toStrictEqual({
      rank: 1,
      url: "https://example.test/one",
      title: "First & leading result",
      snippet: "First snippet with extra spaces.",
    });
    expect(results[1]).toStrictEqual({
      rank: 2,
      url: "https://example.test/two",
      title: "Second result",
      snippet: "Second snippet.",
    });
    expect(results[2]).toStrictEqual({
      rank: 3,
      url: "https://example.test/three",
      title: "Third result",
    });
  });

  it("omits the snippet property when the row has no snippet element", () => {
    const results = duckEngine.parseResults(loadFixture("results.html"), PAGE_URL);

    expect(results[2]).not.toHaveProperty("snippet");
  });

  it("skips rows with javascript, hash or missing href and rows without a title", () => {
    const results = duckEngine.parseResults(loadFixture("skipped-rows.html"), PAGE_URL);

    expect(results).toHaveLength(1);
    expect(results[0]).toStrictEqual({
      rank: 1,
      url: "/relative/target",
      title: "Relative href kept as-is",
      snippet: "Non-redirect relative href is kept unchanged.",
    });
  });

  it("drops ad rows marked by an ad badge or a y.js click-tracking link", () => {
    const results = duckEngine.parseResults(loadFixture("ads.html"), PAGE_URL);

    expect(results).toHaveLength(2);
    expect(results[0]).toStrictEqual({
      rank: 1,
      url: "https://example.test/organic-one",
      title: "Organic after ads one",
      snippet: "Organic snippet one.",
    });
    expect(results[1]).toStrictEqual({
      rank: 2,
      url: "https://example.test/organic-two",
      title: "Organic after ads two",
      snippet: "Organic snippet two.",
    });
  });

  it("drops ad rows with a percent-encoded y.js click path", () => {
    const html = `<article data-testid="result">
      <h2><a href="https://duckduckgo.com/%79.js?ad_domain=ads.test">Unmarked ad</a></h2>
    </article>`;

    expect(duckEngine.parseResults(html, PAGE_URL)).toStrictEqual([]);
  });

  it("unwraps duckduckgo.com/l/?uddg redirects and keeps other hrefs unchanged", () => {
    const results = duckEngine.parseResults(loadFixture("redirect-links.html"), PAGE_URL);

    expect(results[0]?.url).toBe("https://example.test/target?id=42");
    expect(results[1]?.url).toBe("https://example.test/relative-target");
    expect(results[2]?.url).toBe("https://example.test/direct");
  });

  it("unwraps redirects with a percent-encoded l path", () => {
    const html = `<article data-testid="result">
      <h2><a href="/%6C%2F?uddg=https%3A%2F%2Fexample.test%2Ftarget">Wrapped result</a></h2>
    </article>`;

    expect(duckEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      { rank: 1, url: "https://example.test/target", title: "Wrapped result" },
    ]);
  });

  it.each`
    path
    ${"/l/%ZZ"}
    ${"/l/%FF"}
  `("keeps the original redirect URL when the path $path cannot be decoded", ({ path }) => {
    const href = `https://duckduckgo.com${path}?uddg=https%3A%2F%2Fexample.test%2Ftarget`;
    const html = `<article data-testid="result">
      <h2><a href="${href}">Result with an undecodable path</a></h2>
    </article>`;

    expect(duckEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      { rank: 1, url: href, title: "Result with an undecodable path" },
    ]);
  });

  it("normalizes U+0085 as whitespace and preserves U+FEFF in title and snippet", () => {
    const html = `<article data-testid="result">
      <h2><a href="https://example.test/space">Alpha\u0085Beta\ufeffGamma</a></h2>
      <div data-result="snippet">One\u0085Two\ufeffThree</div>
    </article>`;

    expect(duckEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      {
        rank: 1,
        url: "https://example.test/space",
        title: "Alpha Beta\ufeffGamma",
        snippet: "One Two\ufeffThree",
      },
    ]);
  });

  it("falls back to the legacy div.result selectors when no data-testid card exists", () => {
    const results = duckEngine.parseResults(loadFixture("legacy-results.html"), PAGE_URL);

    expect(results).toHaveLength(2);
    expect(results[0]).toStrictEqual({
      rank: 1,
      url: "https://legacy.test/one",
      title: "Legacy first",
      snippet: "Legacy snippet one.",
    });
    expect(results[1]).toStrictEqual({
      rank: 2,
      url: "https://legacy.test/two",
      title: "Legacy second",
      snippet: "Legacy snippet two.",
    });
  });

  it("returns an empty array when a no-results marker coexists with result cards", () => {
    const results = duckEngine.parseResults(loadFixture("no-results-with-card.html"), PAGE_URL);

    expect(results).toStrictEqual([]);
  });

  it("returns an empty array when the page has no result elements", () => {
    const results = duckEngine.parseResults(loadFixture("no-results.html"), PAGE_URL);

    expect(results).toStrictEqual([]);
  });

  it("returns an empty array for a captcha page, whose detection happens before parsing", () => {
    const results = duckEngine.parseResults(loadFixture("captcha.html"), PAGE_URL);

    expect(results).toStrictEqual([]);
  });
});

describe("duckEngine.buildSearchUrl", () => {
  it("builds the openserp default search URL", () => {
    expect(duckEngine.buildSearchUrl("weather tokyo")).toBe(
      "https://duckduckgo.com/?ia=web&q=weather+tokyo&t=h",
    );
  });

  it("encodes spaces and reserved characters in the query", () => {
    expect(duckEngine.buildSearchUrl("rust & borrow")).toBe(
      "https://duckduckgo.com/?ia=web&q=rust+%26+borrow&t=h",
    );
    expect(duckEngine.buildSearchUrl("型システム type")).toBe(
      "https://duckduckgo.com/?ia=web&q=%E5%9E%8B%E3%82%B7%E3%82%B9%E3%83%86%E3%83%A0+type&t=h",
    );
  });

  it("throws on an empty query", () => {
    expect(() => duckEngine.buildSearchUrl("")).toThrow("empty query");
  });
});
