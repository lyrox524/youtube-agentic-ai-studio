"""Creative automation endpoints: DeepSeek ideas, Gemini selection, FLUX image generation."""
import base64
import json
import os
import sqlite3
import time
import threading
from pathlib import Path

import requests
from flask import Blueprint, jsonify, request

import config
from agents.json_utils import extract_json
from studio.state import state, stop_event

bp = Blueprint("creative", __name__)
DB_PATH = os.path.join(config.ROOT_DIR, "output", "creative_studio.sqlite3")
IDEA_PROMPT = """You are the Creative Director of our animated YouTube storytelling studio.
Generate exactly 10 distinct, original, production-ready animated story ideas for our recurring minimalist 2D character.
Channel style: cinematic 2D animation, emotional storytelling, curiosity, strong first 5-10 second hook, clear conflict, escalation, satisfying payoff or meaningful cliffhanger. Stories must be visual and feasible to illustrate with still images plus subtle camera motion. Avoid generic ideas and near-duplicates. Do not copy existing videos.
Return ONLY JSON: {\"ideas\":[{\"id\":1,\"title\":\"...\",\"concept\":\"...\",\"hook\":\"...\",\"conflict\":\"...\",\"story_arc\":\"...\",\"emotional_peak\":\"...\",\"ending\":\"...\",\"duration_minutes\":5,\"visual_complexity\":\"medium\",\"originality_score\":9,\"engagement_score\":9}]}. Exactly 10 ideas."""


def _db():
    Path(os.path.dirname(DB_PATH)).mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("""CREATE TABLE IF NOT EXISTS idea_runs (
        id INTEGER PRIMARY KEY AUTOINCREMENT, created_at TEXT NOT NULL,
        ideas_json TEXT NOT NULL, selected_json TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'awaiting_approval')""")
    con.execute("""CREATE TABLE IF NOT EXISTS character_bible (
        id INTEGER PRIMARY KEY CHECK(id=1), name TEXT NOT NULL DEFAULT 'Main Character',
        description TEXT NOT NULL DEFAULT '', reference_path TEXT NOT NULL DEFAULT '',
        updated_at TEXT NOT NULL)""")
    default_bible = (
        "Minimalist 2D animated main character: round plain white head; two simple black oval eyes; "
        "thin eyebrows; no nose; tiny flat mouth line. Slim body. Charcoal-black hoodie with drawstrings "
        "and a front pocket, dark loose pants, white sneakers, and plain white hands. Preserve the same "
        "head shape, facial features, body proportions, clothing and colors in every scene. Do not add a "
        "nose, change the outfit, alter the face, or redesign the character between shots."
    )
    con.execute("INSERT OR IGNORE INTO character_bible(id,name,description,reference_path,updated_at) VALUES(1,?,?,?,?)",
                ("Main Character", default_bible, "", time.strftime("%Y-%m-%dT%H:%M:%S")))
    con.commit()
    return con


def _gemini_generate_ideas(prompt):
    from agents import gemini_client

    if not gemini_client.gemini_configured():
        raise RuntimeError(
            "Gemini API key is missing. Add it in Settings."
        )

    raw = gemini_client._generate_gemini(
        prompt,
        getattr(config, "GEMINI_MODEL", None)
    )

    return extract_json(raw, "Gemini idea generator")

def _gemini_select(ideas):
    from agents import gemini_client
    if not gemini_client.gemini_configured():
        raise RuntimeError("Gemini API key is missing. Add it in Settings → API Connections.")
    prompt = """You are the executive creative evaluator for an animated YouTube channel.
Select exactly ONE strongest idea from this list. Judge hook strength, emotional arc, visual clarity, originality, feasibility for still-image animation, and likely viewer retention. Do not invent a new idea. Return ONLY JSON with keys selected_id, reason, improvements, production_notes. selected_id must match an idea id.
IDEAS:\n""" + json.dumps(ideas, ensure_ascii=False)
    raw = gemini_client._generate_gemini(prompt, getattr(config, "GEMINI_MODEL", None))
    return extract_json(raw, "Gemini evaluator")


