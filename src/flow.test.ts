import { readFileSync } from "node:fs";
import { errors } from "playwright-core";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";
import type { SearchArgs } from "./args.js";
import type { BrowserFlowDeps, FlowPage } from "./browser-flow.js";
import { engines } from "./engines/index.js";
import type { Engine, EngineName, SearchResult } from "./engines/types.js";
import { fetchPage } from "./fetch-flow.js";
import { search } from "./search-flow.js";

const QUERY = "weather tokyo";
const INPUT_URL = "https://example.com/";
const FINAL_URL = "https://example.org/article";
const CHALLENGE_HTML = '<html><body><form id="challenge-form"></form></body></html>';
const GOOGLE_CAPTCHA = '<form id="captcha-form"></form>';
const DUCK_CAPTCHA = readFileSync(new URL("./fixtures/duck/captcha.html", import.meta.url), "utf8");
const BING_CAPTCHA = '<div class="captcha_header"></div>';
const EMPTY_HTML = "<html><head></head><body></body></html>";
const GOOGLE_INCOMPLETE_HTML =
  '<div class="tF2Cxc" data-hveid="1" data-ved="2"><a><h3>Result</h3></a></div>';
const GOOGLE_BROAD_HTML = readFileSync(
  new URL("./fixtures/google/broad-results.html", import.meta.url),
  "utf8",
);
const DUCK_AD_HTML =
  '<article data-testid="result"><h2><a data-testid="result-title-a" href="https://duckduckgo.com/%79.js">Ad</a></h2></article>';
const GOOGLE_RESULT_HTML =
  '<div class="tF2Cxc" data-hveid="1" data-ved="2"><a href="https://example.com/"><h3>Result</h3></a></div>';
const SEARCH_HTML = [
  GOOGLE_RESULT_HTML,
  '<article data-testid="result"><h2><a data-testid="result-title-a" href="https://example.com/">Result</a></h2></article>',
  '<ol id="b_results"><li class="b_algo"><h2><a href="https://example.com/">Result</a></h2></li></ol>',
].join("");
const ARTICLE_HTML = readFileSync(new URL("./fixtures/flow/article.html", import.meta.url), "utf8");
const RESULT: SearchResult = { rank: 9, url: INPUT_URL };
const SEARCH_OPTIONS: SearchArgs = { query: QUERY, engine: undefined, json: true };

beforeEach(() => {
  vi.useFakeTimers({ toFake: ["Date", "setTimeout", "clearTimeout"] });
});
afterEach(() => {
  vi.useRealTimers();
});

