using System.Text.Json;
using System.Text.Json.Serialization;

namespace Oversee.Api;

/// <summary>
/// How the generated client writes JSON.
/// </summary>
/// <remarks>
/// One setting, and it fixes a whole class of refusal rather than one field.
///
/// The server's optional fields are declared "not required": absent is fine.
/// The generated request types hold them as nullable properties, and
/// System.Text.Json writes an unset nullable as <c>null</c> by default — so an
/// optional string the agent has nothing to say about went on the wire as
/// <c>"os_user_sid": null</c>, which a Django CharField refuses because null and
/// blank are different things to it. The result was a 400 on enrolment with
/// nothing in the server's audit trail to explain it, since the request never
/// got past validation.
///
/// Found by pointing the agent at a listener that echoed the request body, after
/// the first end-to-end run was refused. Omitting nulls makes "unset" mean
/// "absent", which is what the schema says it means, and it is safe across this
/// API: every optional field the server declares takes allow_null with a default
/// of None, so absent and null land in the same place.
///
/// This file is hand-written and sits beside the generated client rather than
/// inside it, because Generated/ is rebuilt from the schema on every build and
/// is not in version control.
/// </remarks>
public partial class OverseeClient
{
    static partial void UpdateJsonSerializerSettings(JsonSerializerOptions settings)
    {
        settings.DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull;
    }
}
