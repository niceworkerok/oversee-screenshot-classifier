namespace Oversee.Core.Transparency;

/// <summary>
/// What to tell somebody whose machine could not join.
/// </summary>
/// <param name="Message">
/// A sentence naming what went wrong, in terms the person in front of the
/// screen can act on — which, for most of these, means knowing to go and ask
/// their administrator rather than trying again.
/// </param>
/// <param name="CanRetry">
/// Whether running the agent again could work without somebody changing
/// something first.
/// </param>
public sealed record EnrolmentMessage(string Message, bool CanRetry);

/// <summary>
/// Turns the server's refusal codes into something a person can act on.
/// </summary>
/// <remarks>
/// Shorter than it was. Enrolment used to ask for a single-use code, so the
/// difference between "that code does not exist", "that code has expired" and
/// "that code was already used" was the difference between retyping it and
/// going to ask for another — and each needed its own sentence. There is no
/// code to retype now: the key lives in a configuration file an administrator
/// wrote, so almost every failure ends the same way, with somebody other than
/// the person at this machine having to fix something.
///
/// These are still worth keeping separate from a bare error, because the one
/// thing a monitored person should never see is a stack trace telling them
/// nothing about what happens next.
/// </remarks>
public static class EnrolmentMessages
{
    /// <summary>
    /// The message for a refusal.
    /// </summary>
    /// <param name="code">
    /// The server's machine-readable code, or a local one the agent invented
    /// for a failure that never reached the server.
    /// </param>
    public static EnrolmentMessage For(string? code) => code switch
    {
        "enrollment_key_invalid" => new(
            "This computer could not join Oversee: the enrolment key in its configuration is "
            + "not recognised. Tell your administrator — nothing here can fix it.",
            CanRetry: false),

        "rate_limited" => new(
            "Too many attempts from this computer. It will try again shortly.",
            CanRetry: true),

        "validation_error" => new(
            "The server would not accept this computer's details. Tell your administrator what "
            + "this screen says.",
            CanRetry: false),

        // Not a refusal: the agent could not reach the server at all. Worth
        // its own message, because this one really might fix itself.
        "unreachable" => new(
            "The Oversee server could not be reached. Check the network connection; the agent "
            + "will keep trying.",
            CanRetry: true),

        "tls_error" => new(
            "The connection to the server is not secure and was refused. Tell your "
            + "administrator — do not continue on this network.",
            CanRetry: false),

        // The worst outcome, and it needs its own message because the server
        // now has a device this machine cannot prove it is.
        "local_storage_failed" => new(
            "This computer joined Oversee but could not save its credentials, so it cannot "
            + "connect. Ask your administrator to remove this computer and set it up again.",
            CanRetry: false),

        _ => new(
            "This computer could not join Oversee. Tell your administrator what this screen "
            + "says.",
            CanRetry: false),
    };
}

/// <summary>What an enrolment attempt produced.</summary>
/// <remarks>
/// Carries the server's code rather than a finished sentence, so the decision
/// about what to say lives in <see cref="EnrolmentMessages"/> where it is
/// tested, and the shell that shows it stays plumbing.
/// </remarks>
/// <param name="Succeeded">Whether the device is now able to connect.</param>
/// <param name="Code">The refusal code, if it was refused.</param>
public sealed record EnrolmentOutcome(bool Succeeded, string? Code);
