# stealthweb

stealthweb is a CLI that searches the web and fetches page content with [Camoucat](https://github.com/daijro/camoucat), a browser that is hard to detect as a robot. No API keys are required. Developers and coding agents can run these commands from the terminal:

- `search`: Combine results from Google, Startpage, DuckDuckGo, Bing, and Brave and output them as Markdown or JSON.
- `fetch`: Output the main content of a page as Markdown. For YouTube, X (Twitter), GitHub, Reddit, Stack Overflow, Hacker News, Wikipedia, arXiv, and RSS / Atom feeds, it uses the API of each site to get subtitles, tweets, comments, answers, and so on.
- `login twitter`: Log in to X by hand in a browser and save the cookies. `fetch` uses the saved cookies for X.
- `display`: Open and close the screen sharing of the login browser and the `serve` browser (Linux only).
- `serve`: Manage the local Playwright server that runs the shared browser.
- `browse`: Control the shared browser with the built-in Playwright CLI.
- `mcp`: Start an MCP server over stdio that provides `search` and `fetch` to MCP clients.
- `setup`: Download Camoucat and install missing shared libraries on Debian or Ubuntu.

## Requirements

- Python 3.12 to 3.14 and [`uv`](https://docs.astral.sh/uv/). You can run the commands with `uvx stealthweb`.
- Linux: Camoucat uses the system's GTK 3, Pango, NSS, dbus, ALSA, and X11 shared libraries. On Debian or Ubuntu, `stealthweb setup` installs missing libraries. It asks for sudo unless you run it as root.
- `login twitter` and `display` on Linux: `Xvfb` and `x11vnc` in `PATH`. Bring your own VNC client.
- Browser control: stealthweb uses the Node.js runtime and CLI bundled with Playwright for Python. You do not need to install Node.js, npm, or `playwright-cli` separately.
- Some YouTube videos in `fetch`: `yt-dlp` needs a separate JavaScript runtime. It looks for Deno (`deno`) first, then Node.js (`node`) in `PATH`. If neither is available, fetching those videos fails.
- GitHub Discussions in `fetch`: the `GITHUB_TOKEN` or `GH_TOKEN` environment variable. Repositories, issues, and pull requests work without a token. With a token, stealthweb calls the API with authentication.
- X search, user pages, and replies in `fetch`: an X account and the cookies saved by `login twitter`. For individual posts, `fetch` tries the saved cookies first. If that fails or there are no saved cookies, it uses the public API.

The browser display mode depends on the OS. On Linux, stealthweb starts the browser headed on a virtual display when `Xvfb` is in `PATH`, and headless otherwise. On macOS and Windows, it starts the browser headless. Except for `login twitter`, no browser window appears on the screen in either mode. `login twitter` starts `Xvfb` and `x11vnc` (listening on `127.0.0.1:5900` only) on Linux, and opens a window on the real screen on macOS and Windows.

Camoucat is not bundled. The first time stealthweb needs the browser, it automatically downloads, verifies, and extracts Camoucat. To download it in advance, run `stealthweb setup`. To use an existing Camoucat installation, set `CAMOUFOX_EXECUTABLE_PATH` to the path of the executable.

```sh
CAMOUFOX_EXECUTABLE_PATH=/path/to/camoucat-bin stealthweb search "weather tokyo"
```

## Installation

```sh
uv tool install stealthweb
stealthweb --help
```

`sweb` is a short alias of `stealthweb` (for example, `sweb --help`).

To run without installing, start the command with `uvx stealthweb` (for example, `uvx stealthweb --help`).

## Usage

The CLI and MCP tools share the same Camoucat browser. `search`, `browse open`, and `fetch` (when it needs a browser) automatically start the local Playwright server on the default port if it is not running. Otherwise, they reuse it. The Playwright server and browser keep running after the CLI command or MCP server exits. To stop both, run `stealthweb serve stop`.

See the [CLI specification](SPEC.md) for full details.

### Search the web: `search`

```sh
stealthweb search "weather tokyo"
stealthweb search "weather tokyo" --lang ja
stealthweb search "weather tokyo" --json
```

`search` queries all five search engines in parallel. It merges results with the same URL and returns up to 10 results, excluding ads. Use `--lang <code>` to set the search language.

The default output format is Markdown. Example output (first result only):

```markdown
# weather tokyo (google, startpage, duckduckgo, bing)

1. [Tokyo, Tokyo, Japan Weather Forecast | AccuWeather](https://www.accuweather.com/en/jp/tokyo/226396/weather-forecast/226396)
   Tokyo, Tokyo, Japan Weather Forecast, with current conditions, wind, air quality, and what to expect for the next 3 days.
```

`--json` outputs a single JSON object. The top-level `engines` field lists all search engines that returned results. Each result has its own `engines` field that lists the search engines that returned that URL. Each result includes `display_url` (a URL shown as `host › path › ...`) and `type` (usually `organic`) when available.

`tookMs` measures the time in milliseconds from the start of the parallel searches until the results are merged. If any search engines failed, `errors` lists each of them with the reason for its last failure.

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

Pass an absolute `http:` or `https:` URL. For each URL pattern, stealthweb fetches the page with the API of the site (subtitles, tweets and replies, the README of a repository, issue comments, posts and comments, questions and answers, comment trees, article text, abstracts, feed entries) or renders the page with Camoucat and extracts the main content with [trafilatura](https://trafilatura.readthedocs.io/). For GitHub, stealthweb uses Camoucat when the API fails. For other URLs, stealthweb first tries to fetch the URL as an RSS, Atom, or RDF feed. If the page is not a feed, stealthweb extracts the main content with Camoucat.

Example output when using Camoucat (`- URL:` is the first line when no title is found):

```markdown
# An overview of HTTP

- URL: https://developer.mozilla.org/en-US/docs/Web/HTTP/Guides/Overview

HTTP is a protocol for fetching resources such as HTML documents.
```

`--json` outputs a single JSON object with `url`, `backend`, `body`, `tookMs`, and `title` when available. `backend` uses a display name such as `GitHub`, `arXiv`, `camoufox+trafilatura`, or `Twitter`. When `fetch` uses Camoucat, `url` is the final URL after redirects. `fallbacks` appears only if an attempt failed. It also lists the RSS attempt if stealthweb could not parse the response as a feed.

### Log in to X: `login twitter`

```sh
stealthweb login twitter
```

stealthweb opens the X login page in Camoucat. When you log in by hand in the browser, stealthweb saves the cookies of x.com and twitter.com to `twitter-cookies.json` in the cache directory and prints `Logged in. Cookies saved to <path>`. The CLI does not accept credentials. If the login is not completed within 10 minutes, the command fails.

On Linux, the screen is shared over VNC. Connect a VNC client to `127.0.0.1:5900`. Sharing starts open. These commands close and open it:

```sh
stealthweb display hide
stealthweb display show
```

`display show` prints the VNC endpoint on one line. `display hide` rejects new connections and disconnects connected clients. It does not stop `x11vnc`. On macOS and Windows, stealthweb opens a window on the real screen, and `display` is not available.

### Control the shared browser: `browse`

Use the built-in Playwright CLI to open a page, take a snapshot, and close the session. You do not need to start the server or configure a connection.

```sh
stealthweb browse -s=demo open https://example.com/
stealthweb browse -s=demo snapshot
stealthweb browse -s=demo close
```

Use the same session name (`-s=demo`) to work with the same page across commands. `close` closes only that session. The shared browser and other sessions stay open.

### Manage the Playwright server: `serve`

```sh
stealthweb serve
stealthweb serve start
stealthweb serve stop
stealthweb serve restart
```

- `stealthweb serve`: Start the server in the foreground and print the WebSocket URL when it is ready.
- `stealthweb serve start`: Start the server in the background or reuse the running server. Print its WebSocket URL and exit.
- `stealthweb serve stop`: Stop the running server.
- `stealthweb serve restart`: Stop the server and start it again.

By default, the server listens on the following WebSocket URL. It accepts local connections only.

```text
ws://127.0.0.1:9379/camoufox
```

Use `--port <port>` to choose another port. Pass the same port when you stop the server (for example, `stealthweb serve stop --port 9380`).

The state file (`serve-<port>.json`) and the log file of servers started with `serve start` (`serve-<port>.log`) are stored in the `stealthweb` directory under the OS default state directory. On Linux, stealthweb uses `$XDG_STATE_HOME/stealthweb` if `XDG_STATE_HOME` is an absolute path, or `~/.local/state/stealthweb` otherwise. `serve start` prints the log file path to stderr. In the foreground, server logs go directly to stderr.

`serve` starts with the screen private. To operate the browser by hand, pause the Playwright client and run `stealthweb display show`. Then connect a VNC client to `127.0.0.1:5900`. When you are done, run `stealthweb display hide`. The browser keeps its pages and the Playwright connection, so the client can resume in the same session. For the `serve` screen, `display hide` stops `x11vnc`. If the server stops while the screen is shared, stealthweb disconnects the VNC clients and ends the sharing.

`display` shares a screen only when exactly one of `login twitter` and `serve` uses a virtual display. If there is no candidate, there is more than one, or stealthweb cannot verify the target, `display` fails and shares nothing.

### Connect an external Playwright client

Run `stealthweb serve start` and connect your client to the WebSocket URL it prints. For example, to use the standalone `playwright-cli` instead of `stealthweb browse`:

1. If `playwright-cli` is not installed, run `npm install -g @playwright/cli@latest`.
2. In the directory where you run `playwright-cli`, add the following `browser` configuration to `.playwright/cli.config.json`. If you used a custom port, set `remoteEndpoint` to the WebSocket URL printed at startup.

   ```json
   {
     "browser": {
       "browserName": "firefox",
       "remoteEndpoint": "ws://127.0.0.1:9379/camoufox"
     }
   }
   ```

3. In the same directory, open a page, take a snapshot, and close the session. Stop the server when you no longer need the shared browser.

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

The server provides two tools, `search` and `fetch`. Their input and output use the same format as the `--json` option of the CLI. Each tool returns `structuredContent` and Markdown `content`.

The CLI and MCP tools share four browser slots for `search` and `fetch`. Each call that needs the browser uses one slot. If all four are in use, the call waits for a free slot. A `fetch` call that uses only APIs needs no slot. When the MCP server exits, it disconnects without stopping the shared browser.

Each tool call has a limit of 300 seconds. This limit includes the time spent waiting for a free slot and the first download of Camoucat. Set the tool call timeout of the client to longer than 300 seconds. Run `stealthweb setup` before you start the MCP server, so that the first tool call does not download the browser.

### Set up the browser: `setup`

```sh
stealthweb setup
```

Run `stealthweb setup` to install Camoucat before the first browser launch. On Debian or Ubuntu, it also installs missing shared libraries and `Xvfb` if required. On macOS and Windows, it only sets up the browser. When it succeeds, it prints `Camoucat is ready at <path>`. In a Dockerfile, write `RUN uvx stealthweb setup`.

## Output and exit codes

- On success, commands exit with code `0` and write only the result to stdout. `display hide` and `serve stop` print nothing on success.
- On failure, commands exit with code `1`, write nothing to stdout, and write a one-line error message to stderr. For invalid arguments, they write the applicable usage to stderr.
- Progress messages and warnings go to stderr. This includes cleanup warnings when foreground `serve` cannot confirm that the browser or `Xvfb` stopped. Warnings do not change stdout or the exit code. Use only stdout when you redirect or pipe Markdown or JSON to a file or another command.
- `search`, `fetch`, `login twitter`, and `mcp` exit with `129`, `130`, or `143` when they receive `SIGHUP`, `SIGINT`, or `SIGTERM` while running. `search`, `fetch`, and `mcp` disconnect from the shared browser without stopping it. `login twitter` closes its own browser and stops `Xvfb` and, on Linux, `x11vnc` if they are running. `setup` exits with the same codes and stops the download or the installation. The same applies while `serve start` is waiting for startup. A running foreground `serve` closes and exits with code `0` on these signals.

## License

stealthweb is licensed under the MIT License. See [LICENSE](LICENSE).
