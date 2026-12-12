import type { SearchArgs } from "./args.js";
import {
  type BrowserFlowDeps,
  type FlowClock,
  type OpenedPage,
  type Outcome,
  createPageInspector,
  errorReason,
  failure,
  pollPage,
  runBrowserCommand,
  singleLine,
} from "./browser-flow.js";
import { isChallengePage } from "./detect.js";
import { engineOrder, engines } from "./engines/index.js";
import type { Engine, EngineName, SearchResult } from "./engines/types.js";

const RESULT_WAIT_MS = 5_000;
const RESULT_LIMIT = 10;

interface SearchSuccess {
  tookMs: number;
  results: SearchResult[];
}

interface SearchFailure {
  engine: EngineName;
  reason: string;
}

interface SearchOutput extends SearchSuccess {
  query: string;
  engine: EngineName;
  fallbacks: SearchFailure[];
}

export async function search(
  { query, engine: onlyEngine, json }: SearchArgs,
  deps: BrowserFlowDeps,
  registry = engines,
): Promise<number> {
  const names = onlyEngine === undefined ? engineOrder : [onlyEngine];
  return runBrowserCommand("Search", deps, async (attempt) => {
    const lastFailures: SearchFailure[] = [];
    const fallbacks: SearchFailure[] = [];
    for (const name of names) {
      const engine = registry[name];
      const url = buildUrl(engine, query);
      const first = url.ok ? await attemptSearch(url.value) : url;
      if (!first.ok) fallbacks.push({ engine: name, reason: first.reason });

      let last = first;
      if (url.ok && !first.ok && first.retry !== "never") {
        last = await attemptSearch(url.value);
        if (!last.ok) fallbacks.push({ engine: name, reason: last.reason });
      }

      if (last.ok) {
        const output: SearchOutput = { query, engine: name, ...last.value, fallbacks };
        return { ok: true, value: json ? `${JSON.stringify(output)}\n` : formatMarkdown(output) };
      }
      lastFailures.push({ engine: name, reason: last.reason });

      function attemptSearch(searchUrl: string): Promise<Outcome<SearchSuccess>> {
        return attempt(searchUrl, (opened) => waitForSearchPage(opened, engine, deps.clock));
      }
    }
    return failure(lastFailures.map(({ engine, reason }) => `${engine}: ${reason}`).join("; "));
  });
}

function buildUrl(engine: Engine, query: string): Outcome<string> {
  try {
    return { ok: true, value: engine.buildSearchUrl(query) };
  } catch (error) {
    return failure(errorReason(error));
  }
}

async function waitForSearchPage(
  opened: OpenedPage,
  engine: Engine,
  clock: FlowClock,
): Promise<Outcome<SearchSuccess>> {
  const { signal, startedAt } = opened;
  const deadline = clock.now() + RESULT_WAIT_MS;
  const inspector = createPageInspector<SearchSuccess>(opened, ({ html, url }) => {
    if (isChallengePage({ html, url, rules: [engine.name, "cloudflare"] })) {
      return { outcome: failure("captcha", "challenge"), isTerminal: true };
    }
    try {
      const parsed = engine.parseResults(html, url);
      const tookMs = Math.round(clock.now() - startedAt);
      if (parsed.length === 0) return { outcome: failure("no results"), isTerminal: false };
      const results = topResults(parsed);
      return { outcome: { ok: true, value: { tookMs, results } }, isTerminal: true };
    } catch (error) {
      return { outcome: failure(errorReason(error)), isTerminal: true };
    }
  });

  await pollPage({ clock, signal, deadline }, inspector.inspect);
  signal.throwIfAborted();
  return inspector.outcome;
}

function topResults(parsed: SearchResult[]): SearchResult[] {
  const seen = new Set<string>();
  const results: SearchResult[] = [];
  for (const { url, title, snippet } of parsed) {
    if (seen.has(url)) continue;
    seen.add(url);
    results.push({ rank: results.length + 1, title, url, snippet });
    if (results.length === RESULT_LIMIT) break;
  }
  return results;
}

function formatMarkdown({ query, engine, results }: SearchOutput): string {
  const lines = [`# ${singleLine(query)} (${engine})`, ""];
  for (const { rank, url, title, snippet } of results) {
    const destination = /[()\s]/.test(url) ? `<${url}>` : url;
    lines.push(`${rank}. [${escapeMarkdown(title ?? url)}](${destination})`);
    if (snippet !== undefined) lines.push(`   ${escapeMarkdown(snippet)}`);
  }
  return `${lines.join("\n")}\n`;
}

function escapeMarkdown(text: string): string {
  return singleLine(text).replace(/[`*_[\]]/g, "\\$&");
}
