
from winotify import Notification, audio


import os
import threading
import time
from app_paths import DATA_DIR

NOTIFICATION_GAP_SECONDS = 180
_delivery_lock = threading.RLock()
_last_notification = None
_delivery_state_loaded = False


def _load_delivery_time():
    global _last_notification, _delivery_state_loaded
    if _delivery_state_loaded:
        return
    _delivery_state_loaded = True
    try:
        saved = float((DATA_DIR / ".notification_last_sent").read_text(encoding="utf-8"))
        age = max(0.0, time.time() - saved)
        if age < NOTIFICATION_GAP_SECONDS:
            _last_notification = time.monotonic() - age
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        print("Notification timing state warning:", error)
        _last_notification = time.monotonic()


def _save_delivery_time():
    try:
        path = DATA_DIR / ".notification_last_sent"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(str(time.time()), encoding="utf-8")
        os.replace(temporary, path)
    except OSError as error:
        print("Notification timing state warning:", error)


def notification_slot_ready():
    with _delivery_lock:
        _load_delivery_time()
        return (
            _last_notification is None
            or time.monotonic() - _last_notification >= NOTIFICATION_GAP_SECONDS
        )



# ==================================================
# 1. NOTIFICATION CONFIGURATION
# ==================================================

APP_NAME = "AI Email Assistant"


# ==================================================
# 2. NOTIFICATION MANAGER
# ==================================================

class NotificationManager:

    def __init__(self):

        self.app_name = APP_NAME


    # ==============================================
    # 3. SEND WINDOWS NOTIFICATION
    # ==============================================

    def send_notification(
        self,
        title,
        message,
        urgent=False
    ):

        global _last_notification
        with _delivery_lock:
            if not notification_slot_ready():
                return False

            try:

                notification = Notification(
                    app_id=self.app_name,
                    title=str(title)[:100],
                    msg=str(message)[:250],
                    duration="long" if urgent else "short"
                )

                if urgent:

                    notification.set_audio(
                        audio.Reminder,
                        loop=False
                    )

                else:

                    notification.set_audio(
                        audio.Default,
                        loop=False
                    )

                notification.show()
                _last_notification = time.monotonic()
                _save_delivery_time()

                print(
                    "Notification requested:",
                    title
                )

                return True

            except Exception as error:

                print(
                    "Notification error:",
                    error
                )

                return False


    # ==============================================
    # 4. IMPORTANT EMAIL NOTIFICATION
    # ==============================================

    def notify_important(self, subject):

        return self.send_notification(
            title="Important Email Received",
            message=(
                f"{subject}\n"
                "Please review your email."
            )
        )


    # ==============================================
    # 5. URGENT EMAIL NOTIFICATION
    # ==============================================

    def notify_urgent(self, subject):

        return self.send_notification(
            title="Urgent Email Detected",
            message=(
                f"{subject}\n"
                "Immediate attention required."
            ),
            urgent=True
        )


    # ==============================================
    # 6. AI DRAFT NOTIFICATION
    # ==============================================

    def notify_draft(self, subject):

        return self.send_notification(
            title="AI Reply Draft Ready",
            message=(
                f"{subject}\n"
                "Review your reply in Gmail Drafts."
            )
        )


    # ==============================================
    # 7. TEST NOTIFICATION
    # ==============================================

    def test_notification(self):

        return self.send_notification(
            title="AI Email Assistant",
            message=(
                "Windows notification system "
                "is working successfully!"
            )
        )


# ==================================================
# 8. INDEPENDENT NOTIFICATION TEST
# ==================================================

if __name__ == "__main__":

    print("=" * 50)

    print("WINDOWS NOTIFICATION TEST")

    print("=" * 50)

    manager = NotificationManager()

    success = manager.test_notification()

    if success:

        print("Notification request completed.")

    else:

        print("Notification test failed.")

# AI_ASSISTANT_STABILITY_FIX_V1