def _generate_ideas_payload(channel_style=None):
    channel_style = str(channel_style or config.CHANNEL_DESCRIPTION or "Cinematic minimalist 2D animated stories")[:4000]
    character = get_character_data()
    prompt = IDEA_PROMPT + "\n\nCHANNEL-SPECIFIC STYLE:\n" + channel_style
    if character.get("description"):
        prompt += "\nMAIN CHARACTER BIBLE (keep identity consistent):\n" + character["description"][:3000]
        parsed = _gemini_generate_ideas(prompt)
        ideas = parsed.get("ideas", [])
        if len(ideas) != 10:
            raise ValueError(
        f"Gemini returned {len(ideas)} ideas; exactly 10 are required. Try again."
    )

    selection = _gemini_select(ideas)
    selected_id = selection.get("selected_id")
    selected = next((x for x in ideas if str(x.get("id")) == str(selected_id)), None)
    if not selected:
        raise ValueError("Gemini selected an ID that does not exist in the idea list.")
    con = _db()
    cur = con.execute("INSERT INTO idea_runs(created_at,ideas_json,selected_json,status) VALUES(?,?,?,?)",
                      (time.strftime("%Y-%m-%dT%H:%M:%S"), json.dumps(ideas, ensure_ascii=False),
                       json.dumps({"idea": selected, "evaluation": selection}, ensure_ascii=False), "awaiting_approval"))
    run_id = cur.lastrowid
    con.commit(); con.close()
    production = _start_production_for_idea(run_id)
    return {"ok": True, "run_id": run_id, "ideas": ideas, "selected": selected,
            "evaluation": selection,
            "status": "approved_and_running" if production["started"] else "awaiting_approval",
            "production_message": production["message"]}


@bp.route("/api/creative/generate-ideas", methods=["POST"])
def generate_ideas():
    body = request.get_json(silent=True) or {}
    try:
        return jsonify(_generate_ideas_payload(body.get("channel_style")))
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)[:500]}), 400


@bp.route("/api/creative/latest")
def latest_idea():
    con = _db()
    row = con.execute("SELECT * FROM idea_runs ORDER BY id DESC LIMIT 1").fetchone()
    con.close()
    if not row:
        return jsonify({"ok": True, "run": None})
    return jsonify({"ok": True, "run": {"id": row["id"], "created_at": row["created_at"],
        "ideas": json.loads(row["ideas_json"]), "selected": json.loads(row["selected_json"]), "status": row["status"]}})



_production_lock = threading.Lock()

def _start_production_for_idea(run_id):
    with _production_lock:
        con = _db()
        row = con.execute("SELECT * FROM idea_runs WHERE id=?", (run_id,)).fetchone()

        if not row:
            con.close()
            return {"started": False, "message": "Idea not found."}

        if row["status"] != "awaiting_approval":
            con.close()
            return {"started": False, "message": "Idea already processed."}

        if state.get("running"):
            con.close()
            return {"started": False, "message": "Another video is already running."}

        selected = json.loads(row["selected_json"]).get("idea", {})
        con.execute("UPDATE idea_runs SET status='starting' WHERE id=?", (run_id,))
        con.commit()
        con.close()

        try:
            topic = (
                str(selected.get("title", "Animated story")) + ". " +
                str(selected.get("concept", "")) + "\\nStory direction: " +
                str(selected.get("story_arc", "")) + "\\nOpening hook: " +
                str(selected.get("hook", "")) + "\\nEnding: " +
                str(selected.get("ending", ""))
            )

            state["stages"] = {k: "pending" for k in state.get("stages", {})}
            state["video_type"] = "normal"
            stop_event.clear()

            from studio.runner import run_pipeline_thread
            worker = threading.Thread(
                target=run_pipeline_thread,
                args=(["research", "script", "images", "narration", "music", "video"],
                      topic, "normal", "", False),
                daemon=True
            )
            worker.start()

            con = _db()
            con.execute("UPDATE idea_runs SET status='approved_and_running' WHERE id=?", (run_id,))
            con.commit()
            con.close()

            print("[Daily Studio] Automatic production started for idea #" + str(run_id))
            return {"started": True, "message": "Production started automatically."}

        except Exception:
            con = _db()
            con.execute("UPDATE idea_runs SET status='awaiting_approval' WHERE id=?", (run_id,))
            con.commit()
            con.close()
            raise


