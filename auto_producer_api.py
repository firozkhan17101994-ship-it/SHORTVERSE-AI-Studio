import os, uuid, re, subprocess, shutil, time, json, zipfile, struct, hmac, ipaddress
from pathlib import Path
from urllib.parse import quote, urlsplit
import requests
from fastapi import FastAPI, HTTPException, BackgroundTasks
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi import UploadFile, File, Form, Request
from pydantic import BaseModel, Field
from gtts import gTTS
from PIL import Image, ImageDraw, ImageFont


async def read_upload_limited(upload: UploadFile, max_bytes: int, label: str) -> bytes:
    """Read at most max_bytes plus one byte so oversized uploads never fill memory."""
    payload = await upload.read(max_bytes + 1)
    if not payload or len(payload) > max_bytes:
        raise HTTPException(413, f"{label} must be between 1 byte and {max_bytes // (1024 * 1024)} MB.")
    return payload

app = FastAPI(title="SHORTVERSE AI Studio Backend", version="3.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False, allow_methods=["*"], allow_headers=["*"])

ACCESS_KEY = os.getenv("SHORTVERSE_ACCESS_KEY", "").strip()

@app.middleware("http")
async def optional_access_key_guard(request, call_next):
    """Protect project APIs when an owner-configured access key is enabled."""
    path = request.url.path
    public_path = path in ("/", "/health") or path == "/app" or path.startswith("/app/") or path.startswith("/api/video/input/")
    if ACCESS_KEY and not public_path and request.method != "OPTIONS":
        supplied = request.headers.get("x-shortverse-key", "")
        if not hmac.compare_digest(supplied.encode("utf-8"), ACCESS_KEY.encode("utf-8")):
            return JSONResponse(status_code=401, content={"detail": "A valid SHORTVERSE access key is required."})
    return await call_next(request)

# Serve the installable PWA shell from /app while keeping API routes at the root.
STUDIO_ASSETS = Path(__file__).parent / "mobile_app" / "android" / "app" / "src" / "main" / "assets"
if STUDIO_ASSETS.is_dir():
    app.mount("/app", StaticFiles(directory=str(STUDIO_ASSETS), html=True), name="studio-pwa")
OUT = Path(os.getenv("OUTPUT_DIR", "/tmp/shortverse"))
OUT.mkdir(parents=True, exist_ok=True)
POLLINATIONS_KEY = os.getenv("POLLINATIONS_API_KEY", "").strip()
IMAGE_MODEL = os.getenv("POLLINATIONS_IMAGE_MODEL", "flux")
STYLE = "cinematic photorealistic film still, professional movie cinematography, detailed realistic environment, dramatic natural lighting, rich composition, 35mm lens, high detail, no text, no subtitles, no watermark"

class ProduceRequest(BaseModel):
    script: str = Field(min_length=20, max_length=20000)
    language: str = "Hindi"
    scene_count: int = Field(default=6, ge=4, le=8)
    aspect_ratio: str = "9:16"
    character_description: str = Field(default="", max_length=2000)

class StoryboardRequest(ProduceRequest):
    pass

class VideoGenerationRequest(BaseModel):
    prompt: str = Field(min_length=10, max_length=4000)
    model: str = Field(min_length=3, max_length=160)
    duration: int = Field(default=4, ge=1, le=120)
    aspect_ratio: str = Field(default="9:16", pattern=r"^(9:16|16:9)$")

class SceneEdit(BaseModel):
    visual_prompt: str = Field(min_length=5, max_length=4000)

class CharacterBibleUpdate(BaseModel):
    character_description: str = Field(default="", max_length=2000)

class CharacterProfile(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    age: str = Field(default="", max_length=40)
    appearance: str = Field(default="", max_length=500)
    clothing: str = Field(default="", max_length=300)
    role: str = Field(default="", max_length=200)

class CharacterProfilesUpdate(BaseModel):
    profiles: list[CharacterProfile] = Field(default_factory=list, max_length=30)

class TimelineUpdate(BaseModel):
    durations: list[float]

class TimelineKeyframe(BaseModel):
    time: float = Field(ge=0, le=3600)
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)
    scale: float = Field(default=1.0, ge=0.1, le=4)
    opacity: float = Field(default=1.0, ge=0, le=1)


class TimelineClip(BaseModel):
    clip_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    kind: str = Field(default="media", pattern=r"^(media|text|image|audio|video)$")
    start: float = Field(ge=0, le=86400)
    duration: float = Field(gt=0, le=3600)
    source_in: float = Field(default=0, ge=0, le=86400)
    source_out: float | None = Field(default=None, gt=0, le=86400)
    scene_id: int | None = Field(default=None, ge=1)
    content: str = Field(default="", max_length=10000)
    asset: str = Field(default="", max_length=500)
    volume: float = Field(default=1.0, ge=0, le=2)
    fade_in: float = Field(default=0, ge=0, le=30)
    fade_out: float = Field(default=0, ge=0, le=30)
    text_animation: str = Field(default="none", pattern=r"^(none|fade|slide_up)$")
    video_transition: str = Field(default="cut", pattern=r"^(cut|fade)$")
    transition_duration: float = Field(default=0.4, ge=0.1, le=3)
    keyframe_easing: str = Field(default="linear", pattern=r"^(linear|ease_in|ease_out|ease_in_out)$")
    group_id: str | None = Field(default=None, min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    keyframes: list[TimelineKeyframe] = Field(default_factory=list, max_length=30)

    @classmethod
    def validate_source_range(cls, values):
        return values


class TimelineTrack(BaseModel):
    track_id: str = Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")
    track_type: str = Field(pattern=r"^(video|audio|text|overlay)$")
    name: str = Field(min_length=1, max_length=80)
    muted: bool = False
    locked: bool = False
    visible: bool = True
    clips: list[TimelineClip] = Field(default_factory=list, max_length=500)


class TimelineTracksUpdate(BaseModel):
    tracks: list[TimelineTrack] = Field(max_length=32)


def default_timeline_tracks(data):
    scenes = data.get("scenes", [])
    video_clips = []
    text_clips = []
    cursor = 0.0
    for scene in scenes:
        duration = float(scene.get("duration", 5))
        scene_id = int(scene.get("id", 0))
        video_clips.append({"clip_id": f"scene-video-{scene_id}", "kind": "image", "start": cursor,
                            "duration": duration, "scene_id": scene_id,
                            "asset": f"scene_{scene_id}.png"})
        text_clips.append({"clip_id": f"scene-text-{scene_id}", "kind": "text", "start": cursor,
                           "duration": duration, "scene_id": scene_id,
                           "content": scene.get("subtitle_text", scene.get("story_text", ""))})
        cursor += duration
    return [
        {"track_id": "video-main", "track_type": "video", "name": "Video 1", "clips": video_clips},
        {"track_id": "audio-main", "track_type": "audio", "name": "Audio 1", "clips": []},
        {"track_id": "text-main", "track_type": "text", "name": "Text 1", "clips": text_clips},
        {"track_id": "overlay-main", "track_type": "overlay", "name": "Overlay 1", "clips": []},
    ]


class AudioSettingsUpdate(BaseModel):
    music_volume: float = Field(default=0.18, ge=0, le=1)

class TimelineRenderRequest(BaseModel):
    quality: str = Field(default="720p", pattern=r"^(720p|1080p)$")

def split_script(script, count):
    parts = [p.strip() for p in re.split(r'(?<=[.!?।؟])\s+|\n+', script) if p.strip()]
    if len(parts) <= count:
        return parts
    groups = [[] for _ in range(count)]
    for i, part in enumerate(parts):
        groups[min(count - 1, i * count // len(parts))].append(part)
    return [" ".join(g) for g in groups if g]

def get_character_anchor(script, character_description=""):
    if character_description.strip():
        return "USER-DEFINED CHARACTER BIBLE (follow consistently in every scene): " + character_description.strip()
    tokens = re.findall(r'\b[A-Z][a-z]{2,}\b', script)
    names = list(dict.fromkeys(tokens))[:5]
    if names:
        return "Keep recurring story characters visually consistent; names: " + ", ".join(names)
    return "Keep recurring people visually consistent across scenes; do not change age, face, or clothing between adjacent scenes."

def visual_prompt(scene, index, total, ratio, anchor):
    framing = "vertical portrait 9:16 composition" if ratio == "9:16" else "wide cinematic 16:9 composition"
    return (f"{STYLE}. {framing}. Scene {index} of {total}. "
            f"Show this exact story moment: {scene}. Character continuity: {anchor}. "
            "One coherent moment, believable anatomy, expressive faces, no written words or collage.")

def character_details_for_speaker(character_description, speaker=""):
    description = (character_description or "").strip()
    if not description:
        return ""
    speaker_name = (speaker or "").strip().casefold()
    if not speaker_name:
        return description
    entries = []
    for line in description.splitlines():
        clean = line.strip()
        if not clean:
            continue
        name, separator, details = clean.partition(":")
        if separator and name.strip():
            entries.append((name.strip().casefold(), clean))
    for name, entry in entries:
        if name == speaker_name:
            return entry
    return description

def apply_character_bible(prompt, character_description, speaker=""):
    description = character_details_for_speaker(character_description, speaker)
    if not description:
        return prompt
    marker = "PROJECT CHARACTER BIBLE (preserve these details exactly across every scene): "
    if marker in prompt:
        return prompt
    scope = f" for speaker {speaker.strip()}" if (speaker or "").strip() else ""
    return prompt.rstrip() + " " + marker + description + scope

def character_details_for_scene(character_description, scene_text):
    """Return named character entries explicitly mentioned in this scene."""
    description = (character_description or "").strip().replace("\\n", "\n")
    if not description:
        return ""
    entries = []
    for line in description.splitlines():
        clean = line.strip()
        if not clean:
            continue
        name, separator, details = clean.partition(":")
        if separator and name.strip() and details.strip():
            entries.append((name.strip(), clean))
    if not entries:
        return description
    scene = scene_text or ""
    matched = [
        entry for name, entry in entries
        if re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", scene, flags=re.IGNORECASE)
    ]
    return "\n".join(matched) if matched else description

def apply_character_profiles(prompt, profiles, scene_text):
    """Append structured profiles for characters explicitly named in a scene."""
    scene = scene_text or ""
    selected = []
    for profile in profiles or []:
        name = str(profile.get("name", "")).strip()
        if not name or not re.search(r"(?<!\w)" + re.escape(name) + r"(?!\w)", scene, flags=re.IGNORECASE):
            continue
        details = [
            f"age: {profile.get('age', '').strip()}" if profile.get("age", "").strip() else "",
            f"appearance: {profile.get('appearance', '').strip()}" if profile.get("appearance", "").strip() else "",
            f"clothing: {profile.get('clothing', '').strip()}" if profile.get("clothing", "").strip() else "",
            f"role: {profile.get('role', '').strip()}" if profile.get("role", "").strip() else "",
        ]
        selected.append(name + " (" + "; ".join(item for item in details if item) + ")")
    if not selected:
        return prompt
    marker = "STRUCTURED CHARACTER PROFILES: "
    if marker in prompt:
        return prompt
    return prompt.rstrip() + " " + marker + " | ".join(selected) + ". Keep these traits consistent."

def make_manual_scene_placeholder(target, width, height, scene_number):
    """Create a clearly labelled local placeholder when no image provider is configured."""
    image = Image.new("RGB", (width, height))
    draw = ImageDraw.Draw(image)
    for y in range(height):
        shade = int(18 + 28 * y / max(1, height - 1))
        draw.line((0, y, width, y), fill=(shade, shade + 4, shade + 18))
    for label, y, fill in ((f"SCENE {scene_number}", 0.43, (245, 245, 255)), ("UPLOAD YOUR OWN IMAGE", 0.49, (150, 190, 255))):
        bounds = draw.textbbox((0, 0), label)
        draw.text(((width - (bounds[2] - bounds[0])) / 2, height * y), label, fill=fill)
    target.parent.mkdir(parents=True, exist_ok=True)
    image.save(target, format="PNG", optimize=True)


def make_ai_image(prompt, target, width, height):
    if not POLLINATIONS_KEY:
        raise RuntimeError("AI image generation is not configured. Add POLLINATIONS_API_KEY in Render.")
    url = "https://gen.pollinations.ai/image/" + quote(prompt, safe="")
    params = {"model": IMAGE_MODEL, "width": width, "height": height}
    headers = {"Authorization": "Bearer " + POLLINATIONS_KEY}
    last_error = None
    response = None
    for attempt in range(3):
        try:
            candidate = requests.get(url, params=params, headers=headers, timeout=(20, 180))
            if candidate.status_code == 429 or candidate.status_code in (500, 502, 503, 504):
                last_error = RuntimeError(f"Image provider temporarily unavailable (HTTP {candidate.status_code}).")
                if attempt < 2:
                    time.sleep(1 + attempt * 2)
                    continue
                raise last_error
            candidate.raise_for_status()
            response = candidate
            break
        except requests.HTTPError as exc:
            # Authentication, quota, and invalid-request errors are not transient.
            raise RuntimeError(f"Image provider rejected the request: {exc}") from exc
        except requests.RequestException as exc:
            last_error = exc
            if attempt < 2:
                time.sleep(1 + attempt * 2)
                continue
            raise RuntimeError(f"Image provider request failed after 3 attempts: {exc}") from exc
    if response is None:
        raise RuntimeError(f"Image provider request failed: {last_error}")
    if not response.headers.get("content-type", "").lower().startswith("image/"):
        raise RuntimeError("Image provider did not return an image.")
    payload = response.content
    if len(payload) < 5000:
        raise RuntimeError("Generated image file was unexpectedly small.")
    # Validate the actual bytes before replacing any existing scene image.
    from io import BytesIO
    try:
        with Image.open(BytesIO(payload)) as generated:
            generated.verify()
    except Exception as exc:
        raise RuntimeError(f"Image provider returned an invalid image file: {exc}") from exc
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(target.name + ".tmp")
    temporary.write_bytes(payload)
    temporary.replace(target)

def load_project(job_id):
    if not re.fullmatch(r"[a-f0-9]{32}", str(job_id)):
        raise HTTPException(400, "Invalid project ID.")
    folder = OUT / job_id
    path = folder / "storyboard.json"
    if not path.exists():
        raise HTTPException(404, "Storyboard project not found. Generate a storyboard first.")
    return folder, json.loads(path.read_text(encoding="utf-8"))

@app.get("/")
def root():
    return {"app":"SHORTVERSE AI Studio","status":"online","version":"3.0"}

@app.get("/health")
def health():
    return {"status":"ok","ffmpeg":bool(shutil.which("ffmpeg")),
            "ai_images_configured":bool(POLLINATIONS_KEY),"image_model":IMAGE_MODEL if POLLINATIONS_KEY else None,
            "storyboard_api":True,"manual_storyboard_fallback":True,"access_key_required":bool(ACCESS_KEY),"voice_sample_upload":True,"voice_cloning_api":False,"character_reference_upload":True,"reference_conditioned_images":False,"ai_video_api":bool(POLLINATIONS_KEY),"ai_video_mode":"free-models-only"}


MAX_VIDEO_BYTES = 20 * 1024 * 1024  # Pollinations documents a 20 MB inline/downloaded video response limit.
VIDEO_OUT = OUT / "video_jobs"
VIDEO_OUT.mkdir(parents=True, exist_ok=True)
VIDEO_INPUTS = VIDEO_OUT / "inputs"
VIDEO_INPUTS.mkdir(parents=True, exist_ok=True)

def free_video_models():
    if not POLLINATIONS_KEY:
        raise HTTPException(503, "CONFIG_MISSING: Render backend mein POLLINATIONS_API_KEY configured nahi hai. Key set hone tak generation disabled rahegi.")
    try:
        # Strictly request only provider-listed zero-price models. Never query paid catalogue.
        response = requests.get("https://gen.pollinations.ai/video/models",
            params={"free":"true"}, headers={"Authorization":"Bearer "+POLLINATIONS_KEY},
            timeout=30)
        status_code = getattr(response, "status_code", 200)
        if status_code in (401, 403):
            raise HTTPException(status_code,
                "KEY_OR_ACCOUNT_DENIED: Pollinations ne key/account request reject ki. Key permissions aur eligible account balance dashboard par check karein. Generation submit nahi hui.")
        if status_code == 429:
            raise HTTPException(429, "RATE_LIMIT: Pollinations request limit reached. Thodi der baad refresh karein.")
        if status_code >= 500:
            raise HTTPException(502, "PROVIDER_UNAVAILABLE: Pollinations video catalogue abhi unavailable hai. Baad mein retry karein.")
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, list):
            models = payload
        elif isinstance(payload, dict):
            models = payload.get("data", payload.get("models", []))
        else:
            raise HTTPException(502, "INVALID_CATALOGUE: Pollinations ne unexpected model-list format diya.")
        if not isinstance(models, list):
            raise HTTPException(502, "INVALID_CATALOGUE: Pollinations ne unexpected model-list format diya.")
        return [m for m in models if isinstance(m, dict)]
    except HTTPException:
        raise
    except requests.Timeout:
        raise HTTPException(504, "PROVIDER_TIMEOUT: Free model list load hone mein timeout hua. Refresh karke dobara try karein.")
    except requests.RequestException:
        raise HTTPException(502, "PROVIDER_CONNECTION: Pollinations se connection nahi ho saka. Backend network/provider status check karein.")
    except (ValueError, TypeError):
        raise HTTPException(502, "INVALID_CATALOGUE: Pollinations ka model-list response read nahi ho saka.")

@app.get("/api/video/models")
def list_free_video_models():
    models = free_video_models()
    safe = []
    for item in models:
        model_id = item.get("id") or item.get("name") or item.get("model")
        if not model_id:
            continue
        safe.append({
            "id": model_id,
            "title": item.get("title") or item.get("name") or model_id,
            "description": item.get("description") or "",
            "aspect_ratios": item.get("aspect_ratios") or [],
            "min_duration": item.get("min_duration"),
            "max_duration": item.get("max_duration"),
            "allowed_durations": item.get("allowed_durations") or [],
            "video_capabilities": item.get("video_capabilities") or item.get("videoCapabilities") or {}
        })
    return {"models": safe, "free_only": True, "billing_guard": "provider-free-filter",
            "generation_price": 0, "surcharges_allowed": False, "count": len(safe),
            "diagnostic": ("FREE_CATALOGUE_EMPTY: Pollinations ne abhi koi eligible free video model return nahi kiya. Account eligibility/balance, key permissions, aur region availability check karein. Paid models load nahi kiye gaye; generation submit nahi hui." if not safe else "OK")}

def read_video_response_limited(response, limit: int = MAX_VIDEO_BYTES) -> bytearray:
    """Read a provider response incrementally without a second full-size join copy."""
    content_length = response.headers.get("content-length")
    if content_length:
        try:
            if int(content_length) > limit:
                raise RuntimeError("Generated video exceeds the configured provider response limit.")
        except ValueError:
            pass
    payload = bytearray()
    iterator = response.iter_content(chunk_size=64 * 1024) if hasattr(response, "iter_content") else (response.content,)
    for chunk in iterator:
        if not chunk:
            continue
        if len(payload) + len(chunk) > limit:
            raise RuntimeError("Generated video exceeds the configured provider response limit.")
        payload.extend(chunk)
    return payload


def validate_provider_media_url(value: str) -> str:
    """Accept only secure public HTTPS media URLs from the provider response."""
    try:
        parsed = urlsplit(str(value))
        host = (parsed.hostname or "").lower().rstrip(".")
        if parsed.scheme != "https" or not host or parsed.username or parsed.password:
            raise ValueError
        if host in ("localhost",) or host.endswith((".localhost", ".local", ".internal")):
            raise ValueError
        try:
            address = ipaddress.ip_address(host)
            if not address.is_global:
                raise ValueError
        except ValueError as exc:
            if host.replace(".", "").isdigit():
                raise ValueError from exc
        return str(value)
    except Exception as exc:
        raise RuntimeError("Provider returned an unsafe or invalid video media URL.") from exc


def run_ai_video_job(job_id: str, request_data: dict):
    folder = VIDEO_OUT / job_id
    state_file = folder / "job.json"
    state = {"job_id":job_id,"status":"processing","progress":5,"message":"Connecting to free AI video model."}
    try:
        folder.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state), encoding="utf-8")
        models = free_video_models()
        requested_model = request_data["model"]
        selected_model = next((m for m in models if (m.get("id") or m.get("name") or m.get("model")) == requested_model), None)
        if selected_model is None:
            raise RuntimeError("Selected model is not currently listed as free. Refresh the model list; no generation was submitted.")
        if request_data.get("image_url"):
            capabilities = selected_model.get("video_capabilities") or selected_model.get("videoCapabilities") or {}
            supports_start_frame = capabilities.get("start_frame", capabilities.get("startFrame", False))
            if not supports_start_frame:
                raise RuntimeError("Selected free model does not support image-to-video start frames. Choose a model advertising start_frame support.")
        duration = int(request_data["duration"])
        allowed_durations = selected_model.get("allowed_durations") or selected_model.get("allowedDurations") or []
        minimum = selected_model.get("min_duration", selected_model.get("minDuration"))
        maximum = selected_model.get("max_duration", selected_model.get("maxDuration"))
        if allowed_durations and duration not in [int(value) for value in allowed_durations]:
            raise RuntimeError("Selected duration is not supported by this free model. Choose a listed duration.")
        if minimum is not None and duration < int(minimum):
            raise RuntimeError("Selected duration is shorter than this model supports.")
        if maximum is not None and duration > int(maximum):
            raise RuntimeError("Selected duration exceeds this model's maximum.")
        supported_ratios = selected_model.get("aspect_ratios") or selected_model.get("aspectRatios") or []
        if supported_ratios and request_data["aspect_ratio"] not in supported_ratios:
            raise RuntimeError("Selected aspect ratio is not supported by this free model.")
        state.update({"progress":15,"message":"Generating your video. This can take several minutes."})
        state_file.write_text(json.dumps(state), encoding="utf-8")
        # Optional safety checks can add fees; do not enable them for this free-only app.
        endpoint = "https://gen.pollinations.ai/video/" + quote(request_data["prompt"], safe="")
        video_params = {
            "model":requested_model,
            "duration":request_data["duration"],
            "aspectRatio":request_data["aspect_ratio"],
            "safe": "false"
        }
        if request_data.get("image_url"):
            video_params["image"] = request_data["image_url"]
        auth_headers = {"Authorization":"Bearer "+POLLINATIONS_KEY}
        response = requests.get(endpoint, params=video_params,
            headers={**auth_headers, "Prefer":"respond-async"}, timeout=(20, 300), stream=True)
        response.raise_for_status()
        content_type = response.headers.get("content-type","").lower()
        payload = read_video_response_limited(response)
        # Long generations return a durable provider job; cached generations may return MP4 directly.
        if getattr(response, "status_code", 200) == 202:
            try:
                job_info = json.loads(bytes(payload).decode("utf-8"))
                provider_job_id = str(job_info.get("id") or "")
            except (ValueError, TypeError, AttributeError) as exc:
                raise RuntimeError("Video provider returned an invalid asynchronous job response.") from exc
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", provider_job_id):
                raise RuntimeError("Video provider did not return a valid asynchronous job ID.")
            job_status_url = "https://gen.pollinations.ai/v1/jobs/" + provider_job_id
            job_deadline = time.monotonic() + 15 * 60
            while True:
                status_response = requests.get(job_status_url, headers=auth_headers, timeout=(20, 30))
                status_response.raise_for_status()
                try:
                    job_status = status_response.json()
                except (ValueError, AttributeError):
                    job_status = json.loads(status_response.content.decode("utf-8"))
                remote_status = str(job_status.get("status") or "").lower()
                elapsed = max(0.0, 900.0 - max(0.0, job_deadline - time.monotonic()))
                state.update({"progress":min(90, 20 + int(70 * elapsed / 900)), "message":"AI video provider is processing your clip."})
                state_file.write_text(json.dumps(state), encoding="utf-8")
                if remote_status == "succeeded":
                    break
                if remote_status == "failed":
                    raise RuntimeError(str(job_status.get("error") or job_status.get("message") or "AI video provider job failed."))
                if remote_status not in ("pending", "queued", "running", "in_progress", "processing"):
                    raise RuntimeError("Video provider returned an unknown job status: " + (remote_status or "empty"))
                if time.monotonic() >= job_deadline:
                    raise RuntimeError("AI video provider job exceeded the 15-minute generation limit.")
                time.sleep(5)
            result_url = "https://gen.pollinations.ai/v1/jobs/" + provider_job_id + "/result"
            result_response = requests.get(result_url, headers=auth_headers, timeout=(20, 120), stream=True)
            result_response.raise_for_status()
            content_type = result_response.headers.get("content-type","").lower()
            payload = read_video_response_limited(result_response)
        # Support direct MP4 responses and JSON-wrapped provider results.
        if "json" in content_type or payload[:1] in (b"{", b"["):
            try:
                import base64
                body = json.loads(payload.decode("utf-8"))
                items = body if isinstance(body, list) else body.get("data", [])
                item = items[0] if items and isinstance(items[0], dict) else body
                encoded = item.get("b64_json") or item.get("base64")
                media_url = item.get("url") or item.get("video_url")
                if encoded:
                    payload = base64.b64decode(encoded, validate=True)
                elif media_url:
                    safe_media_url = validate_provider_media_url(media_url)
                    media_response = requests.get(safe_media_url, timeout=(20, 120), stream=True)
                    media_response.raise_for_status()
                    payload = read_video_response_limited(media_response)
                else:
                    raise RuntimeError("Provider JSON did not contain a video URL or base64 video.")
                if len(payload) > MAX_VIDEO_BYTES:
                    raise RuntimeError("Generated video exceeds the configured provider response limit.")
            except (ValueError, TypeError, KeyError) as exc:
                raise RuntimeError("Provider returned an unsupported video JSON response.") from exc
        # MP4 uses the ISO-BMFF ftyp signature at byte offset four.
        if len(payload) < 2048 or payload[4:8] != b"ftyp":
            raise RuntimeError("Video provider did not return a valid MP4 file.")
        output = folder / "generated.mp4"
        temporary = output.with_suffix(".mp4.tmp")
        temporary.write_bytes(payload)
        temporary.replace(output)
        state.update({"status":"completed","progress":100,"message":"AI video generated successfully.","filename":"generated.mp4","size_bytes":len(payload),"download_url":f"/api/video/jobs/{job_id}/download"})
    except Exception as exc:
        state.update({"status":"failed","progress":100,"message":str(exc)})
    finally:
        folder.mkdir(parents=True, exist_ok=True)
        state_file.write_text(json.dumps(state), encoding="utf-8")
        token = request_data.get("input_token")
        if token and re.fullmatch(r"[a-f0-9]{32}", token):
            for source in VIDEO_INPUTS.glob(token + ".*"):
                source.unlink(missing_ok=True)

@app.post("/api/video/generate")
def start_ai_video_generation(request: VideoGenerationRequest, background_tasks: BackgroundTasks):
    if not POLLINATIONS_KEY:
        raise HTTPException(503, "AI video generation is unavailable: add a Pollinations key to the backend. No paid provider is enabled.")
    job_id = uuid.uuid4().hex
    folder = VIDEO_OUT / job_id
    folder.mkdir(parents=True, exist_ok=True)
    initial = {"job_id":job_id,"status":"queued","progress":0,"message":"Queued for free-model validation."}
    (folder / "job.json").write_text(json.dumps(initial), encoding="utf-8")
    background_tasks.add_task(run_ai_video_job, job_id, request.model_dump())
    return initial


@app.post("/api/video/generate-from-image")
async def start_image_to_video_generation(
    request: Request,
    background_tasks: BackgroundTasks,
    prompt: str = Form(..., min_length=10, max_length=4000),
    model: str = Form(..., min_length=3, max_length=160),
    duration: int = Form(4, ge=1, le=120),
    aspect_ratio: str = Form("9:16", pattern=r"^(9:16|16:9)$"),
    image: UploadFile = File(...),
):
    if not POLLINATIONS_KEY:
        raise HTTPException(503, "AI video generation is unavailable: add a Pollinations key to the backend.")
    payload = await read_upload_limited(image, 10 * 1024 * 1024, "Reference image")
    from io import BytesIO
    try:
        with Image.open(BytesIO(payload)) as opened:
            image_format = opened.format
            if image_format not in ("PNG", "JPEG", "WEBP"):
                raise HTTPException(415, "Use a PNG, JPG or WEBP reference image.")
            opened.verify()
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(415, "The uploaded reference image is not a valid PNG, JPG or WEBP file.")
    models = free_video_models()
    selected = next((m for m in models if (m.get("id") or m.get("name") or m.get("model")) == model), None)
    if selected is None:
        raise HTTPException(400, "Selected model is not currently listed as free. Refresh the model list.")
    caps = selected.get("video_capabilities") or selected.get("videoCapabilities") or {}
    if not caps.get("start_frame", caps.get("startFrame", False)):
        raise HTTPException(400, "This free model does not advertise start-image support. Choose a model with start_frame capability.")
    allowed = selected.get("allowed_durations") or selected.get("allowedDurations") or []
    minimum = selected.get("min_duration", selected.get("minDuration"))
    maximum = selected.get("max_duration", selected.get("maxDuration"))
    if allowed and duration not in [int(v) for v in allowed]:
        raise HTTPException(400, "Selected duration is not supported by this model.")
    if minimum is not None and duration < int(minimum):
        raise HTTPException(400, "Selected duration is shorter than this model supports.")
    if maximum is not None and duration > int(maximum):
        raise HTTPException(400, "Selected duration exceeds this model's maximum.")
    ratios = selected.get("aspect_ratios") or selected.get("aspectRatios") or []
    if ratios and aspect_ratio not in ratios:
        raise HTTPException(400, "Selected aspect ratio is not supported by this model.")
    token = uuid.uuid4().hex
    suffix = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}[image_format]
    (VIDEO_INPUTS / (token + suffix)).write_bytes(payload)
    image_url = str(request.base_url).rstrip("/") + "/api/video/input/" + token
    job_id = uuid.uuid4().hex
    folder = VIDEO_OUT / job_id
    folder.mkdir(parents=True, exist_ok=True)
    initial = {"job_id":job_id,"status":"queued","progress":0,"message":"Image uploaded; starting image-to-video generation."}
    (folder / "job.json").write_text(json.dumps(initial), encoding="utf-8")
    background_tasks.add_task(run_ai_video_job, job_id, {
        "prompt":prompt,"model":model,"duration":duration,"aspect_ratio":aspect_ratio,
        "image_url":image_url,"input_token":token
    })
    return initial

