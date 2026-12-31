Adapted by monomi from Microsoft Playwright under the Apache License 2.0.

# Request Mocking

Intercept, mock, modify, and block network requests.

## CLI Route Commands

```text
# Mock with custom status
browse {"args":["route","**/*.jpg","--status=404"]}

# Mock with JSON body
browse {"args":["route","**/api/users","--body=[{\"id\":1,\"name\":\"Alice\"}]","--content-type=application/json"]}

# Mock with custom headers
browse {"args":["route","**/api/data","--body={\"ok\":true}","--header=X-Custom: value"]}

# Remove headers from requests
browse {"args":["route","**/*","--remove-header=cookie,authorization"]}

# List active routes
browse {"args":["route-list"]}

# Remove a route or all routes
browse {"args":["unroute","**/*.jpg"]}
browse {"args":["unroute"]}
```

## URL Patterns

```
**/api/users           - Exact path match
**/api/*/details       - Wildcard in path
**/*.{png,jpg,jpeg}    - Match file extensions
**/search?q=*          - Match query parameters
```

## Advanced Mocking with run-code

For conditional responses, request body inspection, response modification, or delays:

### Conditional Response Based on Request

```text
browse {"args":["run-code","async page => {\n  await page.route('**/api/login', route => {\n    const body = route.request().postDataJSON();\n    if (body.username === 'admin') {\n      route.fulfill({ body: JSON.stringify({ token: 'mock-token' }) });\n    } else {\n      route.fulfill({ status: 401, body: JSON.stringify({ error: 'Invalid' }) });\n    }\n  });\n}"]}
```

### Modify Real Response

```text
browse {"args":["run-code","async page => {\n  await page.route('**/api/user', async route => {\n    const response = await route.fetch();\n    const json = await response.json();\n    json.isPremium = true;\n    await route.fulfill({ response, json });\n  });\n}"]}
```

### Simulate Network Failures

```text
browse {"args":["run-code","async page => {\n  await page.route('**/api/offline', route => route.abort('internetdisconnected'));\n}"]}
# Options: connectionrefused, timedout, connectionreset, internetdisconnected
```

### Delayed Response

```text
browse {"args":["run-code","async page => {\n  await page.route('**/api/slow', async route => {\n    await new Promise(r => setTimeout(r, 3000));\n    route.fulfill({ body: JSON.stringify({ data: 'loaded' }) });\n  });\n}"]}
```
