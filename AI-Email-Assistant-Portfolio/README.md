# AI Email Assistant

A personal Windows desktop project for intelligent email triage, drafted replies, reminders and account-aware automation.

**Portfolio edition:** the actual personal application is kept private. This repository contains selected implementation source from an earlier development snapshot and a separate **offline, runnable demonstration** using fictional email messages. No Gmail account, API key, paid subscription or model download is needed for the demonstration.

## Try the demo

Prerequisite: Python 3.10 or later. The graphical demo uses Tkinter (included with the standard Windows Python installation). The terminal demo uses only the Python standard library.

From this directory:

```powershell
python -m demo
```

Click **Analyze sample emails**, select an email, then click **Generate local draft** or **Mark reviewed**. Filter by priority to explore the dashboard.

For a computer without a graphical environment:

```powershell
python -m demo --cli
```

Run automated tests:

```powershell
python -m unittest discover -s tests -v
```

The demo uses an **in-memory SQLite database**, deterministic classification, extractive summaries and template-based replies rather than a live AI service. The reminder dates are supplied by fictional fixtures. It does not send, delete, download, or modify actual email. This is an illustrative demo, not an accuracy benchmark for the production AI model.

## Project architecture

```mermaid
flowchart TD
    A[Windows desktop interface] --> B[Account and background orchestration]
    B --> C[Gmail API and OAuth]
    B --> D[AI analysis provider]
    B --> E[(SQLite storage)]
    E --> F[Reminders and notifications]
    D --> G[Draft and review workflow]
    H[Signed release metadata] --> I[Update validation]
    I --> A
```

## Implementation highlights

- Multi-account Gmail authentication and account-specific processing
- Email categorization, importance detection, summaries and suggested replies
- Background processing, rate-limit handling and cancellation
- Draft review and manual approval for destructive operations
- SQLite-based persistence, reminders and desktop notifications
- Windows installer packaging and database migration/backup workflows
- Signed update metadata with version and SHA-256 integrity checks
- Git-based version control and Windows build verification

The personal project demonstrated these workflows on the developer's own Windows laptop. A build-verification workflow passed. Production OAuth approval, independent installer testing, Windows Authenticode signing and publicly hosted updates were not completed; the software is not represented as a verified public product.

## Technology

| Layer | Personal application | Offline demo |
|---|---|---|
| Desktop UI | Python, CustomTkinter | Tkinter |
| Email integration | Gmail API, OAuth 2.0 | Fictional fixtures |
| Analysis | Gemini API integration | Deterministic rules |
| Persistence | SQLite | In-memory SQLite |
| Background tasks | Python threading | Manual, synchronous demo actions |
| Packaging | PyInstaller, Inno Setup | Python source |
| Release integrity | Ed25519 metadata signature, SHA-256 | No update or installer behavior |

## Repository structure

```text
demo/                 Runnable synthetic-data desktop/CLI demo
tests/                Offline regression tests
source_snapshot/      Selected implementation reference files (not runnable as-is)
README.md             Architecture, features and scope
```

## Privacy and scope

This portfolio contains only deliberately selected code and fictional sample content. It excludes real mail, database files, authentication tokens, credentials, private signing keys, production installer and release files. Keep genuine email processing disabled unless the AI provider and access pattern meet applicable data-use and security requirements. The personal project used a cloud AI integration; this sample makes no network requests.

For interview discussion: explain why draft review, quota handling, account isolation, backups, and signed metadata matter; compare cloud AI deployment with local processing. Discuss the difference between a successful prototype and a production-ready release.