describe("search flow", () => {
  it("outputs JSON and measures only the successful navigation through parsing", async () => {
    const page = fakePage();
    const flow = harness(fakeSession(page));
    flow.deps.launch.mockReset().mockImplementationOnce(async () => {
      flow.advance(900);
      return flow.session;
    });
    const [context] = flow.session.contexts;
    flow.session.browser.newContext.mockReset().mockImplementationOnce(async () => {
      flow.advance(3_000);
      return context;
    });
    context.newPage.mockImplementationOnce(async () => {
      flow.advance(2_000);
      return page;
    });
    page.goto.mockImplementationOnce(async () => {
      flow.advance(42);
      return { status: () => 200 };
    });
    const registry = fakeRegistry();
    registry.google.parseResults.mockImplementationOnce(() => {
      flow.advance(8);
      return [RESULT];
    });

    expect(await search(SEARCH_OPTIONS, flow.deps, registry)).toBe(0);
    expect(page.goto).toHaveBeenCalledWith(engines.google.buildSearchUrl(QUERY), {
      waitUntil: "domcontentloaded",
      timeout: 25_000,
    });
    expect(flow.outputJson()).toStrictEqual({
      query: QUERY,
      engine: "google",
      tookMs: 50,
      results: [{ rank: 1, url: INPUT_URL }],
      fallbacks: [],
    });
    expect(flow.session.contexts[0].close).toHaveBeenCalledOnce();
    expect(flow.session.close).toHaveBeenCalledOnce();
    expect(flow.deps.stderr).not.toHaveBeenCalled();
  });

  it.each`
    firstPage                                | reason       | scenario
    ${fakePage({ html: CHALLENGE_HTML })}    | ${"captcha"} | ${"a challenge"}
    ${failedPage(new errors.TimeoutError())} | ${"timeout"} | ${"a navigation timeout"}
  `(
    "retries $scenario in a new context and reports the failed attempt",
    async ({ firstPage, reason }) => {
      const secondPage = fakePage();
      const flow = harness(fakeSession(firstPage, secondPage));
      const registry = fakeRegistry();

      expect(await search(SEARCH_OPTIONS, flow.deps, registry)).toBe(0);
      expect(flow.outputJson()).toMatchObject({
        engine: "google",
        fallbacks: [{ engine: "google", reason }],
      });
      expect(registry.google.parseResults).toHaveBeenCalledOnce();
      expect(flow.deps.launch).toHaveBeenCalledOnce();
      expect(flow.session.browser.newContext.mock.calls).toEqual([[], []]);
      for (const context of flow.session.contexts) expect(context.close).toHaveBeenCalledOnce();
    },
  );

  it("uses Google URL conditions when classifying a challenge", async () => {
    const page = fakePage({ url: "https://www.google.com/sorry/index" });
    const flow = harness(fakeSession(page, fakePage()));
    const registry = fakeRegistry();

    expect(await search(SEARCH_OPTIONS, flow.deps, registry)).toBe(0);
    expect(registry.google.parseResults).toHaveBeenCalledExactlyOnceWith(SEARCH_HTML, FINAL_URL);
    expect(flow.outputJson()).toMatchObject({
      fallbacks: [{ engine: "google", reason: "captcha" }],
    });
  });

  it.each`
    secondPage                                  | reason                     | scenario
    ${fakePage({ html: CHALLENGE_HTML })}       | ${"captcha"}               | ${"another challenge"}
    ${failedPage(new errors.TimeoutError())}    | ${"timeout"}               | ${"a timeout"}
    ${failedPage(new Error("timeout\nclosed"))} | ${"error: timeout closed"} | ${"another error"}
  `(
    "stops at $scenario on the second attempt for an explicitly selected engine",
    async ({ secondPage, reason }) => {
      const firstPage = failedPage(new Error("lost request"));
      const flow = harness(fakeSession(firstPage, secondPage));
      const registry = fakeRegistry();

      expect(await search({ ...SEARCH_OPTIONS, engine: "bing" }, flow.deps, registry)).toBe(1);
      expect(secondPage.goto).toHaveBeenCalledWith(
        engines.bing.buildSearchUrl(QUERY),
        expect.anything(),
      );
      expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
      expect(registry.google.parseResults).not.toHaveBeenCalled();
      expect(flow.deps.stdout).not.toHaveBeenCalled();
      expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(`Search failed: bing: ${reason}\n`);
    },
  );

  it("keeps all failed attempts in order and falls back in Google, DuckDuckGo, Bing order", async () => {
    const pages = [
      fakePage({ html: CHALLENGE_HTML }),
      fakePage({ html: CHALLENGE_HTML }),
      failedPage(new errors.TimeoutError()),
      fakePage(),
      fakePage(),
    ];
    const flow = harness(fakeSession(...pages));
    const registry = fakeRegistry();
    registry.duck.parseResults.mockReturnValue([]);

    const command = search(SEARCH_OPTIONS, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await command).toBe(0);
    expect(pages.map((page) => page.goto.mock.calls[0]?.[0])).toEqual(
      (["google", "google", "duck", "duck", "bing"] satisfies EngineName[]).map((name) =>
        engines[name].buildSearchUrl(QUERY),
      ),
    );
    expect(flow.outputJson()).toMatchObject({
      engine: "bing",
      fallbacks: [
        { engine: "google", reason: "captcha" },
        { engine: "google", reason: "captcha" },
        { engine: "duck", reason: "timeout" },
        { engine: "duck", reason: "no results" },
      ],
    });
  });

  it("reports only each engine's last failure, without retrying zero results or parser errors", async () => {
    const flow = harness(
      fakeSession(
        fakePage({ html: CHALLENGE_HTML }),
        failedPage(new errors.TimeoutError()),
        fakePage(),
        fakePage(),
      ),
    );
    const registry = fakeRegistry();
    registry.duck.parseResults.mockReturnValue([]);
    registry.bing.parseResults.mockImplementationOnce(() => {
      throw new Error("could not\nparse");
    });

    const command = search(SEARCH_OPTIONS, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await command).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(4);
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(
      "Search failed: google: timeout; duck: no results; bing: error: could not parse\n",
    );
  });

  it("closes a disconnected browser, then launches a new one before retrying", async () => {
    const first = fakeSession(failedPage(new Error("browser disconnected")));
    first.browser.isConnected.mockReturnValue(false);
    first.contexts[0].close.mockRejectedValueOnce(new Error("already disconnected"));
    const next = fakeSession(fakePage());
    const flow = harness(first, next);

    expect(await search(SEARCH_OPTIONS, flow.deps, fakeRegistry())).toBe(0);
    expect(first.close.mock.invocationCallOrder[0]).toBeLessThan(
      flow.deps.launch.mock.invocationCallOrder[1],
    );
    expect(next.browser.newContext).toHaveBeenCalledOnce();
    expect(next.close).toHaveBeenCalledOnce();
    expect(flow.deps.stderr).not.toHaveBeenCalled();
  });

  it.each(["context", "page", "HTML"] as const)(
    "relaunches after disconnect while opening the %s",
    async (step) => {
      const page = fakePage();
      const first = fakeSession(page);
      const error = new Error("disconnected");
      first.browser.isConnected.mockReturnValue(false);
      if (step === "context") first.browser.newContext.mockReset().mockRejectedValue(error);
      if (step === "page") first.contexts[0].newPage.mockRejectedValue(error);
      if (step === "HTML") page.content.mockRejectedValue(error);
      const flow = harness(first, fakeSession(fakePage()));

      expect(await search(SEARCH_OPTIONS, flow.deps, fakeRegistry())).toBe(0);
      expect(flow.deps.launch).toHaveBeenCalledTimes(2);
      expect(first.close).toHaveBeenCalledOnce();
      expect(flow.outputJson()).toMatchObject({
        fallbacks: [{ engine: "google", reason: "error: disconnected" }],
      });
    },
  );

  it.each(["context", "page", "goto"] as const)(
    "retries when %s exhausts the shared open deadline and closes any late resource",
    async (stage) => {
      const page = fakePage();
      const session = fakeSession(page, fakePage());
      const [context, retryContext] = session.contexts;
      const flow = harness(session);
      const lateContext = deferred<typeof context>();
      const latePage = deferred<typeof page>();
      session.browser.newContext.mockReset();
      if (stage === "context") {
        session.browser.newContext.mockReturnValueOnce(lateContext.promise);
      } else {
        session.browser.newContext.mockImplementationOnce(async () => {
          await new Promise<void>((resolve) => setTimeout(resolve, 3_000));
          return context;
        });
        if (stage === "page") context.newPage.mockReturnValueOnce(latePage.promise);
        else page.goto.mockImplementation(never);
      }
      session.browser.newContext.mockResolvedValueOnce(retryContext);

      const command = search(SEARCH_OPTIONS, flow.deps, fakeRegistry());
      await vi.advanceTimersByTimeAsync(29_999);
      expect(session.browser.newContext).toHaveBeenCalledOnce();
      await vi.advanceTimersByTimeAsync(1);
      expect(await command).toBe(0);
      expect(flow.outputJson()).toMatchObject({
        fallbacks: [{ engine: "google", reason: "timeout" }],
      });
      expect(session.browser.newContext).toHaveBeenCalledTimes(2);
      if (stage === "goto") {
        expect(page.goto).toHaveBeenCalledExactlyOnceWith(engines.google.buildSearchUrl(QUERY), {
          waitUntil: "domcontentloaded",
          timeout: 27_000,
        });
      } else {
        expect(page.goto).not.toHaveBeenCalled();
      }

      if (stage === "context") lateContext.resolve(context);
      if (stage === "page") latePage.resolve(page);
      await vi.advanceTimersByTimeAsync(0);
      expect(context.close).toHaveBeenCalledOnce();
      if (stage === "context") expect(context.newPage).not.toHaveBeenCalled();
      if (stage === "page") expect(page.close).toHaveBeenCalledOnce();
    },
  );

  it.each`
    kind            | html              | firstResults | elapsedMs | reason
    ${"success"}    | ${SEARCH_HTML}    | ${[RESULT]}  | ${0}      | ${undefined}
    ${"captcha"}    | ${CHALLENGE_HTML} | ${[RESULT]}  | ${0}      | ${"captcha"}
    ${"no results"} | ${EMPTY_HTML}     | ${[]}        | ${5_000}  | ${"no results"}
  `(
    "preserves $kind even if context cleanup fails",
    async ({ html, firstResults, elapsedMs, reason }) => {
      const session = fakeSession(fakePage({ html }), fakePage());
      session.contexts[0].close.mockRejectedValueOnce(new Error("could not\nclose"));
      const flow = harness(session);
      const registry = fakeRegistry();
      registry.google.parseResults.mockReturnValue(firstResults);

      const command = search(SEARCH_OPTIONS, flow.deps, registry);
      await vi.advanceTimersByTimeAsync(elapsedMs);
      expect(await command).toBe(0);
      expect(flow.outputJson()).toMatchObject({
        engine: reason === "no results" ? "duck" : "google",
        fallbacks: reason === undefined ? [] : [{ engine: "google", reason }],
      });
      expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(
        "stealthserp: failed to close the browser context: could not close\n",
      );
    },
  );

  it("retries after an open timeout without waiting for context cleanup to settle", async () => {
    const firstPage = fakePage();
    firstPage.goto.mockImplementation(never);
    const session = fakeSession(firstPage, fakePage());
    const pendingClose = deferred<void>();
    session.contexts[0].close.mockReturnValueOnce(pendingClose.promise);
    const flow = harness(session);

    const command = search(SEARCH_OPTIONS, flow.deps, fakeRegistry());
    await vi.advanceTimersByTimeAsync(30_000);
    expect(await command).toBe(0);
    expect(flow.outputJson()).toMatchObject({
      engine: "google",
      fallbacks: [{ engine: "google", reason: "timeout" }],
      results: [{ rank: 1, url: INPUT_URL }],
    });
    expect(session.contexts[0].close).toHaveBeenCalledOnce();
    expect(session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(session.close).toHaveBeenCalledOnce();

    pendingClose.reject(new Error("closed after session teardown"));
    await vi.advanceTimersByTimeAsync(0);
    expect(flow.deps.stderr).not.toHaveBeenCalled();
  });

  it("returns the final timeout failure when open times out and context cleanup never settles", async () => {
    const pages = [fakePage(), fakePage()];
    for (const page of pages) page.goto.mockImplementation(never);
    const session = fakeSession(...pages);
    for (const context of session.contexts) context.close.mockImplementation(never);
    const flow = harness(session);

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, fakeRegistry());
    await vi.advanceTimersByTimeAsync(60_000);
    expect(await command).toBe(1);
    expect(session.browser.newContext).toHaveBeenCalledTimes(2);
    for (const context of session.contexts) expect(context.close).toHaveBeenCalledOnce();
    expect(session.close).toHaveBeenCalledOnce();
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Search failed: google: timeout\n");
  });

  it("outputs search results even when context cleanup never settles", async () => {
    const session = fakeSession(fakePage());
    session.contexts[0].close.mockImplementation(never);
    const flow = harness(session);

    expect(await search(SEARCH_OPTIONS, flow.deps, fakeRegistry())).toBe(0);
    expect(flow.outputJson()).toMatchObject({
      engine: "google",
      results: [{ rank: 1, url: INPUT_URL }],
      fallbacks: [],
    });
    expect(session.contexts[0].close).toHaveBeenCalledOnce();
    expect(session.close).toHaveBeenCalledOnce();
    expect(flow.deps.stderr).not.toHaveBeenCalled();
  });

  it("reports no results even when context cleanup never settles", async () => {
    const session = fakeSession(fakePage({ html: EMPTY_HTML }));
    session.contexts[0].close.mockImplementation(never);
    const flow = harness(session);
    const registry = fakeRegistry();
    registry.google.parseResults.mockReturnValue([]);

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await command).toBe(1);
    expect(session.contexts[0].close).toHaveBeenCalledOnce();
    expect(session.close).toHaveBeenCalledOnce();
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Search failed: google: no results\n");
  });

  it("starts checks on 250 ms ticks even when a preceding DOM read is still pending", async () => {
    const page = fakePage({ html: EMPTY_HTML });
    const flow = harness(fakeSession(page));
    const registry = fakeRegistry();
    registry.google.parseResults.mockReturnValue([]);
    const checks: number[] = [];
    page.content.mockImplementation(async () => {
      checks.push(flow.deps.clock.now());
      const html = page.html();
      await new Promise<void>((resolve) => setTimeout(resolve, 375));
      return html;
    });

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(749);
    expect(checks).toEqual([0, 250, 500]);
    expect(registry.google.parseResults).toHaveBeenCalledTimes(2);

    await vi.advanceTimersByTimeAsync(4_251);
    expect(await command).toBe(1);
    expect(checks.at(-1)).toBe(4_750);
    expect(registry.google.parseResults).toHaveBeenCalledTimes(19);
  });

  it("returns broad-only Google results on the first inspection", async () => {
    const flow = harness(fakeSession(fakePage({ html: GOOGLE_BROAD_HTML })));

    expect(await search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps)).toBe(0);
    expect(flow.outputJson()).toMatchObject({
      tookMs: 0,
      results: [{ url: "https://broad.test/one" }, { url: "https://broad.test/two" }],
    });
  });

  it.each`
    engine      | firstHtml                                                  | resultHtml                    | scenario
    ${"google"} | ${GOOGLE_INCOMPLETE_HTML}                                  | ${GOOGLE_RESULT_HTML}         | ${"a Google row without an href"}
    ${"google"} | ${'<div class="tF2Cxc">Partial</div>' + GOOGLE_BROAD_HTML} | ${GOOGLE_RESULT_HTML}         | ${"an incomplete primary layout"}
    ${"duck"}   | ${DUCK_AD_HTML}                                            | ${DUCK_AD_HTML + SEARCH_HTML} | ${"a DuckDuckGo ad card"}
  `("keeps waiting when there is only $scenario", async ({ engine, firstHtml, resultHtml }) => {
    const page = fakePage({ html: firstHtml });
    const flow = harness(fakeSession(page));

    const command = search({ ...SEARCH_OPTIONS, engine }, flow.deps);
    await vi.advanceTimersByTimeAsync(0);
    expect(page.content).toHaveBeenCalledOnce();
    expect(flow.session.contexts[0].close).not.toHaveBeenCalled();

    page.setHtml(resultHtml);
    await vi.advanceTimersByTimeAsync(250);
    expect(await command).toBe(0);
    expect(flow.outputJson()).toMatchObject({
      tookMs: 250,
      results: [{ title: "Result", url: INPUT_URL }],
    });
  });

  it("reports no results without retrying when the final completed inspection has no results", async () => {
    const page = fakePage();
    const flow = harness(fakeSession(page));
    const registry = fakeRegistry();
    registry.google.parseResults.mockReturnValue([]);
    const lastHtml = "<main>Last readable snapshot</main>";
    const lateRead = deferred<string>();
    page.content
      .mockResolvedValueOnce(EMPTY_HTML)
      .mockResolvedValueOnce(lastHtml)
      .mockReturnValueOnce(lateRead.promise)
      .mockImplementation(never);

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(4_999);
    expect(flow.session.contexts[0].close).not.toHaveBeenCalled();

    await vi.advanceTimersByTimeAsync(1);
    expect(await command).toBe(1);
    lateRead.resolve(GOOGLE_RESULT_HTML);
    await vi.advanceTimersByTimeAsync(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(page.content).toHaveBeenCalledTimes(20);
    expect(registry.google.parseResults.mock.calls).toEqual([
      [EMPTY_HTML, FINAL_URL],
      [lastHtml, FINAL_URL],
    ]);
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Search failed: google: no results\n");
  });

  it("ignores a result whose parser finishes after the inspection deadline", async () => {
    const page = fakePage({ html: EMPTY_HTML });
    const flow = harness(fakeSession(page));
    const registry = fakeRegistry();
    registry.google.parseResults.mockImplementation((html) => {
      if (html === EMPTY_HTML) return [];
      flow.advance(251);
      return [RESULT];
    });

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(4_500);
    page.setHtml(GOOGLE_RESULT_HTML);
    await vi.advanceTimersByTimeAsync(500);

    expect(await command).toBe(1);
    expect(registry.google.parseResults).toHaveBeenLastCalledWith(GOOGLE_RESULT_HTML, FINAL_URL);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Search failed: google: no results\n");
  });

  it.each`
    staleHtml             | scenario
    ${CHALLENGE_HTML}     | ${"challenge"}
    ${GOOGLE_RESULT_HTML} | ${"organic result"}
  `(
    "ignores an older $scenario inspection that completes after a newer one",
    async ({ staleHtml }) => {
      const page = fakePage();
      const staleRead = deferred<string>();
      page.content
        .mockReturnValueOnce(staleRead.promise)
        .mockResolvedValueOnce(EMPTY_HTML)
        .mockImplementation(never);
      const flow = harness(fakeSession(page));
      const registry = fakeRegistry();
      registry.google.parseResults.mockImplementation((html, url) =>
        engines.google.parseResults(html, url),
      );

      const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, registry);
      await vi.advanceTimersByTimeAsync(250);
      staleRead.resolve(staleHtml);
      await vi.advanceTimersByTimeAsync(4_750);
      expect(await command).toBe(1);
      expect(registry.google.parseResults).toHaveBeenCalledExactlyOnceWith(EMPTY_HTML, FINAL_URL);
      expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
      expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(
        "Search failed: google: no results\n",
      );
    },
  );

  it("discards a search inspection when the URL changes during content read and avoids a false challenge", async () => {
    const searchUrl = "https://www.google.com/search?q=weather+tokyo";
    const page = fakePage({ url: searchUrl, html: GOOGLE_RESULT_HTML });
    page.content.mockImplementationOnce(async () => {
      page.setUrl("https://www.google.com/sorry/index");
      return GOOGLE_RESULT_HTML;
    });
    const flow = harness(fakeSession(page));
    const registry = fakeRegistry();

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(0);
    expect(registry.google.parseResults).not.toHaveBeenCalled();

    page.setUrl(searchUrl);
    await vi.advanceTimersByTimeAsync(250);
    expect(await command).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(registry.google.parseResults).toHaveBeenCalledExactlyOnceWith(
      GOOGLE_RESULT_HTML,
      searchUrl,
    );
    expect(flow.outputJson()).toMatchObject({
      engine: "google",
      tookMs: 250,
      fallbacks: [],
    });
  });

  it("discards a Google inspection when the URL changes during content read before resolving relative links", async () => {
    const relativeResultHtml =
      '<div class="tF2Cxc" data-hveid="1" data-ved="2"><a href="/local-result"><h3>Relative</h3></a></div>';
    const stableSearchUrl = "https://www.google.co.jp/search?q=weather+tokyo";
    const page = fakePage({
      url: "https://www.google.com/search?q=weather+tokyo",
      html: relativeResultHtml,
    });
    page.content.mockImplementationOnce(async () => {
      page.setUrl("https://wrong-origin.example/other");
      return relativeResultHtml;
    });
    const flow = harness(fakeSession(page));

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps);
    await vi.advanceTimersByTimeAsync(0);
    page.setUrl(stableSearchUrl);
    await vi.advanceTimersByTimeAsync(250);

    expect(await command).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.outputJson()).toMatchObject({
      engine: "google",
      tookMs: 250,
      results: [{ rank: 1, title: "Relative", url: "https://www.google.co.jp/local-result" }],
      fallbacks: [],
    });
  });

  it("keeps the latest stable search outcome when later inspections span URL changes", async () => {
    const page = fakePage({ url: FINAL_URL, html: EMPTY_HTML });
    let step = 0;
    page.content.mockResolvedValueOnce(EMPTY_HTML).mockImplementation(async () => {
      page.setUrl(`https://www.google.com/search?step=${++step}`);
      return GOOGLE_RESULT_HTML;
    });
    const flow = harness(fakeSession(page));
    const registry = fakeRegistry();
    registry.google.parseResults.mockImplementation((html, url) =>
      engines.google.parseResults(html, url),
    );

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await command).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(registry.google.parseResults).toHaveBeenCalledExactlyOnceWith(EMPTY_HTML, FINAL_URL);
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Search failed: google: no results\n");
  });

  it("retries and times out when every search inspection spans a URL change", async () => {
    let step = 0;
    const pages = [fakePage(), fakePage()];
    for (const page of pages) {
      page.content.mockImplementation(async () => {
        page.setUrl(`https://www.google.com/search?step=${++step}`);
        return GOOGLE_RESULT_HTML;
      });
    }
    const flow = harness(fakeSession(...pages));
    const registry = fakeRegistry();

    const command = search({ ...SEARCH_OPTIONS, engine: "google" }, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await command).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(registry.google.parseResults).not.toHaveBeenCalled();
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Search failed: google: timeout\n");
  });

  it("retries the read on the next tick after a transient page error", async () => {
    const page = fakePage();
    page.content.mockRejectedValueOnce(new Error("navigation in progress"));
    const flow = harness(fakeSession(page));

    const command = search(SEARCH_OPTIONS, flow.deps, fakeRegistry());
    await vi.advanceTimersByTimeAsync(250);
    expect(await command).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.outputJson()).toMatchObject({ tookMs: 250, fallbacks: [] });
  });

  it.each`
    error                              | reason                         | scenario
    ${undefined}                       | ${"timeout"}                   | ${"no inspection finishes"}
    ${new errors.TimeoutError()}       | ${"timeout"}                   | ${"the latest read times out"}
    ${new Error("could not read DOM")} | ${"error: could not read DOM"} | ${"the latest read fails"}
  `("retries the open when $scenario", async ({ error, reason }) => {
    const first = fakePage();
    if (error) first.content.mockResolvedValueOnce(EMPTY_HTML).mockRejectedValue(error);
    else first.content.mockImplementation(never);
    const flow = harness(fakeSession(first, fakePage()));
    const registry = fakeRegistry();
    registry.google.parseResults.mockImplementation((html, url) =>
      engines.google.parseResults(html, url),
    );

    const command = search(SEARCH_OPTIONS, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await command).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(flow.outputJson()).toMatchObject({ fallbacks: [{ engine: "google", reason }] });
  });

  it("detects a challenge on a later inspection before passing its HTML to the parser", async () => {
    const page = fakePage();
    page.content.mockResolvedValueOnce(EMPTY_HTML).mockResolvedValueOnce(CHALLENGE_HTML);
    const flow = harness(fakeSession(page, fakePage()));
    const registry = fakeRegistry();
    registry.google.parseResults.mockImplementation((html, url) =>
      engines.google.parseResults(html, url),
    );

    const command = search(SEARCH_OPTIONS, flow.deps, registry);
    await vi.advanceTimersByTimeAsync(250);
    expect(await command).toBe(0);
    expect(registry.google.parseResults.mock.calls).toEqual([
      [EMPTY_HTML, FINAL_URL],
      [SEARCH_HTML, FINAL_URL],
    ]);
    expect(flow.outputJson()).toMatchObject({
      fallbacks: [{ engine: "google", reason: "captcha" }],
    });
  });

  it("retries DuckDuckGo captcha fixture pages without sending them to the parser", async () => {
    const flow = harness(
      fakeSession(fakePage({ html: DUCK_CAPTCHA }), fakePage({ html: DUCK_CAPTCHA })),
    );
    const registry = fakeRegistry();

    expect(await search({ ...SEARCH_OPTIONS, engine: "duck" }, flow.deps, registry)).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(registry.duck.parseResults).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Search failed: duck: captcha\n");
  });

  it("does not retry when building a Bing search URL throws", async () => {
    const flow = harness(fakeSession());
    const args = {
      ...SEARCH_OPTIONS,
      engine: "bing" as const,
      query: "weather after:2026-10-01 before:2026-09-01",
    };

    expect(await search(args, flow.deps)).toBe(1);
    expect(flow.session.browser.newContext).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(
      "Search failed: bing: error: start date must not be after end date\n",
    );
  });

  it("falls back and records the failure without opening a context when building a search URL throws", async () => {
    const page = fakePage();
    const flow = harness(fakeSession(page));
    const registry = fakeRegistry();
    const buildGoogleUrl = vi.fn<Engine["buildSearchUrl"]>(() => {
      throw new Error("invalid search url");
    });
    registry.google.buildSearchUrl = buildGoogleUrl;

    expect(await search(SEARCH_OPTIONS, flow.deps, registry)).toBe(0);
    expect(buildGoogleUrl).toHaveBeenCalledExactlyOnceWith(QUERY);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(page.goto.mock.calls.map(([url]) => url)).toEqual([engines.duck.buildSearchUrl(QUERY)]);
    expect(flow.deps.stderr).not.toHaveBeenCalled();
    expect(flow.outputJson()).toMatchObject({
      engine: "duck",
      fallbacks: [{ engine: "google", reason: "error: invalid search url" }],
    });
  });

  it("reports each engine's failure when Bing search URL building throws at the end of default fallback", async () => {
    const query = "weather after:2026-10-01 before:2026-09-01";
    const pages = [
      fakePage({ html: CHALLENGE_HTML }),
      fakePage({ html: CHALLENGE_HTML }),
      failedPage(new errors.TimeoutError()),
      failedPage(new errors.TimeoutError()),
    ];
    const flow = harness(fakeSession(...pages));
    const args = { ...SEARCH_OPTIONS, query };

    expect(await search(args, flow.deps)).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(4);
    expect(pages.map((page) => page.goto.mock.calls[0]?.[0])).toEqual([
      engines.google.buildSearchUrl(query),
      engines.google.buildSearchUrl(query),
      engines.duck.buildSearchUrl(query),
      engines.duck.buildSearchUrl(query),
    ]);
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(
      "Search failed: google: captcha; duck: timeout; bing: error: start date must not be after end date\n",
    );
  });

  it("keeps the first occurrence of each URL and reranks at most ten results", async () => {
    const flow = harness(fakeSession(fakePage()));
    const registry = fakeRegistry();
    const unique = Array.from({ length: 14 }, (_, i) => ({
      rank: 100 + i,
      url: `https://example.com/${i}`,
      title: `Result ${i}`,
    }));
    registry.google.parseResults.mockReturnValueOnce([
      unique[0],
      { ...unique[0], title: "Duplicate" },
      ...unique.slice(1),
    ]);

    expect(await search(SEARCH_OPTIONS, flow.deps, registry)).toBe(0);
    expect(flow.outputJson()).toMatchObject({
      results: unique.slice(0, 10).map((result, i) => ({ ...result, rank: i + 1 })),
    });
  });

  it("prints Markdown with escaped text, angle-bracket destinations and omitted optional lines", async () => {
    const flow = harness(fakeSession(fakePage()));
    const registry = fakeRegistry();
    registry.duck.parseResults.mockReturnValueOnce([
      {
        rank: 15,
        url: "https://example.com/(a)",
        title: "[*title*]\r\n_b_",
        snippet: "`code`\n[line]",
      },
      { rank: 16, url: "https://example.com/a b" },
      { rank: 17, url: FINAL_URL, title: "Article" },
    ]);

    expect(
      await search({ ...SEARCH_OPTIONS, engine: "duck", json: false }, flow.deps, registry),
    ).toBe(0);
    expect(flow.deps.stdout).toHaveBeenCalledExactlyOnceWith(
      [
        "# weather tokyo (duck)",
        "",
        "1. [\\[\\*title\\*\\] \\_b\\_](<https://example.com/(a)>)",
        "   \\`code\\` \\[line\\]",
        "2. [https://example.com/a b](<https://example.com/a b>)",
        "3. [Article](https://example.org/article)",
        "",
      ].join("\n"),
    );
  });

  it("prints one error line when browser launch fails", async () => {
    const flow = harness(fakeSession());
    flow.deps.launch.mockReset().mockRejectedValueOnce(new Error("could not\nlaunch"));

    expect(await search(SEARCH_OPTIONS, flow.deps, fakeRegistry())).toBe(1);
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(
      "Search failed: error: could not launch\n",
    );
    expect(flow.deps.stdout).not.toHaveBeenCalled();
  });

  it("closes the session without retrying or printing after an interruption", async () => {
    const navigationStarted = deferred<void>();
    const pendingNavigation = deferred<Awaited<ReturnType<FlowPage["goto"]>>>();
    const page = fakePage();
    page.goto.mockImplementationOnce(() => {
      navigationStarted.resolve();
      return pendingNavigation.promise;
    });
    const session = fakeSession(page);
    session.contexts[0].close.mockRejectedValueOnce(new Error("already interrupted"));
    const flow = harness(session);
    const registry = fakeRegistry();

    const command = search(SEARCH_OPTIONS, flow.deps, registry);
    await navigationStarted.promise;
    session.interrupt(new Error("SIGINT"));
    await command;
    pendingNavigation.resolve({ status: () => 200 });
    await vi.advanceTimersByTimeAsync(0);

    expect(session.contexts[0].close).toHaveBeenCalledOnce();
    expect(session.close).toHaveBeenCalledOnce();
    expect(session.browser.newContext).toHaveBeenCalledOnce();
    expect(registry.google.parseResults).not.toHaveBeenCalled();
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).not.toHaveBeenCalled();
  });
});

