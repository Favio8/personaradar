# Changelog

All notable changes to **PersonaRadar** are documented in this file.

## [0.2.18] - 2026-12-06

### Added
- **Multimodal Evidence Workbench**: Added `GET /api/member/radar/readings/{rec_id}/evidence-image` to serve cropped PDF table evidence and full-page views directly from verified local PDFs, paired with an above-the-fold MiniCPM grounding strip and split-pane **Multimodal Evidence Audit Drawer** (`EvidenceShowcase`).
- **Autonomous Agent Action Trace**: Upgraded the scan task panel with structured multi-step action cards (initial source selection, automatic replanning, and reference lookup) plus quick research goal presets.
- **Open-Source Governance & CI**: Added Apache-2.0 `LICENSE`, `CONTRIBUTING.md`, `SECURITY.md`, `CITATION.cff`, GitHub Actions CI workflow, and Issue/PR templates.

### Changed
- **Desktop Visual Polish**: Unified the Windows startup screen, cached startup preview, and system tray panel onto the *Ink & Vermilion* visual system; added a sidebar local-model readiness badge.
- **Frameless Desktop Chrome**: Increased the top frosted scroll fade height (`48px` → `76px`) and drag strip (`19px` → `28px`) for cleaner visual separation under floating window controls.

### Fixed
- Fixed right/top Ant Design drawer headers (including the「消息记录」"全部已读" action and report export buttons) overlapping with the floating desktop window controls (`- □ ×`).

## [0.2.17] - 2026-12-05
- Verified explicitly requested PDF table cells (row, column, metric, value) and recovered empty paper searches via fallback queries.

## [0.2.16] - 2026-12-05
- Bound visual PDF table readings to visible PDF text-layer coordinates and enabled reference-ID replanning when initial source searches miss a named paper.

## [0.2.15] - 2026-12-04
- Added grounded single-model `MiniCPM-V 4.7` multi-step visual follow-up (`overview` page selection → `followup` cropped inspection → critic check).

## [0.2.14] - 2026-12-04
- Added scan history drawer, active scan cancellation, and targeted retry for failed sources or incomplete phases.
- Attached verified Zotero PDFs before drafting structured reading and recommendation child notes.
- Confirmed desktop reminders only after delivery and added cached papers/news startup previews.

## [0.2.12] - 2026-12-03
- Shortened Windows standalone desktop startup with phased background service initialization and independent paper/news schedules.
