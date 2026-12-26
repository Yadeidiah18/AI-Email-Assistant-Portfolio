

import threading
import time
from copy import deepcopy
from account_manager import AccountManager
from app_paths import get_account_paths

from notification_service import NotificationService

from sqlite_storage import SQLiteStorage
from backup_manager import BackupManager
from main import (
    load_cache,
    save_record,
    connect_gmail,
    connect_gemini,
    read_emails,
    recover_missing_replies,
    can_approve_reply
)

from gmail_draft import save_replies_to_gmail


from quota_manager import analysis_cancellation, analysis_stop_requested



# ==================================================
# 1. BACKGROUND CONFIGURATION
# ==================================================

CHECK_INTERVAL = 300
MAX_DRAFTS_PER_CYCLE = 2

cycle_lock = threading.Lock()

account_rotation = 0


# ==================================================
# 2. SELECT SUITABLE DRAFT CANDIDATES
# ==================================================

def get_eligible_drafts(cache, unread_ids):

    eligible = {}

    for message_id in unread_ids:

        record = cache.get(message_id)

        if not isinstance(record, dict):
            continue

        analysis = record.get("analysis", {})

        if not isinstance(analysis, dict):
            continue

        if analysis.get("requires_reply") is not True:
            continue

        if analysis.get("is_promotional"):
            continue

        category = str(
            analysis.get("category", "")
        ).lower()

        if category in ["spam", "promotions"]:
            continue

        if record.get("reply_status") in [
            "rejected",
            "skipped"
        ]:
            continue

        if record.get("gmail_draft_id"):
            continue

        allowed, reason = can_approve_reply(
            analysis
        )

        if not allowed:

            print(
                "Draft waiting for user input:",
                record.get("subject", "")
            )

            continue

        eligible[message_id] = record

    return eligible


# ==================================================
# 3. SAVE SUITABLE GMAIL DRAFTS
# ==================================================

def save_background_drafts(
    service,
    cache,
    unread_ids,
    account_id=None
):

    eligible = get_eligible_drafts(
        cache,
        unread_ids
    )

    if not eligible:
        return 0, 0

    def persist_record(
        candidate_cache,
        message_id,
        record
    ):

        # Always save the complete original cache.

        save_record(
            cache,
            message_id,
            record,
            account_id
        )

        candidate_cache[message_id] = record

    return save_replies_to_gmail(
        service,
        eligible,
        persist_record,
        max_drafts=MAX_DRAFTS_PER_CYCLE
    )


# ==================================================
# 4. RUN ONE BACKGROUND ANALYSIS CYCLE
# ==================================================

