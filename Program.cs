using Microsoft.Data.Sqlite;
using System.Text.RegularExpressions;

var builder = WebApplication.CreateBuilder(args);
var source = builder.Configuration["RACE_DB"] ?? "laps.db";
var connectionString = new SqliteConnectionStringBuilder { DataSource = source }.ToString();
var app = builder.Build();

SqliteConnection Open()
{
    var db = new SqliteConnection(connectionString);
    db.Open();
    using var pragmas = db.CreateCommand();
    pragmas.CommandText = "PRAGMA busy_timeout = 5000; PRAGMA journal_mode = WAL;";
    pragmas.ExecuteNonQuery();
    return db;
}

using (var db = Open())
using (var setup = db.CreateCommand())
{
    setup.CommandText = """
        CREATE TABLE IF NOT EXISTS laps (
            id INTEGER PRIMARY KEY,
            session_id TEXT NOT NULL,
            lap_number INTEGER NOT NULL CHECK(lap_number > 0),
            lap_time_ms INTEGER NOT NULL CHECK(lap_time_ms > 0),
            UNIQUE(session_id, lap_number)
        );
        CREATE TABLE IF NOT EXISTS lap_sources (
            lap_id INTEGER PRIMARY KEY REFERENCES laps(id),
            source TEXT NOT NULL,
            imported_utc TEXT NOT NULL
        );
        INSERT OR IGNORE INTO laps(session_id, lap_number, lap_time_ms)
        VALUES ('SYNTHETIC-01', 1, 90123), ('SYNTHETIC-01', 2, 89500);
        """;
    setup.ExecuteNonQuery();
}

static Lap ReadLap(SqliteDataReader row) =>
    new(row.GetInt64(0), row.GetString(1), row.GetInt32(2), row.GetInt32(3));

app.MapGet("/health", () =>
{
    using var db = Open();
    using var command = db.CreateCommand();
    command.CommandText = "SELECT count(*) FROM laps";
    return Results.Ok(new { status = "ok", lapCount = (long)command.ExecuteScalar()! });
});

app.MapGet("/api/laps", IResult (string? sessionId, int? after, int? limit) =>
{
    if (after is < 0 || limit is <= 0 or > 500)
        return Results.BadRequest(new { error = "after must be non-negative and limit must be 1–500." });
    using var db = Open();
    using var query = db.CreateCommand();
    query.CommandText = """
        SELECT id, session_id, lap_number, lap_time_ms FROM laps
        WHERE ($session IS NULL OR session_id = $session) AND ($after IS NULL OR id > $after)
        ORDER BY id LIMIT $limit
        """;
    query.Parameters.AddWithValue("$session", (object?)sessionId ?? DBNull.Value);
    query.Parameters.AddWithValue("$after", (object?)after ?? DBNull.Value);
    query.Parameters.AddWithValue("$limit", limit ?? 500);
    using var rows = query.ExecuteReader();
    var laps = new List<Lap>();
    while (rows.Read()) laps.Add(ReadLap(rows));
    return Results.Ok(laps);
});

app.MapGet("/api/laps/{id:long}", IResult (long id) =>
{
    using var db = Open();
    using var query = db.CreateCommand();
    query.CommandText = "SELECT id, session_id, lap_number, lap_time_ms FROM laps WHERE id = $id";
    query.Parameters.AddWithValue("$id", id);
    using var rows = query.ExecuteReader();
    return rows.Read() ? Results.Ok(ReadLap(rows)) : Results.NotFound();
});

app.MapPost("/api/laps", IResult (NewLap input) =>
{
    if (input.SessionId is null || !Regex.IsMatch(input.SessionId, @"\A[A-Za-z0-9_-]{1,48}\z")
        || input.LapNumber <= 0 || input.LapTimeMs <= 0)
        return Results.BadRequest(new { error = "Use a 1–48 character session ID (letters, digits, _ or -), a positive lap number and positive integer milliseconds." });

    using var db = Open();
    using var insert = db.CreateCommand();
    insert.CommandText = """
        INSERT INTO laps(session_id, lap_number, lap_time_ms) VALUES ($session, $lap, $time)
        ON CONFLICT(session_id, lap_number) DO NOTHING RETURNING id
        """;
    insert.Parameters.AddWithValue("$session", input.SessionId);
    insert.Parameters.AddWithValue("$lap", input.LapNumber);
    insert.Parameters.AddWithValue("$time", input.LapTimeMs);
    if (insert.ExecuteScalar() is not long id)
        return Results.Conflict(new { error = "Lap already exists in this session." });
    return Results.Created($"/api/laps/{id}", new Lap(id, input.SessionId, input.LapNumber, input.LapTimeMs));
});

