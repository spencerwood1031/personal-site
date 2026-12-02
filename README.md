# personal-site
## FPL xPTS tab

- `scripts/build_fpl.py` (run every 3 hours by `.github/workflows/fpl.yml`) writes `data/fpl.json` for Spencer's team, plus `data/fpl-players.json` and `data/fpl-live/<gw>.json`, which the page uses to work out any other team.
- `worker.js` answers `/api/fpl/...` so the page can fetch a visitor's picks from the FPL API (browsers can't call it directly). `wrangler.jsonc` tells Cloudflare to serve the rest of the repo as the static site.
- Player photos: `img/fpl/<FPL player id>.webp`, from FPL Joe's 2026-27 set (used with permission).
