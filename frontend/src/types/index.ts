import type { CloudUsage } from "@/lib/cloudUsage";
// Bounding box with rotation
export interface BoundingBox {
  id: string;
  centerX: number;
  centerY: number;
  width: number;
  height: number;
  angle: number; // degrees
}

// Detection status for files
export type DetectionStatus = 'pending' | 'detecting' | 'detected' | 'failed';

// Uploaded file state
export interface UploadedFile {
  pages?: Record<number, Pick<UploadedFile, "boxes" | "detectionStatus" | "imageWidth" | "imageHeight">>;
  sessionId: string;
  filename: string;
  pageCount: number;
  currentPage: number;
  imageWidth: number;
  imageHeight: number;
  boxes: BoundingBox[];
  detectionStatus: DetectionStatus;
}

// Source tracking for cropped images
export interface ImageSource {
  sessionId?: string;
  fileIndex: number;
  filename: string;
  page: number;
  boxId: string;
}

// Cropped image result
export interface CroppedImage {
  cropId?: string;
  manualRotation?: number;
  id: string;
  data: string; // base64
  width: number;
  height: number;
  rotationApplied: number;
  name: string; // custom name for download
  nameEdited?: boolean; // true once the user typed this name by hand
  source: ImageSource;
  dateTaken: string | null; // YYYY-MM-DD format for EXIF
}

// Detection mode
export type DetectionMode =
  | "scansplitterv3"
  | "scansplitterv4"
  | "scansplitterv5"
  | "scansplitterv7"
  | "scansplitterv8"
  | "openrouter"
  | "gridzoom"
  | "album-splitter";

export type AlbumLayout = "auto" | "single" | "spread";

export type EdgeCleanupMode = "off" | "conservative" | "tight";

// Detection settings
export interface DetectionSettings {
  minArea: number; // percentage
  maxArea: number; // percentage
  autoRotate: boolean;
  edgeCleanupMode: EdgeCleanupMode;
  autoDetect: boolean; // auto-detect on upload
  detectionMode: DetectionMode;
  albumLayout: AlbumLayout;
  /** Grid + zoom model preset id; null/undefined = the server default. */
  gridzoomPreset?: string | null;
}

// Naming pattern for batch export
export interface NamingPattern {
  pattern: string; // e.g., "{album}_{n}"
  albumName: string;
  startNumber: number;
}

// API response types
export interface UploadResponse {
  session_id: string;
  filename: string;
  page_count: number;
  image_width: number;
  image_height: number;
}

export interface DetectResponse {
  boxes: Array<{
    id: string;
    center_x: number;
    center_y: number;
    width: number;
    height: number;
    angle: number;
  }>;
  image_url: string;
  /** Models and cost when a cloud detector ran; null for local detectors. */
  cloud?: CloudUsage | null;
}

export interface CropResponse {
  images: Array<{
    id: string;
    data: string;
    width: number;
    height: number;
    crop_id?: string;
    rotation_applied: number;
  }>;
}

// Downloadable model keys (backend `/api/models/*`)
export type ModelKey =
  | "orientation"
  | "mobilesam_encoder"
  | "mobilesam_decoder"
  | "v8_encoder";

export type ModelDownloadStatus = "missing" | "downloading" | "ready" | "error";

export interface ModelStatus {
  key: ModelKey;
  status: ModelDownloadStatus;
  progress: number; // 0-100
  downloaded_bytes: number;
  total_bytes: number;
  size_desc: string;
  filename: string;
  label: string;
  error?: string | null;
}
