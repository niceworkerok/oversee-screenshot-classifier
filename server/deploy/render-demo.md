# Temporary demo on Render

This runs the Django server on Render with **no persistent disk and no PostgreSQL**, decided
2026-10-17. It is a demo, not a deployment to rely on:

- **Every deploy and every restart wipes everything**: devices, screenshots, the audit log,
  and any agent build published for download. The server starts again from an empty database,
  with only your admin login and the organisation recreated.
- **Agents that joined before a restart stop sending until they restart themselves.** Their
  saved token belongs to the wiped database. While running, an agent treats the refusal as
  temporary and keeps its screenshots spooled; only on its own next start does it notice and
  join again. Restart the agent (or the workstation) after each server restart, and the spooled
  screenshots then upload.
- **Anyone who can reach the address can enrol a machine.** Enrolment is open
  (`apps/devices/services.py`), and this address is on the public internet.

`specs/design.md` §12 records this as a shortcut. To keep data across restarts, add a Render
persistent disk, or move to PostgreSQL and S3 storage.

## 1. Create the web service

1. In the Render dashboard, click **New → Web Service** and connect the GitHub repository.
2. Branch: the one to deploy. **Root Directory:** `server`. **Language:** Docker. Dockerfile
   path: `./Dockerfile`.
3. **Region:** Virginia (US East), next to the AWS resources in `us-east-1`.
4. **Instance type:** Starter. The free type sleeps after 15 minutes without requests, and on
   this setup every sleep is also a wipe.
5. Do not add a disk. Leave **Health Check Path** empty: the production settings redirect plain
   HTTP to HTTPS, which an internal health check may read as a failure.
6. Add the environment variables in section 2, then click **Create Web Service**.

The first build takes a few minutes. The address is `https://<name>.onrender.com`.

## 2. Environment variables

| Variable | Value |
|---|---|
| `OVERSEE_SECRET_KEY` | 50+ random characters: `python -c "import secrets; print(secrets.token_urlsafe(64))"`. Keep it the same across deploys. |
| `OVERSEE_ALLOWED_HOSTS` | `<name>.onrender.com` |
| `OVERSEE_CSRF_TRUSTED_ORIGINS` | `https://<name>.onrender.com` |
| `OVERSEE_DEMO_ADMIN_USERNAME` | Your login, recreated on every start |
| `OVERSEE_DEMO_ADMIN_PASSWORD` | Its password. The start fails without both. |
| `OVERSEE_S3_BUCKET`, `OVERSEE_S3_PREFIX`, `OVERSEE_S3_REGION`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | Optional: the same values as in `server/.env.example`, to copy screenshots to S3 for the classifier. Leave the bucket empty to keep it off. |

`DJANGO_SETTINGS_MODULE` is already set to `oversee.settings.prod` inside the image.

## 3. Check it

1. Open `https://<name>.onrender.com/` and sign in with the demo login.
2. Build an agent for this address and run it on a workstation:

   ```
   dotnet publish client\Oversee.Agent\Oversee.Agent.csproj -c Release `
     -p:OverseeServerUrl=https://<name>.onrender.com `
     --artifacts-path build\agent -o build\agent\out
   ```

   Hand the exe over directly. Publishing it to the download page works until the next restart
   wipes it.
3. Within a couple of minutes the machine appears on the review pages with its screenshots.
