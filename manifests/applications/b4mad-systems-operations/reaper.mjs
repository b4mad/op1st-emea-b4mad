// agent-pool reaper: deletes Hetzner Cloud servers in the agent-pool project
// that have outlived their lease.
//
// The token is scoped to a Hetzner project that holds ONLY throwaway agent
// VMs, so this script considers every server in it. Do not point it at a
// project that holds anything you want to keep.
//
// A server is deleted when any of these is true:
//   - label `expires-at` (unix seconds) is in the past
//   - it is older than MAX_TTL_HOURS, whatever its label says
//   - it has no valid `expires-at` label and is older than UNLABELED_GRACE_MINUTES
//
// Powered-off servers are still billed by Hetzner, so they are reaped too.
//
// Env: HCLOUD_TOKEN (required), DRY_RUN (default "true"),
//      MAX_TTL_HOURS (default 24), UNLABELED_GRACE_MINUTES (default 15).
// Exits non-zero when a delete fails, so the CronJob alert picks it up.

// HCLOUD_ENDPOINT overrides the API base, as in the hcloud CLI (used for tests).
const API = process.env.HCLOUD_ENDPOINT ?? "https://api.hetzner.cloud/v1";

const token = process.env.HCLOUD_TOKEN;
if (!token) {
  console.error("HCLOUD_TOKEN is not set");
  process.exit(2);
}
const dryRun = (process.env.DRY_RUN ?? "true") !== "false";
const maxTtlMs = Number(process.env.MAX_TTL_HOURS ?? 24) * 3600_000;
const graceMs = Number(process.env.UNLABELED_GRACE_MINUTES ?? 15) * 60_000;
if (!Number.isFinite(maxTtlMs) || !Number.isFinite(graceMs)) {
  console.error("MAX_TTL_HOURS and UNLABELED_GRACE_MINUTES must be numbers");
  process.exit(2);
}

async function api(method, path) {
  const res = await fetch(`${API}${path}`, {
    method,
    headers: { Authorization: `Bearer ${token}` },
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) {
    const msg = body?.error?.message ?? res.statusText;
    throw new Error(`${method} ${path}: HTTP ${res.status}: ${msg}`);
  }
  return body;
}

async function listServers() {
  const servers = [];
  let page = 1;
  while (page) {
    const body = await api("GET", `/servers?per_page=50&page=${page}`);
    servers.push(...body.servers);
    page = body.meta?.pagination?.next_page ?? null;
  }
  return servers;
}

function hourlyPrice(server) {
  // Servers carry `location`; `datacenter` is gone from newer API responses.
  const loc = server.location?.name ?? server.datacenter?.location?.name;
  const p = server.server_type?.prices?.find((x) => x.location === loc);
  const gross = Number(p?.price_hourly?.gross);
  return Number.isFinite(gross) ? gross : null;
}

function verdict(server, now) {
  const age = now - Date.parse(server.created);
  const raw = server.labels?.["expires-at"];
  const expiresAt = /^\d+$/.test(raw ?? "") ? Number(raw) * 1000 : null;

  if (age > maxTtlMs) return "max-ttl";
  if (expiresAt === null) return age > graceMs ? "no-expiry-label" : null;
  if (now > expiresAt) return "expired";
  return null;
}

const now = Date.now();
const servers = await listServers();
let burn = 0;
let failures = 0;

for (const s of servers) {
  const price = hourlyPrice(s);
  if (price !== null) burn += price;
  const reason = verdict(s, now);
  const ageMin = Math.round((now - Date.parse(s.created)) / 60_000);
  const line = {
    id: s.id,
    name: s.name,
    type: s.server_type?.name,
    status: s.status,
    ageMin,
    owner: s.labels?.owner ?? null,
    expiresAt: s.labels?.["expires-at"] ?? null,
    hourlyGross: price,
    action: reason ? (dryRun ? "would-delete" : "delete") : "keep",
    reason,
  };

  if (reason && !dryRun) {
    try {
      await api("DELETE", `/servers/${s.id}`);
    } catch (err) {
      line.action = "delete-failed";
      line.error = err.message;
      failures++;
    }
  }
  console.log(JSON.stringify(line));
}

console.log(
  JSON.stringify({
    summary: true,
    dryRun,
    servers: servers.length,
    hourlyBurnGross: Number(burn.toFixed(4)),
    failures,
  }),
);
process.exit(failures ? 1 : 0);
