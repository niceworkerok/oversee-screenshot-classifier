# Updating Oversee — the operator's runbook

This is the checklist for after you change code: how to get a server change live, and how to roll a
new agent build out to your developers. Keep it next to you when you deploy.

The mental model in three lines:

- **Server change** (Python, templates, settings) → restart the server. Agents need nothing; they
  poll and pick things up on their own.
- **Agent change** (anything under `client/`) → rebuild with your address baked in, register it,
  and each developer machine uninstalls the old agent and installs the new one.
- **Model change** (you edited a Django model) → run the migration before you restart.

Two things are assumed in every command below, because they bite otherwise:

```powershell
# so uv uses the signed Python, not the one Smart App Control blocks:
$env:UV_PYTHON_PREFERENCE = "only-system"   # or run `setx UV_PYTHON_PREFERENCE only-system` once
```

and your server's LAN address is `http://192.168.154.158:8000` — change it below if your IP changes.

---

## A. Update the server

This covers any change under `server/`: a view, a template, a setting, a model.

1. **If you changed a model** (added or changed a field in any `models.py`), create and apply the
   migration:

   ```powershell
   cd D:\work\oversee\server
   uv run python manage.py makemigrations
   uv run python manage.py migrate
   ```

2. **Check it's healthy:**

   ```powershell
   uv run python manage.py check
   ```

3. **Restart the server** so it binds to the LAN and serves the new code:

   ```powershell
   # stop the running one with Ctrl+C, then:
   uv run python manage.py runserver 0.0.0.0:8000
   ```

   The dev server auto-reloads on a Python file change, so for a quick edit you often don't even
   need to restart — just refresh the page. You **do** need a restart after changing settings, the
   bind address, or installing a package.

That's it. Your developers' agents keep running and will see policy or state changes at their next
poll (within about a minute). You view the dashboard at `http://localhost:8000`.

---

## B. Update the agent

This covers any change under `client/`. There are three steps: build, register, roll out.

### B1. Build, with your server address baked in

```powershell
cd D:\work\oversee
dotnet publish client\Oversee.Agent\Oversee.Agent.csproj -c Release `
  -p:OverseeServerUrl=http://192.168.154.158:8000 `
  --artifacts-path build\agent -o build\agent\out
```

The `-p:OverseeServerUrl` is **not optional** — it's compiled into the exe, so the download needs no
config file and a developer can't repoint it. Omit it only for a throwaway local build you'll run
with a config file yourself.

### B2. Register it for download, with a new version number

```powershell
cd D:\work\oversee\server
uv run python manage.py publish_agent --file ..\build\agent\out\Oversee.Agent.exe --release-version 1.1.4 --name Oversee.Agent.exe
```

Bump the version each time (`1.1.3` → `1.1.4` → …). It's just a label, but it's how you tell on the
Users page which build a machine is actually running. The download page immediately starts serving
the new build.

### B3. Roll it out to each developer machine

There is **no auto-update yet** — running the new exe on a machine that already has the agent just
says "already set up" and changes nothing. So on each developer's PC, in an **elevated** PowerShell
(install needs admin anyway), remove the old one and install the new:

```powershell
Get-Process Oversee.Agent -ErrorAction SilentlyContinue | Stop-Process -Force
& 'C:\Program Files\Oversee\Oversee.Agent.exe' uninstall
Remove-Item 'C:\ProgramData\Oversee' -Recurse -Force -ErrorAction SilentlyContinue
```

Then download the new exe from `http://192.168.154.158:8000/download/` and run it (click **Yes** on
the Windows prompt). The `Remove-Item` line matters: it clears the old credentials and spool so the
new build enrols cleanly. It's especially required when the change touched credentials, enrolment,
or the server address.

---

## C. How to tell it worked

- **Server:** `http://localhost:8000` loads, and `manage.py check` printed "no issues".
- **Agent:** open the **Users** page. A freshly updated machine should show a recent "last heard
  from" (a heartbeat within a minute) and its screenshots should appear on the Screenshots page.
  If it still says "never", the agent isn't talking — check the keeper log on that machine at
  `C:\ProgramData\Oversee\Service\service.log`.

---

## D. The gotchas, learned the hard way

- **Smart App Control / Python.** If `uv run` dies with "An Application Control policy has blocked
  this file", that's SAC blocking uv's downloaded Python. Use `UV_PYTHON_PREFERENCE = only-system`
  with a signed Python installed (`winget install -e --id Python.Python.3.12`), or turn SAC off.
  SAC is Windows 11 only — it never exists on Windows 10.
- **Bind to `0.0.0.0`, view on `localhost`.** Running `runserver` on just the LAN IP means
  `localhost` won't respond; running on `0.0.0.0:8000` serves both. On your own PC always view it at
  `http://localhost:8000`, because loopback can't be intercepted by a VPN like Astrill.
- **Astrill on the developer machines** needs "allow local network access" on, or their agent can't
  reach your LAN server.
- **The firewall** must allow inbound TCP 8000 (`New-NetFirewallRule -DisplayName "Oversee 8000"
  -Direction Inbound -Action Allow -Protocol TCP -LocalPort 8000 -Profile Private,Domain`).
- **Downloaded exe is unsigned**, so Windows SmartScreen shows a blue box — click *More info → Run
  anyway*. This is expected until the build is code-signed.
- **The version label is your only visibility** into what's installed where. Always bump it, and
  check it on the Users page after a rollout.

---

## Quick reference

| You changed… | Do this |
|---|---|
| A view, template, or setting | Restart the server (section A) |
| A model (a field) | `makemigrations` + `migrate`, then restart (section A) |
| Anything in `client/` | Build + register + reinstall on each machine (section B) |
| Nothing, just want to see it | `http://localhost:8000` |
