import os
import time
from flask import Flask, jsonify, request
import pymysql
from pymysql.cursors import DictCursor

app = Flask(__name__)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_USER = os.environ["DB_USER"]
DB_PASS = os.environ["DB_PASS"]
DB_NAME = os.getenv("DB_NAME", "bank")


def get_db(with_db=True):
    params = {
        "host": DB_HOST,
        "port": DB_PORT,
        "user": DB_USER,
        "password": DB_PASS,
        "cursorclass": DictCursor,
        "autocommit": False,
        "connect_timeout": 5,
        "init_command": "SET SESSION TRANSACTION ISOLATION LEVEL READ COMMITTED",
    }
    if with_db:
        params["database"] = DB_NAME
    return pymysql.connect(**params)


def create_users(cur):
    data = [(f"u{i}", 1500) for i in range(1, 21)]
    cur.executemany("INSERT INTO accounts (user_id, balance) VALUES (%s, %s)", data)


def init_db():
    for i in range(30):
        try:
            conn = get_db(with_db=False)
            with conn.cursor() as cur:
                cur.execute(f"CREATE DATABASE IF NOT EXISTS `{DB_NAME}`")
            conn.commit()
            conn.close()

            conn = get_db()
            with conn.cursor() as cur:
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS accounts (
                        user_id VARCHAR(32) PRIMARY KEY,
                        balance INT NOT NULL
                    ) ENGINE=InnoDB
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS bank_tx (
                        tx_id VARCHAR(64) PRIMARY KEY,
                        user_id VARCHAR(32) NOT NULL,
                        amount INT NOT NULL,
                        state VARCHAR(16) NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    ) ENGINE=InnoDB
                    """
                )
                cur.execute("SELECT COUNT(*) AS cnt FROM accounts")
                if cur.fetchone()["cnt"] == 0:
                    create_users(cur)
            conn.commit()
            conn.close()
            print(f"[bank] db ready: {DB_NAME}", flush=True)
            return
        except Exception as e:
            print(f"[bank] db wait ({i + 1}): {e}", flush=True)
            time.sleep(2)
    raise RuntimeError("bank db init failed")


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/state", methods=["GET"])
def get_state():
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT user_id, balance FROM accounts")
            balances = {r["user_id"]: r["balance"] for r in cur.fetchall()}
            cur.execute("SELECT COUNT(*) AS cnt FROM bank_tx WHERE state = 'PREPARED'")
            prepared = cur.fetchone()["cnt"]
        return jsonify({"balances": balances, "prepared_tx": prepared}), 200
    finally:
        conn.close()


@app.route("/reset", methods=["POST"])
def reset():
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM bank_tx")
            cur.execute("DELETE FROM accounts")
            create_users(cur)
        conn.commit()
        print("[bank] reset done", flush=True)
        return jsonify({"status": "ok"}), 200
    finally:
        conn.close()


@app.route("/charge", methods=["POST"])
def charge():
    body = request.get_json(force=True)
    user_id = body["user"]
    amount = int(body["amount"])

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE accounts SET balance = balance - %s WHERE user_id = %s AND balance >= %s",
                (amount, user_id, amount),
            )
            if cur.rowcount == 0:
                conn.rollback()
                print(f"[bank] charge failed for {user_id}", flush=True)
                return jsonify({"error": "insufficient_funds"}), 402
        conn.commit()
        print(f"[bank] charged {amount} from {user_id}", flush=True)
        return jsonify({"status": "charged"}), 200
    finally:
        conn.close()


@app.route("/tx/<tx_id>/prepare", methods=["POST"])
def tx_prepare(tx_id):
    body = request.get_json(force=True)
    user_id = body["user"]
    amount = int(body["amount"])

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM bank_tx WHERE tx_id = %s", (tx_id,))
            old = cur.fetchone()
            if old:
                conn.commit()
                if old["state"] in ("PREPARED", "COMMITTED"):
                    return jsonify({"vote": "YES"}), 200
                return jsonify({"vote": "NO", "reason": "insufficient_funds"}), 200

            cur.execute(
                "UPDATE accounts SET balance = balance - %s WHERE user_id = %s AND balance >= %s",
                (amount, user_id, amount),
            )
            if cur.rowcount == 1:
                cur.execute(
                    "INSERT INTO bank_tx (tx_id, user_id, amount, state) VALUES (%s, %s, %s, 'PREPARED')",
                    (tx_id, user_id, amount),
                )
                conn.commit()
                print(f"[bank] tx={tx_id} prepare -> YES ({user_id} -{amount})", flush=True)
                return jsonify({"vote": "YES"}), 200

            cur.execute(
                "INSERT INTO bank_tx (tx_id, user_id, amount, state) VALUES (%s, %s, %s, 'ABORTED')",
                (tx_id, user_id, 0),
            )
            conn.commit()
            print(f"[bank] tx={tx_id} prepare -> NO ({user_id})", flush=True)
            return jsonify({"vote": "NO", "reason": "insufficient_funds"}), 200
    finally:
        conn.close()


@app.route("/tx/<tx_id>/commit", methods=["POST"])
def tx_commit(tx_id):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM bank_tx WHERE tx_id = %s FOR UPDATE", (tx_id,))
            row = cur.fetchone()
            if not row:
                conn.rollback()
                return jsonify({"error": "not_found"}), 404

            if row["state"] == "PREPARED":
                cur.execute("UPDATE bank_tx SET state = 'COMMITTED' WHERE tx_id = %s", (tx_id,))
                conn.commit()
                print(f"[bank] tx={tx_id} -> COMMITTED", flush=True)
                return jsonify({"state": "COMMITTED"}), 200

            conn.commit()
            return jsonify({"state": row["state"]}), 200
    finally:
        conn.close()


@app.route("/tx/<tx_id>/abort", methods=["POST"])
def tx_abort(tx_id):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT user_id, amount, state FROM bank_tx WHERE tx_id = %s FOR UPDATE",
                (tx_id,),
            )
            row = cur.fetchone()
            if not row:
                cur.execute(
                    "INSERT INTO bank_tx (tx_id, user_id, amount, state) VALUES (%s, 'none', 0, 'ABORTED')",
                    (tx_id,),
                )
                conn.commit()
                print(f"[bank] tx={tx_id} -> ABORTED (empty)", flush=True)
                return jsonify({"state": "ABORTED"}), 200

            if row["state"] == "PREPARED":
                cur.execute(
                    "UPDATE accounts SET balance = balance + %s WHERE user_id = %s",
                    (row["amount"], row["user_id"]),
                )
                cur.execute("UPDATE bank_tx SET state = 'ABORTED' WHERE tx_id = %s", (tx_id,))
                conn.commit()
                print(f"[bank] tx={tx_id} -> ABORTED (refund {row['amount']} to {row['user_id']})", flush=True)
                return jsonify({"state": "ABORTED"}), 200

            conn.commit()
            return jsonify({"state": row["state"]}), 200
    finally:
        conn.close()


@app.route("/tx/<tx_id>", methods=["GET"])
def tx_get(tx_id):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM bank_tx WHERE tx_id = %s", (tx_id,))
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "not_found"}), 404
        return jsonify({"state": row["state"]}), 200
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=8082, threaded=True, use_reloader=False)