@app.get("/api/video/input/{token}")
def serve_video_input_image(token: str):
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise HTTPException(404, "Reference image not found.")
    matches = list(VIDEO_INPUTS.glob(token + ".*"))
    if not matches:
        raise HTTPException(404, "Reference image expired or not found.")
    media_type = {".png":"image/png",".jpg":"image/jpeg",".webp":"image/webp"}.get(matches[0].suffix)
    return FileResponse(matches[0], media_type=media_type, headers={"Cache-Control":"no-store"})

@app.get("/api/video/jobs/{job_id}")
def get_ai_video_job(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(400, "Invalid video job ID.")
    state_file = VIDEO_OUT / job_id / "job.json"
    if not state_file.is_file():
        raise HTTPException(404, "Video job not found.")
    return json.loads(state_file.read_text(encoding="utf-8"))

@app.get("/api/video/jobs/{job_id}/download")
def download_ai_video(job_id: str):
    if not re.fullmatch(r"[a-f0-9]{32}", job_id):
        raise HTTPException(400, "Invalid video job ID.")
    target = VIDEO_OUT / job_id / "generated.mp4"
    if not target.is_file():
        raise HTTPException(404, "Generated video is not ready.")
    return FileResponse(target, media_type="video/mp4", filename="SHORTVERSE-AI-Video.mp4")

@app.post("/api/storyboard")
def create_storyboard(req: StoryboardRequest):
    if req.aspect_ratio not in ("9:16", "16:9"):
        raise HTTPException(400, "aspect_ratio must be 9:16 or 16:9.")
    width, height = (768, 1365) if req.aspect_ratio == "9:16" else (1365, 768)
    scenes = split_script(req.script, req.scene_count)
    if not scenes:
        raise HTTPException(400, "Script could not be split into scenes.")
    job_id = uuid.uuid4().hex
    if not re.fullmatch(r"[a-f0-9]{32}", str(job_id)):
        raise HTTPException(400, "Invalid project ID.")
    folder = OUT / job_id
    folder.mkdir(parents=True, exist_ok=True)
    anchor = get_character_anchor(req.script)
    result = {"job_id":job_id,"project_name":"Untitled Project","language":req.language,"aspect_ratio":req.aspect_ratio,"script":req.script,"character_description":req.character_description.strip(),"scenes":[],"status":"storyboard_ready"}
    try:
        for i, scene in enumerate(scenes, 1):
            prompt = visual_prompt(scene, i, len(scenes), req.aspect_ratio, anchor)
            scene_characters = character_details_for_scene(req.character_description, scene)
            if scene_characters:
                prompt = apply_character_bible(prompt, scene_characters)
            image_name = f"scene_{i}.png"
            if POLLINATIONS_KEY:
                try:
                    make_ai_image(prompt, folder / image_name, width, height)
                    scene_status = "ready"
                except Exception:
                    make_manual_scene_placeholder(folder / image_name, width, height, i)
                    scene_status = "needs_image"
            else:
                make_manual_scene_placeholder(folder / image_name, width, height, i)
                scene_status = "needs_image"
            result["scenes"].append({"id":i,"story_text":scene,"visual_prompt":prompt,"image_url":f"/api/storyboard/{job_id}/image/{i}","status":scene_status})
        (folder / "storyboard.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        return result
    except Exception as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(502, f"Storyboard generation failed: {exc}")

@app.get("/api/storyboard/{job_id}/image/{scene_id}")
def storyboard_image(job_id: str, scene_id: int):
    folder, data = load_project(job_id)
    scene = next((s for s in data["scenes"] if int(s.get("id", 0)) == scene_id), None)
    if scene is None:
        raise HTTPException(404, "Scene not found.")
    image = folder / f"scene_{scene_id}.png"
    if not image.exists():
        raise HTTPException(404, "Scene image not found.")
    return FileResponse(image, media_type="image/png")

@app.post("/api/projects/{job_id}/thumbnail")
async def save_project_thumbnail(job_id: str, thumbnail: UploadFile = File(...)):
    folder, data = load_project(job_id)
    if Path(thumbnail.filename or "").suffix.lower() != ".png":
        raise HTTPException(400, "Thumbnail must be a PNG image.")
    payload = await read_upload_limited(thumbnail, 10 * 1024 * 1024, "Thumbnail")
    from io import BytesIO
    try:
        with Image.open(BytesIO(payload)) as source:
            source.verify()
        with Image.open(BytesIO(payload)) as source:
            if source.format != "PNG" or source.size not in {(1280, 720), (720, 1280)}:
                raise HTTPException(400, "Thumbnail must be 1280×720 or 720×1280 PNG.")
            source.load()
            target = folder / "thumbnail.png"
            temporary = target.with_name(target.name + ".tmp")
            source.convert("RGB").save(temporary, format="PNG", optimize=True)
            temporary.replace(target)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Invalid thumbnail image: {exc}") from exc
    return {"status": "saved", "download_url": f"/api/projects/{job_id}/thumbnail"}


@app.get("/api/projects/{job_id}/thumbnail")
def get_project_thumbnail(job_id: str):
    folder, data = load_project(job_id)
    target = folder / "thumbnail.png"
    if not target.is_file():
        raise HTTPException(404, "Thumbnail has not been created for this project.")
    return FileResponse(target, media_type="image/png", filename="SHORTVERSE-thumbnail.png")


@app.post("/api/projects/{job_id}/scenes/{scene_id}/image")
async def upload_scene_image(job_id: str, scene_id: int, image: UploadFile = File(...)):
    folder, data = load_project(job_id)
    scene = next((item for item in data["scenes"] if int(item.get("id", 0)) == scene_id), None)
    if scene is None:
        raise HTTPException(404, "Scene not found.")
    suffix = Path(image.filename or "").suffix.lower()
    if suffix not in {".png", ".jpg", ".jpeg", ".webp"}:
        raise HTTPException(400, "Upload a PNG, JPG, or WEBP scene image.")
    payload = await read_upload_limited(image, 10 * 1024 * 1024, "Scene image")
    from io import BytesIO
    try:
        with Image.open(BytesIO(payload)) as source:
            source.verify()
        with Image.open(BytesIO(payload)) as source:
            if source.width < 64 or source.height < 64 or source.width > 4096 or source.height > 4096:
                raise HTTPException(400, "Scene image dimensions must be between 64 and 4096 pixels.")
            source.load()
            converted = source.convert("RGB")
            target = folder / f"scene_{scene_id}.png"
            temporary = target.with_name(target.name + ".tmp")
            converted.save(temporary, format="PNG", optimize=True)
            temporary.replace(target)
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(400, f"Invalid scene image: {exc}") from exc
    scene["status"] = "uploaded"
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "uploaded", "scene_id": scene_id, "filename": target.name, "image_url": f"/api/storyboard/{job_id}/image/{scene_id}"}


@app.patch("/api/storyboard/{job_id}/scenes/{scene_id}")
def edit_scene(job_id: str, scene_id: int, edit: SceneEdit):
    folder, data = load_project(job_id)
    scene_index = next((i for i, s in enumerate(data["scenes"]) if int(s.get("id", 0)) == scene_id), None)
    if scene_index is None:
        raise HTTPException(404, "Scene not found.")
    width, height = (768, 1365) if data["aspect_ratio"] == "9:16" else (1365, 768)
    image_name = f"scene_{scene_id}.png"
    prompt = apply_character_bible(edit.visual_prompt, data.get("character_description", ""), data["scenes"][scene_index].get("speaker", ""))
    prompt = apply_character_profiles(prompt, data.get("character_profiles", []), data["scenes"][scene_index].get("story_text", ""))
    try:
        make_ai_image(prompt, folder / image_name, width, height)
    except Exception as exc:
        raise HTTPException(502, f"Scene regeneration failed: {exc}")
    data["scenes"][scene_index]["visual_prompt"] = prompt
    data["scenes"][scene_index]["status"] = "edited"
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"updated","scene":data["scenes"][scene_index]}

