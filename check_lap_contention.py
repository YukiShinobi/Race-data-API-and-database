"""Stress duplicate writes across isolated synthetic sessions via the real HTTP API."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import socket
import tempfile
import check_api


if __name__ == "__main__":
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        check_api.base = "http://127.0.0.1:" + str(sock.getsockname()[1])
    with tempfile.TemporaryDirectory() as temp:
        with check_api.running(Path(temp) / "test.db"):
            with ThreadPoolExecutor(8) as workers:
                for round_no in range(20):
                    lap = {"sessionId": f"LOCK-{round_no}", "lapNumber": 1,
                           "lapTimeMs": 81000}
                    results = list(workers.map(
                        lambda n: check_api.call("/api/laps", lap | {"lapTimeMs": 81000+n}),
                        range(8)))
                    assert sorted(row[0] for row in results) == [201] + [409]*7, results
                    winner = next(row for row in results if row[0] == 201)
                    assert check_api.call(winner[2])[1] == winner[1]
                    assert check_api.call("/api/laps?sessionId=" + lap["sessionId"])[1] == [winner[1]]
            assert check_api.call("/health")[1]["lapCount"] == 22
    print("Passed 20 groups of eight concurrent duplicate lap submissions.")
