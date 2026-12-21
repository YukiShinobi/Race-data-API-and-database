# Race data API

[**Open the portfolio demo ↗**](https://yuki-motorsport-lab.vercel.app/) · [Run the API](#run-locally) · [Batch import](#import-completed-laps-and-compare-runs) · [HTTP tests](check_api.py)

The public demo runs entirely in the browser. This API and its database stay local.

![A synthetic batch hits a duplicate lap and leaves the original lap intact](preview.svg)

This ASP.NET Core 10 service stores completed laps in SQLite. What happens if two clients submit the same lap at once? A unique constraint on the session and lap number makes the database decide which insert wins. One client receives HTTP 201 with a location. The others receive 409 without overwriting the original time.

## Run locally

Install the .NET 10 SDK and run `dotnet run -- --urls http://127.0.0.1:5080`. The service creates `laps.db` and seeds two synthetic laps. Set `RACE_DB` to use another file.

```sh
curl http://127.0.0.1:5080/api/laps
curl -i -H 'Content-Type: application/json' -d '{"sessionId":"TEST-42","lapNumber":1,"lapTimeMs":81250}' http://127.0.0.1:5080/api/laps
curl 'http://127.0.0.1:5080/api/laps?sessionId=TEST-42'
```

GET `/api/laps/{id}` returns a single lap or 404. GET `/health` reads the lap count from SQLite. Times use integer milliseconds. A lap time needs an actual timing boundary. Do not derive it from the span of telemetry samples.

## Test

Run `dotnet build -c Release` and then `python3 check_api.py` with Python 3.10+. The test starts the compiled service three times against an isolated file, checks input errors and concurrent duplicate writes, then verifies that the submitted lap survives a restart.

This AI-assisted student project is for local use. It has no authentication, pagination or multi-car session model. Keep private imports local. Use only data you have permission to process. The original [learning workspace](https://github.com/YukiShinobi/Yukishinobi/pull/1) used an in-memory array.

## Import completed laps and compare runs

Use the dashboard converter's batch.json, or try this synthetic input. Use a separate session ID per car. Keep the source manifest beside the original files. Never include account details or access tokens in a source tag.

    curl -i -H 'Content-Type: application/json' -d '{"sessionId":"RUN-B","source":"synthetic:v1","laps":[{"lapNumber":1,"lapTimeMs":90000},{"lapNumber":3,"lapTimeMs":89500}]}' http://127.0.0.1:5080/api/imports
    curl http://127.0.0.1:5080/api/sessions/RUN-B
    curl 'http://127.0.0.1:5080/api/compare?baseline=SYNTHETIC-01&candidate=RUN-B'

| GET endpoint | Result |
| --- | --- |
| `/api/sessions/{sessionId}` | Ordered laps with source, UTC import time, pace and coverage |
| `/api/compare?baseline=A&candidate=B` | Candidate minus baseline by lap number, in ms |

A batch takes 1–500 positive integer timings. Session IDs allow 1–48 ASCII letters, digits, underscores or hyphens. Source tags allow those characters plus dot and colon up to 128 characters. Invalid batches return 400. Duplicate lap numbers anywhere in the batch or session return 409 and roll back every insert. The service adds a separate source table on startup, preserving existing lap IDs.

Session details include each source tag and import time in UTC (null for untagged records), delta from the fastest recorded lap, arithmetic mean including slow laps and the number of missing lap numbers between the first and last. Comparison matches by lap number. Negative delta means the candidate was faster. Unpaired laps stay visible with a null delta. An unknown session returns 404. Compare equivalent sessions only, as conditions and pit laps are unadjusted.

## Review a run

- GET `/api/sessions` lists sessions in ID order with the lap range, count, best time, distinct source count and number of untagged laps. A tag identifies an input, without certifying its accuracy.
- GET `/api/sessions/RUN-B` reports inclusive `missingRanges`. For the example above, only lap 2 is missing. Nothing is inferred outside the observed range.
- GET `/api/sessions/SYNTHETIC-01/pace?length=2` finds the fastest consecutive two laps (179,623 ms). Choose 1–500 laps. Gaps reset the window, ties favour the earliest run and `best` is null if no complete window exists.
- The comparison's `matched` block counts wins and ties and reports mean and total candidate-minus-baseline milliseconds over shared laps only. In the example, only lap 1 counts, so the candidate gains 123 ms. With no matches both deltas are null.

## Retry a batch safely

Add an optional top-level `"importKey":"practice.01"` to the batch before the first POST. Keys use the source tag character and length limits and are scoped to the session. If a response is lost, resend the same key, source and timings in any order. SQLite saves a receipt with the batch. A retry returns 200 with `replayed: true` and zero new rows, preserving timestamps even after restart. A different payload under that key returns 409. Failed transactions leave the key available. Without a key the original duplicate rules apply.

## Check an import before writing

POST the same body to `/api/imports/preview` first. For example, with the dashboard's private batch on disk, run

    curl -H 'Content-Type: application/json' --data-binary @batch.json http://127.0.0.1:5080/api/imports/preview

The response describes a single SQLite snapshot. It reserves nothing. The actual POST still checks for concurrent writes. The action is `insert`, `replay`, `keyConflict` or `conflict`. A saved key takes precedence. Rows describe each requested lap in numeric order, showing any stored milliseconds and source. Repeated input numbers take priority over time conflicts, then source conflicts. Even identical rows conflict without a matching receipt.

GET `/api/sessions/RUN-B/receipt?importKey=practice.01` reconstructs a keyed import in lap order, including its source and key. It excludes later batches. Unknown keys return 404. Treat recovered batches as private just like the originals.

## Find where two runs diverge

GET `/api/compare/windows?baseline=A&candidate=B&length=3` compares every consecutive three-lap stretch recorded by both cars. Choose 1–500 laps. Each missing lap breaks the sequence. The lowest and highest candidate-minus-baseline totals in ms show where the candidate did best and worst relative to the baseline. A positive value always means slower. Ties select the earliest window. When both sessions exist but share no complete window, count is zero and both results are null.
