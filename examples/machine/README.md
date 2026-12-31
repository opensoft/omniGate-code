# Examples for a machine side

These files show each message between omniGate's service and a machine, with exact bytes, digests and
signatures. Use them to test a machine side in any language. You need no code of omniGate for that.

The formats are **provisional** until openXfactory publishes the shared ones. They are in
[formats](../../src/omnigate/service/formats): `host-call.json` and `host.json` for a call,
`host-answers.json` for an answer, and one file each for the permit, the worker record, the set-up
file and the command file.

| File | What it shows |
| --- | --- |
| [canonical.json](canonical.json) | How any value becomes bytes |
| [permit.json](permit.json), [worker-record.json](worker-record.json) | What the service signs, and changed ones that you must refuse |
| [host-proof.json](host-proof.json) | What a machine signs |
| [calls.json](calls.json), [answers.json](answers.json) | Every call and answer |
| [machine.json](machine.json), [command.json](command.json) | A set-up file and a command file |
| [keys.json](keys.json) | The keys. They exist for these examples only |

## The rules

- **Bytes:** JSON in UTF-8 without spaces. Names are in the order of their Unicode code points, and
  no name stands twice. Only the quotation mark, the backslash and the characters below U+0020 are
  escaped. Numbers are whole numbers.
- **Digest:** `sha256:` and the SHA-256 of these bytes. The digest of a text, such as an input or an
  output, is that of its own UTF-8 bytes, without quotation marks.
- **Signature:** Ed25519 over the bytes of `body`, in base64url without padding.
- **Journal marks:** each call names two. The first is the digest of the last line in the machine's
  journal. The second is the one that the machine believes the service has.
- **Refuse what you do not know:** a name that a format does not have makes the message unusable.

## Check them

```sh
node examples/machine/check.mjs
```

[check.mjs](check.mjs) needs Node.js 22 or later and nothing else. It accepts each example and refuses
each changed one. The list of [changes](../../CHANGES.md) names every change that breaks an example.