describe("fetch flow", () => {
  it.each(["ftp://example.com/x", "not a url", "", "//example.com", "https:example.com"])(
    "rejects %j without launching a browser",
    async (url) => {
      const flow = harness(fakeSession());

      expect(await fetchPage({ url }, flow.deps)).toBe(1);
      expect(flow.deps.launch).not.toHaveBeenCalled();
      expect(flow.deps.stdout).not.toHaveBeenCalled();
      expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(
        "Fetch failed: expected an absolute http or https URL\n",
      );
    },
  );

  it.each([404, 503])("reports HTTP %i before detection and does not retry", async (status) => {
    const page = fakePage({ status, html: CHALLENGE_HTML });
    const flow = harness(fakeSession(page));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(page.content).not.toHaveBeenCalled();
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(`Fetch failed: http ${status}\n`);
  });

  it.each(["load", "networkidle"] as const)(
    "detects a challenge during the %s wait and retries in a fresh context",
    async (challengeStage) => {
      const firstPage = fakePage();
      firstPage.waitForLoadState.mockImplementation((state) =>
        state === challengeStage ? never() : Promise.resolve(),
      );
      const flow = harness(fakeSession(firstPage, fakePage({ html: ARTICLE_HTML })));

      const command = fetchPage({ url: INPUT_URL }, flow.deps);
      await vi.advanceTimersByTimeAsync(0);
      firstPage.setHtml(CHALLENGE_HTML);
      await vi.advanceTimersByTimeAsync(250);
      expect(await command).toBe(0);
      expect(firstPage.waitForLoadState).toHaveBeenLastCalledWith(challengeStage, {
        timeout: 5_000,
      });
      expect(flow.sleeps).toContain(250);
      expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
      expect(flow.deps.stderr).not.toHaveBeenCalled();
    },
  );

  it.each([
    { name: "Google", html: GOOGLE_CAPTCHA },
    { name: "Cloudflare", html: CHALLENGE_HTML },
  ])("recognizes $name challenge HTML on an ordinary URL", async ({ html }) => {
    const flow = harness(fakeSession(fakePage({ html }), fakePage({ html: ARTICLE_HTML })));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(flow.deps.stdout).toHaveBeenCalledOnce();
  });

  it.each([
    { name: "a Google /sorry/ path", url: "https://www.google.com/sorry/index", extraHtml: "" },
    { name: "DuckDuckGo HTML", url: FINAL_URL, extraHtml: DUCK_CAPTCHA },
    { name: "Bing HTML", url: FINAL_URL, extraHtml: BING_CAPTCHA },
  ])("does not treat $name as a fetch challenge", async ({ url, extraHtml }) => {
    const html = ARTICLE_HTML.replace("</body>", `${extraHtml}</body>`);
    const flow = harness(fakeSession(fakePage({ html, url })));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.deps.stdout).toHaveBeenCalledWith(expect.stringContaining(`- URL: ${url}`));
  });

  it("starts both fetch stages on time even while HTML reads are stalled", async () => {
    const page = fakePage();
    page.waitForLoadState.mockImplementation(never);
    page.content.mockResolvedValueOnce(ARTICLE_HTML).mockImplementation(never);
    const flow = harness(fakeSession(page));

    const command = fetchPage({ url: INPUT_URL }, flow.deps);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(page.waitForLoadState.mock.calls).toEqual([
      ["load", { timeout: 5_000 }],
      ["networkidle", { timeout: 5_000 }],
    ]);
    expect(page.content).toHaveBeenCalledTimes(21);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(await command).toBe(0);
    expect(page.content).toHaveBeenCalledTimes(40);
  });

  it("uses the URL paired with the newest completed fetch snapshot despite an older challenge", async () => {
    const page = fakePage({ url: FINAL_URL });
    const staleRead = deferred<string>();
    page.waitForLoadState.mockImplementation(never);
    page.content
      .mockReturnValueOnce(staleRead.promise)
      .mockResolvedValueOnce(ARTICLE_HTML)
      .mockImplementation(never);
    const flow = harness(fakeSession(page));

    const command = fetchPage({ url: INPUT_URL }, flow.deps);
    await vi.advanceTimersByTimeAsync(250);
    staleRead.resolve(CHALLENGE_HTML);
    await vi.advanceTimersByTimeAsync(0);
    page.setUrl(INPUT_URL);
    await vi.advanceTimersByTimeAsync(9_750);

    expect(await command).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.deps.stdout).toHaveBeenCalledExactlyOnceWith(
      expect.stringContaining(`- URL: ${FINAL_URL}\n\nThe northern visitors`),
    );
  });

  it("discards a fetch inspection when the URL changes during content read and adopts the next stable snapshot", async () => {
    const page = fakePage({ url: INPUT_URL, html: CHALLENGE_HTML });
    let isTransitioning = true;
    let step = 0;
    page.content.mockImplementation(async () => {
      if (isTransitioning) {
        page.setUrl(`https://example.com/redirect/${++step}`);
        return CHALLENGE_HTML;
      }
      return page.html();
    });
    const flow = harness(fakeSession(page));

    const command = fetchPage({ url: INPUT_URL }, flow.deps);
    await vi.advanceTimersByTimeAsync(0);
    isTransitioning = false;
    page.setUrl(FINAL_URL);
    page.setHtml(ARTICLE_HTML);
    await vi.advanceTimersByTimeAsync(250);

    expect(await command).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.deps.stderr).not.toHaveBeenCalled();
    expect(flow.deps.stdout).toHaveBeenCalledExactlyOnceWith(
      expect.stringContaining(`- URL: ${FINAL_URL}\n\nThe northern visitors`),
    );
  });

  it("keeps the latest stable fetch snapshot when later inspections span URL changes", async () => {
    const page = fakePage({ url: FINAL_URL, html: ARTICLE_HTML });
    let step = 0;
    page.waitForLoadState.mockImplementation(never);
    page.content.mockResolvedValueOnce(ARTICLE_HTML).mockImplementation(async () => {
      page.setUrl(`https://example.com/redirect/${++step}`);
      return CHALLENGE_HTML;
    });
    const flow = harness(fakeSession(page));

    const command = fetchPage({ url: INPUT_URL }, flow.deps);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await command).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.deps.stderr).not.toHaveBeenCalled();
    expect(flow.deps.stdout).toHaveBeenCalledExactlyOnceWith(
      expect.stringContaining(`- URL: ${FINAL_URL}\n\nThe northern visitors`),
    );
  });

  it("retries and times out when every fetch inspection spans a URL change", async () => {
    let step = 0;
    const pages = [fakePage(), fakePage()];
    for (const page of pages) {
      page.content.mockImplementation(async () => {
        page.setUrl(`https://example.com/redirect/${++step}`);
        return ARTICLE_HTML;
      });
    }
    const flow = harness(fakeSession(...pages));

    const command = fetchPage({ url: INPUT_URL }, flow.deps);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await command).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Fetch failed: timeout\n");
  });

  it.each`
    error                               | reason                          | scenario
    ${undefined}                        | ${"timeout"}                    | ${"no HTML read finishes"}
    ${new errors.TimeoutError()}        | ${"timeout"}                    | ${"the latest HTML read times out"}
    ${new Error("could not read HTML")} | ${"error: could not read HTML"} | ${"the latest HTML read fails"}
  `("reports $reason after retrying when $scenario", async ({ error, reason }) => {
    const pages = [fakePage(), fakePage()];
    for (const page of pages) {
      page.waitForLoadState.mockImplementation(never);
      if (error) page.content.mockResolvedValueOnce(ARTICLE_HTML).mockRejectedValue(error);
      else page.content.mockImplementation(never);
    }
    const flow = harness(fakeSession(...pages));

    const command = fetchPage({ url: INPUT_URL }, flow.deps);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(await command).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(`Fetch failed: ${reason}\n`);
  });

  it("does not retry if a newer fetch read succeeds after an earlier failure", async () => {
    const page = fakePage({ html: ARTICLE_HTML });
    page.content.mockRejectedValueOnce(new errors.TimeoutError());
    const flow = harness(fakeSession(page));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(0);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.deps.stderr).not.toHaveBeenCalled();
  });

  it("relaunches when a fetch HTML read fails after a disconnect", async () => {
    const page = fakePage();
    page.waitForLoadState.mockImplementation(never);
    page.content.mockRejectedValueOnce(new Error("disconnected"));
    const first = fakeSession(page);
    first.browser.isConnected.mockReturnValue(false);
    const flow = harness(first, fakeSession(fakePage({ html: ARTICLE_HTML })));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(0);
    expect(flow.deps.launch).toHaveBeenCalledTimes(2);
    expect(first.close).toHaveBeenCalledOnce();
  });

  it("reports a second challenge after a single retry", async () => {
    const flow = harness(
      fakeSession(fakePage({ html: CHALLENGE_HTML }), fakePage({ html: CHALLENGE_HTML })),
    );

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Fetch failed: captcha\n");
    expect(flow.deps.stdout).not.toHaveBeenCalled();
  });

  it.each`
    secondError                  | reason                  | scenario
    ${new errors.TimeoutError()} | ${"timeout"}            | ${"a timeout"}
    ${new Error("closed\npage")} | ${"error: closed page"} | ${"another error"}
  `("reports $scenario when navigation fails again", async ({ secondError, reason }) => {
    const flow = harness(
      fakeSession(failedPage(new Error("lost request")), failedPage(secondError)),
    );

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledTimes(2);
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith(`Fetch failed: ${reason}\n`);
  });

  it("retries a fetch after an open timeout without waiting for context cleanup to settle", async () => {
    const firstPage = fakePage();
    firstPage.goto.mockImplementation(never);
    const session = fakeSession(firstPage, fakePage({ html: ARTICLE_HTML }));
    const pendingClose = deferred<void>();
    session.contexts[0].close.mockReturnValueOnce(pendingClose.promise);
    session.contexts[1].close.mockImplementation(never);
    const flow = harness(session);

    const command = fetchPage({ url: INPUT_URL }, flow.deps);
    await vi.advanceTimersByTimeAsync(30_000);
    expect(await command).toBe(0);
    expect(session.browser.newContext).toHaveBeenCalledTimes(2);
    for (const context of session.contexts) expect(context.close).toHaveBeenCalledOnce();
    expect(session.close).toHaveBeenCalledOnce();
    expect(flow.deps.stdout).toHaveBeenCalledExactlyOnceWith(
      expect.stringContaining(`- URL: ${FINAL_URL}\n\nThe northern visitors`),
    );

    pendingClose.reject(new Error("closed after session teardown"));
    await vi.advanceTimersByTimeAsync(0);
    expect(flow.deps.stderr).not.toHaveBeenCalled();
  });

  it("returns the final fetch timeout failure when open times out and context cleanup never settles", async () => {
    const pages = [fakePage(), fakePage()];
    for (const page of pages) page.goto.mockImplementation(never);
    const session = fakeSession(...pages);
    for (const context of session.contexts) context.close.mockImplementation(never);
    const flow = harness(session);

    const command = fetchPage({ url: INPUT_URL }, flow.deps);
    await vi.advanceTimersByTimeAsync(60_000);
    expect(await command).toBe(1);
    expect(session.browser.newContext).toHaveBeenCalledTimes(2);
    for (const context of session.contexts) expect(context.close).toHaveBeenCalledOnce();
    expect(session.close).toHaveBeenCalledOnce();
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Fetch failed: timeout\n");
  });

  it("reports no content from actual extraction and does not retry", async () => {
    const flow = harness(fakeSession(fakePage({ html: EMPTY_HTML })));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(1);
    expect(flow.session.browser.newContext).toHaveBeenCalledOnce();
    expect(flow.deps.stdout).not.toHaveBeenCalled();
    expect(flow.deps.stderr).toHaveBeenCalledExactlyOnceWith("Fetch failed: no content\n");
  });

  it("uses the page URL after navigation as the final URL", async () => {
    const page = fakePage({ html: ARTICLE_HTML, url: INPUT_URL });
    page.goto.mockImplementationOnce(async () => {
      page.url.mockReturnValue(FINAL_URL);
      return { status: () => 200 };
    });
    const flow = harness(fakeSession(page));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(0);
    expect(flow.deps.stdout).toHaveBeenCalledExactlyOnceWith(
      expect.stringContaining(`\n- URL: ${FINAL_URL}\n`),
    );
  });

  it("extracts Markdown and the metadata title from the HTML", async () => {
    const flow = harness(fakeSession(fakePage({ html: ARTICLE_HTML })));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(0);
    const [heading, , body] = flow.deps.stdout.mock.calls[0][0].split("\n\n");
    expect(heading).toBe("# Example Field Guide");
    expect(body).toContain("The northern visitors arrive in early spring.");
  });

  it("continues to extraction without a heading when the load state times out and title is missing", async () => {
    const html = ARTICLE_HTML.replace("<title>Example Field Guide</title>", "");
    const page = fakePage({ html });
    page.waitForLoadState.mockRejectedValue(new errors.TimeoutError());
    const flow = harness(fakeSession(page));

    expect(await fetchPage({ url: INPUT_URL }, flow.deps)).toBe(0);
    expect(flow.deps.stdout).toHaveBeenCalledExactlyOnceWith(
      expect.stringMatching(/^- URL: https:\/\/example\.org\/article\n\nThe northern visitors/),
    );
  });
});

