/**
 * Cloudflare Worker — Free Serverless Anonymous Collector for AI DJ Kit.
 *
 * Security & Privacy:
 *  - Strict field allowlist: drops all unknown fields (audio/titles/artists/paths never stored).
 *  - `POST /ingest` accepts up to 100 anonymized records per batch.
 *  - `GET /export` requires `Authorization: Bearer <EXPORT_TOKEN>` secret (used by GitHub Actions).
 *  - `GET /stats` returns aggregate counts only.
 */

const ALLOWED_SIGNALS = new Set([
  "explicit_up",
  "explicit_down",
  "override_chosen",
  "override_rejected",
  "abort",
  "accept",
]);

function sanitizeNote(s) {
  if (typeof s !== "string") return "";
  return s
    .replace(/[A-Za-z]:\\[^\s]+/g, "[path]")
    .replace(/https?:\/\/\S+/g, "[url]")
    .replace(/[\w.+-]+@[\w-]+\.[\w.-]+/g, "[email]")
    .trim()
    .slice(0, 240);
}

function cleanEvent(raw) {
  if (!raw || typeof raw !== "object") return null;
  if (!ALLOWED_SIGNALS.has(String(raw.signal || ""))) return null;
  if (typeof raw.style !== "string" || !raw.style.trim()) return null;
  const label = Number(raw.label) === 1 ? 1 : Number(raw.label) === 0 ? 0 : null;
  if (label === null) return null;
  const weight = Math.max(0.1, Math.min(5.0, Number(raw.weight || 1.0)));
  const tier = raw.client_tier === "pro" ? "pro" : "standard";
  return {
    schema_version: Number(raw.schema_version || 2),
    ts_month: String(raw.ts_month || new Date().toISOString().slice(0, 7)).slice(0, 7),
    signal: String(raw.signal).slice(0, 24),
    style: String(raw.style).slice(0, 40),
    bpm_bucket: String(raw.bpm_bucket || "unknown").slice(0, 16),
    bpm_rel: String(raw.bpm_rel || "direct").slice(0, 16),
    camelot_bucket: String(raw.camelot_bucket || "k_harm").slice(0, 16),
    from_outro_type: String(raw.from_outro_type || "unknown").slice(0, 32),
    to_intro_type: String(raw.to_intro_type || "unknown").slice(0, 32),
    genre_mode: String(raw.genre_mode || "auto").slice(0, 20),
    timing_mode: String(raw.timing_mode || "phrase_lock").slice(0, 20),
    client_tier: tier,
    label,
    weight,
    note: sanitizeNote(raw.note),
  };
}

function json(data, status = 200) {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json", "Access-Control-Allow-Origin": "*" },
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === "OPTIONS") {
      return new Response(null, {
        headers: {
          "Access-Control-Allow-Origin": "*",
          "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
          "Access-Control-Allow-Headers": "Content-Type,Authorization",
        },
      });
    }

    if (url.pathname === "/stats" && request.method === "GET") {
      const row = await env.DB.prepare(
        "SELECT COUNT(*) AS total, SUM(CASE WHEN client_tier='pro' THEN 1 ELSE 0 END) AS pro_total FROM events"
      ).first();
      return json({ ok: true, total: row?.total || 0, pro_total: row?.pro_total || 0 });
    }

    if (url.pathname === "/ingest" && request.method === "POST") {
      let body;
      try {
        body = await request.json();
      } catch {
        return json({ ok: false, error: "invalid_json" }, 400);
      }
      const list = Array.isArray(body?.events) ? body.events.slice(0, 100) : [];
      const stmt = env.DB.prepare(
        `INSERT INTO events (schema_version, ts_month, signal, style, bpm_bucket, bpm_rel, camelot_bucket,
          from_outro_type, to_intro_type, genre_mode, timing_mode, client_tier, label, weight, note)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)`
      );
      const batch = [];
      for (const raw of list) {
        const e = cleanEvent(raw);
        if (!e) continue;
        batch.push(
          stmt.bind(
            e.schema_version, e.ts_month, e.signal, e.style, e.bpm_bucket, e.bpm_rel, e.camelot_bucket,
            e.from_outro_type, e.to_intro_type, e.genre_mode, e.timing_mode, e.client_tier,
            e.label, e.weight, e.note
          )
        );
      }
      if (batch.length > 0) {
        await env.DB.batch(batch);
      }
      return json({ ok: true, accepted: batch.length });
    }

    if (url.pathname === "/export" && request.method === "GET") {
      const auth = request.headers.get("Authorization") || "";
      if (!env.EXPORT_TOKEN || auth !== `Bearer ${env.EXPORT_TOKEN}`) {
        return json({ ok: false, error: "unauthorized" }, 401);
      }
      const limit = Math.min(20000, Math.max(1, Number(url.searchParams.get("limit") || 10000)));
      const rows = await env.DB.prepare(
        `SELECT schema_version, ts_month, signal, style, bpm_bucket, bpm_rel, camelot_bucket,
                from_outro_type, to_intro_type, genre_mode, timing_mode, client_tier, label, weight, note
         FROM events ORDER BY id DESC LIMIT ?`
      ).bind(limit).all();
      const jsonl = (rows.results || []).map((r) => JSON.stringify(r)).join("\n");
      return new Response(jsonl + (jsonl ? "\n" : ""), {
        headers: { "Content-Type": "application/x-ndjson" },
      });
    }

    return json({ ok: false, error: "not_found" }, 404);
  },
};
