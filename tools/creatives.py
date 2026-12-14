"""Ad catalog, media files and video segment metrics (DESIGN.md §6.2)."""
from config import DATASET
from tools.db import in_clause, rows


def _with_media(ad):
    # media_path may list several files, one per line (carousels); paths are relative to dataset/.
    paths = [p.strip() for p in (ad.get("media_path") or "").splitlines() if p.strip()]
    ad["media"] = [{"path": p, "exists": (DATASET / p).is_file(),
                    "kind": "video" if p.lower().endswith(".mp4") else "image"} for p in paths]
    return ad


def ads_for_campaign(campaign_id, source="campaign"):
    return [_with_media(a) for a in rows(
        "SELECT * FROM ads.ads WHERE campaign_id = ? AND ad_source = ? ORDER BY ad_id", (campaign_id, source))]


def ad(ad_id):
    rs = rows("SELECT * FROM ads.ads WHERE ad_id = ?", (ad_id,))
    return _with_media(rs[0]) if rs else None


def video_segments(delivery_ids, as_of):
    """Segment rows with reported_on <= as_of. Timestamps are millisecond offsets into the source video."""
    if not delivery_ids:
        return []
    q, vals = in_clause(delivery_ids)
    return rows(f"SELECT * FROM video_segment_metrics.video_segment_metrics WHERE reported_on <= ? "
                f"AND delivery_id IN ({q}) ORDER BY delivery_id, segment_start_ms", (as_of, *vals))
