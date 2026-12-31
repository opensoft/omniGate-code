# Examples for a machine side

These files show each message between omniGate's service and a machine, with exact bytes, digests and
signatures. Use them to test a machine side in any language. You need no code of omniGate for that.

The formats are **provisional** until openXfactory publishes the shared ones. They are in
[formats](../../src/omnigate/service/formats): `host-call.json` and `host.json` for a call,
`host-answers.json` for an answer, and one file each for the permit, the worker record, the proof of
the machine, the set-up file and the command file. The description beside each field says what it
means. This page says how the messages belong together.

| File | What it shows |
| --- | --- |
| [wire.json](wire.json) | One whole request as it travels, and the most that one may have |
| [canonical.json](canonical.json) | How any value becomes bytes |
| [unreadable.json](unreadable.json) | Texts that are no message, although some programs read them |
| [permit.json](permit.json), [worker-record.json](worker-record.json) | What the service signs, and changed ones that you must refuse |
| [host-proof.json](host-proof.json) | What a machine signs |
| [calls.json](calls.json), [answers.json](answers.json) | Every call and answer |
| [machine.json](machine.json), [command.json](command.json) | A set-up file and a command file |
| [keys.json](keys.json) | The keys. They exist for these examples only |

## How a call travels

- **Request:** HTTP/1.1, always `POST`, to the address in the set-up file and the path
  `/host/<operation>`. The operations are the names in `host.json`. A path with anything more, such
  as a question mark, is refused by the test kit.
- **Who calls:** the header `Authorization` holds the word `Bearer`, one space and `machine.token`
  from the set-up file, exactly as it stands there.
- **Body:** the bytes of the call, with its length in bytes in `Content-Length`. Do not send it in
  chunks. The service takes at most 4 MiB, and 64 MiB for `journal`. An input came to the service in
  one such request, so no answer is larger than 5 MiB.
- **Answer:** JSON in the same form. The service closes the connection after each answer.
- **No answer:** the call may have arrived or not. Repeat the same call. This is safe for every
  operation.

## How to read an answer

Decide by `class`, `do` and the other named fields, and never by the words in `reason`. Look in this
order:

| What the answer says | What it means |
| --- | --- |
| `class` is `other journal mark` | The service did nothing. When `journal` is null, the service has no journal mark from you: that is the beginning of your journal. Name what `journal` says as `known` and repeat the call, also when it stands in your journal. When it is neither, you were set back |
| `malformed` | The call itself is wrong. A repeat does not help |
| `class` is `no effect, send again` | Nothing happened. Repeat the call after a pause |
| `class` is `unknown effect` | It may have happened. Repeat the call |
| `do` | The order for the attempt of this call: `start`, `ask again`, `choose again` or `stop` |
| `proof` | Whether your proof counts. When it does not, `later` says whether to repeat it |
| `class` is `refused`, with none of these | Nothing was accepted, and the same call gets the same answer |

- **Beside every answer,** `attempts` can say for each of your attempts whether it goes on. `stop`
  there counts for work that runs.
- **To `redeem`,** every answer has a `do`, except those in the first four rows and one to a machine
  that the service does not know. `start` carries the input. The start itself still needs the last
  word, which is the answer to a health report with `start`.
- **After `choose again`,** look at `choice_at_fault`. When it is true, show another copy. When it is
  false, show the same one again. Each time the one-time value is new. At `choices_left` 0, return
  the permit.
- **To `journal`,** a `proof` of false only says that a comparison is still to come. Do not send the
  journal again for that. Send each proof by itself with `ended` until it counts.
- **The journal mark:** only status 200 shows that the service has your newest one. After any other
  answer go on naming the one that you knew before. When the service has a newer one, it says so.

## What to check in a permit

- **Its worker copy** has the profile in `profile`. The other one, in `lease`, only names the kind of
  lease.
- **Its inputs** have exactly the names that the command file lists. The service cannot see that file.
- **Its class and level** are ones that you offer. The first version of omniManager offers class
  `standard` and level 1, and the test kit sends nothing else.
- **Its unused needs** are all there. A need that is missing in `not_used` is one that the job has.

## Which proof to send

| What happened | Operation | Proof |
| --- | --- | --- |
| No copy fits, no choice is left, or the permit asks for more than you offer | `return` | `never started` |
| A choice was accepted, or an answer to `redeem` never came, and no input arrived | `ended` | `never started` |
| Input arrived and nothing was started, for example because its digest is wrong | `ended` | `ended`, with `command` as `did not run` |
| The command ran or may have run | `ended` | `ended`, with `command` and what ended it |
| Something of the work may still be left | `ended` | The proof as above, with `nothing_remains` as false |
| The slot is empty after that | `ended` | The same proof once more, with `nothing_remains` as true |

Close the attempt in your journal first. A proof without `journal_closed` proves nothing.

## The rules

- **Bytes:** JSON in UTF-8 without spaces. Names are in the order of their Unicode code points, and
  no name stands twice. Only the quotation mark, the backslash and the characters below U+0020 are
  escaped. Numbers are whole numbers, without a point or an exponent. No text holds U+0000 or half of
  a surrogate pair, also not as an escape: refuse such a message.
- **Digest:** `sha256:` and the SHA-256 of these bytes. The digest of a text, such as an input or an
  output, is that of its own UTF-8 bytes, without quotation marks.
- **Signature:** Ed25519 over the bytes of `body`, in base64url without padding.
- **Journal marks:** each call names two. The first is the digest of the last line in the machine's
  journal. The second is the one that the machine believes the service has.
- **Proof of the machine:** make a new one each time you show a permit. The service takes one that is
  at most 5 seconds ahead of its own clock and not older than its setting `proof_seconds`. That is 60
  seconds unless an operator chose another value.
- **A long output:** an output has at most 1,000,000 characters, and some characters take six bytes.
  When the call would have more than 4 MiB, the command has failed, and the result says so.
- **Refuse what you do not know:** a name that a format does not have makes the message unusable.

## Check them

```sh
node examples/machine/check.mjs
```

[check.mjs](check.mjs) needs Node.js 22 or later and nothing else. It accepts each example and refuses
each changed one. The list of [changes](../../CHANGES.md) names every change that breaks an example.
