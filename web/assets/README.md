# Dashboard frontend assets (build-time only)

The Ubuntu runtime never needs Node or npm: generated CSS and all static
assets are committed under `../internal/httpui/static/` and embedded into the
Go binary with `//go:embed`.

## Rebuild compiled Tailwind CSS

Requirements on the authoring host: Node.js and npm.

```sh
cd web/assets
npm ci
npm run build:css
```

Pinned versions:

- Tailwind CSS `3.4.19` (`devDependencies` in `package.json`, locked in
  `package-lock.json`). Source: `web/assets/input.css` and
  `web/assets/tailwind.config.js`. Output:
  `web/internal/httpui/static/app.css`. The build recipe compiles with the
  pinned Tailwind CLI and then runs `strip-comments.mjs` to remove Tailwind's
  upstream documentation comments (which contain upstream URLs); no CSS rules
  or token values are altered.
- HTMX `2.0.11` — vendored from the `htmx.org` npm package
  (`dist/htmx.min.js`), license in `../internal/httpui/static/vendor/HTMX-LICENSE`
  (Zero-Clause BSD).
- Lucide `1.97.0` (package `lucide-static`) — only the icons referenced by
  templates are vendored in `../internal/httpui/static/icons/`, with the ISC
  license (plus Feather-derived MIT notice) in
  `../internal/httpui/static/icons/LICENSE`.

Do not add runtime dependencies on Node, npm or a CDN; templates use only
`/static/...` assets served from the Go embed filesystem.
