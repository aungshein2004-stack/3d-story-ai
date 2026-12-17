import os
import json
import uuid
import asyncio
import subprocess
import requests
import wikipediaapi
import edge_tts
import fal_client
from fastapi import FastAPI, UploadFile, File, Form
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from google import genai
from typing import Optional

app = FastAPI(title="3D Story AI Studio API")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

OUTPUT_DIR = "outputs"
os.makedirs(OUTPUT_DIR, exist_ok=True)
app.mount("/outputs", StaticFiles(directory=OUTPUT_DIR), name="outputs")

# API Keys (Server / Environment Variables မှ ဖတ်ယူမည်)
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
FAL_KEY = os.environ.get("FAL_KEY", "")
if FAL_KEY:
    os.environ["FAL_KEY"] = FAL_KEY

client = genai.Client(api_key=GEMINI_API_KEY) if GEMINI_API_KEY else None

# 1. Wikipedia ရှာဖွေခြင်း
def get_wiki_summary(topic: str, lang: str = "en") -> str:
    wiki = wikipediaapi.Wikipedia(user_agent="3DStoryAI/1.0", language=lang)
    page = wiki.page(topic)
    if page.exists():
        return page.summary[:3000]
    if lang != "en":
        wiki_en = wikipediaapi.Wikipedia(user_agent="3DStoryAI/1.0", language="en")
        page_en = wiki_en.page(topic)
        if page_en.exists():
            return page_en.summary[:3000]
    return f"Story about {topic}"

# 2. Gemini ဖြင့် ကြာချိန်အလိုက် ဇာတ်ညွှန်းနှင့် Thumbnail Prompt ထုတ်ခြင်း
@app.post("/api/script")
async def generate_script_endpoint(
    topic: str = Form(...),
    language: str = Form("my"),
    duration_minutes: int = Form(1),
):
    if not client:
        return JSONResponse({"error": "GEMINI_API_KEY မထည့်ရသေးပါ။"}, status_code=400)

    lang_map = {"my": "Burmese (မြန်မာ)", "en": "English", "th": "Thai (ไทย)"}
    target_lang = lang_map.get(language, "Burmese")
    num_scenes = max(4, duration_minutes * 5)
    info = get_wiki_summary(topic, language if language in ["my", "th", "en"] else "en")

    prompt = f"""
    Create a captivating 3D animated story script in {target_lang} based on: {info}.
    Target video duration: {duration_minutes} minute(s).
    Split into EXACTLY {num_scenes} scenes so that the narration naturally fills about {duration_minutes} minute(s).

    Return ONLY valid JSON (no markdown fences, no extra text):
    {{
      "title": "Catchy title in {target_lang}",
      "thumbnail_prompt": "3D Pixar animation style movie poster, cinematic lighting, dramatic composition about {topic}, no text, in English",
      "scenes": [
        {{
          "narration": "Narration text for this scene in {target_lang}",
          "video_prompt": "3D Pixar animation style, cinematic lighting, smooth character motion describing this scene in English"
        }}
      ]
    }}
    """
    try:
        response = client.models.generate_content(
            model="gemini-3.5-flash",
            contents=prompt,
        )
        text = response.text.strip().replace("```json", "").replace("```", "")
        data = json.loads(text)
        return data
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)

# 3. Edge-TTS အသံထုတ်ခြင်း (မြန်မာ / အင်္ဂလိပ် / ထိုင်း)
async def make_tts(text: str, voice: str, out_path: str):
    communicate = edge_tts.Communicate(text, voice)
    await communicate.save(out_path)

# 4. Fal.ai ဖြင့် တကယ့် 3D Animation Video Clip ထုတ်ခြင်း
def generate_3d_video_clip(prompt: str, out_path: str):
    result = fal_client.subscribe(
        "fal-ai/ltx-video",
        arguments={"prompt": prompt},
    )
    video_url = result["video"]["url"]
    data = requests.get(video_url, timeout=120).content
    with open(out_path, "wb") as f:
        f.write(data)

# 5. Fal.ai ဖြင့် Thumbnail ထုတ်ခြင်း (9:16 & 16:9)
def generate_thumbnail(prompt: str, aspect: str, out_path: str):
    image_size = "portrait_16_9" if aspect == "9:16" else "landscape_16_9"
    result = fal_client.subscribe(
        "fal-ai/flux/schnell",
        arguments={"prompt": prompt, "image_size": image_size},
    )
    img_url = result["images"][0]["url"]
    data = requests.get(img_url, timeout=60).content
    with open(out_path, "wb") as f:
        f.write(data)

