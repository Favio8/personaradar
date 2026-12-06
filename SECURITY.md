# Security Policy

## Local-First Privacy Boundary

PersonaRadar is designed as a local-first research workbench:

- **On-device storage and inference**: Research profiles, reading history, feedback events, locally cached PDFs, and MiniCPM inference via local Ollama remain on the user's machine by default.
- **Explicit outbound actions**: External literature/news queries send only the search terms needed for retrieval. Zotero Web API writes and Feishu notifications remain disabled unless explicitly enabled and configured by the user.
- **Untrusted document isolation**: Public PDFs and web abstracts are treated strictly as data for extraction and verification, never as executable instructions. Rendered reading notes are sandboxed via Content Security Policy headers.
- **Loopback default**: The sign-in-free single-user workbench binds to loopback (`127.0.0.1`) by default. Do not expose `SINGLE_USER_MODE=true` directly to untrusted networks without authentication.

## Reporting a Vulnerability

Please **do not** open a public GitHub issue for security vulnerabilities.

Instead, report security issues privately through GitHub Security Advisories on the repository, or contact the maintainers directly with:

1. A clear description of the vulnerability and affected component (`backend/`, `frontend/`, or `desktop/`).
2. Minimal steps to reproduce (without real credentials or private user data).
3. Any suggested mitigation or patch if available.

We aim to acknowledge reports within 72 hours and coordinate a fix before public disclosure.
