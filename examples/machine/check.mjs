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

const digest = (text) => "sha256:" + createHash("sha256").update(text, "utf8").digest("hex");
const start = Buffer.from("302a300506032b6570032100", "hex"); // what stands before a bare Ed25519 key
const signed = (key, message) => verify(
  null, Buffer.from(canonical(message.body), "utf8"),
  createPublicKey({ key: Buffer.concat([start, Buffer.from(key, "hex")]), format: "der", type: "spki" }),
  Buffer.from(message.signature, "base64url"),
);

const exact = (row, what) => {
  expect(canonical(row.value) === row.bytes, `${what}: other bytes`);
  expect(digest(row.bytes) === row.digest, `${what}: another digest`);
  count.bytes += 1;
  count.digests += 1;
};

const keys = read("keys.json");
for (const row of read("canonical.json")) exact(row, row.what);
for (const row of read("calls.json")) exact(row, `a call of ${row.operation}`);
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

// What a machine compares before it starts anything.
const permit = read("permit.json").message.body;
expect(permit.command === command.digest, "the permit names another command file");
for (const { operation, answer } of read("answers.json")) {
  if (operation === "permit") expect(signed(keys.service, answer.permit), "the permit in an answer was not accepted");
  if (answer.do !== "start") continue;
  expect(digest(canonical(answer.order)) === permit.order, "the order is not the one in the permit");
  expect(signed(keys.service, answer.worker_record), "the worker record in an answer was not accepted");
  for (const [name, text] of Object.entries(answer.inputs)) {
    expect(digest(text) === permit.inputs[name], `the input ${name} has another digest`);
    count.inputs += 1;
  }
}

console.log(JSON.stringify({ wrong, count }));
process.exitCode = wrong.length ? 1 : 0;
