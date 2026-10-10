using System.Globalization;
using Microsoft.Data.Sqlite;
using Oversee.Core.Activity;
using Oversee.Core.Capture;
using Oversee.Core.Time;

namespace Oversee.Core.Spool;

/// <summary>
/// The queue of captures and intervals waiting on the workstation.
/// </summary>
/// <remarks>
/// Everything the agent observes is written here before any network call, and
/// removed only once the server has accepted it. That ordering is the whole
/// design: a laptop closed mid-upload, a VPN that drops, a process killed by
/// an installer — none of them should lose a minute of somebody's day, because
/// the gap it leaves is indistinguishable from the agent having been switched
/// off.
///
/// Two stores in one, deliberately. The database holds the metadata and the
/// filesystem holds the images, because a few hundred megabytes of screenshots
/// in SQLite blobs makes the database the bottleneck and makes every query
/// drag image bytes through memory
/// (<c>specs/design.md</c> §2, "storing images as DB BLOBs").
///
/// The write order is file, then row, then commit, and never the reverse. A
/// file with no row is recoverable waste that the sweeper clears; a row
/// pointing at a missing file is a capture the uploader will try forever and
/// never send. The same reasoning the server uses for its blob store.
///
/// SQLite rather than a database server, permanently. This runs on an
/// employee's laptop: an embedded library in one file with no service to
/// install, patch or start is the right answer, and a database server is not
/// an option at all. That is a different decision from the server's own
/// database, which moves to PostgreSQL (<c>specs/plan.md</c> V16a).
///
/// Not thread-safe for writes. One capture worker owns the writing; readers
/// may run concurrently because WAL allows it.
/// </remarks>
public sealed class SpoolStore : IDisposable
{
    private const string VersionKey = "schema_version";

    private readonly string _databasePath;
    private readonly string _imageDirectory;
    private readonly IClock _clock;
    private readonly SqliteConnection _connection;
    private readonly Durability _durability;

    /// <param name="directory">
    /// Where the spool lives. Created if absent. Should be somewhere only the
    /// agent's account can read: these are screenshots.
    /// </param>
    /// <param name="clock">The agent's clock.</param>
    /// <param name="durability">
    /// How hard SQLite works to survive losing power. Full unless a test says
    /// otherwise; see <see cref="Durability"/>.
    /// </param>
    public SpoolStore(
        string directory,
        IClock clock,
        Durability durability = Durability.Full)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(directory);
        ArgumentNullException.ThrowIfNull(clock);

        _durability = durability;
        _clock = clock;
        _imageDirectory = Path.Combine(directory, "images");
        _databasePath = Path.Combine(directory, "spool.db");

        Directory.CreateDirectory(_imageDirectory);

        _connection = new SqliteConnection(new SqliteConnectionStringBuilder
        {
            DataSource = _databasePath,
            Mode = SqliteOpenMode.ReadWriteCreate,
            Cache = SqliteCacheMode.Private,
        }.ToString());

