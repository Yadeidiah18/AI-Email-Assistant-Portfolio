
# ==================================================
# GEMINI API QUOTA MANAGER
# JSON + SQLITE INTEGRATION
# ==================================================

import json
import time
import threading

from pathlib import Path
from datetime import datetime, timezone

from app_paths import (
    QUOTA_USAGE_FILE,
    DATABASE_FILE
)

from database_manager import DatabaseManager


from contextlib import contextmanager

_analysis_control = threading.local()


@contextmanager
def analysis_cancellation(event):
    previous = getattr(_analysis_control, "event", None)
    _analysis_control.event = event
    try:
        yield
    finally:
        _analysis_control.event = previous


def analysis_stop_requested():
    event = getattr(_analysis_control, "event", None)
    return event is not None and event.is_set()


def check_analysis_cancelled():
    if analysis_stop_requested():
        raise QuotaLimitError("Analysis paused; remaining work preserved.")


def analysis_wait(seconds):
    event = getattr(_analysis_control, "event", None)
    if event is None:
        time.sleep(seconds)
    elif event.wait(seconds):
        check_analysis_cancelled()
    check_analysis_cancelled()



# ==================================================
# 1. CONFIGURATION
# ==================================================

QUOTA_FILE = QUOTA_USAGE_FILE

DAILY_REQUEST_LIMIT = 300

MINUTE_REQUEST_LIMIT = 5

COOLDOWN_SECONDS = 900

quota_lock = threading.RLock()


class QuotaLimitError(RuntimeError):

    pass


# ==================================================
# 2. QUOTA MANAGER
# ==================================================