app.MapPost("/api/imports", IResult (LapBatch batch) =>
{
    if (batch.SessionId is null || !Regex.IsMatch(batch.SessionId, @"\A[A-Za-z0-9_-]{1,48}\z")
        || batch.Source is null || !Regex.IsMatch(batch.Source, @"\A[A-Za-z0-9_.:-]{1,128}\z")
        || batch.Laps is not { Length: >= 1 and <= 500 }
        || batch.Laps.Any(row => row is not { LapNumber: > 0, LapTimeMs: > 0 }))
        return Results.BadRequest(new { error = "Provide a session ID, source tag and 1–500 positive lap numbers and times in ms." });
    if (batch.Laps.Select(row => row.LapNumber).Distinct().Count() != batch.Laps.Length)
        return Results.BadRequest(new { error = "Each lap number may occur only once in an import batch." });

    using var db = Open();
    using var tx = db.BeginTransaction();
    using var insert = db.CreateCommand();
    insert.Transaction = tx;
    insert.CommandText = """
        INSERT INTO laps(session_id, lap_number, lap_time_ms) VALUES ($session, $lap, $time)
        ON CONFLICT(session_id, lap_number) DO NOTHING RETURNING id
        """;
    insert.Parameters.AddWithValue("$session", batch.SessionId);
    var number = insert.Parameters.Add("$lap", SqliteType.Integer);
    var duration = insert.Parameters.Add("$time", SqliteType.Integer);
    using var tag = db.CreateCommand();
    tag.Transaction = tx;
    tag.CommandText = "INSERT INTO lap_sources(lap_id, source, imported_utc) VALUES ($id, $source, $utc)";
    tag.Parameters.AddWithValue("$source", batch.Source);
    tag.Parameters.AddWithValue("$utc", DateTimeOffset.UtcNow.ToString("O"));
    var key = tag.Parameters.Add("$id", SqliteType.Integer);
    foreach (var row in batch.Laps)
    {
        number.Value = row.LapNumber;
        duration.Value = row.LapTimeMs;
        if (insert.ExecuteScalar() is not long id)
        {
            tx.Rollback();
            return Results.Conflict(new { error = "Duplicate lap. No rows imported.", row.LapNumber });
        }
        key.Value = id;
        tag.ExecuteNonQuery();
    }
    tx.Commit();
    return Results.Created($"/api/sessions/{batch.SessionId}", new { imported = batch.Laps.Length });
});

app.MapGet("/api/sessions/{sessionId}", IResult (string sessionId) =>
{
    using var db = Open();
    using var query = db.CreateCommand();
    query.CommandText = """
        SELECT l.lap_number, l.lap_time_ms, s.source, s.imported_utc
        FROM laps l LEFT JOIN lap_sources s ON s.lap_id = l.id
        WHERE l.session_id = $session ORDER BY l.lap_number
        """;
    query.Parameters.AddWithValue("$session", sessionId);
    using var rows = query.ExecuteReader();
    var laps = new List<TimedLap>();
    while (rows.Read())
        laps.Add(new(rows.GetInt32(0), rows.GetInt32(1),
            rows.IsDBNull(2) ? null : rows.GetString(2), rows.IsDBNull(3) ? null : rows.GetString(3)));
    if (laps.Count == 0) return Results.NotFound();
    var bestMs = laps.Min(l => l.LapTimeMs);
    return Results.Ok(new {
        sessionId, bestMs, meanMs = laps.Average(l => l.LapTimeMs),
        missingBetween = laps[^1].LapNumber - laps[0].LapNumber + 1 - laps.Count,
        laps = laps.Select(l => new {
            l.LapNumber, l.LapTimeMs, deltaMs = l.LapTimeMs - bestMs, l.Source, l.ImportedUtc
        })
    });
});

app.MapGet("/api/sessions/{sessionId}/sources", IResult (string sessionId) =>
{
    using var db = Open();
    using var query = db.CreateCommand();
    query.CommandText = """
        SELECT COALESCE(s.source, '(unknown)') AS source, COUNT(*) AS count,
               MIN(s.imported_utc) AS firstImportedUtc, MAX(s.imported_utc) AS lastImportedUtc
        FROM laps l LEFT JOIN lap_sources s ON s.lap_id = l.id
        WHERE l.session_id = $session GROUP BY COALESCE(s.source, '(unknown)') ORDER BY source
        """;
    query.Parameters.AddWithValue("$session", sessionId);
    using var rows = query.ExecuteReader();
    var sources = new List<object>();
    while (rows.Read())
        sources.Add(new { source = rows.GetString(0), count = rows.GetInt64(1),
            firstImportedUtc = rows.IsDBNull(2) ? null : rows.GetString(2),
            lastImportedUtc = rows.IsDBNull(3) ? null : rows.GetString(3) });
    return sources.Count == 0 ? Results.NotFound() : Results.Ok(new { sessionId, sources });
});

app.MapGet("/api/compare", IResult (string baseline, string candidate) =>
{
    using var db = Open();
    using var query = db.CreateCommand();
    query.CommandText = """
        SELECT lap_number,
            MAX(CASE WHEN session_id = $a THEN lap_time_ms END),
            MAX(CASE WHEN session_id = $b THEN lap_time_ms END)
        FROM laps WHERE session_id IN ($a, $b)
        GROUP BY lap_number ORDER BY lap_number
        """;
    query.Parameters.AddWithValue("$a", baseline);
    query.Parameters.AddWithValue("$b", candidate);
    using var rows = query.ExecuteReader();
    var laps = new List<Comparison>();
    while (rows.Read())
    {
        int? a = rows.IsDBNull(1) ? null : rows.GetInt32(1);
        int? b = rows.IsDBNull(2) ? null : rows.GetInt32(2);
        laps.Add(new(rows.GetInt32(0), a, b, b - a));
    }
    if (!laps.Any(l => l.BaselineMs.HasValue) || !laps.Any(l => l.CandidateMs.HasValue))
        return Results.NotFound();
    return Results.Ok(new { baseline, candidate, laps });
});
app.Run();

record Lap(long Id, string SessionId, int LapNumber, int LapTimeMs);
record NewLap(string? SessionId, int LapNumber, int LapTimeMs);

record LapBatch(string? SessionId, string? Source, Timing[]? Laps);
record Timing(int LapNumber, int LapTimeMs);
record TimedLap(int LapNumber, int LapTimeMs, string? Source, string? ImportedUtc);
record Comparison(int LapNumber, int? BaselineMs, int? CandidateMs, int? DeltaMs);
