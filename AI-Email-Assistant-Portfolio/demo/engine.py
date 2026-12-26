"""Deterministic demo analysis and SQLite persistence, using only synthetic fixtures."""
import re
import sqlite3

from .fixtures import EMAILS


def classify(subject, body, due_date=""):
    text = (subject + " " + body).lower()
    reply_needed = bool(re.search(r"\b(please reply|please confirm|please acknowledge|can you confirm)\b", text))
    if any(word in text for word in ("urgent", "deadline", "interview", "due on")):
        priority = "High"
    elif reply_needed or due_date:
        priority = "Medium"
    else:
        priority = "Low"
    category = ("Career" if "interview" in text else
                "Academic" if any(word in text for word in ("assignment", "lab schedule", "course")) else
                "Meeting" if "meeting" in text else
                "Promotion" if "newsletter" in text else "General")
    # Extractive summary (not an LLM).
    summary = re.split(r"(?<=[.!?])\s+", body.strip(), maxsplit=1)[0]
    return priority, category, summary, reply_needed


class DemoStore:
    def __init__(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.execute("""CREATE TABLE emails (
            id INTEGER PRIMARY KEY, sender TEXT, subject TEXT, body TEXT, due_date TEXT,
            priority TEXT, category TEXT, summary TEXT, needs_reply INTEGER,
            draft TEXT, reviewed INTEGER DEFAULT 0
        )""")
        self.db.executemany(
            "INSERT INTO emails (id, sender, subject, body, due_date) VALUES (?, ?, ?, ?, ?)",
            EMAILS,
        )
        self.db.commit()

    def analyze(self):
        rows = self.db.execute("SELECT * FROM emails").fetchall()
        for row in rows:
            priority, category, summary, reply_needed = classify(
                row["subject"], row["body"], row["due_date"]
            )
            self.db.execute(
                "UPDATE emails SET priority=?,category=?,summary=?,needs_reply=? WHERE id=?",
                (priority, category, summary, int(reply_needed), row["id"]),
            )
        self.db.commit()

    def generate_draft(self, email_id):
        row = self.get(email_id)
        if not row["needs_reply"]:
            return None
        draft = ("Hello,\n\nThank you for the update regarding "
                 f"{row['subject']}. I have noted your request and will review the details."
                 "\n\nBest regards,\nDemo user")
        self.db.execute("UPDATE emails SET draft=? WHERE id=?", (draft, email_id))
        self.db.commit()
        return draft

    def mark_reviewed(self, email_id):
        self.get(email_id)
        self.db.execute("UPDATE emails SET reviewed=1 WHERE id=?", (email_id,))
        self.db.commit()

    def get(self, email_id):
        row = self.db.execute("SELECT * FROM emails WHERE id=?", (email_id,)).fetchone()
        if row is None:
            raise KeyError(email_id)
        return dict(row)

    def rows(self, priority="All"):
        if priority == "All":
            query, args = "SELECT * FROM emails ORDER BY id", ()
        else:
            query, args = "SELECT * FROM emails WHERE priority=? ORDER BY id", (priority,)
        return [dict(row) for row in self.db.execute(query, args)]

    def stats(self):
        return dict(self.db.execute("""SELECT COUNT(*) AS total,
            SUM(CASE WHEN priority='High' THEN 1 ELSE 0 END) AS important,
            SUM(CASE WHEN summary IS NOT NULL THEN 1 ELSE 0 END) AS analyzed,
            SUM(CASE WHEN draft IS NOT NULL THEN 1 ELSE 0 END) AS drafts,
            SUM(reviewed) AS reviewed FROM emails""").fetchone())

    def close(self):
        self.db.close()
