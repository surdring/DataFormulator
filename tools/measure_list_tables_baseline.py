import time
import statistics
import argparse
from typing import List

import requests
from requests import Session


def measure_once(session: Session, url: str) -> float:
    """Call the given URL once using a shared Session and return elapsed milliseconds."""
    start = time.perf_counter()
    resp = session.get(url)
    end = time.perf_counter()
    elapsed_ms = (end - start) * 1000.0
    print(f"  status={resp.status_code}, elapsed={elapsed_ms:.1f} ms, url={url}")
    return elapsed_ms


def measure_many(session: Session, label: str, url: str, repeats: int) -> None:
    print(f"\n=== {label} ({repeats} runs) ===")
    durations: List[float] = []
    for i in range(repeats):
        print(f"[{i+1}/{repeats}]")
        durations.append(measure_once(session, url))
    if not durations:
        return
    avg = statistics.mean(durations)
    p95 = statistics.quantiles(durations, n=20)[18] if len(durations) >= 5 else max(durations)
    print(f"--> avg: {avg:.1f} ms, min: {min(durations):.1f} ms, max: {max(durations):.1f} ms, p95: {p95:.1f} ms")


def main() -> None:
    parser = argparse.ArgumentParser(description="Measure /api/tables/list-tables performance before/after light mode.")
    parser.add_argument("--base-url", default="http://127.0.0.1:5000", help="Backend base URL, default: http://127.0.0.1:5000")
    parser.add_argument("--path", default="/api/tables/list-tables", help="Endpoint path, default: /api/tables/list-tables")
    parser.add_argument("--repeats", type=int, default=5, help="Number of repetitions per scenario, default: 5")
    args = parser.parse_args()

    base = args.base_url.rstrip("/")
    path = args.path

    url_heavy = f"{base}{path}"
    url_light = f"{base}{path}?light=true"

    print(f"Base URL: {base}")
    print(f"Endpoint: {path}")

    # Use a Session so that cookies (including session_id) are reused between calls
    session = requests.Session()

    # Initialize backend session_id (this is what the frontend normally does via /api/get-session-id)
    init_url = f"{base}/api/get-session-id"
    try:
        print(f"\nInitializing session via {init_url} ...")
        init_resp = session.get(init_url)
        print(f"  init status={init_resp.status_code}, body={init_resp.text[:200]}...")
    except Exception as e:
        print(f"  Failed to initialize session: {e}")

    # Scenario A: non-light (相当于老行为，返回 sample_rows)
    measure_many(session, "Non-light (sample_rows enabled)", url_heavy, args.repeats)

    # Scenario B: light=true（推荐的轻量模式）
    measure_many(session, "Light mode (no sample_rows)", url_light, args.repeats)


if __name__ == "__main__":
    main()