def run_account_cycle(selected_account_id=None):

    if not cycle_lock.acquire(blocking=False):

        return {
            "status": "busy",
            "message": "Analysis already running."
        }

    gemini_client = None
    service = None

    result = {
        "status": "running",
        "newly_analyzed": 0,
        "already_analyzed": 0,
        "analysis_failed": 0,
        "recovered_replies": 0,
        "recovery_failed": 0,
        "drafts_created": 0,
        "drafts_failed": 0,
        "urgent_notifications": 0,
        "important_notifications": 0,
        "draft_notifications": 0,
        "notification_failed": 0,
        "emails_sent": 0,
        "completed_at": None,
        "message": ""
    }

    try:

        print("\n" + "=" * 60)

        print("AUTOMATIC BACKGROUND ANALYSIS")

        print("=" * 60)

        # ==========================================
        # LOAD EXISTING ANALYSIS HISTORY
        # ==========================================

        cache = load_cache(selected_account_id)

        previous_cache = deepcopy(cache)

        # ==========================================
        # CONNECT TO GMAIL
        # ==========================================

        service = connect_gmail(selected_account_id)

        # ==========================================
        # INITIAL SQLITE SYNCHRONIZATION
        # ==========================================

        storage = SQLiteStorage()

        account_id = storage.get_account_id(
            service
        )

        storage.validate_account(
            account_id
        )

        if (
            selected_account_id is not None
            and account_id != selected_account_id
        ):
            raise RuntimeError("Gmail account mismatch.")

        result["account_id"] = account_id

        storage.sync_cache(
            account_id,
            cache
        )

        # ==========================================
        # CONNECT TO GEMINI
        # ==========================================

        gemini_client = connect_gemini()

        # ==========================================
        # ANALYZE UNREAD EMAILS
        # ==========================================

        (
            records,
            cached_count,
            new_count,
            failed_count,
            unread_ids

        ) = read_emails(
            service,
            gemini_client,
            cache,
            selected_account_id
        )

        result["newly_analyzed"] = new_count

        result["already_analyzed"] = cached_count

        result["analysis_failed"] = failed_count

        # ==========================================
        # RECOVER PREVIOUSLY MISSING REPLIES
        # ==========================================

        # Recover old replies only when new analysis
        # has completed without errors.

        if failed_count == 0 and not analysis_stop_requested():

            (
                recovered_count,
                recovery_failed

            ) = recover_missing_replies(
                service,
                gemini_client,
                cache,
                unread_ids,
                selected_account_id
            )

            result["recovered_replies"] = (
                recovered_count
            )

            result["recovery_failed"] = (
                recovery_failed
            )

        # ==========================================
        # CREATE SUITABLE GMAIL DRAFTS
        # ==========================================

        # Never send emails automatically.

        if analysis_stop_requested():
            draft_count, draft_failed = 0, 0
        else:
            (
                draft_count,
                draft_failed

            ) = save_background_drafts(
                service,
                cache,
                unread_ids,
                selected_account_id
            )

        result["drafts_created"] = draft_count

        result["drafts_failed"] = draft_failed

        # ==========================================
        # AUTOMATIC WINDOWS NOTIFICATIONS
        # ==========================================

        storage.sync_cache(
            account_id,
            cache,
            unread_ids
        )

        try:

            notification_service = NotificationService(
                selected_account_id
            )

            notification_counts = (
                notification_service.process_notifications(
                    previous_cache,
                    cache,
                    unread_ids
                )
            )

            result["urgent_notifications"] = (
                notification_counts.get("urgent", 0)
            )

            result["important_notifications"] = (
                notification_counts.get("important", 0)
            )

            result["draft_notifications"] = (
                notification_counts.get("draft", 0)
            )

        except Exception as notification_error:

            result["notification_failed"] += 1

            print(
                "Background notification error:",
                notification_error
            )

        print(
            "SQLite background synchronization completed."
        )

        # ==========================================
        # AUTOMATIC DATABASE BACKUP
        # ==========================================

        try:

            backup_manager = BackupManager()

            backup_result = (
                backup_manager.run_scheduled_backup()
            )

            result["backup_status"] = (
                backup_result["status"]
            )

            print(
                "Automatic backup status:",
                backup_result["status"]
            )

        except Exception as backup_error:

            result["backup_status"] = "error"

            print(
                "Background backup warning:",
                backup_error
            )

        # ==========================================
        # DETERMINE FINAL CYCLE STATUS
        # ==========================================

        if (
            result["analysis_failed"]
            or result["recovery_failed"]
            or result["drafts_failed"]
            or result["notification_failed"]
        ):

            result["status"] = "partial"

            result["message"] = (
                "Analysis completed with errors. "
                "Failed work can retry next cycle."
            )

        elif analysis_stop_requested():

            result["status"] = "paused"
            result["message"] = "Analysis paused; completed work saved."

        else:

            result["status"] = "success"

            result["message"] = (
                "Background analysis completed."
            )

    except Exception as error:

        result["status"] = "error"

        result["message"] = str(error)

        print(
            "Background analysis error:",
            error
        )

    finally:

        # ==========================================
        # CLEAN UP GEMINI CONNECTION
        # ==========================================

        if gemini_client is not None:

            try:

                gemini_client.close()

            except Exception as error:

                print(
                    "Gemini cleanup error:",
                    error
                )

        # ==========================================
        # CLEAN UP GMAIL CONNECTION
        # ==========================================

        if service is not None:

            try:

                service.close()

            except Exception as error:

                print(
                    "Gmail cleanup error:",
                    error
                )

        result["completed_at"] = time.strftime(
            "%Y-%m-%d %H:%M:%S"
        )

        cycle_lock.release()

    # ==============================================
    # DISPLAY BACKGROUND CYCLE SUMMARY
    # ==============================================

    print("\nBACKGROUND CYCLE SUMMARY (notification counts = queued)")

    for key, value in result.items():

        print(f"{key}: {value}")

    return result


# ==================================================
# 5. AUTOMATIC MONITORING ENGINE
# ==================================================