interface PageFixture {
  url?: string;
  html?: string;
  status?: number;
}

function fakePage({ url = FINAL_URL, html = SEARCH_HTML, status = 200 }: PageFixture = {}) {
  let currentHtml = html;
  let currentUrl = url;
  return {
    setHtml(nextHtml: string) {
      currentHtml = nextHtml;
    },
    setUrl(nextUrl: string) {
      currentUrl = nextUrl;
    },
    html: () => currentHtml,
    goto: vi.fn<FlowPage["goto"]>().mockResolvedValue({ status: () => status }),
    content: vi.fn<FlowPage["content"]>(async () => currentHtml),
    url: vi.fn<FlowPage["url"]>(() => currentUrl),
    close: vi.fn<FlowPage["close"]>().mockResolvedValue(undefined),
    waitForLoadState: vi.fn<FlowPage["waitForLoadState"]>().mockResolvedValue(undefined),
  };
}

function failedPage(error: Error) {
  const page = fakePage();
  page.goto.mockRejectedValue(error);
  return page;
}

function fakeSession(...pages: ReturnType<typeof fakePage>[]) {
  const contexts = pages.map((page) => ({
    newPage: vi.fn(async () => page),
    close: vi.fn(async () => {}),
  }));
  const newContext = vi.fn(async (): Promise<(typeof contexts)[number]> => {
    throw new Error("Unexpected additional attempt");
  });
  for (const context of contexts) newContext.mockResolvedValueOnce(context);
  const interrupted = deferred<never>();

  return {
    browser: { newContext, isConnected: vi.fn().mockReturnValue(true) },
    contexts,
    close: vi.fn(async () => {}),
    interrupted: interrupted.promise,
    interrupt: interrupted.reject,
  };
}

