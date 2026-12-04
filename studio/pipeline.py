"""Pipeline blueprint: the page itself, starting/stopping runs, live progress, status."""
import json
import os
import queue
import threading
import io
import zipfile

from flask import Blueprint, Response, current_app, jsonify, request, send_file

import config
from studio.files import send, slug
from studio.runner import run_pipeline_thread
from studio.state import log, log_queue, state, stop_event

bp = Blueprint("pipeline", __name__)

@bp.route("/")
def index():
    with open(os.path.join(current_app.root_path, "templates", "index.html"), encoding="utf-8") as f:
        return f.read()

@bp.route("/api/stream")
def stream():
    def gen():
        while True:
            try:
                kind, msg = log_queue.get(timeout=30)
                data = json.dumps({"kind": kind, "msg": msg})
                yield f"data: {data}\n\n"
                if kind in ("done", "error", "stopped"):
                    break
            except queue.Empty:
                yield "data: {\"kind\":\"ping\"}\n\n"
    return Response(gen(), mimetype="text/event-stream",
                    headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

@bp.route("/api/run", methods=["POST"])
def start_run():
    if state["running"]:
        return jsonify({"ok": False, "error": "Pipeline already running"})
    body       = request.get_json(force=True) or {}
    steps       = body.get("steps", ["research","script","images","narration","music","video"])
    topic       = body.get("topic", "").strip()
    focus_angle = body.get("focus_angle", "").strip()
    video_type  = body.get("video_type", "normal")
    use_trends  = bool(body.get("use_trends", False))
    for s in steps:
        if s in state["stages"]: state["stages"][s] = "pending"
    state["video_type"] = video_type
    stop_event.clear()
    t = threading.Thread(target=run_pipeline_thread,
                         args=(steps, topic, video_type, focus_angle, use_trends), daemon=True)
    t.start()
    return jsonify({"ok": True})

@bp.route("/api/stop", methods=["POST"])
def stop_pipeline():
    """Request the pipeline to stop after the current stage finishes."""
    stop_event.set()
    state["stop_requested"] = True
    log("⏹ Stop requested — will halt after current step completes…", "warn")
    return jsonify({"ok": True})

@bp.route("/api/status")
def status_route():
    from agents import gemini_client
    return jsonify({
        "running":        state["running"],
        "stop_requested": state.get("stop_requested", False),
        "stages":         state["stages"],
        "has_video":      bool(state.get("video_path") and os.path.exists(state["video_path"])),
        "has_thumb":      bool(state.get("thumb_path") and os.path.exists(state["thumb_path"])),
        "has_script":     bool(state.get("script")),
        "has_captions":   os.path.exists(os.path.join(config.OUTPUT_DIR, "narration.srt")),
        "yt_url":         state.get("yt_url"),
        "error":          state.get("error"),
        "upload_pct":     state.get("upload_pct", 0),
        "uploading":      state.get("uploading", False),
        "upload_warning": state.get("upload_warning"),
        "video_type":     state.get("video_type", "normal"),
        "library_id":     state.get("library_id"),
        "llm":            gemini_client.last_provider,
        "started_at":     state.get("started_at"),
        "channel_name":   config.CHANNEL_NAME,
        "model":          config.GEMINI_MODEL if gemini_client.gemini_configured() else "free fallback",
    })

@bp.route("/video")
def serve_video():
    return send(state.get("video_path"), "video/mp4",
                f"{slug((state.get('script') or {}).get('title'))}.mp4")

@bp.route("/captions")
def serve_captions():
    return send(os.path.join(config.OUTPUT_DIR, "narration.srt"), "text/plain", "captions.srt")


@bp.route("/narration")
def serve_narration():
    return send(state.get("audio_path"), "audio/mpeg", "narration.mp3")


@bp.route("/api/export/package")
def export_package():
    """Download the finished MP4 plus narration, script, storyboard prompts and scene images."""
    if not state.get("video_path") or not os.path.isfile(state["video_path"]):
        return jsonify({"ok": False, "error": "No finished video is available yet."}), 404
    memory = io.BytesIO()
    with zipfile.ZipFile(memory, "w", zipfile.ZIP_DEFLATED) as archive:
        def add(path, name):
            if path and os.path.isfile(path): archive.write(path, name)
        add(state.get("video_path"), "final_video.mp4")
        add(state.get("audio_path"), "narration.mp3")
        add(os.path.join(config.OUTPUT_DIR, "narration.srt"), "subtitles.srt")
        add(os.path.join(config.OUTPUT_DIR, "narration_mixed.mp3"), "narration_with_music.mp3")
        for filename, key in (("script.json", "script"), ("research.json", "research")):
            value = state.get(key)
            if value:
                archive.writestr(filename, json.dumps(value, ensure_ascii=False, indent=2))
        try:
            from studio.creative import get_character_data
            archive.writestr("character_bible.json", json.dumps(get_character_data(), ensure_ascii=False, indent=2))
        except Exception:
            pass
        image_map = state.get("image_map") or {}
        for section_id, paths in image_map.items():
            if isinstance(paths, str): paths = [paths]
            for index, path in enumerate(paths or [], 1):
                if path and os.path.isfile(path):
                    archive.write(path, f"scene_images/section_{int(section_id):02d}_{index:02d}{os.path.splitext(path)[1]}")
        add(os.path.join(config.OUTPUT_DIR, "credits.json"), "image_credits.json")
    memory.seek(0)
    return send_file(memory, mimetype="application/zip", as_attachment=True,
                     download_name="YAAS_Daily_Video_Package.zip")
