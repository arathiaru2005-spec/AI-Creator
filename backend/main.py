from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

import asyncio
import hashlib
import io
import os
import random
import subprocess
import wave
import uuid
from datetime import datetime
import time
import json

import cv2
import imageio_ffmpeg
import numpy as np
from PIL import Image, ImageOps
import requests
from dotenv import load_dotenv

load_dotenv()


# =========================================================
# FASTAPI
# =========================================================

app = FastAPI(
    title="AI Creator API"
)


# =========================================================
# CORS
# =========================================================

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


# =========================================================
# FOLDERS
# =========================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))

VIDEO_DIR = os.path.join(
    BASE_DIR,
    "generated_videos"
)

os.makedirs(
    VIDEO_DIR,
    exist_ok=True
)


# =========================================================
# SERVE GENERATED VIDEOS
# =========================================================

app.mount(
    "/videos",
    StaticFiles(directory=VIDEO_DIR),
    name="videos"
)


# =========================================================
# CREAO API
# =========================================================

CREAO_BASE_URL = "https://developer.creao.ai"
CREAO_AGENT_FILE = os.path.join(BASE_DIR, "creao_agent_id.txt")


def creao_headers():
    api_key = os.getenv("CREAO_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("CREAO_API_KEY is not configured.")
    return {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json"
    }


def creao_request(method, path, **kwargs):
    response = requests.request(
        method,
        CREAO_BASE_URL + path,
        headers=creao_headers(),
        timeout=(15, 300),
        **kwargs
    )
    if response.status_code >= 400:
        try:
            detail = response.json()
        except Exception:
            detail = response.text
        raise RuntimeError(f"Creao API returned {response.status_code}: {detail}")
    return response


def poll_creao_run(run_id, timeout_seconds=600):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        response = creao_request("GET", f"/v1/runs/{run_id}")
        run = response.json()
        if run["status"] in {"completed", "failed", "cancelled"}:
            return run
        time.sleep(3)
    raise TimeoutError("Creao video generation timed out.")


def get_creao_agent_id():
    agent_id = os.getenv("CREAO_AGENT_ID", "").strip()
    if agent_id:
        return agent_id
    if os.path.exists(CREAO_AGENT_FILE):
        with open(CREAO_AGENT_FILE, "r", encoding="utf-8") as agent_file:
            agent_id = agent_file.read().strip()
            if agent_id:
                return agent_id

    creation = creao_request(
        "POST",
        "/v1/agents",
        json={
            "input": (
                "Create a video production agent named AI Creator Video Agent. "
                "It accepts prompt, duration, language, character, scenes, music, "
                "voiceover, and subtitles inputs. Produce a downloadable cinematic "
                "video MP4 using available licensed text-to-video or image-to-video "
                "capabilities. Return the final MP4 as an artifact."
            )
        }
    )
    creation_run = creation.json()
    completed = poll_creao_run(creation_run["run_id"])
    agent_id = completed.get("agent_id") or (completed.get("result") or {}).get("agent_id")
    if not agent_id:
        raise RuntimeError("Creao did not return an agent_id.")
    with open(CREAO_AGENT_FILE, "w", encoding="utf-8") as agent_file:
        agent_file.write(agent_id)
    return agent_id


def download_creao_artifact(url):
    if not isinstance(url, str) or not url:
        return None
    response = requests.get(url, timeout=(15, 300), stream=True)
    response.raise_for_status()
    content_type = response.headers.get("Content-Type", "")
    filename = f"{uuid.uuid4().hex}.mp4"
    destination = os.path.join(VIDEO_DIR, filename)
    with open(destination, "wb") as video_file:
        for chunk in response.iter_content(chunk_size=1024 * 1024):
            if chunk:
                video_file.write(chunk)
    if os.path.getsize(destination) == 0:
        os.remove(destination)
        return None
    if "video" not in content_type and not destination.endswith(".mp4"):
        os.remove(destination)
        return None
    return f"/videos/{filename}"


def find_creao_artifact(run):
    result = run.get("result") or {}
    artifacts = result.get("artifacts") or []
    for artifact in artifacts:
        url = artifact.get("download_url") or artifact.get("url")
        mime_type = str(artifact.get("mime_type") or "")
        name = str(artifact.get("name") or "")
        if url and (mime_type.startswith("video/") or name.lower().endswith(".mp4")):
            return url
    blocks = result.get("blocks") or []
    for block in blocks:
        if block.get("type") != "artifact":
            continue
        url = block.get("download_url") or block.get("url")
        if url:
            return url
    return None


def generate_creao_video(prompt, mode, duration, language, character, scenes, music, voiceover, subtitles):
    agent_id = get_creao_agent_id()
    response = creao_request(
        "POST",
        "/v1/runs",
        json={
            "agent_id": agent_id,
            "input": {
                "prompt": prompt,
                "mode": mode,
                "duration": duration,
                "language": language,
                "character": character,
                "scenes": scenes,
                "music": music,
                "voiceover": voiceover,
                "subtitles": subtitles
            }
        }
    )
    run = poll_creao_run(response.json()["run_id"])
    if run["status"] != "completed":
        raise RuntimeError(f"Creao run failed: {json.dumps(run.get('error') or run)}")

    artifact_url = find_creao_artifact(run)
    video_url = download_creao_artifact(artifact_url)
    if not video_url:
        raise RuntimeError("Creao completed without a downloadable MP4 artifact.")
    return video_url


# =========================================================
# LOCAL VIDEO RENDERER
# =========================================================

WIDTH = 640
HEIGHT = 360
FPS = 24
MAX_IMAGE_SIZE = 10 * 1024 * 1024
ALLOWED_IMAGE_TYPES = {"image/jpeg", "image/png", "image/webp"}
DAILY_PROJECT_LIMIT = 10
PROJECT_COUNT = {}


def wrap_text(text, max_chars=54):
    words = text.split()
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip()
        if len(candidate) > max_chars:
            if current:
                lines.append(current)
            current = word
        else:
            current = candidate
    if current:
        lines.append(current)
    return lines[:3]


def plan_scenes(prompt, character, scene_direction, duration):
    candidates = []
    if scene_direction.strip():
        candidates.extend(
            line.strip()
            for line in scene_direction.replace(";", "\n").replace("\n", "\n").splitlines()
            if line.strip()
        )
    if not candidates:
        candidates.extend(
            sentence.strip()
            for sentence in prompt.replace("\n", ". ").replace("?", ".").replace("!", ".").split(".")
            if sentence.strip()
        )
    if not candidates:
        candidates = [prompt]

    scene_count = max(2, min(6, len(candidates)))
    selected = candidates[:scene_count]
    if len(selected) == 1:
        selected = [selected[0], f"{selected[0]} A wider cinematic view"]

    frames_per_scene = duration * FPS // len(selected)
    scenes = []
    for index, description in enumerate(selected):
        detail = description
        if character.strip():
            detail = f"{character.strip()} — {detail}"
        scenes.append({
            "title": f"Scene {index + 1}",
            "detail": detail,
            "frames": frames_per_scene
        })
    scenes[-1]["frames"] += duration * FPS - sum(scene["frames"] for scene in scenes)
    return scenes


def write_srt(destination, scenes):
    srt_path = os.path.splitext(destination)[0] + ".srt"
    cursor = 0
    with open(srt_path, "w", encoding="utf-8") as srt:
        for index, scene in enumerate(scenes, start=1):
            start = cursor / FPS
            cursor += scene["frames"]
            end = cursor / FPS
            srt.write(f"{index}\n{format_srt_time(start)} --> {format_srt_time(end)}\n")
            srt.write(f"{scene['detail'][:160]}\n\n")
    return srt_path


def format_srt_time(seconds):
    hours = int(seconds // 3600)
    minutes = int((seconds % 3600) // 60)
    secs = int(seconds % 60)
    millis = int((seconds - int(seconds)) * 1000)
    return f"{hours:02}:{minutes:02}:{secs:02},{millis:03}"


def create_background_music(destination, duration, seed):
    sample_rate = 44100
    sample_count = int(duration * sample_rate)
    rng = random.Random(seed)
    time = np.arange(sample_count, dtype=np.float32) / sample_rate
    progression = [55.0, 65.41, 73.42, 49.0]
    samples = np.zeros(sample_count, dtype=np.float32)
    for step in range(duration * 2):
        frequency = progression[(step + rng.randint(0, 1)) % len(progression)]
        start = int(step * sample_rate / 2)
        end = min(sample_count, int((step + 1) * sample_rate / 2))
        beat_time = time[start:end] - time[start]
        samples[start:end] += (
            np.sin(2 * np.pi * frequency * beat_time)
            + 0.35 * np.sin(2 * np.pi * frequency * 2 * beat_time)
        ) * 0.10

    samples = np.clip(samples * 32767, -32767, 32767).astype("<i2")
    with wave.open(destination, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(samples.tobytes())


def create_voiceover(destination, text, language):
    try:
        import pyttsx3

        engine = pyttsx3.init()
        voices = engine.getProperty("voices")
        if language.lower() in {"malayalam", "ml"}:
            for voice in voices:
                voice_name = f"{voice.name} {voice.id}".lower()
                if "malayalam" in voice_name or "ml_" in voice_name:
                    engine.setProperty("voice", voice.id)
                    break
        engine.setProperty("rate", 155)
        engine.save_to_file(text[:1800], destination)
        engine.runAndWait()
        return os.path.exists(destination) and os.path.getsize(destination) > 0
    except Exception as error:
        print(f"Offline voiceover unavailable: {error}")
        return False


def mux_project(video_path, destination, duration, music_path, voice_path):
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    command = [ffmpeg, "-y", "-i", video_path]
    inputs = 1
    filter_parts = []

    if music_path:
        command.extend(["-i", music_path])
        filter_parts.append(f"[{inputs}:a]volume=0.28[a_music]")
        inputs += 1
    if voice_path:
        command.extend(["-i", voice_path])
        filter_parts.append(f"[{inputs}:a]volume=1.0[a_voice]")
        inputs += 1

    if music_path and voice_path:
        filter_parts.append("[a_music][a_voice]amix=inputs=2:duration=shortest[aout]")
        map_audio = "[aout]"
    elif music_path:
        map_audio = "[a_music]"
    elif voice_path:
        map_audio = "[a_voice]"
    else:
        map_audio = None

    if map_audio:
        command.extend([
            "-filter_complex", ";".join(filter_parts),
            "-map", "0:v:0", "-map", map_audio,
            "-c:a", "aac", "-b:a", "160k",
        ])
    else:
        command.extend(["-map", "0:v:0"])

    command.extend([
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21",
        "-pix_fmt", "yuv420p", "-t", str(duration), "-movflags", "+faststart",
        destination,
    ])
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def palette_for_prompt(prompt):
    text = prompt.lower()
    if any(word in text for word in ("night", "dark", "moon", "mystery")):
        return (18, 24, 74), (88, 48, 140), (239, 211, 153)
    if any(word in text for word in ("forest", "nature", "green", "garden")):
        return (24, 58, 48), (91, 145, 83), (210, 235, 174)
    if any(word in text for word in ("ocean", "sea", "water", "blue")):
        return (12, 54, 76), (42, 125, 150), (184, 231, 234)
    if any(word in text for word in ("sunset", "orange", "desert", "gold")):
        return (92, 43, 48), (188, 112, 78), (245, 201, 134)
    if any(word in text for word in ("fire", "red", "lava", "battle")):
        return (62, 28, 38), (150, 67, 55), (245, 181, 121)
    return (31, 42, 54), (91, 78, 140), (220, 215, 188)


def draw_text_overlay(frame, title, detail):
    overlay = frame.copy()
    cv2.rectangle(overlay, (24, HEIGHT - 112), (WIDTH - 24, HEIGHT - 24), (8, 13, 18), -1)
    cv2.addWeighted(overlay, 0.78, frame, 0.22, 0, frame)

    y = HEIGHT - 92
    cv2.putText(frame, title[:54], (42, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (238, 239, 230), 1, cv2.LINE_AA)
    y += 28
    for line in wrap_text(detail, 72)[:2]:
        cv2.putText(frame, line, (42, y), cv2.FONT_HERSHEY_SIMPLEX, 0.38, (189, 198, 191), 1, cv2.LINE_AA)
        y += 22


def render_text_video(destination, prompt, duration):
    seed = int(hashlib.sha256(prompt.encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed)
    dark, mid, light = palette_for_prompt(prompt)
    total_frames = duration * FPS
    particles = [
        (rng.randint(0, WIDTH), rng.randint(0, HEIGHT - 130), rng.randint(1, 3), rng.randint(10, 36))
        for _ in range(42)
    ]

    writer = cv2.VideoWriter(destination, cv2.VideoWriter_fourcc(*"mp4v"), FPS, (WIDTH, HEIGHT))
    if not writer.isOpened():
        raise RuntimeError("The local video encoder could not start.")

    title = prompt.split(".")[0].strip() or "Generated scene"
    detail = " ".join(prompt.replace("Prompt language:", "").replace("Character description:", "Character:")
                      .replace("Scene direction:", "Scene:").split())

    for index in range(total_frames):
        phase = index / max(total_frames - 1, 1)
        frame = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
        frame[:, :] = dark

        for y in range(HEIGHT):
            blend = y / (HEIGHT - 1)
            color = np.asarray(dark, dtype=np.float32) * (1 - blend)
            color += np.asarray(mid, dtype=np.float32) * blend
            frame[y, :] = color.astype(np.uint8)

        center_x = int(WIDTH * (0.25 + 0.5 * phase))
        center_y = int(HEIGHT * (0.32 + 0.08 * np.sin(phase * np.pi)))
        cv2.circle(frame, (center_x, center_y), 54 + int(8 * np.sin(phase * np.pi * 2)), light, -1, cv2.LINE_AA)
        cv2.circle(frame, (center_x, center_y), 86, (*mid, 0)[:3], 2, cv2.LINE_AA)

        for px, py, size, drift in particles:
            particle_x = (px + int(index * drift / 18)) % WIDTH
            particle_y = (py - int(index * 0.25)) % (HEIGHT - 130)
            cv2.circle(frame, (particle_x, particle_y), size, light, -1, cv2.LINE_AA)

        for stripe in range(4):
            y = 145 + stripe * 24
            offset = int(np.sin(phase * np.pi * 2 + stripe) * 20)
            cv2.ellipse(frame, (WIDTH // 2 + offset, y), (210 - stripe * 24, 18), 0, 0, 360, dark, -1)

        draw_text_overlay(frame, title, detail)
        writer.write(frame)

    writer.release()


def fit_cover(image, width, height):
    image = ImageOps.exif_transpose(image).convert("RGB")
    source_ratio = image.width / image.height
    target_ratio = width / height
    if source_ratio > target_ratio:
        crop_width = int(image.height * target_ratio)
        left = (image.width - crop_width) // 2
        image = image.crop((left, 0, left + crop_width, image.height))
    else:
        crop_height = int(image.width / target_ratio)
        top = (image.height - crop_height) // 2
        image = image.crop((0, top, image.width, top + crop_height))
    return image.resize((width, height), Image.Resampling.LANCZOS)


def render_image_video(destination, prompt, duration, image_bytes):
    try:
        source = Image.open(io.BytesIO(image_bytes))
    except Exception as error:
        raise RuntimeError("The starting image could not be decoded.") from error

    cover = fit_cover(source, WIDTH, HEIGHT)
    writer = cv2.VideoWriter(destination, cv2.VideoWriter_fourcc(*"mp4v"), FPS, (WIDTH, HEIGHT))
    if not writer.isOpened():
        raise RuntimeError("The local video encoder could not start.")

    total_frames = duration * FPS
    title = prompt.split("\n")[0][:54]
    for index in range(total_frames):
        phase = index / max(total_frames - 1, 1)
        zoom = 1.10 + 0.10 * phase
        enlarged_width = int(WIDTH * zoom)
        enlarged_height = int(HEIGHT * zoom)
        enlarged = cover.resize((enlarged_width, enlarged_height), Image.Resampling.LANCZOS)
        pan_x = int((enlarged_width - WIDTH) * phase)
        pan_y = int((enlarged_height - HEIGHT) * (0.5 + 0.5 * np.sin(phase * np.pi)))
        cropped = enlarged.crop((pan_x, pan_y, pan_x + WIDTH, pan_y + HEIGHT))
        frame = cv2.cvtColor(np.asarray(cropped), cv2.COLOR_RGB2BGR)
        draw_text_overlay(frame, "Image to video", title)
        writer.write(frame)

    writer.release()


def render_scene_frame(scene, frame_in_scene, scene_frames, prompt_seed, cover=None):
    seed = int(hashlib.sha256(f"{prompt_seed}:{scene['detail']}".encode("utf-8")).hexdigest()[:8], 16)
    rng = random.Random(seed)
    dark, mid, light = palette_for_prompt(scene["detail"])
    phase = frame_in_scene / max(scene_frames - 1, 1)

    if cover is not None:
        zoom = 1.08 + 0.10 * phase
        enlarged_width = int(WIDTH * zoom)
        enlarged_height = int(HEIGHT * zoom)
        enlarged = cover.resize((enlarged_width, enlarged_height), Image.Resampling.LANCZOS)
        pan_x = int((enlarged_width - WIDTH) * phase)
        pan_y = int((enlarged_height - HEIGHT) * (0.5 + 0.5 * np.sin(phase * np.pi)))
        pan_x = max(0, min(pan_x, enlarged_width - WIDTH))
        pan_y = max(0, min(pan_y, enlarged_height - HEIGHT))
        cropped = enlarged.crop((pan_x, pan_y, pan_x + WIDTH, pan_y + HEIGHT))
        frame = cv2.cvtColor(np.asarray(cropped), cv2.COLOR_RGB2BGR)
    else:
        frame = np.zeros((HEIGHT, WIDTH, 3), dtype=np.uint8)
        for y in range(HEIGHT):
            blend = y / (HEIGHT - 1)
            color = np.asarray(dark, dtype=np.float32) * (1 - blend)
            color += np.asarray(mid, dtype=np.float32) * blend
            frame[y, :] = color.astype(np.uint8)

        center_x = int(WIDTH * (0.20 + 0.60 * phase))
        center_y = int(HEIGHT * (0.34 + 0.08 * np.sin(phase * np.pi)))
        cv2.circle(frame, (center_x, center_y), 48 + int(12 * np.sin(phase * np.pi * 2)), light, -1, cv2.LINE_AA)

        particles = [
            ((rng.randint(0, WIDTH) + int(frame_in_scene * drift / 18)) % WIDTH,
             (rng.randint(0, HEIGHT - 130) - int(frame_in_scene * 0.25)) % (HEIGHT - 130),
             rng.randint(1, 3))
            for drift in (10, 16, 22)
        ]
        for _ in range(14):
            px = (rng.randint(0, WIDTH) + int(frame_in_scene * rng.randint(8, 24) / 18)) % WIDTH
            py = (rng.randint(0, HEIGHT - 130) - int(frame_in_scene * 0.25)) % (HEIGHT - 130)
            cv2.circle(frame, (px, py), rng.randint(1, 3), light, -1, cv2.LINE_AA)

    draw_text_overlay(frame, scene["title"], scene["detail"])
    return frame


def generate_video(prompt, mode, duration, image_bytes=None, character="", scene_direction="", language="English",
                   music=True, voiceover=False, subtitles=True):
    project_id = uuid.uuid4().hex
    filename = f"{project_id}.mp4"
    destination = os.path.join(VIDEO_DIR, filename)
    silent_path = os.path.join(VIDEO_DIR, f"{project_id}.silent.mp4")
    scenes = plan_scenes(prompt, character, scene_direction, duration)
    seed = prompt

    cover = None
    if mode == "image-to-video" and image_bytes:
        try:
            cover = fit_cover(Image.open(io.BytesIO(image_bytes)), WIDTH, HEIGHT)
        except Exception as error:
            raise RuntimeError("The starting image could not be decoded.") from error

    writer = cv2.VideoWriter(silent_path, cv2.VideoWriter_fourcc(*"mp4v"), FPS, (WIDTH, HEIGHT))
    if not writer.isOpened():
        raise RuntimeError("The local video encoder could not start.")

    previous_scene_frame = None
    transition_frames = 12
    for scene_index, scene in enumerate(scenes):
        scene_frames = []
        for frame_index in range(scene["frames"]):
            frame = render_scene_frame(scene, frame_index, scene["frames"], seed, cover)
            scene_frames.append(frame)

        for frame_index, frame in enumerate(scene_frames):
            if scene_index > 0 and frame_index < transition_frames:
                blend = frame_index / transition_frames
                frame = cv2.addWeighted(previous_scene_frame, 1 - blend, frame, blend, 0)
            writer.write(frame)
        previous_scene_frame = scene_frames[-1]

    writer.release()

    srt_path = None
    if subtitles:
        srt_path = write_srt(destination, scenes)

    music_path = os.path.join(VIDEO_DIR, f"{project_id}.wav")
    voice_path = os.path.join(VIDEO_DIR, f"{project_id}.voice.wav")
    if music:
        create_background_music(music_path, duration, int(hashlib.sha256(seed.encode()).hexdigest()[:8], 16))
    if voiceover:
        voice_text = " ".join(scene["detail"] for scene in scenes)
        create_voiceover(voice_path, voice_text, language)
    if not os.path.exists(voice_path):
        voice_path = None

    try:
        mux_project(
            silent_path,
            destination,
            duration,
            music_path if music else None,
            voice_path
        )
    finally:
        for temporary_path in (silent_path, music_path, voice_path):
            if temporary_path and os.path.exists(temporary_path):
                os.remove(temporary_path)

    if not os.path.exists(destination) or os.path.getsize(destination) == 0:
        raise RuntimeError("The local renderer produced no video.")
    return f"/videos/{filename}", srt_path


# =========================================================
# HOME
# =========================================================

@app.get("/")
def home():

    return {
        "status": "running",
        "message": "AI Creator backend is running",
        "renderer": "local",
        "creao_configured": bool(os.getenv("CREAO_API_KEY")),
        "external_ai": False,
        "providers": ["local", "creao"],
        "supported_modes": ["text-to-video", "image-to-video"],
        "max_clip_seconds": 60,
        "daily_project_limit": DAILY_PROJECT_LIMIT
    }


# =========================================================
# CREATE VIDEO
# =========================================================

@app.post("/create-video")
async def create_video(
    prompt: str = Form(...),
    mode: str = Form("text-to-video"),
    provider: str = Form("local"),
    duration: int = Form(5),
    language: str = Form("English"),
    character: str = Form(""),
    scenes: str = Form(""),
    image: UploadFile | None = File(None),
    music: bool = Form(True),
    voiceover: bool = Form(False),
    subtitles: bool = Form(True)
):
    prompt = prompt.strip()
    if not prompt:
        raise HTTPException(status_code=400, detail="A video prompt is required.")
    if len(prompt) > 4000 or len(character) > 1000 or len(scenes) > 4000:
        raise HTTPException(status_code=400, detail="Prompt details exceed the allowed length.")
    if mode not in {"text-to-video", "image-to-video"}:
        raise HTTPException(status_code=400, detail="Choose text-to-video or image-to-video.")
    if provider not in {"local", "creao"}:
        raise HTTPException(status_code=400, detail="Choose local or creao.")
    if provider == "creao" and mode == "image-to-video":
        raise HTTPException(status_code=400, detail="Creao image-to-video setup requires a workspace upload and is not enabled yet.")
    if provider == "creao" and not os.getenv("CREAO_API_KEY", "").strip():
        raise HTTPException(
            status_code=503,
            detail="Creao is not configured. Add CREAO_API_KEY to backend/.env."
        )
    if duration not in {5, 10, 15, 30, 60}:
        raise HTTPException(status_code=400, detail="Choose 5, 10, 15, 30, or 60 seconds.")
    if mode == "image-to-video" and image is None:
        raise HTTPException(status_code=400, detail="Choose a starting image for image-to-video.")
    if mode == "text-to-video" and image is not None:
        raise HTTPException(status_code=400, detail="An image can only be used in image-to-video mode.")

    today = datetime.now().strftime("%Y-%m-%d")
    count = PROJECT_COUNT.get(today, 0)
    if count >= DAILY_PROJECT_LIMIT:
        raise HTTPException(status_code=429, detail="The 10-project daily limit was reached.")

    image_bytes = None
    if image is not None:
        if image.content_type not in ALLOWED_IMAGE_TYPES:
            raise HTTPException(status_code=400, detail="Use a JPG, PNG, or WebP image.")
        image_bytes = await image.read(MAX_IMAGE_SIZE + 1)
        if len(image_bytes) > MAX_IMAGE_SIZE:
            raise HTTPException(status_code=413, detail="Images must be 10 MB or smaller.")

    prompt_parts = [f"Prompt language: {language}", prompt]
    if character.strip():
        prompt_parts.append(f"Character description: {character.strip()}")
    if scenes.strip():
        prompt_parts.append(f"Scene direction: {scenes.strip()}")
    full_prompt = "\n\n".join(prompt_parts)

    try:
        if provider == "creao":
            video_url = await asyncio.to_thread(
                generate_creao_video,
                full_prompt,
                mode,
                duration,
                language,
                character,
                scenes,
                music,
                voiceover,
                subtitles
            )
        else:
            video_url = await asyncio.to_thread(
                generate_video,
                full_prompt,
                mode,
                duration,
                image_bytes,
                character,
                scenes,
                language,
                music,
                voiceover,
                subtitles
            )
    except Exception as error:
        print(f"Local video renderer error: {error}")
        raise HTTPException(
            status_code=502,
            detail="The local renderer could not complete this request."
        ) from error

    PROJECT_COUNT[today] = count + 1
    srt_url = None
    if isinstance(video_url, tuple):
        video_url, srt_path = video_url
        if srt_path:
            srt_url = "/videos/" + os.path.basename(srt_path)

    return {
        "status": "success",
        "prompt": prompt,
        "video_url": video_url,
        "subtitle_url": srt_url,
        "duration": duration,
        "mode": mode,
        "provider": provider
    }