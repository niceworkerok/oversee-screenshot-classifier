using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Activity;
using Oversee.Core.Capture;
using Oversee.Core.Spool;

namespace Oversee.Agent.Tests;

/// <summary>
/// The queue that stands between a capture and the network.
/// </summary>
/// <remarks>
/// The point of the spool is that nothing is lost when something goes wrong,
/// so the tests are mostly about things going wrong: a process that never shut
/// down cleanly, a file deleted underneath a row, a disk cap reached while
/// offline. The acceptance criterion is the first class here.
/// </remarks>
public class SpoolStoreTests : IDisposable
{
    private readonly string _directory;
    private readonly FakeClock _clock = new(new DateTimeOffset(2026, 10, 8, 9, 0, 0, TimeSpan.Zero));

    public SpoolStoreTests() =>
        _directory = Path.Combine(
            Path.GetTempPath(),
            "oversee-spool-tests",
            Guid.NewGuid().ToString("N"));

    public void Dispose()
    {
        try
        {
            if (Directory.Exists(_directory))
            {
                Directory.Delete(_directory, recursive: true);
            }
        }
        catch (IOException)
        {
            // A scanner holding a file. Not worth failing a test over.
        }

        GC.SuppressFinalize(this);
    }

    /// <summary>
    /// A spool for a test, with the relaxed durability setting.
    /// </summary>
    /// <remarks>
    /// The agent runs with synchronous = FULL, which fsyncs on every commit.
    /// That is the right setting for a spool holding the only copy of
    /// somebody's morning, and the wrong one for a suite that builds a fresh
    /// database per test: these thirty-eight tests were spending about six
    /// seconds each waiting for the disk, which was most of the client
    /// suite's running time.
    ///
    /// Nothing about durability is being assumed away. Relaxed still survives
    /// a killed process, which is what the restart test actually exercises;
    /// surviving lost power rests on the pragma, and TheDatabaseSettings
    /// below opens a default store and asserts FULL really is in force.
    /// </remarks>
    private SpoolStore NewStore() => new(_directory, _clock, Durability.Relaxed);

    /// <summary>A spool configured exactly as the agent configures one.</summary>
    private SpoolStore NewProductionStore() => new(_directory, _clock);

    private static EncodedImage Image(int bytes = 4096, string seed = "a")
    {
        // Distinct content per seed, so two captures do not share a digest and
        // a test can tell their files apart.
        var data = new byte[bytes];
        for (var i = 0; i < data.Length; i++)
        {
            data[i] = (byte)((i + seed[0]) % 251);
        }

        return new EncodedImage(
            data,
            1920,
            1080,
            "webp",
            Convert.ToHexStringLower(System.Security.Cryptography.SHA256.HashData(data)));
    }

    private SpooledCapture AddOne(
        SpoolStore store,
        int displayIndex = 0,
        int bytes = 4096,
        Guid? groupId = null,
        DateTimeOffset? capturedAt = null) =>
        store.Add(
            groupId ?? Guid.NewGuid(),
            displayIndex,
            Image(bytes, ((char)('a' + (displayIndex % 20))).ToString()),
            capturedAt ?? _clock.UtcNow,
            "interval",
            "Europe/London",
            foregroundProcess: "Code.exe",
            foregroundTitle: "services.py - oversee");

    public class SurvivingARestart : SpoolStoreTests
    {
        [Fact]
        public void Forty_unsent_captures_survive_a_process_that_never_shut_down()
        {
            // The acceptance criterion. The second store is opened while the
            // first has never been disposed: no clean close, no checkpoint,
            // nothing flushed on the way out. So everything has to already be
            // durable at the moment Add returned, which is the property a
            // killed process depends on.
            //
            // Precisely: this proves commit-at-write rather than survival of
            // SIGKILL, because both stores are in one process. The rest of the
            // guarantee rests on synchronous = FULL, which TheDatabaseSettings
            // asserts is actually in force.
            var abandoned = NewStore();
            for (var i = 0; i < 40; i++)
            {
                AddOne(abandoned, displayIndex: i % 2, groupId: Guid.NewGuid());
            }

            // Deliberately not disposed.
            using var reopened = NewStore();

            Assert.Equal(40, reopened.PendingCaptureCount());
        }

