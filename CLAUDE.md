# Doctor-me core

`doctor-me-core` and `doctor-me-core-prod` are the same project, kept as two
separate git repositories in sibling folders. `doctor-me-core-prod` is the copy
deployed on Render, because we cannot deploy `doctor-me-core` there.

## Keep both copies identical

- Make every change in both folders, in the same task. This covers added, edited
  and deleted files, including tests, requirements, config and docs.
- If a change starts in `doctor-me-core-prod`, copy it back to `doctor-me-core`.
- Never copy `.env`, `serviceAccountKey.json`, `.git`, `venv/` or `.venv/`
  between them.
- The repositories have unrelated git histories. Copy the files; do not merge
  one repository into the other.
- Before copying a file over, check that the other copy has no changes of its own
  that would be lost.

## Before finishing

1. Compare the folders, from their parent folder. No output means they match:

   ```bash
   diff -rq --strip-trailing-cr -x .git -x venv -x .venv -x __pycache__ \
     -x .env -x serviceAccountKey.json -x .pytest_cache -x .ruff_cache \
     doctor-me-core doctor-me-core-prod
   ```

2. Run `python -m pytest -q` in both folders.

## Pushing

Ask before pushing. `render.yaml` has `autoDeploy: true`, so a push to `main` in
`doctor-me-core-prod` may go live immediately.
