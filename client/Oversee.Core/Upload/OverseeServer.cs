using System.Net;
using System.Net.Http;
using System.Net.Http.Headers;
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
public sealed class OverseeServer : IOverseeServer, IPolicySource, ITokenRefresher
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

    // ---- tokens ----------------------------------------------------------

    public async Task<RefreshedTokens> RefreshAsync(
        string refreshToken,
        CancellationToken cancellationToken)
    {
        try
        {
            var response = await _client
                .RefreshTokenAsync(
                    new RefreshRequest { Refresh_token = refreshToken },
                    cancellationToken)
                .ConfigureAwait(false);

            return new RefreshedTokens(
                response.Access_token,
                response.Access_expires_at,
                response.Refresh_token,
                response.Refresh_expires_at);
        }
        catch (OverseeApiException api)
        {
            var (code, message) = Describe(api);
            var response = Refusals.ResponseTo(code, api.StatusCode);

            throw new TokenRefreshRefusedException(
                message,
                code,
                isTerminal: response is RefusalResponse.StopAgent);
        }
        catch (Exception exception) when (exception is HttpRequestException
                                              or TaskCanceledException)
        {
            // Not terminal: the server may simply be unreachable, and the
            // credential is still good.
            throw new TokenRefreshRefusedException(
                $"The server could not be reached to refresh the token: {exception.Message}",
                code: "unreachable",
                isTerminal: false);
        }
    }

    // ---- captures --------------------------------------------------------

    public async Task UploadCaptureAsync(
        SpooledCapture capture,
        byte[]? image,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(capture);

        using var content = image is null ? null : new MemoryStream(image);
        var file = content is null
            ? null
            : new FileParameter(content, capture.FileName, "image/webp");

        await Authenticated(
                () => _client.UploadCaptureAsync(
                    capture.GroupId,
                    capture.CapturedAt,
                    Enum.Parse<CaptureUploadReasonEnum>(capture.Reason, ignoreCase: true),
                    capture.DeviceTimezone,
                    capture.DisplayIndex,
                    capture.DisplayCount,
                    capture.IsForegroundDisplay,
                    capture.ForegroundProcess,
                    capture.ForegroundTitle,
                    file!,
                    capture.Sha256!,
                    capture.Suppressed is null
                        ? null
                        : Enum.Parse<SuppressedEnum>(capture.Suppressed, ignoreCase: true),
                    cancellationToken),
                cancellationToken)
            .ConfigureAwait(false);
    }

    public async Task SendLiveFrameAsync(
        EncodedImage frame,
        DateTimeOffset capturedAt,
        CancellationToken cancellationToken)
    {
        ArgumentNullException.ThrowIfNull(frame);

        using var content = new MemoryStream(frame.Bytes);

        await Authenticated(
                () => _client.SendLiveFrameAsync(
                    capturedAt,
                    new FileParameter(content, "frame.webp", "image/webp"),
                    frame.Sha256,
                    cancellationToken),
                cancellationToken)
            .ConfigureAwait(false);
    }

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

    private static DisplayRequest ToDisplayRequest(DisplayInfo display) => new()
    {
        Index = display.Index,
        Width = display.Width,
        Height = display.Height,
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
