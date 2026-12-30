# Phase 4 Spec — Library Delivery

> September 2026: [Approved audit hardening contract](audit-hardening-2026-09.md) supersedes conflicting storage, confidence, lifecycle and export behavior below.

*Status: complete on branch `quality-overhaul` (2026-07-11).*
*This document is the binding contract between backend and frontend work. If the
implementation must deviate, update this file in the same commit.*

## Goal

Build one canonical, provenance-carrying artifact set from approved project
photos and either download it as a ZIP or explicitly deliver it to a watched
folder, Immich, or Nextcloud.

## Invariants

- Only boxes from `approved` and `auto_approved` scans are exported.
- Originals are never changed. Access copies and optional masters are derived
  in memory from stored geometry and effective restoration settings.
- Client-derived folder components pass through `sanitize_name`; ZIP/local
  paths remain contained. Credentials are request-scoped and never persisted.
- GPS coordinates enter EXIF and JSON manifests only when the current export or
  delivery request sets `include_gps: true`; the stored project setting is only
  a frontend default.
- Folder delivery is available only in local mode. Every network delivery is an
  explicit background job.

## Canonical export request

`POST /api/projects/{pid}/export` accepts this partial body and returns
`202 {"job_id"}`. Missing project is `404`.

| Field | Type/default | Contract |
|---|---|---|
| `format` | string or null; project `settings.format` | Lowercased; `png` produces PNG access copies and every other current value follows the JPEG branch (`.jpg`). There is no explicit enum rejection in the current backend. |
| `quality` | integer or null; project `settings.quality` | Passed to JPEG encoding; request type errors are `422`. There is no explicit range check or `400` validation. |
| `include_gps` | boolean or null; backend default false | When omitted/null, the backend uses false rather than the stored project value. True gates both derivative GPS EXIF and manifest latitude/longitude. |
| `master_format` | `png`, `tiff`, or null; project setting | Other/case-mismatched values return `400`. Null means no master. |
| `organize_folders` | boolean or null; project setting | Enables metadata-derived access/master subfolders. |
| `manifest_format` | `json`, `csv`, `both`, or null; project setting | Other/case-mismatched values return `400`. Null means no manifest. |

The job result exposes `download_url`; that URL returns `application/zip`.

`POST /api/projects/{pid}/scans/{sid}/export` accepts the same body and returns
the same job contract, but includes only the selected scan's boxes regardless
of review status. It returns `400` when the scan has no boxes. This powers the
review screen's immediate **Crop page** download; project-wide export remains
restricted to approved and auto-approved scans.

## ZIP layout and naming

```text
<album>/<year>/<event>/<custom_photo_name | source_stem_box_index>.jpg|png
masters/<album>/<year>/<event>/<custom_photo_name | source_stem_box_index>.png|tif
digitization-manifest.json
digitization-manifest.csv
```

- Metadata folders are ordered album, four-digit year from `date`, event;
  a per-photo date sets the year for that photo. Absent components are skipped. Each present component uses `sanitize_name`.
  If all are absent the folder is `Unsorted`.
- Folder organization applies to access copies and masters. Masters always
  have the top-level `masters/` prefix.
- With organization disabled, access copies are at ZIP root and masters under
  `masters/`.
- A non-empty per-photo filename is used as the output stem for both access and
  master copies. It is stripped of any supplied extension and passed through
  `sanitize_name`. Otherwise the safe source filename stem plus 1-based box
  index remains the default. Collisions receive `_2`, `_3`, and so on.
- TIFF masters are deliberately uncompressed: Pillow cannot combine TIFF
  compression with nested EXIF plus XMP tag 700 in this implementation.

## Manifest contract

JSON is an array of records with:

| Field | Value |
|---|---|
| `project_id` | Project id. |
| `scan_id` | Source scan id. |
| `box_id` | Stored photo box id. |
| `source` | Original uploaded filename. |
| `output` | Access-copy path in the artifact set. |
| `master` | Master path, or null. |
| `sha256` | SHA-256 of the access-copy bytes. |
| `metadata` | Full normalized scan metadata with any per-photo caption and date overrides, except latitude/longitude are removed unless this request has `include_gps: true`. |
| `restoration` | Effective merged project settings plus per-box overrides used for the derivative. |

CSV contains the columns `project_id,scan_id,box_id,source,output,master,sha256`.
`both` writes both fixed filenames shown above.

## Delivery API

`POST /api/projects/{pid}/deliver` returns `202 {"job_id"}`. The job result is
`{target,count}`. Job-time HTTP failures retain `error_status` and
`error_detail` in the shared job record.