@app.get("/api/projects")
def list_projects():
    projects = []
    for folder in OUT.iterdir():
        path = folder / "storyboard.json"
        if folder.is_dir() and path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                projects.append({"job_id":folder.name,"project_name":data.get("project_name","Untitled Project"),"language":data.get("language","Hindi"),
                    "aspect_ratio":data.get("aspect_ratio","9:16"),"scene_count":len(data.get("scenes",[])),
                    "script_preview":data.get("script","")[:160],"status":data.get("status","saved")})
            except Exception:
                continue
    projects.sort(key=lambda item: (OUT / item["job_id"] / "storyboard.json").stat().st_mtime, reverse=True)
    return {"projects":projects[:50]}

@app.get("/api/projects/{job_id}")
def get_project(job_id: str):
    folder, data = load_project(job_id)
    return data

@app.get("/api/projects/{job_id}/rights-notes")
def get_project_rights_notes(job_id: str):
    folder, data = load_project(job_id)
    notes_file = folder / "rights_notes.txt"
    return {"notes": notes_file.read_text(encoding="utf-8") if notes_file.exists() else ""}

@app.put("/api/projects/{job_id}/rights-notes")
def save_project_rights_notes(job_id: str, payload: dict):
    folder, data = load_project(job_id)
    notes = payload.get("notes", "")
    if not isinstance(notes, str) or len(notes) > 5000:
        raise HTTPException(400, "Rights notes must be text up to 5000 characters.")
    (folder / "rights_notes.txt").write_text(notes, encoding="utf-8")
    return {"status": "saved", "characters": len(notes)}