        [Fact]
        public void The_images_survive_too()
        {
            var abandoned = NewStore();
            var captures = new List<SpooledCapture>();
            for (var i = 0; i < 40; i++)
            {
                captures.Add(AddOne(abandoned, groupId: Guid.NewGuid()));
            }

            using var reopened = NewStore();

            foreach (var capture in captures)
            {
                var stored = reopened.Capture(capture.GroupId, capture.DisplayIndex);
                Assert.NotNull(stored);
                Assert.Equal(capture.Sha256, stored.Sha256);
                Assert.NotEmpty(reopened.ReadImage(stored));
            }
        }

        [Fact]
        public void Nothing_is_lost_and_nothing_is_duplicated()
        {
            var abandoned = NewStore();
            var ids = new List<Guid>();
            for (var i = 0; i < 40; i++)
            {
                var id = Guid.NewGuid();
                ids.Add(id);
                AddOne(abandoned, groupId: id);
            }

            using var reopened = NewStore();
            var due = reopened.DueCaptures(limit: 100);

            Assert.Equal(40, due.Count);
            Assert.Equal(ids.Count, due.Select(c => c.GroupId).Distinct().Count());
        }

        [Fact]
        public void A_spool_from_a_newer_agent_is_refused_rather_than_read()
        {
            // Guessing at a layout this build does not understand is how a
            // queue of somebody's screenshots gets silently discarded.
            using (var store = NewStore())
            {
                AddOne(store);
            }

            var databasePath = Path.Combine(_directory, "spool.db");
            using (var connection = new Microsoft.Data.Sqlite.SqliteConnection(
                $"Data Source={databasePath}"))
            {
                connection.Open();
                using var command = connection.CreateCommand();
                command.CommandText = "UPDATE meta SET value = '99' WHERE key = 'schema_version';";
                command.ExecuteNonQuery();
            }

            Microsoft.Data.Sqlite.SqliteConnection.ClearAllPools();

            Assert.Throws<SpoolVersionException>(() => NewStore());
        }
    }

    public class WritingACapture : SpoolStoreTests
    {
        [Fact]
        public void A_capture_is_queued_with_its_digest()
        {
            using var store = NewStore();

            var capture = AddOne(store);

            Assert.Equal(SpoolState.Pending, capture.State);
            Assert.Equal(64, capture.Sha256!.Length);
            Assert.True(capture.HasImage);
        }

        [Fact]
        public void The_image_is_on_disk_before_the_row_is_readable()
        {
            // File first, then row. A row pointing at a missing file is a
            // capture the uploader retries forever; a file with no row is
            // waste the sweeper clears.
            using var store = NewStore();

            var capture = AddOne(store);

            var path = Path.Combine(store.ImageDirectory, capture.FileName!);
            Assert.True(File.Exists(path));
            Assert.Equal(capture.ByteSize, new FileInfo(path).Length);
        }

        [Fact]
        public void Two_displays_share_one_group()
        {
            using var store = NewStore();
            var group = Guid.NewGuid();

            store.Add(group, 0, Image(seed: "a"), _clock.UtcNow, "interval", "UTC", displayCount: 2);
            store.Add(group, 1, Image(seed: "b"), _clock.UtcNow, "interval", "UTC", displayCount: 2);

            Assert.Equal(2, store.PendingCaptureCount());
            Assert.NotNull(store.Capture(group, 0));
            Assert.NotNull(store.Capture(group, 1));
        }

        [Fact]
        public void Queuing_the_same_capture_twice_leaves_one_row()
        {
            // What a crash between writing the image and committing the row
            // looks like on the next attempt.
            using var store = NewStore();
            var group = Guid.NewGuid();

            store.Add(group, 0, Image(), _clock.UtcNow, "interval", "UTC");
            store.Add(group, 0, Image(), _clock.UtcNow, "interval", "UTC");

            Assert.Equal(1, store.PendingCaptureCount());
        }

