const fields = ["event_id", "key", "change", "title", "url", "site", "fingerprint"];

function valid(event) {
  if (!event || typeof event !== "object" ||
      Object.keys(event).length !== fields.length ||
      !fields.every(k => typeof event[k] === "string" && event[k].length > 0 && event[k].length <= 4096)) return false;
  try {
    const url = new URL(event.url);
    return url.protocol === "https:" && !url.username && !url.password &&
      /^[0-9a-f]{64}$/.test(event.fingerprint) &&
      /^[0-9a-f-]{36}$/.test(event.event_id) && ["new", "updated"].includes(event.change);
  } catch { return false; }
}

export default {
  async fetch(req, env) {
    const {pathname, searchParams} = new URL(req.url);
    const write = pathname === "/offers/events" && req.method === "POST";
    if (!write && !(pathname === "/offers/changes" && req.method === "GET"))
      return new Response(null, {status: 404});
    const token = write ? env.WRITE_TOKEN : env.READ_TOKEN;
    if (!token || req.headers.get("Authorization") !== "Bearer " + token)
      return new Response(null, {status: 401});
    const respond = (obj, status = 200) => Response.json(obj, {status, headers: {"Cache-Control": "no-store"}});
    if (write) {
      let event;
      try { event = await req.json(); } catch { return respond({error: "Invalid JSON"}, 400); }
      if (!valid(event)) return respond({error: "Invalid event"}, 400);
      const payload = JSON.stringify(Object.fromEntries(fields.map(k => [k, event[k]])));
      const [, result] = await env.DB.batch([
        env.DB.prepare("INSERT INTO events(event_id,payload) VALUES(?,?) ON CONFLICT(event_id) DO NOTHING").bind(event.event_id, payload),
        env.DB.prepare("SELECT seq,payload FROM events WHERE event_id=?").bind(event.event_id)
      ]);
      const {seq, payload: saved} = result.results[0];
      return saved === payload ? respond({seq, event_id: event.event_id}) : respond({error:"Conflicting event"}, 409);
    }
    const value = searchParams.get("after") ?? "0";
    if (!/^\d+$/.test(value) || !Number.isSafeInteger(Number(value))) return respond({error:"Invalid cursor"}, 400);
    const {results} = await env.DB.prepare("SELECT seq,payload FROM events WHERE seq>? ORDER BY seq LIMIT 100").bind(Number(value)).all();
    const events = results.map(row => ({seq:row.seq, ...JSON.parse(row.payload)}));
    return respond({count:events.length, events, cursor:events.at(-1)?.seq ?? Number(value)});
  }
};