def _run_background_cycle(selected_account_id=None):

    global account_rotation

    if selected_account_id is not None:
        accounts = AccountManager().get_active_accounts()

        if not any(
            account["id"] == selected_account_id
            for account in accounts
        ):
            return {
                "status": "error",
                "message": "Invalid or inactive account."
            }

        if not get_account_paths(
            selected_account_id
        )["token_file"].is_file():
            return {
                "status": "error",
                "message": "Account token missing."
            }

        return run_account_cycle(selected_account_id)

    accounts = AccountManager().get_active_accounts()

    if not accounts:
        return {
            "status": "error",
            "message": "No active Gmail accounts."
        }

    ready = all(
        get_account_paths(account["id"])["token_file"].is_file()
        for account in accounts
    )

    if not ready:
        return {
            "status": "error",
            "message": "Account migration required."
        }

    results = []

    start = account_rotation % len(accounts)

    accounts = accounts[start:] + accounts[:start]

    account_rotation = (
        start + 1
    ) % len(accounts)

    for account in accounts:

        if analysis_stop_requested():
            break

        print(
            "Processing Gmail account:",
            account["email_address"]
        )

        result = run_account_cycle(account["id"])
        results.append(result)

    counters = [
        "newly_analyzed",
        "already_analyzed",
        "analysis_failed",
        "recovered_replies",
        "recovery_failed",
        "drafts_created",
        "drafts_failed",
        "urgent_notifications",
        "important_notifications",
        "draft_notifications",
        "notification_failed",
        "emails_sent"
    ]

    summary = {
        key: sum(
            result.get(key, 0)
            for result in results
        )
        for key in counters
    }

    statuses = [
        result.get("status")
        for result in results
    ]

    if analysis_stop_requested():
        status = "paused"

    elif all(status == "success" for status in statuses):
        status = "success"

    elif all(status == "error" for status in statuses):
        status = "error"

    else:
        status = "partial"

    summary.update({
        "status": status,
        "accounts_processed": len(results),
        "account_results": results,
        "completed_at": time.strftime(
            "%Y-%m-%d %H:%M:%S"
        ),
        "message": "Multi-account analysis completed: " + status
    })

    return summary


def run_background_cycle(selected_account_id=None, stop_event=None):

    from account_manager import account_lock

    if not account_lock.acquire(blocking=False):
        return {
            "status": "busy",
            "message": "Another account operation is running."
        }

    try:
        with analysis_cancellation(stop_event):
            return _run_background_cycle(selected_account_id)

    finally:
        account_lock.release()


class BackgroundAgent:

    def __init__(
        self,
        interval=CHECK_INTERVAL,
        on_result=None
    ):

        self.interval = interval

        self.on_result = on_result

        self.stop_event = threading.Event()

        self.wake_event = threading.Event()

        self.state_lock = threading.Lock()

        self.worker = None

        self.paused = False

    # ==============================================
    # START AUTOMATIC MONITORING
    # ==============================================

    def start(self):

        with self.state_lock:

            if self.worker and self.worker.is_alive():

                return False

            self.stop_event.clear()

            self.wake_event.clear()

            self.paused = False

            self.worker = threading.Thread(
                target=self.monitor,
                daemon=True
            )

            self.worker.start()

        return True

    # ==============================================
    # MONITOR EMAILS AUTOMATICALLY
    # ==============================================

    def monitor(self):

        while not self.stop_event.is_set():

            self.wake_event.clear()

            with self.state_lock:

                paused = self.paused

            if paused:

                self.wake_event.wait()

                continue

            result = run_background_cycle()

            if self.on_result:

                try:

                    self.on_result(result)

                except Exception as error:

                    print(
                        "Result callback error:",
                        error
                    )

            if self.stop_event.is_set():

                break

            self.wake_event.wait(
                self.interval
            )

    # ==============================================
    # MANUAL ANALYZE NOW
    # ==============================================

    def analyze_now(self):

        with self.state_lock:

            if self.paused:

                return False

            if not self.worker:

                return False

            if not self.worker.is_alive():

                return False

            self.wake_event.set()

        return True

    # ==============================================
    # PAUSE AUTOMATIC MONITORING
    # ==============================================

    def pause(self):

        with self.state_lock:

            self.paused = True

        self.wake_event.set()

    # ==============================================
    # RESUME AUTOMATIC MONITORING
    # ==============================================

    def resume(self):

        with self.state_lock:

            self.paused = False

        self.wake_event.set()

    # ==============================================
    # STOP AUTOMATIC MONITORING
    # ==============================================

    def stop(self):

        self.stop_event.set()

        self.wake_event.set()

    # ==============================================
    # CHECK MONITORING STATUS
    # ==============================================

    def is_running(self):

        return bool(
            self.worker
            and self.worker.is_alive()
        )


# ==================================================
# 6. STANDALONE TEST
# ==================================================

if __name__ == "__main__":

    run_background_cycle()

# AI_ASSISTANT_STABILITY_FIX_V1
