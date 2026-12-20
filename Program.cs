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

app.MapGet("/api/laps", (string? sessionId) =>
{
    using var db = Open();
    using var query = db.CreateCommand();
    query.CommandText = """
        SELECT id, session_id, lap_number, lap_time_ms FROM laps
        WHERE ($session IS NULL OR session_id = $session)
        ORDER BY session_id, lap_number
        """;
    query.Parameters.AddWithValue("$session", (object?)sessionId ?? DBNull.Value);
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
app.Run();

record Lap(long Id, string SessionId, int LapNumber, int LapTimeMs);
record NewLap(string? SessionId, int LapNumber, int LapTimeMs);