        _connection.Open();
        Configure();
        EnsureSchema();
    }

    /// <summary>Where the images are kept, for diagnostics and the sweeper.</summary>
    public string ImageDirectory => _imageDirectory;

    // ---- writing ---------------------------------------------------------

    /// <summary>
    /// Queue one display's screenshot. Returns the row as stored.
    /// </summary>
    /// <remarks>
    /// Idempotent on the group and display: queuing the same capture twice
    /// leaves one row and one file, which is what makes a crash between
    /// writing the image and committing the row recoverable by simply trying
    /// again.
    /// </remarks>
    public SpooledCapture Add(
        Guid groupId,
        int displayIndex,
        EncodedImage image,
        DateTimeOffset capturedAt,
        string reason,
        string deviceTimezone,
        int displayCount = 1,
        bool isForegroundDisplay = true,
        string foregroundProcess = "",
        string foregroundTitle = "")
    {
        ArgumentNullException.ThrowIfNull(image);

        // The file first. A file with no row is waste the sweeper collects; a
        // row with no file is a capture the uploader retries forever.
        var fileName = $"{groupId:N}-{displayIndex}.{image.Format}";
        var path = Path.Combine(_imageDirectory, fileName);
        File.WriteAllBytes(path, image.Bytes);

        var queuedAt = _clock.UtcNow;

        try
        {
            using var command = _connection.CreateCommand();
            command.CommandText = """
                INSERT INTO capture (
                    group_id, display_index, captured_at_utc, device_timezone, reason,
                    suppressed, display_count, is_foreground_display, fg_process, fg_title,
                    file_name, byte_size, sha256, state, attempts, queued_at_utc)
                VALUES (
                    $group, $display, $captured, $tz, $reason,
                    NULL, $count, $isForeground, $process, $title,
                    $file, $bytes, $sha, $state, 0, $queued)
                ON CONFLICT (group_id, display_index) DO NOTHING;
                """;

            command.Parameters.AddWithValue("$group", groupId.ToString());
            command.Parameters.AddWithValue("$display", displayIndex);
            command.Parameters.AddWithValue("$captured", Stamp(capturedAt));
            command.Parameters.AddWithValue("$tz", deviceTimezone);
            command.Parameters.AddWithValue("$reason", reason);
            command.Parameters.AddWithValue("$count", displayCount);
            command.Parameters.AddWithValue("$isForeground", isForegroundDisplay ? 1 : 0);
            command.Parameters.AddWithValue("$process", foregroundProcess);
            command.Parameters.AddWithValue("$title", foregroundTitle);
            command.Parameters.AddWithValue("$file", fileName);
            command.Parameters.AddWithValue("$bytes", image.ByteSize);
            command.Parameters.AddWithValue("$sha", image.Sha256);
            command.Parameters.AddWithValue("$state", (int)SpoolState.Pending);
            command.Parameters.AddWithValue("$queued", Stamp(queuedAt));
            command.ExecuteNonQuery();
        }
        catch
        {
            // The row did not land, so the file is now orphaned. Removing it
            // here keeps the failure from costing disk space forever.
            TryDelete(path);
            throw;
        }

        return Capture(groupId, displayIndex)
            ?? throw new InvalidOperationException(
                "A capture was inserted but could not be read back.");
    }

    /// <summary>
    /// Queue a moment that was deliberately not captured.
    /// </summary>
    /// <remarks>
    /// Spooled like any other capture, because a suppressed moment is still a
    /// row the server needs: without it the timeline shows a hole, and a
    /// reviewer cannot tell a privacy rule from a broken agent.
    /// </remarks>
    public SpooledCapture AddSuppressed(
        Guid groupId,
        DateTimeOffset capturedAt,
        string reason,
        string suppressed,
        string deviceTimezone,
        string foregroundProcess = "")
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(suppressed);

        using var command = _connection.CreateCommand();
        command.CommandText = """
            INSERT INTO capture (
                group_id, display_index, captured_at_utc, device_timezone, reason,
                suppressed, display_count, is_foreground_display, fg_process, fg_title,
                file_name, byte_size, sha256, state, attempts, queued_at_utc)
            VALUES (
                $group, 0, $captured, $tz, $reason,
                $suppressed, 1, 1, $process, '',
                NULL, 0, NULL, $state, 0, $queued)
            ON CONFLICT (group_id, display_index) DO NOTHING;
            """;

        command.Parameters.AddWithValue("$group", groupId.ToString());
        command.Parameters.AddWithValue("$captured", Stamp(capturedAt));
        command.Parameters.AddWithValue("$tz", deviceTimezone);
        command.Parameters.AddWithValue("$reason", reason);
        command.Parameters.AddWithValue("$suppressed", suppressed);
        command.Parameters.AddWithValue("$process", foregroundProcess);
        command.Parameters.AddWithValue("$state", (int)SpoolState.Pending);
        command.Parameters.AddWithValue("$queued", Stamp(_clock.UtcNow));
        command.ExecuteNonQuery();

        return Capture(groupId, 0)
            ?? throw new InvalidOperationException(
                "A suppressed capture was inserted but could not be read back.");
    }

    /// <summary>Queue observed intervals. Idempotent on the interval id.</summary>
    public int Add(IEnumerable<ObservedInterval> intervals)
    {
        ArgumentNullException.ThrowIfNull(intervals);

        using var transaction = _connection.BeginTransaction();
        var added = 0;

        foreach (var interval in intervals)
        {
            using var command = _connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText = """
                INSERT INTO interval (
                    client_interval_id, kind, started_at_utc, ended_at_utc,
                    device_timezone, fg_process, fg_title, state, attempts)
                VALUES ($id, $kind, $started, $ended, $tz, $process, $title, $state, 0)
                ON CONFLICT (client_interval_id) DO NOTHING;
                """;

            command.Parameters.AddWithValue("$id", interval.ClientIntervalId.ToString());
            command.Parameters.AddWithValue("$kind", (int)interval.Kind);
            command.Parameters.AddWithValue("$started", Stamp(interval.StartedAt));
            command.Parameters.AddWithValue("$ended", Stamp(interval.EndedAt));
            command.Parameters.AddWithValue("$tz", "UTC");
            command.Parameters.AddWithValue("$process", interval.ForegroundProcess);
            command.Parameters.AddWithValue("$title", interval.ForegroundTitle);
            command.Parameters.AddWithValue("$state", (int)SpoolState.Pending);
            added += command.ExecuteNonQuery();
        }

        transaction.Commit();
        return added;
    }

    // ---- reading ---------------------------------------------------------

    /// <summary>
    /// Captures due to be sent, oldest first.
    /// </summary>
    /// <remarks>
    /// Oldest first so a backlog drains in the order it happened, which is
    /// what makes a reviewer's timeline fill in rather than appear scattered.
    /// A row whose backoff has not expired is not due.
    /// </remarks>
    public IReadOnlyList<SpooledCapture> DueCaptures(int limit = 50)
    {
        using var command = _connection.CreateCommand();
        command.CommandText = """
            SELECT * FROM capture
            WHERE state = $pending
              AND (next_attempt_at_utc IS NULL OR next_attempt_at_utc <= $now)
            ORDER BY captured_at_utc, display_index
            LIMIT $limit;
            """;
        command.Parameters.AddWithValue("$pending", (int)SpoolState.Pending);
        command.Parameters.AddWithValue("$now", Stamp(_clock.UtcNow));
        command.Parameters.AddWithValue("$limit", limit);

        using var reader = command.ExecuteReader();
        var captures = new List<SpooledCapture>();
        while (reader.Read())
        {
            captures.Add(ReadCapture(reader));
        }

        return captures;
    }

    /// <summary>Intervals due to be sent, oldest first.</summary>
    public IReadOnlyList<SpooledInterval> DueIntervals(int limit = 500)
    {
        using var command = _connection.CreateCommand();
        command.CommandText = """
            SELECT * FROM interval
            WHERE state = $pending
              AND (next_attempt_at_utc IS NULL OR next_attempt_at_utc <= $now)
            ORDER BY started_at_utc
            LIMIT $limit;
            """;
        command.Parameters.AddWithValue("$pending", (int)SpoolState.Pending);
        command.Parameters.AddWithValue("$now", Stamp(_clock.UtcNow));
        command.Parameters.AddWithValue("$limit", limit);

        using var reader = command.ExecuteReader();
        var intervals = new List<SpooledInterval>();
        while (reader.Read())
        {
            intervals.Add(new SpooledInterval(
                new ObservedInterval(
                    Guid.Parse(reader.GetString(reader.GetOrdinal("client_interval_id"))),
                    (IntervalKind)reader.GetInt32(reader.GetOrdinal("kind")),
                    ParseStamp(reader.GetString(reader.GetOrdinal("started_at_utc"))),
                    ParseStamp(reader.GetString(reader.GetOrdinal("ended_at_utc"))),
                    reader.GetString(reader.GetOrdinal("fg_process")),
                    reader.GetString(reader.GetOrdinal("fg_title"))),
                (SpoolState)reader.GetInt32(reader.GetOrdinal("state")),
                reader.GetInt32(reader.GetOrdinal("attempts")),
                reader.IsDBNull(reader.GetOrdinal("next_attempt_at_utc"))
                    ? null
                    : ParseStamp(reader.GetString(reader.GetOrdinal("next_attempt_at_utc")))));
        }

        return intervals;
    }

    /// <summary>One capture, or null if it is not here.</summary>
    public SpooledCapture? Capture(Guid groupId, int displayIndex)
    {
        using var command = _connection.CreateCommand();
        command.CommandText =
            "SELECT * FROM capture WHERE group_id = $group AND display_index = $display;";
        command.Parameters.AddWithValue("$group", groupId.ToString());
        command.Parameters.AddWithValue("$display", displayIndex);

        using var reader = command.ExecuteReader();
        return reader.Read() ? ReadCapture(reader) : null;
    }

    /// <summary>The bytes of a spooled image.</summary>
    /// <exception cref="FileNotFoundException">
    /// The row survived but the file did not. Surfaced rather than swallowed:
    /// it means something outside the agent deleted it, and the uploader
    /// should abandon the row rather than retry forever.
    /// </exception>
    public byte[] ReadImage(SpooledCapture capture)
    {
        ArgumentNullException.ThrowIfNull(capture);
        if (capture.FileName is null)
        {
            throw new InvalidOperationException(
                $"{capture} is a suppressed capture and has no image.");
        }

        return File.ReadAllBytes(Path.Combine(_imageDirectory, capture.FileName));
    }

    /// <summary>How many captures are waiting. Reported in the heartbeat.</summary>
    public int PendingCaptureCount() =>
        Scalar("SELECT COUNT(*) FROM capture WHERE state = $state;", (int)SpoolState.Pending);

    /// <summary>How many intervals are waiting.</summary>
    public int PendingIntervalCount() =>
        Scalar("SELECT COUNT(*) FROM interval WHERE state = $state;", (int)SpoolState.Pending);

    /// <summary>
    /// Bytes of queued images. Reported in the heartbeat, because a rising
    /// number is how a supervisor sees that uploads are failing.
    /// </summary>
    public long PendingByteSize()
    {
        using var command = _connection.CreateCommand();
        command.CommandText =
            "SELECT COALESCE(SUM(byte_size), 0) FROM capture WHERE state = $state;";
        command.Parameters.AddWithValue("$state", (int)SpoolState.Pending);
        return Convert.ToInt64(command.ExecuteScalar(), CultureInfo.InvariantCulture);
    }

    /// <summary>Drops not yet reported to the server, oldest first.</summary>
    public IReadOnlyList<SpoolDrop> UnreportedDrops()
    {
        using var command = _connection.CreateCommand();
        command.CommandText =
            "SELECT * FROM drop_record WHERE reported = 0 ORDER BY id;";

        using var reader = command.ExecuteReader();
        var drops = new List<SpoolDrop>();
        while (reader.Read())
        {
            drops.Add(new SpoolDrop(
                ParseStamp(reader.GetString(reader.GetOrdinal("dropped_at_utc"))),
                reader.GetString(reader.GetOrdinal("reason")),
                reader.GetInt32(reader.GetOrdinal("capture_count")),
                reader.GetInt64(reader.GetOrdinal("bytes_freed")),
                ParseStamp(reader.GetString(reader.GetOrdinal("earliest_captured_at_utc"))),
                ParseStamp(reader.GetString(reader.GetOrdinal("latest_captured_at_utc")))));
        }

        return drops;
    }

    // ---- life cycle ------------------------------------------------------

    /// <summary>
    /// Record that the server accepted a capture, and delete its image.
    /// </summary>
    /// <remarks>
    /// The row is kept briefly rather than removed with the file. A crash
    /// between the server's response and the local delete would otherwise
    /// resend a capture the server already has — harmless, because the server
    /// converges, but it wastes an upload on a connection that may be the
    /// reason for the backlog.
    /// </remarks>
    public void MarkSent(SpooledCapture capture)
    {
        ArgumentNullException.ThrowIfNull(capture);

        Execute(
            "UPDATE capture SET state = $state, last_error = NULL "
            + "WHERE group_id = $group AND display_index = $display;",
            command =>
            {
                command.Parameters.AddWithValue("$state", (int)SpoolState.Sent);
                command.Parameters.AddWithValue("$group", capture.GroupId.ToString());
                command.Parameters.AddWithValue("$display", capture.DisplayIndex);
            });

        if (capture.FileName is not null)
        {
            TryDelete(Path.Combine(_imageDirectory, capture.FileName));
        }
    }

    /// <summary>Record that the server accepted intervals.</summary>
    public void MarkSent(IEnumerable<Guid> intervalIds)
    {
        ArgumentNullException.ThrowIfNull(intervalIds);

        using var transaction = _connection.BeginTransaction();
        foreach (var id in intervalIds)
        {
            using var command = _connection.CreateCommand();
            command.Transaction = transaction;
            command.CommandText =
                "UPDATE interval SET state = $state WHERE client_interval_id = $id;";
            command.Parameters.AddWithValue("$state", (int)SpoolState.Sent);
            command.Parameters.AddWithValue("$id", id.ToString());
            command.ExecuteNonQuery();
        }

        transaction.Commit();
    }

    /// <summary>
    /// Record a failed attempt and when to try again.
    /// </summary>
    public void MarkFailed(SpooledCapture capture, string error, DateTimeOffset retryAt)
    {
        ArgumentNullException.ThrowIfNull(capture);

        Execute(
            "UPDATE capture SET attempts = attempts + 1, last_error = $error, "
            + "next_attempt_at_utc = $retry WHERE group_id = $group AND display_index = $display;",
            command =>
            {
                // Truncated, because a server that returns a page of HTML on
                // error should not be able to fill the spool with it.
                command.Parameters.AddWithValue(
                    "$error", error.Length > 500 ? error[..500] : error);
                command.Parameters.AddWithValue("$retry", Stamp(retryAt));
                command.Parameters.AddWithValue("$group", capture.GroupId.ToString());
                command.Parameters.AddWithValue("$display", capture.DisplayIndex);
            });
    }

    /// <summary>
    /// Give up on a capture the server will never accept, keeping the reason.
    /// </summary>
    /// <remarks>
    /// Kept rather than deleted so the reason survives. A capture that
    /// vanished without explanation is the same problem as a gap in the
    /// timeline: nobody can tell it from the agent having failed silently.
    /// </remarks>
    public void Abandon(SpooledCapture capture, string reason)
    {
        ArgumentNullException.ThrowIfNull(capture);

        Execute(
            "UPDATE capture SET state = $state, last_error = $reason "
            + "WHERE group_id = $group AND display_index = $display;",
            command =>
            {
                command.Parameters.AddWithValue("$state", (int)SpoolState.Abandoned);
                command.Parameters.AddWithValue("$reason", reason);
                command.Parameters.AddWithValue("$group", capture.GroupId.ToString());
                command.Parameters.AddWithValue("$display", capture.DisplayIndex);
            });

        if (capture.FileName is not null)
        {
            TryDelete(Path.Combine(_imageDirectory, capture.FileName));
        }
    }

    /// <summary>Mark drops as told to the server.</summary>
    public void MarkDropsReported() =>
        Execute("UPDATE drop_record SET reported = 1 WHERE reported = 0;", _ => { });

    /// <summary>
    /// Clear rows the server has accepted, and images with no row.
    /// </summary>
    /// <remarks>
    /// Run on startup and periodically. The orphan sweep is what makes "file
    /// first, then row" safe: an image written by a process that died before
    /// committing would otherwise sit on disk forever.
    /// </remarks>
    public SpoolSweep Sweep()
    {
        var rows = Execute(
            "DELETE FROM capture WHERE state = $state;",
            command => command.Parameters.AddWithValue("$state", (int)SpoolState.Sent));

        rows += Execute(
            "DELETE FROM interval WHERE state = $state;",
            command => command.Parameters.AddWithValue("$state", (int)SpoolState.Sent));

        var known = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        using (var command = _connection.CreateCommand())
        {
            command.CommandText = "SELECT file_name FROM capture WHERE file_name IS NOT NULL;";
            using var reader = command.ExecuteReader();
            while (reader.Read())
            {
                known.Add(reader.GetString(0));
            }
        }

        var orphans = 0;
        long bytesFreed = 0;
        foreach (var file in Directory.EnumerateFiles(_imageDirectory))
        {
            if (known.Contains(Path.GetFileName(file)))
            {
                continue;
            }

            try
            {
                bytesFreed += new FileInfo(file).Length;
            }
            catch (IOException)
            {
                // Gone already, or locked. Either way the size is unknown and
                // not worth failing a sweep over.
            }

            if (TryDelete(file))
            {
                orphans++;
            }
        }

        return new SpoolSweep(rows, orphans, bytesFreed);
    }

    // ---- quota -----------------------------------------------------------

    /// <summary>
    /// Destroy the oldest pending captures until the spool fits, recording
    /// what went.
    /// </summary>
    /// <remarks>
    /// Oldest first. A workstation offline for a week cannot keep everything,
    /// and when something has to go it should be the stretch furthest from the
    /// present — the recent past is what a supervisor is most likely to be
    /// looking at, and the oldest captures are the ones a reviewer has had the
    /// longest chance to see.
    ///
    /// Suppressed rows are never destroyed. They carry no image, so they cost
    /// nothing to keep, and each one is an explanation for a moment with no
    /// screenshot. Destroying them would turn an explained absence into an
    /// unexplained one.
    /// </remarks>
    public SpoolDrop? EnforceQuota(long maxBytes)
    {
        ArgumentOutOfRangeException.ThrowIfNegativeOrZero(maxBytes);

        if (PendingByteSize() <= maxBytes)
        {
            return null;
        }

        var destroyed = new List<SpooledCapture>();

        using (var transaction = _connection.BeginTransaction())
        {
            var remaining = PendingByteSize();

            while (remaining > maxBytes)
            {
                var oldest = OldestWithImage(transaction);
                if (oldest is null)
                {
                    // Nothing left that holds bytes. Happens when the cap is
                    // smaller than a single image, and stopping here is right:
                    // deleting the suppressed rows would free nothing and lose
                    // the explanations.
                    break;
                }

                DeleteCapture(transaction, oldest);
                destroyed.Add(oldest);
                remaining -= oldest.ByteSize;
            }

            if (destroyed.Count == 0)
            {
                transaction.Rollback();
                return null;
            }

            var drop = new SpoolDrop(
                _clock.UtcNow,
                SpoolDrop.QuotaExceeded,
                destroyed.Count,
                destroyed.Sum(capture => capture.ByteSize),
                destroyed.Min(capture => capture.CapturedAt),
                destroyed.Max(capture => capture.CapturedAt));

            RecordDrop(transaction, drop);
            transaction.Commit();

            foreach (var capture in destroyed.Where(c => c.FileName is not null))
            {
                TryDelete(Path.Combine(_imageDirectory, capture.FileName!));
            }

            return drop;
        }
    }

    // ---- internals -------------------------------------------------------

    private SpooledCapture? OldestWithImage(SqliteTransaction transaction)
    {
        using var command = _connection.CreateCommand();
        command.Transaction = transaction;
        command.CommandText = """
            SELECT * FROM capture
            WHERE state = $state AND file_name IS NOT NULL
            ORDER BY captured_at_utc, display_index
            LIMIT 1;
            """;
        command.Parameters.AddWithValue("$state", (int)SpoolState.Pending);

        using var reader = command.ExecuteReader();
        return reader.Read() ? ReadCapture(reader) : null;
    }

    private void DeleteCapture(SqliteTransaction transaction, SpooledCapture capture)
    {
        using var command = _connection.CreateCommand();
        command.Transaction = transaction;
        command.CommandText =
            "DELETE FROM capture WHERE group_id = $group AND display_index = $display;";
        command.Parameters.AddWithValue("$group", capture.GroupId.ToString());
        command.Parameters.AddWithValue("$display", capture.DisplayIndex);
        command.ExecuteNonQuery();
    }

    private void RecordDrop(SqliteTransaction transaction, SpoolDrop drop)
    {
        using var command = _connection.CreateCommand();
        command.Transaction = transaction;
        command.CommandText = """
            INSERT INTO drop_record (
                dropped_at_utc, reason, capture_count, bytes_freed,
                earliest_captured_at_utc, latest_captured_at_utc, reported)
            VALUES ($at, $reason, $count, $bytes, $earliest, $latest, 0);
            """;
        command.Parameters.AddWithValue("$at", Stamp(drop.DroppedAt));
        command.Parameters.AddWithValue("$reason", drop.Reason);
        command.Parameters.AddWithValue("$count", drop.CaptureCount);
        command.Parameters.AddWithValue("$bytes", drop.BytesFreed);
        command.Parameters.AddWithValue("$earliest", Stamp(drop.EarliestCapturedAt));
        command.Parameters.AddWithValue("$latest", Stamp(drop.LatestCapturedAt));
        command.ExecuteNonQuery();
    }

    private void Configure()
    {
        foreach (var pragma in SpoolSchema.PragmasFor(_durability))
        {
            using var command = _connection.CreateCommand();
            command.CommandText = pragma;
            command.ExecuteNonQuery();
        }
    }

    private void EnsureSchema()
    {
        using (var command = _connection.CreateCommand())
        {
            command.CommandText = SpoolSchema.Create;
            command.ExecuteNonQuery();
        }

        var stored = StoredVersion();
        if (stored is null)
        {
            Execute(
                "INSERT INTO meta (key, value) VALUES ($key, $value) "
                + "ON CONFLICT (key) DO UPDATE SET value = $value;",
                command =>
                {
                    command.Parameters.AddWithValue("$key", VersionKey);
                    command.Parameters.AddWithValue(
                        "$value",
                        SpoolSchema.Version.ToString(CultureInfo.InvariantCulture));
                });
            return;
        }

        if (stored > SpoolSchema.Version)
        {
            // Refused rather than read. Guessing at a layout this build does
            // not understand is how a queue of somebody's screenshots gets
            // silently discarded.
            throw new SpoolVersionException(
                $"The spool at {_databasePath} was written by a newer agent "
                + $"(schema {stored}, this build understands {SpoolSchema.Version}).");
        }
    }

    private int? StoredVersion()
    {
        using var command = _connection.CreateCommand();
        command.CommandText = "SELECT value FROM meta WHERE key = $key;";
        command.Parameters.AddWithValue("$key", VersionKey);
        var value = command.ExecuteScalar() as string;
        return value is null ? null : int.Parse(value, CultureInfo.InvariantCulture);
    }

    private int Scalar(string sql, int state)
    {
        using var command = _connection.CreateCommand();
        command.CommandText = sql;
        command.Parameters.AddWithValue("$state", state);
        return Convert.ToInt32(command.ExecuteScalar(), CultureInfo.InvariantCulture);
    }

    private int Execute(string sql, Action<SqliteCommand> bind)
    {
        using var command = _connection.CreateCommand();
        command.CommandText = sql;
        bind(command);
        return command.ExecuteNonQuery();
    }

    private static SpooledCapture ReadCapture(SqliteDataReader reader)
    {
        string? NullableString(string column)
        {
            var ordinal = reader.GetOrdinal(column);
            return reader.IsDBNull(ordinal) ? null : reader.GetString(ordinal);
        }

        var next = NullableString("next_attempt_at_utc");

        return new SpooledCapture(
            Guid.Parse(reader.GetString(reader.GetOrdinal("group_id"))),
            reader.GetInt32(reader.GetOrdinal("display_index")),
            ParseStamp(reader.GetString(reader.GetOrdinal("captured_at_utc"))),
            reader.GetString(reader.GetOrdinal("device_timezone")),
            reader.GetString(reader.GetOrdinal("reason")),
            NullableString("suppressed"),
            reader.GetInt32(reader.GetOrdinal("display_count")),
            reader.GetInt32(reader.GetOrdinal("is_foreground_display")) != 0,
            reader.GetString(reader.GetOrdinal("fg_process")),
            reader.GetString(reader.GetOrdinal("fg_title")),
            NullableString("file_name"),
            reader.GetInt64(reader.GetOrdinal("byte_size")),
            NullableString("sha256"),
            (SpoolState)reader.GetInt32(reader.GetOrdinal("state")),
            reader.GetInt32(reader.GetOrdinal("attempts")),
            NullableString("last_error"),
            next is null ? null : ParseStamp(next),
            ParseStamp(reader.GetString(reader.GetOrdinal("queued_at_utc"))));
    }

    /// <summary>
    /// Times are stored as ISO-8601 with an offset, to the microsecond.
    /// </summary>
    /// <remarks>
    /// Text rather than a Unix integer, because the spool is a file an
    /// engineer opens with the sqlite3 command line when a workstation is
    /// misbehaving, and a column full of epoch seconds makes that harder for
    /// no gain. Sortable as text, which is what the due-work queries rely on.
    /// </remarks>
    private static string Stamp(DateTimeOffset at) =>
        at.ToUniversalTime().ToString("o", CultureInfo.InvariantCulture);

    private static DateTimeOffset ParseStamp(string value) =>
        DateTimeOffset.ParseExact(
            value,
            "o",
            CultureInfo.InvariantCulture,
            DateTimeStyles.AssumeUniversal | DateTimeStyles.AdjustToUniversal);

    private static bool TryDelete(string path)
    {
        try
        {
            File.Delete(path);
            return true;
        }
        catch (IOException)
        {
            // Held by a scanner, most likely. The sweeper will get it.
            return false;
        }
        catch (UnauthorizedAccessException)
        {
            return false;
        }
    }

    public void Dispose()
    {
        _connection.Dispose();

        // Releases the native handles the provider pools, so a test that
        // deletes its temporary directory is not blocked by an open file.
        SqliteConnection.ClearPool(_connection);
    }
}

/// <summary>What a sweep removed.</summary>
/// <param name="Rows">Accepted rows cleared.</param>
/// <param name="OrphanFiles">Images with no row, deleted.</param>
/// <param name="BytesFreed">Space those images had taken.</param>
public sealed record SpoolSweep(int Rows, int OrphanFiles, long BytesFreed);

/// <summary>The spool on disk was written by a newer agent.</summary>
public sealed class SpoolVersionException(string message) : Exception(message);
