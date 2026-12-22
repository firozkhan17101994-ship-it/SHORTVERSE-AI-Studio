import os, uuid, re, subprocess, shutil
from pathlib import Path
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field
from gtts import gTTS

app = FastAPI(title="SHORTVERSE AI Studio Backend", version="1.1")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_credentials=False, allow_methods=["*"], allow_headers=["*"])
OUT = Path(os.getenv("OUTPUT_DIR", "/tmp/shortverse"))
OUT.mkdir(parents=True, exist_ok=True)

class ProduceRequest(BaseModel):
    script: str = Field(min_length=20, max_length=20000)
    language: str = "Hindi"
    scene_count: int = Field(default=6, ge=4, le=8)
    aspect_ratio: str = "9:16"

def split_script(script, count):
    parts = [p.strip() for p in re.split(r'(?<=[.!?।؟])\\s+|\\n+', script) if p.strip()]
    if len(parts) <= count:
        return parts
    size = max(1, (len(parts) + count - 1) // count)
    return [" ".join(parts[i:i+size]) for i in range(0, len(parts), size)][:count]

@app.get("/")
def root():
    return {"app":"SHORTVERSE AI Studio","status":"online","message":"Backend is running"}

@app.get("/health")
def health():
    return {"status":"ok","ffmpeg":bool(shutil.which("ffmpeg"))}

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
    for i, scene in enumerate(scenes, 1):
        # Use a UTF-8 text file so Devanagari/Arabic characters are not lost by shell/filter escaping.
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
        textfile.write_text("\\n".join(lines), encoding="utf-8")
        image = job_dir / f"scene_{i}.png"
        fontsize = 42 if req.aspect_ratio == "9:16" else 48
        vf = f"drawtext=fontfile='{font}':textfile='{textfile}':fontcolor=white:fontsize={fontsize}:line_spacing=18:x=(w-text_w)/2:y=(h-text_h)/2:box=1:boxcolor=black@0.45:boxborderw=24"
        cmd=["ffmpeg","-y","-f","lavfi","-i",f"color=c=0x151b2b:s={width}x{height}:d=5","-vf",vf,"-frames:v","1",str(image)]
        p=subprocess.run(cmd,capture_output=True,text=True)
        if p.returncode: raise HTTPException(500, "Scene rendering failed: "+p.stderr[-700:])
        clips.append(image)
    concat=job_dir/"concat.txt"
    concat.write_text("".join(f"file '{p.as_posix()}'\\nduration 5\\n" for p in clips)+f"file '{clips[-1].as_posix()}'\\n")
    video=job_dir/"shortverse.mp4"
    p=subprocess.run(["ffmpeg","-y","-f","concat","-safe","0","-i",str(concat),"-i",str(audio),"-vf",f"scale={width}:{height},format=yuv420p","-c:v","libx264","-preset","veryfast","-c:a","aac","-shortest","-movflags","+faststart",str(video)],capture_output=True,text=True)
    if p.returncode: raise HTTPException(500,"Video render failed: "+p.stderr[-700:])
    return {"job_id":job_id,"scene_count":len(scenes),"aspect_ratio":req.aspect_ratio,"status":"completed","download_url":f"/download/{job_id}"}

@app.get("/download/{job_id}")
def download(job_id: str):
    from fastapi.responses import FileResponse
    video=OUT/job_id/"shortverse.mp4"
    if not video.exists(): raise HTTPException(404,"Video not found")
    return FileResponse(video,media_type="video/mp4",filename="SHORTVERSE-Short.mp4")