        [Fact]
        public void The_foreground_context_is_kept()
        {
            // It is what the categorisation rules match on later.
            using var store = NewStore();

            var capture = AddOne(store);

            Assert.Equal("Code.exe", capture.ForegroundProcess);
            Assert.Equal("services.py - oversee", capture.ForegroundTitle);
        }

        [Fact]
        public void The_device_timezone_is_kept()
        {
            // A laptop that travels changes zone, and a capture has to read in
            // the local time it was actually taken in.
            using var store = NewStore();

            var capture = AddOne(store);

            Assert.Equal("Europe/London", capture.DeviceTimezone);
        }

        [Fact]
        public void A_suppressed_moment_is_queued_without_an_image()
        {
            // Still a row. Without it the timeline shows a hole, and a
            // reviewer cannot tell a privacy rule from a broken agent.
            using var store = NewStore();

            var capture = store.AddSuppressed(
                Guid.NewGuid(), _clock.UtcNow, "interval", "blocklist", "UTC", "keepass.exe");

            Assert.False(capture.HasImage);
            Assert.Equal("blocklist", capture.Suppressed);
            Assert.Null(capture.Sha256);
        }

        [Fact]
        public void Reading_the_image_of_a_suppressed_capture_is_a_programming_error()
        {
            using var store = NewStore();
            var capture = store.AddSuppressed(
                Guid.NewGuid(), _clock.UtcNow, "interval", "locked", "UTC");

            Assert.Throws<InvalidOperationException>(() => store.ReadImage(capture));
        }
    }

    public class DrainingTheQueue : SpoolStoreTests
    {
        [Fact]
        public void Captures_come_back_oldest_first()
        {
            // So a backlog drains in the order it happened, and a reviewer's
            // timeline fills in rather than appearing scattered.
            using var store = NewStore();
            var newest = AddOne(store, capturedAt: _clock.UtcNow.AddMinutes(10));
            var oldest = AddOne(store, capturedAt: _clock.UtcNow.AddMinutes(-10));

            var due = store.DueCaptures();

            Assert.Equal(oldest.GroupId, due[0].GroupId);
            Assert.Equal(newest.GroupId, due[1].GroupId);
        }

        [Fact]
        public void A_sent_capture_is_no_longer_due_and_its_image_is_gone()
        {
            using var store = NewStore();
            var capture = AddOne(store);
            var path = Path.Combine(store.ImageDirectory, capture.FileName!);

            store.MarkSent(capture);

            Assert.Empty(store.DueCaptures());
            Assert.Equal(0, store.PendingCaptureCount());
            Assert.False(File.Exists(path));
        }

        [Fact]
        public void A_failed_capture_waits_for_its_backoff()
        {
            // So a failing server is not hammered, and the wait survives a
            // restart because it is a stored time rather than a timer.
            using var store = NewStore();
            var capture = AddOne(store);

            store.MarkFailed(capture, "503 from the server", _clock.UtcNow.AddMinutes(5));

            Assert.Empty(store.DueCaptures());
            _clock.Advance(TimeSpan.FromMinutes(6));
            Assert.Single(store.DueCaptures());
        }

        [Fact]
        public void A_backoff_survives_a_restart()
        {
            using var store = NewStore();
            var capture = AddOne(store);
            store.MarkFailed(capture, "503", _clock.UtcNow.AddMinutes(5));
            store.Dispose();

            using var reopened = NewStore();

            Assert.Empty(reopened.DueCaptures());
            Assert.Equal(1, reopened.Capture(capture.GroupId, 0)!.Attempts);
        }

        [Fact]
        public void A_failure_records_what_went_wrong()
        {
            using var store = NewStore();
            var capture = AddOne(store);

            store.MarkFailed(capture, "connection refused", _clock.UtcNow);

            Assert.Equal("connection refused", store.Capture(capture.GroupId, 0)!.LastError);
        }

        [Fact]
        public void A_long_error_is_truncated()
        {
            // A server that answers with a page of HTML must not be able to
            // fill the spool with it.
            using var store = NewStore();
            var capture = AddOne(store);

            store.MarkFailed(capture, new string('x', 10_000), _clock.UtcNow);

            Assert.Equal(500, store.Capture(capture.GroupId, 0)!.LastError!.Length);
        }

