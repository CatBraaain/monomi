import { bingEngine } from "./bing.js";
import { duckEngine } from "./duck.js";
import { googleEngine } from "./google.js";
import type { Engine, EngineName } from "./types.js";

export const engineOrder: readonly EngineName[] = ["google", "duck", "bing"];

export const engines: Readonly<Record<EngineName, Engine>> = {
  google: googleEngine,
  duck: duckEngine,
  bing: bingEngine,
};
