# Changes

Each release has a number, a commit and a digest. Record the commit and the digest,
because a number can be moved to another commit. `INTERFACE_VERSION` is separate. It goes
up only when a user of `omnigate.ring_rules` has to change something.

## 0.0.1 (draft, not released)

The first numbered release. It holds the ring rules only and cannot start as a service.

### What is in it

- `omnigate.ring_rules`, the published module, with interface version 1.
- Two readers, in Python and in JavaScript, and 90 made-up examples of 40 families.
- The command `omnigate-rings`.
- A test kit with two deliberately broken versions, and the format of its result.

### What you have to do

Nothing changes for a user of this package, because there is no earlier release.

If you use the ring rules from openXfoundry-code today:

- Import `omnigate.ring_rules` and nothing else from this package.
- Replace the command `openxfoundry` with `omnigate-rings`.
- Expect the same decisions as openXfoundry-code at
  [`1c065c8a`](https://github.com/opensoft/openXfoundry-code/commit/1c065c8a8cd61327aec661aebee4cbd5891e6b47).
  Older versions lack [four fixes](https://github.com/opensoft/openXfoundry-code/pull/2) and
  [the refusal of incomplete requests](https://github.com/opensoft/openXfoundry-code/pull/3).

### Limits

- The rules evaluate made-up examples and inputs only. They start no job.
- No repository may select this release before openXfactory publishes the minimum list of
  tests and this release passes it.