        [Fact]
        public void An_abandoned_capture_keeps_its_reason()
        {
            // Deleted and forgotten would be the same problem as a gap: nobody
            // could tell it from the agent failing silently.
            using var store = NewStore();
            var capture = AddOne(store);

            store.Abandon(capture, "the server refused the image format");

            var stored = store.Capture(capture.GroupId, 0)!;
            Assert.Equal(SpoolState.Abandoned, stored.State);
            Assert.Contains("refused", stored.LastError!, StringComparison.Ordinal);
            Assert.Empty(store.DueCaptures());
        }
    }

    public class Intervals : SpoolStoreTests
    {
        private static ObservedInterval Interval(DateTimeOffset start, int minutes) =>
            new(
                Guid.NewGuid(),
                IntervalKind.Foreground,
                start,
                start.AddMinutes(minutes),
                "Code.exe",
                "services.py");

        [Fact]
        public void Intervals_are_queued_and_come_back_oldest_first()
        {
            using var store = NewStore();
            var later = Interval(_clock.UtcNow.AddHours(1), 10);
            var earlier = Interval(_clock.UtcNow, 10);

            store.Add([later, earlier]);
            var due = store.DueIntervals();

            Assert.Equal(2, due.Count);
            Assert.Equal(earlier.ClientIntervalId, due[0].Interval.ClientIntervalId);
        }

        [Fact]
        public void A_replayed_interval_is_not_queued_twice()
        {
            using var store = NewStore();
            var interval = Interval(_clock.UtcNow, 10);

            var first = store.Add([interval]);
            var second = store.Add([interval]);

            Assert.Equal(1, first);
            Assert.Equal(0, second);
            Assert.Equal(1, store.PendingIntervalCount());
        }

        [Fact]
        public void An_interval_round_trips_unchanged()
        {
            // Including the kind and the foreground, because the server
            // refuses a foreground interval that does not name its
            // application.
            using var store = NewStore();
            var interval = Interval(_clock.UtcNow, 20);
            store.Add([interval]);

            var stored = store.DueIntervals()[0].Interval;

            Assert.Equal(interval.Kind, stored.Kind);
            Assert.Equal(interval.StartedAt, stored.StartedAt);
            Assert.Equal(interval.EndedAt, stored.EndedAt);
            Assert.Equal(interval.ForegroundProcess, stored.ForegroundProcess);
            Assert.Equal(TimeSpan.FromMinutes(20), stored.Duration);
        }

        [Fact]
        public void Intervals_survive_a_restart()
        {
            var abandoned = NewStore();
            abandoned.Add([Interval(_clock.UtcNow, 10), Interval(_clock.UtcNow.AddHours(1), 10)]);

            using var reopened = NewStore();

            Assert.Equal(2, reopened.PendingIntervalCount());
        }

        [Fact]
        public void Sent_intervals_stop_being_due()
        {
            using var store = NewStore();
            var interval = Interval(_clock.UtcNow, 10);
            store.Add([interval]);

            store.MarkSent([interval.ClientIntervalId]);

            Assert.Empty(store.DueIntervals());
        }

        [Fact]
        public void The_database_refuses_an_interval_that_ends_before_it_starts()
        {
            // The same rule the server applies, enforced here so a malformed
            // row cannot be queued and then refused for the rest of its life.
            using var store = NewStore();
            var backwards = new ObservedInterval(
                Guid.NewGuid(),
                IntervalKind.Idle,
                _clock.UtcNow,
                _clock.UtcNow.AddMinutes(-10),
                string.Empty,
                string.Empty);

            Assert.ThrowsAny<Exception>(() => store.Add([backwards]));
        }
    }

    public class TheSizeCap : SpoolStoreTests
    {
        [Fact]
        public void At_quota_the_oldest_captures_go_first()
        {
            // The recent past is what a supervisor is most likely to be
            // looking at, and the oldest captures have had the longest chance
            // to be seen already.
            using var store = NewStore();
            var oldest = AddOne(store, bytes: 4000, capturedAt: _clock.UtcNow.AddMinutes(-30));
            var middle = AddOne(store, bytes: 4000, capturedAt: _clock.UtcNow.AddMinutes(-20));
            var newest = AddOne(store, bytes: 4000, capturedAt: _clock.UtcNow.AddMinutes(-10));

            store.EnforceQuota(maxBytes: 9000);

            Assert.Null(store.Capture(oldest.GroupId, 0));
            Assert.NotNull(store.Capture(middle.GroupId, 0));
            Assert.NotNull(store.Capture(newest.GroupId, 0));
        }

