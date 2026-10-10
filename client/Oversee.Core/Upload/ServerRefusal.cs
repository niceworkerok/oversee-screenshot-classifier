namespace Oversee.Core.Upload;

/// <summary>
/// What the agent should do about a refusal.
/// </summary>
/// <remarks>
/// The whole reason the server gives every refusal a stable machine-readable
/// code is so this decision can be made without parsing English
/// (<c>specs/design.md</c> §4.5). Getting it wrong in either direction is
/// expensive: retrying something terminal means an agent hammering a server
/// that will never accept it, and abandoning something transient means a
/// person's screenshot thrown away because the network blinked.
/// </remarks>
public enum RefusalResponse
{
    /// <summary>Wait and try the same thing again. A timeout, a 503.</summary>
    Retry = 0,

    /// <summary>
    /// The server will never accept this item. Keep the reason, stop trying.
    /// </summary>
    AbandonItem = 1,

    /// <summary>
    /// Stop capturing entirely and purge. The device has been withdrawn, or
    /// its credentials are gone.
    /// </summary>
    StopAgent = 2,

    /// <summary>
    /// Show the monitoring notice again before anything else is sent.
    /// </summary>
    ShowDisclosure = 3,
}

/// <summary>
/// A refusal from the server, carrying what the agent should do about it.
/// </summary>
public sealed class ServerRefusedException(
    string message,
    string? code,
    int? statusCode,
    RefusalResponse response)
    : Exception(message)
{
    /// <summary>The server's machine-readable code, when it gave one.</summary>
    public string? Code { get; } = code;

    public int? StatusCode { get; } = statusCode;

    public RefusalResponse Response { get; } = response;

    public override string ToString() =>
        $"{Code ?? "unknown"} ({StatusCode?.ToString() ?? "no status"}): {Message}";
}

/// <summary>
/// Decides what a refusal means for the agent.
/// </summary>
/// <remarks>
/// In one place rather than at each call site, because the same code means the
/// same thing wherever it arrives and because this is the table somebody will
/// want to read when an agent behaves oddly in the field.
/// </remarks>
public static class Refusals
{
    /// <summary>
    /// What to do about a code the server returned.
    /// </summary>
    public static RefusalResponse ResponseTo(string? code, int? statusCode) => code switch
    {
        // Terminal for the whole agent. Both mean stop capturing and remove
        // local data; retrying cannot change either.
        "device_revoked" => RefusalResponse.StopAgent,
        "refresh_reused" => RefusalResponse.StopAgent,

        // The person must see the notice again. Not a failure of the item —
        // the same capture will be accepted once consent is recorded, so it
        // stays in the spool.
        "consent_required" => RefusalResponse.ShowDisclosure,

        // The server did not accept this device's token. There is nothing to
        // refresh any more — the token does not expire — so this is either a
        // server that has lost the device or a transient fault, and the only
        // sane answer is to wait. A device that was deliberately withdrawn is
        // told so by name, with device_revoked, and stops.
        "token_expired" => RefusalResponse.Retry,
        "authentication_required" => RefusalResponse.Retry,
        "authentication_failed" => RefusalResponse.Retry,

        // The server will never take this particular item. Keeping it would
        // mean retrying forever and blocking everything behind it.
        "digest_mismatch" => RefusalResponse.AbandonItem,
        "image_too_large" => RefusalResponse.AbandonItem,
        "validation_error" => RefusalResponse.AbandonItem,
        "unsupported_media_type" => RefusalResponse.AbandonItem,
        "cross_device_write" => RefusalResponse.AbandonItem,

        // Explicitly transient.
        "rate_limited" => RefusalResponse.Retry,
        "server_storage_full" => RefusalResponse.Retry,
        "internal_error" => RefusalResponse.Retry,

        _ => FromStatus(statusCode),
    };

    /// <summary>
    /// The fallback when there is no code, or one this build does not know.
    /// </summary>
    /// <remarks>
    /// Biased towards retrying. A newer server adding a code must not make an
    /// older agent throw away somebody's screenshots, so an unrecognised
    /// refusal is treated as temporary unless the status says otherwise — and
    /// a 4xx that is not one of the known ones is the server saying this
    /// request is wrong, which retrying will not fix.
    /// </remarks>
    private static RefusalResponse FromStatus(int? statusCode) => statusCode switch
    {
        401 => RefusalResponse.Retry,
        403 => RefusalResponse.StopAgent,
        >= 400 and < 500 and not 408 and not 429 => RefusalResponse.AbandonItem,
        _ => RefusalResponse.Retry,
    };
}
