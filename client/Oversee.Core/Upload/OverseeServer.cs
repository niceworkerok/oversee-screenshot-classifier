using System.Globalization;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Logging;
using Oversee.Core.Activity;
using Oversee.Core.Capture;
using Oversee.Core.Policy;
using Oversee.Core.Security;
using Oversee.Core.Spool;

namespace Oversee.Core.Upload;

/// <summary>
/// The real server, over HTTP.
/// </summary>
/// <remarks>
/// Every call the agent makes, written out. Four of them send JSON and read
/// JSON; two carry an image in a multipart body; one is a conditional GET with
/// an If-None-Match header.
///
/// There used to be a generated client under this, produced by NSwag from the
/// published OpenAPI schema. It is gone — see AgentApi for what replaced it and
/// why. The short version is that the three calls that matter most could not be
/// expressed through it, and the attempts to do so produced half of the faults
/// the first end-to-end run found.
///
/// What this adds on top of HttpClient is small and specific: the device token
/// on every request but enrolment, and the server's machine-readable refusal
/// codes turned into the typed decision the workers act on.
/// </remarks>
public sealed class OverseeServer : IOverseeServer, IPolicySource
{
    private readonly HttpClient _http;
    private readonly TokenManager _tokens;
    private readonly ILogger<OverseeServer> _logger;
    private readonly string _baseUrl;

    public OverseeServer(
        HttpClient http,
        string baseUrl,
        TokenManager tokens,
        ILogger<OverseeServer> logger)
    {
        ArgumentException.ThrowIfNullOrWhiteSpace(baseUrl);

        _http = http;
        _baseUrl = baseUrl.TrimEnd('/');
        _tokens = tokens;
        _logger = logger;
    }

    // ---- enrolment and consent -------------------------------------------

    public async Task<EnrolmentResult> EnrolAsync(
        DeviceDescription device,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(device);

        // No token: this is how a device gets one, so there is nothing to
        // attach.
        var reply = await JsonAsync<AgentApi.EnrolReply>(
                HttpMethod.Post,
                "/api/v1/agent/enroll",
                AgentApi.EnrolBody.Of(device),
                authenticated: false,
                cancellationToken)
            .ConfigureAwait(false);

        return new EnrolmentResult(
            reply.DeviceId,
            reply.DeviceStatus,
            reply.DeviceToken,
            ToAgentPolicy(reply.Policy));
    }

    public async Task SetRegisteredUsernameAsync(
        string registeredUsername,
        CancellationToken cancellationToken) =>
        await JsonAsync<JsonElement>(
                HttpMethod.Post,
                "/api/v1/agent/identity",
                new AgentApi.IdentityBody(registeredUsername),
                authenticated: true,
                cancellationToken)
            .ConfigureAwait(false);

