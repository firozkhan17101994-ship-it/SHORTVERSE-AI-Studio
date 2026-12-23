import os, uuid, re, subprocess, shutil, time
from pathlib import Path
from urllib.parse import quote
import requests
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from gtts import gTTS
from PIL import Image, ImageDraw, ImageFont

app = FastAPI(title="SHORTVERSE AI Studio Backend", version="2.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False, allow_methods=["*"], allow_headers=["*"])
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

def split_script(script, count):
    parts = [p.strip() for p in re.split(r'(?<=[.!?।؟])\s+|\n+', script) if p.strip()]
    if len(parts) <= count:
        return parts
    # Keep sentences in chronological order and distribute them evenly.
    groups = [[] for _ in range(count)]
    for i, part in enumerate(parts):
        groups[min(count - 1, i * count // len(parts))].append(part)
    return [" ".join(g) for g in groups if g]

def visual_prompt(scene, index, total, ratio, character_anchor):
    # Preserve the story's own events; do not invent named characters or dialogue.
    clean = re.sub(r'["“”]', "", scene).strip()
    framing = "vertical portrait 9:16 composition" if ratio == "9:16" else "wide cinematic 16:9 composition"
    return (f"{STYLE}. {framing}. Scene {index} of {total}. "
            f"Visualize this exact story moment: {clean}. "
            f"Recurring character continuity: {character_anchor}. "
            "Show a single coherent moment with believable human anatomy, expressive faces, "
            "period-appropriate clothing and environment when implied by the story. "
            "Do not render written words, captions, logos or collage panels.")

def get_character_anchor(script):
    # Lightweight continuity hint: names and recurring capitalized/Hindi name-like tokens.
    tokens = re.findall(r'\b[A-Z][a-z]{2,}\b', script)
    names = list(dict.fromkeys(tokens))[:5]
    if names:
        return "Keep recurring story characters visually consistent across all scenes; character names mentioned: " + ", ".join(names)
    return "Keep the same recurring people visually consistent across all scenes; infer appearance conservatively from the story and do not change clothing or age between adjacent scenes."

def make_ai_image(prompt, target, width, height):
    if not POLLINATIONS_KEY:
        return False
    url = "https://gen.pollinations.ai/image/" + quote(prompt, safe="")
    try:
        response = requests.get(url, params={"model": IMAGE_MODEL, "width": width, "height": height}, headers={"Authorization": "Bearer " + POLLINATIONS_KEY}, timeout=(20, 180))
        response.raise_for_status()
        if not response.headers.get("content-type", "").startswith("image/"):
            raise RuntimeError("Image provider did not return an image.")
        target.write_bytes(response.content)
        return target.stat().st_size > 5000
    except Exception as exc:
        raise RuntimeError(f"AI image generation failed: {exc}")

@app.get("/")
def root():
    return {"app":"SHORTVERSE AI Studio","status":"online","version":"2.0"}

@app.get("/health")
def health():
    return {"status":"ok","ffmpeg":bool(shutil.which("ffmpeg")),"ai_images_configured":bool(POLLINATIONS_KEY),"image_model":IMAGE_MODEL if POLLINATIONS_KEY else None}

@app.post("/api/produce")
def produce(req: ProduceRequest):
    if not shutil.which("ffmpeg"):
        raise HTTPException(503, "FFmpeg is not installed on this host.")
    if req.aspect_ratio not in ("9:16", "16:9"):
        raise HTTPException(400, "aspect_ratio must be 9:16 or 16:9.")
    width, height = (720, 1280) if req.aspect_ratio == "9:16" else (1280, 720)
    font_candidates = {
        "Hindi": ["/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf"],
        "Urdu": ["/usr/share/fonts/truetype/noto/NotoNaskhArabic-Regular.ttf", "/usr/share/fonts/truetype/noto/NotoSansArabic-Regular.ttf"],
        "English": ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]
    }
    font = next((p for p in font_candidates.get(req.language, []) if Path(p).exists()), None)
    if not font:
        font = next((p for p in ["/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"] if Path(p).exists()), None)
    if not font:
        raise HTTPException(503, "Required text fonts are not installed on this host.")
    job_id = uuid.uuid4().hex
    job_dir = OUT / job_id
    job_dir.mkdir(parents=True, exist_ok=True)
    scenes = split_script(req.script, req.scene_count)
    if not scenes:
        raise HTTPException(400, "Script could not be split into scenes.")
    lang = {"Hindi":"hi", "Urdu":"ur", "English":"en"}.get(req.language, "hi")
    audio = job_dir / "voice.mp3"
    try:
        gTTS(text=" ".join(scenes), lang=lang).save(str(audio))
    except Exception as e:
        raise HTTPException(502, f"Voice generation failed: {e}")
    clips=[]
    anchor = get_character_anchor(req.script)
    ai_images = bool(POLLINATIONS_KEY)
    for i, scene in enumerate(scenes, 1):
        words = scene.split()
        lines, line = [], ""
        max_chars = 34 if req.aspect_ratio == "9:16" else 48
        for word in words:
            candidate = (line + " " + word).strip()
            if len(candidate) > max_chars and line:
                lines.append(line); line = word
            else:
                line = candidate
        if line: lines.append(line)
        textfile = job_dir / f"scene_{i}.txt"
        textfile.write_text("\n".join(lines), encoding="utf-8")
        image = job_dir / f"scene_{i}.png"
        if ai_images:
            prompt = visual_prompt(scene, i, len(scenes), req.aspect_ratio, anchor)
            try:
                make_ai_image(prompt, image, width, height)
            except Exception as exc:
                raise HTTPException(502, str(exc))
        else:
            # Explicit fallback until the owner adds a Pollinations key in Render environment.
            try:
                canvas = Image.new("RGB", (width, height), (21, 27, 43))
                draw = ImageDraw.Draw(canvas, "RGBA")
                draw.rounded_rectangle((36, height * 0.22, width - 36, height * 0.78), radius=28, fill=(0, 0, 0, 150), outline=(255, 255, 255, 45), width=2)
                layout = ImageFont.Layout.RAQM
                pil_font = ImageFont.truetype(font, 42 if req.aspect_ratio == "9:16" else 48, layout_engine=layout)
                # Pillow/RAQM performs proper Indic and Arabic shaping; FFmpeg drawtext often does not.
                max_width = width - 112
                wrapped, current = [], ""
                for word in " ".join(lines).split():
                    trial = (current + " " + word).strip()
                    if current and draw.textlength(trial, font=pil_font, direction="ltr") > max_width:
                        wrapped.append(current); current = word
                    else:
                        current = trial
                if current: wrapped.append(current)
                rendered = "\\n".join(wrapped)
                draw.multiline_text((width // 2, height // 2), rendered, font=pil_font, fill=(255,255,255,255), anchor="mm", align="center", spacing=18, direction="ltr")
                canvas.save(image, format="PNG")
            except Exception as exc:
                raise HTTPException(500, f"Unicode text rendering failed: {exc}")
        clip = job_dir / f"clip_{i}.mp4"
        frames = 25 * 5
        zoom = f"zoompan=z='min(zoom+0.0008,1.08)':d={frames}:s={width}x{height}:fps=25"
        p=subprocess.run(["ffmpeg","-y","-loop","1","-i",str(image),"-vf",zoom,"-t","5","-an","-c:v","libx264","-preset","veryfast","-pix_fmt","yuv420p",str(clip)],capture_output=True,text=True)
        if p.returncode: raise HTTPException(500,"Motion render failed: "+p.stderr[-700:])
        clips.append(clip)
    concat=job_dir/"concat.txt"
    concat.write_text("".join(f"file '{p.as_posix()}'\n" for p in clips))
    video=job_dir/"shortverse.mp4"
    p=subprocess.run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat),"-i",str(audio),"-vf",f"scale={width}:{height},format=yuv420p","-c:v","libx264","-preset","veryfast","-c:a","aac","-shortest","-movflags","+faststart",str(video)],capture_output=True,text=True)
    if p.returncode: raise HTTPException(500,"Video render failed: "+p.stderr[-700:])
    return {"job_id":job_id,"scene_count":len(scenes),"aspect_ratio":req.aspect_ratio,"status":"completed","visual_mode":"ai_generated_images" if ai_images else "basic_text_fallback","download_url":f"/download/{job_id}"}

@app.get("/download/{job_id}")
def download(job_id: str):
    from fastapi.responses import FileResponse
    video=OUT/job_id/"shortverse.mp4"
    if not video.exists(): raise HTTPException(404,"Video not found")
    return FileResponse(video,media_type="video/mp4",filename="SHORTVERSE-Short.mp4")
