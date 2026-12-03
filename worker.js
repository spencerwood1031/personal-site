// Cloudflare Worker for spencerjwood.com.
// Serves the static site as before, plus /api/fpl/... : a small pass-through to the official FPL API
// so the FPL xPTS tab can load any visitor's team (browsers can't call the FPL API directly).
// Only the few read-only endpoints the page needs are allowed, and answers are cached briefly.

const FPL = "https://fantasy.premierleague.com/api/";
const ALLOWED = [
  [/^entry\/\d{1,10}\/$/, 300],                          // team name and summary
  [/^entry\/\d{1,10}\/event\/\d{1,2}\/picks\/$/, 300],    // a team's picks for one gameweek
];

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    const ph = url.pathname.match(/^\/api\/photo\/(\d{1,8})$/);
    if (ph) return photo(ph[1]);
    if (!url.pathname.startsWith("/api/fpl/")) return env.ASSETS.fetch(request);
    if (request.method !== "GET") return json({ error: "GET only" }, 405);

    let path = url.pathname.slice("/api/fpl/".length);
    if (!path.endsWith("/")) path += "/";
    const rule = ALLOWED.find(([re]) => re.test(path));
    if (!rule) return json({ error: "not allowed" }, 404);

    const res = await fetch(FPL + path, {
      headers: { "User-Agent": "Mozilla/5.0" },
      cf: { cacheTtl: rule[1], cacheEverything: true },
    });
    return new Response(res.body, {
      status: res.status,
      headers: { "Content-Type": "application/json", "Cache-Control": `public, max-age=${Math.min(rule[1], 300)}` },
    });
  },
};

const json = (obj, status) => new Response(JSON.stringify(obj), { status, headers: { "Content-Type": "application/json" } });

// /api/photo/<player code>: the largest Premier League headshot available, served from our own
// domain so the FPL tab can draw it into a downloadable card image (needs same-origin pixels).
async function photo(code) {
  for (const size of ["500x500", "250x250", "110x140"]) {
    const res = await fetch(`https://resources.premierleague.com/premierleague25/photos/players/${size}/${code}.png`,
      { headers: { "User-Agent": "Mozilla/5.0" }, cf: { cacheTtl: 86400, cacheEverything: true } });
    if (res.ok && (res.headers.get("Content-Type") || "").startsWith("image/"))
      return new Response(res.body, { headers: { "Content-Type": res.headers.get("Content-Type"), "Cache-Control": "public, max-age=86400", "X-Photo-Size": size } });
  }
  return new Response("not found", { status: 404 });
}