        [Fact]
        public void A_drop_is_recorded_so_the_gap_can_be_explained()
        {
            // The spool may destroy data; it may not do so silently. A gap a
            // reviewer cannot explain is indistinguishable from a broken agent
            // or from somebody who did no work (specs/constitution.md P3).
            using var store = NewStore();
            AddOne(store, bytes: 4000, capturedAt: _clock.UtcNow.AddMinutes(-30));
            AddOne(store, bytes: 4000, capturedAt: _clock.UtcNow.AddMinutes(-20));
            AddOne(store, bytes: 4000, capturedAt: _clock.UtcNow.AddMinutes(-10));

            var drop = store.EnforceQuota(maxBytes: 9000);

            Assert.NotNull(drop);
            Assert.Equal(SpoolDrop.QuotaExceeded, drop.Reason);
            Assert.Equal(1, drop.CaptureCount);
            Assert.Equal(4000, drop.BytesFreed);
            Assert.Equal(_clock.UtcNow.AddMinutes(-30), drop.EarliestCapturedAt);
        }

        [Fact]
        public void The_drop_record_survives_a_restart_and_is_unreported()
        {
            // It has to reach the server eventually, so it cannot live only in
            // memory.
            var abandoned = NewStore();
            AddOne(abandoned, bytes: 8000, capturedAt: _clock.UtcNow.AddMinutes(-30));
            AddOne(abandoned, bytes: 8000, capturedAt: _clock.UtcNow.AddMinutes(-10));
            abandoned.EnforceQuota(maxBytes: 9000);

            using var reopened = NewStore();
            var drops = reopened.UnreportedDrops();

            Assert.Single(drops);
            Assert.Equal(1, drops[0].CaptureCount);
        }

        [Fact]
        public void A_reported_drop_is_not_offered_again()
        {
            using var store = NewStore();
            AddOne(store, bytes: 8000, capturedAt: _clock.UtcNow.AddMinutes(-30));
            AddOne(store, bytes: 8000, capturedAt: _clock.UtcNow.AddMinutes(-10));
            store.EnforceQuota(maxBytes: 9000);

            store.MarkDropsReported();

            Assert.Empty(store.UnreportedDrops());
        }

        [Fact]
        public void The_files_of_dropped_captures_are_deleted()
        {
            // Otherwise the quota would free a row and no disk space, and run
            // again on the next capture forever.
            using var store = NewStore();
            var oldest = AddOne(store, bytes: 8000, capturedAt: _clock.UtcNow.AddMinutes(-30));
            AddOne(store, bytes: 8000, capturedAt: _clock.UtcNow.AddMinutes(-10));
            var path = Path.Combine(store.ImageDirectory, oldest.FileName!);

            store.EnforceQuota(maxBytes: 9000);

            Assert.False(File.Exists(path));
        }

        [Fact]
        public void Nothing_is_dropped_when_the_spool_already_fits()
        {
            using var store = NewStore();
            AddOne(store, bytes: 1000);

            var drop = store.EnforceQuota(maxBytes: 1_000_000);

            Assert.Null(drop);
            Assert.Equal(1, store.PendingCaptureCount());
            Assert.Empty(store.UnreportedDrops());
        }

        [Fact]
        public void Suppressed_rows_are_never_destroyed()
        {
            // They carry no image, so they cost nothing to keep, and each one
            // explains a moment with no screenshot. Destroying them would turn
            // an explained absence into an unexplained one.
            using var store = NewStore();
            var suppressed = store.AddSuppressed(
                Guid.NewGuid(),
                _clock.UtcNow.AddHours(-2),
                "interval",
                "blocklist",
                "UTC");
            AddOne(store, bytes: 8000, capturedAt: _clock.UtcNow);

            store.EnforceQuota(maxBytes: 1);

            Assert.NotNull(store.Capture(suppressed.GroupId, 0));
        }

