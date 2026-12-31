Adapted by monomi from Microsoft Playwright under the Apache License 2.0.

# Inspecting Element Attributes

When the snapshot doesn't show an element's `id`, `class`, `data-*` attributes, or other DOM properties, use `eval` to inspect them.

## Examples

```text
browse {"args":["snapshot"]}
# snapshot shows a button as e7 but doesn't reveal its id or data attributes

# get the element's id
browse {"args":["eval","el => el.id","e7"]}

# get all CSS classes
browse {"args":["eval","el => el.className","e7"]}

# get a specific attribute
browse {"args":["eval","el => el.getAttribute('data-testid')","e7"]}
browse {"args":["eval","el => el.getAttribute('aria-label')","e7"]}

# get a computed style property
browse {"args":["eval","el => getComputedStyle(el).display","e7"]}
```