@app.patch("/api/projects/{job_id}/character-bible")
def update_character_bible(job_id: str, update: CharacterBibleUpdate):
    folder, data = load_project(job_id)
    description = update.character_description.strip()
    data["character_description"] = description
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "saved", "character_description": description, "characters": len(description)}

@app.get("/api/projects/{job_id}/character-profiles")
def get_character_profiles(job_id: str):
    folder, data = load_project(job_id)
    return {"profiles": data.get("character_profiles", [])}

@app.put("/api/projects/{job_id}/character-profiles")
def update_character_profiles(job_id: str, update: CharacterProfilesUpdate):
    folder, data = load_project(job_id)
    profiles = [profile.model_dump() for profile in update.profiles]
    names = [profile["name"].strip().casefold() for profile in profiles]
    if any(not name for name in names) or len(names) != len(set(names)):
        raise HTTPException(400, "Character profile names must be unique and non-empty.")
    data["character_profiles"] = profiles
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "saved", "profiles": profiles, "count": len(profiles)}

class SceneOrderUpdate(BaseModel):
    order: list[int]

@app.patch("/api/projects/{job_id}/scene-order")
def reorder_scenes(job_id: str, update: SceneOrderUpdate):
    folder, data = load_project(job_id)
    current = {int(scene["id"]): scene for scene in data["scenes"]}
    if len(update.order) != len(current) or set(update.order) != set(current):
        raise HTTPException(400, "Order must contain every scene ID exactly once.")
    data["scenes"] = [current[scene_id] for scene_id in update.order]
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"saved","order":update.order}

@app.patch("/api/projects/{job_id}/timeline")
def update_timeline(job_id: str, update: TimelineUpdate):
    folder, data = load_project(job_id)
    if len(update.durations) != len(data["scenes"]):
        raise HTTPException(400, "Provide one duration for each scene.")
    if any(value < 1 or value > 30 for value in update.durations):
        raise HTTPException(400, "Scene durations must be between 1 and 30 seconds.")
    for scene, duration in zip(data["scenes"], update.durations):
        scene["duration"] = round(float(duration), 1)
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"saved","durations":[s["duration"] for s in data["scenes"]]}

@app.get("/api/projects/{job_id}/timeline/tracks")
def get_timeline_tracks(job_id: str):
    folder, data = load_project(job_id)
    tracks = data.get("timeline_tracks")
    if not isinstance(tracks, list):
        tracks = default_timeline_tracks(data)
        data["timeline_tracks"] = tracks
        (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"tracks": tracks, "track_count": len(tracks)}


@app.put("/api/projects/{job_id}/timeline/tracks")
def save_timeline_tracks(job_id: str, update: TimelineTracksUpdate):
    folder, data = load_project(job_id)
    tracks = [track.model_dump() for track in update.tracks]
    track_ids = [track["track_id"] for track in tracks]
    if len(track_ids) != len(set(track_ids)):
        raise HTTPException(400, "Track IDs must be unique.")
    all_clip_ids = [clip["clip_id"] for track in tracks for clip in track["clips"]]
    if len(all_clip_ids) != len(set(all_clip_ids)):
        raise HTTPException(400, "Clip IDs must be unique across the entire timeline.")
    for track in tracks:
        clip_ids = [clip["clip_id"] for clip in track["clips"]]
        if len(clip_ids) != len(set(clip_ids)):
            raise HTTPException(400, f"Clip IDs must be unique within track {track['track_id']}.")
        scene_ids = {int(scene.get("id", 0)) for scene in data.get("scenes", [])}
        for clip in track["clips"]:
            if clip["scene_id"] is not None and clip["scene_id"] not in scene_ids:
                raise HTTPException(400, f"Clip {clip['clip_id']} references an unknown scene.")
            asset = clip.get("asset", "")
            if asset and (asset.startswith("/") or asset.startswith("\\\\") or "\\\\" in asset or ":" in asset
                          or any(part in ("", ".", "..") for part in asset.split("/"))):
                raise HTTPException(400, f"Clip {clip['clip_id']} has an unsafe asset path.")
            if clip["source_out"] is not None and clip["source_out"] <= clip["source_in"]:
                raise HTTPException(400, f"Clip {clip['clip_id']} has an invalid source range.")
            keyframes = clip.get("keyframes", [])
            keyframe_times = [float(frame["time"]) for frame in keyframes]
            if any(timestamp > clip["duration"] for timestamp in keyframe_times):
                raise HTTPException(400, f"Clip {clip['clip_id']} has a keyframe outside its duration.")
            if any(right <= left for left, right in zip(keyframe_times, keyframe_times[1:])):
                raise HTTPException(400, f"Clip {clip['clip_id']} keyframe times must be strictly increasing.")
    data["timeline_tracks"] = tracks
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "saved", "tracks": tracks, "track_count": len(tracks),
            "clip_count": sum(len(track["clips"]) for track in tracks)}


