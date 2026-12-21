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
            print("Passed persistence, duplicate writes, session filtering and HTTP contracts.")

            assert before["missingRanges"] == [{"first": 2, "last": 2}]
            sessions = call("/api/sessions")[1]
            assert [s["sessionId"] for s in sessions] == ["SYNTHETIC-01", "TEST-42", "TEST-43"]
            assert sessions[0]["untaggedLaps"] == 2
            assert sessions[-1] == dict(sessionId="TEST-43", lapCount=3, firstLap=1,
                                       lastLap=4, bestMs=81000, sourceCount=1, untaggedLaps=0)
            pace = "/api/sessions/TEST-43/pace?length="
            assert call(pace + "2")[1]["best"] == dict(firstLap=3, lastLap=4,
                                                      totalMs=162000, meanMs=81000)
            assert call(pace + "3")[1]["best"] is None
            assert call(pace + "1")[1]["best"]["firstLap"] == 3
            for length in ("0", "501"):
                assert call(pace + length)[0] == 400
            assert call("/api/sessions/UNKNOWN/pace?length=1")[0] == 404
            imports = "/api/imports"
            keyed = dict(batch, sessionId="RETRY", importKey="run.1")
            assert call(imports, dict(keyed, importKey="invalid key"))[0] == 400
            assert call(imports, dict(keyed, laps=rows * 2))[0] == 409
            with ThreadPoolExecutor(3) as pool:
                attempts = list(pool.map(lambda _: call(imports, keyed), range(3)))
            assert sorted(a[0] for a in attempts) == [200, 200, 201]
            original = call("/api/sessions/RETRY")[1]

        with running(db):
            assert call(imports, dict(keyed, laps=rows[::-1]))[:2] == (
                200, dict(imported=0, replayed=True, lapCount=3))
            for update in [dict(source="other"), dict(laps=rows[:-1]),
                           dict(laps=[dict(rows[0], lapTimeMs=1)] + rows[1:])]:
                assert call(imports, keyed | update)[0] == 409
            assert call("/api/sessions/RETRY")[1] == original
            sparse = dict(keyed, sessionId="SPARSE", laps=[
                dict(lapNumber=n, lapTimeMs=2_000_000_000) for n in (5, 6, 2147483647)])
            assert call(imports, sparse)[0] == 201
            assert call("/api/sessions/SPARSE")[1]["missingRanges"] == [dict(first=7, last=2147483646)]
            assert call("/api/sessions/SPARSE/pace?length=2")[1]["best"]["totalMs"] == 4_000_000_000
            pairs = "/api/compare?baseline=TEST-43&candidate="
            empty = call(pairs + "SPARSE")[1]["matched"]
            assert empty["count"] == 0 and empty["meanDeltaMs"] is empty["totalDeltaMs"] is None
            mixed = dict(batch, sessionId="MIX", laps=[
                dict(lapNumber=n, lapTimeMs=t) for n,t in [(1,81250),(2,1),(3,81000),(4,80960)]])
            assert call(imports, mixed)[0] == 201
            assert call(pairs + "MIX")[1]["matched"] == dict(
                count=3, candidateFaster=1, tied=1, baselineFaster=1, meanDeltaMs=-10, totalDeltaMs=-30)
            print("Passed keyed retries, catalog, sparse intervals, rolling pace and paired statistics.")

            preview = imports + "/preview"
            receipt = "/api/sessions/RETRY/receipt?importKey="
            snapshot = call("/health")[1]
            assert call(receipt + "missing")[0] == 404
            copy = call(receipt + "run.1")[1]
            assert copy == dict(keyed, laps=sorted(rows, key=lambda row: row["lapNumber"]))
            assert call(preview, copy)[1]["action"] == "replay"
            assert call(imports, copy)[1]["replayed"]
            assert call(preview, dict(copy, source="another"))[1]["action"] == "keyConflict"
            assert call(preview, dict(copy, laps=[]))[0] == 400
            assert call(preview, dict(copy, sessionId="FRESH"))[1]["action"] == "insert"
            assert call("/api/sessions/FRESH/receipt?importKey=run.1")[0] == 404
            probe = dict(batch, laps=rows + [rows[0], dict(lapNumber=5, lapTimeMs=70000)])
            result = call(preview, probe)[1]
            assert result["action"] == "conflict"
            assert [r["status"] for r in result["laps"]] == ["identical","identical","duplicateInput","new"]
            assert result["laps"][-1]["storedMs"] is None
            conflict = call(preview, dict(batch, source="other", laps=[
                dict(rows[0],lapTimeMs=10), rows[1]]))[1]["laps"]
            assert [r["status"] for r in conflict] == ["sourceConflict","timeConflict"]
            assert conflict[1]["storedMs"] == 81000 and conflict[1]["storedSource"] == "synthetic:v1"
            assert call("/health")[1] == snapshot

            windows = "/api/compare/windows?baseline=TEST-43&candidate=MIX&length="
            two = call(windows + "2")[1]
            assert two["count"] == 1
            assert two["lowest"] == two["highest"] == dict(firstLap=3, lastLap=4,
                baselineMs=162000, candidateMs=161960, deltaMs=-40)
            one = call(windows + "1")[1]
            assert one["lowest"]["deltaMs"] == -40 and one["highest"]["deltaMs"] == 10
            assert call(windows + "3")[1]["lowest"] is None
            assert call(windows.replace("MIX","SPARSE")+"1")[1]["count"] == 0
            assert call(windows.replace("MIX","MISSING")+"1")[0] == 404
            assert call(windows + "501")[0] == 400
            same = windows.replace("TEST-43","SPARSE").replace("MIX","SPARSE")
            assert call(same + "2")[1]["lowest"]["baselineMs"] == 4_000_000_000
            assert call(same + "1")[1]["highest"]["firstLap"] == 5
            print("Passed read-only import preview, receipt recovery and matched windows.")
