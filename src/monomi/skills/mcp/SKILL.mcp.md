---
name: monomi-browse
description: Automate browser interactions, test web pages and work with Playwright tests.
---

# Browser Automation

Adapted by monomi from Microsoft Playwright under the Apache License 2.0.

The `open` command connects to the shared, persistent browser. Use the same session name for each operation on the same page; without a name, use the default session. `close` closes the selected session.
Examples show the `browse` tool followed by its JSON input. Handle stdout in the caller; shell commands shown separately run in a shell.


## Quick start

```text
# open a browser session
browse {"args":["open"]}
# navigate to a page
browse {"args":["goto","https://playwright.dev"]}
# interact with the page using refs from the snapshot
browse {"args":["click","e15"]}
browse {"args":["type","page.click"]}
browse {"args":["press","Enter"]}
# take a screenshot (rarely used, as snapshot is more common)
browse {"args":["screenshot"]}
# close the session
browse {"args":["close"]}
```

## Commands

### Core

```text
browse {"args":["open"]}
# open and navigate right away
browse {"args":["open","https://example.com/"]}
browse {"args":["goto","https://playwright.dev"]}
browse {"args":["type","search query"]}
browse {"args":["click","e3"]}
browse {"args":["dblclick","e7"]}
# --submit presses Enter after filling the element
browse {"args":["fill","e5","user@example.com","--submit"]}
browse {"args":["drag","e2","e8"]}
# drop files or data onto an element (from outside the page)
browse {"args":["drop","e4","--path=./image.png"]}
browse {"args":["drop","e4","--data=text/plain=hello world"]}
browse {"args":["hover","e4"]}
browse {"args":["select","e9","option-value"]}
browse {"args":["upload","./document.pdf"]}
browse {"args":["check","e12"]}
browse {"args":["uncheck","e12"]}
browse {"args":["snapshot"]}
# search the snapshot for text or a regexp, returns matching nodes with surrounding context
browse {"args":["find","Sign in"]}
browse {"args":["find","--regex","Sign (in|up)"]}
# wrap the regexp in slashes to add flags, e.g. /i for case-insensitive
browse {"args":["find","--regex","/sign (in|up)/i"]}
browse {"args":["eval","document.title"]}
browse {"args":["eval","el => el.textContent","e5"]}
# get element id, class, or any attribute not visible in the snapshot
browse {"args":["eval","el => el.id","e5"]}
browse {"args":["eval","el => el.getAttribute('data-testid')","e5"]}
browse {"args":["dialog-accept"]}
browse {"args":["dialog-accept","confirmation text"]}
browse {"args":["dialog-dismiss"]}
browse {"args":["resize","1920","1080"]}
browse {"args":["close"]}
```

### Navigation

```text
browse {"args":["go-back"]}
browse {"args":["go-forward"]}
browse {"args":["reload"]}
```

### Keyboard

```text
browse {"args":["press","Enter"]}
browse {"args":["press","ArrowDown"]}
browse {"args":["keydown","Shift"]}
browse {"args":["keyup","Shift"]}
```

### Mouse

```text
browse {"args":["mousemove","150","300"]}
browse {"args":["mousedown"]}
browse {"args":["mousedown","right"]}
browse {"args":["mouseup"]}
browse {"args":["mouseup","right"]}
browse {"args":["mousewheel","0","100"]}
```

### Save as

```text
browse {"args":["screenshot"]}
browse {"args":["screenshot","e5"]}
browse {"args":["screenshot","--filename=page.png"]}
browse {"args":["screenshot","--hires"]}
browse {"args":["pdf","--filename=page.pdf"]}
```

### Tabs

```text
browse {"args":["tab-list"]}
browse {"args":["tab-new"]}
browse {"args":["tab-new","https://example.com/page"]}
browse {"args":["tab-close"]}
browse {"args":["tab-close","2"]}
browse {"args":["tab-select","0"]}
```

### Storage

