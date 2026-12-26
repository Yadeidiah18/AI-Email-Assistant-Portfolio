
import json
import threading
import queue
import webbrowser
from tkinter import messagebox
from urllib.parse import quote
from account_manager import (
    AccountManager,
    AccountSignInCancelled
)
from app_paths import get_account_paths
from app_paths import ANALYSIS_CACHE_FILE
from background_agent import run_background_cycle
from sqlite_storage import SQLiteStorage
from reminder_scheduler import ReminderScheduler
from notification_manager import NotificationManager
from single_instance import SingleInstance
from background_agent import run_background_cycle
from pathlib import Path
from datetime import datetime
from system_tray import SystemTrayManager

import customtkinter as ctk

from unwanted_email_manager import UnwantedEmailManager

from gmail_live import (
    get_live_dashboard_data,
    get_email_previews,
    get_draft_previews
)


from notification_manager import notification_slot_ready
from notification_service import deliver_pending_notification



# ==================================================
# 1. CONFIGURATION
# ==================================================

BASE_DIR = Path(__file__).resolve().parent

CACHE_FILE = ANALYSIS_CACHE_FILE
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


# ==================================================
# 2. DESKTOP ASSISTANT
# ==================================================

class EmailAssistant(ctk.CTk):

    def __init__(self):

        super().__init__()

        self.title("AI Email Assistant")
        self.configure(fg_color="#101827")

        self.account_manager = AccountManager()

        accounts = self.account_manager.get_active_accounts()

        if not accounts:
            raise RuntimeError("No active Gmail account.")

        self.accounts = {
            account["email_address"]: account["id"]
            for account in accounts
        }

        self.selected_email = accounts[0]["email_address"]

        migrated = all(
            get_account_paths(account["id"])["token_file"].is_file()
            for account in accounts
        )

        if not migrated:

            raise RuntimeError(
                "Account authentication requires recovery."
            )

        self.selected_account_id = accounts[0]["id"]
        self.account_paths_ready = True
        self.account_cancel_event = threading.Event()
        self.account_management_running = False
        self.pending_account_operation = None
        self.exit_requested = False

        self.cache = {}
        self.records = []
        self.count_labels = {}

        self.live_data = None
        self.trashed_ids = set()

        self.is_refreshing = False
        self.is_loading_preview = False

        self.result_queue = queue.Queue()

        self.create_interface()
        self.position_window()
        self.refresh_dashboard()

        self.after(
            150,
            self.process_background_results
        )


    # ==============================================
    # 3. WINDOW POSITION
    # ==============================================

    def account_operation_busy(self):

        return (
            self.account_management_running
            or self.is_refreshing
            or self.is_loading_preview
            or getattr(self, "analysis_running", False)
            or getattr(self, "closing", False)
            or self.grab_current() is not None
        )


    def switch_account(self, email_address):

        if (
            self.account_operation_busy()
            or self.pending_account_operation is not None
            or not self.account_paths_ready
            or email_address not in self.accounts
        ):
            self.account_dropdown.set(self.selected_email)
            return

        # Close old account preview and detail windows.

        for widget in self.winfo_children():

            if isinstance(widget, ctk.CTkToplevel):
                widget.destroy()

        self.selected_email = email_address
        self.selected_account_id = self.accounts[email_address]

        self.cache = {}
        self.records = []
        self.live_data = None
        self.trashed_ids = set()

        for label in self.count_labels.values():
            label.configure(text="--")

        self.updated_label.configure(text="")

        self.refresh_dashboard()


    def reload_accounts(self, preferred_email=None):

        accounts = self.account_manager.get_active_accounts()

        self.accounts = {
            account["email_address"]: account["id"]
            for account in accounts
        }

        self.account_dropdown.configure(
            values=list(self.accounts)
        )

        email = (
            preferred_email
            if preferred_email in self.accounts
            else next(iter(self.accounts))
        )

        self.account_dropdown.set(email)
        self.switch_account(email)


    def add_gmail_account(self):
        if self.account_management_running or getattr(self, "closing", False):
            return
        if self.account_operation_busy():
            self.defer_account_operation("add")
            return
        self.start_account_operation("add")

    def defer_account_operation(self, operation):
        if self.pending_account_operation is not None:
            self.status_label.configure(text="An account action is already waiting.", text_color="#fbbf24")
            return
        self.pending_account_operation = (operation, self.selected_account_id)
        if getattr(self, "analysis_running", False) and not self.analysis_paused:
            self.toggle_analysis()
        self.status_label.configure(
            text="Account action queued; waiting for current work to finish safely.",
            text_color="#fbbf24"
        )

    def try_pending_account_operation(self):
        if self.pending_account_operation is None or self.account_operation_busy():
            return
        operation, account_id = self.pending_account_operation
        self.pending_account_operation = None
        if operation == "remove":
            if account_id != self.selected_account_id:
                self.status_label.configure(text="Account changed. Please select Remove Account again.")
                return
            self.remove_gmail_account()
        else:
            self.add_gmail_account()


    def remove_gmail_account(self):

        if self.account_management_running or getattr(self, 'closing', False):
            return
        if self.account_operation_busy():
            self.defer_account_operation('remove')
            return

        if len(self.accounts) <= 1:

            messagebox.showwarning(
                "Remove Account",
                "At least one Gmail account must remain.",
                parent=self
            )

            return

        confirmed = messagebox.askyesno(
            "Remove Account",
            f"Disconnect {self.selected_email}?\\n\\n"
            "Existing email history will be preserved.",
            parent=self
        )

        if confirmed and not self.account_operation_busy():

            self.start_account_operation("remove")


    def start_account_operation(self, operation):

        self.account_management_running = True
        self.account_cancel_event.clear()

        for widget in [
            self.account_dropdown,
            self.add_account_button,
            self.remove_account_button,
            self.refresh_button
        ]:

            widget.configure(state="disabled")

        for widget in self.winfo_children():

            if isinstance(widget, ctk.CTkToplevel):
                widget.destroy()

        if operation == "add":

            self.add_account_button.configure(
                text="Cancel Sign-in",
                command=self.cancel_account_signin,
                state="normal"
            )

        self.status_label.configure(
            text="Processing Gmail account...",
            text_color="#60a5fa"
        )

        threading.Thread(
            target=self.account_worker,
            args=(operation, self.selected_account_id),
            daemon=False
        ).start()


    def cancel_account_signin(self):

        self.account_cancel_event.set()

        self.add_account_button.configure(
            text="Cancelling...",
            state="disabled"
        )

        self.status_label.configure(
            text="Cancelling Google sign-in...",
            text_color="#fbbf24"
        )


    def account_worker(self, operation, account_id):

        try:

            if operation == "add":

                result = self.account_manager.add_account(
                    self.account_cancel_event
                )
                email = result["email_address"]

            else:

                self.account_manager.remove_account(account_id)
                email = None

            self.result_queue.put(
                ("account_success", email)
            )

        except AccountSignInCancelled:

            self.result_queue.put(
                ("account_cancelled", None)
            )

        except Exception as error:

            self.result_queue.put(
                ("account_error", str(error))
            )


    def finish_account_operation(self, success, data):

        self.account_management_running = False

        self.add_account_button.configure(
            text="Add Account",
            command=self.add_gmail_account
        )

        for widget in [
            self.account_dropdown,
            self.add_account_button,
            self.remove_account_button,
            self.refresh_button
        ]:

            widget.configure(state="normal")

        if self.exit_requested:
            self.exit_requested = False
            self.exit_from_tray()
            return

        self.reload_accounts(
            data if success else self.selected_email
        )

        if not success and data is not None:

            messagebox.showerror(
                "Gmail Account",
                data,
                parent=self
            )


    def position_window(self):

        self.update_idletasks()

        screen_width = self.winfo_screenwidth()
        screen_height = self.winfo_screenheight()

        width = min(400, screen_width - 40)
        height = min(720, screen_height - 100)

        x = max(0, screen_width - width - 25)
        y = max(0, screen_height - height - 70)

        self.geometry(
            f"{width}x{height}+{x}+{y}"
        )

        self.minsize(
            min(340, width),
            min(500, height)
        )


    # ==============================================
    # 4. LOAD CACHE
    # ==============================================

    
    def load_email_cache(self, account_id):

        legacy_data = None

        cache_file = get_account_paths(
            account_id
        )["analysis_cache_file"]

        if cache_file.exists():

            with open(
                cache_file,
                "r",
                encoding="utf-8"
            ) as file:

                legacy_data = json.load(file)

            if not isinstance(legacy_data, dict):

                raise ValueError(
                    "Invalid JSON cache format."
                )

        try:

            storage = SQLiteStorage()

            data = storage.load_dashboard_cache(
                account_id
            )

            if legacy_data is not None and data != legacy_data:

                raise RuntimeError(
                    "SQLite synchronization is pending."
                )

            print(
                "Dashboard storage: SQLite | Records:",
                len(data)
            )

        except Exception as error:

            print("SQLite dashboard warning:", error)

            if legacy_data is None:
                raise

            data = legacy_data

            print(
                "Dashboard storage: JSON fallback | Records:",
                len(data)
            )

        records = []

        for message_id, record in data.items():

            if not isinstance(record, dict):
                continue

            if not isinstance(
                record.get("analysis"),
                dict
            ):
                continue

            records.append({
                **record,
                "message_id": message_id
            })

        return data, records

    # ==============================================
    # 5. CATEGORY FILTERS
    # ==============================================

    def is_important(self, record):

        analysis = record["analysis"]

        return (
            analysis.get("is_important") is True
            or analysis.get("important") is True
            or str(
                analysis.get("priority", "")
            ).lower() == "high"
        )


    def is_urgent(self, record):

        analysis = record["analysis"]

        return (
            analysis.get("is_urgent") is True
            or analysis.get("urgent") is True
        )


    def is_unwanted(self, record):

        analysis = record["analysis"]

        category = str(
            analysis.get("category", "")
        ).lower()

        return (
            analysis.get("is_promotional") is True
            or analysis.get("promotional") is True
            or category in [
                "spam",
                "promotions",
                "promotional",
                "marketing"
            ]
        )


    def get_category_records(self, category):

        active_records = [
            record
            for record in self.records
            if record["message_id"]
            not in self.trashed_ids
        ]

        if category == "analyzed":

            return self.records

        if category == "drafted":

            return [
                record
                for record in active_records
                if record.get("gmail_draft_id")
            ]

        if category == "important":

            return [
                record
                for record in active_records
                if self.is_important(record)
            ]

        if category == "urgent":

            return [
                record
                for record in active_records
                if self.is_urgent(record)
            ]

        if category == "unwanted":

            return [
                record
                for record in active_records
                if self.is_unwanted(record)
            ]

        return []


    # ==============================================
    # 6. CREATE MAIN INTERFACE
    # ==============================================

    def create_interface(self):

        container = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent"
        )

        container.pack(
            fill="both",
            expand=True,
            padx=5,
            pady=5
        )

        header = ctk.CTkFrame(
            container,
            fg_color="transparent"
        )

        header.pack(
            fill="x",
            padx=15,
            pady=(15, 10)
        )

        ctk.CTkLabel(
            header,
            text="AI Email Assistant",
            font=("Segoe UI", 25, "bold")
        ).pack(anchor="w")

        ctk.CTkLabel(
            header,
            text="Your personal email manager",
            text_color="#94a3b8",
            font=("Segoe UI", 13)
        ).pack(anchor="w")

        self.mode_label = ctk.CTkLabel(
            header,
            text="Connecting to Gmail...",
            text_color="#fbbf24",
            font=("Segoe UI", 12)
        )

        self.mode_label.pack(
            anchor="w",
            pady=(8, 0)
        )

        self.account_dropdown = ctk.CTkOptionMenu(
            header,
            values=list(self.accounts),
            command=self.switch_account
        )

        self.account_dropdown.set(self.selected_email)

        self.account_dropdown.pack(
            fill="x",
            pady=(10, 5)
        )

        if not self.account_paths_ready:
            self.account_dropdown.configure(state="disabled")

        account_controls = ctk.CTkFrame(
            header,
            fg_color="transparent"
        )

        account_controls.pack(fill="x")

        self.add_account_button = ctk.CTkButton(
            account_controls,
            text="Add Account",
            width=120,
            command=self.add_gmail_account
        )

        self.add_account_button.pack(
            side="left",
            expand=True,
            padx=3,
            pady=3
        )

        self.remove_account_button = ctk.CTkButton(
            account_controls,
            text="Remove Account",
            width=120,
            command=self.remove_gmail_account
        )

        self.remove_account_button.pack(
            side="left",
            expand=True,
            padx=3,
            pady=3
        )

        dashboard = ctk.CTkFrame(
            container,
            fg_color="transparent"
        )

        dashboard.pack(
            fill="x",
            padx=10,
            pady=10
        )

        dashboard.grid_columnconfigure(
            0,
            weight=1
        )

        dashboard.grid_columnconfigure(
            1,
            weight=1
        )

        categories = [
            ("New emails", "new", "#60a5fa"),
            ("Drafted emails", "drafted", "#4ade80"),
            ("Important emails", "important", "#fbbf24"),
            ("Analyzed emails", "analyzed", "#38bdf8"),
            ("Urgent emails", "urgent", "#f87171"),
            ("Unwanted emails", "unwanted", "#c084fc")
        ]

        for index, item in enumerate(categories):

            title, key, color = item

            self.create_dashboard_card(
                dashboard,
                title,
                key,
                color,
                index // 2,
                index % 2
            )

        self.refresh_button = ctk.CTkButton(
            container,
            text="Refresh Dashboard",
            height=40,
            font=("Segoe UI", 14, "bold"),
            command=self.refresh_dashboard
        )

        self.refresh_button.pack(
            fill="x",
            padx=15,
            pady=(8, 5)
        )

        ctk.CTkButton(
            container,
            text="Open Gmail Drafts",
            height=36,
            fg_color="#1e293b",
            hover_color="#334155",
            command=self.open_gmail_drafts
        ).pack(
            fill="x",
            padx=15,
            pady=5
        )

        ctk.CTkButton(
            container,
            text="Reminders",
            height=36,
            fg_color="#1e293b",
            hover_color="#334155",
            command=self.show_reminders
        ).pack(
            fill="x",
            padx=15,
            pady=5
        )

        self.status_label = ctk.CTkLabel(
            container,
            text="Loading email information...",
            text_color="#94a3b8",
            font=("Segoe UI", 12),
            wraplength=300
        )

        self.status_label.pack(
            padx=10,
            pady=(10, 5)
        )

        self.updated_label = ctk.CTkLabel(
            container,
            text="",
            text_color="#94a3b8",
            font=("Segoe UI", 11),
            wraplength=300
        )

        self.updated_label.pack(
            pady=(0, 10)
        )


    # ==============================================
    # 7. DASHBOARD CARD
    # ==============================================

    def create_dashboard_card(
        self,
        parent,
        title,
        key,
        color,
        row,
        column
    ):

        card = ctk.CTkFrame(
            parent,
            fg_color="#1e293b",
            corner_radius=12
        )

        card.grid(
            row=row,
            column=column,
            padx=5,
            pady=5,
            sticky="nsew"
        )

        count_label = ctk.CTkLabel(
            card,
            text="--",
            font=("Segoe UI", 28, "bold"),
            text_color=color
        )

        count_label.pack(
            pady=(10, 0)
        )

        self.count_labels[key] = count_label

        ctk.CTkLabel(
            card,
            text=title,
            font=("Segoe UI", 12)
        ).pack()

        ctk.CTkButton(
            card,
            text="View",
            width=85,
            height=25,
            fg_color="#334155",
            hover_color="#475569",
            command=lambda: self.show_emails(
                key,
                title
            )
        ).pack(
            pady=(6, 10)
        )


    # ==============================================
    # 8. REFRESH LOCAL AND LIVE DATA
    # ==============================================

    def refresh_dashboard(self):

        if self.account_management_running:
            return

        if (
            self.is_refreshing
            or self.is_loading_preview
        ):
            return

        self.is_refreshing = True
        self.live_data = None

        self.count_labels["new"].configure(
            text="--"
        )

        self.count_labels["drafted"].configure(
            text="--"
        )

        self.refresh_button.configure(
            text="Synchronizing...",
            state="disabled"
        )

        self.mode_label.configure(
            text="Connecting to Gmail...",
            text_color="#fbbf24"
        )

        self.status_label.configure(
            text="Fetching live email information...",
            text_color="#94a3b8"
        )

        self.updated_label.configure(
            text=""
        )

        threading.Thread(
            target=self.fetch_live_data_worker,
            args=(self.selected_account_id,),
            daemon=True
        ).start()


    # ==============================================
    # 9. BACKGROUND GMAIL FETCHING
    # ==============================================

    def fetch_live_data_worker(self, account_id):
        try:
            cache, records = self.load_email_cache(account_id)
            self.result_queue.put(("cache_loaded", (account_id, cache, records)))
            data = get_live_dashboard_data(cache, account_id)
            self.result_queue.put(("live_success", data))
        except Exception as error:
            self.result_queue.put(("live_error", str(error)))


    # ==============================================
    # 10. HANDLE BACKGROUND RESULTS
    # ==============================================

    def process_background_results(self):
        if getattr(self, "closing", False):
            return
        try:
            while True:
                try:
                    result_type, data = self.result_queue.get_nowait()
                except queue.Empty:
                    break
                try:
                    if result_type == "cache_loaded":
                        account_id, cache, records = data
                        if account_id == self.selected_account_id:
                            self.cache, self.records = cache, records
                            for category in ("important", "analyzed", "urgent", "unwanted"):
                                self.count_labels[category].configure(
                                    text=str(len(self.get_category_records(category)))
                                )
                    elif result_type == "live_success":
                        self.apply_live_data(data)
                    elif result_type == "live_error":
                        self.handle_live_error(data)
                    elif result_type == "preview_success":
                        self.finish_preview(data)
                    elif result_type == "preview_error":
                        self.handle_preview_error(data)
                    elif result_type == "account_success":
                        self.finish_account_operation(True, data)
                    elif result_type == "account_cancelled":
                        self.finish_account_operation(False, None)
                    elif result_type == "account_error":
                        self.finish_account_operation(False, data)
                except Exception as error:
                    print("Dashboard result error:", error)
                    if result_type in ("live_success", "live_error"):
                        self.is_refreshing = False
                        self.refresh_button.configure(text="Refresh Dashboard", state="normal")
                    elif result_type.startswith("preview_"):
                        self.is_loading_preview = False
                        self.refresh_button.configure(state="normal")
                    elif result_type.startswith("account_"):
                        self.account_management_running = False
                        self.add_account_button.configure(text="Add Account", command=self.add_gmail_account)
                        for widget in (self.account_dropdown, self.add_account_button,
                                       self.remove_account_button, self.refresh_button):
                            widget.configure(state="normal")
                    self.status_label.configure(text="Dashboard operation failed. Please retry.", text_color="#f87171")
            if not getattr(self, "closing", False):
                self.try_pending_account_operation()
        finally:
            if not getattr(self, "closing", False):
                self.after(150, self.process_background_results)


    # ==============================================
    # 11. UPDATE LIVE COUNTS
    # ==============================================

    def apply_live_data(self, data):

        self.live_data = data

        self.trashed_ids = set(
            data.get("trash_ids", [])
        )

        for category in [
            "important",
            "urgent",
            "unwanted",
            "analyzed"
        ]:

            count = len(
                self.get_category_records(category)
            )

            self.count_labels[category].configure(
                text=str(count)
            )

        self.count_labels["new"].configure(
            text=f"{data['new_count']:,}"
        )

        self.count_labels["drafted"].configure(
            text=str(data["draft_count"])
        )

        self.mode_label.configure(
            text="Gmail connected",
            text_color="#4ade80"
        )

        self.status_label.configure(
            text=(
                f"Unread inbox: "
                f"{data['total_unread']:,}"
                f" | Gmail synchronized"
            ),
            text_color="#4ade80"
        )

        current_time = datetime.now().strftime(
            "%I:%M:%S %p"
        )

        self.updated_label.configure(
            text=f"Last synchronized: {current_time}"
        )

        self.is_refreshing = False

        self.refresh_button.configure(
            text="Refresh Dashboard",
            state="normal"
        )


    # ==============================================
    # 12. HANDLE GMAIL ERRORS
    # ==============================================

    def handle_live_error(self, error):

        self.live_data = None

        self.count_labels["new"].configure(
            text="--"
        )

        self.count_labels["drafted"].configure(
            text="--"
        )

        self.mode_label.configure(
            text="Gmail unavailable - cache mode",
            text_color="#fbbf24"
        )

        self.status_label.configure(
            text="Live Gmail fetch failed. Cached data is safe.",
            text_color="#f87171"
        )

        print("Gmail synchronization error:", error)

        self.is_refreshing = False

        self.refresh_button.configure(
            text="Refresh Dashboard",
            state="normal"
        )


    # ==============================================
    # 13. SHOW EMAIL CATEGORY
    # ==============================================

    def show_emails(self, category, title):

        if self.account_management_running:
            return

        if category == "unwanted":

            if (
                self.live_data is None
                or self.is_refreshing
                or self.is_loading_preview
            ):

                self.status_label.configure(
                    text=(
                        "Complete Gmail synchronization "
                        "before managing unwanted emails."
                    ),
                    text_color="#fbbf24"
                )

                return

            UnwantedEmailManager(
                self,
                self.get_category_records("unwanted")
            )

            return

        window = ctk.CTkToplevel(self)

        window.title(title)
        window.geometry("620x500")
        window.transient(self)
        window.lift()

        ctk.CTkLabel(
            window,
            text=title,
            font=("Segoe UI", 23, "bold")
        ).pack(
            padx=20,
            pady=15,
            anchor="w"
        )

        if category in ["new", "drafted"]:

            self.load_live_preview(
                window,
                category
            )

            return

        records = self.get_category_records(
            category
        )

        ctk.CTkLabel(
            window,
            text=f"Total cached emails: {len(records)}",
            text_color="#94a3b8"
        ).pack(
            padx=20,
            anchor="w"
        )

        scroll_frame = ctk.CTkScrollableFrame(
            window
        )

        scroll_frame.pack(
            fill="both",
            expand=True,
            padx=15,
            pady=15
        )

        if not records:

            ctk.CTkLabel(
                scroll_frame,
                text="No emails found."
            ).pack(pady=20)

            return

        for record in records:

            self.create_email_item(
                scroll_frame,
                record
            )


    # ==============================================
    # 14. LOAD LIVE EMAIL PREVIEWS
    # ==============================================

    def load_live_preview(self, window, category):

        if self.live_data is None:

            ctk.CTkLabel(
                window,
                text="Live Gmail data is not available yet.",
                wraplength=500
            ).pack(pady=20)

            return

        if (
            self.is_refreshing
            or self.is_loading_preview
        ):

            ctk.CTkLabel(
                window,
                text=(
                    "Another Gmail operation is running. "
                    "Try again shortly."
                ),
                wraplength=500
            ).pack(pady=20)

            return

        ids = (
            self.live_data["new_ids"]
            if category == "new"
            else self.live_data["draft_ids"]
        )

        status = ctk.CTkLabel(
            window,
            text=(
                f"Total: {len(ids):,} | "
                "Loading up to 20 previews..."
            ),
            text_color="#94a3b8"
        )

        status.pack(
            padx=20,
            anchor="w"
        )

        scroll_frame = ctk.CTkScrollableFrame(
            window
        )

        scroll_frame.pack(
            fill="both",
            expand=True,
            padx=15,
            pady=15
        )

        self.is_loading_preview = True

        self.refresh_button.configure(
            state="disabled"
        )

        threading.Thread(
            target=self.preview_worker,
            args=(
                window,
                status,
                scroll_frame,
                category,
                list(ids)
            ),
            daemon=True
        ).start()


    # ==============================================
    # 15. BACKGROUND PREVIEW WORKER
    # ==============================================

    def preview_worker(
        self,
        window,
        status,
        scroll_frame,
        category,
        ids
    ):

        try:

            if category == "new":

                emails = get_email_previews(
                    ids,
                    limit=20,
                    account_id=self.selected_account_id
                )

            else:

                emails = get_draft_previews(
                    ids,
                    limit=20,
                    account_id=self.selected_account_id
                )

            self.result_queue.put((
                "preview_success",
                (
                    window,
                    status,
                    scroll_frame,
                    category,
                    emails,
                    len(ids)
                )
            ))

        except Exception as error:

            self.result_queue.put((
                "preview_error",
                (
                    window,
                    status,
                    str(error)
                )
            ))


    # ==============================================
    # 16. DISPLAY LIVE PREVIEW RESULTS
    # ==============================================

    def finish_preview(self, data):

        (
            window,
            status,
            scroll_frame,
            category,
            emails,
            total
        ) = data

        self.is_loading_preview = False

        self.refresh_button.configure(
            state="normal"
        )

        if not window.winfo_exists():

            return

        status.configure(
            text=f"Showing {len(emails)} of {total:,}"
        )

        if not emails:

            ctk.CTkLabel(
                scroll_frame,
                text="No emails found."
            ).pack(pady=20)

            return

        for email in emails:

            frame = ctk.CTkFrame(
                scroll_frame,
                fg_color="#1e293b",
                corner_radius=10
            )

            frame.pack(
                fill="x",
                padx=5,
                pady=5
            )

            ctk.CTkLabel(
                frame,
                text=email.get("subject", "No subject"),
                font=("Segoe UI", 15, "bold"),
                wraplength=500,
                justify="left"
            ).pack(
                anchor="w",
                padx=12,
                pady=(10, 5)
            )

            address = (
                email.get("sender", "")
                if category == "new"
                else email.get("recipient", "")
            )

            prefix = (
                "From"
                if category == "new"
                else "To"
            )

            ctk.CTkLabel(
                frame,
                text=f"{prefix}: {address}",
                text_color="#94a3b8",
                wraplength=500,
                justify="left"
            ).pack(
                anchor="w",
                padx=12
            )

            if email.get("error"):

                label = "Unable to load email preview"
                color = "#f87171"

            elif category == "new":

                label = "Awaiting AI analysis"
                color = "#fbbf24"

            else:

                label = "Gmail draft - ready for review"
                color = "#4ade80"

            ctk.CTkLabel(
                frame,
                text=label,
                text_color=color
            ).pack(
                anchor="w",
                padx=12,
                pady=(5, 10)
            )

            if (
                category == "new"
                and not email.get("error")
            ):

                ctk.CTkButton(
                    frame,
                    text="Open in Gmail",
                    command=lambda mid=email["message_id"]:
                        self.open_gmail_message(mid)
                ).pack(
                    anchor="w",
                    padx=12,
                    pady=(0, 10)
                )

        if category == "drafted":

            ctk.CTkButton(
                window,
                text="Open Gmail Drafts",
                command=self.open_gmail_drafts
            ).pack(pady=(0, 10))


    # ==============================================
    # 17. HANDLE PREVIEW ERRORS
    # ==============================================

    def handle_preview_error(self, data):

        window, status, error = data

        self.is_loading_preview = False

        self.refresh_button.configure(
            state="normal"
        )

        if window.winfo_exists():

            status.configure(
                text="Unable to load Gmail previews.",
                text_color="#f87171"
            )

        print("Preview error:", error)


    # ==============================================
    # 18. DISPLAY CACHED EMAIL
    # ==============================================

    def create_email_item(self, parent, record):

        analysis = record["analysis"]

        frame = ctk.CTkFrame(
            parent,
            fg_color="#1e293b",
            corner_radius=10
        )

        frame.pack(
            fill="x",
            padx=5,
            pady=5
        )

        ctk.CTkLabel(
            frame,
            text=str(
                record.get("subject", "No subject")
            ),
            font=("Segoe UI", 15, "bold"),
            wraplength=500,
            justify="left"
        ).pack(
            anchor="w",
            padx=12,
            pady=(12, 5)
        )

        ctk.CTkLabel(
            frame,
            text=f"From: {record.get('sender', '')}",
            text_color="#94a3b8",
            wraplength=500,
            justify="left"
        ).pack(
            anchor="w",
            padx=12
        )

        category = analysis.get(
            "category",
            "Unknown"
        )

        priority = analysis.get(
            "priority",
            "Unknown"
        )

        ctk.CTkLabel(
            frame,
            text=f"{category} | Priority: {priority}",
            text_color="#60a5fa"
        ).pack(
            anchor="w",
            padx=12,
            pady=5
        )

        ctk.CTkLabel(
            frame,
            text=str(
                analysis.get("summary", "")
            ),
            wraplength=500,
            justify="left"
        ).pack(
            anchor="w",
            padx=12,
            pady=5
        )

        ctk.CTkButton(
            frame,
            text="View Email Details",
            height=30,
            command=lambda: self.show_email_details(
                record
            )
        ).pack(
            anchor="w",
            padx=12,
            pady=(5, 12)
        )


    # ==============================================
    # 19. DISPLAY FULL ANALYSIS
    # ==============================================

    def show_email_details(self, record):

        analysis = record["analysis"]

        window = ctk.CTkToplevel(self)

        window.title("Email Details")
        window.geometry("650x550")
        window.transient(self)
        window.lift()

        textbox = ctk.CTkTextbox(
            window,
            font=("Segoe UI", 14),
            wrap="word"
        )

        textbox.pack(
            fill="both",
            expand=True,
            padx=15,
            pady=15
        )

        details = (
            f"SUBJECT:\n"
            f"{record.get('subject', '')}\n\n"

            f"SENDER:\n"
            f"{record.get('sender', '')}\n\n"

            f"CATEGORY:\n"
            f"{analysis.get('category', '')}\n\n"

            f"PRIORITY:\n"
            f"{analysis.get('priority', '')}\n\n"

            f"SUMMARY:\n"
            f"{analysis.get('summary', '')}\n\n"

            f"ACTION REQUIRED:\n"
            f"{analysis.get('action_required', '')}\n\n"

            f"AI SUGGESTED REPLY:\n"
            f"{analysis.get('suggested_reply') or 'No reply available.'}"
        )

        textbox.insert(
            "1.0",
            details
        )

        textbox.configure(
            state="disabled"
        )

        ctk.CTkButton(
            window,
            text="Open Original Email",
            command=lambda: self.open_gmail_message(
                record["message_id"]
            )
        ).pack(pady=5)

        ctk.CTkButton(
            window,
            text="Close",
            command=window.destroy
        ).pack(pady=(5, 15))


    # ==============================================
    # 20. OPEN GMAIL
    # ==============================================

    def open_gmail_message(self, message_id):

        if self.account_management_running:
            return

        webbrowser.open(
            (
                "https://mail.google.com/mail/u/"
                + quote(self.selected_email, safe="")
                + "/#all/"
            )
            + message_id
        )


    def open_gmail_drafts(self):

        if self.account_management_running:
            return

        webbrowser.open(
            (
                "https://mail.google.com/mail/u/"
                + quote(self.selected_email, safe="")
                + "/#drafts"
            )
        )



