// Access logger: writes one row per page request to Workers Analytics Engine (binding CRAWL_LOG, dataset shortdrama_crawl).
// For bots, logs UA and IP to verify against published crawler IP ranges; for humans, logs only path, referrer host,
// utm_source, country, and ASN (no IP, no cookies). ASN helps separate datacenter browser-UA scrapers from real visitors.
// Returns the page normally if the dataset is unbound or logging fails. /static/* bypasses this worker (see web/_routes.json).
// Field order is consumed by geoseo's collect.py; keep both sides in sync when changing fields.

// [UA substring, organization, category]. Categories: search (indexing), train (model training), user (live AI fetch). First match wins.
const BOTS = [
  ["ChatGPT-User", "openai", "user"], ["OAI-SearchBot", "openai", "search"], ["GPTBot", "openai", "train"],
  ["Claude-User", "anthropic", "user"], ["Claude-SearchBot", "anthropic", "search"], ["ClaudeBot", "anthropic", "train"],
  ["Perplexity-User", "perplexity", "user"], ["PerplexityBot", "perplexity", "search"],
  ["Kimi-User", "moonshot", "user"], ["Kimi-SearchBot", "moonshot", "search"], ["KimiBot", "moonshot", "train"],
  ["MistralAI-User", "mistral", "user"], ["DuckAssistBot", "duckduckgo", "user"], ["meta-externalfetcher", "meta", "user"],
  ["Google-Agent", "google", "user"], ["Googlebot", "google", "search"], ["Google-InspectionTool", "google", "search"],
  ["bingbot", "microsoft", "search"], ["Applebot", "apple", "search"],
  ["Baiduspider", "baidu", "search"], ["YisouSpider", "alibaba", "search"], ["Sogou", "sogou", "search"],
  ["360Spider", "qihoo", "search"], ["PetalBot", "huawei", "search"], ["YandexBot", "yandex", "search"],
  ["DuckDuckBot", "duckduckgo", "search"],
  ["Bytespider", "bytedance", "train"], ["meta-externalagent", "meta", "train"], ["CCBot", "commoncrawl", "train"],
  ["Amazonbot", "amazon", "train"],
];
const OTHER_BOT = /bot|crawl|spider|slurp|fetch|scrap|curl|wget|python|httpx|go-http|java\/|headless|preview/i;

// 301 redirects for truncated external URLs and legacy /en/ paths.
// Pages pass through Functions, so _redirects does not apply to these routes.
const REDIRECTS = {
  "/en/skills/muxia0396/n": "/skills/muxia0396/novel-to-ai-short-drama-skill/",
  "/skills/muxia0396/n": "/skills/muxia0396/novel-to-ai-short-drama-skill/",
  "/skills/liuxiao2005110": "/skills/liuxiao20051106-prog/ai-manga-drama/",
  "/skills/egguy886/write": "/skills/egguy886/write-screenplay-skill/",
  "/skills/zhaihao118/mic": "/skills/zhaihao118/micro-drama-skills/",
};

// Matches web/_headers; _headers may not apply to responses served through Functions.
const HEADERS = { "X-Content-Type-Options": "nosniff", "Referrer-Policy": "strict-origin-when-cross-origin" };

function classify(ua) {
  for (const [token, family, category] of BOTS) {
    if (ua.includes(token)) return { kind: "bot", token, family, category };
  }
  if (OTHER_BOT.test(ua)) return { kind: "bot", token: "", family: "other", category: "other" };
  return { kind: "human", token: "", family: "", category: "" };
}

function refHost(ref, host) {
  try {
    const h = new URL(ref).hostname;
    return h === host ? "" : h;
  } catch {
    return "";
  }
}

export async function onRequest(context) {
  const { request, env } = context;
  const url = new URL(request.url);
  const to = REDIRECTS[url.pathname];
  let res = to ? Response.redirect(new URL(to, url.origin).toString(), 301) : await context.next();
  res = new Response(res.body, res);
  for (const [k, v] of Object.entries(HEADERS)) if (!res.headers.has(k)) res.headers.set(k, v);
  if (url.pathname === "/data.json" && !res.headers.has("Access-Control-Allow-Origin")) {
    res.headers.set("Access-Control-Allow-Origin", "*");
  }

  try {
    // Skip logging for internal crawler self-test probes
    if (env.CRAWL_LOG && !request.headers.has("X-Geoseo-Selftest")) {
      const ua = request.headers.get("User-Agent") || "";
      const c = classify(ua);
      const bot = c.kind === "bot";
      const cf = request.cf || {};
      env.CRAWL_LOG.writeDataPoint({
        indexes: [url.hostname],
        blobs: [
          c.kind, c.family, c.category, url.pathname.slice(0, 300), String(res.status),
          bot ? "" : refHost(request.headers.get("Referer") || "", url.hostname),
          bot ? "" : (url.searchParams.get("utm_source") || "").slice(0, 100),
          cf.country || "",
          bot ? ua.slice(0, 300) : "",
          bot ? request.headers.get("CF-Connecting-IP") || "" : "",
          String(cf.asn || ""),
          c.token,
          String(cf.asOrganization || "").slice(0, 100),
        ],
        doubles: [res.status],
      });
    }
  } catch (e) {
    // Never let analytics errors break page delivery
  }
  return res;
}
