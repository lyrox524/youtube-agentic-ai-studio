"""Shotstack cloud renderer for YAAS still-image story videos."""
import os
import time
from pathlib import Path

import requests
from moviepy.editor import AudioFileClip

import config


def _headers():
    if not getattr(config, "SHOTSTACK_API_KEY", ""):
        raise RuntimeError("Shotstack API key is missing. Add it in Settings → API Connections.")
    return {"x-api-key": config.SHOTSTACK_API_KEY, "Accept": "application/json", "Content-Type": "application/json"}


def _env():
    return "stage" if getattr(config, "SHOTSTACK_ENV", "stage") != "v1" else "v1"


def _upload_file(path):
    """Use Shotstack Ingest signed upload URLs for local media assets."""
    base = f"https://api.shotstack.io/ingest/{_env()}"
    r = requests.post(base + "/upload", headers={"x-api-key": config.SHOTSTACK_API_KEY,
                                                   "Accept": "application/json",
                                                   "Content-Type": "application/json"},
                      json={"filename": os.path.basename(path)}, timeout=30)
    r.raise_for_status()
    payload = r.json()["data"]
    source_id = payload["id"]
    signed_url = payload["attributes"]["url"]
    with open(path, "rb") as f:
        put = requests.put(signed_url, data=f, headers={"Content-Type": "application/octet-stream"}, timeout=180)
    put.raise_for_status()

    # Wait for the ingested source to become available to the Edit API.
    for _ in range(60):
        status = requests.get(f"{base}/sources/{source_id}", headers=_headers(), timeout=30)
        status.raise_for_status()
        attrs = status.json().get("data", {}).get("attributes", {})
        state = attrs.get("status")
        if state == "ready":
            return attrs.get("source")
        if state == "failed":
            raise RuntimeError(f"Shotstack ingest failed for {os.path.basename(path)}")
        time.sleep(3)
    raise TimeoutError(f"Shotstack ingest timed out for {os.path.basename(path)}")


def render(script, audio_path, output_dir, image_map, video_type="normal"):
    """Upload local images/audio, create a soft-motion timeline, render, and save MP4."""
    if not os.path.isfile(audio_path):
        raise FileNotFoundError(f"Narration audio not found: {audio_path}")
    ordered = []
    sections = script.get("sections", [])
    for section in sections:
        paths = image_map.get(section.get("id"), [])
        if isinstance(paths, str): paths = [paths]
        paths = [p for p in paths if p and os.path.isfile(p)]
        if paths:
            ordered.append((section, paths))
    flat = [(section, path) for section, paths in ordered for path in paths]
    if not flat:
        raise RuntimeError("No generated scene images are available for Shotstack rendering.")

    print("   → Uploading scene images and narration to Shotstack Ingest…")
    uploaded_images = []
    for idx, (section, path) in enumerate(flat, 1):
        print(f"      Uploading image {idx}/{len(flat)}…")
        uploaded_images.append((section, _upload_file(path)))
    print("      Uploading narration…")
    audio_url = _upload_file(audio_path)

    audio = AudioFileClip(audio_path)
    total_duration = float(audio.duration)
    audio.close()
    # Use actual audio duration, distributed by the script's scene/section timing.
    weights = []
    for section, _ in uploaded_images:
        weights.append(max(1.0, float(section.get("duration_seconds", 20) or 20)))
    weight_sum = sum(weights) or len(weights)
    overlap = 0.8 if len(weights) > 1 else 0.0
    visual_duration = total_duration + overlap * max(0, len(weights) - 1)
    scene_lengths = [visual_duration * w / weight_sum for w in weights]

    tracks = []
    cursor = 0.0
    for idx, ((section, image_url), length) in enumerate(zip(uploaded_images, scene_lengths)):
        # Alternating gentle motion; no aggressive effects or fast zooms.
        effect = "zoomInSlow" if idx % 2 == 0 else ("slideRightSlow" if idx % 4 == 1 else "slideLeftSlow")
        clip = {
            "asset": {"type": "image", "src": image_url},
            "start": round(cursor, 3),
            "length": round(length, 3),
            "fit": "crop",
            "effect": effect,
            "transition": {"in": "fadeSlow"},
        }
        if idx == len(scene_lengths) - 1:
            clip["transition"]["out"] = "fadeSlow"
        tracks.append({"clips": [clip]})
        cursor += max(0.1, length - (overlap if idx < len(scene_lengths) - 1 else 0))

    audio_track = {"clips": [{"asset": {"type": "audio", "src": audio_url},
                               "start": 0, "length": round(total_duration, 3)}]}
    # Shotstack track order is top-to-bottom; each scene sits above the audio track.
    tracks.reverse()  # later scenes sit above earlier scenes for real cross-dissolves
    tracks.append(audio_track)
    if video_type == "shorts" or script.get("video_type") == "shorts":
        output = {"format": "mp4", "size": {"width": 1080, "height": 1920}, "fps": 30}
        out_name = "final_short.mp4"
    else:
        output = {"format": "mp4", "resolution": "hd", "fps": 30}
        out_name = "final_video.mp4"

    edit = {"timeline": {"background": "#000000", "tracks": tracks}, "output": output}
    base = f"https://api.shotstack.io/edit/{_env()}"
    print("   → Queueing Shotstack cloud render…")
    queued = requests.post(base + "/render", headers=_headers(), json=edit, timeout=60)
    if not queued.ok:
        raise RuntimeError(
            f"Shotstack render rejected (HTTP {queued.status_code}): "
            f"{queued.text[:3000]}"
        )
    render_id = queued.json().get("response", {}).get("id")
    if not render_id:
        raise RuntimeError(f"Shotstack did not return a render ID: {queued.text[:300]}")

    for attempt in range(360):
        time.sleep(5)
        check = requests.get(f"{base}/render/{render_id}", headers=_headers(), timeout=30)
        check.raise_for_status()
        payload = check.json().get("response", {})
        status = payload.get("status")
        if status == "done":
            url = payload.get("url")
            if not url:
                raise RuntimeError("Shotstack marked render done but returned no output URL.")
            print("   → Downloading finished cloud render…")
            result = requests.get(url, timeout=180)
            result.raise_for_status()
            Path(output_dir).mkdir(parents=True, exist_ok=True)
            target = os.path.join(output_dir, out_name)
            Path(target).write_bytes(result.content)
            print(f"   ✓ Shotstack render saved: {target}")
            return target
        if status in ("failed", "cancelled"):
            raise RuntimeError(f"Shotstack render {status}: {payload.get('error', 'No error details')}")
        if attempt % 6 == 0:
            print(f"      Cloud render status: {status or 'queued'}…")
    raise TimeoutError("Shotstack render did not finish within 30 minutes.")
