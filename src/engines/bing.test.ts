import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vite-plus/test";
import { bingEngine } from "./bing.js";

const PAGE_URL = "https://www.bing.com/search?q=test";

function loadFixture(name: string): string {
  return readFileSync(fileURLToPath(new URL(`../fixtures/bing/${name}`, import.meta.url)), "utf8");
}

describe("bingEngine.parseResults", () => {
  it("extracts rank, title, url and snippet from organic rows in output order", () => {
    const results = bingEngine.parseResults(loadFixture("results.html"), PAGE_URL);

    expect(results).toHaveLength(5);
    expect(results[0]).toStrictEqual({
      rank: 1,
      url: "http://test.test",
      title: "How can I read a local text file? - Stack Overflow",
      snippet: "Yes, JavaScript can read local files with a File object.",
    });
    expect(results[1]).toStrictEqual({
      rank: 2,
      url: "https://example.test/second",
      title: "Second result title",
      snippet: "Second snippet via the caption div fallback.",
    });
    expect(results[2]).toStrictEqual({
      rank: 3,
      url: "https://example.test/third",
      title: "Third result title",
      snippet: "Third snippet via the bare paragraph fallback.",
    });
    expect(results[3]).toStrictEqual({
      rank: 4,
      url: "https://example.test/fourth",
      title: "Fourth result title",
      snippet: "Fourth result title is echoed in this structural fallback snippet.",
    });
  });

  it("omits the snippet property when the row has no snippet text", () => {
    const results = bingEngine.parseResults(loadFixture("results.html"), PAGE_URL);

    expect(results[4]).toStrictEqual({
      rank: 5,
      url: "https://example.test/fifth",
      title: "Fifth result title",
    });
  });

  it("excludes ad rows and nested carousel rows without shifting organic ranks", () => {
    const results = bingEngine.parseResults(loadFixture("ads.html"), PAGE_URL);

    expect(results).toStrictEqual([
      {
        rank: 1,
        url: "https://organic.test/one",
        title: "Organic one",
        snippet: "Organic snippet one.",
      },
      {
        rank: 2,
        url: "https://organic.test/two",
        title: "Organic two",
        snippet: "Organic snippet two.",
      },
    ]);
    expect(results.some((result) => result.url.startsWith("https://ads.test"))).toBe(false);
  });

  it("skips rows without a title anchor, with empty, hash or javascript hrefs, and rows without title text", () => {
    const results = bingEngine.parseResults(loadFixture("skipped-rows.html"), PAGE_URL);

    expect(results).toStrictEqual([
      {
        rank: 1,
        url: "https://ok.test/kept",
        title: "Kept row",
        snippet: "Kept snippet.",
      },
    ]);
  });

  it("unwraps ck/a click urls and keeps other hrefs untouched", () => {
    const results = bingEngine.parseResults(loadFixture("url-rules.html"), PAGE_URL);

    expect(results.map((result) => result.url)).toStrictEqual([
      "https://publisher.test/page",
      "https://www.bing.com/ck/a?u=zzzznota1",
      "https://www.bing.com/ck/a?u=a1abc[def]",
      "https://www.bing.com/ck/a?u=a1YWFhY",
      "https://publisher.test/page=",
      "https://www.bing.com/ck/a?u=a1bm90YXVybA",
      "https://www.bing.com/ck/a?u=a1ZnRwOi8vZmlsZXMudGVzdC9hcmNoaXZlLnRhcg",
      "https://direct.test/page",
      "https://publisher.test/page?q=1",
    ]);
    expect(results.map((result) => result.rank)).toStrictEqual([1, 2, 3, 4, 5, 6, 7, 8, 9]);
  });

  it.each`
    href                                                                            | scenario
    ${"https://www.bing.com/%63k/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl"}       | ${"an absolute percent-encoded /ck/a path"}
    ${"/%63k/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl"}                           | ${"a relative percent-encoded /ck/a path"}
    ${"https://www.bing.com/%63%6B%2F%61?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl"} | ${"a path with percent-encoded letters and slash"}
  `("unwraps Bing click URLs with $scenario", ({ href }) => {
    const html = `<ol id="b_results">
      <li class="b_algo"><h2><a href="${href}">Encoded wrapper</a></h2></li>
    </ol>`;

    expect(bingEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      { rank: 1, url: "https://publisher.test/page", title: "Encoded wrapper" },
    ]);
  });

  it.each`
    href                                                                      | scenario
    ${"https://www.bing.com/ck/%ZZ?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl"} | ${"malformed percent-encoding"}
    ${"https://www.bing.com/ck/%FF?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl"} | ${"an invalid UTF-8 percent sequence"}
    ${"https://example.test/%63k/a?u=a1aHR0cHM6Ly9wdWJsaXNoZXIudGVzdC9wYWdl"} | ${"a non-Bing host with an encoded /ck/a path"}
  `("keeps the original href untouched for $scenario", ({ href }) => {
    const html = `<ol id="b_results">
      <li class="b_algo"><h2><a href="${href}">Kept href</a></h2></li>
    </ol>`;

    expect(bingEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      { rank: 1, url: href, title: "Kept href" },
    ]);
  });

  it("normalizes U+0085 as whitespace and preserves U+FEFF in title and snippet", () => {
    const html = `<ol id="b_results">
      <li class="b_algo">
        <h2><a href="https://example.test/space">Alpha\u0085Beta\ufeffGamma</a></h2>
        <div class="b_caption"><p>One\u0085Two\ufeffThree</p></div>
      </li>
    </ol>`;

    expect(bingEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      {
        rank: 1,
        url: "https://example.test/space",
        title: "Alpha Beta\ufeffGamma",
        snippet: "One Two\ufeffThree",
      },
    ]);
  });

  it("falls back to the aria-label, title attribute and h2 text for titles", () => {
    const results = bingEngine.parseResults(loadFixture("title-fallbacks.html"), PAGE_URL);

    expect(results.map((result) => result.title)).toStrictEqual([
      "Aria label title",
      "Title attribute fallback",
      "Plain h2 text fallback",
    ]);
  });

  it("returns no results for pages whose text reports no results", () => {
    const results = bingEngine.parseResults(loadFixture("no-results.html"), PAGE_URL);

    expect(results).toStrictEqual([]);
  });

  it("detects a block-separated no-results marker even when a result row is present", () => {
    const results = bingEngine.parseResults(loadFixture("no-results-with-row.html"), PAGE_URL);

    expect(results).toStrictEqual([]);
  });

  it("keeps results when a no-results phrase relies on a whitespace-only inline node", () => {
    const html = `
      <main>There are no results<span> </span>for this search</main>
      <ol id="b_results">
        <li class="b_algo"><h2><a href="https://example.test/kept">Kept row</a></h2></li>
      </ol>
    `;

    expect(bingEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      { rank: 1, url: "https://example.test/kept", title: "Kept row" },
    ]);
  });

  it("parses rows when the no-results phrase appears only in inline scripts", () => {
    const results = bingEngine.parseResults(loadFixture("script-marker.html"), PAGE_URL);

    expect(results).toStrictEqual([
      {
        rank: 1,
        url: "https://script.test/row",
        title: "Script marker row",
        snippet: "Snippet survives the script marker.",
      },
    ]);
  });

  it("returns no results for a document without rows", () => {
    const results = bingEngine.parseResults("<html><body></body></html>", PAGE_URL);

    expect(results).toStrictEqual([]);
  });
});

