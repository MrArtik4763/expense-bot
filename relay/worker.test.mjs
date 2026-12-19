import test from "node:test";
import assert from "node:assert/strict";
import {createHash} from "node:crypto";
import {forward} from "./worker.mjs";

const secret = "a".repeat(64);
const digest = createHash("sha256").update(secret).digest("hex");
const header = "X-Telegram-Bot-Api-Secret-Token";
const request = () => new Request("https://example.org/webhook", {
  method:"POST", headers:{[header]:secret}, body:'{"update_id":42}'
});
const skip = async () => {};
test("reject invalid sender before waking Render", async () => {
  let calls = 0;
  assert.equal((await forward(request(), "bad", () => calls++, skip)).status,403);
  assert.equal(calls,0);
});
test("cold start: 502, wake, timeout, then committed reply", async () => {
  const calls = [];
  const result = await forward(request(), digest, async (url, opts) => {
    calls.push(new URL(url).pathname);
    if (url.endsWith("/health")) {
      assert.equal(opts.headers, undefined);
      return new Response("OK");
    }
    assert.equal(opts.headers[header], secret);
    assert.equal(new TextDecoder().decode(opts.body),'{"update_id":42}');
    if (calls.length === 1) return new Response(null,{status:502});
    if (calls.length === 3) throw Error();
    return Response.json({action:"typing"},{headers:{"X-Inbox-Accepted":"1"}});
  },skip);
  assert.deepEqual(calls,["/webhook","/health","/webhook","/webhook"]);
  assert.equal((await result.json()).action,"typing");
});
test("loading page or downtime never acknowledges an update", async () => {
  for (const status of [200,503]) {
    const result = await forward(request(),digest,async () => new Response("Loading",{status}),skip);
    assert.equal(result.status,503);
  }
});
