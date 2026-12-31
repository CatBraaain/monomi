Adapted by monomi from Microsoft Playwright under the Apache License 2.0.

# Running Custom Playwright Code

Use `run-code` to execute arbitrary Playwright code for advanced scenarios not covered by CLI commands.

## Syntax

```text
browse {"args":["run-code","async page => {\n  // Your Playwright code here\n  // Access page.context() for browser context operations\n}"]}
```

You can also load the function from a file:

```text
browse {"args":["run-code","--filename=./my-script.js"]}
```


The code must be a single function expression, it is wrapped in `(...)` and evaluated.
import/export/require syntax is not supported.

## Geolocation

```text
# Grant geolocation permission and set location
browse {"args":["run-code","async page => {\n  await page.context().grantPermissions(['geolocation']);\n  await page.context().setGeolocation({ latitude: 37.7749, longitude: -122.4194 });\n}"]}

# Set location to London
browse {"args":["run-code","async page => {\n  await page.context().grantPermissions(['geolocation']);\n  await page.context().setGeolocation({ latitude: 51.5074, longitude: -0.1278 });\n}"]}

# Clear geolocation override
browse {"args":["run-code","async page => {\n  await page.context().clearPermissions();\n}"]}
```

## Permissions

```text
# Grant multiple permissions
browse {"args":["run-code","async page => {\n  await page.context().grantPermissions([\n    'geolocation',\n    'notifications',\n    'camera',\n    'microphone'\n  ]);\n}"]}

# Grant permissions for specific origin
browse {"args":["run-code","async page => {\n  await page.context().grantPermissions(['clipboard-read'], {\n    origin: 'https://example.com'\n  });\n}"]}
```

## Media Emulation

```text
# Emulate dark color scheme
browse {"args":["run-code","async page => {\n  await page.emulateMedia({ colorScheme: 'dark' });\n}"]}

# Emulate light color scheme
browse {"args":["run-code","async page => {\n  await page.emulateMedia({ colorScheme: 'light' });\n}"]}

# Emulate reduced motion
browse {"args":["run-code","async page => {\n  await page.emulateMedia({ reducedMotion: 'reduce' });\n}"]}

# Emulate print media
browse {"args":["run-code","async page => {\n  await page.emulateMedia({ media: 'print' });\n}"]}
```

## Wait Strategies

```text
# Wait for network idle
browse {"args":["run-code","async page => {\n  await page.waitForLoadState('networkidle');\n}"]}

# Wait for specific element
browse {"args":["run-code","async page => {\n  await page.locator('.loading').waitFor({ state: 'hidden' });\n}"]}

# Wait for function to return true
browse {"args":["run-code","async page => {\n  await page.waitForFunction(() => window.appReady === true);\n}"]}

# Wait with timeout
browse {"args":["run-code","async page => {\n  await page.locator('.result').waitFor({ timeout: 10000 });\n}"]}
```

## Frames and Iframes

```text
# Work with iframe
browse {"args":["run-code","async page => {\n  const frame = page.locator('iframe#my-iframe').contentFrame();\n  await frame.locator('button').click();\n}"]}

# Get all frames
browse {"args":["run-code","async page => {\n  const frames = page.frames();\n  return frames.map(f => f.url());\n}"]}
```

## File Downloads

```text
# Handle file download
browse {"args":["run-code","async page => {\n  const downloadPromise = page.waitForEvent('download');\n  await page.getByRole('link', { name: 'Download' }).click();\n  const download = await downloadPromise;\n  await download.saveAs('./downloaded-file.pdf');\n  return download.suggestedFilename();\n}"]}
```

## Clipboard

```text
# Read clipboard (requires permission)
browse {"args":["run-code","async page => {\n  await page.context().grantPermissions(['clipboard-read']);\n  return await page.evaluate(() => navigator.clipboard.readText());\n}"]}

# Write to clipboard
browse {"args":["run-code","async page => {\n  await page.evaluate(text => navigator.clipboard.writeText(text), 'Hello clipboard!');\n}"]}
```

## Page Information

```text
# Get page title
browse {"args":["run-code","async page => {\n  return await page.title();\n}"]}

# Get current URL
browse {"args":["run-code","async page => {\n  return page.url();\n}"]}

# Get page content
browse {"args":["run-code","async page => {\n  return await page.content();\n}"]}

# Get viewport size
browse {"args":["run-code","async page => {\n  return page.viewportSize();\n}"]}
```

## JavaScript Execution

```text
# Execute JavaScript and return result
browse {"args":["run-code","async page => {\n  return await page.evaluate(() => {\n    return {\n      userAgent: navigator.userAgent,\n      language: navigator.language,\n      cookiesEnabled: navigator.cookieEnabled\n    };\n  });\n}"]}

# Pass arguments to evaluate
browse {"args":["run-code","async page => {\n  const multiplier = 5;\n  return await page.evaluate(m => document.querySelectorAll('li').length * m, multiplier);\n}"]}
```

## Error Handling

```text
# Try-catch in run-code
browse {"args":["run-code","async page => {\n  try {\n    await page.getByRole('button', { name: 'Submit' }).click({ timeout: 1000 });\n    return 'clicked';\n  } catch (e) {\n    return 'element not found';\n  }\n}"]}
```

## Complex Workflows

```text
# Login and save state
browse {"args":["run-code","async page => {\n  await page.goto('https://example.com/login');\n  await page.getByRole('textbox', { name: 'Email' }).fill('user@example.com');\n  await page.getByRole('textbox', { name: 'Password' }).fill('secret');\n  await page.getByRole('button', { name: 'Sign in' }).click();\n  await page.waitForURL('**/dashboard');\n  await page.context().storageState({ path: 'auth.json' });\n  return 'Login successful';\n}"]}

# Scrape data from multiple pages
browse {"args":["run-code","async page => {\n  const results = [];\n  for (let i = 1; i <= 3; i++) {\n    await page.goto(`https://example.com/page/${i}`);\n    const items = await page.locator('.item').allTextContents();\n    results.push(...items);\n  }\n  return results;\n}"]}
```
