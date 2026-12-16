# stealthweb

stealthweb is a CLI that searches the web and fetches page content with [Camoufox](https://github.com/daijro/camoufox), a browser that is hard to detect as a robot. No API keys are required. Developers and coding agents can run these commands from the terminal:

- `search`: Output search results from Google, DuckDuckGo, and Bing as Markdown or JSON.
- `fetch`: Output the main content of a page as Markdown. For YouTube, X (Twitter), GitHub, Reddit, Stack Overflow, Hacker News, Wikipedia, arXiv, and RSS / Atom feeds, it uses the API of each site to get subtitles, tweets, comments, answers, and so on.
- `login twitter`: Log in to X by hand in a browser and save the cookies. `fetch` uses the saved cookies for X.
- `display`: Open and close the screen sharing of the login browser and the `serve` browser (Linux only).
- `serve`: Start a local Playwright server that tools such as `playwright-cli` can connect to.
- `browse`: Control the `serve` browser with the Playwright CLI bundled with stealthweb. For example, run `stealthweb browse open https://example.com/`. You do not need to install `playwright-cli`.
- `mcp`: Start an MCP server over stdio that provides `search` and `fetch` to MCP clients.
- `setup`: Download the Camoufox browser and, on Linux, install the shared libraries it needs when they are missing.

## Requirements

- Python 3.12 to 3.14 and [`uv`](https://docs.astral.sh/uv/). You can run the commands with `uvx stealthweb`.
- Linux: Camoufox is a Firefox build, so it uses the GTK 3, Pango, dbus, ALSA, and X11 shared libraries of the system. Desktop distributions already have them. On a minimal server or container, `stealthweb setup` installs them (Debian / Ubuntu; it asks for sudo unless you run it as root).
- `login twitter` and `display` on Linux: `Xvfb` and `x11vnc` in `PATH`. Bring your own VNC client.
- `serve`: Node.js `playwright-core`. Unless you pass `--playwright-core`, `playwright-cli` in `PATH` and the `playwright-core` installed with it.
- Some YouTube videos in `fetch`: `yt-dlp` needs a JavaScript runtime. It looks for Deno (`deno`) first, then Node.js (`node`) in `PATH`. If neither is available, fetching those videos fails.
- GitHub Discussions in `fetch`: the `GITHUB_TOKEN` or `GH_TOKEN` environment variable. Repositories, issues, and pull requests work without a token. With a token, stealthweb calls the API with authentication.
- X search, user pages, and replies in `fetch`: an X account and the cookies saved by `login twitter`. For individual posts, `fetch` tries the saved cookies first. If that fails or there are no saved cookies, it uses the public API.

The browser display mode depends on the OS. On Linux, stealthweb starts the browser headed on a virtual display when `Xvfb` is in `PATH`, and headless otherwise. On macOS and Windows, it starts the browser headless. Except for `login twitter`, no browser window appears on the screen in either mode. `login twitter` starts `Xvfb` and `x11vnc` (listening on `127.0.0.1:5900` only) on Linux, and opens a window on the real screen on macOS and Windows.

The Camoufox browser is not bundled. The first command that starts the browser downloads, verifies, and extracts it with the official launcher into the OS default cache directory (`~/.cache/camoufox` on Linux). On WSL2, the download is about 1.2 GB, so the first run takes extra time. To use an existing Camoufox binary, set `CAMOUFOX_EXECUTABLE_PATH` to the path of the executable.

```sh
CAMOUFOX_EXECUTABLE_PATH=/path/to/camoufox-bin stealthweb search "weather tokyo"
```

## Installation

```sh
uv tool install stealthweb
stealthweb --help
```

`sweb` is a short alias of `stealthweb` (for example, `sweb --help`).

To run without installing, start the command with `uvx stealthweb` (for example, `uvx stealthweb --help`).

## Usage

See the [CLI specification](SPEC.md) for full details.

### Search the web: `search`

```sh
stealthweb search "weather tokyo"
stealthweb search "weather tokyo" --lang ja --engine duckduckgo
stealthweb search "weather tokyo" --json
```

`search` tries Google (`google`), DuckDuckGo (`duckduckgo`), and Bing (`bing`) in that order. It outputs up to 10 organic results from the first search engine that succeeds. Ads are excluded. If a CAPTCHA or challenge page still appears after a retry, or if the results are empty, `search` moves to the next search engine. Pass `--engine <name>` to try only one search engine. Pass `--lang <code>` to set `hl` and `gl` (Google), `kl` (DuckDuckGo), and `mkt` (Bing).

The default output format is Markdown. Example output from DuckDuckGo (first result only):

```markdown
# weather tokyo (duckduckgo)

1. [Tokyo, Tokyo, Japan Weather Forecast | AccuWeather](https://www.accuweather.com/en/jp/tokyo/226396/weather-forecast/226396)
   Tokyo, Tokyo, Japan Weather Forecast, with current conditions, wind, air quality, and what to expect for the next 3 days.
```

`--json` outputs a single JSON object. Each result includes `display_url` (a URL shown as `host › path › ...`) and `type` (usually `organic`) when available. `tookMs` is the duration of the successful attempt in milliseconds. `fallbacks` lists the failed attempts before success in attempt order. The same search engine can appear more than once. `fallbacks` appears only if an attempt failed.

### Fetch a page: `fetch`

```sh
stealthweb fetch https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Overview
stealthweb fetch "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
stealthweb fetch https://x.com/X/status/1234567890
stealthweb fetch https://github.com/daijro/camoufox/issues/666
stealthweb fetch https://www.reddit.com/r/python/comments/<postId>/
stealthweb fetch https://stackoverflow.com/questions/<questionId>
stealthweb fetch "https://news.ycombinator.com/item?id=<itemId>"
stealthweb fetch https://en.wikipedia.org/wiki/Camouflage
stealthweb fetch https://arxiv.org/abs/2401.12345
stealthweb fetch https://hnrss.org/newest
stealthweb fetch <url> --json
```

Pass an absolute `http:` or `https:` URL. For each URL pattern, stealthweb fetches the page with the API of the site (subtitles, tweets and replies, the README of a repository, issue comments, posts and comments, questions and answers, comment trees, article text, abstracts, feed entries) or renders the page with Camoufox and extracts the main content with [trafilatura](https://trafilatura.readthedocs.io/). For GitHub, stealthweb moves to the Camoufox path when the API fails. For other URLs, stealthweb first tries to fetch the URL as an RSS, Atom, or RDF feed. If the page is not a feed, stealthweb extracts the main content with Camoufox.

Example output from the Camoufox path (`- URL:` is the first line when no title is found):

```markdown
# An overview of HTTP

- URL: https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Overview

HTTP is a protocol for fetching resources such as HTML documents.
```

`--json` outputs a single JSON object with `url`, `backend`, `body`, `tookMs`, and `title` when available. `backend` uses a display name such as `GitHub`, `arXiv`, `camoufox+trafilatura`, or `Twitter`. On the Camoufox path, `url` is the final URL after redirects. `fallbacks` appears only if an attempt failed. It also lists the RSS attempt if stealthweb could not parse the response as a feed.

### Log in to X: `login twitter`

```sh
stealthweb login twitter
```

stealthweb opens the X login page in Camoufox. When you log in by hand in the browser, stealthweb saves the cookies of x.com and twitter.com to `twitter-cookies.json` in the cache directory and prints `Logged in. Cookies saved to <path>`. The CLI does not accept credentials. If the login is not completed within 10 minutes, the command fails.

On Linux, the screen is shared over VNC. Connect a VNC client to `127.0.0.1:5900`. Sharing starts open. These commands close and open it:

```sh
stealthweb display hide
stealthweb display show
```

`display show` prints the VNC endpoint on one line. `display hide` rejects new connections and disconnects connected clients. It does not stop `x11vnc`. On macOS and Windows, stealthweb opens a window on the real screen, and `display` is not available.

### Start a Playwright server: `serve`

```sh
stealthweb serve
stealthweb serve start
stealthweb serve stop
stealthweb serve restart
```

- `stealthweb serve`: Start the server in the foreground and print the WebSocket URL when it is ready.
- `stealthweb serve start`: Start the server in the background, print the WebSocket URL when it is ready, and exit. The server keeps running.
- `stealthweb serve stop`: Stop the running server.
- `stealthweb serve restart`: Stop the server and start it again.

By default, the server listens on the following WebSocket URL. It accepts local connections only.

```text
ws://127.0.0.1:9379/camoufox
```

Use `--port <port>` to choose another port. Pass the same port when you stop the server (for example, `stealthweb serve stop --port 9380`).

The server starts with the `playwright-core` installed with `playwright-cli` in `PATH`. If stealthweb cannot find it, pass the package root of the client's `playwright-core` with `--playwright-core <path>`.

The state file (`serve-<port>.json`) and the log file of servers started with `serve start` (`serve-<port>.log`) are stored in the `stealthweb` directory under the OS default state directory. On Linux, stealthweb uses `$XDG_STATE_HOME/stealthweb` if `XDG_STATE_HOME` is an absolute path, or `~/.local/state/stealthweb` otherwise. `serve start` prints the log file path to stderr. In the foreground, server logs go directly to stderr.

`serve` starts with the screen private. To operate the browser by hand, pause the Playwright client and run `stealthweb display show`. Then connect a VNC client to `127.0.0.1:5900`. When you are done, run `stealthweb display hide`. The browser keeps its pages and the Playwright connection, so the client can resume in the same session. For the `serve` screen, `display hide` stops `x11vnc`. If the server stops while the screen is shared, stealthweb disconnects the VNC clients and ends the sharing.

`display` shares a screen only when exactly one of `login twitter` and `serve` uses a virtual display. If there is no candidate, there is more than one, or stealthweb cannot verify the target, `display` fails and shares nothing.

### Connect with playwright-cli

1. If `playwright-cli` is not installed, run `npm install -g @playwright/cli@latest`.
2. Run `stealthweb serve start`.
3. In the directory where you run `playwright-cli`, add the following `browser` configuration to `.playwright/cli.config.json`. If you used a custom port, set `remoteEndpoint` to the WebSocket URL printed at startup.

   ```json
   {
     "browser": {
       "browserName": "firefox",
       "remoteEndpoint": "ws://127.0.0.1:9379/camoufox"
     }
   }
   ```

4. In the same directory, open a page, take a snapshot, and close the session. Stop the server when you are finished.

   ```sh
   playwright-cli -s=demo open https://example.com/
   playwright-cli -s=demo snapshot
   playwright-cli -s=demo close
   stealthweb serve stop
   ```

### Use from an MCP client: `mcp`

```sh
stealthweb mcp
```

Register `stealthweb mcp` as the stdio server command in the configuration of your MCP client.

```json
{
  "mcpServers": {
    "stealthweb": {
      "command": "stealthweb",
      "args": ["mcp"]
    }
  }
}
```

The server provides two tools, `search` and `fetch`. Their input and output use the same format as the `--json` option of the CLI. Each tool returns `structuredContent` and Markdown `content`. The browser starts on the first tool call and is reused until the server exits. Each tool call has a limit of 300 seconds. This limit includes the first download of the Camoufox browser. Set the tool call timeout of the client to longer than 300 seconds. Run `stealthweb setup` before you start the MCP server, so that the first tool call does not download the browser.

### Set up the browser: `setup`

```sh
stealthweb setup
```

Downloads and verifies the Camoufox browser, and on Linux installs the shared libraries when they are missing. Run it once on a new machine. On macOS and Windows, it only sets up the browser. When it succeeds, it prints `Camoucat is ready at <path>`. In a Dockerfile, write `RUN uvx stealthweb setup`. On Debian / Ubuntu it also installs `Xvfb`, so `Xvfb` is in `PATH` and the browser runs headed on a virtual display, as described in Requirements. Without `setup`, the first command that needs the browser downloads it.

## Output and exit codes

- On success, commands exit with code `0` and write only the result to stdout. `display hide` and `serve stop` print nothing on success.
- On failure, commands exit with code `1`, write nothing to stdout, and write a one-line error message to stderr. For invalid arguments, they write the applicable usage to stderr.
- Progress messages and warnings go to stderr. This includes cleanup warnings when `search`, `fetch`, or foreground `serve` cannot confirm that the browser or `Xvfb` stopped. Warnings do not change stdout or the exit code. Use only stdout when you redirect or pipe Markdown or JSON to a file or another command.
- `search`, `fetch`, `login twitter`, and `mcp` exit with `129`, `130`, or `143` when they receive `SIGHUP`, `SIGINT`, or `SIGTERM` while running. They close the browser and `Xvfb` (`x11vnc` too for `login twitter` on Linux) before they exit. `setup` exits with the same codes and stops the download or the installation. The same applies while `serve start` is waiting for startup. A running foreground `serve` closes and exits with code `0` on these signals.

## License

stealthweb is licensed under the MIT License. See [LICENSE](LICENSE).

### Third-party licenses

The organic search result parsers for Google, DuckDuckGo, and Bing are ported from [openserp](https://github.com/karust/openserp/tree/0f9eefd2691b47e5e77a8251aa8256b36ce869b2) (commit `0f9eefd2691b47e5e77a8251aa8256b36ce869b2`). See [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md) for the full license text.