    public async Task<PolicyFetch?> FetchAsync(string? etag, CancellationToken cancellationToken)
    {
        try
        {
            // The conditional request is made by hand. Worth it: without it a
            // fleet polling every few minutes re-downloads the same document
            // all day.
            using var request = new HttpRequestMessage(
                HttpMethod.Get, $"{_baseUrl}/api/v1/agent/policy");

            if (etag is not null)
            {
                request.Headers.TryAddWithoutValidation("If-None-Match", etag);
            }

            request.Headers.Authorization = new AuthenticationHeaderValue(
                "Bearer",
                _tokens.AccessToken());

            using var response = await _http
                .SendAsync(request, cancellationToken)
                .ConfigureAwait(false);

            if (response.StatusCode == HttpStatusCode.NotModified)
            {
                return null;
            }

            if (!response.IsSuccessStatusCode)
            {
                throw await RefusalFrom(response, cancellationToken).ConfigureAwait(false);
            }

            using var document = JsonDocument.Parse(
                await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false));
            var root = document.RootElement;

            return new PolicyFetch(
                ToAgentPolicy(root.GetProperty("policy")),
                response.Headers.ETag?.Tag);
        }
        catch (Exception exception) when (exception is HttpRequestException
                                              or TaskCanceledException
                                              or JsonException)
        {
            // Unreachable or unintelligible. Reported as unavailable so the
            // policy client falls back to its cache rather than treating it as
            // a refusal.
            //
            // A rejected credential is deliberately *not* folded in here. It
            // used to be, and the result was the worst kind of quiet failure:
            // a token the server did not know came back as "could not reach
            // the server", so the agent ran on a stale cached policy and
            // every upload 401'd for ever while the log blamed the network.
            throw new PolicyUnavailableException(
                $"The policy could not be fetched: {exception.Message}",
                exception);
        }
        catch (ServerRefusedException refusal) when (!IsCredentialRejection(refusal))
        {
            throw new PolicyUnavailableException(refusal.Message, refusal);
        }
    }

    // ---- captures --------------------------------------------------------

    /// <summary>
    /// Send one display's screenshot, or one explained absence.
    /// </summary>
    /// <remarks>
    /// The body is built here rather than by the generated client, which is a
    /// departure worth justifying. Two of the three endpoints that matter most
    /// are the ones that carry evidence, and the generator writes a form body
    /// through a general-purpose value-to-string helper that renders a
    /// timestamp in the United States' date order — <c>10/09/2026 09:00:00
    /// +00:00</c> rather than ISO 8601. The server refuses that, and a server
    /// that accepted it would be guessing at month and day on the one field a
    /// dispute turns on.
    ///
    /// The policy fetch is hand-built for the same sort of reason: it needs an
    /// If-None-Match header. Since C4 there is no generated client and no
    /// published schema, so nothing checks these field names against the
    /// server's serializers automatically. `WireFormatTests` spells each one
    /// out, and the end-to-end run is what actually proves them.
    /// </remarks>
    public async Task UploadCaptureAsync(
        SpooledCapture capture,
        byte[]? image,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(capture);

        await FormAsync(
                HttpMethod.Post,
                "/api/v1/agent/captures",
                () =>
                {
                    var form = new MultipartFormDataContent();

                    Field(form, "group_id", capture.GroupId.ToString());
                    Field(form, "captured_at", Stamp(capture.CapturedAt));
                    Field(form, "reason", capture.Reason);
                    Field(form, "device_timezone", capture.DeviceTimezone);
                    Field(form, "display_index", Number(capture.DisplayIndex));
                    Field(form, "display_count", Number(capture.DisplayCount));
                    Field(form, "is_foreground_display", capture.IsForegroundDisplay ? "true" : "false");
                    Field(form, "foreground_process", capture.ForegroundProcess);
                    Field(form, "foreground_title", capture.ForegroundTitle);

                    // Either an image or a reason there is none, never both:
                    // the server refuses a request carrying a picture while
                    // claiming the moment was suppressed, because that is
                    // exactly the claim a reviewer has to be able to trust.
                    if (image is not null)
                    {
                        File(form, "image", capture.FileName ?? "capture.webp", image);
                        Field(form, "sha256", capture.Sha256);
                    }
                    else
                    {
                        Field(form, "suppressed", capture.Suppressed);
                    }

                    return form;
                },
                cancellationToken)
            .ConfigureAwait(false);
    }

    /// <summary>Replace the preview frame behind the live wall.</summary>
    /// <remarks>Hand-built for the same reason as the capture upload above.</remarks>
    public async Task SendLiveFrameAsync(
        EncodedImage frame,
        DateTimeOffset capturedAt,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(frame);

        await FormAsync(
                HttpMethod.Put,
                "/api/v1/agent/live-frame",
                () =>
                {
                    var form = new MultipartFormDataContent();

                    Field(form, "captured_at", Stamp(capturedAt));
                    File(form, "image", "frame.webp", frame.Bytes);
                    Field(form, "sha256", frame.Sha256);

                    return form;
                },
                cancellationToken)
            .ConfigureAwait(false);
    }

    /// <summary>
    /// Send a multipart form body, with the token attached and refusals typed.
    /// </summary>
    /// <remarks>
    /// The body is a factory rather than a value because a request body is
    /// read once. The single retry after a 401 sends the request again, and
    /// reusing consumed content would send an empty body — a failure that
    /// looks like the server losing an image.
    /// </remarks>
    private async Task FormAsync(
        HttpMethod method,
        string path,
        Func<MultipartFormDataContent> body,
        CancellationToken cancellationToken)
    {
        try
        {
            using var content = body();
            using var request = new HttpRequestMessage(method, _baseUrl + path)
            {
                Content = content,
            };

            request.Headers.Authorization =
                new AuthenticationHeaderValue("Bearer", _tokens.AccessToken());

            using var response = await _http
                .SendAsync(request, cancellationToken)
                .ConfigureAwait(false);

            if (!response.IsSuccessStatusCode)
            {
                throw await RefusalFrom(response, cancellationToken).ConfigureAwait(false);
            }
        }
        catch (Exception exception) when (exception is HttpRequestException
                                              or TaskCanceledException)
        {
            throw new ServerRefusedException(
                $"The server could not be reached: {exception.Message}",
                code: "unreachable",
                statusCode: null,
                RefusalResponse.Retry);
        }
    }

    /// <summary>
    /// Add one text field.
    /// </summary>
    /// <remarks>
    /// The name is quoted by hand. .NET writes an unquoted
    /// <c>name=group_id</c> otherwise, which the RFC does not allow and which
    /// a parser is free to reject. A null value is skipped rather than written
    /// as an empty string: the server's optional fields distinguish absent
    /// from blank.
    /// </remarks>
    private static void Field(MultipartFormDataContent form, string name, string? value)
    {
        if (value is null)
        {
            return;
        }

        var part = new StringContent(value, Encoding.UTF8);
        part.Headers.ContentType = null;
        part.Headers.ContentDisposition = new ContentDispositionHeaderValue("form-data")
        {
            Name = $"\"{name}\"",
        };

        form.Add(part);
    }

    private static void File(
        MultipartFormDataContent form,
        string name,
        string fileName,
        byte[] bytes)
    {
        var part = new ByteArrayContent(bytes);
        part.Headers.ContentType = new MediaTypeHeaderValue("image/webp");
        part.Headers.ContentDisposition = new ContentDispositionHeaderValue("form-data")
        {
            Name = $"\"{name}\"",
            FileName = $"\"{fileName}\"",
        };

        form.Add(part);
    }

    /// <summary>
    /// A timestamp the server will read the same way every time.
    /// </summary>
    /// <remarks>
    /// Round-trip format, in UTC, invariant culture. This is the field the
    /// whole product is evidence about, and the generated client's own
    /// conversion rendered it in the United States' date order — which the
    /// server refuses, and which a more tolerant server would have had to
    /// guess at.
    /// </remarks>
    private static string Stamp(DateTimeOffset at) =>
        at.ToUniversalTime().ToString("o", CultureInfo.InvariantCulture);

    private static string Number(int value) =>
        value.ToString(CultureInfo.InvariantCulture);

    // ---- activity and liveness -------------------------------------------

    public async Task<IReadOnlyList<Guid>> ReportIntervalsAsync(
        IReadOnlyList<ObservedInterval> intervals,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(intervals);

        if (intervals.Count == 0)
        {
            return [];
        }

        var reply = await JsonAsync<AgentApi.IntervalsReply>(
                HttpMethod.Post,
                "/api/v1/agent/events",
                new AgentApi.IntervalsBody([.. intervals.Select(AgentApi.IntervalBody.Of)]),
                authenticated: true,
                cancellationToken)
            .ConfigureAwait(false);

        // Stored and duplicate both mean the server has it, so both are safe
        // to clear locally. Only a rejection stays.
        return
        [
            .. reply.Results
                .Where(result => !string.Equals(result.Outcome, "rejected", StringComparison.Ordinal))
                .Select(result => result.ClientIntervalId)
        ];
    }

    public async Task<HeartbeatResult> SendHeartbeatAsync(
        int spoolDepth,
        long spoolBytes,
        IReadOnlyList<SpoolDrop> droppedCaptures,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(droppedCaptures);

        var reply = await JsonAsync<AgentApi.HeartbeatReply>(
                HttpMethod.Post,
                "/api/v1/agent/heartbeat",
                new AgentApi.HeartbeatBody(
                    ReportedAt: DateTimeOffset.UtcNow,
                    AgentVersion: Upload.AgentVersion.Current,
                    SpoolDepth: spoolDepth,
                    SpoolBytes: spoolBytes,
                    DroppedCaptures: [.. droppedCaptures.Select(AgentApi.GapBody.Of)]),
                authenticated: true,
                cancellationToken)
            .ConfigureAwait(false);

        return new HeartbeatResult(
            [.. reply.Commands],
            TimeSpan.FromMilliseconds(reply.ClockOffsetMs),
            TimeSpan.FromSeconds(reply.NextHeartbeatSeconds),
            reply.DroppedCapturesRecorded);
    }

    /// <summary>
    /// Send a JSON body and read a JSON reply.
    /// </summary>
    /// <remarks>
    /// The whole of what replaced a generated client. Four calls go through
    /// here; the three that carry an image or a conditional header were always
    /// hand-built because the generator could not express them.
    /// </remarks>
    private async Task<TReply> JsonAsync<TReply>(
        HttpMethod method,
        string path,
        object body,
        bool authenticated,
        CancellationToken cancellationToken)
    {
        try
        {
            using var request = new HttpRequestMessage(method, _baseUrl + path)
            {
                Content = new StringContent(
                    JsonSerializer.Serialize(body, AgentApi.Json),
                    Encoding.UTF8,
                    "application/json"),
            };

            if (authenticated)
            {
                // On the request rather than on the client's default headers,
                // so two calls in flight at once cannot overwrite each other's
                // credentials.
                request.Headers.Authorization =
                    new AuthenticationHeaderValue("Bearer", _tokens.AccessToken());
            }

            using var response = await _http
                .SendAsync(request, cancellationToken)
                .ConfigureAwait(false);

            if (!response.IsSuccessStatusCode)
            {
                throw await RefusalFrom(response, cancellationToken).ConfigureAwait(false);
            }

            var payload = await response.Content
                .ReadAsStringAsync(cancellationToken)
                .ConfigureAwait(false);

            // An empty body where one was expected is the server agreeing
            // without saying anything, which only consent does.
            if (string.IsNullOrWhiteSpace(payload))
            {
                return JsonSerializer.Deserialize<TReply>("{}", AgentApi.Json)!;
            }

            return JsonSerializer.Deserialize<TReply>(payload, AgentApi.Json)
                ?? throw new ServerRefusedException(
                    "The server's reply was empty.", "unreadable_reply", null,
                    RefusalResponse.Retry);
        }
        catch (Exception exception) when (exception is HttpRequestException
                                              or TaskCanceledException)
        {
            // Unreachable, not refused. Always worth retrying: the spool
            // exists precisely so an outage costs nothing.
            throw new ServerRefusedException(
                $"The server could not be reached: {exception.Message}",
                code: "unreachable",
                statusCode: null,
                RefusalResponse.Retry);
        }
        catch (JsonException malformed)
        {
            throw new ServerRefusedException(
                $"The server's reply could not be read: {malformed.Message}",
                code: "unreadable_reply",
                statusCode: null,
                RefusalResponse.Retry);
        }
    }

    /// <summary>
    /// Whether a refusal means "I do not know this token".
    /// </summary>
    /// <remarks>
    /// Distinct from a withdrawn device, which answers `device_revoked` and
    /// must keep stopping the agent. This one means the credential is dead
    /// and only a fresh enrolment can fix it, so it has to reach the shell
    /// rather than being absorbed as a transport failure.
    /// </remarks>
    public static bool IsCredentialRejection(ServerRefusedException refusal)
    {
        ArgumentNullException.ThrowIfNull(refusal);
        return refusal.Code is "authentication_required" or "authentication_failed";
    }

    private static async Task<ServerRefusedException> RefusalFrom(
        HttpResponseMessage response,
        CancellationToken cancellationToken)
    {
        var body = await response.Content
            .ReadAsStringAsync(cancellationToken)
            .ConfigureAwait(false);

        string? code = null;
        try
        {
            using var document = JsonDocument.Parse(body);
            code = document.RootElement.TryGetProperty("code", out var element)
                ? element.GetString()
                : null;
        }
        catch (JsonException)
        {
            // Not problem+json. The status alone decides.
        }

        var status = (int)response.StatusCode;
        return new ServerRefusedException(
            $"The server refused with {status}.",
            code,
            status,
            Refusals.ResponseTo(code, status));
    }

    /// <summary>
    /// One display, as the enrolment endpoint wants it.
    /// </summary>
    /// <remarks>
    /// The scale factor was missing here, which is worth more than a one-line
    /// fix note. It is the whole reason <see cref="DisplayInfo"/> carries it
    /// separately: a laptop at 150% and an external monitor at 100% are
    /// routine, and a reviewer needs to know which. Unset it serialised as 0,
    /// which the server refuses outright because the valid range starts at 0.5
    /// — so the first end-to-end enrolment was rejected with a 400. A field
    /// that merely degraded quietly would have been much worse.
    /// </remarks>
    private static AgentPolicy ToAgentPolicy(JsonElement policy) => new()
    {
        PolicyVersion = policy.GetProperty("policy_version").GetInt32(),
        DisclosureText = policy.GetProperty("disclosure_text").GetString() ?? string.Empty,
        DisclosureSha256 = policy.GetProperty("disclosure_sha256").GetString() ?? string.Empty,
        CaptureIntervalSeconds = policy.GetProperty("capture_interval_seconds").GetInt32(),
        IntervalJitterPct = policy.GetProperty("interval_jitter_pct").GetInt32(),
        MinCaptureGapSeconds = policy.GetProperty("min_capture_gap_seconds").GetInt32(),
        IdleThresholdSeconds = policy.GetProperty("idle_threshold_seconds").GetInt32(),
        ImageLongEdgePx = policy.GetProperty("image_long_edge_px").GetInt32(),
        WebpQuality = policy.GetProperty("webp_quality").GetInt32(),
        MaxImageBytes = policy.GetProperty("max_image_bytes").GetInt32(),
        MaxSpoolMb = policy.GetProperty("max_spool_mb").GetInt32(),
        HeartbeatIntervalSeconds = policy.GetProperty("heartbeat_interval_seconds").GetInt32(),
        PolicyPollIntervalSeconds = policy.GetProperty("policy_poll_interval_seconds").GetInt32(),
        BlockedProcesses = Strings(policy, "blocked_processes"),
        BlockedTitlePatterns = Strings(policy, "blocked_title_patterns"),
        RetentionDays = policy.GetProperty("retention_days").GetInt32(),
    };

    private static IReadOnlyList<string> Strings(JsonElement parent, string property) =>
    [
        .. parent.GetProperty(property)
            .EnumerateArray()
            .Select(element => element.GetString() ?? string.Empty)
    ];
}

/// <summary>This build of the agent.</summary>
public static class AgentVersion
{
    /// <summary>
    /// Reported in the heartbeat and at enrolment, so an administrator can see
    /// a fleet that has not been updated.
    /// </summary>
    public static string Current { get; } =
        typeof(AgentVersion).Assembly.GetName().Version?.ToString(3) ?? "0.0.0";
}