        [Fact]
        public void A_cap_smaller_than_one_image_stops_rather_than_looping()
        {
            using var store = NewStore();
            store.AddSuppressed(Guid.NewGuid(), _clock.UtcNow, "interval", "locked", "UTC");

            var drop = store.EnforceQuota(maxBytes: 1);

            Assert.Null(drop);
        }

        [Fact]
        public void A_cap_of_zero_is_a_programming_error()
        {
            using var store = NewStore();

            Assert.Throws<ArgumentOutOfRangeException>(() => store.EnforceQuota(0));
        }
    }

    public class Sweeping : SpoolStoreTests
    {
        [Fact]
        public void Sent_rows_are_cleared()
        {
            using var store = NewStore();
            var capture = AddOne(store);
            store.MarkSent(capture);

            var swept = store.Sweep();

            Assert.Equal(1, swept.Rows);
            Assert.Null(store.Capture(capture.GroupId, 0));
        }

        [Fact]
        public void An_image_with_no_row_is_deleted()
        {
            // What a process killed between writing the file and committing
            // the row leaves behind. The sweep is what makes "file first" safe
            // rather than a slow disk leak.
            using var store = NewStore();
            var orphan = Path.Combine(store.ImageDirectory, "orphan.webp");
            File.WriteAllBytes(orphan, new byte[1234]);

            var swept = store.Sweep();

            Assert.Equal(1, swept.OrphanFiles);
            Assert.Equal(1234, swept.BytesFreed);
            Assert.False(File.Exists(orphan));
        }

        [Fact]
        public void An_image_that_still_has_a_row_is_left_alone()
        {
            using var store = NewStore();
            var capture = AddOne(store);

            store.Sweep();

            Assert.True(File.Exists(Path.Combine(store.ImageDirectory, capture.FileName!)));
        }

        [Fact]
        public void A_sweep_of_an_empty_spool_does_nothing()
        {
            using var store = NewStore();

            var swept = store.Sweep();

            Assert.Equal(0, swept.Rows);
            Assert.Equal(0, swept.OrphanFiles);
        }
    }

    public class WhatTheHeartbeatReports : SpoolStoreTests
    {
        [Fact]
        public void The_pending_count_and_byte_size_are_available()
        {
            // A rising spool is how a supervisor sees that uploads are
            // failing, so these are what the heartbeat sends.
            using var store = NewStore();
            AddOne(store, bytes: 1000);
            AddOne(store, bytes: 2000);

            Assert.Equal(2, store.PendingCaptureCount());
            Assert.Equal(3000, store.PendingByteSize());
        }

        [Fact]
        public void A_sent_capture_stops_counting()
        {
            using var store = NewStore();
            var capture = AddOne(store, bytes: 1000);
            AddOne(store, bytes: 2000);

            store.MarkSent(capture);

            Assert.Equal(1, store.PendingCaptureCount());
            Assert.Equal(2000, store.PendingByteSize());
        }
    }

    public class TheDatabaseSettings : SpoolStoreTests
    {
        [Theory]
        [InlineData("journal_mode", "wal")]
        [InlineData("synchronous", "2")]
        public void Durability_pragmas_are_in_force(string pragma, string expected)
        {
            // synchronous = 2 is FULL: fsync on every commit. That is the
            // difference between surviving a killed process and surviving the
            // machine losing power, and it is the one place in the agent where
            // durability is the entire point. WAL lets the uploader read while
            // the capture worker appends.
            // Deliberately not NewStore(): this is the test that proves the
            // agent's own setting, so it must build the store the way the
            // agent does.
            using var store = NewProductionStore();
            AddOne(store);

            using var connection = new Microsoft.Data.Sqlite.SqliteConnection(
                $"Data Source={Path.Combine(_directory, "spool.db")}");
            connection.Open();
            using var command = connection.CreateCommand();
            command.CommandText = $"PRAGMA {pragma};";

            Assert.Equal(
                expected,
                command.ExecuteScalar()!.ToString()!.ToLowerInvariant());
        }
    }
}