class AutomaticEmailAssistant(EmailAssistant):

    def __init__(self):

        self.analysis_running = False
        self.analysis_stop_event = threading.Event()
        self.analysis_paused = False
        self.closing = False

        self.analysis_interval = 300000

        self.analysis_timer = None

        self.reminder_timer = None
        self.reminder_worker = None
        self.reminder_interval = 60000

        self.analysis_results = queue.Queue()

        super().__init__()

        self.create_analysis_controls()

        self.after(
            200,
            self.check_analysis_results
        )

        # Start the first automatic analysis

        self.schedule_analysis(3000)

        self.reminder_scheduler = ReminderScheduler()
        self.reminder_notifications = NotificationManager()
        self.reminder_timer = self.after(
            5000,
            self.check_reminders
        )

        # System tray integration

        self.tray_actions = queue.Queue()

        self.system_tray = SystemTrayManager(
            on_action=self.tray_actions.put
        )

        self.system_tray.start()

        self.protocol(
            "WM_DELETE_WINDOW",
            self.hide_to_tray
        )

        self.after(
            200,
            self.process_tray_actions
        )


    # ==============================================
    # SYSTEM TRAY - HIDE ASSISTANT
    # ==============================================

    def show_reminders(self):

        if self.closing or self.account_management_running:
            return

        existing = getattr(self, "reminder_window", None)

        if existing is not None and existing.winfo_exists():
            existing.lift()
            return

        account_id = self.selected_account_id

        try:

            reminders = (
                self.reminder_scheduler.get_pending_reminders(
                    account_id
                )
            )

        except Exception as error:

            messagebox.showerror(
                "Reminders",
                str(error),
                parent=self
            )

            return

        window = ctk.CTkToplevel(self)
        self.reminder_window = window

        window.title("Pending Reminders")
        window.geometry("620x500")
        window.transient(self)
        window.lift()

        ctk.CTkLabel(
            window,
            text="Pending Reminders",
            font=("Segoe UI", 23, "bold")
        ).pack(pady=(15, 5))

        ctk.CTkLabel(
            window,
            text=self.selected_email,
            text_color="#94a3b8"
        ).pack(pady=5)

        scroll = ctk.CTkScrollableFrame(window)

        scroll.pack(
            fill="both",
            expand=True,
            padx=15,
            pady=10
        )

        if not reminders:

            ctk.CTkLabel(
                scroll,
                text="No pending reminders."
            ).pack(pady=20)

        for reminder in reminders:

            frame = ctk.CTkFrame(
                scroll,
                fg_color="#1e293b"
            )

            frame.pack(
                fill="x",
                padx=5,
                pady=5
            )

            ctk.CTkLabel(
                frame,
                text=reminder["title"],
                font=("Segoe UI", 15, "bold"),
                wraplength=500,
                justify="left"
            ).pack(
                anchor="w",
                padx=12,
                pady=10
            )

            deadline = reminder.get("deadline")

            if deadline:

                if "T" in deadline:

                    deadline = datetime.fromisoformat(
                        deadline
                    ).astimezone().strftime(
                        "%d %b %Y, %I:%M %p %Z"
                    )

                ctk.CTkLabel(
                    frame,
                    text=f"Deadline: {deadline}",
                    text_color="#fbbf24"
                ).pack(anchor="w", padx=12)

            interval = reminder["interval_minutes"]

            ctk.CTkLabel(
                frame,
                text=f"Base interval: {interval} minutes",
                text_color="#94a3b8"
            ).pack(anchor="w", padx=12, pady=5)

            ctk.CTkButton(
                frame,
                text="Open Original Email",
                command=lambda mid=reminder["message_id"]:
                    self.open_gmail_message(mid)
            ).pack(fill="x", padx=12, pady=4)

            ctk.CTkButton(
                frame,
                text="Mark as Completed",
                fg_color="#166534",
                hover_color="#15803d",
                command=lambda rid=reminder["id"]:
                    self.finish_reminder(
                        rid, account_id, window
                    )
            ).pack(fill="x", padx=12, pady=(4, 12))

        ctk.CTkButton(
            window,
            text="Close",
            command=window.destroy
        ).pack(pady=10)

    def finish_reminder(
        self, reminder_id, account_id, window
    ):

        if (
            self.closing
            or self.account_management_running
            or account_id != self.selected_account_id
        ):
            return

        confirmed = messagebox.askyesno(
            "Complete Reminder",
            "Mark this task as completed and stop reminders?",
            parent=window
        )

        if not confirmed:
            return

        try:

            success = (
                self.reminder_scheduler.complete_reminder(
                    reminder_id,
                    account_id
                )
            )

        except Exception as error:

            messagebox.showerror(
                "Reminder Error",
                str(error),
                parent=window
            )

            return

        if not success:

            messagebox.showwarning(
                "Reminder",
                "Reminder unavailable or scheduler busy. Try again.",
                parent=window
            )

            return

        window.destroy()
        self.show_reminders()

    def check_reminders(self):

        self.reminder_timer = None

        if self.closing:
            return

        if (
            not self.account_management_running
            and (
                self.reminder_worker is None
                or not self.reminder_worker.is_alive()
            )
        ):

            self.reminder_worker = threading.Thread(
                target=self.run_reminder_check,
                daemon=False
            )

            self.reminder_worker.start()

        self.reminder_timer = self.after(
            self.reminder_interval,
            self.check_reminders
        )

    def run_reminder_check(self):
        try:
            if self.closing or self.account_management_running or not notification_slot_ready():
                return
            db = self.reminder_scheduler.db
            # Priority: new urgent email, due urgent reminder, then other
            # queued emails/drafts, then other due reminders.
            if deliver_pending_notification(db, urgent_only=True):
                return
            if self.closing or self.account_management_running:
                return
            result = self.reminder_scheduler.run_cycle(
                deliver=self.deliver_reminder, urgent_only=True
            )
            if result.get("delivered") or not notification_slot_ready():
                return
            if self.closing or self.account_management_running:
                return
            if deliver_pending_notification(db):
                return
            if self.closing or self.account_management_running:
                return
            result = self.reminder_scheduler.run_cycle(deliver=self.deliver_reminder)
            if result.get("due"):
                print("Pending due reminders:", result["due"])
        except Exception as error:
            print("Notification scheduler error:", error)

    def deliver_reminder(self, reminder):

        if self.closing or self.account_management_running:
            return False

        priority = reminder["priority"]
        deadline = reminder.get("deadline")

        if priority == "urgent":
            title = "Urgent Email Reminder"

        elif deadline:
            title = "Deadline Reminder"

        else:
            title = "Important Email Reminder"

        message = (
            f"{reminder['email_address']}\\n"
            f"{reminder['title']}"
        )

        if deadline:

            if "T" in deadline:

                deadline = datetime.fromisoformat(
                    deadline
                ).astimezone().strftime(
                    "%d %b %Y, %I:%M %p %Z"
                )

            message += f"\\nDeadline: {deadline}"

        return self.reminder_notifications.send_notification(
            title=title,
            message=message,
            urgent=priority in ["urgent", "high"]
        )

    def cancel_reminder_timer(self):

        if self.reminder_timer is not None:

            self.after_cancel(self.reminder_timer)
            self.reminder_timer = None

    def hide_to_tray(self):

        if self.account_management_running:
            return

        if self.closing:
            return

        if self.grab_current() is not None:
            return

        if not self.system_tray.icon or not self.system_tray.icon.visible:

            print("System tray unavailable. Dashboard remains open.")

            return

        self.withdraw()

        print("Assistant minimized to system tray.")

        print(
            "Background monitoring continues "
            "when analysis is enabled."
        )


    # ==============================================
    # SYSTEM TRAY - OPEN ASSISTANT
    # ==============================================

    def show_from_tray(self):

        if self.closing:
            return

        self.deiconify()

        self.lift()

        self.focus_force()

        print("Assistant opened from system tray.")


    # ==============================================
    # SYSTEM TRAY - PROCESS MENU ACTIONS
    # ==============================================

    def process_tray_actions(self):

        if self.closing:
            return

        while True:

            try:

                action = self.tray_actions.get_nowait()

            except queue.Empty:

                break

            if action == "open":

                self.show_from_tray()

            elif action == "analyze":

                self.analyze_now()

            elif action == "pause_resume":

                self.toggle_analysis()

            elif action == "exit":

                if self.account_management_running:

                    self.show_from_tray()

                    self.exit_requested = True
                    self.account_cancel_event.set()
                    self.status_label.configure(text="Closing after account operation finishes safely.", text_color="#fbbf24")

                    continue

                if self.grab_current() is not None:

                    self.show_from_tray()

                    print(
                        "Close the active dialog "
                        "before exiting."
                    )

                    continue

                self.exit_from_tray()

                return

        self.after(
            200,
            self.process_tray_actions
        )


    # ==============================================
    # SYSTEM TRAY - SAFE EXIT
    # ==============================================

    def exit_from_tray(self):

        if self.account_management_running:
            return

        print("Exiting AI Email Assistant...")

        self.show_from_tray()

        try:

            self.system_tray.stop()

        except Exception as error:

            print("System tray stop error:", error)

        self.close_assistant()

    # ==============================================
    # 22. CREATE BACKGROUND ANALYSIS CONTROLS
    # ==============================================

    def create_analysis_controls(self):

        existing_widgets = self.pack_slaves()

        analysis_frame = ctk.CTkFrame(
            self,
            fg_color="#1e293b",
            corner_radius=12
        )

        pack_options = {
            "fill": "x",
            "padx": 12,
            "pady": (8, 4)
        }

        if existing_widgets:

            pack_options["before"] = (
                existing_widgets[0]
            )

        analysis_frame.pack(**pack_options)

        ctk.CTkLabel(
            analysis_frame,
            text="Automatic AI Monitoring",
            font=("Segoe UI", 15, "bold"),
            text_color="#4ade80"
        ).pack(
            pady=(10, 4)
        )

        self.analysis_status_label = ctk.CTkLabel(
            analysis_frame,
            text="Starting background monitoring...",
            font=("Segoe UI", 12),
            text_color="#94a3b8",
            wraplength=300
        )

        self.analysis_status_label.pack(
            padx=10,
            pady=4
        )

        self.next_analysis_label = ctk.CTkLabel(
            analysis_frame,
            text="First analysis starting shortly",
            font=("Segoe UI", 11),
            text_color="#94a3b8"
        )

        self.next_analysis_label.pack(
            pady=4
        )

        button_frame = ctk.CTkFrame(
            analysis_frame,
            fg_color="transparent"
        )

        button_frame.pack(
            fill="x",
            padx=10,
            pady=(5, 10)
        )

        button_frame.grid_columnconfigure(
            0,
            weight=1
        )

        button_frame.grid_columnconfigure(
            1,
            weight=1
        )

        self.analyze_button = ctk.CTkButton(
            button_frame,
            text="Analyze Now",
            fg_color="#2563eb",
            hover_color="#1d4ed8",
            command=self.analyze_now
        )

        self.analyze_button.grid(
            row=0,
            column=0,
            padx=4,
            sticky="ew"
        )

        self.pause_button = ctk.CTkButton(
            button_frame,
            text="Pause Analysis",
            fg_color="#334155",
            hover_color="#475569",
            command=self.toggle_analysis
        )

        self.pause_button.grid(
            row=0,
            column=1,
            padx=4,
            sticky="ew"
        )


    # ==============================================
    # 23. SCHEDULE AUTOMATIC ANALYSIS
    # ==============================================

    def schedule_analysis(self, delay=None):

        self.cancel_analysis_timer()

        if self.analysis_paused or self.closing:

            return

        if delay is None:

            delay = self.analysis_interval

        self.analysis_timer = self.after(
            delay,
            self.start_background_analysis
        )

        if delay == self.analysis_interval:

            self.next_analysis_label.configure(
                text="Next analysis: In 5 minutes"
            )

        else:

            self.next_analysis_label.configure(
                text="Waiting to start analysis..."
            )


    def cancel_analysis_timer(self):

        if self.analysis_timer is not None:

            self.after_cancel(
                self.analysis_timer
            )

            self.analysis_timer = None


    # ==============================================
    # 24. START BACKGROUND ANALYSIS
    # ==============================================

    def start_background_analysis(self):

        if self.account_management_running or self.pending_account_operation is not None:

            self.schedule_analysis(3000)
            return

        self.cancel_analysis_timer()

        if self.closing or self.analysis_paused:

            return

        if self.analysis_running:

            return

        # Wait until Gmail synchronization,
        # email previews and modal windows finish.

        if (
            self.is_refreshing
            or self.is_loading_preview
            or self.grab_current() is not None
        ):

            self.schedule_analysis(3000)

            return

        self.analysis_stop_event.clear()
        self.analysis_running = True

        self.analysis_status_label.configure(
            text="Checking emails with Gemini AI...",
            text_color="#60a5fa"
        )

        self.next_analysis_label.configure(
            text="Background analysis in progress"
        )

        self.analyze_button.configure(
            text="Analyzing...",
            state="disabled"
        )

        threading.Thread(
            target=self.analysis_worker,
            daemon=False
        ).start()


    # ==============================================
    # 25. BACKGROUND WORKER THREAD
    # ==============================================

    def analysis_worker(self):

        try:

            result = run_background_cycle(stop_event=self.analysis_stop_event)

            self.analysis_results.put(result)

        except Exception as error:

            self.analysis_results.put({
                "status": "error",
                "message": str(error)
            })


    # ==============================================
    # 26. PROCESS BACKGROUND RESULTS
    # ==============================================

    def check_analysis_results(self):
        try:
            while True:
                try:
                    result = self.analysis_results.get_nowait()
                except queue.Empty:
                    break
                try:
                    self.handle_analysis_result(result)
                except Exception as error:
                    print("Analysis result error:", error)
                    self.analysis_running = False
                    if not self.closing:
                        self.analyze_button.configure(text="Analyze Now", state="disabled" if self.analysis_paused else "normal")
                        self.analysis_status_label.configure(text="Analysis ended; dashboard refresh failed.", text_color="#fbbf24")
                        if not self.analysis_paused:
                            self.schedule_analysis()
            if self.closing and not self.analysis_running:
                self.destroy()
                return
        finally:
            if not (self.closing and not self.analysis_running):
                self.after(200, self.check_analysis_results)


    def handle_analysis_result(self, result):

        self.analysis_running = False

        if self.closing:

            return

        status = result.get(
            "status",
            "error"
        )

        analyzed = result.get(
            "newly_analyzed",
            0
        )

        drafts = result.get(
            "drafts_created",
            0
        )

        if status == "paused":

            self.analysis_status_label.configure(
                text=f"Analysis paused | Saved: {analyzed} | Drafts: {drafts}",
                text_color="#fbbf24"
            )

        elif status == "success":

            self.analysis_status_label.configure(
                text=(
                    f"Analysis completed | "
                    f"Analyzed: {analyzed} | "
                    f"Drafts: {drafts}"
                ),
                text_color="#4ade80"
            )

        elif status == "partial":

            self.analysis_status_label.configure(
                text=(
                    f"Analysis completed with errors. "
                    f"Analyzed: {analyzed} | "
                    f"Drafts: {drafts}"
                ),
                text_color="#fbbf24"
            )

        else:

            self.analysis_status_label.configure(
                text=(
                    "Background analysis unavailable. "
                    "Check terminal for details."
                ),
                text_color="#f87171"
            )

        print(
            "Desktop background result:",
            result.get("message", "")
        )

        self.analyze_button.configure(
            text="Analyze Now",
            state=(
                "disabled"
                if self.analysis_paused
                else "normal"
            )
        )

        # Reload cache and live Gmail counts.

        if self.pending_account_operation is not None:
            self.try_pending_account_operation()
        else:
            self.refresh_after_analysis()

        if self.analysis_paused:

            self.next_analysis_label.configure(
                text="Automatic monitoring paused"
            )

        else:

            self.schedule_analysis()


    # ==============================================
    # 27. AUTOMATIC DASHBOARD REFRESH
    # ==============================================

    def refresh_after_analysis(self):

        if self.closing or self.account_management_running or self.pending_account_operation is not None:

            return

        if (
            self.is_refreshing
            or self.is_loading_preview
        ):

            self.after(
                1000,
                self.refresh_after_analysis
            )

            return

        self.refresh_dashboard()


    # ==============================================
    # 28. MANUAL ANALYZE NOW
    # ==============================================

    def analyze_now(self):

        if (
            self.analysis_running
            or self.analysis_paused
            or self.closing
        ):

            return

        self.cancel_analysis_timer()

        self.start_background_analysis()


    # ==============================================
    # 29. PAUSE AND RESUME
    # ==============================================

    def toggle_analysis(self):

        if self.closing:

            return

        self.analysis_paused = (
            not self.analysis_paused
        )

        if self.analysis_paused:

            self.analysis_stop_event.set()
            self.cancel_analysis_timer()

            self.pause_button.configure(
                text="Resume Analysis"
            )

            self.analyze_button.configure(
                state="disabled"
            )

            self.next_analysis_label.configure(
                text=(
                    "Pausing safely after current request"
                    if self.analysis_running
                    else "Automatic monitoring paused"
                )
            )

        else:

            self.pause_button.configure(
                text="Pause Analysis"
            )

            if not self.analysis_running:

                self.analyze_button.configure(
                    state="normal"
                )

                self.schedule_analysis(1000)

            else:

                self.next_analysis_label.configure(
                    text="Background analysis in progress"
                )


    # ==============================================
    # 30. PROTECT MANUAL EMAIL DELETION
    # ==============================================

    def show_emails(self, category, title):

        if (
            category == "unwanted"
            and self.analysis_running
        ):

            self.analysis_status_label.configure(
                text=(
                    "Wait for the current analysis "
                    "cycle before deleting emails."
                ),
                text_color="#fbbf24"
            )

            return

        super().show_emails(
            category,
            title
        )


    # ==============================================
    # 31. SAFE APPLICATION SHUTDOWN
    # ==============================================

    def close_assistant(self):

        if self.account_management_running:
            return

        self.closing = True
        self.pending_account_operation = None
        self.analysis_stop_event.set()

        self.cancel_reminder_timer()

        self.analysis_paused = True

        self.cancel_analysis_timer()

        if self.analysis_running:

            self.analysis_status_label.configure(
                text=(
                    "Closing after the current "
                    "request finishes safely..."
                ),
                text_color="#fbbf24"
            )

            self.analyze_button.configure(
                state="disabled"
            )

            self.pause_button.configure(
                state="disabled"
            )

        else:

            self.destroy()


# ==================================================
# APPLICATION ENTRY POINT
# ==================================================

if __name__ == "__main__":

    instance = SingleInstance()

    if not instance.acquire():

        print(
            "AI Email Assistant is already running."
        )

        print(
            "Open the existing assistant "
            "from the Windows system tray."
        )

        raise SystemExit(0)

    try:

        app = AutomaticEmailAssistant()

        app.mainloop()

    finally:

        instance.release()

        print("Application instance released.")

# AI_ASSISTANT_STABILITY_FIX_V1
