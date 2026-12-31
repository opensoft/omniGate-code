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

## The service

omniGate sends an approved job to one machine. It checks the approval, picks a
machine that may do the job, reserves a place there and issues a permit. The
machine then chooses a free worker, and omniGate checks that choice before it
releases any input. It never starts one job twice.

This version is for **tests only**. It refuses to start for real work, takes no
key from outside and lets only made-up parts decide. It has two modes:

- In a **standalone test** the machine is made up too.
- In a **combination test** the machine is a real one outside this kit, with
  made-up work.

Every format that openXfactory has not published yet is marked `provisional`.
Two texts say what the service has to do: the
[ratified requirements](https://github.com/opensoft/omniGate-spec/blob/10752bb0e54a1a62f3ae9a4bd6879b28dcdd2e9c/openspec/specs/omnigate-service/spec.md)
and the
[ratified change for combination tests](https://github.com/opensoft/omniGate-spec/blob/10752bb0e54a1a62f3ae9a4bd6879b28dcdd2e9c/openspec/changes/add-omnimanager/specs/omnigate-service/spec.md).

### See one job run

You need Python 3.12 on Linux, Node.js 22 or later, and an installed PostgreSQL
server. The tests start their own server on a local socket and delete it again.
Only installing the dependencies needs a connection.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r requirements-service.lock
python -m pip install --no-index --no-build-isolation --no-deps --editable .
python -m testkit --once
```

The last command starts the real program and a made-up factory around it. One
job goes from the request to a recorded result. The output counts one start and
one release of input.

### Test it

```sh
python -m testkit --all --result result.json
```

This runs every test in several processes and takes between one and two minutes
on a large machine. `python -m pytest -q tests` runs the same tests in one process.

- An observer that the service cannot influence counts each start and each
  release of input.
- A test that is skipped or gives no result fails the whole run.
- [scenarios.json](testkit/scenarios.json) names the test for each ratified
  scenario. The run fails when one of them was not shown.
- [testkit/broken](testkit/broken/__init__.py) holds versions that are broken on
  purpose. Each one names the test that must notice it.
- [testkit/settings](testkit/settings) holds the settings of three made-up
  factories. The same tests run with each of them.

### Test a machine side against it

A machine side is a program such as omniManager. Two things help to build one:

- The [examples](examples/machine/README.md) say how a machine calls the service
  and show every message with its exact bytes, digests and signatures. You can use
  them without any code of omniGate.
- The kit can serve one combination test. It starts the service and the made-up
  factory, and writes the files for one machine:

```sh
python -m testkit --serve 127.0.0.1:8080 --folder out --result result.json
```

The kit then takes one order in each line, for example `job hello` or
`at after input lose`. `help` lists them all, and `end` stops the test.

To see it work without a real machine, start the made-up one in a second
terminal. It ends after one job, or when nobody has answered for five minutes:

```sh
python -m testkit.alone --setup out/machine.json --starts starts.jsonl --jobs 1
```

**For a real machine** three things differ:

- **The address:** name one that the machine can reach. `127.0.0.1` works on the
  same computer only. The connection is not encrypted, so nobody else should be
  able to reach that address.
- **The command file:** give your own with `--command FILE`. The usual one names
  an image that does not exist. [command.json](src/omnigate/service/formats/command.json)
  describes the file, and the image has to be on the machine already.
- **The two files in `out`:** copy `machine.json` and `turn-text.json` into one
  folder on the machine. The first one holds the machine's keys for this test, so
  keep it private.

`--limit NAME=NUMBER` changes a limit of the service, for example
`--limit permit_seconds=120`. You can repeat it. The names are under `limits` in
[settings.json](src/omnigate/service/formats/settings.json).

The kit listens on the address that you name and on no other. The service and the
made-up factory wait behind files in a private folder. When the test ends, also
with Ctrl+C or `kill`, everything but the result is deleted. After `kill -9` or a
crash of the kit, two folders and the files in `out` remain, with keys of the
test, and PostgreSQL runs on. The first line that the kit writes names the
folders and PostgreSQL.

The result counts what passed on the wire. When `calls_without_an_answer` is not
0, the service may have released more input than was counted.

### Start it yourself

`omnigate serve --settings FILE` starts the service. It needs an empty
PostgreSQL database, a folder for its own state and the address of each part.
[settings.json](src/omnigate/service/formats/settings.json) describes the file.
When a setting is wrong, the service names it and does not start.

## Ring rules

The **ring rules** decide whether a machine in a shared group may take a job.
This package also evaluates them offline, on made-up examples. The service asks
them for [every such decision](docs/ring-rules-trial.md).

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

### Test them alone

The ring rules need no database and none of the service's packages. Use Python
3.12 on Linux, and Node.js 22 or later for the second reader. Only installing
the dependencies needs a connection. No other Foundry repository is needed.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install --only-binary=:all: --require-hashes -r requirements.lock
python -m pip install --no-index --no-build-isolation --no-deps .
python -m pytest -q tests/rings tests/test_installed.py tests/test_interface.py
omnigate-rings --all --compare
omnigate-rings --case C05 --compare
```

The full comparison covers 40 families, 90 variants and 144 steps, and must
report zero differences. A refused job can be a correct result. Exit code 0
means that the evaluation worked, 1 means that the readers or an example
disagree, and 2 means that the input or a reader could not be used.

A [report](src/omnigate/rings/data/schemas/report.json) includes internal
counters. Use only made-up data, and never show a report to several users.

### Where they come from

The files under `src/omnigate/rings` are an unchanged copy from
[openXfoundry-code](https://github.com/opensoft/openXfoundry-code).
[provenance.json](provenance.json) records the source and digest of each copied
file, and [NOTICE](NOTICE) says what was adapted. Until openXfoundry, openXmuscle
and openXfactory use this package, both copies must stay the same.
