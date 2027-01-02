<!-- Short answers are fine. Needed before a merge: green CI, the section "AI assistance" (maintainers may leave it out), and the confirmation below it. -->

## What and why

<!-- The problem, and how you solved it. Link the issue, for example "Closes #123". -->

**What a user will notice** (a new option, a different answer, an input that is now refused, or "nothing"):

## Validation

<!-- Write the result behind each command. Do not write that a check passed if you did not run it. -->

```text
bash .github/scripts/python-checks.sh   ->
python tools/check_docs.py              ->
```

Environment (operating system, Python, ROS and Gazebo if used):

Evidence level, keep the highest one that you reached (simulation is never physical validation):
Implemented / Build-tested / Simulated / Physically validated (say how) / Documentation only

## AI assistance

<!-- Required for contributors who are not project maintainers. Tick one. Do not add AI tools as commit co-authors. -->

- [ ] I did not use an AI tool to write, change or review any part of this pull request.
- [ ] I used an AI tool. Tool and model:
  What it did (code, tests, documentation, review, other):

Every author confirms this personally, with or without an AI tool. We cannot merge without it:

- [ ] I reviewed every line, ran the checks above myself, and can explain and defend the change.

## Checklist

- [ ] One problem, with tests for changed behavior. No test or check was deleted, skipped or weakened.
- [ ] Docstrings, comments and help texts match the change. I left the project documents (`docs/`, `README.md`, `CHANGELOG.md` and similar) to the maintainers, unless the issue asks for a document.
- [ ] No new dependency, or an ADR records it. Third-party material is listed in `THIRD_PARTY_NOTICES.md`.
- [ ] If `frontend/` changed, `digital_twin/` was rebuilt and committed in the same change.
- [ ] No credentials or private data, no force-push, and my branch is up to date with `main`.
- [ ] I read [CONTRIBUTING.md](../CONTRIBUTING.md), and I am responsible for everything in this pull request.

## Risks and open questions

<!-- Anything unsure, skipped or not tested. Write "none" if there is nothing. -->
