# omniGate-code

The **code leg** of the `omnigate` project: the implementation and its
tests. The requirements it implements live in
[`opensoft/omniGate-spec`](https://github.com/opensoft/omniGate-spec).

**Clone the assembly root, not this repository.** This leg is mounted as a
submodule at `code/` inside
[`opensoft/omniGate`](https://github.com/opensoft/omniGate), which
is what pins the commit of this repository that the project currently is:

```sh
git clone --recurse-submodules https://github.com/opensoft/omniGate.git
cd omniGate
make bootstrap
```

Working here directly is fine — it is an ordinary repository with an ordinary
branch. What advancing this leg does NOT do is advance the project: that is a
commit in the assembly root moving the gitlink, `contracts/code-pin.yaml` and
any workflow `@<sha>` reference together.

Being the code leg confers no authority over the implementation. The split is
navigation; authority travels in grants, and a project that keeps spec and
code in one repository is reviewed identically.

Topic: `xf-project-omnigate`.

## Ring rules

omniGate decides which worker and machine run an approved job. The **ring
rules** are the part that decides whether a machine in a shared group may take
a job. This package evaluates them offline, on made-up examples. This version
does not contain the omniGate service.

[CHANGELOG.md](CHANGELOG.md) lists what each release changes.

### Use them from another component

Import only `omnigate.ring_rules`. The modules under `omnigate.rings` are inner
code and can change without notice.

```python
from omnigate import ring_rules

print(ring_rules.evaluate())
```

| Name | What it does |
| --- | --- |
| `evaluate` | Checks all examples, or one family, with both readers |
| `collect` | Gives the examples with their expected decisions |
| `run` | Gives the decisions of the first reader, in Python |
| `independent` | Gives the decisions of the second reader, in JavaScript |
| `compare` | Stops at the first difference between two reports |
| `replay` | Checks one raw JSON input and gives its decisions |
| `Difference`, `Invalid` | The two errors a caller has to handle |
| `INTERFACE_VERSION` | Goes up when an existing user has to change something |

### Test them

Use Python 3.12 on Linux, and Node.js 22 or later for the second reader. Only
installing the dependencies needs a connection. No other Foundry repository is
needed.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r requirements.lock
python -m pip install --no-index --no-build-isolation --no-deps .
python -m pytest -q tests
omnigate-rings --all --compare
omnigate-rings --case C05 --compare
python -m testkit.rings --result > ../result.json
```

The full comparison covers 40 families, 90 variants and 144 steps, and must
report zero differences. A refused job can be a correct result. Exit code 0
means that the evaluation worked, 1 means that the readers or an example
disagree, and 2 means that the input or a reader could not be used.

The last command is the [test kit](testkit/README.md). It also checks that two
deliberately broken versions are noticed, and writes a result with the digest of
everything it tested.

A [report](src/omnigate/rings/data/schemas/report.json) includes internal
counters. Use only made-up data, and never show a report to several users.

### Where they come from

The files under `src/omnigate/rings` are an unchanged copy from
[openXfoundry-code](https://github.com/opensoft/openXfoundry-code).
[provenance.json](provenance.json) records the source and digest of each copied
file, and [NOTICE](NOTICE) says what was adapted. Until openXfoundry, openXmuscle
and openXfactory use this package, both copies must stay the same.
