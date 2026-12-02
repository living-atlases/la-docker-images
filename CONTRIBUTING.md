# Contributing to la-docker-images

Thanks for helping. This repo builds and publishes the `livingatlases/*` Docker images that
[la-docker-compose](https://github.com/living-atlases/la-docker-compose) and the rest of the
[Living Atlas](https://living-atlases.gbif.org/) tooling deploy. It builds images; it does not
deploy portals.

## Where to start

- [`services-definition.yml`](services-definition.yml) is the entry point: one entry per
  service, with its build tool, source and versions. Most changes are an entry there plus,
  when the generic Maven or Gradle builder does not fit, a `Dockerfile` under `services/`.
- [`AGENTS.md`](AGENTS.md) has the repository map and the common tasks.
- Issues labelled `good first issue` are self-contained: one service, one check, no cluster.
- Running a Living Atlas yourself? An image that will not start on your stack is worth an
  issue: the image and tag, the first error line of the container log, and your base OS.

Comment on an issue before starting a large piece of work, so nobody duplicates it.

## Ground rules

1. **Reproducible builds.** A build has to be reproducible from this repo: pinned base images,
   pinned versions, no step that depends on the state of one machine.
2. **No site-specific data.** No real hostnames, IPs, credentials or inventories in
   Dockerfiles, templates, tests or issues.
3. **Every fix comes with a check that fails without it.** A case in `common-tests/`, a
   `scripts/test-*.sh` fixture, or a test in `test_build_logic.py`. A check that stays green on
   the broken code does not count.
4. **Security rebuilds are first-class.** When a base image ships a fixed library, the rebuild
   and its republished tags are the deliverable, not a side effect.

## Checks to run before opening a PR

```bash
python3 -m pytest scripts/test_build_logic.py scripts/test-dockerfile-generation.py
for t in scripts/test-*.sh; do bash "$t"; done
bash scripts/run-container-tests.sh <image>   # a built image, against common-tests/
```

The pytest files need no Docker daemon, and of the shell tests only
`test-security-upgrade.sh` does (it checks real base images).
`run-container-tests.sh` needs the image locally.

## Issues and labels

GitHub issues are the shared task list, for people and for agents. An issue has to make sense
to someone who wasn't in the conversation that produced it: a new contributor, or an agent
starting a fresh session.

- The body follows [`.github/ISSUE_TEMPLATE/task.md`](.github/ISSUE_TEMPLATE/task.md): what's
  wrong or could be better, why it matters, "done when" checkboxes, where to look, and a
  one-line status. Keep it short; it always shows the current state, so edit it instead of
  piling up corrections.
- **"Done when" has to be verifiable from outside our CI**: a published tag, a command run
  against an image and its output, a test in this repo. "Build N is green" proves nothing to
  anyone who cannot see that build.
- **No site-specific data**, in the body or in comments. Name a secret, never paste its value;
  an edit does not remove it from the issue history.
- Each work session ends with one comment: what was done, what was checked and how, and what
  must not be touched. Agent-only detail goes in a collapsed
  `<details><summary>Agent handover</summary>` block in that comment.
- Commits reference the issue: `Refs #N` for partial work, `Fixes #N` when it closes it.

### Labels

Few labels, each with one meaning. The kind of work is the native issue type (Task, Bug,
Feature), not a label.

- **Urgency, exactly one per issue:** `urgent` (drop other work), `this-week`,
  `when-possible`. A maintainer sets it. An agent may propose a change in a comment, but never
  sets or raises it.
- **Area, one or more:** `ci`, `build`, `images`, `next-gen`. A new area is added to this list
  in the same change.
- **Security:** `security`, plus `severity: critical`, `high` or `medium`. Report what is
  affected and how to mitigate it; no exploitation steps, and nothing about the state of a
  particular installation.
- **State, only while it applies:** `blocked` (waiting on something outside the issue, and the
  status line says what) and `needs-decision` (waiting for a maintainer's call, assigned to
  them, with the question in the status line). Remove the label as soon as it stops applying.
- `good first issue` and `help wanted`, as described above. A maintainer sets them.

## Pull requests

- One topic per PR, with a description that says what was broken, why, and how you proved the
  fix.
- Commit messages explain the *why*. The diff already shows the *what*.
- CI builds and publishes images, so a maintainer triggers it: a PR from a fork will not run it
  by itself.

## License

By contributing you agree that your work is released under this repository's
[LICENSE](LICENSE).
