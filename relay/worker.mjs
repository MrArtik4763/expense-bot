const origin = "https://money-wealth.onrender.com";
const secretHeader = "X-Telegram-Bot-Api-Secret-Token";
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

export async function forward(request, digest, send = fetch, pause = sleep) {
  if (request.method !== "POST") return new Response(null, {status: 405});
  const secret = request.headers.get(secretHeader) || "";
  if (!/^[a-f0-9]{64}$/.test(secret)) return new Response(null, {status: 403});
  const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", new TextEncoder().encode(secret)));
  if (Array.from(hash, n => n.toString(16).padStart(2, "0")).join("") !== digest)
    return new Response(null, {status: 403});
  const body = await request.arrayBuffer();
  if (!body.byteLength || body.byteLength > 1048576) return new Response(null, {status: 400});

  // Only an explicit acknowledgement after the inbox commit can release Telegram's copy.
  for (const delay of [0, 1000, 2500, 5000]) {
    if (delay) await pause(delay);
    try {
      const result = await send(origin + "/webhook", {
        method: "POST", redirect: "error", signal: AbortSignal.timeout(14000),
        headers: {"Content-Type": "application/json", [secretHeader]: secret}, body
      });
      if (result.status === 200 && result.headers.get("X-Inbox-Accepted") === "1")
        return new Response(result.body, {headers: {"Content-Type": result.headers.get("Content-Type") || "text/plain"}});
      await result.body?.cancel();
      if ([400, 403, 413].includes(result.status)) break;
    } catch { /* No user data or secrets in logs. */ }
    if (!delay) {
      try {
        const wake = await send(origin + "/health", {redirect: "error", signal: AbortSignal.timeout(6000)});
        await wake.body?.cancel();
      } catch { /* Retry the same update. */ }
    }
  }
  return new Response(null, {status: 503});
}

export default {
  fetch(request, env) { return forward(request, env.WEBHOOK_SHA256); }
};
