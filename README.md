# Race data API

An ASP.NET Core 10 service that stores completed laps in SQLite. What happens if two clients submit the same lap at once? A unique constraint on the session and lap number makes the database decide which insert wins. One client receives HTTP 201 with a location. The others receive 409 without overwriting the original time.

## Run locally

Install the .NET 10 SDK and run `dotnet run -- --urls http://127.0.0.1:5080`. The service creates `laps.db` and seeds two synthetic laps. Set `RACE_DB` to use another file.

```sh
curl http://127.0.0.1:5080/api/laps
curl -i -H 'Content-Type: application/json' -d '{"sessionId":"TEST-42","lapNumber":1,"lapTimeMs":81250}' http://127.0.0.1:5080/api/laps
curl 'http://127.0.0.1:5080/api/laps?sessionId=TEST-42'
```

GET `/api/laps/{id}` returns a single lap or 404. GET `/health` reads the lap count from SQLite. Times use integer milliseconds. A lap time needs an actual timing boundary. Do not derive it from the span of telemetry samples.

## Test

Run `dotnet build -c Release` and then `python3 check_api.py` with Python 3.10+. The test starts the compiled service twice against an isolated file, checks input errors and concurrent duplicate writes, then verifies that the submitted lap survives a restart.

This AI-assisted student project is for local use. It has no authentication, pagination or multi-car session model. Use synthetic records only. The original [learning workspace](https://github.com/YukiShinobi/Yukishinobi/pull/1) used an in-memory array.