function harness(
  session: ReturnType<typeof fakeSession>,
  ...rest: ReturnType<typeof fakeSession>[]
) {
  const epoch = Date.now();
  let offsetMs = 0;
  const sleeps: number[] = [];
  const launch = vi
    .fn<BrowserFlowDeps["launch"]>()
    .mockRejectedValue(new Error("Unexpected launch"));
  for (const next of [session, ...rest]) launch.mockResolvedValueOnce(next);

  const deps = {
    launch,
    clock: {
      now: () => Date.now() - epoch + offsetMs,
      sleep(ms: number, signal: AbortSignal) {
        sleeps.push(ms);
        return fakeSleep(ms, signal);
      },
    },
    stdout: vi.fn<(text: string) => void>(),
    stderr: vi.fn<(text: string) => void>(),
  };
  return {
    deps,
    sleeps,
    session,
    advance(ms: number) {
      offsetMs += ms;
    },
    outputJson(): unknown {
      const stdout = deps.stdout.mock.calls.map(([chunk]) => chunk).join("");
      return JSON.parse(stdout);
    },
  };
}

function fakeSleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    signal.throwIfAborted();
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    signal.addEventListener("abort", onAbort, { once: true });

    function onAbort() {
      clearTimeout(timer);
      reject(signal.reason);
    }
  });
}

function never(): Promise<never> {
  return new Promise(() => {});
}

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((resolvePromise, rejectPromise) => {
    resolve = resolvePromise;
    reject = rejectPromise;
  });
  return { promise, resolve, reject };
}

function fakeRegistry() {
  function withParser(name: EngineName) {
    return { ...engines[name], parseResults: vi.fn<Engine["parseResults"]>(() => [RESULT]) };
  }

  return { google: withParser("google"), duck: withParser("duck"), bing: withParser("bing") };
}
