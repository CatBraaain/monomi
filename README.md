# stealthweb

stealthweb is a CLI that searches the web and fetches page content with [Camoucat](https://github.com/daijro/camoucat), a browser that is hard to detect as a robot. No API keys are required. Developers and coding agents can run these commands from the terminal:

- `search`: Combine results from Google, Startpage, DuckDuckGo, Bing, and Brave and output them as Markdown or JSON.
- `fetch`: Return page content and metadata as JSON. For YouTube, X (Twitter), GitHub, Reddit, Stack Overflow, Hacker News, Wikipedia, arXiv, and RSS / Atom feeds, it uses the API of each site to get subtitles, tweets, comments, answers, and so on.
- `crawl`: Follow links from a starting URL and return links and pages as JSON.
- `display`: Start or stop screen sharing for the shared browser (Linux only).
- `server`: Manage the local Playwright server that runs the shared browser.
- `browse`: Control the shared browser with the built-in Playwright CLI.
- `mcp`: Start an MCP server over stdio that provides `search`, `fetch`, `crawl`, and `browse` to MCP clients.
- `setup`: Download Camoucat and install missing shared libraries on Debian or Ubuntu.

## Requirements

- Python 3.12 to 3.14 and [`uv`](https://docs.astral.sh/uv/). You can run the commands with `uvx stealthweb`.
- Linux: Camoucat uses the system's GTK 3, Pango, NSS, dbus, ALSA, and X11 shared libraries. On Debian or Ubuntu, `stealthweb setup` installs missing libraries. It asks for sudo unless you run it as root.
- `display` on Linux: `Xvfb` and `x11vnc` in `PATH`. Bring your own VNC client.
- Browser control: stealthweb uses the Node.js runtime and CLI bundled with Playwright for Python. You do not need to install Node.js, npm, or `playwright-cli` separately.
- Some YouTube videos in `fetch`: `yt-dlp` needs a separate JavaScript runtime. It looks for Deno (`deno`) first, then Node.js (`node`) in `PATH`. If neither is available, fetching those videos fails.
- GitHub Discussions in `fetch`: the `GITHUB_TOKEN` or `GH_TOKEN` environment variable. Repositories, issues, and pull requests work without a token. With a token, stealthweb calls the API with authentication.

The browser display mode depends on the OS. On Linux, stealthweb starts the browser headed on a virtual display when `Xvfb` is in `PATH`, and headless otherwise. On macOS and Windows, it starts the browser headless. No browser window appears on your screen in either mode.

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

The CLI and MCP tools share the same Camoucat browser. `search`, `browse open`, and `fetch` (when it needs a browser) automatically start the local Playwright server on the default port if it is not running. Otherwise, they reuse it. The Playwright server and browser keep running after the CLI command or MCP server exits. To stop both, run `stealthweb server stop`.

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
stealthweb fetch https://github.com/daijro/camoufox --no-adapters
stealthweb fetch https://example.com/ --cookies cookies.json
stealthweb fetch https://example.com/ --cookies cookies.txt
stealthweb fetch https://example.com/ --format html
```

Pass an absolute `http:` or `https:` URL. By default, `fetch` uses a site-specific adapter when one matches the URL. For example, it uses the FxTwitter API v2 to retrieve public X posts and replies without signing in. It opens X search results and user pages directly in Camoucat. For GitHub, it uses Camoucat if the API fails.

For URLs that do not match a site-specific adapter, `fetch` first checks for an RSS, Atom, or RDF feed. If the page is not a feed, it opens the page in Camoucat and extracts the main content with [trafilatura](https://trafilatura.readthedocs.io/).

- `--no-adapters` opens the URL directly in Camoucat. It skips both site-specific adapters and the feed check.
- `--cookies <file>` also enables `--no-adapters`. It detects the file format automatically: Playwright storage state JSON or Netscape `cookies.txt`. It uses only cookies that apply to the URL's host, and only for this request.

`fetch` returns one JSON object. The `body` field contains Markdown by default (`--format markdown` or `--format md`). Use `--format html` to get the HTML after JavaScript runs in Camoucat. Example output for `stealthweb fetch https://example.com/ --no-adapters`:

```json
{
  "url": "https://example.com/",
  "backend": "camoufox+trafilatura",
  "title": "Example Domain",
  "body": "# Example Domain\n\n- URL: https://example.com/\n\nThis domain is for use in documentation examples.",
  "tookMs": 320
}
```

`url` is the final URL after redirects when Camoucat opens the page. `backend` names the successful backend, and `tookMs` is the time that attempt took in milliseconds. `title` appears only when `fetch` can extract it from Markdown. `fallbacks` lists earlier failures, including a failed feed check, and is absent if none occurred.

### Collect links and pages: `crawl`

```sh
stealthweb crawl https://example.com/ --depth 0
stealthweb crawl https://example.com/ --format html --output-dir pages
stealthweb crawl https://example.com/ --depth 0 --external-depth 0 --format links
```

`crawl` returns one JSON object. Each entry in `links` gives the destination URL, the link text, and the page where the link appeared. The starting URL and redirect targets appear in `links` only if a page links to them. The last command visits only the starting page and includes external links. Example output:

```json
{
  "links": [
    {
      "url": "https://iana.org/domains/example",
      "text": "Learn more",
      "found_on": "https://example.com/"
    }
  ]
}
```

Unless you use `--format links`, the result also includes `pages` in visit order. Each page has a `url` and a `body` in Markdown or rendered HTML, as in `fetch`. With `--output-dir`, `crawl` saves each body in a separate `.md` or `.html` file and returns `path` instead of `body`.

### Control the shared browser: `browse`

Use the built-in Playwright CLI to open a page, take a snapshot, and close the session. You do not need to start the server or configure a connection.

```sh
stealthweb browse -s=demo open https://example.com/
stealthweb browse -s=demo snapshot
stealthweb browse -s=demo close
```

Use the same session name (`-s=demo`) to work with the same page across commands. `close` closes only that session. The shared browser and other sessions stay open.

### Manage the Playwright server: `server`

```sh
stealthweb server start
stealthweb server stop
stealthweb server restart
```

- `stealthweb server start`: Start the server in the background or reuse the running server. Print its WebSocket URL and exit.
- `stealthweb server stop`: Stop the running server.
- `stealthweb server restart`: Stop the server and start it again.

By default, the server listens on the following WebSocket URL. It accepts local connections only.

```text
ws://127.0.0.1:9379/camoufox
```

Use `--port <port>` to choose another port. Pass the same port when you stop the server (for example, `stealthweb server stop --port 9380`).

On all operating systems, the default state directory is `~/.local/state/stealthweb`. If `XDG_STATE_HOME` is an absolute path, stealthweb uses `$XDG_STATE_HOME/stealthweb` instead.

The server stores its state file (`serve-<port>.json`) and log file (`serve-<port>.log`) in this directory. `server start` prints the log file path to stderr.

The server starts with the screen private. To operate the browser by hand, pause the Playwright client and run `stealthweb display show`. Then connect a VNC client to `127.0.0.1:5900`. When you are done, run `stealthweb display hide`. This stops `x11vnc`. The browser keeps its pages and the Playwright connection, so the client can resume in the same session. If the server stops while the screen is shared, stealthweb disconnects the VNC clients and ends the sharing.

On Linux, `display show` prints the VNC endpoint only if exactly one running server uses a virtual display and stealthweb can verify the target. Otherwise, it fails without starting a new share.

### Connect an external Playwright client

Run `stealthweb server start` and connect your client to the WebSocket URL it prints. For example, to use the standalone `playwright-cli` instead of `stealthweb browse`:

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
   stealthweb server stop
   ```

### Use from an MCP client: `mcp`

```sh
stealthweb mcp
```

Only connect clients you trust with the same permissions as the CLI. The `browse` tool can run code and access files on the host.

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

The `browse` tool accepts arguments for the built-in Playwright CLI as an array of strings in `args`. To keep the page state across calls, use the same session name. For example, call `browse` with `{"args":["-s=demo","open","https://example.com"]}`, then with `{"args":["-s=demo","snapshot"]}`.

The `search` tool returns `structuredContent` in the same format as `stealthweb search --json` and Markdown `content`.

The `fetch` and `crawl` tools return the same JSON object as the CLI in `structuredContent` and as JSON text in `content`. Both require `url` and accept `format` with the same values as `--format` on the CLI.

The `fetch` tool accepts two more optional arguments:

- Set `noAdapters` to `true` to open the URL directly in Camoucat, skipping site-specific adapters and the feed check.
- Set `cookies` to a file name such as `twitter.json`, not a path. This also skips adapters and the feed check. If you omit `cookies`, the tool does not load a cookie file.

Place cookie files directly in the `cookies` folder under the state directory (by default, `~/.local/state/stealthweb/cookies/`). To use a different folder, set `STEALTHWEB_COOKIES_DIR` in the MCP server's environment.

For `crawl`, the optional arguments `depth`, `externalDepth`, `internalHostRegex`, `limit`, and `respectRobots` work like the corresponding CLI options. To save page bodies, set `outputDir` to a directory name under the state directory's `crawl` folder. Set `timeout` to a positive integer to limit the entire call in seconds. The default is 3,600 seconds. If the call times out, the result includes `timedOut: true`, the links collected so far, and any completed pages unless `format` is `links`.

The CLI and MCP tools share four browser slots for `search`, `fetch`, and `crawl`. Each call that needs the browser uses one slot. If all four are in use, the call waits for a free slot. A `fetch` call that uses only APIs needs no slot. When the MCP server exits, it disconnects without stopping the shared browser.

All tools except `crawl` have a limit of 300 seconds per call. For every tool, the limit includes the time spent waiting for a free slot and the first download of Camoucat. Set the client timeout longer than the server limit for each call. Run `stealthweb setup` before you start the MCP server, so that the first tool call does not download the browser.

### Set up the browser: `setup`

```sh
stealthweb setup
```

Run `stealthweb setup` to install Camoucat before the first browser launch. On Debian or Ubuntu, it also installs missing shared libraries and `Xvfb` if required. On macOS and Windows, it only sets up the browser. When it succeeds, it prints `Camoucat is ready at <path>`. In a Dockerfile, write `RUN uvx stealthweb setup`.

## Output and exit codes

- On success, commands exit with code `0` and write only the result to stdout. `display hide` and `server stop` print nothing on success.
- On failure, commands exit with code `1`, write nothing to stdout, and write a one-line error message to stderr. For invalid arguments, they write the applicable usage to stderr.
- Progress messages and warnings go to stderr. Warnings do not change stdout or the exit code. Use only stdout when you redirect or pipe Markdown or JSON to a file or another command.
- `search`, `fetch`, and `mcp` exit with `129`, `130`, or `143` when they receive `SIGHUP`, `SIGINT`, or `SIGTERM` while running. They disconnect from the shared browser without stopping it. `setup` exits with the same codes and stops the download or the installation. The same applies while `server start` is waiting for startup.

## License

stealthweb is licensed under the MIT License. See [LICENSE](LICENSE).
