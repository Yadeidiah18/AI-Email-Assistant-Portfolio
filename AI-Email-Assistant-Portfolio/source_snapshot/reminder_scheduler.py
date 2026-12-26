import threading
import time
from datetime import datetime, timedelta, timezone, date

from database_manager import DatabaseManager
from app_paths import DATABASE_FILE


class ReminderScheduler:

    def __init__(self, database_path=DATABASE_FILE):

        self.db = DatabaseManager(database_path)
        self.db.initialize_database()

        self.lock = threading.Lock()
        self.notification_gap = 180
        self.last_notification = None

    @staticmethod
    def is_expired(deadline, now):

        if not deadline:
            return False

        if "T" in deadline:

            deadline_dt = datetime.fromisoformat(deadline)

            return deadline_dt <= now

        return (
            date.fromisoformat(deadline)
            < now.astimezone().date()
        )

    @staticmethod
    def calculate_next_reminder(reminder, now):

        interval = reminder["interval_minutes"]
        deadline = reminder["deadline"]

        if deadline and "T" in deadline:

            deadline_dt = datetime.fromisoformat(deadline)

            remaining = deadline_dt - now

            if remaining <= timedelta(hours=1):
                interval = min(interval, 15)

            return min(
                now + timedelta(minutes=interval),
                deadline_dt
            )

        return now + timedelta(minutes=interval)

    def get_due_reminders(self, now=None):

        now = now or datetime.now(timezone.utc)

        due = []

        with self.db.connection() as conn:

            conn.execute("BEGIN IMMEDIATE")

            rows = conn.execute("""
                SELECT
                    reminders.*,
                    emails.message_id,
                    emails.subject,
                    emails.account_id,
                    accounts.email_address
                FROM reminders
                JOIN emails
                    ON emails.id = reminders.email_id
                JOIN accounts
                    ON accounts.id = emails.account_id
                WHERE reminders.status = 'pending'
                AND accounts.is_active = 1
                AND emails.is_trashed = 0
                ORDER BY reminders.next_reminder_at
            """).fetchall()

            for row in rows:

                reminder = dict(row)

                try:

                    if self.is_expired(
                        reminder["deadline"], now
                    ):

                        conn.execute("""
                            UPDATE reminders
                            SET status = 'expired'
                            WHERE id = ?
                        """, (reminder["id"],))

                        continue

                    next_time = datetime.fromisoformat(
                        reminder["next_reminder_at"]
                    )

                    if next_time <= now:
                        due.append(reminder)

                except (ValueError, TypeError) as error:

                    print(
                        "Invalid reminder schedule:",
                        reminder["id"],
                        error
                    )

        return due

    def mark_delivered(self, reminder, now=None):

        now = now or datetime.now(timezone.utc)

        next_time = self.calculate_next_reminder(
            reminder, now
        )

        with self.db.connection() as conn:

            conn.execute("""
                UPDATE reminders
                SET last_reminder_at = ?,
                    next_reminder_at = ?
                WHERE id = ?
                AND status = 'pending'
                AND next_reminder_at = ?
            """, (
                now.isoformat(),
                next_time.isoformat(),
                reminder["id"],
                reminder["next_reminder_at"]
            ))

    def get_pending_reminders(self, account_id):

        now = datetime.now(timezone.utc)

        with self.db.connection() as conn:

            rows = conn.execute(
                '''
                SELECT reminders.*, emails.message_id
                FROM reminders
                JOIN emails ON emails.id = reminders.email_id
                JOIN accounts ON accounts.id = emails.account_id
                WHERE emails.account_id = ?
                AND accounts.is_active = 1
                AND emails.is_trashed = 0
                AND reminders.status = 'pending'
                ORDER BY reminders.next_reminder_at
                ''',
                (account_id,)
            ).fetchall()

        return [
            dict(row)
            for row in rows
            if not self.is_expired(row["deadline"], now)
        ]

    def complete_reminder(self, reminder_id, account_id):

        if not self.lock.acquire(blocking=False):
            return False

        try:

            with self.db.connection() as conn:

                result = conn.execute(
                    '''
                    UPDATE reminders
                    SET status = 'completed'
                    WHERE id = ?
                    AND status = 'pending'
                    AND email_id IN (
                        SELECT emails.id
                        FROM emails
                        JOIN accounts
                            ON accounts.id = emails.account_id
                        WHERE emails.account_id = ?
                        AND accounts.is_active = 1
                        AND emails.is_trashed = 0
                    )
                    ''',
                    (reminder_id, account_id)
                )

                return result.rowcount == 1

        finally:

            self.lock.release()

    def run_cycle(self, deliver=None, urgent_only=False):

        if not self.lock.acquire(blocking=False):
            return {"status": "busy"}

        try:

            reminders = self.get_due_reminders()
            if urgent_only:
                reminders = [r for r in reminders if r['priority'] == 'urgent']

            delivered = 0
            failed = 0

            if deliver is not None:

                reminders.sort(
                    key=lambda reminder: (
                        0 if reminder["priority"] == "urgent"
                        else 1 if reminder["deadline"]
                        else 2,
                        reminder["next_reminder_at"]
                    )
                )

                ready = self.last_notification is None or time.monotonic() - self.last_notification >= self.notification_gap
                for reminder in reminders[:1] if ready else []:

                    try:

                        if deliver(reminder):

                            self.last_notification = time.monotonic()
                            self.mark_delivered(reminder)
                            delivered += 1

                        else:
                            failed += 1

                    except Exception as error:

                        failed += 1
                        print("Reminder delivery error:", error)

            return {
                "status": "success" if not failed else "partial",
                "due": len(reminders),
                "delivered": delivered,
                "failed": failed
            }

        finally:

            self.lock.release()

# AI_ASSISTANT_STABILITY_FIX_V1
