# Weather Risk Intelligence Agent

A chat agent that tells logistics analysts which US places face the most weather hazards, and why. The numbers come from NOAA and FEMA and are computed by code; the language model (Gemini) only explains them.

The full README (data load, tests, evals, the hub list) comes with the docs.

## Build the UI

One command builds the React UI from `web/` into `public/` (not in git):

```sh
sh scripts/build-ui.sh
```

It installs the locked npm packages the first time, then runs the build. You rarely need to run it by hand: wrangler runs it before every `uv run pywrangler dev` and `uv run pywrangler deploy` (the `build` block in `wrangler.jsonc`).

Needs Node.js 20.19 or 22.12 or later (what Vite 8 needs) and npm.
