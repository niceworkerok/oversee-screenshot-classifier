namespace Oversee.Core.Spool;

/// <summary>
/// The spool's database, and the settings that make it durable.
/// </summary>
/// <remarks>
/// Simplified from <c>specs/design.md</c> §7.4, which was written for the
/// chunked-upload design that V1 replaced with a single POST
/// (<c>specs/plan.md</c> §2, conflict 3). Gone with it: upload session
/// identifiers, chunk accounting, and perceptual-hash deduplication. What is
/// left is one row per image, one row per interval, a few key-value settings,
/// and a record of anything the quota destroyed.
/// </remarks>
/// <summary>How hard SQLite works to survive losing power.</summary>
/// <remarks>
/// Public only so a test can choose the relaxed setting; the agent never
/// passes anything but <see cref="Durability.Full"/>, which is also the
/// default, and a test asserts an ordinary spool really is running under it.
/// </remarks>
public enum Durability
{
    /// <summary>fsync on every commit. Survives the machine losing power.</summary>
    Full = 0,

    /// <summary>
    /// Survives the process being killed, but not the machine losing power.
    /// For tests about query behaviour rather than about durability.
    /// </summary>
    Relaxed = 1,
}

internal static class SpoolSchema
{
    /// <summary>
    /// Bumped when the tables change. A spool written by a newer agent is
    /// refused rather than read, because reading a layout this build does not
    /// understand is how a queue of screenshots gets silently discarded.
    /// </summary>
    public const int Version = 1;

    /// <summary>
    /// Settings applied to every connection.
    /// </summary>
    /// <remarks>
    /// <c>journal_mode = WAL</c> so a reader and the writer do not block each
    /// other: the uploader walks the queue while the capture worker appends to
    /// it.
    ///
    /// <c>synchronous = FULL</c> because this is the one place in the agent
    /// where durability is the entire point. FULL makes SQLite fsync on every
    /// commit, which is the difference between surviving a process kill and
    /// surviving the machine losing power. At one capture a minute the cost is
    /// irrelevant; the alternative is a spool that loses the last few minutes
    /// of somebody's day exactly when a crash makes that evidence matter.
    ///
    /// <c>foreign_keys = ON</c> because SQLite ignores them otherwise, which
    /// would quietly turn the interval and drop tables' constraints into
    /// decoration.
    ///
    /// <c>busy_timeout</c> so a brief overlap between the two workers waits
    /// instead of throwing "database is locked".
    /// </remarks>
    /// <summary>How hard SQLite works to survive losing power.</summary>
    /// <remarks>
    /// Configurable for one reason, and it is not a production one: FULL means
    /// an fsync on every commit, and a test suite that creates a spool per test
    /// spends almost all of its time waiting for the disk. Four hundred of the
    /// client suite's four hundred and eighty processor-seconds were fsyncs in
    /// tests that were not about durability at all.
    ///
    /// The agent never passes anything but <see cref="Durability.Full"/>, the
    /// default is Full so a caller that says nothing gets the safe answer, and
    /// a test asserts that an ordinary SpoolStore really is running under it.
    /// </remarks>
    public static string[] PragmasFor(Durability durability) =>
    [
        "PRAGMA journal_mode = WAL;",
        durability == Durability.Full
            ? "PRAGMA synchronous = FULL;"
            : "PRAGMA synchronous = NORMAL;",
        "PRAGMA foreign_keys = ON;",
        "PRAGMA busy_timeout = 5000;",
    ];

    public const string Create = """
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS capture (
            group_id              TEXT    NOT NULL,
            display_index         INTEGER NOT NULL,
            captured_at_utc       TEXT    NOT NULL,
            device_timezone       TEXT    NOT NULL,
            reason                TEXT    NOT NULL,
            suppressed            TEXT,
            display_count         INTEGER NOT NULL,
            is_foreground_display INTEGER NOT NULL,
            fg_process            TEXT    NOT NULL DEFAULT '',
            fg_title              TEXT    NOT NULL DEFAULT '',
            file_name             TEXT,
            byte_size             INTEGER NOT NULL DEFAULT 0,
            sha256                TEXT,
            state                 INTEGER NOT NULL,
            attempts              INTEGER NOT NULL DEFAULT 0,
            last_error            TEXT,
            next_attempt_at_utc   TEXT,
            queued_at_utc         TEXT    NOT NULL,

            PRIMARY KEY (group_id, display_index),

            -- A capture is an image or an explained absence, never both and
            -- never neither. The same rule the server enforces, kept here so a
            -- malformed row cannot be queued and then refused for the rest of
            -- its life.
            CHECK (
                (suppressed IS NULL AND file_name IS NOT NULL AND sha256 IS NOT NULL)
                OR (suppressed IS NOT NULL AND file_name IS NULL)
            )
        );

        -- The uploader's query: what is due, oldest first.
        CREATE INDEX IF NOT EXISTS ix_capture_due
            ON capture (state, next_attempt_at_utc, captured_at_utc);

        -- The quota's query: what to destroy first.
        CREATE INDEX IF NOT EXISTS ix_capture_oldest
            ON capture (state, captured_at_utc);

        CREATE TABLE IF NOT EXISTS interval (
            client_interval_id  TEXT PRIMARY KEY,
            kind                INTEGER NOT NULL,
            started_at_utc      TEXT    NOT NULL,
            ended_at_utc        TEXT    NOT NULL,
            device_timezone     TEXT    NOT NULL,
            fg_process          TEXT    NOT NULL DEFAULT '',
            fg_title            TEXT    NOT NULL DEFAULT '',
            state               INTEGER NOT NULL,
            attempts            INTEGER NOT NULL DEFAULT 0,
            next_attempt_at_utc TEXT,

            -- The same shape rule the server applies. An interval that ends
            -- before it starts is not a measurement.
            CHECK (ended_at_utc > started_at_utc)
        );

        CREATE INDEX IF NOT EXISTS ix_interval_due
            ON interval (state, next_attempt_at_utc, started_at_utc);

        CREATE TABLE IF NOT EXISTS drop_record (
            id                       INTEGER PRIMARY KEY AUTOINCREMENT,
            dropped_at_utc           TEXT    NOT NULL,
            reason                   TEXT    NOT NULL,
            capture_count            INTEGER NOT NULL,
            bytes_freed              INTEGER NOT NULL,
            earliest_captured_at_utc TEXT    NOT NULL,
            latest_captured_at_utc   TEXT    NOT NULL,
            reported                 INTEGER NOT NULL DEFAULT 0
        );
        """;
}
