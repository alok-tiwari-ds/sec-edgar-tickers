from flask import Flask, request, jsonify, render_template
import sqlite3
import os
from datetime import datetime, timedelta

app = Flask(__name__)
DB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tickers.db")

def get_db_connection():
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn

@app.route("/")
def index():
    return render_template("index.html")

@app.route("/api/search")
def search():
    query = request.args.get("q", "").strip()
    if not query:
        return jsonify([])
        
    conn = get_db_connection()
    db_cur = conn.cursor()
    search_term = f"%{query}%"
    db_cur.execute("""
        SELECT ticker, name, cik 
        FROM companies 
        WHERE ticker LIKE ? OR name LIKE ? COLLATE NOCASE
        ORDER BY 
            CASE WHEN ticker LIKE ? THEN 0 ELSE 1 END,
            ticker ASC
        LIMIT 20
    """, (search_term, search_term, f"{query}%"))
    
    results = [dict(row) for row in db_cur.fetchall()]
    conn.close()
    return jsonify(results)

@app.route("/api/shares/<ticker>")
def get_shares(ticker):
    ticker = ticker.upper()
    conn = get_db_connection()
    cur = conn.cursor()
    
    # 1. Resolve Target CIK from the inputted Ticker
    cur.execute("SELECT cik FROM companies WHERE ticker = ? COLLATE NOCASE LIMIT 1", (ticker,))
    row = cur.fetchone()
    
    if not row or not row["cik"]:
        conn.close()
        return jsonify({"ticker": ticker, "data": {}})
        
    target_cik = row["cik"]
    five_years_ago = (datetime.now() - timedelta(days=5*365)).strftime('%Y-%m-%d')
    
    # 2. Extract Data via CIK to inherently capture GOOG and GOOGL elements equally
    cur.execute("""
        SELECT end_date, shares, tag, share_class, source_form
        FROM shares_outstanding
        WHERE cik = ? AND end_date >= ?
        ORDER BY end_date ASC
    """, (target_cik, five_years_ago))
    
    rows = cur.fetchall()
    conn.close()
    
    if not rows:
        return jsonify({"ticker": ticker, "data": {}})
    
    # 3. Group by a combined Tag+Class paradigm
    data_by_tag = {}
    for row in rows:
        sc = row["share_class"]
        class_label = f" ({sc})" if sc and sc != "common" else ""
        combined_label = f"{row['tag']}{class_label}"
        
        if combined_label not in data_by_tag:
            data_by_tag[combined_label] = []
            
        data_by_tag[combined_label].append({
            "end_date": row["end_date"],
            "shares": row["shares"],
            "form": row["source_form"]
        })
        
    return jsonify({"ticker": ticker, "data": data_by_tag})

if __name__ == "__main__":
    app.run(debug=True, port=8080)
