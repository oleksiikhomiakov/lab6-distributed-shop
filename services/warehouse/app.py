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
DB_NAME = os.getenv("DB_NAME", "warehouse")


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
                    CREATE TABLE IF NOT EXISTS products (
                        id VARCHAR(32) PRIMARY KEY,
                        name VARCHAR(128) NOT NULL,
                        price INT NOT NULL,
                        stock INT NOT NULL
                    ) ENGINE=InnoDB
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS warehouse_tx (
                        tx_id VARCHAR(64) PRIMARY KEY,
                        product_id VARCHAR(32) NOT NULL,
                        qty INT NOT NULL,
                        state VARCHAR(16) NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    ) ENGINE=InnoDB
                    """
                )
                cur.execute("SELECT COUNT(*) AS cnt FROM products")
                if cur.fetchone()["cnt"] == 0:
                    cur.execute(
                        "INSERT INTO products (id, name, price, stock) VALUES (%s, %s, %s, %s)",
                        ("p1", "Зарядна станція", 1000, 10),
                    )
            conn.commit()
            conn.close()
            print(f"[warehouse] db ready: {DB_NAME}", flush=True)
            return
        except Exception as e:
            print(f"[warehouse] db wait ({i + 1}): {e}", flush=True)
            time.sleep(2)
    raise RuntimeError("warehouse db init failed")


@app.route("/health", methods=["GET"])
def health():
    return jsonify({"status": "ok"}), 200


@app.route("/state", methods=["GET"])
def get_state():
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, stock FROM products")
            stock = {r["id"]: r["stock"] for r in cur.fetchall()}
            cur.execute("SELECT COUNT(*) AS cnt FROM warehouse_tx WHERE state = 'PREPARED'")
            prepared = cur.fetchone()["cnt"]
        return jsonify({"stock": stock, "prepared_tx": prepared}), 200
    finally:
        conn.close()


@app.route("/reset", methods=["POST"])
def reset():
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM warehouse_tx")
            cur.execute("DELETE FROM products")
            cur.execute(
                "INSERT INTO products (id, name, price, stock) VALUES (%s, %s, %s, %s)",
                ("p1", "Зарядна станція", 1000, 10),
            )
        conn.commit()
        print("[warehouse] reset done", flush=True)
        return jsonify({"status": "ok"}), 200
    finally:
        conn.close()


@app.route("/reserve", methods=["POST"])
def reserve():
    body = request.get_json(force=True)
    product_id = body["product"]
    qty = int(body["qty"])
    naive = os.getenv("NAIVE_STOCK", "0") == "1"

    conn = get_db()
    try:
        with conn.cursor() as cur:
            if naive:
                cur.execute("SELECT price, stock FROM products WHERE id = %s", (product_id,))
                row = cur.fetchone()
                conn.commit()
                if not row or row["stock"] < qty:
                    return jsonify({"error": "out_of_stock"}), 409
                time.sleep(0.2)
                cur.execute(
                    "UPDATE products SET stock = stock - %s WHERE id = %s",
                    (qty, product_id),
                )
                conn.commit()
                print(f"[warehouse] naive reserve {product_id} x{qty}", flush=True)
                return jsonify({"status": "reserved", "price": row["price"]}), 200

            cur.execute(
                "UPDATE products SET stock = stock - %s WHERE id = %s AND stock >= %s",
                (qty, product_id, qty),
            )
            if cur.rowcount == 0:
                conn.rollback()
                return jsonify({"error": "out_of_stock"}), 409
            cur.execute("SELECT price FROM products WHERE id = %s", (product_id,))
            price = cur.fetchone()["price"]
            conn.commit()
            print(f"[warehouse] atomic reserve {product_id} x{qty}", flush=True)
            return jsonify({"status": "reserved", "price": price}), 200
    finally:
        conn.close()


@app.route("/release", methods=["POST"])
def release():
    body = request.get_json(force=True)
    product_id = body["product"]
    qty = int(body["qty"])

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE products SET stock = stock + %s WHERE id = %s",
                (qty, product_id),
            )
        conn.commit()
        print(f"[warehouse] release {product_id} x{qty}", flush=True)
        return jsonify({"status": "released"}), 200
    finally:
        conn.close()


@app.route("/tx/<tx_id>/prepare", methods=["POST"])
def tx_prepare(tx_id):
    body = request.get_json(force=True)
    product_id = body["product"]
    qty = int(body["qty"])

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM warehouse_tx WHERE tx_id = %s", (tx_id,))
            old = cur.fetchone()
            if old:
                conn.commit()
                if old["state"] in ("PREPARED", "COMMITTED"):
                    return jsonify({"vote": "YES"}), 200
                return jsonify({"vote": "NO", "reason": "out_of_stock"}), 200

            cur.execute(
                "UPDATE products SET stock = stock - %s WHERE id = %s AND stock >= %s",
                (qty, product_id, qty),
            )
            if cur.rowcount == 1:
                cur.execute(
                    "INSERT INTO warehouse_tx (tx_id, product_id, qty, state) VALUES (%s, %s, %s, 'PREPARED')",
                    (tx_id, product_id, qty),
                )
                conn.commit()
                print(f"[warehouse] tx={tx_id} prepare -> YES", flush=True)
                return jsonify({"vote": "YES"}), 200

            cur.execute(
                "INSERT INTO warehouse_tx (tx_id, product_id, qty, state) VALUES (%s, %s, %s, 'ABORTED')",
                (tx_id, product_id, 0),
            )
            conn.commit()
            print(f"[warehouse] tx={tx_id} prepare -> NO (out_of_stock)", flush=True)
            return jsonify({"vote": "NO", "reason": "out_of_stock"}), 200
    finally:
        conn.close()


@app.route("/tx/<tx_id>/commit", methods=["POST"])
def tx_commit(tx_id):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT state FROM warehouse_tx WHERE tx_id = %s FOR UPDATE", (tx_id,))
            row = cur.fetchone()
            if not row:
                conn.rollback()
                return jsonify({"error": "not_found"}), 404

            if row["state"] == "PREPARED":
                cur.execute("UPDATE warehouse_tx SET state = 'COMMITTED' WHERE tx_id = %s", (tx_id,))
                conn.commit()
                print(f"[warehouse] tx={tx_id} -> COMMITTED", flush=True)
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
                "SELECT product_id, qty, state FROM warehouse_tx WHERE tx_id = %s FOR UPDATE",
                (tx_id,),
            )
            row = cur.fetchone()
            if not row:
                cur.execute(
                    "INSERT INTO warehouse_tx (tx_id, product_id, qty, state) VALUES (%s, 'p1', 0, 'ABORTED')",
                    (tx_id,),
                )
                conn.commit()
                print(f"[warehouse] tx={tx_id} -> ABORTED (empty)", flush=True)
                return jsonify({"state": "ABORTED"}), 200

            if row["state"] == "PREPARED":
                cur.execute(
                    "UPDATE products SET stock = stock + %s WHERE id = %s",
                    (row["qty"], row["product_id"]),
                )
                cur.execute("UPDATE warehouse_tx SET state = 'ABORTED' WHERE tx_id = %s", (tx_id,))
                conn.commit()
                print(f"[warehouse] tx={tx_id} -> ABORTED (returned {row['qty']})", flush=True)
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
            cur.execute("SELECT state FROM warehouse_tx WHERE tx_id = %s", (tx_id,))
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "not_found"}), 404
        return jsonify({"state": row["state"]}), 200
    finally:
        conn.close()


if __name__ == "__main__":
    init_db()
    app.run(host="0.0.0.0", port=8081, threaded=True, use_reloader=False)