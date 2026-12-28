import csv
import io
import os
import sqlite3
import subprocess
import threading
import webbrowser
from datetime import date, datetime
from flask import Flask, Response, g, redirect, render_template, request, url_for

app = Flask(__name__)
DATABASE = "expenses.db"

CATEGORIES = ["Food", "Rent", "Travel", "Utilities", "Shopping", "Other"]

CATEGORY_COLORS = {
    "Rent": "#DEC4A4",
    "Food": "#EBDCCB",
    "Travel": "#CEB18D",
    "Utilities": "#B99A74",
    "Shopping": "#D6B89D",
    "Other": "#EFE6D8",
}


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DATABASE)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DATABASE)
    db.executescript("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS expenses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            amount REAL NOT NULL,
            category TEXT NOT NULL,
            expense_date TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS received (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            source TEXT NOT NULL,
            mode TEXT NOT NULL,
            amount REAL NOT NULL,
            received_date TEXT NOT NULL
        );
    """)
    db.commit()
    db.close()


def get_user_name(db):
    row = db.execute("SELECT value FROM settings WHERE key = 'user_name'").fetchone()
    return row["value"] if row else ""


@app.template_filter("inr")
def format_inr(value):
    num = float(value or 0)
    sign = "-" if num < 0 else ""
    num = abs(num)
    if num.is_integer():
        return f"{sign}₹{int(num):,}"
    return f"{sign}₹{num:,.2f}"


# STEP 1: Landing Page (Big Logo + Scroll -> "What should we call you?")
@app.route("/")
def landing():
    db = get_db()
    return render_template("landing.html", saved_name=get_user_name(db))


@app.route("/set-name", methods=["POST"])
def set_name():
    name = request.form.get("user_name", "").strip() or "Friend"
    db = get_db()
    db.execute("INSERT OR REPLACE INTO settings (key, value) VALUES ('user_name', ?)", (name,))
    db.commit()
    return redirect(url_for("welcome"))


# STEP 2: Personal Welcome Page
@app.route("/welcome")
def welcome():
    db = get_db()
    user_name = get_user_name(db) or "Friend"
    return render_template("welcome.html", user_name=user_name)


# STEP 3: Menu Hub
@app.route("/menu")
def menu():
    db = get_db()
    total_received = db.execute("SELECT COALESCE(SUM(amount), 0) FROM received").fetchone()[0]
    total_spent = db.execute("SELECT COALESCE(SUM(amount), 0) FROM expenses").fetchone()[0]
    return render_template(
        "menu.html",
        user_name=get_user_name(db) or "Friend",
        total_received=total_received,
        total_spent=total_spent,
        balance=total_received - total_spent,
    )


# WORKSPACE PAGE: Received Money
@app.route("/received", methods=["GET", "POST"])
def received():
    db = get_db()
    if request.method == "POST":
        received_date = request.form.get("received_date", "")
        source = request.form.get("source", "").strip()
        mode = request.form.get("mode", "UPI")
        try:
            amount = float(request.form.get("amount", "0"))
        except ValueError:
            amount = 0

        if source and amount > 0 and received_date:
            db.execute(
                "INSERT INTO received (source, mode, amount, received_date) VALUES (?, ?, ?, ?)",
                (source, mode, amount, received_date),
            )
            db.commit()
        return redirect(url_for("received"))

    items = db.execute("SELECT * FROM received ORDER BY received_date DESC, id DESC").fetchall()
    total_received = sum(item["amount"] for item in items)
    return render_template(
        "received.html",
        active_page="received",
        items=items,
        total_received=total_received,
        today=date.today().isoformat(),
    )


@app.route("/received/delete/<int:item_id>", methods=["POST"])
def delete_received(item_id):
    db = get_db()
    db.execute("DELETE FROM received WHERE id = ?", (item_id,))
    db.commit()
    return redirect(url_for("received"))


# WORKSPACE PAGE: Add Expense
@app.route("/add", methods=["GET", "POST"])
def add_expense():
    if request.method == "POST":
        expense_date = request.form.get("expense_date", "")
        title = request.form.get("title", "").strip()
        category = request.form.get("category", "")
        try:
            amount = float(request.form.get("amount", "0"))
        except ValueError:
            amount = 0

        if title and amount > 0 and category in CATEGORIES and expense_date:
            db = get_db()
            db.execute(
                "INSERT INTO expenses (title, amount, category, expense_date) VALUES (?, ?, ?, ?)",
                (title, amount, category, expense_date),
            )
            db.commit()
            return redirect(url_for("ledger"))

    return render_template(
        "add.html",
        active_page="add",
        categories=CATEGORIES,
        today=date.today().isoformat(),
    )


# WORKSPACE PAGE: Daily Ledger
@app.route("/ledger")
def ledger():
    db = get_db()
    selected_month = request.args.get("month", "all")
    selected_category = request.args.get("category", "all")

    month_rows = db.execute(
        "SELECT DISTINCT strftime('%Y-%m', expense_date) AS ym FROM expenses ORDER BY ym DESC"
    ).fetchall()
    months = [
        {"value": r["ym"], "label": datetime.strptime(r["ym"], "%Y-%m").strftime("%B %Y")}
        for r in month_rows if r["ym"]
    ]

    query = "SELECT * FROM expenses WHERE 1=1"
    params = []
    if selected_month != "all":
        query += " AND strftime('%Y-%m', expense_date) = ?"
        params.append(selected_month)
    if selected_category != "all" and selected_category in CATEGORIES:
        query += " AND category = ?"
        params.append(selected_category)

    query += " ORDER BY expense_date DESC, id DESC"
    rows = db.execute(query, params).fetchall()

    grouped = {}
    for row in rows:
        d = row["expense_date"]
        if d not in grouped:
            dt = datetime.strptime(d, "%Y-%m-%d")
            grouped[d] = {
                "date_label": dt.strftime("%d %b %Y"),
                "weekday": dt.strftime("%A"),
                "items": [],
                "total": 0.0,
            }
        grouped[d]["items"].append(row)
        grouped[d]["total"] += row["amount"]

    return render_template(
        "ledger.html",
        active_page="ledger",
        grouped_days=list(grouped.values()),
        months=months,
        categories=CATEGORIES,
        selected_month=selected_month,
        selected_category=selected_category,
        category_colors=CATEGORY_COLORS,
    )


@app.route("/expenses/delete/<int:expense_id>", methods=["POST"])
def delete_expense(expense_id):
    db = get_db()
    db.execute("DELETE FROM expenses WHERE id = ?", (expense_id,))
    db.commit()
    return redirect(url_for("ledger"))


# WORKSPACE PAGE: Dashboard
@app.route("/dashboard")
def dashboard():
    db = get_db()
    total_received = db.execute("SELECT COALESCE(SUM(amount), 0) FROM received").fetchone()[0]
    totals = db.execute(
        "SELECT COALESCE(SUM(amount), 0) AS spent, COUNT(DISTINCT expense_date) AS days FROM expenses"
    ).fetchone()

    total_spent = totals["spent"]
    balance = total_received - total_spent
    per_day = round(total_spent / totals["days"]) if totals["days"] > 0 else 0

    cat_rows = db.execute(
        "SELECT category, SUM(amount) AS total FROM expenses GROUP BY category ORDER BY total DESC"
    ).fetchall()
    top_category = cat_rows[0]["category"] if cat_rows else "—"

    cat_breakdown = []
    for r in cat_rows:
        share = (r["total"] / total_spent * 100) if total_spent > 0 else 0
        cat_breakdown.append({
            "category": r["category"],
            "total": round(r["total"], 2),
            "share": round(share, 1),
            "color": CATEGORY_COLORS.get(r["category"], "#EFE6D8"),
        })

    bar_rows = db.execute(
        "SELECT expense_date, SUM(amount) AS total FROM expenses GROUP BY expense_date ORDER BY expense_date DESC LIMIT 7"
    ).fetchall()
    bar_rows = list(reversed(bar_rows))
    bar_labels = [datetime.strptime(r["expense_date"], "%Y-%m-%d").strftime("%d %b") for r in bar_rows]
    bar_values = [round(r["total"], 2) for r in bar_rows]

    if total_received > 0:
        raw_pct = total_spent / total_received * 100
        pct = min(raw_pct, 100)
        over_budget = total_spent > total_received
    else:
        raw_pct = 100 if total_spent > 0 else 0
        pct = raw_pct
        over_budget = total_spent > 0

    return render_template(
        "dashboard.html",
        active_page="dashboard",
        total_received=total_received,
        total_spent=total_spent,
        balance=balance,
        per_day=per_day,
        top_category=top_category,
        pct=pct,
        raw_pct=raw_pct,
        over_budget=over_budget,
        cat_breakdown=cat_breakdown,
        bar_labels=bar_labels,
        bar_values=bar_values,
        has_data=len(cat_rows) > 0,
    )


@app.route("/export")
def export_csv():
    db = get_db()
    rows = db.execute("SELECT expense_date, title, category, amount FROM expenses ORDER BY expense_date DESC").fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Date", "Title", "Category", "Amount (INR)"])
    for r in rows:
        writer.writerow([r["expense_date"], r["title"], r["category"], f"{r['amount']:.2f}"])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=ledgerflow_expenses.csv"},
    )


def open_chrome():
    try:
        subprocess.Popen(["cmd", "/c", "start", "chrome", "http://127.0.0.1:5000"])
    except Exception:
        webbrowser.open("http://127.0.0.1:5000")


if __name__ == "__main__":
    init_db()
    if os.environ.get("WERKZEUG_RUN_MAIN") != "true":
        threading.Timer(1.0, open_chrome).start()
    app.run(debug=True)