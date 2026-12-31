Adapted by monomi from Microsoft Playwright under the Apache License 2.0.

# Browser Session Management

Run multiple isolated browser sessions concurrently with state persistence.

## Named Browser Sessions

Use `-s` flag to isolate browser contexts:

```text
# Browser 1: Authentication flow
browse {"args":["-s=auth","open","https://app.example.com/login"]}

# Browser 2: Public browsing (separate cookies, storage)
browse {"args":["-s=public","open","https://example.com"]}

# Commands are isolated by browser session
browse {"args":["-s=auth","fill","e1","user@example.com"]}
browse {"args":["-s=public","snapshot"]}
```

## Browser Session Isolation Properties

Each browser session has independent:
- Cookies
- LocalStorage / SessionStorage
- IndexedDB
- Cache
- Browsing history
- Open tabs

## Browser Session Commands

```text
# List all browser sessions
browse {"args":["list"]}

# Close a browser session
browse {"args":["close"]}  # close the default session
browse {"args":["-s=mysession","close"]}  # close a named session

# Stop all browser sessions
browse {"args":["close-all"]}

# Forcefully kill all daemon processes (for stale/zombie processes)
browse {"args":["kill-all"]}

# Delete browser session user data (profile directory)
browse {"args":["delete-data"]}  # delete default browser data
browse {"args":["-s=mysession","delete-data"]}  # delete named browser data
```

## Environment Variable

Set a default browser session name in the MCP server environment before starting it:

```text
export PLAYWRIGHT_CLI_SESSION="mysession"
browse {"args":["open","example.com"]}  # Uses "mysession" automatically
```

## Common Patterns

### Concurrent Scraping

```text
# Scrape multiple sites concurrently

# Open all sessions
browse {"args":["-s=site1","open","https://site1.com"]}  # Start this call concurrently.
browse {"args":["-s=site2","open","https://site2.com"]}  # Start this call concurrently.
browse {"args":["-s=site3","open","https://site3.com"]}  # Start this call concurrently.
# Wait for the calls to finish.

# Take snapshots from each
browse {"args":["-s=site1","snapshot"]}
browse {"args":["-s=site2","snapshot"]}
browse {"args":["-s=site3","snapshot"]}

# Cleanup
browse {"args":["close-all"]}
```

### A/B Testing Sessions

```text
# Test different user experiences
browse {"args":["-s=variant-a","open","https://app.com?variant=a"]}
browse {"args":["-s=variant-b","open","https://app.com?variant=b"]}

# Compare
browse {"args":["-s=variant-a","screenshot"]}
browse {"args":["-s=variant-b","screenshot"]}
```

## Attaching to a Running Browser

Use `attach` to connect to a browser that is already running, instead of launching a new one.

### Attach by channel name

Connect to a running Chrome or Edge instance by its channel name. The browser must have remote debugging enabled — navigate to `chrome://inspect/#remote-debugging` in the target browser and check "Allow remote debugging for this browser instance".

```text
# Attach to Chrome
browse {"args":["attach","--cdp=chrome"]}

# Attach to Chrome Canary
browse {"args":["attach","--cdp=chrome-canary"]}

# Attach to Microsoft Edge
browse {"args":["attach","--cdp=msedge"]}

# Attach to Edge Dev
browse {"args":["attach","--cdp=msedge-dev"]}
```

Supported channels: `chrome`, `chrome-beta`, `chrome-dev`, `chrome-canary`, `msedge`, `msedge-beta`, `msedge-dev`, `msedge-canary`.

When `--session` is not provided, the session is named after the channel (e.g. `--cdp=msedge` creates a session called `msedge`), so parallel attaches to Chrome and Edge don't collide on `default`. Pass `--session=<name>` to override.

### Attach via CDP endpoint

Connect to a browser that exposes a Chrome DevTools Protocol endpoint:

```text
browse {"args":["attach","--cdp=http://localhost:9222"]}
```

### Attach via browser extension

Connect to a browser with the Playwright extension installed:

```text
browse {"args":["attach","--extension"]}
```

### Detach

Tear down an attached session without affecting the external browser:

```text
# Detach the default attached session
browse {"args":["detach"]}

# Detach a specific attached session
browse {"args":["-s=msedge","detach"]}
```

`detach` only works on sessions created via `attach`. For sessions created via `open`, use `close`.

## Default Browser Session

When `-s` is omitted, commands use the default browser session:

```text
# These use the same default browser session
browse {"args":["open","https://example.com"]}
browse {"args":["snapshot"]}
browse {"args":["close"]}  # Closes the default session
```

## Browser Session Configuration

Configure a browser session with specific settings when opening:

```text
# Open with config file
browse {"args":["open","https://example.com","--config=.playwright/my-cli.json"]}

```

## Best Practices

### 1. Name Browser Sessions Semantically

```text
# GOOD: Clear purpose
browse {"args":["-s=github-auth","open","https://github.com"]}
browse {"args":["-s=docs-scrape","open","https://docs.example.com"]}

# AVOID: Generic names
browse {"args":["-s=s1","open","https://github.com"]}
```

### 2. Always Clean Up

```text
# Close sessions when done
browse {"args":["-s=auth","close"]}
browse {"args":["-s=scrape","close"]}

# Or stop all at once
browse {"args":["close-all"]}

# If browsers become unresponsive or zombie processes remain
browse {"args":["kill-all"]}
```

### 3. Delete Stale Browser Data

```text
# Remove old browser data to free disk space
browse {"args":["-s=oldsession","delete-data"]}
```
