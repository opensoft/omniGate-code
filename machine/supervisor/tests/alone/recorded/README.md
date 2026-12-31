What Docker 29.10 and Linux 6.18 showed on December 31, 2026 for one container with the fixed settings,
while our small program waited in it. Paths and numbers were made general. One line is not recorded:
the output folder at `/out` in `mountinfo`, because that container had no limited file system for it.

| File | From |
| --- | --- |
| `asked.json` | What Docker was asked to create |
| `made.json`, `waits.json` | `GET /containers/NAME/json` before and after the start |
| `status`, `mountinfo`, `netdev` | `/proc` of the one process in the container |
