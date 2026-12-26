"""Run the offline interview demo: python -m demo [--cli]."""
import argparse

from .engine import DemoStore


def run_cli():
    store = DemoStore()
    try:
        store.analyze()
        for row in store.rows():
            if row["needs_reply"]:
                store.generate_draft(row["id"])
        print("AI EMAIL ASSISTANT | OFFLINE PORTFOLIO DEMO")
        print("Synthetic fixtures; rule-based summaries and template drafts; no network.")
        print()
        for row in store.rows():
            print(f"[{row['priority']:6}] {row['subject']} ({row['category']})")
            print("  " + row["summary"])
            if row["due_date"]:
                print("  Fixture reminder date:", row["due_date"])
        print("\nDashboard:", store.stats())
        print("\nNo emails were read from or written to Gmail.")
    finally:
        store.close()


def run_gui():
    import tkinter as tk
    from tkinter import ttk

    store = DemoStore()
    root = tk.Tk()
    root.title("AI Email Assistant | Offline Portfolio Demo")
    root.geometry("960x610")
    root.minsize(840, 540)
    root.configure(bg="#101827")
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("Treeview", rowheight=30, font=("Segoe UI", 10),
                    background="#1d293b", fieldbackground="#1d293b", foreground="#e5edf7")
    style.configure("Treeview.Heading", background="#334155", foreground="white")
    style.map("Treeview", background=[("selected", "#2563eb")])

    def label(parent, text, size=11, color="#d4dfec", **kwargs):
        return tk.Label(parent, text=text, font=("Segoe UI", size),
                        bg=parent.cget("bg"), fg=color, **kwargs)

    header = tk.Frame(root, bg="#101827")
    header.pack(fill="x", padx=24, pady=(20, 8))
    label(header, "AI Email Assistant", 25, "#f1f5f9").pack(anchor="w")
    label(header, "Offline portfolio demo • fictional messages • no Gmail or API key").pack(anchor="w", pady=(2, 0))

    stats_frame = tk.Frame(root, bg="#101827")
    stats_frame.pack(fill="x", padx=24, pady=(4, 12))
    metrics = {}
    for column, (key, name) in enumerate((("total", "Sample emails"), ("important", "Important"),
                                         ("analyzed", "Analyzed"), ("drafts", "Local drafts"))):
        stats_frame.columnconfigure(column, weight=1)
        panel = tk.Frame(stats_frame, bg="#1d293b")
        panel.grid(row=0, column=column, sticky="nsew", padx=(0, 6), ipady=8)
        metrics[key] = label(panel, "0", 23, "#7ab9ff")
        metrics[key].pack()
        label(panel, name, 11).pack()

    bar = tk.Frame(root, bg="#101827")
    bar.pack(fill="x", padx=24, pady=(0, 8))
    status = tk.StringVar(value="Select Analyze sample emails to begin.")
    filter_value = tk.StringVar(value="All")
    tree = ttk.Treeview(root, columns=("subject", "priority", "category", "draft"),
                        show="headings", height=8, selectmode="browse")
    for key, heading, width in (("subject", "Subject", 345), ("priority", "Priority", 94),
                                 ("category", "Category", 110), ("draft", "Draft", 96)):
        tree.heading(key, text=heading)
        tree.column(key, width=width, anchor="w")

    detail = tk.Text(root, height=8, wrap="word", bg="#1d293b", fg="#e5edf7",
                     font=("Segoe UI", 10), padx=12, pady=8, relief="flat")
    detail.configure(state="disabled")
    selected_id = None

    def show_detail(row):
        detail.configure(state="normal")
        detail.delete("1.0", "end")
        detail.insert("end", f"{row['subject']}\nFrom: {row['sender']}\n\n{row['body']}\n\n"
                      f"Summary: {row['summary'] or 'Not analyzed'}\n"
                      f"Fixture reminder: {row['due_date'] or 'None'}\n"
                      f"Reviewed: {'Yes' if row['reviewed'] else 'No'}\n"
                      f"Local draft:\n{row['draft'] or 'None'}")
        detail.configure(state="disabled")

    def refresh():
        for key, value in store.stats().items():
            if key in metrics:
                metrics[key].configure(text=str(value))
        tree.delete(*tree.get_children())
        for row in store.rows(filter_value.get()):
            tree.insert("", "end", iid=str(row["id"]), values=(
                row["subject"], row["priority"] or "—", row["category"] or "—",
                "Ready" if row["draft"] else "—"))
        if selected_id is not None and tree.exists(str(selected_id)):
            tree.selection_set(str(selected_id))
            show_detail(store.get(selected_id))

    def analyze():
        store.analyze()
        refresh()
        status.set("Analysis complete. Results use deterministic demo rules.")

    def on_select(_event=None):
        nonlocal selected_id
        if tree.selection():
            selected_id = int(tree.selection()[0])
            show_detail(store.get(selected_id))

    def draft():
        if selected_id is None or not tree.selection():
            status.set("Select an email first.")
            return
        result = store.generate_draft(selected_id)
        refresh()
        status.set("Draft generated locally. Nothing sent." if result else "No reply required, or analyze first.")

    def review():
        if selected_id is None or not tree.selection():
            status.set("Select an email first.")
            return
        store.mark_reviewed(selected_id)
        refresh()
        status.set("Marked as reviewed in this demo session.")

    ttk.Button(bar, text="Analyze sample emails", command=analyze).pack(side="left", padx=(0, 6))
    ttk.Button(bar, text="Generate local draft", command=draft).pack(side="left", padx=6)
    ttk.Button(bar, text="Mark reviewed", command=review).pack(side="left", padx=6)
    selector = ttk.Combobox(bar, textvariable=filter_value, values=("All", "High", "Medium", "Low"),
                            width=10, state="readonly")
    selector.pack(side="right")
    selector.bind("<<ComboboxSelected>>", lambda _event: refresh())
    tree.pack(fill="both", expand=True, padx=24)
    tree.bind("<<TreeviewSelect>>", on_select)
    detail.pack(fill="both", expand=True, padx=24, pady=(10, 6))
    label(root, "", 10, "#8bb8da", textvariable=status).pack(anchor="w", padx=24, pady=(0, 10))
    refresh()

    def close():
        store.close()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", close)
    root.mainloop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cli", action="store_true", help="Run without a graphical window.")
    args = parser.parse_args()
    if args.cli:
        run_cli()
    else:
        run_gui()


if __name__ == "__main__":
    main()