@app.post("/api/projects/{job_id}/timeline/assets")
async def upload_timeline_asset(job_id: str, asset: UploadFile = File(...)):
    folder, data = load_project(job_id)
    allowed = {
        ".mp4": "video", ".mov": "video", ".webm": "video", ".mkv": "video",
        ".mp3": "audio", ".wav": "audio", ".m4a": "audio", ".aac": "audio", ".ogg": "audio",
        ".png": "image", ".jpg": "image", ".jpeg": "image", ".webp": "image",
    }
    suffix = Path(asset.filename or "").suffix.lower()
    if suffix not in allowed:
        raise HTTPException(400, "Unsupported timeline asset type.")
    max_bytes = 100 * 1024 * 1024
    payload = await asset.read(max_bytes + 1)
    if not payload or len(payload) > max_bytes:
        raise HTTPException(413, "Timeline asset must be between 1 byte and 100 MB.")
    asset_dir = folder / "timeline_assets"
    asset_dir.mkdir(exist_ok=True)
    filename = f"asset_{uuid.uuid4().hex}{suffix}"
    target = asset_dir / filename
    target.write_bytes(payload)
    record = {"filename": filename, "kind": allowed[suffix], "size": len(payload)}
    data.setdefault("timeline_assets", []).append(record)
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "uploaded", "asset": f"timeline_assets/{filename}",
            "kind": allowed[suffix], "size": len(payload)}


@app.get("/api/projects/{job_id}/timeline/assets/{filename}")
def get_timeline_asset(job_id: str, filename: str):
    folder, data = load_project(job_id)
    if not re.fullmatch(r"asset_[a-f0-9]{32}\.(mp4|mov|webm|mkv|mp3|wav|m4a|aac|ogg|png|jpg|jpeg|webp)", filename):
        raise HTTPException(400, "Invalid timeline asset filename.")
    records = data.get("timeline_assets", [])
    if not any(record.get("filename") == filename for record in records):
        raise HTTPException(404, "Timeline asset not found in this project.")
    target = (folder / "timeline_assets" / filename).resolve()
    if (folder / "timeline_assets").resolve() not in target.parents or not target.is_file():
        raise HTTPException(404, "Timeline asset file is missing.")
    return FileResponse(target, filename=filename)


@app.get("/api/projects/{job_id}/timeline/render-plan")
def get_timeline_render_plan(job_id: str):
    _, data = load_project(job_id)
    tracks = data.get("timeline_tracks")
    if not isinstance(tracks, list):
        tracks = default_timeline_tracks(data)
    planned_tracks = []
    timeline_end = 0.0
    for track in tracks:
        if not track.get("visible", True):
            continue
        if track.get("muted") and track.get("track_type") == "audio":
            continue
        planned_clips = []
        for clip in track.get("clips", []):
            start = max(0.0, float(clip.get("start", 0)))
            duration = float(clip.get("duration", 0))
            if duration <= 0:
                continue
            source_in = max(0.0, float(clip.get("source_in", 0)))
            source_out = clip.get("source_out")
            if source_out is not None:
                source_out = float(source_out)
                duration = min(duration, max(0.0, source_out - source_in))
            if duration <= 0:
                continue
            end = start + duration
            timeline_end = max(timeline_end, end)
            planned_clips.append({
                "clip_id": clip["clip_id"], "kind": clip["kind"],
                "start": round(start, 3), "end": round(end, 3),
                "duration": round(duration, 3),
                "source_in": round(source_in, 3),
                "source_out": round(source_in + duration, 3),
                "scene_id": clip.get("scene_id"),
                "content": clip.get("content", ""), "asset": clip.get("asset", ""),
                "volume": float(clip.get("volume", 1.0)),
                "fade_in": min(float(clip.get("fade_in", 0)), duration),
                "fade_out": min(float(clip.get("fade_out", 0)), duration),
                "text_animation": clip.get("text_animation", "none"),
                "video_transition": clip.get("video_transition", "cut"),
                "transition_duration": min(float(clip.get("transition_duration", 0.4)), duration),
                "keyframe_easing": clip.get("keyframe_easing", "linear"),
                "keyframes": sorted([TimelineKeyframe(**frame).model_dump() for frame in clip.get("keyframes", [])], key=lambda frame: frame["time"]),
                "asset_url": (f"/api/projects/{job_id}/timeline/assets/{Path(clip['asset']).name}" if clip.get("asset", "").startswith("timeline_assets/") else None),
            })
        planned_clips.sort(key=lambda item: (item["start"], item["clip_id"]))
        planned_tracks.append({
            "track_id": track["track_id"], "track_type": track["track_type"],
            "name": track["name"], "clips": planned_clips,
        })
    return {"job_id": job_id, "tracks": planned_tracks,
            "track_count": len(planned_tracks),
            "clip_count": sum(len(track["clips"]) for track in planned_tracks),
            "duration": round(timeline_end, 3),
            "render_engine": "timeline_plan_only"}


