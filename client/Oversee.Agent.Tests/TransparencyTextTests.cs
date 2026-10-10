using Oversee.Core.Policy;
using Oversee.Core.Transparency;

namespace Oversee.Agent.Tests;

/// <summary>
/// The words a monitored person reads.
/// </summary>
/// <remarks>
/// Tested like behaviour rather than like copy, because they are behaviour.
/// The account of what Oversee collects is derived from the policy in force
/// precisely so it cannot drift out of date, and the test that matters most
/// here is the one that proves changing a rule changes the sentence.
/// </remarks>
public class TransparencyTextTests
{
    private static AgentPolicy Policy(
        int intervalSeconds = 300,
        int idleSeconds = 300,
        int retentionDays = 30,
        int pauseMax = 30,
        int pauseBudget = 60,
        string[]? blockedProcesses = null,
        string[]? blockedTitles = null) =>
        PolicyClientTests.Policy() with
        {
            CaptureIntervalSeconds = intervalSeconds,
            IdleThresholdSeconds = idleSeconds,
            RetentionDays = retentionDays,
            PauseMaxMinutes = pauseMax,
            PauseDailyBudgetMinutes = pauseBudget,
            BlockedProcesses = blockedProcesses ?? ["keepass.exe"],
            BlockedTitlePatterns = blockedTitles ?? ["*password*"],
        };

    private static string Joined(AgentPolicy policy) =>
        string.Join(" ", WhatIsMonitored.All(policy).Select(fact => fact.Text));

    public class TheAccountCannotDrift
    {
        [Fact]
        public void The_capture_interval_comes_from_the_policy()
        {
            // The whole reason this is derived. Somebody changes the interval
            // and a hand-written paragraph keeps telling the person what used
            // to be true — which is worse than no disclosure, because they
            // believe something specific and wrong.
            var text = Joined(Policy(intervalSeconds: 600));

            Assert.Contains("10 minutes", text, StringComparison.Ordinal);
        }

        [Fact]
        public void Changing_the_interval_changes_the_sentence()
        {
            var before = Joined(Policy(intervalSeconds: 60));
            var after = Joined(Policy(intervalSeconds: 900));

            Assert.NotEqual(before, after);
            Assert.Contains("1 minute", before, StringComparison.Ordinal);
            Assert.Contains("15 minutes", after, StringComparison.Ordinal);
        }

        [Fact]
        public void The_retention_period_comes_from_the_policy()
        {
            var text = Joined(Policy(retentionDays: 7));

            Assert.Contains("7 days", text, StringComparison.Ordinal);
        }

        [Fact]
        public void The_blocked_applications_are_named()
        {
            // A person who has been told their password manager is never
            // captured can check that claim here against the rule that
            // actually produces it.
            var text = Joined(Policy(blockedProcesses: ["keepass.exe", "1password.exe"]));

            Assert.Contains("keepass.exe", text, StringComparison.Ordinal);
            Assert.Contains("1password.exe", text, StringComparison.Ordinal);
        }

        [Fact]
        public void An_empty_blocklist_makes_no_claim_about_one()
        {
            // Saying "no applications are excluded" would be honest, but
            // saying nothing is better than a sentence listing nothing, which
            // reads like a bug.
            var facts = WhatIsMonitored.Collected(Policy(blockedProcesses: []));

            Assert.DoesNotContain(
                facts,
                fact => fact.Text.Contains("No picture is taken while these", StringComparison.Ordinal));
        }

        [Fact]
        public void The_pause_allowance_comes_from_the_policy()
        {
            var text = Joined(Policy(pauseMax: 15, pauseBudget: 45));

            Assert.Contains("15 minutes at a time", text, StringComparison.Ordinal);
            Assert.Contains("45 minutes a day", text, StringComparison.Ordinal);
        }

        [Fact]
        public void No_pause_allowance_promises_no_pause()
        {
            var facts = WhatIsMonitored.Collected(Policy(pauseBudget: 0));

            Assert.DoesNotContain(
                facts,
                fact => fact.Text.Contains("You can pause", StringComparison.Ordinal));
        }

        [Fact]
        public void The_idle_threshold_comes_from_the_policy()
        {
            var text = Joined(Policy(idleSeconds: 120));

            Assert.Contains("2 minutes", text, StringComparison.Ordinal);
        }
    }

