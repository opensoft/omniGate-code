# Test kit for the ring rules

This guide is about `testkit/rings.py`. The rest of this folder tests the omniGate service. The
[main README](../README.md#test-it) describes that part.

Install the package as the [main README](../README.md#test-them-alone) says. You need no database. Then run this in the folder that
holds `testkit`:

```sh
python -m testkit.rings --result > ../result.json
```

Write the file outside the checkout, because a new file in it counts as a change.

The kit checks every example with both readers. Then it builds each deliberately broken version in
a temporary folder and checks that its example fails. Exit code 0 means that all of it passed.

## Broken versions

They show that the tests can fail. Each one differs from the release in one place.

| Name | What it does wrong | Reader | Example that must notice it |
| --- | --- | --- | --- |
| `no-capacity` | Starts a job although the agreed share is used up | Python | `C05/constrain` |
| `any-data` | Sends restricted data to a shared machine | JavaScript | `R11/constrain` |

## The result

The format is `omnigate.ring-rules-result.1`.

| Field | Meaning |
| --- | --- |
| `status` | `passed` only if every example passed and every broken version was noticed |
| `why` | Only when the examples could not be read: the reason |
| `source` | The repository and commit, and whether the checkout had changes. Both are empty without git. |
| `tested` | Version, interface version, whether it can start as a service, and the digests |
| `tests` | The group, the contract version of its examples, and the number of examples. The contract version is empty if the examples could not be read. |
| `checks` | Each example with the digests of its input and expected decision, and the outcome of each reader |
| `broken_versions` | Each broken version with its own digest, and whether its example noticed it |

The result does not judge itself against the shared
[minimum list](https://github.com/opensoft/openXfactory/tree/main/tests/omnigate_releases). That
list is kept outside the release, so that a release cannot lower its own bar. Use its group for
the same contract version, and compare its examples and digests with `checks`. This matters:
`status` stays `passed` when somebody removes an example together with its entry in the index.
`omnigate-rings --all` fails then, because it expects 90 examples.

## The release record

```sh
python -m testkit.rings --record > ../record.json
```

The format is `omnigate.release-record.1`. It names the commit, so it is written after the
commit and published beside it. It needs git and a checkout without changes, so this file too
belongs outside the checkout.

`tree_sha256` is the digest that the pins of an assembly root use (`sorted-ls-tree-r-v1`).
`package_sha256` covers the files that run. This gives the same value in a clean checkout:

```sh
cd src/omnigate
find * -type f | LC_ALL=C sort | xargs sha256sum | sha256sum
```
