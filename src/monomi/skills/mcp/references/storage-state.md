Adapted by monomi from Microsoft Playwright under the Apache License 2.0.

# Storage Management

Manage cookies, localStorage, sessionStorage, and browser storage state.

## Storage State

Save and restore complete browser state including cookies and storage.

### Save Storage State

```text
# Save to auto-generated filename (storage-state-{timestamp}.json)
browse {"args":["state-save"]}

# Save to specific filename
browse {"args":["state-save","my-auth-state.json"]}
```

### Restore Storage State

```text
# Load storage state from file
browse {"args":["state-load","my-auth-state.json"]}

# Reload page to apply cookies
browse {"args":["open","https://example.com"]}
```

### Storage State File Format

The saved file contains:

```json
{
  "cookies": [
    {
      "name": "session_id",
      "value": "abc123",
      "domain": "example.com",
      "path": "/",
      "expires": 1893456000,
      "httpOnly": true,
      "secure": true,
      "sameSite": "Lax"
    }
  ],
  "origins": [
    {
      "origin": "https://example.com",
      "localStorage": [
        { "name": "theme", "value": "dark" },
        { "name": "user_id", "value": "12345" }
      ]
    }
  ]
}
```

## Cookies

### List All Cookies

```text
browse {"args":["cookie-list"]}
```

### Filter Cookies by Domain

```text
browse {"args":["cookie-list","--domain=example.com"]}
```

### Filter Cookies by Path

```text
browse {"args":["cookie-list","--path=/api"]}
```

### Get Specific Cookie

```text
browse {"args":["cookie-get","session_id"]}
```

### Set a Cookie

```text
# Basic cookie
browse {"args":["cookie-set","session","abc123"]}

# Cookie with options
browse {"args":["cookie-set","session","abc123","--domain=example.com","--path=/","--httpOnly","--secure","--sameSite=Lax"]}

# Cookie with expiration (Unix timestamp)
browse {"args":["cookie-set","remember_me","token123","--expires=1893456000"]}
```

### Delete a Cookie

```text
browse {"args":["cookie-delete","session_id"]}
```

### Clear All Cookies

```text
browse {"args":["cookie-clear"]}
```

### Advanced: Multiple Cookies or Custom Options

For complex scenarios like adding multiple cookies at once, use `run-code`:

```text
browse {"args":["run-code","async page => {\n  await page.context().addCookies([\n    { name: 'session_id', value: 'sess_abc123', domain: 'example.com', path: '/', httpOnly: true },\n    { name: 'preferences', value: JSON.stringify({ theme: 'dark' }), domain: 'example.com', path: '/' }\n  ]);\n}"]}
```

## Local Storage

### List All localStorage Items

```text
browse {"args":["localstorage-list"]}
```

### Get Single Value

```text
browse {"args":["localstorage-get","token"]}
```

### Set Value

```text
browse {"args":["localstorage-set","theme","dark"]}
```

### Set JSON Value

```text
browse {"args":["localstorage-set","user_settings","{\"theme\":\"dark\",\"language\":\"en\"}"]}
```

### Delete Single Item

```text
browse {"args":["localstorage-delete","token"]}
```

### Clear All localStorage

```text
browse {"args":["localstorage-clear"]}
```

### Advanced: Multiple Operations

For complex scenarios like setting multiple values at once, use `run-code`:

```text
browse {"args":["run-code","async page => {\n  await page.evaluate(() => {\n    localStorage.setItem('token', 'jwt_abc123');\n    localStorage.setItem('user_id', '12345');\n    localStorage.setItem('expires_at', Date.now() + 3600000);\n  });\n}"]}
```

## Session Storage

### List All sessionStorage Items

```text
browse {"args":["sessionstorage-list"]}
```

### Get Single Value

```text
browse {"args":["sessionstorage-get","form_data"]}
```

### Set Value

```text
browse {"args":["sessionstorage-set","step","3"]}
```

### Delete Single Item

```text
browse {"args":["sessionstorage-delete","step"]}
```

### Clear sessionStorage

```text
browse {"args":["sessionstorage-clear"]}
```

## IndexedDB

### List Databases

```text
browse {"args":["run-code","async page => {\n  return await page.evaluate(async () => {\n    const databases = await indexedDB.databases();\n    return databases;\n  });\n}"]}
```

### Delete Database

```text
browse {"args":["run-code","async page => {\n  await page.evaluate(() => {\n    indexedDB.deleteDatabase('myDatabase');\n  });\n}"]}
```

## Common Patterns

### Authentication State Reuse

```text
# Step 1: Login and save state
browse {"args":["open","https://app.example.com/login"]}
browse {"args":["snapshot"]}
browse {"args":["fill","e1","user@example.com"]}
browse {"args":["fill","e2","password123"]}
browse {"args":["click","e3"]}

# Save the authenticated state
browse {"args":["state-save","auth.json"]}

# Step 2: Later, restore state and skip login
browse {"args":["state-load","auth.json"]}
browse {"args":["open","https://app.example.com/dashboard"]}
# Already logged in!
```

### Save and Restore Roundtrip

```text
# Set up authentication state
browse {"args":["open","https://example.com"]}
browse {"args":["eval","() => { document.cookie = 'session=abc123'; localStorage.setItem('user', 'john'); }"]}

# Save state to file
browse {"args":["state-save","my-session.json"]}

# ... later, in a new session ...

# Restore state
browse {"args":["state-load","my-session.json"]}
browse {"args":["open","https://example.com"]}
# Cookies and localStorage are restored!
```

## Security Notes

- Never commit storage state files containing auth tokens
- Add `*.auth-state.json` to `.gitignore`
- Delete state files after automation completes
- Use environment variables for sensitive data
- By default, sessions run in-memory mode which is safer for sensitive operations
