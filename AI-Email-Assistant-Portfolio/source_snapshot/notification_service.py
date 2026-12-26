
import threading

from notification_manager import NotificationManager
from notification_cache import NotificationCache


from notification_manager import notification_slot_ready

def ensure_outbox(db):
    with db.connection() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS notification_outbox (
                id INTEGER PRIMARY KEY,
                account_id INTEGER NOT NULL REFERENCES accounts(id) ON DELETE CASCADE,
                message_id TEXT NOT NULL,
                notification_type TEXT NOT NULL,
                subject TEXT NOT NULL,
                delivered INTEGER NOT NULL DEFAULT 0,
                UNIQUE(account_id, message_id, notification_type)
            )
        """)


def deliver_pending_notification(db, urgent_only=False):
    """Attempt exactly one eligible queued email notification."""
    if not notification_slot_ready():
        return False
    ensure_outbox(db)
    with notification_lock:
        with db.connection() as conn:
            row = conn.execute("""
                SELECT q.*
                FROM notification_outbox q
                JOIN accounts a ON a.id = q.account_id
                JOIN emails e ON e.account_id = q.account_id
                             AND e.message_id = q.message_id
                WHERE q.delivered = 0
                  AND a.is_active = 1 AND e.is_trashed = 0
                  AND (? = 0 OR q.notification_type = 'urgent')
                ORDER BY CASE q.notification_type
                    WHEN 'urgent' THEN 0 WHEN 'important' THEN 1 ELSE 2 END,
                    q.id
                LIMIT 1
            """, (int(urgent_only),)).fetchone()
        if row is None:
            return False
        cache = NotificationCache(row["account_id"])
        kind = row["notification_type"]
        message_id = row["message_id"]
        already = cache.already_notified(message_id, kind)
        if not already:
            manager = NotificationManager()
            notify = {
                "urgent": manager.notify_urgent,
                "important": manager.notify_important,
                "draft": manager.notify_draft,
            }[kind]
            if not notify(row["subject"]):
                return False
        # Keep completed rows for deduplication across restarts.
        with db.connection() as conn:
            conn.execute("UPDATE notification_outbox SET delivered = 1 WHERE id = ?", (row["id"],))
        if not already:
            cache.mark_notified(message_id, kind)
            print("Queued notification delivered:", kind)
        return not already



# ==================================================
# 1. NOTIFICATION SERVICE LOCK
# ==================================================

notification_lock = threading.Lock()


# ==================================================
# 2. NOTIFICATION SERVICE
# ==================================================

class NotificationService:

    def __init__(self, account_id=None):

        self.manager = NotificationManager()

        self.cache = NotificationCache(account_id)

        with self.cache.db.connection() as conn:

            account = conn.execute(
                "SELECT email_address FROM accounts "
                "WHERE id = ?",
                (self.cache.account_id,)
            ).fetchone()

        self.email_address = account["email_address"]


    # ==============================================
    # 3. SEND UNIQUE NOTIFICATION
    # ==============================================

    def send_unique_notification(self, message_id, notification_type, subject):
        if notification_type not in ("urgent", "important", "draft"):
            return False
        subject = f"{self.email_address} | {subject}"
        ensure_outbox(self.cache.db)
        with notification_lock:
            if self.cache.already_notified(message_id, notification_type):
                return False
            with self.cache.db.connection() as conn:
                result = conn.execute("""
                    INSERT OR IGNORE INTO notification_outbox
                        (account_id, message_id, notification_type, subject)
                    VALUES (?, ?, ?, ?)
                """, (self.cache.account_id, message_id, notification_type, subject))
                queued = result.rowcount == 1
            if queued:
                print("Notification queued:", notification_type)
            return queued


    # ==============================================
    # 4. PROCESS NEW EMAIL ANALYSIS AND DRAFTS
    # ==============================================

    def process_notifications(
        self,
        previous_cache,
        current_cache,
        unread_ids
    ):

        counts = {
            "urgent": 0,
            "important": 0,
            "draft": 0
        }

        for message_id in unread_ids:

            record = current_cache.get(message_id)

            if not isinstance(record, dict):
                continue

            analysis = record.get("analysis", {})

            if not isinstance(analysis, dict):
                continue

            if analysis.get("is_promotional"):
                continue

            category = str(
                analysis.get("category", "")
            ).lower()

            if category in (
                "spam",
                "promotions",
                "promotional",
                "marketing"
            ):
                continue

            subject = (
                record.get("subject")
                or "Email without subject"
            )

            old_record = previous_cache.get(
                message_id,
                {}
            )

            if not isinstance(old_record, dict):
                old_record = {}

            old_analysis = old_record.get("analysis")

            newly_analyzed = not isinstance(
                old_analysis,
                dict
            )

            # Notify only newly analyzed emails.

            if newly_analyzed:

                if analysis.get("is_urgent") is True:

                    if self.send_unique_notification(
                        message_id,
                        "urgent",
                        subject
                    ):

                        counts["urgent"] += 1

                elif analysis.get("is_important") is True:

                    if self.send_unique_notification(
                        message_id,
                        "important",
                        subject
                    ):

                        counts["important"] += 1

            # Notify only newly created Gmail drafts.

            old_draft_id = old_record.get(
                "gmail_draft_id"
            )

            new_draft_id = record.get(
                "gmail_draft_id"
            )

            if new_draft_id and not old_draft_id:

                if self.send_unique_notification(
                    message_id,
                    "draft",
                    subject
                ):

                    counts["draft"] += 1

        print("\nNOTIFICATION QUEUE SUMMARY")

        for key, value in counts.items():

            print(f"{key}: {value}")

        return counts

# AI_ASSISTANT_STABILITY_FIX_V1
