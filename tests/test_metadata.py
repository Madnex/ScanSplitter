import io

import piexif
import pytest
from PIL import Image

from scansplitter.metadata import (
    insert_xmp,
    metadata_defaults,
    normalize_metadata_patch,
    normalize_photo_date,
    photo_metadata,
)


def test_normalizes_partial_metadata_and_people():
    result = normalize_metadata_patch(
        {"date": "1975-06-01", "date_precision": "season", "people": [" Ada ", "ada", "Bob", ""]}
    )
    assert result["date"] == "1975-06-01"
    assert result["people"] == ["Ada", "Bob"]
    assert result["caption"] is None


def test_partial_update_preserves_values_and_null_clears():
    current = metadata_defaults()
    current.update({"caption": "At the beach", "album": "Roll 4"})
    result = normalize_metadata_patch({"caption": None}, current)
    assert result["caption"] is None
    assert result["album"] == "Roll 4"


@pytest.mark.parametrize(
    "patch",
    [
        {"date": "1975"},
        {"date": "1975-02-30"},
        {"date_precision": "week"},
        {"latitude": 51.2},
        {"latitude": 91, "longitude": 4},
        {"latitude": 51, "longitude": 181},
        {"caption": "x" * 2001},
    ],
)
def test_rejects_invalid_metadata(patch):
    with pytest.raises(ValueError):
        normalize_metadata_patch(patch)


def _jpeg_with_exif() -> bytes:
    output = io.BytesIO()
    exif = piexif.dump(
        {
            "0th": {},
            "Exif": {piexif.ExifIFD.DateTimeOriginal: b"1975:06:01 00:00:00"},
            "GPS": {},
            "1st": {},
            "thumbnail": None,
        }
    )
    Image.new("RGB", (10, 10)).save(output, "JPEG", exif=exif)
    return output.getvalue()


def test_jpeg_xmp_follows_exif_and_oversize_is_omitted():
    original = _jpeg_with_exif()
    result = insert_xmp(original, b"<xmp>metadata</xmp>")
    assert result.index(b"Exif\x00\x00") < result.index(b"http://ns.adobe.com/xap/1.0/")
    assert insert_xmp(original, b"x" * 70_000) == original


def test_photo_date_replaces_all_scan_date_fields():
    scan = {**metadata_defaults(), "date": "1980-01-01", "date_precision": "circa",
            "date_label": "circa 1980", "caption": "Page", "album": "Family"}
    own = photo_metadata(scan, {"date": "1952-06-14", "date_precision": "day"})
    assert (own["date"], own["date_precision"], own["date_label"]) == ("1952-06-14", "day", None)
    assert (own["caption"], own["album"]) == ("Page", "Family")
    worded = photo_metadata(scan, {"date_label": "before the war"})
    assert (worded["date"], worded["date_precision"], worded["date_label"]) == (None, None, "before the war")
    assert photo_metadata(scan, {}) == scan
    assert scan["date"] == "1980-01-01"


def test_normalize_photo_date_keeps_only_set_fields():
    assert normalize_photo_date({"x": 1, "date": "1952-01-01", "date_precision": "year", "date_label": " "}) == {
        "date": "1952-01-01", "date_precision": "year",
    }
    assert normalize_photo_date({"date": "", "date_precision": "year"}) == {}
    for bad in ({"date": "1952"}, {"date": 1952}, {"date": "1952-01-01", "date_precision": "decade"}):
        with pytest.raises(ValueError):
            normalize_photo_date(bad)
