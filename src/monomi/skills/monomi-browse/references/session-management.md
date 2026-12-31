Adapted by monomi from Microsoft Playwright under the Apache License 2.0.

# Browser Session Management

Run multiple isolated browser sessions concurrently with state persistence.

## Named Browser Sessions

Use `-s` flag to isolate browser contexts:

```bash
# Browser 1: Authentication flow
monomi browse -s=auth open https://app.example.com/login

# Browser 2: Public browsing (separate cookies, storage)
monomi browse -s=public open https://example.com

# Commands are isolated by browser session
monomi browse -s=auth fill e1 "user@example.com"
monomi browse -s=public snapshot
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

```bash
# List all browser sessions
monomi browse list

# Close a browser session
monomi browse close                # close the default session
monomi browse -s=mysession close   # close a named session

# Stop all browser sessions
monomi browse close-all

# Forcefully kill all daemon processes (for stale/zombie processes)
monomi browse kill-all

# Delete browser session user data (profile directory)
monomi browse delete-data                # delete default browser data
monomi browse -s=mysession delete-data   # delete named browser data
```

## Environment Variable

Set a default browser session name via environment variable:

```bash
export PLAYWRIGHT_CLI_SESSION="mysession"
monomi browse open example.com  # Uses "mysession" automatically
```

## Common Patterns

### Concurrent Scraping

```bash
#!/bin/bash
# Scrape multiple sites concurrently

# Open all sessions
monomi browse -s=site1 open https://site1.com &
monomi browse -s=site2 open https://site2.com &
monomi browse -s=site3 open https://site3.com &
wait

# Take snapshots from each
monomi browse -s=site1 snapshot
monomi browse -s=site2 snapshot
monomi browse -s=site3 snapshot

# Cleanup
monomi browse close-all
```

### A/B Testing Sessions

```bash
# Test different user experiences
monomi browse -s=variant-a open "https://app.com?variant=a"
monomi browse -s=variant-b open "https://app.com?variant=b"

# Compare
monomi browse -s=variant-a screenshot
monomi browse -s=variant-b screenshot
```

## Attaching to a Running Browser

Use `attach` to connect to a browser that is already running, instead of launching a new one.

### Attach by channel name

Connect to a running Chrome or Edge instance by its channel name. The browser must have remote debugging enabled — navigate to `chrome://inspect/#remote-debugging` in the target browser and check "Allow remote debugging for this browser instance".

```bash
# Attach to Chrome
monomi browse attach --cdp=chrome

# Attach to Chrome Canary
monomi browse attach --cdp=chrome-canary

# Attach to Microsoft Edge
monomi browse attach --cdp=msedge

# Attach to Edge Dev
monomi browse attach --cdp=msedge-dev
```

Supported channels: `chrome`, `chrome-beta`, `chrome-dev`, `chrome-canary`, `msedge`, `msedge-beta`, `msedge-dev`, `msedge-canary`.

When `--session` is not provided, the session is named after the channel (e.g. `--cdp=msedge` creates a session called `msedge`), so parallel attaches to Chrome and Edge don't collide on `default`. Pass `--session=<name>` to override.

### Attach via CDP endpoint

Connect to a browser that exposes a Chrome DevTools Protocol endpoint:

```bash
monomi browse attach --cdp=http://localhost:9222
```

### Attach via browser extension

Connect to a browser with the Playwright extension installed:

```bash
monomi browse attach --extension
```

### Detach

Tear down an attached session without affecting the external browser:

```bash
# Detach the default attached session
monomi browse detach

# Detach a specific attached session
monomi browse -s=msedge detach
```

`detach` only works on sessions created via `attach`. For sessions created via `open`, use `close`.

## Default Browser Session

When `-s` is omitted, commands use the default browser session:

```bash
# These use the same default browser session
monomi browse open https://example.com
monomi browse snapshot
monomi browse close  # Closes the default session
```

## Browser Session Configuration

Configure a browser session with specific settings when opening:

```bash
# Open with config file
monomi browse open https://example.com --config=.playwright/my-cli.json

```

## Best Practices

### 1. Name Browser Sessions Semantically

```bash
# GOOD: Clear purpose
monomi browse -s=github-auth open https://github.com
monomi browse -s=docs-scrape open https://docs.example.com

# AVOID: Generic names
monomi browse -s=s1 open https://github.com
```

### 2. Always Clean Up

```bash
# Close sessions when done
monomi browse -s=auth close
monomi browse -s=scrape close

# Or stop all at once
monomi browse close-all

# If browsers become unresponsive or zombie processes remain
monomi browse kill-all
```

### 3. Delete Stale Browser Data

```bash
# Remove old browser data to free disk space
monomi browse -s=oldsession delete-data
```