    public class WhatItPromisesNotToDo
    {
        [Theory]
        [InlineData("keystrokes")]
        [InlineData("microphone")]
        [InlineData("camera")]
        [InlineData("browsing history")]
        [InlineData("take control")]
        [InlineData("hidden mode")]
        public void The_commitments_are_stated(string subject)
        {
            // These are promises from spec.md section 3 and plan.md 2.3, not
            // settings. If one of them ever becomes configurable it has to move
            // to the derived half, and this test is where that gets noticed.
            var text = string.Join(
                " ", WhatIsMonitored.NotCollected.Select(fact => fact.Text));

            Assert.Contains(subject, text, StringComparison.OrdinalIgnoreCase);
        }

        [Fact]
        public void No_automatic_judgement_is_promised()
        {
            // The product measures time and does not act on it
            // (spec.md section 3). Worth stating to the person being measured.
            var text = string.Join(
                " ", WhatIsMonitored.NotCollected.Select(fact => fact.Text));

            Assert.Contains("does not judge", text, StringComparison.Ordinal);
        }

        [Fact]
        public void The_commitments_do_not_depend_on_the_policy()
        {
            // If an administrator could edit these away they would not be
            // commitments.
            var strict = WhatIsMonitored.NotCollected;

            Assert.NotEmpty(strict);
            Assert.All(strict, fact => Assert.False(fact.IsCollected));
        }

        [Fact]
        public void The_two_halves_are_distinguishable()
        {
            // So the window can group them, rather than leaving the reader to
            // work out which sentences are promises and which are warnings.
            var all = WhatIsMonitored.All(Policy());

            Assert.Contains(all, fact => fact.IsCollected);
            Assert.Contains(all, fact => !fact.IsCollected);
        }

        [Fact]
        public void The_access_log_promise_is_made_to_the_person_watched()
        {
            // They are entitled to know that looking at their screenshots is
            // itself recorded (constitution P2).
            var text = Joined(Policy());

            Assert.Contains("opens one of your screenshots", text, StringComparison.Ordinal);
        }
    }

    public class DurationsReadLikeEnglish
    {
        [Theory]
        [InlineData(30, "30 seconds")]
        [InlineData(60, "1 minute")]
        [InlineData(300, "5 minutes")]
        [InlineData(900, "15 minutes")]
        [InlineData(3600, "1 hour")]
        [InlineData(7200, "2 hours")]
        public void A_duration_is_said_the_way_somebody_would_say_it(int seconds, string expected)
        {
            // "Every 300 seconds" makes the reader do arithmetic, which is a
            // small unkindness in a document asking for their trust.
            Assert.Equal(expected, WhatIsMonitored.Describe(TimeSpan.FromSeconds(seconds)));
        }

        [Fact]
        public void A_single_unit_is_not_pluralised()
        {
            Assert.Equal("1 minute", WhatIsMonitored.Describe(TimeSpan.FromMinutes(1)));
            Assert.Equal("1 hour", WhatIsMonitored.Describe(TimeSpan.FromHours(1)));
        }

        [Fact]
        public void An_awkward_duration_is_still_readable()
        {
            Assert.Equal("1.5 minutes", WhatIsMonitored.Describe(TimeSpan.FromSeconds(90)));
        }
    }

    public class EnrolmentRefusals
    {
        [Theory]
        [InlineData("enrollment_code_unknown", true)]
        [InlineData("enrollment_code_expired", false)]
        [InlineData("enrollment_code_used", false)]
        [InlineData("device_already_enrolled", false)]
        [InlineData("rate_limited", true)]
        [InlineData("unreachable", true)]
        public void Each_refusal_says_whether_trying_again_could_help(string code, bool canRetry)
        {
            // The difference between retyping the code and walking over to ask
            // for a new one. The server gives each failure its own code so this
            // distinction can exist; collapsing them into "enrolment failed"
            // would throw that away.
            Assert.Equal(canRetry, EnrolmentMessages.For(code).CanRetry);
        }

        [Fact]
        public void A_mistyped_code_suggests_the_characters_people_confuse()
        {
            var message = EnrolmentMessages.For("enrollment_code_unknown").Message;

            Assert.Contains("typo", message, StringComparison.Ordinal);
        }

        [Fact]
        public void An_expired_code_sends_them_to_their_administrator()
        {
            var message = EnrolmentMessages.For("enrollment_code_expired").Message;

            Assert.Contains("administrator", message, StringComparison.Ordinal);
        }

        [Fact]
        public void A_used_code_explains_that_codes_work_once()
        {
            // Otherwise somebody who shared a code with a colleague has no idea
            // why theirs stopped working.
            var message = EnrolmentMessages.For("enrollment_code_used").Message;

            Assert.Contains("once", message, StringComparison.Ordinal);
        }

