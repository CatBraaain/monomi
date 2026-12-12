import { describe, expect, it } from "vite-plus/test";
import { parseArgs } from "./args.js";

describe("parseArgs: usage errors", () => {
  it.each`
    args                                                       | usage       | scenario
    ${[]}                                                      | ${"full"}   | ${"no arguments"}
    ${["foo"]}                                                 | ${"full"}   | ${"unknown subcommand"}
    ${["--help", "search"]}                                    | ${"full"}   | ${"--help with another argument"}
    ${["search"]}                                              | ${"search"} | ${"search without a query"}
    ${["search", "--json"]}                                    | ${"search"} | ${"search with flags but no query"}
    ${["search", ""]}                                          | ${"search"} | ${"search with an empty query"}
    ${["search", "a", "b"]}                                    | ${"search"} | ${"search with two positionals"}
    ${["search", "a", "b", "c"]}                               | ${"search"} | ${"search with three positionals"}
    ${["search", "q", "--foo"]}                                | ${"search"} | ${"search with an unknown flag"}
    ${["search", "q", "--engine=google"]}                      | ${"search"} | ${"search with --flag=value instead of a space"}
    ${["search", "q", "--json=1"]}                             | ${"search"} | ${"search with a value glued to a boolean flag"}
    ${["search", "q", "--engine"]}                             | ${"search"} | ${"search with --engine but no value"}
    ${["search", "q", "--engine", "foo"]}                      | ${"search"} | ${"search with an engine outside google/duck/bing"}
    ${["search", "q", "--engine", "Google"]}                   | ${"search"} | ${"search with an engine in different case"}
    ${["search", "q", "--engine", ""]}                         | ${"search"} | ${"search with an empty engine"}
    ${["search", "q", "--engine", "bad", "--engine", "bing"]}  | ${"search"} | ${"search with an invalid engine before a valid engine"}
    ${["fetch"]}                                               | ${"fetch"}  | ${"fetch without a url"}
    ${["fetch", "a", "b"]}                                     | ${"fetch"}  | ${"fetch with two positionals"}
    ${["fetch", "https://example.com", "--foo"]}               | ${"fetch"}  | ${"fetch with an unknown flag"}
    ${["serve", "restart"]}                                    | ${"serve"}  | ${"serve with an unknown action"}
    ${["serve", "start", "stop"]}                              | ${"serve"}  | ${"serve start with a positional"}
    ${["serve", "--foo"]}                                      | ${"serve"}  | ${"serve with an unknown flag"}
    ${["serve", "--port"]}                                     | ${"serve"}  | ${"serve with --port but no value"}
    ${["serve", "--port", "0"]}                                | ${"serve"}  | ${"serve with port 0"}
    ${["serve", "--port", "65536"]}                            | ${"serve"}  | ${"serve with port 65536"}
    ${["serve", "--port", "abc"]}                              | ${"serve"}  | ${"serve with a non-numeric port"}
    ${["serve", "--port", "1.5"]}                              | ${"serve"}  | ${"serve with a fractional port"}
    ${["serve", "--port", "-1"]}                               | ${"serve"}  | ${"serve with a negative port"}
    ${["serve", "--port", ""]}                                 | ${"serve"}  | ${"serve with an empty port"}
    ${["serve", "--port", "0", "--port", "9379"]}              | ${"serve"}  | ${"serve with an invalid port before a valid port"}
    ${["serve", "start", "--port", "x"]}                       | ${"serve"}  | ${"serve start with an invalid port"}
    ${["serve", "start", "--port", "65536", "--port", "9379"]} | ${"serve"}  | ${"serve start with an invalid port before a valid port"}
    ${["serve", "stop", "--port", "1.5", "--port", "9379"]}    | ${"serve"}  | ${"serve stop with an invalid port before a valid port"}
    ${["serve", "stop", "--playwright-core", "x"]}             | ${"serve"}  | ${"serve stop with --playwright-core"}
  `("reports $usage usage when called with $scenario", ({ args, usage }) => {
    expect(parseArgs(args)).toStrictEqual({ ok: false, usage });
  });
});

