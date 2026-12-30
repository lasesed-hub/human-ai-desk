# Contributing to human-ai-desk

기여를 환영합니다! / Contributions are welcome.

## Rules / 규칙

- **Zero dependencies.** The package must run on Python 3.9+ standard library only.
- **Never weaken safety.** Keep all existing safety warnings and safety behaviour intact:
  - the killswitch stays time-boxed (default 60 s, hard ceiling 600 s, no infinite lock) and dry-run by default;
  - live input blocking stays opt-in behind `--i-understand-risk`;
  - a failed unlock must never be reported as released;
  - generated scripts are never auto-executed.
- **Tests first.** Run the full suite before opening a PR:

  ```bash
  python3 -m unittest discover -s tests -v
  ```

  Add tests in `tests/` for any behaviour change, using the mock adapter / fake runners (never real keyboard or mouse input). All 168 existing tests (1 skipped on non-live platforms) must keep passing.
- **Local only.** No network calls, no telemetry, no accounts.
- **Docs stay bilingual.** Update both the Korean and English parts of `README.md` when you change flags or behaviour.
- **No personal data.** Do not include names, phone numbers, emails, home paths or other private data in issues, examples, commits or tests.

## Flow

1. Fork and branch (`git checkout -b fix/short-description`).
2. Make the change and run the tests.
3. Open a PR describing **what** changed and **why**.