        [Fact]
        public void An_insecure_connection_is_not_retryable()
        {
            // The agent must not be talked into trusting a proxy, and the
            // person should not be invited to keep trying on that network.
            var refusal = EnrolmentMessages.For("tls_error");

            Assert.False(refusal.CanRetry);
            Assert.Contains("do not continue", refusal.Message, StringComparison.Ordinal);
        }

        [Fact]
        public void An_unknown_code_from_a_newer_server_does_not_crash()
        {
            // A newer server adding a code must not break an older agent in
            // front of a person waiting to start work.
            var refusal = EnrolmentMessages.For("something_invented_later");

            Assert.NotEmpty(refusal.Message);
            Assert.True(refusal.CanRetry);
        }

        [Fact]
        public void A_missing_code_still_produces_a_message()
        {
            Assert.NotEmpty(EnrolmentMessages.For(null).Message);
        }

        [Fact]
        public void Every_message_is_free_of_jargon()
        {
            // The audience is somebody on their first day, not an engineer
            // reading a log.
            var codes = new[]
            {
                "enrollment_code_unknown", "enrollment_code_expired", "enrollment_code_used",
                "device_already_enrolled", "rate_limited", "validation_error", "unreachable",
                "tls_error", null,
            };

            foreach (var code in codes)
            {
                var message = EnrolmentMessages.For(code).Message;

                Assert.DoesNotContain("HTTP", message, StringComparison.Ordinal);
                Assert.DoesNotContain("401", message, StringComparison.Ordinal);
                Assert.DoesNotContain("_", message, StringComparison.Ordinal);
                Assert.EndsWith(".", message.TrimEnd(), StringComparison.Ordinal);
            }
        }

        [Fact]
        public void The_instructions_say_monitoring_has_not_started()
        {
            // Somebody typing a code should know that accepting the notice is
            // still ahead of them, not behind.
            Assert.Contains(
                "does not start",
                EnrolmentMessages.Instructions,
                StringComparison.Ordinal);
        }
    }

    public class CheckingACodeBeforeSendingIt
    {
        [Fact]
        public void The_alphabet_matches_the_server()
        {
            // Pinned deliberately. The server generates codes from exactly this
            // set, and a client set that disagreed would reject valid codes
            // before they were ever sent. Changing either side has to be a
            // visible edit in both.
            Assert.Equal("ABCDEFGHJKMNPQRSTUVWXYZ23456789", EnrolmentMessages.Alphabet);
        }

        [Fact]
        public void The_confusable_characters_are_excluded()
        {
            // A code read aloud across a desk is where I, L, O, 0 and 1 cause
            // trouble.
            foreach (var character in "ILO01")
            {
                Assert.DoesNotContain(character, EnrolmentMessages.Alphabet);
            }
        }

        [Fact]
        public void A_well_formed_code_is_accepted()
        {
            Assert.True(EnrolmentMessages.LooksWellFormed("TKGJB-AXHPZ-VZD4X-BSJM7"));
        }

        [Fact]
        public void A_code_typed_without_dashes_is_accepted()
        {
            // Normalisation discards separators, exactly as the server's does,
            // so checking the grouping would reject a valid way of typing it.
            Assert.True(EnrolmentMessages.LooksWellFormed("TKGJBAXHPZVZD4XBSJM7"));
        }

        [Fact]
        public void A_code_pasted_with_stray_spaces_is_accepted()
        {
            Assert.True(EnrolmentMessages.LooksWellFormed(" TKGJB AXHPZ VZD4X BSJM7 "));
        }

        [Fact]
        public void Lower_case_is_accepted()
        {
            Assert.True(EnrolmentMessages.LooksWellFormed("tkgjb-axhpz-vzd4x-bsjm7"));
        }

        [Fact]
        public void A_short_code_is_refused_without_a_round_trip()
        {
            // An instant answer instead of a request and a place in the
            // rate-limit counter.
            Assert.False(EnrolmentMessages.LooksWellFormed("TKGJB-AXHPZ"));
        }

        [Theory]
        [InlineData(null)]
        [InlineData("")]
        [InlineData("   ")]
        public void Nothing_is_not_a_code(string? code)
        {
            Assert.False(EnrolmentMessages.LooksWellFormed(code));
        }

        [Fact]
        public void The_check_says_nothing_about_whether_the_code_is_real()
        {
            // Shape only. The server stays the only authority, and a
            // well-formed invention must still be sent and refused there.
            Assert.True(EnrolmentMessages.LooksWellFormed("AAAAA-BBBBB-CCCCC-DDDDD"));
        }
    }
}
