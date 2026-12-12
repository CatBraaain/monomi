import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vite-plus/test";
import { googleEngine } from "./google.js";

const PAGE_URL = "https://www.google.com/search?q=test&hl=ja";

function loadFixture(name: string): string {
  return readFileSync(
    fileURLToPath(new URL(`../fixtures/google/${name}`, import.meta.url)),
    "utf8",
  );
}

describe("googleEngine.parseResults", () => {
  it("extracts rank, title, url and snippet from organic rows in output order", () => {
    const results = googleEngine.parseResults(loadFixture("results.html"), PAGE_URL);

    expect(results).toHaveLength(4);
    expect(results[0]).toStrictEqual({
      rank: 1,
      url: "http://test.test",
      title: "First   result\n                  title",
      snippet: "First snippet   with extra\n              spaces and markup.",
    });
    expect(results[1]).toStrictEqual({
      rank: 2,
      url: "https://example.test/second",
      title: "Second result title",
      snippet: "Second snippet via VwiC3b fallback.",
    });
    expect(results[2]).toStrictEqual({
      rank: 3,
      url: "https://example.test/third",
      title: "Third result title",
      snippet: "Third snippet via structural fallback.",
    });
    expect(results[3]).toStrictEqual({
      rank: 4,
      url: "https://example.test/fourth",
      title: "Fourth result title",
    });
  });

  it("uses the primary, fallback and structural description selectors in order", () => {
    const results = googleEngine.parseResults(loadFixture("results.html"), PAGE_URL);

    expect(results[0]?.snippet).toBe(
      "First snippet   with extra\n              spaces and markup.",
    );
    expect(results[1]?.snippet).toBe("Second snippet via VwiC3b fallback.");
    expect(results[2]?.snippet).toBe("Third snippet via structural fallback.");
    expect(results[3]).not.toHaveProperty("snippet");
  });

  it("omits the title property when the h3 has no text", () => {
    const results = googleEngine.parseResults(loadFixture("ads-and-invalid.html"), PAGE_URL);
    const emptyTitle = results.find((result) => result.url === "https://plain.test/empty");

    expect(emptyTitle).toStrictEqual({
      rank: 2,
      url: "https://plain.test/empty",
      snippet: "Snippet without title.",
    });
  });

  it("excludes ad rows and does not shift ranks of remaining rows", () => {
    const results = googleEngine.parseResults(loadFixture("ads-and-invalid.html"), PAGE_URL);

    expect(results.map((result) => result.url)).toStrictEqual([
      "https://plain.test/ok",
      "https://plain.test/empty",
    ]);
    expect(results.map((result) => result.rank)).toStrictEqual([1, 2]);
    expect(results.some((result) => result.url.startsWith("https://ads.test"))).toBe(false);
  });

  it("skips rows without an h3 title, with a missing href and with a hash href", () => {
    const results = googleEngine.parseResults(loadFixture("ads-and-invalid.html"), PAGE_URL);

    expect(results.some((result) => result.url === "https://none.test/row")).toBe(false);
    expect(results.some((result) => result.url === "#")).toBe(false);
    expect(results).toHaveLength(2);
  });

  it("falls back to the broad selector when no tF2Cxc rows exist", () => {
    const results = googleEngine.parseResults(loadFixture("broad-results.html"), PAGE_URL);

    expect(results).toStrictEqual([
      {
        rank: 1,
        url: "https://broad.test/one",
        title: "Broad first",
        snippet: "Broad snippet one.",
      },
      {
        rank: 2,
        url: "https://broad.test/two",
        title: "Broad second",
        snippet: "Broad snippet two.",
      },
    ]);
  });

  it("does not fall back to broad rows when a tF2Cxc row has no h3", () => {
    const html = `
      <div class="tF2Cxc">Primary row without a title</div>
      <div data-hveid="1" data-ved="1"><a href="https://broad.test/one"><h3>Broad row</h3></a></div>
    `;

    expect(googleEngine.parseResults(html, PAGE_URL)).toStrictEqual([]);
  });

  it("selects only the innermost tF2Cxc containers without leaking outer titles or snippets", () => {
    const results = googleEngine.parseResults(loadFixture("nested-results.html"), PAGE_URL);

    expect(results).toStrictEqual([
      {
        rank: 1,
        url: "https://nested.test/first",
        title: "Inner first title",
        snippet: "Inner first snippet.",
      },
      {
        rank: 2,
        url: "https://nested.test/second",
        title: "Inner second title",
        snippet: "Inner second snippet.",
      },
      {
        rank: 3,
        url: "https://nested.test/third",
        title: "Inner third title",
        snippet: "Inner third snippet.",
      },
    ]);
  });

  it("unwraps Google redirect targets and resolves relative references", () => {
    const results = googleEngine.parseResults(loadFixture("wrapped-links.html"), PAGE_URL);

    expect(results.map((result) => result.url)).toStrictEqual([
      "https://target.test/unwrapped",
      "https://absolute.test/q",
      "https://www.google.com/goto?url=CAESabc",
      "https://www.google.com/relative/path?from=serp",
    ]);
  });

  it.each`
    href                                                                                                                                | expected                               | scenario
    ${"/url?url=https%3A%2F%2Ftarget.test%2Ffrom-url"}                                                                                  | ${"https://target.test/from-url"}      | ${"a relative /url link with url="}
    ${"/goto?url=https%3A%2F%2Ftarget.test%2Ffrom-goto-url"}                                                                            | ${"https://target.test/from-goto-url"} | ${"a relative /goto link with url="}
    ${"/goto?q=http%3A%2F%2Ftarget.test%2Ffrom-goto-q"}                                                                                 | ${"http://target.test/from-goto-q"}    | ${"a relative /goto link with q="}
    ${"/url?adurl=https%3A%2F%2Ftarget.test%2Ffrom-adurl"}                                                                              | ${"https://target.test/from-adurl"}    | ${"a relative /url link with adurl="}
    ${"https://www.google.com/url?url=https%3A%2F%2Ffirst.test%2Fa&q=https%3A%2F%2Fsecond.test%2Fb&adurl=https%3A%2F%2Fthird.test%2Fc"} | ${"https://first.test/a"}              | ${"url= before q= and adurl="}
    ${"https://www.google.com/url?q=https%3A%2F%2Fsecond.test%2Fb&adurl=https%3A%2F%2Fthird.test%2Fc"}                                  | ${"https://second.test/b"}             | ${"q= before adurl="}
    ${"https://www.google.com/url?url=javascript%3Aalert(1)&q=ftp%3A%2F%2Ffiles.test%2Fa&adurl=https%3A%2F%2Ftarget.test%2Fok"}         | ${"https://target.test/ok"}            | ${"skipping non-http schemes to pick adurl="}
    ${"https://www.google.com/url?url=CAESopaque&q=%2Frelative%2Fpath&adurl=http%3A%2F%2Ftarget.test%2Fhttp"}                           | ${"http://target.test/http"}           | ${"skipping opaque tokens and relative paths to pick adurl="}
    ${"https://www.google.com/url?url=mailto%3Auser%40example.test&q=https%3A%2F%2Ftarget.test%2Fnext"}                                 | ${"https://target.test/next"}          | ${"skipping a mailto url= to pick q="}
    ${"https://www.google.co.uk/goto?url=https%3A%2F%2Ftarget.test%2Fuk"}                                                               | ${"https://target.test/uk"}            | ${"a Google ccSLD (co.uk) /goto link"}
    ${"https://www.google.co.jp/url?q=https%3A%2F%2Ftarget.test%2Fjp"}                                                                  | ${"https://target.test/jp"}            | ${"a Google ccSLD (co.jp) /url link"}
    ${"https://www.google.com.au/url?adurl=https%3A%2F%2Ftarget.test%2Fau"}                                                             | ${"https://target.test/au"}            | ${"a Google ccSLD (com.au) /url link"}
    ${"https://google.de/goto?url=https%3A%2F%2Ftarget.test%2Fde"}                                                                      | ${"https://target.test/de"}            | ${"an apex Google ccTLD (google.de) /goto link"}
    ${"https://m.google.com/url?q=https%3A%2F%2Ftarget.test%2Fmobile"}                                                                  | ${"https://target.test/mobile"}        | ${"a Google subdomain (m.google.com) /url link"}
    ${"https://maps.google.co.jp/goto?url=https%3A%2F%2Ftarget.test%2Fmaps"}                                                            | ${"https://target.test/maps"}          | ${"a subdomain on a Google country domain"}
    ${"https://WWW.GOOGLE.COM./URL/?url=https%3A%2F%2Ftarget.test%2Fupper"}                                                             | ${"https://target.test/upper"}         | ${"an uppercase Google host with trailing dot and slash"}
    ${"//www.google.com/url?q=https%3A%2F%2Ftarget.test%2Fproto-rel"}                                                                   | ${"https://target.test/proto-rel"}     | ${"a protocol-relative Google /url link"}
    ${"https://www.google.com/%75rl?q=https%3A%2F%2Ftarget.test%2Fencoded"}                                                             | ${"https://target.test/encoded"}       | ${"a percent-encoded Google /url path"}
  `("unwraps $scenario", ({ href, expected }) => {
    const html = `<div class="tF2Cxc"><a href="${href}"><h3>Wrapped title</h3></a></div>`;

    expect(googleEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      { rank: 1, url: expected, title: "Wrapped title" },
    ]);
  });

  it("unwraps relative /url and /goto links even against a non-Google page URL", () => {
    const html = `
      <div class="tF2Cxc"><a href="/url?url=https%3A%2F%2Ftarget.test%2Fone"><h3>One</h3></a></div>
      <div class="tF2Cxc"><a href="/goto?q=https%3A%2F%2Ftarget.test%2Ftwo"><h3>Two</h3></a></div>
    `;

    expect(googleEngine.parseResults(html, "https://mirror.example/serp")).toStrictEqual([
      { rank: 1, url: "https://target.test/one", title: "One" },
      { rank: 2, url: "https://target.test/two", title: "Two" },
    ]);
  });

  it.each`
    href                                                                                  | expected                                                                              | scenario
    ${"https://example.org/url?q=https%3A%2F%2Ftarget.test%2Fignored"}                    | ${"https://example.org/url?q=https%3A%2F%2Ftarget.test%2Fignored"}                    | ${"an external host with /url"}
    ${"https://google.example.org/url?q=https%3A%2F%2Ftarget.test%2Fignored"}             | ${"https://google.example.org/url?q=https%3A%2F%2Ftarget.test%2Fignored"}             | ${"a host starting with google. under another domain"}
    ${"https://www.google.com.example.org/goto?url=https%3A%2F%2Ftarget.test%2Fignored"}  | ${"https://www.google.com.example.org/goto?url=https%3A%2F%2Ftarget.test%2Fignored"}  | ${"a host containing google.com under another domain"}
    ${"https://google.github.io/url?q=https%3A%2F%2Ftarget.test%2Fignored"}               | ${"https://google.github.io/url?q=https%3A%2F%2Ftarget.test%2Fignored"}               | ${"a private suffix host google.github.io"}
    ${"https://google.invalid/goto?url=https%3A%2F%2Ftarget.test%2Fignored"}              | ${"https://google.invalid/goto?url=https%3A%2F%2Ftarget.test%2Fignored"}              | ${"an invalid TLD host google.invalid"}
    ${"//external.test/url?q=https%3A%2F%2Ftarget.test%2Fignored"}                        | ${"https://external.test/url?q=https%3A%2F%2Ftarget.test%2Fignored"}                  | ${"a protocol-relative external host with /url"}
    ${"https://www.google.com/search?q=https%3A%2F%2Ftarget.test%2Fignored"}              | ${"https://www.google.com/search?q=https%3A%2F%2Ftarget.test%2Fignored"}              | ${"a non-redirect path on Google"}
    ${"https://developers.google.com/edu/python?url=https%3A%2F%2Ftarget.test%2Fignored"} | ${"https://developers.google.com/edu/python?url=https%3A%2F%2Ftarget.test%2Fignored"} | ${"a content path on a Google subdomain"}
    ${"https://www.google.com/url?q=javascript%3Aalert(1)"}                               | ${"https://www.google.com/url?q=javascript%3Aalert(1)"}                               | ${"a Google /url link whose only target uses javascript:"}
    ${"https://www.google.com/url?q=ftp%3A%2F%2Ffiles.test%2Farchive"}                    | ${"https://www.google.com/url?q=ftp%3A%2F%2Ffiles.test%2Farchive"}                    | ${"a Google /url link whose only target uses ftp:"}
    ${"/url?q=%2Frelative%2Ftarget"}                                                      | ${"https://www.google.com/url?q=%2Frelative%2Ftarget"}                                | ${"a relative /url link whose q target is relative"}
    ${"/url?url=https%3A%2F%2F%2Fmissing-host"}                                           | ${"https://www.google.com/url?url=https%3A%2F%2F%2Fmissing-host"}                     | ${"a relative /url link whose target lacks a hostname"}
  `("does not unwrap $scenario", ({ href, expected }) => {
    const html = `<div class="tF2Cxc"><a href="${href}"><h3>Kept title</h3></a></div>`;

    expect(googleEngine.parseResults(html, PAGE_URL)).toStrictEqual([
      { rank: 1, url: expected, title: "Kept title" },
    ]);
  });

  it.each`
    href                                                                                 | scenario
    ${"https://www.googleadservices.com/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Fone"} | ${"www.googleadservices.com/pagead/aclk"}
    ${"https://googleadservices.com/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Ftwo"}     | ${"googleadservices.com/pagead/aclk"}
    ${"https://www.google.com/aclk?sa=l&adurl=https%3A%2F%2Fads.test%2Fthree"}           | ${"www.google.com/aclk"}
    ${"https://www.google.com/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Ffour"}          | ${"www.google.com/pagead/aclk"}
    ${"https://www.google.co.uk/aclk?sa=l&adurl=https%3A%2F%2Fads.test%2Ffive"}          | ${"www.google.co.uk/aclk"}
    ${"https://www.google.co.jp/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Fsix"}         | ${"www.google.co.jp/pagead/aclk"}
    ${"/aclk?sa=l&adurl=https%3A%2F%2Fads.test%2Fseven"}                                 | ${"relative /aclk"}
    ${"/pagead/aclk?adurl=https%3A%2F%2Fads.test%2Feight"}                               | ${"relative /pagead/aclk"}
  `("excludes ad redirect links for $scenario instead of unwrapping adurl", ({ href }) => {
    const html = `<div class="tF2Cxc"><a href="${href}"><h3>Ad title</h3></a></div>`;

    expect(googleEngine.parseResults(html, PAGE_URL)).toStrictEqual([]);
  });

  it("returns no results for zero-result stat pages even when rows are present", () => {
    const results = googleEngine.parseResults(loadFixture("no-results-stats.html"), PAGE_URL);

    expect(results).toStrictEqual([]);
  });

  it("returns no results for did-not-match pages even when rows are present", () => {
    const results = googleEngine.parseResults(loadFixture("no-results-text.html"), PAGE_URL);

    expect(results).toStrictEqual([]);
  });

  it("does not treat a large result count as zero results", () => {
    const results = googleEngine.parseResults(loadFixture("many-results-stats.html"), PAGE_URL);

    expect(results).toStrictEqual([
      { rank: 1, url: "https://many.test/one", title: "Many first", snippet: "Many snippet one." },
    ]);
  });

  it("returns no results for a document without rows", () => {
    const results = googleEngine.parseResults("<html><body></body></html>", PAGE_URL);

    expect(results).toStrictEqual([]);
  });
});

describe("googleEngine.buildSearchUrl", () => {
  it("builds the default search url with openserp's constant parameters", () => {
    const url = googleEngine.buildSearchUrl("how to fetch in JS");

    expect(url).toBe(
      "https://www.google.com/search?ie=UTF-8&oq=how+to+fetch+in+JS&pws=0&q=how+to+fetch+in+JS&sourceid=chrome",
    );
  });

  it("percent-encodes query text", () => {
    const url = googleEngine.buildSearchUrl("vpn & firewall フェッチ");

    expect(url).toBe(
      "https://www.google.com/search?ie=UTF-8&oq=vpn+%26+firewall+%E3%83%95%E3%82%A7%E3%83%83%E3%83%81&pws=0&q=vpn+%26+firewall+%E3%83%95%E3%82%A7%E3%83%83%E3%83%81&sourceid=chrome",
    );
  });

  it("rejects an empty query", () => {
    expect(() => googleEngine.buildSearchUrl("")).toThrow("empty query");
  });
});
