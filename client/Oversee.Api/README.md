# Oversee.Api

The typed HTTP client for the Oversee server. **Do not hand-write code here.**

`Generated/OverseeClient.cs` is produced from the server's OpenAPI schema by
NSwag and is not committed: the schema is the contract, and code generated from
it is a build output. `dotnet build` generates it, so a normal build is enough.

## Regenerating

Generation is wired into the build and runs only when
`server/openapi/schema.json` or `nswag.json` has changed. To force it:

```
cd client
dotnet tool restore
dotnet nswag run Oversee.Api/nswag.json
```

The generator version is pinned in `client/.config/dotnet-tools.json`, because
a generator that drifted would change this client without anybody changing the
contract.

Some Windows installations run under an Application Control policy that refuses
to execute assemblies out of the NuGet cache, and `dotnet nswag` fails there
with a `FileLoadException`. The build falls back to a globally installed copy:

```
dotnet tool install --global NSwag.ConsoleCore --version 14.7.1
```

## When the server changes

Regenerate the schema first, or the client will be generated from a stale
contract:

```
cd server
uv run python manage.py spectacular --fail-on-warn --format openapi-json --file openapi/schema.json
```

`server/tests/test_openapi_contract.py` fails when the committed schema no
longer matches the running server, and the `contract` workflow prints the diff
on a pull request. That is the check that stops a serializer change from
shipping a client which disagrees with the server, where the disagreement would
otherwise surface as a deserialisation failure on somebody's workstation.

## What the contract contains

Seven operations, named on the views so the generated method names are chosen
rather than derived:

| Method | Operation | Purpose |
|---|---|---|
| `EnrollDeviceAsync` | `POST /api/v1/agent/enroll` | Redeem an enrolment code; the only unauthenticated call |
| `GetPolicyAsync` | `GET /api/v1/agent/policy` | Fetch the rules, with ETag revalidation |
| `RecordConsentAsync` | `POST /api/v1/agent/consent` | Record acknowledgement of the monitoring notice |
| `UploadCaptureAsync` | `POST /api/v1/agent/captures` | One display's screenshot, or one explained absence |
| `SendLiveFrameAsync` | `PUT /api/v1/agent/live-frame` | Replace the preview frame behind the live wall |
| `ReportIntervalsAsync` | `POST /api/v1/agent/events` | A batch of observed activity intervals |
| `SendHeartbeatAsync` | `POST /api/v1/agent/heartbeat` | Liveness, spool depth, and pending instructions |

The client takes an `HttpClient` rather than creating one, so the agent supplies
it from `IHttpClientFactory` and attaches the device access token there. See
`specs/constitution.md` P6 and `specs/design.md` §4.
