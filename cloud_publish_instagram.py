#!/usr/bin/env python3
"""
24/7 Cloud Instagram + Facebook Page Reels Auto-Publisher (GitHub Actions)
Publishes due Reels directly to Instagram AND Facebook Pages via Meta rupload API
even when the user's laptop is completely OFF.
"""

import datetime as dt
import json
import os
import time
from pathlib import Path

import requests

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
GRAPH_API = "https://graph.facebook.com/v21.0"
QUEUE_FILE = Path("cloud_queue.json")


def get_graph_base(access_token: str) -> str:
    if access_token.startswith("IG"):
        return "https://graph.instagram.com/v21.0"
    return GRAPH_API


def publish_ig_reel(ig_user_id: str, access_token: str, video_path: Path, caption: str) -> str:
    base = get_graph_base(access_token)
    video_bytes = video_path.read_bytes()

    creation_id = None
    last_err = None
    for attempt in range(1, 4):
        r1 = requests.post(
            f"{base}/{ig_user_id}/media",
            data={
                "media_type": "REELS",
                "upload_type": "resumable",
                "caption": caption,
                "share_to_feed": "true",
                "access_token": access_token,
            },
            timeout=60,
        )
        if not r1.ok:
            last_err = f"Instagram container error ({r1.status_code}): {r1.text}"
            time.sleep(5)
            continue

        res1 = r1.json()
        creation_id = res1["id"]
        upload_uri = res1.get("uri") or f"https://rupload.facebook.com/ig-api-upload/v21.0/{creation_id}"

        r_up = requests.post(
            upload_uri,
            headers={
                "Authorization": f"OAuth {access_token}",
                "offset": "0",
                "file_size": str(len(video_bytes)),
                "Content-Type": "application/octet-stream",
            },
            data=video_bytes,
            timeout=300,
        )
        if r_up.ok:
            last_err = None
            break
        last_err = f"Instagram binary upload error ({r_up.status_code}): {r_up.text}"
        print(f"  [IG] Upload attempt {attempt}/3 failed, retrying in 8s... {last_err}")
        time.sleep(8)

    if last_err or not creation_id:
        raise RuntimeError(last_err or "Instagram upload failed")

    for _ in range(36):
        st = requests.get(
            f"{base}/{creation_id}",
            params={"fields": "status_code,status", "access_token": access_token},
            timeout=30,
        ).json()
        code = st.get("status_code")
        print(f"  [IG] Status: {code}")
        if code == "FINISHED":
            break
        if code == "ERROR":
            raise RuntimeError(f"Instagram processing error: {st}")
        time.sleep(5)
    else:
        raise RuntimeError("Instagram processing timed out.")

    r2 = requests.post(
        f"{base}/{ig_user_id}/media_publish",
        data={"creation_id": creation_id, "access_token": access_token},
        timeout=60,
    )
    if not r2.ok:
        raise RuntimeError(f"Instagram publish error ({r2.status_code}): {r2.text}")
    return r2.json()["id"]


def publish_fb_page_reel(page_id: str, page_token: str, video_path: Path, description: str) -> str:
    video_bytes = video_path.read_bytes()

    # 1. Start Facebook Page Reel upload session
    r1 = requests.post(
        f"{GRAPH_API}/{page_id}/video_reels",
        data={"upload_phase": "start", "access_token": page_token},
        timeout=60,
    )
    if not r1.ok:
        raise RuntimeError(f"FB Reel start error ({r1.status_code}): {r1.text}")

    res1 = r1.json()
    video_id = res1["video_id"]
    upload_url = res1.get("upload_url") or f"https://rupload.facebook.com/video-upload/v21.0/{video_id}"

    # 2. Upload MP4 bytes directly to Meta
    r_up = requests.post(
        upload_url,
        headers={
            "Authorization": f"OAuth {page_token}",
            "offset": "0",
            "file_size": str(len(video_bytes)),
        },
        data=video_bytes,
        timeout=300,
    )
    if not r_up.ok:
        raise RuntimeError(f"FB Reel upload error ({r_up.status_code}): {r_up.text}")

    # 3. Finish & Publish Reel on Facebook Page
    r3 = requests.post(
        f"{GRAPH_API}/{page_id}/video_reels",
        data={
            "upload_phase": "finish",
            "video_id": video_id,
            "video_state": "PUBLISHED",
            "description": description,
            "access_token": page_token,
        },
        timeout=60,
    )
    if not r3.ok:
        raise RuntimeError(f"FB Reel finish error ({r3.status_code}): {r3.text}")
    return str(video_id)


