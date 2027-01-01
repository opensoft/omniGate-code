# Changes

Each release has a number, a commit and a digest. Record the commit and the digest,
because a number can be moved to another commit. `INTERFACE_VERSION` is separate. It goes
up only when a user of `omnigate.ring_rules` has to change something.

## Not released yet

- The omniGate service, for standalone tests only. It refuses to start for real work.
- The command `omnigate`. The packages that the service needs are an optional extra, `service`.

If you use the ring rules, nothing changes. The rules, their examples and the interface are the
same as in 0.0.1.

## 0.0.1

[Released](https://github.com/opensoft/omniGate-code/releases/tag/v0.0.1) on December 31, 2026, from
the branch `release/v0.0.1`.

The first numbered release. It holds the ring rules only and cannot start as a service.

### What is in it

- `omnigate.ring_rules`, the published module, with interface version 1.
- Two readers, in Python and in JavaScript, and 90 made-up examples of 40 families. They use
  contract version `candidate.1`.
- The command `omnigate-rings`.
- A test kit with two deliberately broken versions, and the format of its result.

### What you have to do

Nothing changes for a user of this package, because there is no earlier release.

If you use the ring rules from openXfoundry-code today:

- Import `omnigate.ring_rules` and nothing else from this package.
- Replace the command `openxfoundry` with `omnigate-rings`.
- Expect the same decisions as openXfoundry-code at
  [`231c6889`](https://github.com/opensoft/openXfoundry-code/commit/231c688906e394b4ab96cb36442d4166335eb6f4).
  Older versions lack [four fixes](https://github.com/opensoft/openXfoundry-code/pull/2),
  [the refusal of incomplete requests](https://github.com/opensoft/openXfoundry-code/pull/3) and
  [the fix for suspended people](https://github.com/opensoft/openXfoundry-code/pull/4), who could
  leave a ring, join again and get work.

### Limits

- The rules evaluate made-up examples and inputs only. They start no job.
- No step lifts a suspension. A suspended person cannot come back to that ring.
- Before a repository selects this release, it has to pass the newest
  [minimum list](https://github.com/opensoft/openXfactory/tree/main/tests/omnigate_releases) of
  tests in openXfactory.
