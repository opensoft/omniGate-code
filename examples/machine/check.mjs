// Checks these examples without any code of omniGate: node check.mjs [FOLDER]
//
// It shows what a machine side in any language has to do. Exit code 0 means that every example
// was accepted, and every changed one was refused.
import { createHash, createPublicKey, verify } from "node:crypto";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const folder = process.argv[2] ?? dirname(fileURLToPath(import.meta.url));
const read = (name) => JSON.parse(readFileSync(join(folder, name), "utf8"));
const wrong = [];
const count = { bytes: 0, digests: 0, accepted: 0, refused: 0, inputs: 0 };

const expect = (right, what) => { if (!right) wrong.push(what); };

// Names in the order of their code points. JavaScript's own order looks at UTF-16 instead, and
// puts an emoji before some characters that come first here.
const points = (text) => Array.from(text, (c) => c.codePointAt(0));
const before = (a, b) => {
  const [x, y] = [points(a), points(b)];
  for (let n = 0; n < Math.min(x.length, y.length); n++) if (x[n] !== y[n]) return x[n] - y[n];
  return x.length - y.length;
};

// No spaces. Only the quotation mark, the backslash and the characters below U+0020 are escaped.
const canonical = (value) => {
  if (Array.isArray(value)) return `[${value.map(canonical).join(",")}]`;
  if (value && typeof value === "object") {
    return `{${Object.keys(value).sort(before).map((k) => `${JSON.stringify(k)}:${canonical(value[k])}`).join(",")}}`;
  }
  return JSON.stringify(value);
};

// A text that two programs could read differently is no message. JSON.parse() lets a doubled name
// through, so the value is written again here. Another program has to notice it while it reads.
const usable = (text) => {
  try {
    const value = JSON.parse(text);
    const clean = (one) => typeof one === "string" ? one.isWellFormed() && !one.includes("\0")
      : !one || typeof one !== "object" || Object.entries(one).every(([k, v]) => clean(k) && clean(v));
    return clean(value) && canonical(value) === text;
  } catch { return false; }
};

const digest = (text) => "sha256:" + createHash("sha256").update(text, "utf8").digest("hex");
const start = Buffer.from("302a300506032b6570032100", "hex"); // what stands before a bare Ed25519 key
// Only one spelling of a signature is right: base64url without padding.
const signed = (key, message) => /^[A-Za-z0-9_-]{86}$/.test(message.signature) && verify(
  null, Buffer.from(canonical(message.body), "utf8"),
  createPublicKey({ key: Buffer.concat([start, Buffer.from(key, "hex")]), format: "der", type: "spki" }),
  Buffer.from(message.signature, "base64url"),
);

const exact = (row, what) => {
  expect(usable(row.bytes), `${what}: not usable`);
  expect(canonical(row.value) === row.bytes, `${what}: other bytes`);
  expect(digest(row.bytes) === row.digest, `${what}: another digest`);
  count.bytes += 1;
  count.digests += 1;
};

const keys = read("keys.json");
for (const row of read("canonical.json")) exact(row, row.what);
const calls = read("calls.json");
for (const row of calls) exact(row, `a call of ${row.operation}`);
for (const row of read("unreadable.json")) {
  expect(!usable(row.bytes), `accepted although ${row.what}`);
  count.refused += 1;
}
const command = read("command.json");
exact(command, "the command file");

for (const name of ["permit.json", "worker-record.json", "host-proof.json"]) {
  const row = read(name);
  exact({ value: row.message.body, bytes: row.bytes, digest: row.digest }, name);
  expect(signed(keys[row.signed_by], row.message), `${name}: the signature was not accepted`);
  count.accepted += 1;
  for (const changed of row.changed) {
    expect(!signed(keys[row.signed_by], changed.message), `${name}: accepted although ${changed.what}`);
    count.refused += 1;
  }
}

// What travels: the call, the token of the set-up file, and the length in bytes and not in characters.
const { request } = read("wire.json");
const setup = read("machine.json");
expect(request.method === "POST" && calls.some((row) => row.path === request.path && row.bytes === request.body), "the request is no call");
expect(request.headers.Authorization === `Bearer ${setup.machine.token}`, "the request has another token");
expect(request.headers["Content-Length"] === String(Buffer.byteLength(request.body)), "the request has another length");

// The proof stands in a call with its signature beside its other fields.
const proof = read("host-proof.json");
expect(canonical(proof.sent) === canonical({ ...proof.message.body, signature: proof.message.signature }), "the proof is sent in another form");
expect(calls.some((row) => canonical(row.value.call.proof ?? null) === canonical(proof.sent)), "no call has the proof");

// What a machine compares before it starts anything.
const permit = read("permit.json").message.body;
expect(permit.command === command.digest, "the permit names another command file");
const names = (some) => canonical([...some].sort(before));
expect(names(Object.keys(permit.inputs)) === names(command.value.inputs), "the permit and the command file name other inputs");
for (const { operation, answer } of read("answers.json")) {
  if (operation === "permit" && answer.permit) expect(signed(keys.service, answer.permit), "the permit in an answer was not accepted");
  if (answer.do !== "start") continue;
  expect(digest(canonical(answer.order)) === permit.order, "the order is not the one in the permit");
  expect(signed(keys.service, answer.worker_record), "the worker record in an answer was not accepted");
  expect(names(Object.keys(answer.inputs ?? {})) === names(Object.keys(permit.inputs)), "an answer has other inputs than the permit");
  for (const [name, text] of Object.entries(answer.inputs ?? {})) {
    expect(digest(text) === permit.inputs[name], `the input ${name} has another digest`);
    count.inputs += 1;
  }
}

expect(count.inputs > 0, "no answer releases an input");

console.log(JSON.stringify({ wrong, count }));
process.exitCode = wrong.length ? 1 : 0;
