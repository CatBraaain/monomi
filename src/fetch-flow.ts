import type { ExtractResultNapi } from "trafilatura";
import type { FetchArgs } from "./args.js";
import {
  type BrowserFlowDeps,
  type FlowClock,
  type OpenedPage,
  type Outcome,
  type PageSnapshot,
  createPageInspector,
  failure,
  isTimeoutError,
  navigationFailure,
  pollPage,
  reportFailure,
  runBrowserCommand,
  singleLine,
} from "./browser-flow.js";
import { hasChallengeHtml } from "./detect.js";

const LOAD_WAIT_MS = 5_000;
const HTTP_CLIENT_ERROR = 400;
const HTTP_SERVER_ERROR_MAX = 599;
const ABSOLUTE_HTTP_URL = /^https?:\/\/[^/\\?#\s]/i;

export async function fetchPage({ url }: FetchArgs, deps: BrowserFlowDeps): Promise<number> {
  const validatedUrl = parseHttpUrl(url)?.href;
  if (validatedUrl === undefined) {
    return reportFailure("Fetch", "expected an absolute http or https URL", deps);
  }

  return runBrowserCommand("Fetch", deps, async (attempt) => {
    const first = await attemptFetch(validatedUrl);
    return first.ok || first.retry === "never" ? first : attemptFetch(validatedUrl);

    function attemptFetch(href: string): Promise<Outcome<string>> {
      return attempt(href, async (opened) => {
        const { status, signal } = opened;
        if (
          status !== undefined &&
          status >= HTTP_CLIENT_ERROR &&
          status <= HTTP_SERVER_ERROR_MAX
        ) {
          return failure(`http ${status}`);
        }

        const snapshot = await waitForFetchPage(opened, deps.clock);
        signal.throwIfAborted();
        if (!snapshot.ok) return snapshot;
        return extractMarkdown(snapshot.value);
      });
    }
  });
}

function parseHttpUrl(input: string): URL | null {
  const trimmed = input.trim();
  if (!ABSOLUTE_HTTP_URL.test(trimmed)) return null;
  return URL.parse(trimmed);
}

async function waitForFetchPage(
  opened: OpenedPage,
  clock: FlowClock,
): Promise<Outcome<PageSnapshot>> {
  const { page, signal } = opened;
  const inspector = createPageInspector<PageSnapshot>(opened, (snapshot) => {
    if (hasChallengeHtml({ html: snapshot.html, rules: ["cloudflare", "google"] })) {
      return { outcome: failure("captcha", "challenge"), isTerminal: true };
    }
    return { outcome: { ok: true, value: snapshot }, isTerminal: false };
  });

  try {
    await waitForStage("load");
    if (!inspector.isTerminal) await waitForStage("networkidle");
  } catch (error) {
    return navigationFailure(error);
  }
  return inspector.outcome;

  async function waitForStage(state: "load" | "networkidle"): Promise<void> {
    signal.throwIfAborted();
    const deadline = clock.now() + LOAD_WAIT_MS;
    const until = page
      .waitForLoadState(state, { timeout: LOAD_WAIT_MS })
      .catch((error: unknown) => {
        if (!isTimeoutError(error)) throw error;
      });
    await pollPage({ clock, signal, deadline, until }, inspector.inspect);
    if (state === "networkidle" && !inspector.isTerminal && clock.now() < deadline) {
      await pollPage({ clock, signal, deadline }, async (window) => {
        if (await inspector.inspect(window)) window.finish();
      });
    }
  }
}

async function extractMarkdown({ html, url }: PageSnapshot): Promise<Outcome<string>> {
  const { extract } = await import("trafilatura");
  const extracted: ExtractResultNapi = extract(html, { outputMarkdown: true });
  const body = extracted.contentMarkdown?.trim();
  if (!body) return failure("no content");
  const title = singleLine(extracted.metadata.title ?? "").trim();
  const heading = title === "" ? "" : `# ${title}\n\n`;
  return { ok: true, value: `${heading}- URL: ${url}\n\n${body}\n` };
}
