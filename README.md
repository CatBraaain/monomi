# stealthserp

stealthserp is a CLI that searches the web and fetches page content with [Camoufox](https://www.npmjs.com/package/camoufox). No API keys are required. Developers and coding agents can run these commands from the terminal:

- `search`: Output search results as Markdown or JSON.
- `fetch`: Output the main content of a web page as Markdown.
- `serve`: Start a local Playwright server so tools such as `playwright-cli` can control the browser.

## Requirements

- Node.js 22.15.0 or later.
- Linux: GTK3, Pango, NSS, dbus, ALSA, and X11 shared libraries (`libXcomposite`, `libXdamage`, `libXrandr`).

On Linux, stealthserp starts the browser on a virtual display if `Xvfb` is in `PATH`, or in headless mode if `Xvfb` is missing. On macOS and Windows, it uses headless mode. In all cases, no browser window appears on screen.

If the Camoufox binary is missing, the official launcher downloads, verifies, and extracts it to the OS default cache directory (`~/.cache/camoufox` on Linux) on the first browser launch. It also fetches model data for browser fingerprint generation. On WSL2, the browser download is about 1.2 GB and the extracted model data is about 200 MB. Initial browser download, verification, and extraction take extra time and are excluded from the 60-second browser launch timeout.

To use an existing Camoufox binary, set `CAMOUFOX_EXECUTABLE_PATH` to the executable path (for example on Linux: `CAMOUFOX_EXECUTABLE_PATH=/path/to/camoufox-bin stealthserp search "weather tokyo"`). When this environment variable is unset, stealthserp uses `camoufox-bin` in the cache directory if it exists. Otherwise, the official launcher resolves the binary location.

## Installation

```sh
npm install -g stealthserp
stealthserp --help
```

`--help` prints the commands and options. To run without installing globally, start the command with `npx stealthserp`, for example `npx stealthserp --help`.

## Usage

See the [CLI specification](SPEC.md) for full details.

### Search the web: `search`

```sh
stealthserp search "weather tokyo"
stealthserp search "weather tokyo" --json
```

`search` tries Google (`google`), DuckDuckGo (`duck`), and Bing (`bing`) in that order. It outputs up to 10 organic results from the first search engine that succeeds. Ads are excluded. If a CAPTCHA or challenge page still appears after a retry, or if a search engine returns no results, `search` moves to the next search engine. If all search engines fail, the command exits with an error. Pass `--engine <name>` (for example, `stealthserp search "weather tokyo" --engine duck`) to try only that search engine.

The default output format is Markdown. Example output from DuckDuckGo (first result only):

```markdown
# weather tokyo (duck)

1. [Tokyo, Tokyo, Japan Weather Forecast | AccuWeather](https://www.accuweather.com/en/jp/tokyo/226396/weather-forecast/226396)
   Tokyo, Tokyo, Japan Weather Forecast, with current conditions, wind, air quality, and what to expect for the next 3 days.
```

`--json` outputs a single JSON object. `tookMs` is the duration of the successful attempt in milliseconds. `fallbacks` lists failed attempts before success in attempt order. The same search engine can appear more than once; `fallbacks` is an empty array when no attempts failed.

Example captured on WSL2 on 2026-12-11, where Google showed a CAPTCHA and `search` fell back to DuckDuckGo (pretty-printed, showing only the first entry in `results`):

```json
{
  "query": "weather tokyo",
  "engine": "duck",
  "tookMs": 1816,
  "results": [
    {
      "rank": 1,
      "title": "Tokyo, Tokyo, Japan Weather Forecast | AccuWeather",
      "url": "https://www.accuweather.com/en/jp/tokyo/226396/weather-forecast/226396",
      "snippet": "Tokyo, Tokyo, Japan Weather Forecast, with current conditions, wind, air quality, and what to expect for the next 3 days."
    }
  ],
  "fallbacks": [
    { "engine": "google", "reason": "captcha" },
    { "engine": "google", "reason": "captcha" }
  ]
}
```

### Fetch page content: `fetch`

```sh
stealthserp fetch https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Overview
```

Pass an absolute `http:` or `https:` URL. [trafilatura](https://www.npmjs.com/package/trafilatura) extracts the main content of the page. If the URL redirects, the output uses the final URL. The command fails if a CAPTCHA or challenge page still appears after a retry, or if no content can be extracted.

Example output (starts with `- URL:` if no title is found):

```markdown
# An overview of HTTP

- URL: https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Overview

HTTP is a protocol for fetching resources such as HTML documents.
```

### Start a Playwright server: `serve`

- `stealthserp serve`: Start the server in the foreground and print the WebSocket URL when it is ready.
- `stealthserp serve start`: Start the server in the background, print the WebSocket URL when it is ready, and exit while the server keeps running.
- `stealthserp serve stop`: Stop the server on the specified port.

By default, startup prints one line with the following WebSocket URL. The server accepts local connections only.

```text
ws://127.0.0.1:9379/camoufox
```

Use `--port <port>` to choose another port. Pass the same port when stopping the server (for example, `stealthserp serve stop --port 9380`).

`serve` launches the server with the `playwright-core` used by `playwright-cli` in `PATH`. If stealthserp cannot find it automatically, pass the package root of the client's `playwright-core` with `--playwright-core <path>` (for example, `stealthserp serve --playwright-core <path>`).

The state file (`serve-<port>.json`) and the log file for servers started with `serve start` (`serve-<port>.log`) are stored in the `stealthserp` directory under the OS default state directory. On Linux, stealthserp uses `$XDG_STATE_HOME/stealthserp` if `XDG_STATE_HOME` is an absolute path, or `~/.local/state/stealthserp` otherwise. `serve start` prints the log file path to stderr. In foreground mode, server logs go directly to stderr.

## Connect with playwright-cli

1. If `playwright-cli` is not installed, run `npm install -g @playwright/cli@latest`.
2. Run `stealthserp serve start`.
3. In the directory where you run `playwright-cli`, add the following `browser` configuration to `.playwright/cli.config.json` (for example on Linux or macOS: `mkdir -p .playwright && vi .playwright/cli.config.json`). If you used a custom port, set `remoteEndpoint` to the WebSocket URL printed on startup.

   ```json
   {
     "browser": {
       "browserName": "firefox",
       "remoteEndpoint": "ws://127.0.0.1:9379/camoufox"
     }
   }
   ```

4. In the same directory, open a page, take a snapshot, and close the session. Stop the server when finished.

   ```sh
   playwright-cli -s=demo open https://example.com/
   playwright-cli -s=demo snapshot
   playwright-cli -s=demo close
   stealthserp serve stop
   ```

## Output and exit codes

- On success, commands exit with code `0` and write only the result to stdout. `serve stop` prints nothing on success.
- On failure, commands exit with code `1`, write nothing to stdout, and write a one-line error message to stderr. For invalid arguments, they write usage to stderr instead.
- Progress messages and warnings go to stderr, including cleanup warnings when `search`, `fetch`, or foreground `serve` cannot confirm that the browser or `Xvfb` stopped. Warnings do not change stdout or the exit code. Use only stdout when redirecting or piping Markdown or JSON to a file or another command.
- `search`, `fetch`, and `serve start` (while waiting for startup) exit with `129` on `SIGHUP`, `130` on `SIGINT`, and `143` on `SIGTERM`. A running foreground `serve` exits with `0` when stopped cleanly by these signals.

## License

stealthserp is licensed under the MIT License. See [LICENSE](LICENSE).

### Third-party licenses

The organic search result parsers for Google, DuckDuckGo, and Bing are ported from [openserp](https://github.com/karust/openserp/tree/0f9eefd2691b47e5e77a8251aa8256b36ce869b2) (commit `0f9eefd2691b47e5e77a8251aa8256b36ce869b2`). See [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for the full license text.
