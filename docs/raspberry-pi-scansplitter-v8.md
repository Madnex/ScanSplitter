# ScanSplitter V8 on Raspberry Pi

This extension adds ScanSplitter V8 photo detection based on image-splitter.
V8 is the default in Quick Mode, new projects, the API, and the CLI. Existing
projects retain their saved detection settings.

## Scan and export workflow

1. In **Quick** or **Projects**, select **Browse scanner folder** and open an
   original scan directly from the Raspberry Pi. Review and adjust the detected
   crop boxes before exporting.
2. Set the capture date on each photo. In Projects, open the scan in **Review**
   and use **Capture date** on the relevant crop.
3. In Quick Mode, use the folder export. In Projects, use **Delivery → Watched
   folder** to export all project crops, including unapproved ones. The server
   writes each dated photo under `YYYY/MM` and each undated photo under
   `unbekannt` (unknown). The server chooses the output directory at startup.
4. The Pi's systemd timer copies the exported files to
   `hans-onedrive:Fotos/Scans`. It preserves the subdirectories and does not
   delete OneDrive files when a local copy is removed.

A project folder export also copies the original scans directly to the configured
OneDrive archive using rclone. A multi-page PDF is copied once. The project
export keeps local originals and can replace changed files with the same name
in the archive. Enable **Allow overwriting existing files** when you also want
to replace existing crops in the local output directory. If manifest generation
is enabled, each folder export creates uniquely named JSON and/or CSV files.

**Archive original** is a separate action for a scan selected in the scanner
folder. After confirmation, ScanSplitter copies the file to the archive and
removes the local original only after the copy succeeds. A changed file with
the same name can be replaced.

**Delete original** removes the selected scan from the local inbox after
confirmation. **Clean up** previews local scans and exported images, then
deletes the selected batch after confirmation. This also includes files that
have not been uploaded. The cleanup only affects the Pi.

## ScanSplitter container

Use Raspberry Pi OS with Docker and the Compose plugin. Set up the OneDrive
remote in rclone and create the host folders for scans, exports, and project
data before starting Compose.

Copy `deploy/profile.env.example` to a file outside this repository, such as
`$HOME/.config/scansplitter/profile.env`, and configure the values for your Pi.
Use `id -u` and `id -g` to look up the account IDs. The account must have read
and write access to the mounted folders. The directory set in
`SCANSPLITTER_RCLONE_DIR` must contain `rclone.conf`.

```bash
docker compose --env-file "$HOME/.config/scansplitter/profile.env"   -p scansplitter-v8 up -d --build
curl -fsS http://127.0.0.1:8766/api/models/status
```

Run Compose from a shell without old exported `SCANSPLITTER_*` values because
shell variables take precedence over the profile file. Stop an older
ScanSplitter process on port 8766 before starting the container. The data
directory mounted at `/data` holds project data and the persistent model cache.

For a second user, use the same image with a distinct Compose project name,
backend port such as 8767, scanner inbox, output directory, and project data
directory. Configure the intended OneDrive archive and rclone credentials for
that profile. If the second user's crops should also sync automatically, give
that output directory its own rclone copy job and destination.

## HTTPS and per-user authentication

The Caddy example exposes `https://192.168.0.53:8443/` for the first user.
Port 8444 is reserved for the second user. ScanSplitter remains bound to
loopback, and Paperless keeps its existing address.

For a new installation, set up a private configuration directory:

```bash
export SCANSPLITTER_CADDY_DIR="$HOME/scansplitter-proxy"
mkdir -p "$SCANSPLITTER_CADDY_DIR/credentials"
cp deploy/Caddyfile.example "$SCANSPLITTER_CADDY_DIR/Caddyfile"
docker run --rm -it caddy:2 caddy hash-password
```

Save the username and generated bcrypt hash on one line, separated by a space,
in `$SCANSPLITTER_CADDY_DIR/credentials/admin.accounts`. For the second profile,
use a different password in `second.accounts` and enable the second site block
in the Caddyfile. Keep both credential files outside Git.

Existing Caddy installations can keep their current configuration. If you
switch to the provided Caddy Compose file, reuse the
`scansplitter-caddy-data` volume to preserve the local certificate authority.
On a new installation, create the volume with
`docker volume create scansplitter-caddy-data`.

Validate the configuration before starting it:

```bash
docker compose -p scansplitter-caddy -f deploy/compose.caddy.yaml run   --rm --no-deps caddy caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile
```

If the standalone `scansplitter-proxy` container is still running, stop it to
free port 8443. Keep it available until you have tested the Compose deployment.

```bash
docker compose -p scansplitter-caddy -f deploy/compose.caddy.yaml up -d
docker compose -p scansplitter-caddy -f deploy/compose.caddy.yaml ps
```

Allow TCP 8443 from the local network in the Pi's firewall. Add TCP 8444 when
the second profile is ready. Client PCs must trust the local Caddy certificate
authority. Transfer only the public `root.crt` from
`/data/caddy/pki/authorities/local/` over the Pi's SSH connection. Test each
profile by signing in, opening a scan, and exporting a photo.

## What belongs in Git

Commit the source code, Dockerfile, Compose templates, example profile, Caddyfile
example, and this guide. Keep active configuration, password hashes, private
keys, rclone configuration and tokens, project data, and scans on the Pi.
Review `git diff --cached --name-only` and `git diff --cached --check` before
pushing.
