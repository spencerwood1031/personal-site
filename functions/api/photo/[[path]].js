// Same player-photo pass-through as worker.js, for when the site is served by Cloudflare Pages.
import worker from "../../../worker.js";

export const onRequest = ctx => worker.fetch(ctx.request, ctx.env);