describe("bingEngine.buildSearchUrl", () => {
  it("builds the default search url", () => {
    const url = bingEngine.buildSearchUrl("how to read a file in JS");

    expect(url).toBe("https://www.bing.com/search?q=how+to+read+a+file+in+JS");
  });

  it("percent-encodes query text", () => {
    const url = bingEngine.buildSearchUrl("vpn & firewall 検索");

    expect(url).toBe("https://www.bing.com/search?q=vpn+%26+firewall+%E6%A4%9C%E7%B4%A2");
  });

  it("extracts after and before operators into a filters parameter", () => {
    const url = bingEngine.buildSearchUrl("release notes after:2024-01-01 before:2024-02-01");

    expect(url).toBe(
      "https://www.bing.com/search?filters=ex1%3A%22ez5_19723_19754%22&q=release+notes",
    );
  });

  it("reads date operators case-insensitively and keeps the last of each kind", () => {
    const url = bingEngine.buildSearchUrl(
      "notes after:2023-12-01 AFTER:2024-01-01 Before:2024-02-01",
    );

    expect(url).toBe("https://www.bing.com/search?filters=ex1%3A%22ez5_19723_19754%22&q=notes");
  });

  it("drops a lone date operator without building a filter", () => {
    const url = bingEngine.buildSearchUrl("release notes after:2024-01-01");

    expect(url).toBe("https://www.bing.com/search?q=release+notes");
  });

  it("rejects an empty query", () => {
    expect(() => bingEngine.buildSearchUrl("")).toThrow("empty query built");
  });

  it("rejects a query that only consists of date operators", () => {
    expect(() => bingEngine.buildSearchUrl("after:2024-01-01 before:2024-02-01")).toThrow(
      "empty query built",
    );
  });

  it("keeps four-digit years below 0100 when building date filters", () => {
    const url = bingEngine.buildSearchUrl("notes after:0099-01-01 before:0099-01-02");

    expect(url).toBe("https://www.bing.com/search?filters=ex1%3A%22ez5_-683368_-683367%22&q=notes");
  });

  it("rejects an invalid calendar date pair", () => {
    expect(() => bingEngine.buildSearchUrl("notes after:2024-02-30 before:2024-03-01")).toThrow(
      "invalid date format",
    );
  });

  it("rejects a reversed date interval", () => {
    expect(() => bingEngine.buildSearchUrl("notes after:2024-03-01 before:2024-01-01")).toThrow(
      "start date must not be after end date",
    );
  });
});