Common optional fields are `include_gps` (default false), `master_format`
(default null in the request model), `organize_folders` (default true),
`manifest_format` (default `both`), and `overwrite` (default false).
`master_format` and `manifest_format` use the same lowercase-only enums and
return `400` before queueing when invalid. An unknown target is `400`.

| Target | Required/request fields | Delivery behavior and errors |
|---|---|---|
| `folder` | `target: "folder"`, non-empty `destination`; optional `overwrite` | Outside local mode returns `403`. Destination must already be a directory; missing/empty or nonexistent is `400`. The canonical ZIP is expanded beneath it. If any target exists and overwrite is false, the job fails `409` and lists sorted conflicting artifact names; no files are written before that conflict check. True permits replacement. |
| `immich` | `target: "immich"`, non-empty `server_url`, `api_key` | URL must be HTTP(S), else `400`. Only access `.jpg`, `.jpeg`, and `.png` images are built/uploaded for this target: masters, manifests, and folder organization are disabled. Follows Immich's generated OpenAPI upload contract: multipart `POST {server}/api/assets` (or `{server}/assets` when the supplied root already ends in `/api`) with `x-api-key`; `assetData`, `fileCreatedAt`, `fileModifiedAt`, filename, and metadata are included. The asset part uses its real `image/jpeg` or `image/png` MIME type. Both response status `200` and `201` are success; other/network failures become `502`. |
| `nextcloud` | `target: "nextcloud"`, non-empty `base_url`, `username`, `password`; optional `folder` default `ScanSplitter` | `base_url` must be the HTTP(S) WebDAV files root, conventionally `https://host/remote.php/dav/files/USERNAME`. Each artifact is Basic-authenticated `PUT` below the requested folder. Both `X-NC-WebDAV-Auto-Mkcol: 1` and `X-NC-WebDAV-AutoMkcol: 1` are sent. On PUT `409`, the client issues `MKCOL` per path segment (accepting existing-collection `405`) and retries. Other/network failures become `502`. |

All string request values are trimmed before required-field validation. Passwords
and API keys are never written to `project.json`. A request may set
`remember_credentials: true` to save an Immich or Nextcloud connection in the
current user's operating-system credential store, or
`use_saved_credentials: true` to merge a saved connection with explicit
non-empty request fields. Explicit fields win. Both options return `403` outside
local mode, and a missing saved connection is `400`.

`GET /api/delivery-credentials/{immich|nextcloud}` returns whether a connection
is saved and its non-secret URL/username/folder fields. API keys and passwords
are never returned. `DELETE` on the same route forgets the connection. Keyring
backend failures are reported as `storage_available: false` by GET and as `503`
when a save/delete/use operation requires the unavailable vault. ScanSplitter
stores one connection per delivery target under the `ScanSplitter delivery`
system-vault service.

## Frontend

The project overview stores access format/quality, master choice, folder
organization, manifest choice, and GPS preference as UI defaults and submits
them explicitly for export/delivery. Export uses the shared progress/download
flow.

The Delivery dialog selects watched folder, Immich, or Nextcloud; shows only
that target's required fields; offers overwrite only for folder delivery;
labels the Nextcloud field as the WebDAV files URL; offers secure remember,
reuse, update, and forget controls without displaying a saved secret; tells
Immich users to grant only `asset.upload` and accepts a server base URL with or
without `/api`; falls back to one-time entry when the system vault is
unavailable; remembers the last selected delivery target as a non-secret local
browser preference; and displays shared job progress/errors.

## Testing

- `tests/test_projects.py`: masters/folder layout/manifests, metadata privacy,
  lowercase enum validation, canonical folder delivery, local validation, and
  overwrite conflict behavior.
- `tests/test_delivery.py`: archive iteration/path validation, authenticated
  Immich and Nextcloud requests, both auto-MKCOL headers, 409 MKCOL fallback,
  and watched-folder all-before-write conflict detection.
- `tests/test_credentials.py`: system-vault round trips, secret-free API
  responses, server-side saved-credential merging, and local-mode enforcement.
- Frontend unit tests cover serialized auto-detection, automatic naming, the
  bounded wrapping tab strip, and preferred delivery-target persistence. Lint
  and production build remain clean.

## Non-goals

Multiple credential profiles per target, automatic/scheduled network delivery,
remote library deletion or synchronization, source replacement, and TIFF
compression.

## Optional archive bundle export

The reviewed Project ZIP endpoint also supports the consumer-independent
[archive bundle v1](archive-bundle-v1.md). It is a separate optional download
format; delivery targets and their canonical artifacts remain unchanged.
Quick and immediate per-scan exports retain the existing image workflow.