```text
browse {"args":["state-save"]}
browse {"args":["state-save","auth.json"]}
browse {"args":["state-load","auth.json"]}

# Cookies
browse {"args":["cookie-list"]}
browse {"args":["cookie-list","--domain=example.com"]}
browse {"args":["cookie-get","session_id"]}
browse {"args":["cookie-set","session_id","abc123"]}
browse {"args":["cookie-set","session_id","abc123","--domain=example.com","--httpOnly","--secure"]}
browse {"args":["cookie-delete","session_id"]}
browse {"args":["cookie-clear"]}

# LocalStorage
browse {"args":["localstorage-list"]}
browse {"args":["localstorage-get","theme"]}
browse {"args":["localstorage-set","theme","dark"]}
browse {"args":["localstorage-delete","theme"]}
browse {"args":["localstorage-clear"]}

# SessionStorage
browse {"args":["sessionstorage-list"]}
browse {"args":["sessionstorage-get","step"]}
browse {"args":["sessionstorage-set","step","3"]}
browse {"args":["sessionstorage-delete","step"]}
browse {"args":["sessionstorage-clear"]}
```

### Network

```text
browse {"args":["route","**/*.jpg","--status=404"]}
browse {"args":["route","https://api.example.com/**","--body={\"mock\": true}"]}
browse {"args":["route-list"]}
browse {"args":["unroute","**/*.jpg"]}
browse {"args":["unroute"]}
```

### DevTools

```text
browse {"args":["console"]}
browse {"args":["console","warning"]}
browse {"args":["requests"]}
browse {"args":["request","5"]}
browse {"args":["run-code","async page => await page.context().grantPermissions(['geolocation'])"]}
browse {"args":["run-code","--filename=script.js"]}
browse {"args":["tracing-start"]}
browse {"args":["tracing-stop"]}
browse {"args":["video-start","video.webm"]}
browse {"args":["video-chapter","Chapter Title","--description=Details","--duration=2000"]}
browse {"args":["video-stop"]}

# annotate each subsequent action (click, type, ...) with a callout naming the action and highlighting the target
browse {"args":["video-show-actions","--duration=600","--position=top-right"]}
browse {"args":["video-hide-actions"]}

# launch the dashboard for UI review / design feedback — user annotates the page, you receive the annotated screenshot, snapshot, and notes
browse {"args":["show","--annotate"]}

# generate a Playwright locator for an element from its ref or selector
browse {"args":["generate-locator","e5","--raw"]}

# show a persistent highlight overlay for an element, optionally with a custom style
browse {"args":["highlight","e5"]}
browse {"args":["highlight","e5","--style=outline: 3px dashed red"]}
# hide a single element highlight, or all page highlights when no target is given
browse {"args":["highlight","e5","--hide"]}
browse {"args":["highlight","--hide"]}
```

## Raw output

The global `--raw` option strips page status, generated code, and snapshot sections from the output, returning only the result value. Use the returned stdout as input to other tools. Commands that don't produce output return nothing.

```text
browse {"args":["--raw","eval","JSON.stringify(performance.timing)"]}  # Handle stdout with shell: | jq '.loadEventEnd - .navigationStart'
browse {"args":["--raw","eval","JSON.stringify([...document.querySelectorAll('a')].map(a => a.href))"]}  # Handle stdout with shell: > links.json
browse {"args":["--raw","snapshot"]}  # Handle stdout with shell: > before.yml
browse {"args":["click","e5"]}
browse {"args":["--raw","snapshot"]}  # Handle stdout with shell: > after.yml
diff before.yml after.yml
browse {"args":["--raw","cookie-get","session_id"]}  # Store stdout in TOKEN.
browse {"args":["--raw","localstorage-get","theme"]}
```

For structured output wrapping every reply as JSON, pass --json
```text
browse {"args":["list","--json"]}
```

## Open parameters
```text
# Connect to browser via Playwright Extension
browse {"args":["attach","--extension=chrome"]}

# Connect to a running Chrome or Edge by channel name
browse {"args":["attach","--cdp=chrome"]}
browse {"args":["attach","--cdp=msedge"]}

# Connect to a running browser via CDP endpoint
browse {"args":["attach","--cdp=http://localhost:9222"]}

# Start with config file
browse {"args":["open","--config=my-config.json"]}

# Close the session
browse {"args":["close"]}
# Detach from an attached browser (leaves the external browser running)
browse {"args":["-s=msedge","detach"]}
# Delete user data for the default session
browse {"args":["delete-data"]}
```

