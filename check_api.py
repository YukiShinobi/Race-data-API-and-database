"""Start two successive processes against the same temporary SQLite database."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
import json
import os
import socket
import subprocess
import tempfile
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


def call(path, body=None):
    req = Request(base + path, None if body is None else json.dumps(body).encode(),
                  headers={"Content-Type": "application/json"})
    try:
        res = urlopen(req, timeout=5)
    except HTTPError as exc:
        res = exc
    with res:
        return res.status, json.loads(res.read() or b'null'), res.headers.get("Location")


@contextmanager
def running(database):
    api = subprocess.Popen(["dotnet", "bin/Release/net10.0/RaceData.Api.dll", "--urls", base],
                           env={**os.environ, "RACE_DB": str(database)})
    try:
        for _ in range(200):
            if api.poll() is not None:
                raise RuntimeError("API exited before becoming ready")
            try:
                if call("/health")[0] == 200:
                    break
            except URLError:
                pass
            time.sleep(0.1)
        else:
            raise TimeoutError("API did not start in time")
        yield
    finally:
        api.terminate()
        api.wait(timeout=10)


if __name__ == "__main__":
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = "http://127.0.0.1:" + str(sock.getsockname()[1])
    with tempfile.TemporaryDirectory() as temp:
        db = Path(temp) / "check.db"
        with running(db):
            assert call("/health")[1] == {"status": "ok", "lapCount": 2}
            assert call("/api/laps/1")[1]["lapTimeMs"] == 90123
            assert call("/api/laps/999")[0] == 404
            path = "/api/laps"
            lap = {"sessionId": "TEST-42", "lapNumber": 1, "lapTimeMs": 81250}
            for change in ({"sessionId": ""}, {"sessionId": "two words"}, {"sessionId": None},
                           {"lapNumber": 0}, {"lapTimeMs": -1}):
                assert call(path, lap | change)[0] == 400
            with ThreadPoolExecutor(4) as pool:
                results = list(pool.map(lambda _: call(path, lap), range(4)))
            assert sorted(r[0] for r in results) == [201, 409, 409, 409]
            _, created, location = next(r for r in results if r[0] == 201)
            assert location == f"/api/laps/{created['id']}"
            assert call(location)[1] == created == lap | {"id": created["id"]}
            rows = [{"lapNumber": n, "lapTimeMs": t} for n,t in [(4, 81000), (1, 81240), (3, 81000)]]
            batch = {"sessionId": "TEST-43", "source": "synthetic:v1", "laps": rows}
            for change in ({"laps": []}, {"laps": [None]}, {"laps": rows * 167},
                           {"source": "bad tag"}, {"sessionId": "bad/"}, {"laps": rows + [{}]}):
                assert call("/api/imports", batch | change)[0] == 400
            assert call("/api/imports", batch | {"laps": rows * 2})[0] == 409
            assert call("/api/imports", batch | {"sessionId": "TEST-42"})[0] == 409
            assert len(call(path)[1]) == 3
            assert call("/api/imports", batch) == (201, {"imported":3}, "/api/sessions/TEST-43")
            before = call("/api/sessions/TEST-43")[1]
            assert before["bestMs"] == 81000 and before["meanMs"] == 81080
            assert before["missingBetween"] == 1
            assert [r["deltaMs"] for r in before["laps"]] == [240,0,0]
            assert all(r["source"] == batch["source"] and r["importedUtc"] for r in before["laps"])
            assert call("/api/sessions/MISSING")[0] == 404
            assert call("/api/sessions/TEST-42")[1]["laps"][0]["source"] is None
        with running(db):
            assert len(call(path)[1]) == 6
            assert call("/api/sessions/TEST-43")[1] == before
            diff = "/api/compare?baseline=TEST-42&candidate="
            assert call(diff + "MISSING")[0] == 404
            result = call(diff + "TEST-43")[1]["laps"]
            assert [r["lapNumber"] for r in result] == [1,3,4]
            assert [r["deltaMs"] for r in result] == [-10,None,None]
            assert result[1]["baselineMs"] is None and result[1]["candidateMs"] == 81000
            assert call(path + "?sessionId=TEST-42")[1] == [created]
            assert call(path + "?sessionId=MISSING")[1] == []
            assert call(path, lap)[0] == 409
            assert call(path + "?limit=0")[0] == 400
            assert len(call(path + "?sessionId=TEST-42&limit=1")[1]) == 1
            assert call(path + "?after=0&limit=1")[1][0]["id"] == 1
            assert call("/api/imports", batch | {"sessionId": "TEST-44", "laps": [rows[0], rows[0]]})[0] == 400
            sources = call("/api/sessions/TEST-43/sources")[1]["sources"]
            assert sources == [{"source": "synthetic:v1", "count": 3,
                                "firstImportedUtc": sources[0]["firstImportedUtc"],
                                "lastImportedUtc": sources[0]["lastImportedUtc"]}]
            print("Passed persistence, duplicate writes, session filtering and HTTP contracts.")