def main() -> None:
    if not QUEUE_FILE.exists():
        print("[INFO] cloud_queue.json not found. Nothing to publish.")
        return

    ig_creds = {
        "anurag": (os.getenv("IG_ANURAG_ACCOUNT_ID", "").strip(), os.getenv("IG_ANURAG_ACCESS_TOKEN", "").strip()),
        "premanand": (os.getenv("IG_PJS_ACCOUNT_ID", "").strip(), os.getenv("IG_PJS_ACCESS_TOKEN", "").strip()),
    }
    fb_creds = {
        "anurag": (os.getenv("FB_ANURAG_PAGE_ID", "").strip(), os.getenv("FB_ANURAG_PAGE_TOKEN", "").strip()),
        "premanand": (os.getenv("FB_PJS_PAGE_ID", "").strip(), os.getenv("FB_PJS_PAGE_TOKEN", "").strip()),
    }

    queue = json.loads(QUEUE_FILE.read_text(encoding="utf-8"))
    now = dt.datetime.now(IST)
    published_channels = set()
    changed = False

    for item in queue:
        ch = item["channel"]
        if item.get("instagram_status") != "pending" or ch in published_channels:
            continue

        due_time = dt.datetime.fromisoformat(item["scheduled_at"])
        if due_time > now + dt.timedelta(minutes=30):
            continue

        vpath = Path("videos") / item["cloud_video_filename"]
        ig_id, ig_token = ig_creds.get(ch, ("", ""))
        fb_id, fb_token = fb_creds.get(ch, ("", ""))
        caption = f"{item['caption']}\n\n{' '.join(item.get('hashtags', []))}"

        if not vpath.exists():
            print(f"[WARN] Video file missing in repo: {vpath}")
            continue
        if not (ig_id and ig_token):
            print(f"[SKIP] Missing Instagram Secrets for {ch}")
            continue

        print(f"[CLOUD IG] Publishing {ch} -> {vpath.name} (scheduled {item['scheduled_at']})")
        media_id = publish_ig_reel(ig_id, ig_token, vpath, caption)
        item["instagram_status"] = "published"
        item["instagram_media_id"] = media_id
        print(f"[PUBLISHED IG] {ch} -> Media ID: {media_id}")

        if fb_id and fb_token:
            try:
                print(f"[CLOUD FB] Publishing {ch} Page Reel -> {vpath.name}...")
                fb_vid = publish_fb_page_reel(fb_id, fb_token, vpath, caption)
                item["facebook_status"] = "published"
                item["facebook_video_id"] = fb_vid
                print(f"[PUBLISHED FB] {ch} -> Video ID: {fb_vid}")
            except Exception as exc:
                item["facebook_status"] = f"error: {exc}"
                print(f"[WARN FB] {ch} Page publish failed: {exc}")

        published_channels.add(ch)
        changed = True

        try:
            vpath.unlink()
            print(f"[CLEANUP] Removed {vpath.name} from cloud repo")
        except OSError:
            pass

        QUEUE_FILE.write_text(json.dumps(queue, ensure_ascii=False, indent=2), encoding="utf-8")

    if not changed:
        print(f"[INFO] No due Reels at {now.strftime('%Y-%m-%d %H:%M IST')}.")


if __name__ == "__main__":
    main()