@bp.route("/api/creative/approve", methods=["POST"])
def approve_selected_idea():
    body = request.get_json(silent=True) or {}
    run_id = body.get("run_id")
    con = _db()
    row = con.execute("SELECT * FROM idea_runs WHERE id=?", (run_id,)).fetchone() if run_id else con.execute("SELECT * FROM idea_runs ORDER BY id DESC LIMIT 1").fetchone()
    if not row:
        con.close(); return jsonify({"ok": False, "error": "No generated idea is waiting for approval."}), 404
    selected = json.loads(row["selected_json"]).get("idea", {})
    con.close()
    if state.get("running"):
        return jsonify({"ok": False, "error": "A video is already being generated."}), 409
    topic = f"{selected.get('title', 'Animated story')}. {selected.get('concept', '')}\nStory direction: {selected.get('story_arc', '')}\nOpening hook: {selected.get('hook', '')}\nEnding: {selected.get('ending', '')}"
    state["stages"] = {k: "pending" for k in state.get("stages", {})}
    state["video_type"] = "normal"
    stop_event.clear()
    from studio.runner import run_pipeline_thread
    worker = threading.Thread(target=run_pipeline_thread, args=(
        ["research", "script", "images", "narration", "music", "video"], topic, "normal", "", False), daemon=True)
    worker.start()
    con = _db(); con.execute("UPDATE idea_runs SET status='approved_and_running' WHERE id=?", (row["id"],)); con.commit(); con.close()
    return jsonify({"ok": True, "message": "Idea approved. YAAS production pipeline started."})


def get_character_data():
    con = _db()
    row = con.execute("SELECT * FROM character_bible WHERE id=1").fetchone()
    con.close()
    return dict(row) if row else {"name": "Main Character", "description": "", "reference_path": ""}


@bp.route("/api/creative/character", methods=["GET", "POST"])
def character_bible():
    if request.method == "GET":
        return jsonify({"ok": True, "character": get_character_data()})
    body = request.get_json(silent=True) or {}
    name = str(body.get("name", "Main Character"))[:120]
    desc = str(body.get("description", ""))[:10000]
    ref = str(body.get("reference_path", ""))[:1000]
    if ref and not os.path.isfile(ref):
        return jsonify({"ok": False, "error": "Reference image path does not exist on this computer."}), 400
    con = _db()
    con.execute("INSERT INTO character_bible(id,name,description,reference_path,updated_at) VALUES(1,?,?,?,?) ON CONFLICT(id) DO UPDATE SET name=excluded.name, description=excluded.description, reference_path=excluded.reference_path, updated_at=excluded.updated_at",
                (name, desc, ref, time.strftime("%Y-%m-%dT%H:%M:%S")))
    con.commit(); con.close()
    config.CHARACTER_REFERENCE_PATH = ref
    config.save_settings({"CHARACTER_REFERENCE_PATH": ref})
    return jsonify({"ok": True})


@bp.route("/api/creative/test/<provider>", methods=["POST"])
def test_provider(provider):
    try:
        if provider == "deepseek":
            answer = _deepseek('Return only the text "connection_ok".')
            return jsonify({"ok": True, "message": "DeepSeek connection successful", "sample": answer[:100]})
        if provider == "gemini":
            from agents.gemini_client import _generate_gemini, gemini_configured
            if not gemini_configured(): raise RuntimeError("Gemini key is not set")
            answer = _generate_gemini('Return only the text "connection_ok".', config.GEMINI_MODEL)
            return jsonify({"ok": True, "message": "Gemini connection successful", "sample": answer[:100]})
        if provider == "cloudflare":
            if not config.CLOUDFLARE_ACCOUNT_ID or not config.CLOUDFLARE_API_TOKEN:
                raise RuntimeError("Cloudflare Account ID and API Token are both required")
            url = f"https://api.cloudflare.com/client/v4/accounts/{config.CLOUDFLARE_ACCOUNT_ID}/ai/models/search?search=flux-2-klein-9b"
            r = requests.get(url, headers={"Authorization": f"Bearer {config.CLOUDFLARE_API_TOKEN}"}, timeout=20)
            r.raise_for_status()
            return jsonify({"ok": True, "message": "Cloudflare credentials accepted"})
        if provider == "shotstack":
            if not config.SHOTSTACK_API_KEY: raise RuntimeError("Shotstack API key is not set")
            env = "stage" if getattr(config, "SHOTSTACK_ENV", "stage") != "v1" else "v1"
            probe = requests.get(f"https://api.shotstack.io/edit/{env}/render/00000000-0000-0000-0000-000000000000",
                                 headers={"x-api-key": config.SHOTSTACK_API_KEY}, timeout=20)
            if probe.status_code in (401, 403): raise RuntimeError("Shotstack rejected this API key or environment.")
            if probe.status_code >= 500: probe.raise_for_status()
            return jsonify({"ok": True, "message": f"Shotstack {env} credentials accepted (no render credits consumed)."})
        raise RuntimeError("Unknown provider")
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)[:400]}), 400