@app.post("/api/projects/{job_id}/timeline/render")
def render_multitrack_timeline(job_id: str, request: TimelineRenderRequest = TimelineRenderRequest()):
    folder, data = load_project(job_id)
    if not shutil.which("ffmpeg"):
        raise HTTPException(503, "FFmpeg is not installed on this host.")
    plan = get_timeline_render_plan(job_id)
    if not plan["clip_count"] or plan["duration"] <= 0:
        raise HTTPException(400, "Add at least one visible timeline clip before rendering.")
    if request.quality == "1080p":
        width, height = ((1080, 1920) if data.get("aspect_ratio") == "9:16" else (1920, 1080))
    else:
        width, height = ((720, 1280) if data.get("aspect_ratio") == "9:16" else (1280, 720))
    duration = min(float(plan["duration"]), 3600.0)
    if plan["clip_count"] > 200:
        raise HTTPException(400, "A multitrack render is limited to 200 clips per project.")
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        raise HTTPException(503, "FFprobe is required to validate timeline media before rendering.")
    command = ["ffmpeg", "-y", "-f", "lavfi", "-i",
               f"color=c=black:s={width}x{height}:r=25:d={duration}"]
    video_filters = ["[0:v]format=yuv420p[base0]"]
    current_video = "base0"
    audio_labels = []
    input_index = 1
    overlay_index = 0
    temporary_text_files = []
    assets = {item.get("filename") for item in data.get("timeline_assets", [])}
    def validate_stream(source: Path, expected: str, clip_id: str):
        try:
            probe = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "stream=codec_type",
                 "-of", "csv=p=0", str(source)],
                capture_output=True, text=True, timeout=30,
            )
        except subprocess.TimeoutExpired:
            raise HTTPException(504, f"Media inspection timed out for clip {clip_id}.")
        stream_types = set(probe.stdout.splitlines()) if probe.returncode == 0 else set()
        if expected not in stream_types:
            raise HTTPException(400, f"{expected.title()} clip {clip_id} has no {expected} stream.")
    for track in plan["tracks"]:
        track_type = track.get("track_type", "")
        if track.get("visible", True) is False:
            continue
        if track.get("muted", False) and track_type == "audio":
            continue
        for clip in track["clips"]:
            kind = clip["kind"]
            if kind in ("video", "image"):
                asset = clip.get("asset", "")
                if asset.startswith("timeline_assets/"):
                    filename = Path(asset).name
                    if filename not in assets:
                        raise HTTPException(400, f"Clip {clip['clip_id']} references an unregistered asset.")
                    source = (folder / "timeline_assets" / filename).resolve()
                    if (folder / "timeline_assets").resolve() not in source.parents or not source.is_file():
                        raise HTTPException(404, f"Media for clip {clip['clip_id']} is missing.")
                elif re.fullmatch(r"scene_[0-9]+\.png", asset):
                    source = (folder / asset).resolve()
                    if folder.resolve() not in source.parents or not source.is_file():
                        raise HTTPException(404, f"Scene image for clip {clip['clip_id']} is missing.")
                else:
                    raise HTTPException(400, f"Clip {clip['clip_id']} has no supported video or image asset.")
                if kind == "image" or source.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    command += ["-loop", "1", "-t", str(clip["duration"]), "-i", str(source)]
                else:
                    validate_stream(source, "video", clip["clip_id"])
                    command += ["-ss", str(clip["source_in"]), "-t", str(clip["duration"]), "-i", str(source)]
                label = f"v{overlay_index}"
                next_label = f"base{overlay_index + 1}"
                start = clip["start"]
                end = clip["end"]
                video_chain = (
                    f"[{input_index}:v]scale={width}:{height}:force_original_aspect_ratio=decrease,"
                    f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1"
                )
                if clip.get("video_transition") == "fade":
                    fade_duration = min(clip["transition_duration"], clip["duration"] / 2)
                    fade_out_start = max(0, clip["duration"] - fade_duration)
                    video_chain += (
                        f",format=rgba,fade=t=in:st=0:d={fade_duration}:alpha=1"
                        f",fade=t=out:st={fade_out_start}:d={fade_duration}:alpha=1"
                    )
                video_chain += f",setpts=PTS-STARTPTS+{start}/TB[{label}]"
                video_filters.append(video_chain)
                keyframes = clip.get("keyframes", [])
                def keyframe_expr(field, default, time_var="t"):
                    if not keyframes:
                        return str(default)
                    frames = sorted(keyframes, key=lambda frame: frame["time"])
                    expression = str(frames[-1][field])
                    for left, right in reversed(list(zip(frames, frames[1:]))):
                        t0 = max(0.0, min(float(left["time"]), float(clip["duration"])))
                        t1 = max(0.0, min(float(right["time"]), float(clip["duration"])))
                        if t1 <= t0:
                            continue
                        v0, v1 = float(left[field]), float(right[field])
                        ratio = f"(({time_var}-{t0})/{t1-t0})"
                        easing = clip.get("keyframe_easing", "linear")
                        if easing == "ease_in":
                            ratio = f"pow({ratio},2)"
                        elif easing == "ease_out":
                            ratio = f"(1-pow(1-{ratio},2))"
                        elif easing == "ease_in_out":
                            ratio = f"if(lt({ratio},0.5),2*pow({ratio},2),1-2*pow(1-({ratio}),2))"
                        interpolated = f"({v0}+({v1}-{v0})*{ratio})"
                        expression = f"if(lt({time_var},{t1}),{interpolated},{expression})"
                    first = frames[0]
                    expression = f"if(lt({time_var},{first['time']}),{first[field]},{expression})"
                    return expression
                if keyframes:
                    local_time = f"(t-{start})"
                    scale_expr = keyframe_expr("scale", 1.0, local_time)
                    x_expr = f"(W-w)*{keyframe_expr('x', 0.5, local_time)}"
                    y_expr = f"(H-h)*{keyframe_expr('y', 0.5, local_time)}"
                    opacity_expr = keyframe_expr("opacity", 1.0, f"(T-{start})")
                    video_filters.append(
                        f"[{label}]scale=w='iw*{scale_expr}':h='ih*{scale_expr}':eval=frame,format=rgba,"
                        f"geq=r='r(X,Y)':g='g(X,Y)':b='b(X,Y)':a='255*({opacity_expr})'[{label}_kf]"
                    )
                    overlay_source = f"{label}_kf"
                else:
                    overlay_source = label
                    x_expr, y_expr = "(W-w)/2", "(H-h)/2"
                video_filters.append(
                    f"[{current_video}][{overlay_source}]overlay=x='{x_expr}':y='{y_expr}':"
                    f"enable='between(t,{start},{end})'[{next_label}]"
                )
                current_video = next_label
                input_index += 1
                overlay_index += 1
            elif kind == "audio":
                asset = clip.get("asset", "")
                filename = Path(asset).name
                if not asset.startswith("timeline_assets/") or filename not in assets:
                    raise HTTPException(400, f"Audio clip {clip['clip_id']} needs an uploaded project asset.")
                source = (folder / "timeline_assets" / filename).resolve()
                if (folder / "timeline_assets").resolve() not in source.parents or not source.is_file():
                    raise HTTPException(404, f"Audio for clip {clip['clip_id']} is missing.")
                validate_stream(source, "audio", clip["clip_id"])
                command += ["-ss", str(clip["source_in"]), "-t", str(clip["duration"]), "-i", str(source)]
                label = f"a{len(audio_labels)}"
                delay = int(round(clip["start"] * 1000))
                audio_chain = f"[{input_index}:a]asetpts=PTS-STARTPTS,volume={clip['volume']},adelay={delay}|{delay},apad,atrim=0:{duration}"
                if clip["fade_in"] > 0:
                    audio_chain += f",afade=t=in:st={clip['start']}:d={clip['fade_in']}"
                if clip["fade_out"] > 0:
                    fade_start = clip["end"] - clip["fade_out"]
                    audio_chain += f",afade=t=out:st={fade_start}:d={clip['fade_out']}"
                video_filters.append(audio_chain + f"[{label}]")
                audio_labels.append(f"[{label}]")
                input_index += 1
            elif kind == "text":
                if clip["content"].strip():
                    text_file = folder / f"timeline_text_{uuid.uuid4().hex}.txt"
                    temporary_text_files.append((text_file, clip["content"]))
                    label = f"text{overlay_index + 1}"
                    next_label = f"base{overlay_index + 1}"
                    start, end = clip["start"], clip["end"]
                    animation = clip.get("text_animation", "none")
                    alpha = (f":alpha='if(lt(t,{start}+0.4),max(0,(t-{start})/0.4),if(gt(t,{end}-0.4),max(0,({end}-t)/0.4),1))'"
                             if animation == "fade" else "")
                    y_expr = (f"h-text_h-80+if(lt(t,{start}+0.4),(1-(t-{start})/0.4)*45,0)"
                              if animation == "slide_up" else "h-text_h-80")
                    video_filters.append(
                        f"[{current_video}]drawtext=textfile='{text_file.as_posix()}':"
                        f"fontcolor=white:fontsize=36:borderw=2:bordercolor=black:"
                        f"x=(w-text_w)/2:y='{y_expr}'{alpha}:enable='between(t,{start},{end})'[{next_label}]"
                    )
                    current_video = next_label
                    overlay_index += 1
    final_video = current_video
    if audio_labels:
        mixed = "[mixed_audio]"
        video_filters.append("".join(audio_labels) + f"amix=inputs={len(audio_labels)}:duration=longest:normalize=0{mixed}")
        command += ["-filter_complex", ";".join(video_filters), "-map", f"[{final_video}]", "-map", mixed]
    else:
        command += ["-filter_complex", ";".join(video_filters), "-map", f"[{final_video}]", "-an"]
    output = folder / "multitrack_render.mp4"
    if output.exists():
        output.unlink()
    command += ["-t", str(duration), "-c:v", "libx264", "-preset", "veryfast",
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-movflags", "+faststart", str(output)]
    try:
        for temporary_text_file, text_content in temporary_text_files:
            temporary_text_file.write_text(text_content, encoding="utf-8")
        try:
            result = subprocess.run(command, capture_output=True, text=True, timeout=1800)
        except subprocess.TimeoutExpired:
            output.unlink(missing_ok=True)
            raise HTTPException(504, "Multitrack render exceeded the 30-minute limit.")
    finally:
        for temporary_text_file, _ in temporary_text_files:
            temporary_text_file.unlink(missing_ok=True)
    if result.returncode or not output.is_file() or output.stat().st_size == 0:
        output.unlink(missing_ok=True)
        raise HTTPException(500, "Multitrack render failed: " + (result.stderr or "")[-1200:])
    try:
        verification = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
             "-of", "json", str(output)],
            capture_output=True, text=True, timeout=30,
        )
    except subprocess.TimeoutExpired:
        output.unlink(missing_ok=True)
        raise HTTPException(504, "Rendered MP4 verification timed out.")
    try:
        media_info = json.loads(verification.stdout) if verification.returncode == 0 else {}
        streams = media_info.get("streams", [])
        format_duration = float(media_info.get("format", {}).get("duration", 0))
    except (ValueError, TypeError):
        streams, format_duration = [], 0.0
    video_streams = [stream for stream in streams if stream.get("codec_type") == "video"]
    audio_streams = [stream for stream in streams if stream.get("codec_type") == "audio"]
    dimensions_match = bool(video_streams) and (
        int(video_streams[0].get("width", 0)) == width
        and int(video_streams[0].get("height", 0)) == height
    )
    if not video_streams or not dimensions_match or (audio_labels and not audio_streams) or format_duration <= 0:
        output.unlink(missing_ok=True)
        raise HTTPException(500, "FFmpeg output failed MP4 verification (video dimensions, audio stream or duration).")
    return {"status": "rendered", "filename": output.name, "duration": round(format_duration, 3),
            "track_count": plan["track_count"], "clip_count": plan["clip_count"],
            "width": width, "height": height, "size_bytes": output.stat().st_size,
            "download_url": f"/api/projects/{job_id}/rendered/multitrack_render.mp4"}


@app.get("/api/projects/{job_id}/rendered/{filename}")
def download_project_render(job_id: str, filename: str):
    folder, _ = load_project(job_id)
    if filename != "multitrack_render.mp4":
        raise HTTPException(404, "Render not found.")
    target = (folder / filename).resolve()
    if folder.resolve() not in target.parents or not target.is_file():
        raise HTTPException(404, "Render file not found.")
    return FileResponse(target, media_type="video/mp4", filename=filename)


@app.post("/api/projects/{job_id}/reference-images")
async def upload_character_reference(job_id: str, reference: UploadFile = File(...)):
    folder, data = load_project(job_id)
    allowed = {".png", ".jpg", ".jpeg", ".webp"}
    suffix = Path(reference.filename or "").suffix.lower()
    if suffix not in allowed:
        raise HTTPException(400, "Upload a PNG, JPG, JPEG, or WEBP reference image.")
    payload = await read_upload_limited(reference, 10 * 1024 * 1024, "Reference image")
    refs = folder / "character_references"
    refs.mkdir(exist_ok=True)
    filename = f"reference_{uuid.uuid4().hex[:10]}{suffix}"
    target = refs / filename
    target.write_bytes(payload)
    data.setdefault("character_reference_files", []).append(filename)
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"uploaded","filename":filename,"message":"Reference image stored with this project. Current image provider does not yet condition generation on uploaded reference images."}

@app.post("/api/projects/{job_id}/voice-sample")
async def upload_voice_sample(job_id: str, sample: UploadFile = File(...)):
    folder, data = load_project(job_id)
    allowed = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
    suffix = Path(sample.filename or "").suffix.lower()
    if suffix not in allowed:
        raise HTTPException(400, "Upload an MP3, WAV, M4A, AAC, or OGG voice sample.")
    payload = await read_upload_limited(sample, 25 * 1024 * 1024, "Voice sample")
    target = folder / ("voice_reference" + suffix)
    target.write_bytes(payload)
    data["voice_reference_file"] = target.name
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"uploaded","filename":target.name,"message":"Voice sample stored privately with this project. Voice cloning is not active until a cloning provider and API credentials are configured."}

@app.post("/api/projects/{job_id}/music")
async def upload_background_music(job_id: str, music: UploadFile = File(...)):
    folder, data = load_project(job_id)
    allowed = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
    suffix = Path(music.filename or "").suffix.lower()
    if suffix not in allowed:
        raise HTTPException(400, "Upload an MP3, WAV, M4A, AAC, or OGG audio file.")
    payload = await read_upload_limited(music, 20 * 1024 * 1024, "Audio file")
    target = folder / ("background_music" + suffix)
    target.write_bytes(payload)
    data["background_music"] = target.name
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"uploaded","filename":target.name,"message":"Background music saved for this project."}

@app.get("/api/projects/{job_id}/music")
def get_background_music(job_id: str):
    folder, data = load_project(job_id)
    music_name = data.get("background_music")
    if not music_name:
        raise HTTPException(404, "No background music is saved for this project.")
    music_path = (folder / music_name).resolve()
    if music_path.parent != folder.resolve() or not music_path.is_file():
        raise HTTPException(404, "Background music file not found.")
    return FileResponse(music_path, media_type="application/octet-stream", filename=music_path.name)


@app.delete("/api/projects/{job_id}/music")
def remove_background_music(job_id: str):
    folder, data = load_project(job_id)
    music_name = data.pop("background_music", None)
    if music_name:
        music_path = (folder / music_name).resolve()
        if music_path.parent == folder.resolve() and music_path.exists():
            music_path.unlink()
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "removed", "message": "Background music removed from this project."}


@app.patch("/api/projects/{job_id}/audio-settings")
def update_audio_settings(job_id: str, update: AudioSettingsUpdate):
    folder, data = load_project(job_id)
    data["music_volume"] = round(float(update.music_volume), 2)
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"saved","music_volume":data["music_volume"]}

@app.post("/api/projects/{job_id}/scenes/{scene_id}/audio")
async def upload_scene_audio(job_id: str, scene_id: int, audio: UploadFile = File(...)):
    folder, data = load_project(job_id)
    scene = next((s for s in data["scenes"] if int(s.get("id", 0)) == scene_id), None)
    if scene is None:
        raise HTTPException(404, "Scene not found.")
    allowed = {".mp3", ".wav", ".m4a", ".aac", ".ogg"}
    suffix = Path(audio.filename or "").suffix.lower()
    if suffix not in allowed:
        raise HTTPException(400, "Upload MP3, WAV, M4A, AAC, or OGG audio.")
    payload = await read_upload_limited(audio, 15 * 1024 * 1024, "Scene audio")
    audio_dir = folder / "scene_audio"
    audio_dir.mkdir(exist_ok=True)
    filename = f"scene_{scene_id}{suffix}"
    target = audio_dir / filename
    target.write_bytes(payload)
    scene["audio_file"] = f"scene_audio/{filename}"
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"uploaded","filename":filename,"message":"Recorded scene audio saved. It will replace TTS narration for this scene during render."}

