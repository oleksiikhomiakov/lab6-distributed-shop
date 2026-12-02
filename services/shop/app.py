from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import json
import os
import threading
import time
import uuid

import boto3
from flask import Flask, jsonify, request
import pymysql
from pymysql.cursors import DictCursor
import requests

app = Flask(__name__)

DB_HOST = os.environ["DB_HOST"]
DB_PORT = int(os.getenv("DB_PORT", "3306"))
DB_USER = os.environ["DB_USER"]
DB_PASS = os.environ["DB_PASS"]
DB_NAME = os.getenv("DB_NAME", "shop")

WAREHOUSE_URL = os.environ["WAREHOUSE_URL"].rstrip("/")
BANK_URL = os.environ["BANK_URL"].rstrip("/")
S3_BUCKET = os.environ["S3_BUCKET"]
AWS_REGION = os.getenv("AWS_REGION", "us-east-1")

PRICES = {"p1": 1000}
s3 = boto3.client("s3", region_name=AWS_REGION)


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
                    CREATE TABLE IF NOT EXISTS orders (
                        order_id VARCHAR(64) PRIMARY KEY,
                        user_id VARCHAR(32) NOT NULL,
                        product_id VARCHAR(32) NOT NULL,
                        qty INT NOT NULL,
                        amount INT NOT NULL,
                        status VARCHAR(16) NOT NULL,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    ) ENGINE=InnoDB
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS tx_log (
                        tx_id VARCHAR(64) PRIMARY KEY,
                        state VARCHAR(16) NOT NULL,
                        wh_done TINYINT(1) NOT NULL DEFAULT 0,
                        bank_done TINYINT(1) NOT NULL DEFAULT 0,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                    ) ENGINE=InnoDB
                    """
                )
            conn.commit()
            conn.close()
            mode = os.getenv("MODE", "level1")
            delay = os.getenv("DECISION_DELAY", "0")
            print(f"[shop] db ready (mode={mode}, delay={delay}s)", flush=True)
            return
        except Exception as e:
            print(f"[shop] db wait ({i + 1}): {e}", flush=True)
            time.sleep(2)
    raise RuntimeError("shop db init failed")


def save_receipt(order_id, user_id, product_id, qty, amount):
    data = {
        "order_id": order_id,
        "user": user_id,
        "product": product_id,
        "qty": qty,
        "amount": amount,
        "status": "CONFIRMED",
        "time": datetime.now(timezone.utc).isoformat(),
    }
    key = f"receipts/{order_id}.json"
    try:
        s3.put_object(
            Bucket=S3_BUCKET,
            Key=key,
            Body=json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"),
            ContentType="application/json",
        )
        print(f"[shop] receipt saved: s3://{S3_BUCKET}/{key}", flush=True)
    except Exception as e:
        print(f"[shop] s3 error: {e}", flush=True)


def save_order(order_id, user_id, product_id, qty, amount, status):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO orders (order_id, user_id, product_id, qty, amount, status) "
                "VALUES (%s, %s, %s, %s, %s, %s)",
                (order_id, user_id, product_id, qty, amount, status),
            )
        conn.commit()
    finally:
        conn.close()


def send_decision_one(url, tx_id, action, name):
    try:
        r = requests.post(f"{url}/tx/{tx_id}/{action}", timeout=3)
        if r.status_code == 200:
            print(f"[shop] tx={tx_id} {action.upper()} -> {name} ok", flush=True)
            return True
        print(f"[shop] tx={tx_id} {action.upper()} -> {name} http {r.status_code}", flush=True)
        return False
    except requests.RequestException as e:
        print(f"[shop] tx={tx_id} {action.upper()} -> {name} failed: {e}", flush=True)
        return False


def deliver_phase2(tx_id, decision, wh_done=0, bank_done=0):
    action = "commit" if decision == "COMMIT" else "abort"
    new_wh = wh_done
    new_bank = bank_done

    if not wh_done and send_decision_one(WAREHOUSE_URL, tx_id, action, "warehouse"):
        new_wh = 1
    if not bank_done and send_decision_one(BANK_URL, tx_id, action, "bank"):
        new_bank = 1

    if new_wh != wh_done or new_bank != bank_done:
        conn = get_db()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE tx_log SET wh_done = %s, bank_done = %s WHERE tx_id = %s",
                    (new_wh, new_bank, tx_id),
                )
            conn.commit()
        finally:
            conn.close()


def recover():
    print("[shop] recovery start", flush=True)
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT tx_id FROM tx_log WHERE state = 'STARTED'")
            for row in cur.fetchall():
                tx_id = row["tx_id"]
                print(f"[shop] recovery: tx={tx_id} was STARTED -> ABORT", flush=True)
                cur.execute("UPDATE tx_log SET state = 'ABORT' WHERE tx_id = %s", (tx_id,))
                cur.execute("UPDATE orders SET status = 'FAILED' WHERE order_id = %s", (tx_id,))
            conn.commit()

            cur.execute(
                "SELECT tx_id, state, wh_done, bank_done FROM tx_log "
                "WHERE state IN ('COMMIT', 'ABORT') AND (wh_done = 0 OR bank_done = 0)"
            )
            pending = cur.fetchall()
    finally:
        conn.close()

    for row in pending:
        print(f"[shop] recovery: resend {row['state']} for tx={row['tx_id']}", flush=True)
        deliver_phase2(row["tx_id"], row["state"], row["wh_done"], row["bank_done"])
    print("[shop] recovery done", flush=True)


def retry_worker():
    while True:
        time.sleep(5)
        try:
            conn = get_db()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT tx_id, state, wh_done, bank_done FROM tx_log "
                        "WHERE state IN ('COMMIT', 'ABORT') AND (wh_done = 0 OR bank_done = 0)"
                    )
                    rows = cur.fetchall()
            finally:
                conn.close()

            for row in rows:
                print(f"[shop] retry {row['state']} tx={row['tx_id']}", flush=True)
                deliver_phase2(row["tx_id"], row["state"], row["wh_done"], row["bank_done"])
        except Exception as e:
            print(f"[shop] retry error: {e}", flush=True)


def order_level1(user_id, product_id, qty):
    order_id = f"ord-{uuid.uuid4().hex[:8]}"
    amount = PRICES.get(product_id, 1000) * qty

    try:
        wh = requests.post(f"{WAREHOUSE_URL}/reserve", json={"product": product_id, "qty": qty}, timeout=5)
    except requests.RequestException:
        return jsonify({"error": "service_unavailable"}), 503

    if wh.status_code == 409:
        save_order(order_id, user_id, product_id, qty, amount, "FAILED")
        return jsonify({"error": "out_of_stock"}), 409
    if wh.status_code != 200:
        save_order(order_id, user_id, product_id, qty, amount, "FAILED")
        return jsonify({"error": "service_unavailable"}), 503

    try:
        bank = requests.post(f"{BANK_URL}/charge", json={"user": user_id, "amount": amount}, timeout=5)
    except requests.RequestException:
        try:
            requests.post(f"{WAREHOUSE_URL}/release", json={"product": product_id, "qty": qty}, timeout=5)
        except requests.RequestException:
            pass
        save_order(order_id, user_id, product_id, qty, amount, "FAILED")
        return jsonify({"error": "service_unavailable"}), 503

    if bank.status_code == 402:
        try:
            requests.post(f"{WAREHOUSE_URL}/release", json={"product": product_id, "qty": qty}, timeout=5)
        except requests.RequestException:
            pass
        save_order(order_id, user_id, product_id, qty, amount, "FAILED")
        return jsonify({"error": "insufficient_funds"}), 402

    if bank.status_code != 200:
        try:
            requests.post(f"{WAREHOUSE_URL}/release", json={"product": product_id, "qty": qty}, timeout=5)
        except requests.RequestException:
            pass
        save_order(order_id, user_id, product_id, qty, amount, "FAILED")
        return jsonify({"error": "service_unavailable"}), 503

    save_order(order_id, user_id, product_id, qty, amount, "CONFIRMED")
    save_receipt(order_id, user_id, product_id, qty, amount)
    return jsonify({"order_id": order_id, "status": "CONFIRMED"}), 201


def send_prepare(url, tx_id, payload, name):
    try:
        r = requests.post(f"{url}/tx/{tx_id}/prepare", json=payload, timeout=5)
        if r.status_code == 200:
            d = r.json()
            return {"ok": True, "vote": d.get("vote"), "reason": d.get("reason")}
        return {"ok": False, "vote": "ERROR", "reason": f"http_{r.status_code}"}
    except requests.RequestException as e:
        print(f"[shop] tx={tx_id} prepare {name} error: {e}", flush=True)
        return {"ok": False, "vote": "ERROR", "reason": "service_unavailable"}


def order_level2(user_id, product_id, qty):
    tx_id = f"tx-{uuid.uuid4().hex[:8]}"
    amount = PRICES.get(product_id, 1000) * qty

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO orders (order_id, user_id, product_id, qty, amount, status) "
                "VALUES (%s, %s, %s, %s, %s, 'PENDING')",
                (tx_id, user_id, product_id, qty, amount),
            )
            cur.execute(
                "INSERT INTO tx_log (tx_id, state, wh_done, bank_done) VALUES (%s, 'STARTED', 0, 0)",
                (tx_id,),
            )
        conn.commit()
    finally:
        conn.close()

    print(f"[shop] tx={tx_id} STARTED user={user_id} product={product_id} qty={qty}", flush=True)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_wh = pool.submit(send_prepare, WAREHOUSE_URL, tx_id, {"product": product_id, "qty": qty}, "warehouse")
        f_bank = pool.submit(send_prepare, BANK_URL, tx_id, {"user": user_id, "amount": amount}, "bank")
        wh_v = f_wh.result()
        bank_v = f_bank.result()

    print(f"[shop] tx={tx_id} votes: wh={wh_v['vote']}, bank={bank_v['vote']}", flush=True)

    all_yes = wh_v["vote"] == "YES" and bank_v["vote"] == "YES"
    delay = int(os.getenv("DECISION_DELAY", "0"))
    if delay > 0 and all_yes:
        print(f"[shop] tx={tx_id} waiting {delay}s before decision", flush=True)
        time.sleep(delay)

    decision = "COMMIT" if all_yes else "ABORT"
    order_status = "CONFIRMED" if all_yes else "FAILED"

    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE tx_log SET state = %s WHERE tx_id = %s", (decision, tx_id))
            cur.execute("UPDATE orders SET status = %s WHERE order_id = %s", (order_status, tx_id))
        conn.commit()
    finally:
        conn.close()

    print(f"[shop] tx={tx_id} decision={decision} logged", flush=True)

    if all_yes:
        save_receipt(tx_id, user_id, product_id, qty, amount)

    deliver_phase2(tx_id, decision, 0, 0)

    if all_yes:
        return jsonify({"order_id": tx_id, "status": "CONFIRMED"}), 201
    if not wh_v["ok"] or not bank_v["ok"]:
        return jsonify({"error": "service_unavailable"}), 503
    if wh_v["vote"] == "NO":
        return jsonify({"error": "out_of_stock"}), 409
    return jsonify({"error": "insufficient_funds"}), 402


@app.route("/orders", methods=["POST"])
def create_order():
    body = request.get_json(force=True)
    user_id = body["user"]
    product_id = body["product"]
    qty = int(body.get("qty", 1))

    if os.getenv("MODE", "level1").lower() == "level2":
        return order_level2(user_id, product_id, qty)
    return order_level1(user_id, product_id, qty)


@app.route("/orders/<order_id>", methods=["GET"])
def get_order(order_id):
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT order_id, user_id, product_id, qty, status FROM orders WHERE order_id = %s",
                (order_id,),
            )
            row = cur.fetchone()
        if not row:
            return jsonify({"error": "not_found"}), 404
        return jsonify(
            {
                "order_id": row["order_id"],
                "user": row["user_id"],
                "product": row["product_id"],
                "qty": row["qty"],
                "status": row["status"],
            }
        ), 200
    finally:
        conn.close()


@app.route("/state", methods=["GET"])
def get_state():
    stock = {}
    balances = {}
    try:
        r = requests.get(f"{WAREHOUSE_URL}/state", timeout=3)
        if r.status_code == 200:
            stock = r.json().get("stock", {})
    except requests.RequestException:
        stock = {"error": "unavailable"}

    try:
        r = requests.get(f"{BANK_URL}/state", timeout=3)
        if r.status_code == 200:
            balances = r.json().get("balances", {})
    except requests.RequestException:
        balances = {"error": "unavailable"}

    orders = {"CONFIRMED": 0, "FAILED": 0, "PENDING": 0}
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT status, COUNT(*) AS cnt FROM orders GROUP BY status")
            for row in cur.fetchall():
                orders[row["status"]] = row["cnt"]
    finally:
        conn.close()

    return jsonify({"stock": stock, "balances": balances, "orders": orders}), 200


@app.route("/admin/reset", methods=["POST"])
def admin_reset():
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM tx_log")
            cur.execute("DELETE FROM orders")
        conn.commit()
    finally:
        conn.close()

    requests.post(f"{WAREHOUSE_URL}/reset", timeout=5).raise_for_status()
    requests.post(f"{BANK_URL}/reset", timeout=5).raise_for_status()
    print("[shop] system reset done", flush=True)
    return jsonify({"status": "ok"}), 200


@app.route("/admin/tx", methods=["GET"])
def admin_tx():
    conn = get_db()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT tx_id, state, wh_done, bank_done FROM tx_log ORDER BY created_at DESC LIMIT 20")
            rows = cur.fetchall()
    finally:
        conn.close()

    wh_p, bank_p = "unavailable", "unavailable"
    try:
        wh_p = requests.get(f"{WAREHOUSE_URL}/state", timeout=2).json().get("prepared_tx")
    except Exception:
        pass
    try:
        bank_p = requests.get(f"{BANK_URL}/state", timeout=2).json().get("prepared_tx")
    except Exception:
        pass

    return jsonify(
        {
            "mode": os.getenv("MODE", "level1"),
            "decision_delay": int(os.getenv("DECISION_DELAY", "0")),
            "warehouse_prepared_tx": wh_p,
            "bank_prepared_tx": bank_p,
            "tx_log": rows,
        }
    ), 200


if __name__ == "__main__":
    init_db()
    recover()
    threading.Thread(target=retry_worker, daemon=True).start()
    app.run(host="0.0.0.0", port=8080, threaded=True, use_reloader=False)