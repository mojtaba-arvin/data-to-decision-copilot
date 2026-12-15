# actionlint compatibility for GitHub Actions concurrency queues

GitHub Actions supports workflow-level `concurrency.queue` with `single` and `max`. Keep the Bootstrap pending-work workflows' `queue: single` semantics: removing the key changes the queue contract.

The released actionlint versions used by current adopters may still report this exact false positive:

```text
unexpected key "queue" for "concurrency" section. expected one of "cancel-in-progress", "group"
```

Use the Bootstrap compatibility wrapper instead of a broad `-ignore`:

```sh
python scripts/github-repository-bootstrap/actionlint_compat.py
```

The wrapper runs actionlint with its normal checks enabled and accepts only a `syntax-check` diagnostic that simultaneously matches the exact message, one of these two managed files, and a source snippet containing `queue: single`:

- `.github/workflows/pending-actions.yml`
- `.github/workflows/pending-actions-manual.yml`

ShellCheck, expression validation, permissions, action references, every other syntax diagnostic, and findings in every other workflow remain errors. Malformed output or an unexpected actionlint exit status also fails closed. Do not disable ShellCheck or use a global regular-expression ignore.

When actionlint learns this documented GitHub key, the false-positive diagnostic disappears and the wrapper passes without suppressing anything. Keep the queue fields and their regression tests; remove the compatibility wrapper only after the supported actionlint version is pinned and verified across the adopter fleet.
