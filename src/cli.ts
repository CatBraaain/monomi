#!/usr/bin/env node
import { parseArgs } from "./args.js";
import { errorMessage } from "./browser-flow.js";
import { runFetch } from "./commands/fetch.js";
import { runSearch } from "./commands/search.js";
import { runServe } from "./commands/serve.js";
import { runServeStart } from "./commands/serve-start.js";
import { runServeStop } from "./commands/serve-stop.js";
import { formatUsage } from "./usage.js";

const ERROR_EXIT_CODE = 1;
const SUCCESS_EXIT_CODE = 0;

async function main(argv: string[]): Promise<number> {
  const result = parseArgs(argv);

  if (!result.ok) {
    process.stderr.write(formatUsage(result.usage));
    return ERROR_EXIT_CODE;
  }

  switch (result.command) {
    case "help":
      process.stdout.write(formatUsage("full"));
      return SUCCESS_EXIT_CODE;
    case "search":
      return runSearch(result.args);
    case "fetch":
      return runFetch(result.args);
    case "serve":
      return runServe(result.args);
    case "serve-start":
      return runServeStart(result.args);
    case "serve-stop":
      return runServeStop(result.args);
  }
}

async function exitWithCode(exitCode: number): Promise<never> {
  await Promise.all([flushStream(process.stdout), flushStream(process.stderr)]);
  process.exit(exitCode);
}

function flushStream(stream: NodeJS.WriteStream): Promise<void> {
  return new Promise((resolve, reject) => {
    stream.write("", (error) => {
      if (error) {
        reject(error);
      } else {
        resolve();
      }
    });
  });
}

async function runCli(): Promise<number> {
  try {
    return await main(process.argv.slice(2));
  } catch (error) {
    process.stderr.write(`${errorMessage(error)}\n`);
    return ERROR_EXIT_CODE;
  }
}

await exitWithCode(await runCli());
