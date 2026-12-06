## Summary
<!-- Briefly explain what this PR changes and why. -->

## Verification
Record clearly which checks ran and what backend/model setup was used:

- [ ] Backend `ruff check` & `pytest` (`backend/`)
- [ ] Frontend `pnpm test` & `pnpm build` (`frontend/`)
- [ ] Playwright E2E (`frontend/tests/e2e/`)
- [ ] Verification mode noted below:
  - `unit_mock` / `live_model` (model tags: `...`) / `desktop_readback`

## Safety & Hygiene Checklist
- [ ] No personal workspaces, credentials, `.env` files, model weights, or generated installers committed.
- [ ] Existing recommendation and Zotero export receipts remain backward compatible.