describe("parseArgs: valid arguments", () => {
  it("accepts --help only when it is the only argument", () => {
    expect(parseArgs(["--help"])).toStrictEqual({ ok: true, command: "help" });
  });

  it.each`
    args                                                               | command          | commandArgs                                                   | scenario
    ${["search", "q"]}                                                 | ${"search"}      | ${{ query: "q", engine: undefined, json: false }}             | ${"search with a query"}
    ${["search", "q", "--engine", "google"]}                           | ${"search"}      | ${{ query: "q", engine: "google", json: false }}              | ${"search with --engine google"}
    ${["search", "q", "--engine", "duck"]}                             | ${"search"}      | ${{ query: "q", engine: "duck", json: false }}                | ${"search with --engine duck"}
    ${["search", "q", "--engine", "bing"]}                             | ${"search"}      | ${{ query: "q", engine: "bing", json: false }}                | ${"search with --engine bing"}
    ${["search", "q", "--engine", "duck", "--engine", "bing"]}         | ${"search"}      | ${{ query: "q", engine: "bing", json: false }}                | ${"search using the last of two valid engines"}
    ${["search", "q", "--json"]}                                       | ${"search"}      | ${{ query: "q", engine: undefined, json: true }}              | ${"search with --json"}
    ${["search", "--json", "q"]}                                       | ${"search"}      | ${{ query: "q", engine: undefined, json: true }}              | ${"search with --json before the query"}
    ${["search", "--engine", "google", "q"]}                           | ${"search"}      | ${{ query: "q", engine: "google", json: false }}              | ${"search with --engine before the query"}
    ${["search", "--engine", "google", "--json", "q"]}                 | ${"search"}      | ${{ query: "q", engine: "google", json: true }}               | ${"search with both flags before the query"}
    ${["search", "--json", "--engine", "bing", "q"]}                   | ${"search"}      | ${{ query: "q", engine: "bing", json: true }}                 | ${"search with both flags before the query, swapped"}
    ${["search", "q", "--json", "--engine", "duck"]}                   | ${"search"}      | ${{ query: "q", engine: "duck", json: true }}                 | ${"search with both flags after the query"}
    ${["fetch", "https://example.com/"]}                               | ${"fetch"}       | ${{ url: "https://example.com/" }}                            | ${"fetch with a url"}
    ${["fetch", ""]}                                                   | ${"fetch"}       | ${{ url: "" }}                                                | ${"fetch with an empty url, which is left for runFetch to reject"}
    ${["serve"]}                                                       | ${"serve"}       | ${{ port: 9379, playwrightCore: undefined }}                  | ${"serve with the default port"}
    ${["serve", "--port", "8080"]}                                     | ${"serve"}       | ${{ port: 8080, playwrightCore: undefined }}                  | ${"serve with --port"}
    ${["serve", "--port", "1"]}                                        | ${"serve"}       | ${{ port: 1, playwrightCore: undefined }}                     | ${"serve with the lowest port"}
    ${["serve", "--port", "65535"]}                                    | ${"serve"}       | ${{ port: 65535, playwrightCore: undefined }}                 | ${"serve with the highest port"}
    ${["serve", "--port", "8080", "--port", "8081"]}                   | ${"serve"}       | ${{ port: 8081, playwrightCore: undefined }}                  | ${"serve using the last of two valid ports"}
    ${["serve", "--playwright-core", "/path/to/playwright-core"]}      | ${"serve"}       | ${{ port: 9379, playwrightCore: "/path/to/playwright-core" }} | ${"serve with --playwright-core"}
    ${["serve", "--playwright-core", "/p", "--port", "8080"]}          | ${"serve"}       | ${{ port: 8080, playwrightCore: "/p" }}                       | ${"serve with --playwright-core before --port"}
    ${["serve", "start"]}                                              | ${"serve-start"} | ${{ port: 9379, playwrightCore: undefined }}                  | ${"serve start with the default port"}
    ${["serve", "start", "--port", "8080"]}                            | ${"serve-start"} | ${{ port: 8080, playwrightCore: undefined }}                  | ${"serve start with --port"}
    ${["serve", "start", "--port", "8080", "--playwright-core", "/p"]} | ${"serve-start"} | ${{ port: 8080, playwrightCore: "/p" }}                       | ${"serve start with both flags"}
    ${["serve", "start", "--port", "8080", "--port", "8081"]}          | ${"serve-start"} | ${{ port: 8081, playwrightCore: undefined }}                  | ${"serve start using the last of two valid ports"}
    ${["serve", "stop"]}                                               | ${"serve-stop"}  | ${{ port: 9379 }}                                             | ${"serve stop with the default port"}
    ${["serve", "stop", "--port", "8080"]}                             | ${"serve-stop"}  | ${{ port: 8080 }}                                             | ${"serve stop with --port"}
    ${["serve", "stop", "--port", "8080", "--port", "8081"]}           | ${"serve-stop"}  | ${{ port: 8081 }}                                             | ${"serve stop using the last of two valid ports"}
  `("parses $scenario", ({ args, command, commandArgs }) => {
    expect(parseArgs(args)).toStrictEqual({ ok: true, command, args: commandArgs });
  });
});