def generate_flux_image(prompt, output_path, reference_path="", width=1024, height=576):
    """Generate one image through Cloudflare Workers AI FLUX.2 Klein 9B."""
    if not config.CLOUDFLARE_ACCOUNT_ID or not config.CLOUDFLARE_API_TOKEN:
        raise RuntimeError("Configure Cloudflare Account ID and API Token in Settings.")
    url = f"https://api.cloudflare.com/client/v4/accounts/{config.CLOUDFLARE_ACCOUNT_ID}/ai/run/@cf/black-forest-labs/flux-2-klein-9b"
    fields = {"prompt": (None, prompt), "width": (None, str(width)), "height": (None, str(height))}
    if reference_path and os.path.isfile(reference_path):
        from PIL import Image
        import io
        with Image.open(reference_path) as im:
            im = im.convert("RGB"); im.thumbnail((512, 512))
            buf = io.BytesIO(); im.save(buf, format="PNG")
        fields["input_image_0"] = ("character_reference.png", buf.getvalue(), "image/png")
    r = requests.post(url, headers={"Authorization": f"Bearer {config.CLOUDFLARE_API_TOKEN}"},
                      files=fields, timeout=180)
    r.raise_for_status()
    content_type = r.headers.get("content-type", "")
    if "image/" in content_type:
        image_bytes = r.content
    else:
        payload = r.json()
        result = payload.get("result", {})
        encoded = result.get("image") or result.get("data")
        if isinstance(encoded, list): encoded = encoded[0]
        if not encoded: raise RuntimeError("Cloudflare returned no image data")
        image_bytes = base64.b64decode(encoded)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    Path(output_path).write_bytes(image_bytes)
    return output_path


@bp.route("/api/creative/generate-image", methods=["POST"])
def generate_image_route():
    body = request.get_json(silent=True) or {}
    prompt = str(body.get("prompt", "")).strip()
    if not prompt: return jsonify({"ok": False, "error": "Prompt is required"}), 400
    try:
        outdir = os.path.join(config.OUTPUT_DIR, "creative_images")
        name = f"scene_{int(time.time() * 1000)}.png"
        path = os.path.join(outdir, name)
        char = get_character_data()
        generate_flux_image(prompt, path, char.get("reference_path", ""))
        return jsonify({"ok": True, "path": path, "url": f"/creative-image/{name}"})
    except Exception as e:
        return jsonify({"ok": False, "error": str(e)[:400]}), 400


@bp.route("/creative-image/<name>")
def serve_creative_image(name):
    from flask import send_from_directory
    directory = os.path.join(config.OUTPUT_DIR, "creative_images")
    return send_from_directory(directory, name)


_scheduler_started = False

def start_daily_scheduler(app):
    """Run one idea-selection cycle per local calendar day while YAAS is open."""
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True

    def worker():
        while True:
            try:
                now = time.localtime()
                today = time.strftime("%Y-%m-%d", now)
                scheduled = str(getattr(config, "DAILY_IDEA_TIME", "09:00") or "09:00")
                current_hm = time.strftime("%H:%M", now)
                con = _db()
                row = con.execute("SELECT created_at FROM idea_runs ORDER BY id DESC LIMIT 1").fetchone()
                con.close()
                already_today = bool(row and str(row["created_at"]).startswith(today))
                if current_hm >= scheduled and not already_today and config.GEMINI_API_KEY:
                    with app.app_context():
                        try:
                            result = _generate_ideas_payload()
                            print(f"[Daily Studio] Generated and selected idea #{result['run_id']} for {today}.")
                        except Exception as exc:
                            print(f"[Daily Studio] Scheduled idea generation failed: {exc}")
            except Exception as exc:
                print(f"[Daily Studio] Scheduler warning: {exc}")
            time.sleep(30)

    threading.Thread(target=worker, name="yaas-daily-ideas", daemon=True).start()
