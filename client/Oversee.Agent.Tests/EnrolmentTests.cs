using Microsoft.Extensions.Logging.Abstractions;
using Oversee.Agent.Tests.Fakes;
using Oversee.Core.Capture;
using Oversee.Core.Hosting;
using Oversee.Core.Policy;
using Oversee.Core.Security;
using Oversee.Core.Transparency;
using Oversee.Core.Upload;

namespace Oversee.Agent.Tests;

/// <summary>
/// What happens when a workstation redeems an enrolment code.
/// </summary>
/// <remarks>
/// The enrolment code is single-use, which is what makes these cases matter
/// more than their size suggests. Every path that spends the code without
/// leaving the machine able to connect costs somebody a trip back to their
/// administrator, so each one has to end either enrolled or with a message
/// saying which of those two things to do next.
/// </remarks>
public class EnrolmentTests
{
    private static readonly DateTimeOffset NineAm = new(2026, 10, 9, 9, 0, 0, TimeSpan.Zero);

    private static EnrolmentResult Issued(Guid deviceId) => new(
        deviceId,
        DeviceStatus: "active",
        AccessToken: "access-token",
        AccessExpiresAt: NineAm.AddMinutes(15),
        RefreshToken: "refresh-token",
        RefreshExpiresAt: NineAm.AddDays(30),
        Policy: PolicyClientTests.Policy());

    private static (DeviceEnroller Enroller, FakeCredentialStore Store, FakeOverseeServer Server,
        List<string> AddressesAsked) Build()
    {
        var store = new FakeCredentialStore();
        var server = new FakeOverseeServer();
        var asked = new List<string>();

        var enroller = new DeviceEnroller(
            store,
            new FakeScreenSource(FakeScreenSource.External(), FakeScreenSource.Laptop(1, false)),
            address =>
            {
                asked.Add(address);
                return server;
            },
            NullLogger<DeviceEnroller>.Instance);

        return (enroller, store, server, asked);
    }

    [Fact]
    public async Task Stores_the_credentials_and_the_server_they_belong_to()
    {
        var (enroller, store, server, _) = Build();
        var deviceId = Guid.NewGuid();
        server.EnrolmentReply = Issued(deviceId);

        var outcome = await enroller.EnrolAsync(
            "https://oversee.example.com/", "ABCDE23456FGHJK789MNPQRST", CancellationToken.None);

        Assert.True(outcome.Succeeded);
        Assert.Null(outcome.Code);

        var stored = store.Load();
        Assert.NotNull(stored);
        Assert.Equal(deviceId, stored.DeviceId);
        Assert.Equal("refresh-token", stored.RefreshToken);

        // The address is stored with the credentials, without its trailing
        // slash, because the credentials are only valid against the server that
        // issued them. Every run after this one reads it back from here rather
        // than from a configuration file that could disagree.
        Assert.Equal("https://oversee.example.com", stored.ServerBaseUrl);
        Assert.Equal("https://oversee.example.com", enroller.EnrolledServer());
    }

    [Fact]
    public async Task Tells_the_server_what_this_machine_is()
    {
        var (enroller, _, server, _) = Build();
        server.EnrolmentReply = Issued(Guid.NewGuid());

        await enroller.EnrolAsync("https://oversee.example.com", "CODE", CancellationToken.None);

        var described = server.MachineDescribed;
        Assert.NotNull(described);

        // Both monitors, so a supervisor can tell "one screen failed" from
        // "this person only has one screen".
        Assert.Equal(2, described.Displays.Count);
        Assert.NotEmpty(described.Hostname);
        Assert.NotEmpty(described.MachineFingerprint);
        Assert.Equal("CODE", server.CodeOffered);
    }

    [Fact]
    public async Task Refuses_plain_http_before_the_code_is_spent()
    {
        var (enroller, store, _, asked) = Build();

        var outcome = await enroller.EnrolAsync(
            "http://oversee.example.com", "ABCDE23456FGHJK789MNPQRST", CancellationToken.None);

        Assert.False(outcome.Succeeded);
        Assert.Equal("tls_error", outcome.Code);

        // The point of the check: no request was made at all, so the code is
        // still good. Refusing after sending it would have cost the person
        // their code as well as the attempt.
        Assert.Empty(asked);
        Assert.Equal(0, store.SaveCount);
    }

    [Fact]
    public async Task Allows_plain_http_to_loopback_for_development()
    {
        var (enroller, store, server, _) = Build();
        server.EnrolmentReply = Issued(Guid.NewGuid());

        var outcome = await enroller.EnrolAsync(
            "http://127.0.0.1:8000", "CODE", CancellationToken.None);

        Assert.True(outcome.Succeeded);
        Assert.Equal("http://127.0.0.1:8000", store.Load()?.ServerBaseUrl);
    }

