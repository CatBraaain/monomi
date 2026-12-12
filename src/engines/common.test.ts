import { describe, expect, it } from "vite-plus/test";
import { decodeUrlPath, normalizeWhitespace, parseUrl } from "./common.js";

describe("normalizeWhitespace", () => {
  it.each`
    text               | expected           | scenario
    ${"a  b"}          | ${"a b"}           | ${"collapses runs of spaces"}
    ${"  a\n\tb \n"}   | ${"a b"}           | ${"trims leading and trailing whitespace including newlines and tabs"}
    ${"a\u0085b"}      | ${"a b"}           | ${"treats NEXT LINE (U+0085) as whitespace"}
    ${"\u0085a\u0085"} | ${"a"}             | ${"trims leading and trailing U+0085"}
    ${"a\u00a0b"}      | ${"a b"}           | ${"treats a non-breaking space as whitespace"}
    ${"a\ufeffb"}      | ${"a\ufeffb"}      | ${"does not treat BOM (U+FEFF) as whitespace"}
    ${"\ufeffa\ufeff"} | ${"\ufeffa\ufeff"} | ${"keeps leading and trailing U+FEFF intact"}
    ${""}              | ${""}              | ${"keeps an empty string empty"}
    ${"   "}           | ${""}              | ${"returns an empty string for whitespace only"}
  `("$scenario", ({ text, expected }) => {
    expect(normalizeWhitespace(text)).toBe(expected);
  });
});

describe("decodeUrlPath", () => {
  it.each`
    pathname           | expected   | scenario
    ${"/ck/a"}         | ${"/ck/a"} | ${"keeps a plain path unchanged"}
    ${"/%63k/a"}       | ${"/ck/a"} | ${"decodes percent-encoded ASCII characters"}
    ${"/%63%6B%2F%61"} | ${"/ck/a"} | ${"decodes percent-encoded slashes"}
    ${"/ck/%ZZ"}       | ${null}    | ${"returns null for malformed percent-encoding"}
    ${"/ck/%FF"}       | ${null}    | ${"returns null for invalid UTF-8 byte sequences"}
  `("$scenario", ({ pathname, expected }) => {
    expect(decodeUrlPath(pathname)).toBe(expected);
  });
});

describe("parseUrl", () => {
  it("parses an absolute URL and resolves a relative URL against a base", () => {
    expect(parseUrl("https://example.test/a")?.href).toBe("https://example.test/a");
    expect(parseUrl("/path?x=1", "https://example.test/dir")?.href).toBe(
      "https://example.test/path?x=1",
    );
  });

  it("returns null for an invalid URL", () => {
    expect(parseUrl("not a url")).toBeNull();
  });
});
