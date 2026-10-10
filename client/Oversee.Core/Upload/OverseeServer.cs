using System.Globalization;
using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using Microsoft.Extensions.Logging;
using Oversee.Api;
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
/// Wraps the generated client and adds the three things it cannot know about:
/// attaching the access token, refreshing it once when a call comes back 401,
/// and turning the server's machine-readable refusal codes into the typed
/// decision the workers act on.
///
/// The retry on 401 happens here rather than in each worker, and it happens
/// exactly once. The token manager's single-flight means a burst of parallel
/// 401s causes one exchange, but a retry loop here would still multiply
/// requests against a server that is refusing for a reason refreshing cannot
/// fix — so one attempt, then the refusal is passed up.
/// </remarks>
public sealed class OverseeServer : IOverseeServer, IPolicySource
{
    private readonly HttpClient _http;
    private readonly OverseeClient _client;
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
        _client = new OverseeClient(_baseUrl, http);
        _tokens = tokens;
        _logger = logger;
    }

    // ---- enrolment and consent -------------------------------------------

    public async Task<EnrolmentResult> EnrolAsync(
        string enrollmentCode,
        DeviceDescription device,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(device);

        // No token: this is how a device gets one, so there is nothing to
        // attach and nothing to refresh.
        var response = await Guarded(
                () => _client.EnrollDeviceAsync(
                    new EnrollRequest
                    {
                        Enrollment_code = enrollmentCode,
                        Hostname = device.Hostname,
                        Machine_fingerprint = device.MachineFingerprint,
                        Os_version = device.OsVersion,
                        Agent_version = device.AgentVersion,
                        Os_username = device.OsUsername,
                        Device_timezone = device.DeviceTimezone,
                        Display_topology = [.. device.Displays.Select(ToDisplayRequest)],
                    },
                    cancellationToken))
            .ConfigureAwait(false);

        return new EnrolmentResult(
            response.Device_id,
            response.Device_status,
            response.Access_token,
            response.Access_expires_at,
            response.Refresh_token,
            response.Refresh_expires_at,
            ToAgentPolicy(response.Policy));
    }

    public async Task AcceptDisclosureAsync(
        string disclosureSha256,
        DateTimeOffset acknowledgedAt,
        CancellationToken cancellationToken) =>
        await Authenticated(
                () => _client.RecordConsentAsync(
                    new ConsentRequest
                    {
                        Disclosure_sha256 = disclosureSha256,
                        Acknowledged_at = acknowledgedAt,
                    },
                    cancellationToken),
                cancellationToken)
            .ConfigureAwait(false);

    // ---- policy ----------------------------------------------------------

    public async Task<PolicyFetch?> FetchAsync(string? etag, CancellationToken cancellationToken)
    {
        try
        {
            // The generated client has no way to send If-None-Match, so the
            // conditional request is made by hand. Worth it: without it a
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
                await _tokens.GetAccessTokenAsync(cancellationToken).ConfigureAwait(false));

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
                response.Headers.ETag?.Tag,
                root.GetProperty("consent_required").GetBoolean());
        }
        catch (Exception exception) when (exception is HttpRequestException
                                              or TaskCanceledException
                                              or JsonException)
        {
            // Unreachable or unintelligible. Reported as unavailable so the
            // policy client falls back to its cache rather than treating it as
            // a refusal.
            throw new PolicyUnavailableException(
                $"The policy could not be fetched: {exception.Message}",
                exception);
        }
        catch (ServerRefusedException refusal)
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
    /// The precedent is already here: the policy fetch is hand-built too,
    /// because the generated client cannot send If-None-Match. The contract
    /// still governs — the schema says multipart and names these fields, and
    /// the server suite checks the schema still describes the running code.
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
        CancellationToken cancellationToken) =>
        await Authenticated(
                async () =>
                {
                    using var content = body();
                    using var request = new HttpRequestMessage(method, _baseUrl + path)
                    {
                        Content = content,
                    };

                    using var response = await _http
                        .SendAsync(request, cancellationToken)
                        .ConfigureAwait(false);

                    if (!response.IsSuccessStatusCode)
                    {
                        throw await RefusalFrom(response, cancellationToken).ConfigureAwait(false);
                    }
                },
                cancellationToken)
            .ConfigureAwait(false);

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

        var response = await Authenticated(
                () => _client.ReportIntervalsAsync(
                    new ActivityBatchRequest
                    {
                        Intervals = [.. intervals.Select(ToIntervalRequest)],
                    },
                    cancellationToken),
                cancellationToken)
            .ConfigureAwait(false);

        // Stored and duplicate both mean the server has it, so both are safe
        // to clear locally. Only a rejection stays.
        return
        [
            .. response.Results
                .Where(result => result.Outcome != OutcomeEnum.Rejected)
                .Select(result => result.Client_interval_id)
        ];
    }

    public async Task<HeartbeatResult> SendHeartbeatAsync(
        int spoolDepth,
        long spoolBytes,
        DateTimeOffset? pausedUntil,
        IReadOnlyList<SpoolDrop> droppedCaptures,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(droppedCaptures);

        var response = await Authenticated(
                () => _client.SendHeartbeatAsync(
                    new HeartbeatRequest
                    {
                        Reported_at = DateTimeOffset.UtcNow,
                        Agent_version = AgentVersion.Current,
                        Spool_depth = spoolDepth,
                        Spool_bytes = (int)Math.Min(spoolBytes, int.MaxValue),
                        Paused_until = pausedUntil,
                        Dropped_captures = [.. droppedCaptures.Select(ToGapRequest)],
                    },
                    cancellationToken),
                cancellationToken)
            .ConfigureAwait(false);

        return new HeartbeatResult(
            [.. response.Commands],
            TimeSpan.FromMilliseconds(response.Clock_offset_ms),
            TimeSpan.FromSeconds(response.Next_heartbeat_seconds),
            response.Dropped_captures_recorded);
    }

    // ---- plumbing --------------------------------------------------------

    /// <summary>
    /// Run a call with the access token attached, refreshing once on a 401.
    /// </summary>
    private async Task<T> Authenticated<T>(
        Func<Task<T>> call,
        CancellationToken cancellationToken)
    {
        var token = await _tokens.GetAccessTokenAsync(cancellationToken).ConfigureAwait(false);
        Attach(token);

        try
        {
            return await Guarded(call).ConfigureAwait(false);
        }
        catch (ServerRefusedException refusal)
            when (refusal.Response == RefusalResponse.Reauthenticate)
        {
            // Exactly once. The token manager coalesces concurrent refreshes,
            // but looping here would still multiply requests against a server
            // refusing for a reason a new token cannot fix.
            _logger.LogInformation("Access token rejected mid-request; refreshing and retrying");

            await _tokens.RefreshAsync(token, cancellationToken).ConfigureAwait(false);
            Attach(await _tokens.GetAccessTokenAsync(cancellationToken).ConfigureAwait(false));

            return await Guarded(call).ConfigureAwait(false);
        }
    }

    private async Task Authenticated(Func<Task> call, CancellationToken cancellationToken) =>
        await Authenticated<object?>(
                async () =>
                {
                    await call().ConfigureAwait(false);
                    return null;
                },
                cancellationToken)
            .ConfigureAwait(false);

    private void Attach(string accessToken) =>
        _http.DefaultRequestHeaders.Authorization =
            new AuthenticationHeaderValue("Bearer", accessToken);

    /// <summary>
    /// Turn whatever the generated client throws into a typed refusal.
    /// </summary>
    private static async Task<T> Guarded<T>(Func<Task<T>> call)
    {
        try
        {
            return await call().ConfigureAwait(false);
        }
        catch (OverseeApiException api)
        {
            var (code, message) = Describe(api);
            throw new ServerRefusedException(
                message,
                code,
                api.StatusCode,
                Refusals.ResponseTo(code, api.StatusCode));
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
    }

    /// <summary>
    /// Pull the machine-readable code and a usable message out of a refusal.
    /// </summary>
    /// <remarks>
    /// The server answers with problem+json carrying a stable <c>code</c>.
    /// Parsed defensively: a proxy returning an HTML error page must not make
    /// the agent throw while handling a refusal.
    /// </remarks>
    /// <summary>The machine-readable code from a refusal, if there is one.</summary>
    internal static string? CodeFrom(OverseeApiException api) => Describe(api).Code;

    private static (string? Code, string Message) Describe(OverseeApiException api)
    {
        try
        {
            if (string.IsNullOrWhiteSpace(api.Response))
            {
                return (null, api.Message);
            }

            using var document = JsonDocument.Parse(api.Response);
            var root = document.RootElement;

            var code = root.TryGetProperty("code", out var codeElement)
                ? codeElement.GetString()
                : null;
            var detail = root.TryGetProperty("detail", out var detailElement)
                ? detailElement.GetString()
                : null;

            return (code, detail ?? api.Message);
        }
        catch (Exception exception) when (exception is JsonException
                                              or ArgumentNullException
                                              or InvalidOperationException)
        {
            return (null, api.Message);
        }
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
    private static DisplayRequest ToDisplayRequest(DisplayInfo display) => new()
    {
        Index = display.Index,
        Width = display.Width,
        Height = display.Height,
        Scale_factor = display.ScaleFactor,
        Is_primary = display.IsPrimary,
    };

    private static ActivityIntervalRequest ToIntervalRequest(ObservedInterval interval) => new()
    {
        Client_interval_id = interval.ClientIntervalId,
        Kind = Enum.Parse<KindEnum>(interval.Kind.ToString(), ignoreCase: true),
        Started_at = interval.StartedAt,
        Ended_at = interval.EndedAt,
        Foreground_process = interval.ForegroundProcess,
        Foreground_title = interval.ForegroundTitle,
    };

    private static CaptureGapRequest ToGapRequest(SpoolDrop drop) => new()
    {
        Dropped_at = drop.DroppedAt,
        Earliest_captured_at = drop.EarliestCapturedAt,
        Latest_captured_at = drop.LatestCapturedAt,
        Capture_count = drop.CaptureCount,
        Bytes_freed = (int)Math.Min(drop.BytesFreed, int.MaxValue),
    };

    private static AgentPolicy ToAgentPolicy(PolicyDocument document) => new()
    {
        PolicyVersion = document.Policy_version,
        DisclosureText = document.Disclosure_text,
        DisclosureSha256 = document.Disclosure_sha256,
        CaptureIntervalSeconds = document.Capture_interval_seconds,
        IntervalJitterPct = document.Interval_jitter_pct,
        MinCaptureGapSeconds = document.Min_capture_gap_seconds,
        IdleThresholdSeconds = document.Idle_threshold_seconds,
        KeyframeIntervalSeconds = document.Keyframe_interval_seconds,
        PhashDedupDistance = document.Phash_dedup_distance,
        ImageLongEdgePx = document.Image_long_edge_px,
        WebpQuality = document.Webp_quality,
        MaxImageBytes = document.Max_image_bytes,
        MaxSpoolMb = document.Max_spool_mb,
        MaxUploadKbps = document.Max_upload_kbps,
        DeferOnMetered = document.Defer_on_metered,
        HeartbeatIntervalSeconds = document.Heartbeat_interval_seconds,
        PolicyPollIntervalSeconds = document.Policy_poll_interval_seconds,
        PauseMaxMinutes = document.Pause_max_minutes,
        PauseDailyBudgetMinutes = document.Pause_daily_budget_minutes,
        BlockedProcesses = [.. document.Blocked_processes],
        BlockedTitlePatterns = [.. document.Blocked_title_patterns],
        RetentionDays = document.Retention_days,
    };

    /// <summary>
    /// The policy as it arrives in the raw JSON of a conditional poll.
    /// </summary>
    /// <remarks>
    /// Read by hand because that request is made by hand, to send
    /// If-None-Match. Kept next to the generated-type version above so the two
    /// are obviously the same mapping and a new field is added to both.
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
        KeyframeIntervalSeconds = policy.GetProperty("keyframe_interval_seconds").GetInt32(),
        PhashDedupDistance = policy.GetProperty("phash_dedup_distance").GetInt32(),
        ImageLongEdgePx = policy.GetProperty("image_long_edge_px").GetInt32(),
        WebpQuality = policy.GetProperty("webp_quality").GetInt32(),
        MaxImageBytes = policy.GetProperty("max_image_bytes").GetInt32(),
        MaxSpoolMb = policy.GetProperty("max_spool_mb").GetInt32(),
        MaxUploadKbps = policy.GetProperty("max_upload_kbps").GetInt32(),
        DeferOnMetered = policy.GetProperty("defer_on_metered").GetBoolean(),
        HeartbeatIntervalSeconds = policy.GetProperty("heartbeat_interval_seconds").GetInt32(),
        PolicyPollIntervalSeconds = policy.GetProperty("policy_poll_interval_seconds").GetInt32(),
        PauseMaxMinutes = policy.GetProperty("pause_max_minutes").GetInt32(),
        PauseDailyBudgetMinutes = policy.GetProperty("pause_daily_budget_minutes").GetInt32(),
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
