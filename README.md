<p align="center">
  <img src="https://raw.githubusercontent.com/madnex/scansplitter/main/frontend/public/logo.png" alt="ScanSplitter Logo" width="200">
</p>

<h1 align="center">
  <span>Scan</span><span style="color: #6b7280;">Splitter</span>
</h1>

<p align="center">
  <a href="https://pypi.org/project/scansplitter/"><img alt="PyPI" src="https://img.shields.io/pypi/v/scansplitter"></a>
  <a href="https://pypi.org/project/scansplitter/"><img alt="Python versions" src="https://img.shields.io/pypi/pyversions/scansplitter"></a>
  <a href="LICENSE"><img alt="License: GPLv3" src="https://img.shields.io/badge/License-GPLv3-blue.svg"></a>
</p>

Automatically detect, split, and rotate multiple photos from scanned images.

Drop a scan containing multiple photos and get individual, correctly-oriented images back.

<p align="center">
  <img src="https://raw.githubusercontent.com/madnex/scansplitter/main/frontend/public/screenshot.png" alt="ScanSplitter Screenshot" width="800">
</p>

## Quick Start

**One-time setup** - Install [uv](https://docs.astral.sh/uv/):
```bash
curl -LsSf https://astral.sh/uv/install.sh | sh
```

**Run ScanSplitter** (no clone needed):
```bash
uvx --python 3.14 scansplitter api
```

(`--python 3.14` matters only if your default Python is 3.15, which the ONNX runtime
does not support yet; uv downloads 3.14 if needed.)

Opens at http://localhost:8000 - drag & drop your scans and export cropped photos.
If port 8000 is already in use, pick another:
```bash
uvx --python 3.14 scansplitter api --port 8001
```

## Features

- **Multiple detection modes** - Split individual photos or preserve complete physical album pages with Album Splitter
- **Interactive editing** - Adjust, rotate, and resize bounding boxes before cropping
- **Auto-rotation** - Detects and corrects 90°/180°/270° rotations
- **PDF support** - Extract and process pages from PDF files
- **Persistent projects** - Import large collections, review only uncertain scans, and continue across restarts
- **Archival workflow** - Add dates, places, captions, people, restoration settings, lossless masters, and manifests
- **Web UI** - Modern React interface with Fabric.js canvas editor
- **CLI** - Batch process files from the command line

## Detection Modes & Models

### Photo detection (splitter)

- **ScanSplitterv7 (default)**: Builds on v5 (MobileSAM anchors plus texture and frame passes) and adds alternative v3/chroma proposals scored by their boundary step, per-side tightening onto the inner photographic edge so white and scalloped print borders are excluded, and relative rejection of prints seen through glassine sleeves. Needs the MobileSAM models; see `docs/specs/detector-v7.md`.
- **ScanSplitterv5**: Combines conservative v3/MobileSAM anchors with color-independent texture and frame passes. Agreeing texture rectangles tighten crops, multiple texture islands split merged page proposals, closed frames recover pale photographs, and tightly prompted segmentation verifies candidates near scan edges. Conflicting evidence falls back to the conservative anchor.
- **ScanSplitterv4**: The previous tightly prompted MobileSAM detector, retained for comparisons and existing saved projects.
- **ScanSplitterv3**: A model-free, background-aware OpenCV detector for album pages and low-contrast scans. It models paper/platen colors in Lab space, finds dense non-background regions, separates touching prints at narrow gutters, and snaps boxes to long physical edges.
- **AI · Claude Haiku (`llm-hybrid`, most accurate)**: Sends the scan, with a coordinate grid drawn on it, to Claude Haiku 5.5, which returns the corners of every print and then checks its own boxes once. Each edge is then moved onto the real print edge on your computer. On the held-out test set it reaches a box quality of 0.94 (v7: 0.57). It handles dense grids of small portraits, oval mats, dark pages and clippings, and it skips prints that only show through tissue interleaves. It costs about **$0.0015 per scan** (1,000 scans ≈ $1.50), billed by your provider. This mode is not local: each complete scan is uploaded to the provider. Spec: `docs/specs/llm-hybrid-detector.md`.
- **Cloud AI · OpenRouter (experimental)**: The older single-pass vision-model detector (`OPENROUTER_MODEL`, default `google/gemini-3.7-flash`), without local edge refinement. It also uploads the complete scan.

### Setting up AI detection

You need your own API key from [OpenRouter](https://openrouter.ai/settings/keys) (one
key for many models) or from [Anthropic](https://platform.claude.com/settings/keys).
Add the key in one of three ways:

1. **In the app**: choose *Detection → AI · Most accurate* and paste the key into the
   field that appears. ScanSplitter stores it in your system keychain (macOS Keychain,
   Windows Credential Manager or Secret Service on Linux). It is never sent back to the browser.
2. **On the command line**: `scansplitter ai-key set openrouter` (or `anthropic`) asks
   for the key without echoing it. `scansplitter ai-key status` shows what is configured,
   and `scansplitter ai-key remove openrouter` forgets the key.
3. **As an environment variable**: set `OPENROUTER_API_KEY` or `ANTHROPIC_API_KEY`.
   This takes precedence over the keychain. Use it on servers: when ScanSplitter
   is bound to a non-local address, keys cannot be changed from the browser.

If both providers have a key, the one saved last is used. You can override this with
`SCANSPLITTER_HYBRID_PROVIDER=openrouter|anthropic`, and choose another model with
`SCANSPLITTER_HYBRID_MODEL`.
To use AI detection from the command line, run
`scansplitter process scans/*.jpg -o out/ --detection-mode llm-hybrid`.

Successful responses are cached under `~/.scansplitter/llm-cache/` (or under
`SCANSPLITTER_DATA_DIR`), so detecting the same scan again costs nothing. The cache
stores only the model's JSON coordinates, never scan images or API keys. Set
`SCANSPLITTER_LLM_CACHE=0` to force fresh requests, or set `SCANSPLITTER_LLM_CACHE_DIR`
to choose another cache directory. When developing from a clone, you can also put the
keys in `.env` (see `.env.example`) and start the app with `./scripts/openrouter.py serve`.

### Whole album pages

- **Album Splitter**: Detects the physical page instead of its mounted photos, preserving handwriting, tape, patina, spacing, and page context while cropping away the surface around the album. It distinguishes the content-bearing leaf from a facing page or translucent interleaf. Choose **Auto**, **One physical page**, or **Two-page spread / split in half**. It runs locally without a model download and disables photo-oriented edge cleanup so page margins are not lost.

ScanSplitterv4/v5 use the MIT-licensed [MobileSAM](https://github.com/ChaoningZhang/MobileSAM) architecture and checksum-pinned ONNX exports from [Acly/MobileSAM](https://huggingface.co/Acly/MobileSAM). The models total about 43MB, download on first use, and run locally with ONNX Runtime; images stay on the local machine.

### Auto-rotation model

- **Orientation model**: An EfficientNetV2-based ONNX classifier that predicts the correct 0°/90°/180°/270° rotation for each cropped photo. ScanSplitter may fall back to classic heuristics if the model can’t be loaded.

### Model downloads

Model-backed features download their weights on first use (MobileSAM totals about 43MB and the orientation model is about 80MB). The web UI shows download progress while this is happening.

## Installation Options

### Option 1: Run directly with uvx (recommended)

No installation needed - just run:
```bash
uvx --python 3.14 scansplitter api
```

### Option 2: Install with pipx

```bash
pipx install scansplitter
scansplitter api
```

### Option 3: Install from source

```bash
git clone https://github.com/madnex/scansplitter
cd scansplitter
uv sync
uv run scansplitter api
```

## Usage

### Web Interface

```bash
scansplitter api
# or: uvx --python 3.14 scansplitter api
```

Opens at http://localhost:8000 with:
- Drag & drop file upload (images and PDFs)
- Interactive bounding box editor (drag, resize, rotate)
- Multi-file support with tabs
- Current-scan or one-click all-scan cropping
- PDF page navigation
- JPEG or lossless PNG export

The web interface has two modes:

- **Quick** processes an ad-hoc set of scans and exports the current results.
- **Projects** keeps a named collection on disk, detects bulk uploads in the
  background, and tracks review, metadata, restoration, and delivery settings.

### Projects workflow

Projects are intended for larger collections that may take more than one
session to finish:

1. Open **Projects**, create a named project, and add images or PDFs. PDF pages
   become individual scans. Detection starts in the background.
2. ScanSplitter automatically approves clear detections and marks uncertain
   scans **CHECK**. Use **Start review** or open a scan from the grid.
3. In review, adjust the photo boxes when necessary and choose **Approve**.
   Press `Enter` to approve and advance, or use the arrow keys to move through
   the queue. The sidebar shows each crop and lets you give it an individual
   filename or caption. **Crop page** immediately downloads only the current
   page's crops; **Re-detect** runs detection again for the current scan.
4. Add collection or per-scan metadata such as dates, places, captions, people,
   album/roll, and event. Front/back pairing links a photographed print's
   reverse side to its front; record any inscription manually in the caption.
5. Optionally enable non-destructive deskew, color/fade correction, or 2×
   upscale. Select a crop and choose **Compare** to preview it without
   changing the stored scan; each photo can override the project defaults.
6. Export approved photos as JPEG or lossless PNG. Projects can also create a
   PNG/TIFF master, organize files by metadata, include a JSON/CSV manifest, or
   deliver to a watched folder, Immich, or Nextcloud WebDAV.

#### Connect Immich

ScanSplitter only uploads approved JPEG or PNG access copies. It does not read,
modify, or delete assets already stored in Immich, so its API key needs only the
`asset.upload` permission:

1. Sign in to Immich as the user who should own the uploaded photos.
2. Open **Account Settings → API Keys** and create a key named, for example,
   `ScanSplitter`.
3. Choose custom/scoped permissions and enable only **`asset.upload`**. Do not
   grant `all`, asset deletion, or administrator permissions.
4. In ScanSplitter, open the project, choose **Deliver → Immich**, and enter:
   - **Immich server:** the public base URL, such as
     `https://photos.example.com`. A URL ending in `/api` also works.
   - **API key:** the key created above.
5. To avoid entering the connection again, enable **Remember this connection
   securely**. The API key is stored in the operating system credential vault,
   never in the project or browser storage. If no supported vault is available,
   ScanSplitter keeps using one-time credential entry.
6. Choose **Deliver**. Saved credentials can later be reused, updated, or
   forgotten from the Delivery dialog. Saved-secret features are available
   only while ScanSplitter runs in local mode.

The uploaded photos belong to the Immich user who created the API key. If
delivery returns `401` or `403`, check that the key is valid and has
`asset.upload`. A reverse proxy must allow `POST` requests and the size of the
photos being uploaded to Immich's `/api/assets` endpoint.

Flags explain why a scan needs review. They can report that no photo was found,
a box touches a scan edge, a box has an unusual aspect ratio or size, or boxes
overlap. Each scan is evaluated independently, so pages may contain different
numbers of photos. Review mode also shows every cropped photo on the page. Give
an individual crop a filename or record a written note such as "Kirmes 1952";
blank filenames continue to use the automatic source-name and photo-index rule.
Flags are warnings rather than hard errors: correct the boxes if needed, then
approve the scan. Only approved and automatically approved scans are exported.

Projects persist under `~/.scansplitter/projects/`. Set
`SCANSPLITTER_DATA_DIR` to use another data directory. Original project scans
remain untouched by metadata, restoration, and export operations. ScanSplitter
is designed as a local, single-user application and does not provide an
authentication layer for a publicly exposed server.

For implementation details, see the [roadmap](docs/ROADMAP.md) and the binding
[feature specifications](docs/specs/).

### Command Line

```bash
# Process a scanned image
uv run scansplitter process scan.jpg -o ./output/

# Process a PDF
uv run scansplitter process document.pdf -o ./output/

# Multiple files
uv run scansplitter process scan1.jpg scan2.png -o ./output/

# Options
uv run scansplitter process scan.jpg \
  --no-rotate \
  --min-area 5 \
  --max-area 70 \
  --detection-mode scansplitterv7 \
  --format jpg \
  -o ./output/
```

**CLI Options:**

| Option | Description |
| ------ | ----------- |
| `-o, --output` | Output directory (default: `./output`) |
| `--no-rotate` | Disable auto-rotation |
| `--min-area` | Minimum photo size as % of scan (default: 2) |
| `--max-area` | Maximum photo size as % of scan (default: 80) |
| `--detection-mode` | `scansplitterv7` (default), `scansplitterv5`, `scansplitterv4`, `album-splitter`, or `scansplitterv3` (Cloud AI is available in Quick, Projects, and the API, but not this batch command) |
| `--album-layout` | Album mode: `auto` (default), `single`, or `spread` |
| `--format` | Output format: `png` or `jpg` (default: png) |

## How It Works

1. **Photo detection** - Runs the selected local, album-page, or optional OpenRouter detector to produce rotatable bounding boxes.
2. **Interactive adjustment** - You can refine boxes in the web UI before cropping.
3. **Cropping** - Extracts rotated regions using the adjusted boxes.
4. **Auto-rotation (optional)** - Uses the orientation model (with fallbacks) to fix 90°/180°/270° rotations.

## Credits

ScanSplitter depends on excellent open models and upstream work:

- **Orientation model (EfficientNetV2)** is downloaded from Duarte Barbosa’s deep image orientation detection project (with a ScanSplitter backup mirror) — https://github.com/duartebarbosadev/deep-image-orientation-detection

## Development

### Frontend Development

```bash
# Start API server
uv run scansplitter api --reload

# In another terminal, start frontend dev server
cd frontend
npm install
npm run dev
```

Frontend runs on http://localhost:5173 with hot reload, proxying API requests to :8000.

### Build Frontend

```bash
cd frontend
npm run build
```

Builds to `src/scansplitter/static/`, which FastAPI serves automatically.

### Portable archive bundles

Project Export offers an optional **Archive bundle** with full scans, crops,
checksums, geometry and provenance, plus optional untouched originals. It is a
public file format for any compatible consumer and has no receiving-app dependency.
See [the v1 format specification](docs/specs/archive-bundle-v1.md).
