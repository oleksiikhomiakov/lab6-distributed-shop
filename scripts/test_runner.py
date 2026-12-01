from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import sys
import time
import requests


def send_order(base_url, user, product="p1", qty=1):
    start = time.perf_counter()
    try:
        r = requests.post(
            f"{base_url}/orders",
            json={"user": user, "product": product, "qty": qty},
            timeout=30,
        )
        ms = (time.perf_counter() - start) * 1000
        return user, r.status_code, r.text.strip(), ms
    except Exception as e:
        ms = (time.perf_counter() - start) * 1000
        return user, 0, str(e), ms


def check_state(base_url):
    state = requests.get(f"{base_url}/state", timeout=10).json()
    tx_info = requests.get(f"{base_url}/admin/tx", timeout=10).json()

    stock = state["stock"]["p1"]
    balances = state["balances"]
    orders = state["orders"]
    confirmed = orders.get("CONFIRMED", 0)
    pending = orders.get("PENDING", 0)

    spent = 20 * 1500 - sum(balances.values())
    min_bal = min(balances.values())
    wh_prep = tx_info["warehouse_prepared_tx"]
    bank_prep = tx_info["bank_prepared_tx"]

    print("\nGET /state:")
    print(json.dumps(state, indent=2, ensure_ascii=False))

    checks = [
        ("stock >= 0", stock >= 0, f"stock={stock}"),
        ("confirmed + stock == 10", confirmed + stock == 10, f"{confirmed}+{stock}={confirmed + stock}"),
        ("min_balance >= 0", min_bal >= 0, f"min={min_bal}"),
        ("spent == confirmed * 1000", spent == confirmed * 1000, f"spent={spent}, expected={confirmed * 1000}"),
        ("pending == 0", pending == 0, f"pending={pending}"),
        ("prepared == 0", wh_prep == 0 and bank_prep == 0, f"wh={wh_prep}, bank={bank_prep}"),
    ]

    print("\nChecks:")
    for name, ok, info in checks:
        print(f"  [{'OK' if ok else 'FAIL'}] {name} ({info})")


def test_sale(base_url):
    requests.post(f"{base_url}/admin/reset", timeout=10).raise_for_status()
    users = [f"u{i}" for i in range(1, 21)]

    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=20) as pool:
        results = list(pool.map(lambda u: send_order(base_url, u), users))
    total = time.perf_counter() - t0

    codes = Counter(r[1] for r in results)
    avg_ms = sum(r[3] for r in results) / len(results)

    for user, code, body, ms in sorted(results, key=lambda x: int(x[0][1:])):
        print(f"{user:>3} | {code} | {ms:6.1f} ms | {body}")

    print(f"\nStatus codes: {dict(codes)}")
    print(f"Total time: {total:.3f} s | Avg per order: {avg_ms:.1f} ms")
    check_state(base_url)


def test_double(base_url):
    requests.post(f"{base_url}/admin/reset", timeout=10).raise_for_status()
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: send_order(base_url, "u1"), range(2)))

    for i, (user, code, body, ms) in enumerate(results, 1):
        print(f"req #{i} ({user}) | {code} | {ms:.1f} ms | {body}")

    check_state(base_url)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("Usage: python test_runner.py <sale|double|check> http://<ip>:8080")
        sys.exit(1)

    mode = sys.argv[1]
    url = sys.argv[2].rstrip("/")

    if mode == "sale":
        test_sale(url)
    elif mode == "double":
        test_double(url)
    elif mode == "check":
        check_state(url)
    else:
        print(f"Unknown mode: {mode}")
        sys.exit(1)