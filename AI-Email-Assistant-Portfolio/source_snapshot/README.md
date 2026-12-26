# Selected implementation source (reference only)

These files are copied from an earlier development snapshot of the personal Windows AI Email Assistant project. They illustrate the actual source architecture and are not the complete or latest production application. The snapshot predates later private installer and navigation changes.

| File | Responsibility |
|---|---|
| main.py | Gmail message parsing, structured AI analysis, reply review |
| background_agent.py | Account processing and background orchestration |
| desktop_assistant.py | Desktop UI, account selection and lifecycle |
| reminder_scheduler.py | Scheduled reminder processing |
| notification_manager.py, notification_service.py | Windows notifications and dispatch coordination |
| quota_manager.py | Rate-limit accounting, cancellation and cooldown |
| update_manager.py | Signed release metadata and version/hash validation |
| update_downloader.py | Controlled installer download and verification |

These reference files intentionally omit required production modules, OAuth client configuration, secure-storage implementation, real user data, release keys, and build artifacts. Do not run them directly; they are provided for code review. In particular, do not connect real mail content to a free-tier AI API. The offline demo in the repository root is the supported runnable component.
