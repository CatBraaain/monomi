import type { SearchArgs } from "../args.js";
import { nodeFlowDeps } from "../browser-flow.js";
import { search } from "../search-flow.js";

export async function runSearch(args: SearchArgs): Promise<number> {
  return search(args, nodeFlowDeps);
}