@app.get("/api/projects/{job_id}/scenes/{scene_id}/audio")
def get_scene_audio(job_id: str, scene_id: int):
    folder, data = load_project(job_id)
    scene = next((s for s in data["scenes"] if int(s.get("id", 0)) == scene_id), None)
    if scene is None or not scene.get("audio_file"):
        raise HTTPException(404, "No recorded audio is saved for this scene.")
    audio_path = (folder / scene["audio_file"]).resolve()
    allowed_dir = (folder / "scene_audio").resolve()
    if allowed_dir not in audio_path.parents or not audio_path.is_file():
        raise HTTPException(404, "Recorded scene audio file not found.")
    return FileResponse(audio_path, media_type="application/octet-stream", filename=audio_path.name)


@app.get("/api/projects/{job_id}/scenes/{scene_id}/audio/waveform")
def get_scene_audio_waveform(job_id: str, scene_id: int, points: int = 128):
    folder, data = load_project(job_id)
    scene = next((s for s in data["scenes"] if int(s.get("id", 0)) == scene_id), None)
    if scene is None or not scene.get("audio_file"):
        raise HTTPException(404, "No recorded audio is saved for this scene.")
    audio_path = (folder / scene["audio_file"]).resolve()
    allowed_dir = (folder / "scene_audio").resolve()
    if allowed_dir not in audio_path.parents or not audio_path.is_file():
        raise HTTPException(404, "Recorded scene audio file not found.")
    if not shutil.which("ffmpeg"):
        raise HTTPException(503, "FFmpeg is required to decode the audio waveform.")
    points = max(16, min(int(points), 512))
    command = ["ffmpeg", "-v", "error", "-i", str(audio_path), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"]
    try:
        decoded = subprocess.run(command, capture_output=True, timeout=45)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "Audio waveform decoding timed out.")
    if decoded.returncode or not decoded.stdout:
        raise HTTPException(422, "Audio file could not be decoded for waveform preview.")
    sample_count = len(decoded.stdout) // 2
    if sample_count < 1:
        raise HTTPException(422, "Audio file contains no readable samples.")
    samples = struct.unpack("<" + "h" * sample_count, decoded.stdout[:sample_count * 2])
    peaks = []
    for index in range(points):
        start = index * sample_count // points
        end = max(start + 1, (index + 1) * sample_count // points)
        segment = samples[start:min(end, sample_count)]
        peak = max((abs(value) for value in segment), default=0)
        peaks.append(round(peak / 32768.0, 4))
    return {"scene_id": scene_id, "sample_rate": 8000, "duration": round(sample_count / 8000, 3),
            "points": peaks, "peak": max(peaks, default=0.0)}


@app.delete("/api/projects/{job_id}/scenes/{scene_id}/audio")
def remove_scene_audio(job_id: str, scene_id: int):
    folder, data = load_project(job_id)
    scene = next((s for s in data["scenes"] if int(s.get("id", 0)) == scene_id), None)
    if scene is None:
        raise HTTPException(404, "Scene not found.")
    audio_name = scene.get("audio_file")
    if audio_name:
        audio_path = (folder / audio_name).resolve()
        allowed_dir = (folder / "scene_audio").resolve()
        if allowed_dir in audio_path.parents and audio_path.exists():
            audio_path.unlink()
    scene.pop("audio_file", None)
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "removed", "message": "Recorded audio removed; standard TTS will be used for this scene."}


class RenderSettings(BaseModel):
    quality: str = Field(default="720p", pattern="^(720p|1080p)$")
    subtitle_size: int = Field(default=24, ge=16, le=48)
    subtitle_position: str = Field(default="bottom", pattern="^(bottom|middle|top)$")
    subtitle_color: str = Field(default="white", pattern="^(white|yellow|cyan)$")

@app.post("/api/render/{job_id}")
def render_storyboard(job_id: str, settings: RenderSettings = RenderSettings()):
    # This stage currently exports the approved storyboard as a narrated motion draft.
    folder, data = load_project(job_id)
    if any(scene.get("status") == "needs_image" for scene in data.get("scenes", [])):
        raise HTTPException(400, "Upload an image for every placeholder scene before rendering.")
    ffmpeg = shutil.which("ffmpeg")
    ffprobe = shutil.which("ffprobe")
    if not ffmpeg:
        raise HTTPException(503, "FFmpeg is not installed on this host.")
    if not ffprobe:
        raise HTTPException(503, "FFprobe is required to validate the rendered MP4.")
    video = folder / "shortverse.mp4"
    video.unlink(missing_ok=True)
    lang = {"Hindi":"hi","Urdu":"ur","English":"en"}.get(data.get("language"), "hi")
    audio_parts = []
    audio_list = folder / "audio_concat.txt"
    for i, scene_data in enumerate(data["scenes"], 1):
        duration = float(scene_data.get("duration", 5))
        source_name = scene_data.get("audio_file")
        source_audio = folder / source_name if source_name else folder / f"tts_scene_{i}.mp3"
        if not source_name:
            try:
                gTTS(text=scene_data["story_text"], lang=lang).save(str(source_audio))
            except Exception as exc:
                raise HTTPException(502, f"Voice generation failed for scene {scene_data.get('id')}: {exc}")
        segment = folder / f"audio_segment_{i}.m4a"
        voice_volume = float(scene_data.get("voice_volume", 1.0))
        audio_cmd = ["ffmpeg","-y","-i",str(source_audio),"-af",f"volume={voice_volume},apad,atrim=0:{duration}","-t",str(duration),"-c:a","aac","-b:a","128k",str(segment)]
        try:
            audio_result = subprocess.run(audio_cmd, capture_output=True, text=True, timeout=300)
        except subprocess.TimeoutExpired:
            raise HTTPException(504, f"Scene audio processing timed out for scene {scene_data.get('id')}.")
        if audio_result.returncode:
            raise HTTPException(500,"Scene audio processing failed: "+audio_result.stderr[-400:])
        audio_parts.append(segment)
    audio_list.write_text("".join(f"file '{p.as_posix()}'\n" for p in audio_parts), encoding="utf-8")
    audio = folder / "voice_timeline.m4a"
    try:
        audio_result = subprocess.run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(audio_list),"-c","copy",str(audio)],capture_output=True,text=True,timeout=300)
    except subprocess.TimeoutExpired:
        raise HTTPException(504, "Scene audio assembly timed out.")
    if audio_result.returncode:
        raise HTTPException(500,"Scene audio assembly failed: "+audio_result.stderr[-400:])
    if settings.quality == "1080p":
        width, height = (1080,1920) if data["aspect_ratio"] == "9:16" else (1920,1080)
    else:
        width, height = (720,1280) if data["aspect_ratio"] == "9:16" else (1280,720)
    # Build a timed subtitle file for optional in-video styling.
    elapsed = 0.0
    subtitle_rows = []
    def subtitle_stamp(seconds):
        millis = int(round(seconds * 1000))
        hours, millis = divmod(millis, 3600000)
        minutes, millis = divmod(millis, 60000)
        secs, millis = divmod(millis, 1000)
        return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"
    for subtitle_index, subtitle_scene in enumerate(data["scenes"], 1):
        subtitle_duration = float(subtitle_scene.get("duration", 5))
        subtitle_text = subtitle_scene.get("subtitle_text", subtitle_scene["story_text"])
        subtitle_rows.append(f"{subtitle_index}\n{subtitle_stamp(elapsed)} --> {subtitle_stamp(elapsed + subtitle_duration)}\n{subtitle_text}\n")
        elapsed += subtitle_duration
    subtitle_file = folder / "render_subtitles.srt"
    subtitle_file.write_text("\n".join(subtitle_rows), encoding="utf-8-sig")
    clips=[]
    for i, scene_data in enumerate(data["scenes"], 1):
        scene_id = int(scene_data["id"])
        image = folder / f"scene_{scene_id}.png"
        clip = folder / f"clip_{i}.mp4"
        duration = float(scene_data.get("duration", 5))
        frames = max(25, int(duration * 25))
        zoom = f"zoompan=z='min(zoom+0.0008,1.08)':d={frames}:s={width}x{height}:fps=25"
        transition = scene_data.get("transition", "cut")
        if transition == "fade":
            fade_start = max(0, duration - 0.35)
            video_filter = zoom + f",fade=t=in:st=0:d=0.35,fade=t=out:st={fade_start}:d=0.35"
        else:
            video_filter = zoom
        try:
            p = subprocess.run(["ffmpeg","-y","-loop","1","-i",str(image),"-vf",video_filter,"-t",str(duration),"-an","-c:v","libx264","-preset","veryfast","-pix_fmt","yuv420p",str(clip)],capture_output=True,text=True,timeout=300)
        except subprocess.TimeoutExpired:
            raise HTTPException(504, f"Motion render timed out for scene {scene_id}.")
        if p.returncode: raise HTTPException(500,"Motion render failed: "+p.stderr[-500:])
        clips.append(clip)
    concat=folder/"concat.txt"
    concat.write_text("".join(f"file '{p.as_posix()}'\n" for p in clips))
    music_name = data.get("background_music")
    music_path = folder / music_name if music_name else None
    color_code = {"white":"&H00FFFFFF","yellow":"&H0000FFFF","cyan":"&H00FFFF00"}[settings.subtitle_color]
    alignment = {"bottom":2,"middle":5,"top":8}[settings.subtitle_position]
    subtitle_path = str(subtitle_file).replace("\\\\", "/").replace(":", "\\\\:")
    subtitle_filter = f"subtitles=filename='{subtitle_path}':force_style='FontSize={settings.subtitle_size},PrimaryColour={color_code},Outline=1,BorderStyle=1,Alignment={alignment},MarginV=36'"
    if music_path and music_path.exists():
        command = ["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat),"-i",str(audio),"-stream_loop","-1","-i",str(music_path),
                   "-filter_complex",f"[1:a]volume=1.0[voice];[2:a]volume={data.get('music_volume', 0.18)}[music];[voice][music]amix=inputs=2:duration=first:dropout_transition=2[aout]",
                   "-map","0:v","-map","[aout]","-vf",f"scale={width}:{height},{subtitle_filter},format=yuv420p","-c:v","libx264","-preset","veryfast","-c:a","aac","-shortest","-movflags","+faststart",str(video)]
    else:
        command = ["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat),"-i",str(audio),"-vf",f"scale={width}:{height},{subtitle_filter},format=yuv420p","-c:v","libx264","-preset","veryfast","-c:a","aac","-shortest","-movflags","+faststart",str(video)]
    try:
        p = subprocess.run(command, capture_output=True, text=True, timeout=1800)
    except subprocess.TimeoutExpired:
        video.unlink(missing_ok=True)
        raise HTTPException(504, "Storyboard video render exceeded the 30-minute limit.")
    if p.returncode or not video.is_file() or video.stat().st_size == 0:
        video.unlink(missing_ok=True)
        raise HTTPException(500, "Video render failed: " + (p.stderr or "")[-500:])
    try:
        verification = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "stream=codec_type,width,height:format=duration",
             "-of", "json", str(video)],
            capture_output=True, text=True, timeout=30,
        )
    except subprocess.TimeoutExpired:
        video.unlink(missing_ok=True)
        raise HTTPException(504, "Rendered storyboard MP4 verification timed out.")
    try:
        media_info = json.loads(verification.stdout) if verification.returncode == 0 else {}
        streams = media_info.get("streams", [])
        video_stream = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
        has_audio = any(stream.get("codec_type") == "audio" for stream in streams)
        duration_seconds = float(media_info.get("format", {}).get("duration", 0))
    except (ValueError, TypeError):
        video_stream, has_audio, duration_seconds = None, False, 0.0
    if (not video_stream or int(video_stream.get("width", 0)) != width
            or int(video_stream.get("height", 0)) != height or not has_audio or duration_seconds <= 0):
        video.unlink(missing_ok=True)
        raise HTTPException(500, "Rendered storyboard MP4 failed video, audio, resolution or duration verification.")
    return {"job_id":job_id,"status":"completed","visual_mode":"approved_storyboard_still_images_with_motion",
            "width":width,"height":height,"duration":round(duration_seconds,3),
            "size_bytes":video.stat().st_size,"download_url":f"/download/{job_id}"}

