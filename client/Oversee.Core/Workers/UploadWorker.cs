using Microsoft.Extensions.Logging;

namespace Oversee.Core.Workers;

/// <summary>
/// Drains the spool to the server, oldest capture first.
/// </summary>
/// <remarks>
/// Uploads in chunks and records each acknowledgement, so an interrupted
/// upload resumes rather than restarting (FR-U2). Backs off with jitter when
/// the server is unreachable and keeps the spool entry until the server has
/// confirmed the upload (FR-U3, FR-U6).
/// </remarks>
internal sealed class UploadWorker(ILogger<UploadWorker> logger) : AgentWorker(logger)
{
    protected override string WorkerName => nameof(UploadWorker);
}
