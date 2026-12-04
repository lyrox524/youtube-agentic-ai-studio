"""YouTube status helper. Publishing is intentionally disabled in this YAAS build."""
from flask import Blueprint, jsonify

import config
from uploader import youtube as yt_uploader

bp = Blueprint("upload", __name__)


def secret_ok():
    try:
        with open(config.YOUTUBE_CLIENT_SECRET, encoding="utf-8") as f:
            return "YOUR_CLIENT_ID" not in f.read()
    except Exception:
        return False


@bp.route("/api/yt-status")
def yt_status():
    return jsonify({"token": yt_uploader.has_token(), "secret": secret_ok(), "upload_enabled": False})


@bp.route("/api/upload", methods=["POST"])
def upload_route():
    return jsonify({
        "ok": False,
        "error": "YouTube upload is disabled. Export the finished MP4 and upload it yourself when ready."
    }), 410