    [Theory]
    [InlineData("enrollment_code_unknown")]
    [InlineData("enrollment_code_expired")]
    [InlineData("enrollment_code_used")]
    [InlineData("device_already_enrolled")]
    [InlineData("rate_limited")]
    public async Task Passes_the_servers_reason_through_unchanged(string code)
    {
        var (enroller, store, server, _) = Build();
        server.EnrolmentRefusal = new ServerRefusedException(
            "refused", code, 400, RefusalResponse.AbandonItem);

        var outcome = await enroller.EnrolAsync(
            "https://oversee.example.com", "CODE", CancellationToken.None);

        Assert.False(outcome.Succeeded);
        Assert.Equal(code, outcome.Code);
        Assert.Equal(0, store.SaveCount);

        // Each one reaches a different sentence. That is the whole reason the
        // code is carried rather than collapsed into "enrolment failed": the
        // difference between retyping the code and asking for a new one is the
        // only thing the person can act on.
        Assert.NotEmpty(EnrolmentMessages.For(outcome.Code).Message);
    }

    [Fact]
    public async Task Says_so_when_the_device_enrolled_but_the_credentials_could_not_be_saved()
    {
        var (enroller, store, server, _) = Build();
        server.EnrolmentReply = Issued(Guid.NewGuid());
        store.SaveFailure = new CredentialStoreException("the disk is full");

        var outcome = await enroller.EnrolAsync(
            "https://oversee.example.com", "CODE", CancellationToken.None);

        Assert.False(outcome.Succeeded);
        Assert.Equal("local_storage_failed", outcome.Code);

        // The worst outcome of the lot, and the reason it gets its own code.
        // The server has enrolled this machine and spent the code, so the
        // obvious next action — retyping it — will be refused as already used.
        // The person has to be told to go back to their administrator.
        var message = EnrolmentMessages.For(outcome.Code);
        Assert.False(message.CanRetry);
        Assert.Contains("new code", message.Message, StringComparison.Ordinal);
    }

    [Fact]
    public void Tells_the_person_the_shape_of_code_the_server_actually_issues()
    {
        // This said "five groups of five" while the server issues four groups
        // of five, found by reading a real code off a real enrolment screen.
        // Harmless-looking, but it is the first sentence somebody reads on
        // their first day, and it would have had them counting the wrong
        // number of groups and wondering what they had lost.
        var real = "5AS2M-NB75C-BVG2R-ENP57";

        Assert.True(
            EnrolmentMessages.LooksWellFormed(real),
            "a code of the shape the server issues was rejected as malformed");

        var groups = real.Split('-');
        Assert.Contains(
            $"{Spelled(groups.Length)} groups of {Spelled(groups[0].Length)}",
            EnrolmentMessages.Instructions,
            StringComparison.Ordinal);
    }

    private static string Spelled(int number) => number switch
    {
        4 => "four",
        5 => "five",
        _ => number.ToString(System.Globalization.CultureInfo.InvariantCulture),
    };

    [Fact]
    public void Reports_no_server_before_the_first_enrolment()
    {
        var (enroller, _, _, _) = Build();

        Assert.Null(enroller.EnrolledServer());
    }

    [Fact]
    public void Describes_this_machine_in_terms_the_server_accepts()
    {
        var description = MachineDescription.Of(new FakeScreenSource(FakeScreenSource.External()));

        // The server's own limits, mirrored here because an enrolment refused
        // for an operating-system description two characters too long would be
        // a baffling thing to debug on somebody's first day.
        Assert.InRange(description.Hostname.Length, 1, 200);
        Assert.InRange(description.MachineFingerprint.Length, 1, 128);
        Assert.InRange(description.OsVersion.Length, 1, 100);
        Assert.InRange(description.AgentVersion.Length, 1, 40);
        Assert.InRange(description.OsUsername.Length, 1, 200);

        // The server validates the timezone against the IANA database, and
        // Windows works in its own names, so this is the conversion actually
        // happening on this machine rather than a hopeful cast.
        Assert.True(
            description.DeviceTimezone == "UTC" || description.DeviceTimezone.Contains('/'),
            $"'{description.DeviceTimezone}' is not an IANA zone name.");
    }

    [Fact]
    public void Gives_this_machine_the_same_fingerprint_every_time()
    {
        // Stability is the whole requirement. A fingerprint that changed
        // between runs would enrol a second device and split one person's
        // history in two.
        Assert.Equal(MachineDescription.Fingerprint(), MachineDescription.Fingerprint());
    }

    [Fact]
    public void Does_not_send_the_machines_own_identifier()
    {
        // Hashed, not copied. The server only needs it to be stable and
        // unique, and MachineGuid is a value other software on the machine
        // keys off, so there is no reason to put it in another database.
        var fingerprint = MachineDescription.Fingerprint();

        // A SHA-256 digest, or the same with a prefix marking the weaker
        // fallback so a database full of hostname-derived fingerprints is
        // visible rather than silent.
        const string FallbackPrefix = "fallback-";
        var digest = fingerprint.StartsWith(FallbackPrefix, StringComparison.Ordinal)
            ? fingerprint[FallbackPrefix.Length..]
            : fingerprint;

        Assert.Equal(64, digest.Length);
        Assert.True(
            digest.All(character => character is >= '0' and <= '9' or >= 'a' and <= 'f'),
            $"'{digest}' is not a lowercase hex digest.");
    }
}
