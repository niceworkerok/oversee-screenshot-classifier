namespace Oversee.Core.Transparency;

/// <summary>
/// What to tell somebody whose enrolment was refused.
/// </summary>
/// <param name="Message">
/// A sentence naming what went wrong, in the terms the person in front of the
/// screen can act on.
/// </param>
/// <param name="CanRetry">
/// Whether trying again with a different code could work. Controls whether the
/// window keeps the field editable or sends them to their administrator.
/// </param>
public sealed record EnrolmentMessage(string Message, bool CanRetry);

/// <summary>
/// Turns the server's refusal codes into something a person can act on.
/// </summary>
/// <remarks>
/// The server gives each enrolment failure its own machine-readable code
/// precisely so this mapping can exist (<c>specs/spec.md</c> FR-A1,
/// <c>specs/design.md</c> §4.5). Collapsing them into "enrolment failed" would
/// throw that away, and the person affected is usually a developer on their
/// first day with a code an administrator read to them over a desk — the
/// difference between "that code does not exist", "that code has expired" and
/// "that code was already used" is the difference between retyping it and
/// walking over to ask for a new one.
///
/// Here rather than in the window's code-behind, because the wording a
/// monitored person reads is part of what this product promises and should be
/// testable without a desktop.
/// </remarks>
public static class EnrolmentMessages
{
    /// <summary>Shown before anything has been attempted.</summary>
    public const string Instructions =
        "Enter the enrolment code your administrator gave you. It is four groups of five "
        + "characters. Monitoring does not start until you have read and accepted the notice "
        + "on the next screen.";

    /// <summary>
    /// The message for a server refusal.
    /// </summary>
    /// <param name="code">
    /// The server's <c>code</c> field. Unknown codes get a generic message
    /// rather than an exception, because a newer server adding a code must not
    /// crash an older agent in front of a person.
    /// </param>
    public static EnrolmentMessage For(string? code) => code switch
    {
        "enrollment_code_unknown" => new(
            "That code was not recognised. Check for a typo — the letters O and 0 are easy to "
            + "confuse — and try again.",
            CanRetry: true),

        "enrollment_code_expired" => new(
            "That code has expired. Ask your administrator for a new one.",
            CanRetry: false),

        "enrollment_code_used" => new(
            "That code has already been used to enrol a computer. Each code works once, so "
            + "ask your administrator for a new one.",
            CanRetry: false),

        "device_already_enrolled" => new(
            "This computer is already enrolled. If you are trying to start over, ask your "
            + "administrator to withdraw it first.",
            CanRetry: false),

        "rate_limited" => new(
            "Too many attempts from this computer. Wait a minute and try again.",
            CanRetry: true),

        "validation_error" => new(
            "Something in that request was not valid. Check the code and the server address.",
            CanRetry: true),

        // Not a refusal of the code: the agent could not reach the server at
        // all. Worth its own message, because the person's next action is to
        // check the network rather than the code.
        "unreachable" => new(
            "The Oversee server could not be reached. Check your network connection and the "
            + "server address, then try again.",
            CanRetry: true),

        "tls_error" => new(
            "The connection to the server is not secure and was refused. Tell your "
            + "administrator — do not continue on this network.",
            CanRetry: false),

        // The worst outcome, and it needs its own message because the obvious
        // next action is the wrong one. The server enrolled this computer and
        // spent the code; the agent then could not save the credentials it was
        // given. Retyping the same code will be refused as used, so the person
        // has to be told to go back to their administrator.
        "local_storage_failed" => new(
            "This computer was set up on the server but could not save its credentials, so "
            + "it cannot connect. Ask your administrator to remove this computer and issue a "
            + "new code.",
            CanRetry: false),

        _ => new(
            "Enrolment did not succeed. Try again, and if it keeps failing tell your "
            + "administrator what this screen says.",
            CanRetry: true),
    };

    /// <summary>
    /// Reduce a typed code to the form the server compares against.
    /// </summary>
    /// <remarks>
    /// Mirrors the server's own normalisation exactly: upper-case, then keep
    /// only characters from the alphabet. That is what makes a code pasted with
    /// stray spaces, or typed with the separators left out, work the same as a
    /// neatly entered one — and it is the behaviour somebody reading a code
    /// off a sticky note needs.
    /// </remarks>
    public static string Normalise(string? code) =>
        code is null
            ? string.Empty
            : new string([.. code.ToUpperInvariant().Where(Alphabet.Contains)]);

    /// <summary>
    /// Whether a code could possibly be one of ours, before the network is
    /// bothered.
    /// </summary>
    /// <remarks>
    /// Checked locally so an obvious typo gets an instant answer instead of a
    /// round trip and a place in the rate-limit counter. Deliberately
    /// shape-only: it says nothing about whether the code is real, and the
    /// server stays the only authority on that.
    ///
    /// Length after normalisation, not grouping, because normalisation has
    /// already discarded the separators. Checking groups would have rejected a
    /// code typed without dashes, which is a valid way to type it.
    /// </remarks>
    public static bool LooksWellFormed(string? code) => Normalise(code).Length == CodeLength;

    /// <summary>
    /// The characters enrolment codes are made of.
    /// </summary>
    /// <remarks>
    /// Must match <c>TOKEN_ALPHABET</c> in
    /// <c>server/apps/devices/services.py</c> exactly. It omits I, L, O, 0 and
    /// 1, the characters people confuse when reading a code aloud — and a set
    /// that disagreed with the server's would reject valid codes before they
    /// were ever sent. The test suite pins the literal so a change on either
    /// side has to be a deliberate edit in both.
    /// </remarks>
    internal const string Alphabet = "ABCDEFGHJKMNPQRSTUVWXYZ23456789";

    /// <summary>
    /// Characters in a code once the separators are gone: four groups of five.
    /// </summary>
    internal const int CodeLength = 20;
}

/// <summary>What an enrolment attempt produced.</summary>
/// <remarks>
/// Carries the server's code rather than a finished sentence, so the decision
/// about what to say lives in <see cref="EnrolmentMessages"/> where it is
/// tested, and the window that shows it stays plumbing.
/// </remarks>
/// <param name="Succeeded">Whether the device is now enrolled and can connect.</param>
/// <param name="Code">The refusal code, if it was refused.</param>
public sealed record EnrolmentOutcome(bool Succeeded, string? Code);