class QuotaManager:

    def __init__(
        self,
        file_path=QUOTA_FILE,
        daily_limit=DAILY_REQUEST_LIMIT,
        minute_limit=MINUTE_REQUEST_LIMIT
    ):

        self.file_path = Path(file_path)

        self.daily_limit = daily_limit

        self.minute_limit = minute_limit

        self.lock = quota_lock

        self.db = None

        # Keep independent quota tests isolated
        # from the production database.

        self.use_sqlite = (
            self.file_path.resolve()
            == Path(QUOTA_FILE).resolve()
        )


    # ==============================================
    # 3. INITIALIZE DATABASE
    # ==============================================

    def initialize_storage(self):

        if not self.use_sqlite:

            return

        if self.db is None:

            manager = DatabaseManager(DATABASE_FILE)

            manager.initialize_database()

            self.db = manager


    # ==============================================
    # 4. LOAD QUOTA USAGE
    # ==============================================

    def load_usage(self):

        if not self.file_path.exists():

            return {
                "requests": [],
                "blocked_until": 0
            }

        with open(
            self.file_path,
            "r",
            encoding="utf-8"
        ) as file:

            return json.load(file)


    # ==============================================
    # 5. SAVE JSON QUOTA USAGE
    # ==============================================

    def save_usage(self, usage):

        temporary_file = self.file_path.with_suffix(
            ".tmp"
        )

        with open(
            temporary_file,
            "w",
            encoding="utf-8"
        ) as file:

            json.dump(
                usage,
                file,
                indent=4
            )

        temporary_file.replace(self.file_path)


    # ==============================================
    # 6. SYNCHRONIZE QUOTA HISTORY TO SQLITE
    # ==============================================

    def sync_database(self, usage):

        if not self.use_sqlite:

            return

        self.initialize_storage()

        with self.db.connection() as conn:

            conn.execute("BEGIN IMMEDIATE")

            existing_rows = conn.execute("""
                SELECT request_time

                FROM api_usage

                WHERE provider = 'gemini'
            """).fetchall()

            existing_times = set()

            for row in existing_rows:

                try:

                    recorded_time = (
                        datetime.fromisoformat(
                            row["request_time"]
                        )
                    )

                    if recorded_time.tzinfo is None:

                        recorded_time = (
                            recorded_time.replace(
                                tzinfo=timezone.utc
                            )
                        )

                    existing_times.add(
                        recorded_time.isoformat(
                            timespec="microseconds"
                        )
                    )

                except (ValueError, TypeError):

                    continue

            inserted = 0

            for timestamp in usage["requests"]:

                request_time = datetime.fromtimestamp(
                    timestamp,
                    tz=timezone.utc
                ).isoformat(
                    timespec="microseconds"
                )

                if request_time in existing_times:

                    continue

                conn.execute("""
                    INSERT INTO api_usage (
                        provider,
                        request_status,
                        request_time
                    )

                    VALUES (?, ?, ?)

                """, (
                    "gemini",
                    "reserved",
                    request_time
                ))

                existing_times.add(request_time)

                inserted += 1

            # Preserve the latest cooldown deadline.

            existing_setting = conn.execute("""
                SELECT setting_value

                FROM settings

                WHERE setting_key = ?
            """, (
                "gemini_blocked_until",
            )).fetchone()

            previous_block = 0

            if existing_setting is not None:

                previous_block = float(
                    json.loads(
                        existing_setting["setting_value"]
                    )
                )

            blocked_until = max(
                previous_block,
                usage["blocked_until"]
            )

            conn.execute("""
                INSERT INTO settings (
                    setting_key,
                    setting_value,
                    updated_at
                )

                VALUES (?, ?, CURRENT_TIMESTAMP)

                ON CONFLICT(setting_key)

                DO UPDATE SET

                    setting_value =
                        excluded.setting_value,

                    updated_at =
                        CURRENT_TIMESTAMP

            """, (
                "gemini_blocked_until",
                json.dumps(blocked_until)
            ))

        print(
            "SQLite quota history synchronized:",
            len(usage["requests"])
        )

        print(
            "New SQLite quota records:",
            inserted
        )


    # ==============================================
    # 7. MANUAL HISTORY SYNCHRONIZATION
    # ==============================================

    def sync_existing_history(self):

        with self.lock:

            usage = self.load_usage()

            self.sync_database(usage)


    # ==============================================
    # 8. CHECK AND RESERVE API REQUEST
    # ==============================================

    def reserve_request(self):

        check_analysis_cancelled()
        with self.lock:

            now = time.time()

            usage = self.load_usage()

            requests = [
                timestamp
                for timestamp in usage["requests"]
                if timestamp > now - 86400
            ]

            if now < usage["blocked_until"]:

                remaining = int(
                    usage["blocked_until"] - now
                )

                raise QuotaLimitError(
                    f"Gemini cooldown active. "
                    f"Retry after {remaining} seconds."
                )

            if len(requests) >= self.daily_limit:

                raise QuotaLimitError(
                    "Local 24-hour request limit reached."
                )

            recent_requests = [
                timestamp
                for timestamp in requests
                if timestamp > now - 60
            ]

            if len(recent_requests) >= self.minute_limit:

                raise QuotaLimitError(
                    "Local minute request limit reached."
                )

            requests.append(now)

            usage["requests"] = requests

            # Preserve the existing JSON quota protection.

            self.save_usage(usage)

            # Synchronize the reservation to SQLite.

            self.sync_database(usage)

            print(
                f"Gemini quota usage: "
                f"{len(requests)}/{self.daily_limit}"
            )


    # ==============================================
    # 9. ACTIVATE RATE LIMIT COOLDOWN
    # ==============================================

    def activate_cooldown(self):

        with self.lock:

            usage = self.load_usage()

            usage["blocked_until"] = max(
                usage["blocked_until"],
                time.time() + COOLDOWN_SECONDS
            )

            self.save_usage(usage)

            self.sync_database(usage)

            print(
                "Gemini rate limit detected. "
                "15-minute cooldown activated."
            )


    # ==============================================
    # 10. GET QUOTA STATUS
    # ==============================================

    def get_status(self):

        with self.lock:

            usage = self.load_usage()

            now = time.time()

            requests = [
                timestamp
                for timestamp in usage["requests"]
                if timestamp > now - 86400
            ]

            return {
                "requests_used": len(requests),

                "daily_limit": self.daily_limit,

                "remaining_requests": max(
                    0,
                    self.daily_limit - len(requests)
                ),

                "cooldown_active": (
                    now < usage["blocked_until"]
                ),

                "cooldown_remaining": max(
                    0,
                    int(usage["blocked_until"] - now)
                )
            }


# ==================================================
# 11. SHARED QUOTA MANAGER
# ==================================================

quota_manager = QuotaManager()

# AI_ASSISTANT_STABILITY_FIX_V1