@app.post("/api/produce")
def produce(req: ProduceRequest):
    # Backward-compatible legacy route; storyboard-first is the preferred workflow.
    result = create_storyboard(req)
    return render_storyboard(result["job_id"])

@app.get("/download/{job_id}/subtitles")
def download_subtitles(job_id: str):
    folder, data = load_project(job_id)
    elapsed = 0.0
    rows = []
    def stamp(seconds):
        millis = int(round(seconds * 1000))
        hours, millis = divmod(millis, 3600000)
        minutes, millis = divmod(millis, 60000)
        secs, millis = divmod(millis, 1000)
        return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"
    for index, scene in enumerate(data["scenes"], 1):
        duration = float(scene.get("duration", 5))
        rows.append(f"{index}\n{stamp(elapsed)} --> {stamp(elapsed + duration)}\n{scene.get('subtitle_text', scene['story_text'])}\n")
        elapsed += duration
    target = folder / "subtitles.srt"
    target.write_text("\n".join(rows), encoding="utf-8-sig")
    return FileResponse(target, media_type="application/x-subrip", filename="SHORTVERSE-subtitles.srt")

@app.get("/download/{job_id}")
def download(job_id: str):
    folder, data = load_project(job_id)
    video = folder / "shortverse.mp4"
    if not video.is_file():
        raise HTTPException(404, "Video not found")
    return FileResponse(video, media_type="video/mp4", filename="SHORTVERSE-Short.mp4")


class SceneTransitionUpdate(BaseModel):
    transition: str = Field(default="cut", pattern="^(cut|fade)$")

@app.patch("/api/projects/{job_id}/scenes/{scene_id}/transition")
def update_scene_transition(job_id: str, scene_id: int, update: SceneTransitionUpdate):
    folder, data = load_project(job_id)
    scene = next((s for s in data["scenes"] if int(s.get("id", 0)) == scene_id), None)
    if scene is None:
        raise HTTPException(404, "Scene not found.")
    scene["transition"] = update.transition
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status":"saved","transition":scene["transition"]}

class SceneContentUpdate(BaseModel):
    story_text: str = Field(min_length=1, max_length=5000)
    speaker: str = Field(default="", max_length=120)
    subtitle_text: str | None = Field(default=None, max_length=5000)

@app.patch("/api/projects/{job_id}/scenes/{scene_id}/content")
def update_scene_content(job_id: str, scene_id: int, update: SceneContentUpdate):
    folder, data = load_project(job_id)
    scene = next((s for s in data["scenes"] if int(s.get("id", 0)) == scene_id), None)
    if scene is None:
        raise HTTPException(404, "Scene not found.")
    scene["story_text"] = update.story_text.strip()
    scene["speaker"] = update.speaker.strip()
    if update.subtitle_text is not None:
        scene["subtitle_text"] = update.subtitle_text.strip()
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "saved", "scene": scene}

@app.post("/api/projects/{job_id}/scenes/{scene_id}/duplicate")
def duplicate_scene(job_id: str, scene_id: int):
    folder, data = load_project(job_id)
    index = next((i for i, s in enumerate(data["scenes"]) if int(s.get("id", 0)) == scene_id), None)
    if index is None:
        raise HTTPException(404, "Scene not found.")
    new_id = max([int(s.get("id", 0)) for s in data["scenes"]] + [0]) + 1
    original = data["scenes"][index]
    clone = dict(original)
    clone["id"] = new_id
    clone["status"] = "duplicated"
    clone["image_url"] = f"/api/storyboard/{job_id}/image/{new_id}"
    data["scenes"].insert(index + 1, clone)
    source = folder / f"scene_{scene_id}.png"
    target = folder / f"scene_{new_id}.png"
    if source.exists():
        shutil.copy2(source, target)
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "duplicated", "scene": clone}

@app.delete("/api/projects/{job_id}/scenes/{scene_id}")
def delete_scene(job_id: str, scene_id: int):
    folder, data = load_project(job_id)
    if len(data["scenes"]) <= 1:
        raise HTTPException(400, "A project must keep at least one scene.")
    index = next((i for i, s in enumerate(data["scenes"]) if int(s.get("id", 0)) == scene_id), None)
    if index is None:
        raise HTTPException(404, "Scene not found.")
    data["scenes"].pop(index)
    image = folder / f"scene_{scene_id}.png"
    if image.exists():
        image.unlink()
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "deleted", "scene_id": scene_id}


class ProjectRename(BaseModel):
    name: str = Field(min_length=1, max_length=100)

@app.patch("/api/projects/{job_id}/name")
def rename_project(job_id: str, update: ProjectRename):
    folder, data = load_project(job_id)
    name = re.sub(r"\s+", " ", update.name).strip()
    if not name:
        raise HTTPException(400, "Project name cannot be empty.")
    data["project_name"] = name
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "renamed", "project_name": name}

@app.delete("/api/projects/{job_id}")
def delete_project(job_id: str):
    folder, data = load_project(job_id)
    shutil.rmtree(folder)
    return {"status": "deleted", "job_id": job_id}


@app.get("/api/projects/{job_id}/export-archive")
def export_project_archive(job_id: str):
    folder, data = load_project(job_id)
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", data.get("project_name", "SHORTVERSE-project")).strip("-") or "SHORTVERSE-project"
    target = folder / "project_backup.zip"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for item in folder.rglob("*"):
            if item.is_file() and item != target:
                archive.write(item, item.relative_to(folder))
    return FileResponse(target, media_type="application/zip", filename=f"{safe_name}-backup.zip")


@app.post("/api/projects/import-archive")
async def import_project_archive(archive: UploadFile = File(...)):
    payload = await read_upload_limited(archive, 100 * 1024 * 1024, "Project backup")
    job_id = uuid.uuid4().hex
    folder = OUT / job_id
    folder.mkdir(parents=True, exist_ok=False)
    try:
        import io
        with zipfile.ZipFile(io.BytesIO(payload), "r") as source:
            members = source.infolist()
            if len(members) > 2000:
                raise HTTPException(400, "Backup contains too many files.")
            expanded = sum(item.file_size for item in members)
            max_expanded = 250 * 1024 * 1024
            if expanded > max_expanded:
                raise HTTPException(413, "Expanded project backup exceeds 250 MB.")
            actual_expanded = 0
            seen_paths = set()
            import stat
            for item in members:
                raw_name = item.filename
                member_path = Path(raw_name)
                mode = item.external_attr >> 16
                if (not raw_name or "\x00" in raw_name or "\\" in raw_name
                        or member_path.is_absolute() or ".." in member_path.parts
                        or not member_path.parts or ":" in member_path.parts[0]
                        or stat.S_ISLNK(mode)):
                    raise HTTPException(400, "Backup contains an unsafe file path or link.")
                normalized_name = member_path.as_posix().rstrip("/")
                if normalized_name in seen_paths:
                    raise HTTPException(400, "Backup contains duplicate file paths.")
                seen_paths.add(normalized_name)
                if item.flag_bits & 0x1:
                    raise HTTPException(400, "Encrypted project backups are not supported.")
                if item.is_dir():
                    continue
                destination = (folder / member_path).resolve()
                if folder.resolve() not in destination.parents:
                    raise HTTPException(400, "Backup contains an unsafe file path.")
                destination.parent.mkdir(parents=True, exist_ok=True)
                with source.open(item, "r") as src, destination.open("wb") as dst:
                    written = 0
                    while True:
                        remaining = max_expanded - actual_expanded
                        chunk = src.read(min(1024 * 1024, remaining + 1))
                        if not chunk:
                            break
                        written += len(chunk)
                        actual_expanded += len(chunk)
                        if actual_expanded > max_expanded or written > item.file_size:
                            raise HTTPException(413, "Expanded project backup exceeds its declared or allowed size.")
                        dst.write(chunk)
                    if written != item.file_size:
                        raise HTTPException(400, "Backup contains a file with an invalid expanded size.")
        project_file = folder / "storyboard.json"
        if not project_file.exists():
            raise HTTPException(400, "Backup is missing storyboard.json.")
        data = json.loads(project_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict) or not isinstance(data.get("scenes"), list) or not data["scenes"]:
            raise HTTPException(400, "Backup contains invalid project data.")
        data["job_id"] = job_id
        project_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"status": "imported", "job_id": job_id, "project_name": data.get("project_name", "Restored project")}
    except HTTPException:
        shutil.rmtree(folder, ignore_errors=True)
        raise
    except (zipfile.BadZipFile, json.JSONDecodeError, OSError, ValueError) as exc:
        shutil.rmtree(folder, ignore_errors=True)
        raise HTTPException(400, f"Could not restore project backup: {exc}")


@app.get("/api/projects/{job_id}/export")
def export_project(job_id: str):
    folder, data = load_project(job_id)
    target = folder / "project_backup.json"
    target.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    safe_name = re.sub(r"[^a-zA-Z0-9_-]+", "-", data.get("project_name", "SHORTVERSE-project")).strip("-") or "SHORTVERSE-project"
    return FileResponse(target, media_type="application/json", filename=f"{safe_name}.json")


class SceneVoiceSettings(BaseModel):
    voice_volume: float = Field(default=1.0, ge=0, le=2)

@app.patch("/api/projects/{job_id}/scenes/{scene_id}/voice-settings")
def update_scene_voice_settings(job_id: str, scene_id: int, update: SceneVoiceSettings):
    folder, data = load_project(job_id)
    scene = next((s for s in data["scenes"] if int(s.get("id", 0)) == scene_id), None)
    if scene is None:
        raise HTTPException(404, "Scene not found.")
    scene["voice_volume"] = round(float(update.voice_volume), 2)
    (folder / "storyboard.json").write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {"status": "saved", "voice_volume": scene["voice_volume"]}
