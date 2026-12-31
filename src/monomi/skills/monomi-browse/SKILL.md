---
name: monomi-browse
description: Automate browser interactions, test web pages and work with Playwright tests.
---

# Browser Automation

Adapted by monomi from Microsoft Playwright under the Apache License 2.0.

The `open` command connects to the shared, persistent browser. Use the same session name for each operation on the same page; without a name, use the default session. `close` closes the selected session.


## Quick start

```bash
# open a browser session
monomi browse open
# navigate to a page
monomi browse goto https://playwright.dev
# interact with the page using refs from the snapshot
monomi browse click e15
monomi browse type "page.click"
monomi browse press Enter
# take a screenshot (rarely used, as snapshot is more common)
monomi browse screenshot
# close the session
monomi browse close
```

## Commands

### Core

```bash
monomi browse open
# open and navigate right away
monomi browse open https://example.com/
monomi browse goto https://playwright.dev
monomi browse type "search query"
monomi browse click e3
monomi browse dblclick e7
# --submit presses Enter after filling the element
monomi browse fill e5 "user@example.com"  --submit
monomi browse drag e2 e8
# drop files or data onto an element (from outside the page)
monomi browse drop e4 --path=./image.png
monomi browse drop e4 --data="text/plain=hello world"
monomi browse hover e4
monomi browse select e9 "option-value"
monomi browse upload ./document.pdf
monomi browse check e12
monomi browse uncheck e12
monomi browse snapshot
# search the snapshot for text or a regexp, returns matching nodes with surrounding context
monomi browse find "Sign in"
monomi browse find --regex "Sign (in|up)"
# wrap the regexp in slashes to add flags, e.g. /i for case-insensitive
monomi browse find --regex "/sign (in|up)/i"
monomi browse eval "document.title"
monomi browse eval "el => el.textContent" e5
# get element id, class, or any attribute not visible in the snapshot
monomi browse eval "el => el.id" e5
monomi browse eval "el => el.getAttribute('data-testid')" e5
monomi browse dialog-accept
monomi browse dialog-accept "confirmation text"
monomi browse dialog-dismiss
monomi browse resize 1920 1080
monomi browse close
```

### Navigation

```bash
monomi browse go-back
monomi browse go-forward
monomi browse reload
```

### Keyboard

```bash
monomi browse press Enter
monomi browse press ArrowDown
monomi browse keydown Shift
monomi browse keyup Shift
```

### Mouse

```bash
monomi browse mousemove 150 300
monomi browse mousedown
monomi browse mousedown right
monomi browse mouseup
monomi browse mouseup right
monomi browse mousewheel 0 100
```

### Save as

```bash
monomi browse screenshot
monomi browse screenshot e5
monomi browse screenshot --filename=page.png
monomi browse screenshot --hires
monomi browse pdf --filename=page.pdf
```

### Tabs

```bash
monomi browse tab-list
monomi browse tab-new
monomi browse tab-new https://example.com/page
monomi browse tab-close
monomi browse tab-close 2
monomi browse tab-select 0
```

### Storage

```bash
monomi browse state-save
monomi browse state-save auth.json
monomi browse state-load auth.json

# Cookies
monomi browse cookie-list
monomi browse cookie-list --domain=example.com
monomi browse cookie-get session_id
monomi browse cookie-set session_id abc123
monomi browse cookie-set session_id abc123 --domain=example.com --httpOnly --secure
monomi browse cookie-delete session_id
monomi browse cookie-clear

# LocalStorage
monomi browse localstorage-list
monomi browse localstorage-get theme
monomi browse localstorage-set theme dark
monomi browse localstorage-delete theme
monomi browse localstorage-clear

# SessionStorage
monomi browse sessionstorage-list
monomi browse sessionstorage-get step
monomi browse sessionstorage-set step 3
monomi browse sessionstorage-delete step
monomi browse sessionstorage-clear
```

### Network

```bash
monomi browse route "**/*.jpg" --status=404
monomi browse route "https://api.example.com/**" --body='{"mock": true}'
monomi browse route-list
monomi browse unroute "**/*.jpg"
monomi browse unroute
```

### DevTools

```bash
monomi browse console
monomi browse console warning
monomi browse requests
monomi browse request 5
monomi browse run-code "async page => await page.context().grantPermissions(['geolocation'])"
monomi browse run-code --filename=script.js
monomi browse tracing-start
monomi browse tracing-stop
monomi browse video-start video.webm
monomi browse video-chapter "Chapter Title" --description="Details" --duration=2000
monomi browse video-stop

# annotate each subsequent action (click, type, ...) with a callout naming the action and highlighting the target
monomi browse video-show-actions --duration=600 --position=top-right
monomi browse video-hide-actions

# launch the dashboard for UI review / design feedback — user annotates the page, you receive the annotated screenshot, snapshot, and notes
monomi browse show --annotate

# generate a Playwright locator for an element from its ref or selector
monomi browse generate-locator e5 --raw

# show a persistent highlight overlay for an element, optionally with a custom style
monomi browse highlight e5
monomi browse highlight e5 --style="outline: 3px dashed red"
# hide a single element highlight, or all page highlights when no target is given
monomi browse highlight e5 --hide
monomi browse highlight --hide
```

## Raw output

The global `--raw` option strips page status, generated code, and snapshot sections from the output, returning only the result value. Use it to pipe command output into other tools. Commands that don't produce output return nothing.