## Snapshots

After each command, browse provides a snapshot of the current browser state.

```text
browse {"args":["goto","https://example.com"]}
### Page
- Page URL: https://example.com/
- Page Title: Example Domain
### Snapshot
[Snapshot](.playwright-cli/page-2026-02-14T19-22-42-679Z.yml)
```

You can also take a snapshot on demand using `browse` with `{"args":["snapshot"]}` command. All the options below can be combined as needed.

```text
# default - save to a file with timestamp-based name
browse {"args":["snapshot"]}

# save to file, use when snapshot is a part of the workflow result
browse {"args":["snapshot","--filename=after-click.yaml"]}

# snapshot an element instead of the whole page
browse {"args":["snapshot","#main"]}

# limit snapshot depth for efficiency, take a partial snapshot afterwards
browse {"args":["snapshot","--depth=4"]}
browse {"args":["snapshot","e34"]}

# include each element's bounding box as [box=x,y,width,height]
browse {"args":["snapshot","--boxes"]}

# search a large snapshot instead of capturing it all — returns matching nodes
# with 3 lines of context around each match (like grep -C)
browse {"args":["find","Add to cart"]}
browse {"args":["find","--regex","\\$[0-9]+\\.[0-9]{2}"]}
```

## Targeting elements

By default, use refs from the snapshot to interact with page elements.

```text
# get snapshot with refs
browse {"args":["snapshot"]}

# interact using a ref
browse {"args":["click","e15"]}
```

You can also use css selectors or Playwright locators.

```text
# css selector
browse {"args":["click","#main > button.submit"]}

# role locator
browse {"args":["click","getByRole('button', { name: 'Submit' })"]}

# test id
browse {"args":["click","getByTestId('submit-button')"]}
```

## Browser Sessions

```text
# open a session named "mysession"
browse {"args":["-s=mysession","open","example.com"]}
browse {"args":["-s=mysession","click","e6"]}
browse {"args":["-s=mysession","close"]}  # close a named session
browse {"args":["-s=mysession","delete-data"]}  # delete user data for persistent session

browse {"args":["list"]}
# Close all sessions
browse {"args":["close-all"]}
# Forcefully stop all sessions
browse {"args":["kill-all"]}
```

## Example: Form submission

```text
browse {"args":["open","https://example.com/form"]}
browse {"args":["snapshot"]}

browse {"args":["fill","e1","user@example.com"]}
browse {"args":["fill","e2","password123"]}
browse {"args":["click","e3"]}
browse {"args":["snapshot"]}
browse {"args":["close"]}
```

## Example: Multi-tab workflow

```text
browse {"args":["open","https://example.com"]}
browse {"args":["tab-new","https://example.com/other"]}
browse {"args":["tab-list"]}
browse {"args":["tab-select","0"]}
browse {"args":["snapshot"]}
browse {"args":["close"]}
```

## Example: Debugging with DevTools

```text
browse {"args":["open","https://example.com"]}
browse {"args":["click","e4"]}
browse {"args":["fill","e7","test"]}
browse {"args":["console"]}
browse {"args":["requests"]}
browse {"args":["close"]}
```

```text
browse {"args":["open","https://example.com"]}
browse {"args":["tracing-start"]}
browse {"args":["click","e4"]}
browse {"args":["fill","e7","test"]}
browse {"args":["tracing-stop"]}
browse {"args":["close"]}
```

## Example: Interactive session

Ask the user for UI review or design feedback. The user draws boxes on the live page and types comments; you receive the annotated screenshot, the snapshot of the marked region, and the user's notes. Use this whenever the user asks for "UI review", "design feedback", or to "ask the user what they think / want / mean":

```text
browse {"args":["open","https://example.com"]}
browse {"args":["show","--annotate"]}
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
