import type { FetchArgs } from "../args.js";
import { nodeFlowDeps } from "../browser-flow.js";
import { fetchPage } from "../fetch-flow.js";

export async function runFetch(args: FetchArgs): Promise<number> {
  return fetchPage(args, nodeFlowDeps);
}