```bash
monomi browse --raw eval "JSON.stringify(performance.timing)" | jq '.loadEventEnd - .navigationStart'
monomi browse --raw eval "JSON.stringify([...document.querySelectorAll('a')].map(a => a.href))" > links.json
monomi browse --raw snapshot > before.yml
monomi browse click e5
monomi browse --raw snapshot > after.yml
diff before.yml after.yml
TOKEN=$(monomi browse --raw cookie-get session_id)
monomi browse --raw localstorage-get theme
```

For structured output wrapping every reply as JSON, pass --json
```bash
monomi browse list --json
```

## Open parameters
```bash
# Connect to browser via Playwright Extension
monomi browse attach --extension=chrome

# Connect to a running Chrome or Edge by channel name
monomi browse attach --cdp=chrome
monomi browse attach --cdp=msedge

# Connect to a running browser via CDP endpoint
monomi browse attach --cdp=http://localhost:9222

# Start with config file
monomi browse open --config=my-config.json

# Close the session
monomi browse close
# Detach from an attached browser (leaves the external browser running)
monomi browse -s=msedge detach
# Delete user data for the default session
monomi browse delete-data
```

## URLs with `&` on Windows

On Windows, `cmd.exe` and PowerShell treat `&` as a command separator, so URLs with multiple query parameters get truncated before `monomi browse` runs. Escape `&` with `^&` in `cmd.exe`, or use `--%` in PowerShell:

```batch
monomi browse goto "https://example.com/?a=1^&b=2"
```

```powershell
monomi browse --% goto "https://example.com/?a=1&b=2"
```

## Snapshots

After each command, monomi browse provides a snapshot of the current browser state.

```bash
> monomi browse goto https://example.com
### Page
- Page URL: https://example.com/
- Page Title: Example Domain
### Snapshot
[Snapshot](.playwright-cli/page-2026-02-14T19-22-42-679Z.yml)
```

You can also take a snapshot on demand using `monomi browse snapshot` command. All the options below can be combined as needed.

```bash
# default - save to a file with timestamp-based name
monomi browse snapshot

# save to file, use when snapshot is a part of the workflow result
monomi browse snapshot --filename=after-click.yaml

# snapshot an element instead of the whole page
monomi browse snapshot "#main"

# limit snapshot depth for efficiency, take a partial snapshot afterwards
monomi browse snapshot --depth=4
monomi browse snapshot e34

# include each element's bounding box as [box=x,y,width,height]
monomi browse snapshot --boxes

# search a large snapshot instead of capturing it all — returns matching nodes
# with 3 lines of context around each match (like grep -C)
monomi browse find "Add to cart"
monomi browse find --regex "\\$[0-9]+\\.[0-9]{2}"
```

## Targeting elements

By default, use refs from the snapshot to interact with page elements.

```bash
# get snapshot with refs
monomi browse snapshot

# interact using a ref
monomi browse click e15
```

You can also use css selectors or Playwright locators.

```bash
# css selector
monomi browse click "#main > button.submit"

# role locator
monomi browse click "getByRole('button', { name: 'Submit' })"

# test id
monomi browse click "getByTestId('submit-button')"
```

## Browser Sessions

```bash
# open a session named "mysession"
monomi browse -s=mysession open example.com
monomi browse -s=mysession click e6
monomi browse -s=mysession close  # close a named session
monomi browse -s=mysession delete-data  # delete user data for persistent session

monomi browse list
# Close all sessions
monomi browse close-all
# Forcefully stop all sessions
monomi browse kill-all
```

## Example: Form submission

```bash
monomi browse open https://example.com/form
monomi browse snapshot

monomi browse fill e1 "user@example.com"
monomi browse fill e2 "password123"
monomi browse click e3
monomi browse snapshot
monomi browse close
```

## Example: Multi-tab workflow

```bash
monomi browse open https://example.com
monomi browse tab-new https://example.com/other
monomi browse tab-list
monomi browse tab-select 0
monomi browse snapshot
monomi browse close
```

## Example: Debugging with DevTools

```bash
monomi browse open https://example.com
monomi browse click e4
monomi browse fill e7 "test"
monomi browse console
monomi browse requests
monomi browse close
```

```bash
monomi browse open https://example.com
monomi browse tracing-start
monomi browse click e4
monomi browse fill e7 "test"
monomi browse tracing-stop
monomi browse close
```

## Example: Interactive session

Ask the user for UI review or design feedback. The user draws boxes on the live page and types comments; you receive the annotated screenshot, the snapshot of the marked region, and the user's notes. Use this whenever the user asks for "UI review", "design feedback", or to "ask the user what they think / want / mean":

```bash
monomi browse open https://example.com
monomi browse show --annotate
```

## Specific tasks

* **Running and Debugging Playwright tests** [references/playwright-tests.md](references/playwright-tests.md)
* **Request mocking** [references/request-mocking.md](references/request-mocking.md)
* **Running Playwright code** [references/running-code.md](references/running-code.md)
* **Browser session management** [references/session-management.md](references/session-management.md)
* **Storage state (cookies, localStorage)** [references/storage-state.md](references/storage-state.md)
* **Test generation (plan / generate / heal)** [references/test-generation.md](references/test-generation.md)
* **Tracing** [references/tracing.md](references/tracing.md)
* **Video recording** [references/video-recording.md](references/video-recording.md)
* **Inspecting element attributes** [references/element-attributes.md](references/element-attributes.md)