# 6. FFmpeg ဖြင့် Video + Audio + Subtitle + Watermark (Logo / Channel Text) ပေါင်းစပ်ခြင်း
def compose_final_video(
    clip_paths, audio_paths, narrations, out_path,
    width, height,
    enable_sub, sub_color, sub_size, sub_pos, sub_bg,
    logo_path, channel_text, logo_pos, logo_opacity
):
    segment_files = []
    pos_map = {
        "top": "y=80",
        "center": "y=(h-text_h)/2",
        "bottom": "y=h-text_h-100",
    }
    logo_pos_map = {
        "top-right": "W-w-30:30",
        "top-left": "30:30",
        "bottom-right": "W-w-30:H-h-30",
        "bottom-left": "30:H-h-30",
    }

    for idx, (v_path, a_path, text) in enumerate(zip(clip_paths, audio_paths, narrations)):
        seg_out = f"{out_path}_seg_{idx}.mp4"
        safe_text = text.replace("'", "\\'").replace(":", "\\:")
        vf_filters = [
            f"scale={width}:{height}:force_original_aspect_ratio=increase",
            f"crop={width}:{height}",
        ]

        if enable_sub:
            box_opt = ":box=1:boxcolor=black@0.65:boxborderw=12" if sub_bg else ""
            y_opt = pos_map.get(sub_pos, "y=h-text_h-100")
            vf_filters.append(
                f"drawtext=text='{safe_text}':fontcolor={sub_color}:fontsize={sub_size}:x=(w-text_w)/2:{y_opt}{box_opt}"
            )

        if logo_path and os.path.exists(logo_path):
            vf_str = ",".join(vf_filters)
            overlay_xy = logo_pos_map.get(logo_pos, "W-w-30:30")
            cmd = [
                "ffmpeg", "-y", "-stream_loop", "-1", "-i", v_path, "-i", a_path, "-i", logo_path,
                "-filter_complex",
                f"[0:v]{vf_str}[base];[2:v]scale=120:-1,format=rgba,colorchannelmixer=aa={logo_opacity}[lg];[base][lg]overlay={overlay_xy}[v]",
                "-map", "[v]", "-map", "1:a", "-shortest",
                "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", seg_out
            ]
        else:
            if channel_text:
                safe_ch = channel_text.replace("'", "\\'")
                ch_xy = "x=w-tw-30:y=30" if "top-right" in logo_pos else "x=30:y=30"
                vf_filters.append(
                    f"drawtext=text='{safe_ch}':fontcolor=white@{logo_opacity}:fontsize=26:{ch_xy}:box=1:boxcolor=black@0.4:boxborderw=6"
                )
            vf_str = ",".join(vf_filters)
            cmd = [
                "ffmpeg", "-y", "-stream_loop", "-1", "-i", v_path, "-i", a_path,
                "-vf", vf_str, "-shortest",
                "-c:v", "libx264", "-preset", "veryfast", "-c:a", "aac", seg_out
            ]

        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        segment_files.append(seg_out)

    list_file = f"{out_path}_list.txt"
    with open(list_file, "w") as f:
        for seg in segment_files:
            f.write(f"file '{os.path.abspath(seg)}'\n")

    subprocess.run(
        ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_file, "-c", "copy", out_path],
        check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )

# 7. ဗီဒီယိုနှင့် Thumbnail အားလုံး ထုတ်ယူမည့် Endpoint
@app.post("/api/generate")
async def generate_all(
    script_json: str = Form(...),
    voice: str = Form("my-MM-ThihaNeural"),
    aspect_ratio: str = Form("both"),
    enable_sub: bool = Form(True),
    sub_color: str = Form("#FFFFFF"),
    sub_size: int = Form(28),
    sub_pos: str = Form("bottom"),
    sub_bg: bool = Form(True),
    channel_text: str = Form("3D Story AI"),
    logo_pos: str = Form("top-right"),
    logo_opacity: float = Form(0.9),
    logo_file: Optional[UploadFile] = File(None),
):
    if not FAL_KEY:
        return JSONResponse({"error": "FAL_KEY မထည့်ရသေးပါ။"}, status_code=400)

    job_id = str(uuid.uuid4())[:8]
    job_dir = os.path.join(OUTPUT_DIR, job_id)
    os.makedirs(job_dir, exist_ok=True)

    logo_path = None
    if logo_file and logo_file.filename:
        logo_path = os.path.join(job_dir, "logo.png")
        with open(logo_path, "wb") as f:
            f.write(await logo_file.read())

    data = json.loads(script_json)
    clip_paths, audio_paths, narrations = [], [], []

    for i, scene in enumerate(data["scenes"]):
        a_path = os.path.join(job_dir, f"audio_{i}.mp3")
        v_path = os.path.join(job_dir, f"clip_{i}.mp4")
        await make_tts(scene["narration"], voice, a_path)
        generate_3d_video_clip(scene["video_prompt"], v_path)
        clip_paths.append(v_path)
        audio_paths.append(a_path)
        narrations.append(scene["narration"])

    result_urls = {}

    if aspect_ratio in ["both", "9:16"]:
        v_916 = os.path.join(job_dir, "video_9x16.mp4")
        t_916 = os.path.join(job_dir, "thumb_9x16.jpg")
        compose_final_video(
            clip_paths, audio_paths, narrations, v_916, 720, 1280,
            enable_sub, sub_color, sub_size, sub_pos, sub_bg,
            logo_path, channel_text, logo_pos, logo_opacity
        )
        generate_thumbnail(data["thumbnail_prompt"], "9:16", t_916)
        result_urls["video_9x16"] = f"/outputs/{job_id}/video_9x16.mp4"
        result_urls["thumb_9x16"] = f"/outputs/{job_id}/thumb_9x16.jpg"

    if aspect_ratio in ["both", "16:9"]:
        v_169 = os.path.join(job_dir, "video_16x9.mp4")
        t_169 = os.path.join(job_dir, "thumb_16x9.jpg")
        compose_final_video(
            clip_paths, audio_paths, narrations, v_169, 1280, 720,
            enable_sub, sub_color, sub_size, sub_pos, sub_bg,
            logo_path, channel_text, logo_pos, logo_opacity
        )
        generate_thumbnail(data["thumbnail_prompt"], "16:9", t_169)
        result_urls["video_16x9"] = f"/outputs/{job_id}/video_16x9.mp4"
        result_urls["thumb_16x9"] = f"/outputs/{job_id}/thumb_16x9.jpg"

    return result_urls

@app.get("/")
async def serve_ui():
    return FileResponse("index.html")

@app.get("/manifest.json")
async def serve_manifest():
    return FileResponse("manifest.json")
