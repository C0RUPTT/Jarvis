"""Pictures and video, both ways, for the HUD:

- You show Jarvis something: the web app uploads a photo or video (POST /api/attach). It waits as the
  "pending attachment" and goes with your next question from the web app; Jarvis looks at it with
  the look_at_attachment tool. Claude can't watch video, so a video becomes a few still frames plus
  a transcript of its sound, prepared in the background as soon as it arrives.
- Jarvis shows you something: the show_on_screen tool puts an image, a video (YouTube or a direct
  link) or a file from this server on the HUD's holographic screen (GET /api/hud carries it).

Single user, so the state is simply kept here. Files live in <data_dir>/media and are deleted after
two days."""

from __future__ import annotations

import json
import re
import secrets
import shutil
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

MAX_UPLOAD_MB = 200
KEEP_HOURS = 48
PENDING_MINUTES = 15          # an attachment goes with a question asked within this time
VIDEO_FRAMES = 6
VIDEO_AUDIO_SECONDS = 180

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp"}
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".webm", ".3gp"}

_lock = threading.Lock()
_items: dict[str, dict] = {}       # id -> attachment or shareable file
_pending: str | None = None        # id of the attachment waiting for the next question
_shown: dict | None = None         # what's on the HUD screen: {seq, kind, src, caption, time, link}
_seq = 0
hud_seen = 0.0                     # last time the HUD asked for data (is anyone looking?)


def media_dir(data_dir: Path) -> Path:
    d = Path(data_dir) / "media"
    d.mkdir(parents=True, exist_ok=True)
    return d


def kind_of(name: str, content_type: str = "") -> str:
    ext = Path(name).suffix.lower()
    if content_type.startswith("video/") or ext in VIDEO_EXT:
        return "video"
    if content_type.startswith("image/") or ext in IMAGE_EXT:
        return "image"
    return ""


def _cleanup(data_dir: Path) -> None:
    cutoff = time.time() - KEEP_HOURS * 3600
    for f in media_dir(data_dir).iterdir():
        try:
            if f.stat().st_mtime < cutoff:
                shutil.rmtree(f) if f.is_dir() else f.unlink()
        except OSError:
            pass
    with _lock:
        for k in [k for k, v in _items.items() if v["created"] < cutoff]:
            _items.pop(k)


# -------------------------------------------------------------------- you show Jarvis

def save_upload(data_dir: Path, fileobj, filename: str, content_type: str = "", transcribe=None) -> dict:
    """Store an upload from the web app and make it the pending attachment. Videos are prepared
    (frames + sound transcript) in the background. Raises ValueError for unsupported or huge files."""
    global _pending
    kind = kind_of(filename or "", content_type or "")
    if not kind:
        raise ValueError("Only photos and videos can be shown to Jarvis.")
    _cleanup(data_dir)
    item_id = secrets.token_urlsafe(9)
    ext = Path(filename or "").suffix.lower() or (".jpg" if kind == "image" else ".mp4")
    folder = media_dir(data_dir) / item_id
    folder.mkdir()
    path = folder / f"original{ext}"
    size, limit = 0, MAX_UPLOAD_MB * 1024 * 1024
    with open(path, "wb") as out:
        while chunk := fileobj.read(1024 * 1024):
            size += len(chunk)
            if size > limit:
                out.close()
                shutil.rmtree(folder, ignore_errors=True)
                raise ValueError(f"That's over {MAX_UPLOAD_MB} MB. Try a shorter clip.")
            out.write(chunk)
    item = {"id": item_id, "kind": kind, "path": str(path), "name": Path(filename or path.name).name[:80],
            "created": time.time(), "size": size, "ready": kind == "image", "frames": [], "transcript": "",
            "duration": 0.0, "error": "", "used": False}
    with _lock:
        _items[item_id] = item
        _pending = item_id
    if kind == "video":
        threading.Thread(target=_prepare_video, args=(item, transcribe), daemon=True, name="jarvis-video").start()
    return item


def _prepare_video(item: dict, transcribe=None) -> None:
    """A few evenly spaced frames (JPEG, at most 1024 px) and a transcript of the first minutes of sound."""
    folder = Path(item["path"]).parent
    try:
        import av

        with av.open(item["path"]) as container:
            stream = container.streams.video[0]
            if stream.duration and stream.time_base:
                duration = float(stream.duration * stream.time_base)
            else:
                duration = (container.duration or 0) / 1_000_000
            item["duration"] = round(duration, 1)
            times = [duration * (i + 0.5) / VIDEO_FRAMES for i in range(VIDEO_FRAMES)] if duration else [0]
            for i, t in enumerate(times):
                try:
                    if t and stream.time_base:
                        container.seek(int(t / stream.time_base), stream=stream)
                    frame = next(container.decode(stream))
                except (StopIteration, av.error.FFmpegError):
                    continue
                img = frame.to_image()
                rotation = getattr(frame, "rotation", 0) or 0   # phone videos filmed upright
                if rotation:
                    img = img.rotate(rotation, expand=True)
                img.thumbnail((1024, 1024))
                out = folder / f"frame{i + 1}.jpg"
                img.convert("RGB").save(out, "JPEG", quality=80)
                item["frames"].append({"path": str(out), "at": round(t, 1)})
        if transcribe:
            wav = _audio_to_wav(item["path"], folder / "audio.wav")
            if wav:
                try:
                    item["transcript"] = (transcribe(str(wav)) or "").strip()
                finally:
                    wav.unlink(missing_ok=True)
    except Exception as e:  # noqa: BLE001 - a broken or odd file: say so instead of failing the question
        item["error"] = f"couldn't read the video ({e})"
        print(f"[media] video preparation failed: {e}")
    finally:
        item["ready"] = True


def _audio_to_wav(src: str, dest: Path) -> Path | None:
    """The video's sound as 16 kHz mono WAV (what speech recognition wants), first few minutes only."""
    import wave

    import av

    with av.open(src) as container:
        if not container.streams.audio:
            return None
        stream = container.streams.audio[0]
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)
        data, limit = bytearray(), 16000 * 2 * VIDEO_AUDIO_SECONDS
        for frame in container.decode(stream):
            for f in resampler.resample(frame):
                data += f.to_ndarray().tobytes()
            if len(data) >= limit:
                break
    if len(data) < 16000:   # under half a second: nothing worth transcribing
        return None
    with wave.open(str(dest), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(16000)
        w.writeframes(bytes(data[:limit]))
    return dest


def pending() -> dict | None:
    """The attachment waiting for a question, if it's still fresh."""
    with _lock:
        item = _items.get(_pending or "")
    if item and time.time() - item["created"] < PENDING_MINUTES * 60:
        return item
    return None


def clear_pending() -> None:
    global _pending
    with _lock:
        _pending = None


def take_pending() -> dict | None:
    """The fresh pending attachment, now going with a question (so it isn't attached twice)."""
    global _pending
    item = pending()
    with _lock:
        _pending = None
    if item:
        item["used"] = True
    return item


def latest_attachment() -> dict | None:
    with _lock:
        items = [i for i in _items.values() if i["kind"] in ("image", "video") and not i.get("shared")]
    return max(items, key=lambda i: i["created"]) if items else None


def note_for(item: dict) -> str:
    """Added to the question so Jarvis knows to look."""
    what = "a photo" if item["kind"] == "image" else "a video"
    return (f"\n\n[The user is showing you {what} they just attached in the app. Call look_at_attachment "
            f"to see it before answering, and answer about what's in it.]")


def look(item: dict, wait: float = 90) -> list[dict]:
    """API-style content blocks (images + text) for the look_at_attachment tool."""
    import base64
    import io

    from PIL import Image

    def block(img) -> dict:
        img.thumbnail((1568, 1568))
        buf = io.BytesIO()
        img.convert("RGB").save(buf, "JPEG", quality=82)
        return {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg",
                                            "data": base64.standard_b64encode(buf.getvalue()).decode()}}

    if item["kind"] == "image":
        try:
            from PIL import ImageOps

            img = ImageOps.exif_transpose(Image.open(item["path"]))
        except Exception as e:  # noqa: BLE001 - e.g. HEIC without a decoder
            return [{"type": "text", "text": f"The photo couldn't be opened ({e}). Ask the user to send it again."}]
        return [block(img), {"type": "text", "text": f"The photo the user attached ({item['name']})."}]

    deadline = time.time() + wait
    while not item["ready"] and time.time() < deadline:
        time.sleep(0.5)
    if not item["ready"]:
        return [{"type": "text", "text": "The video is still being processed. Tell the user to ask again in a moment."}]
    out = [block(Image.open(f["path"])) for f in item["frames"]]
    times = ", ".join(f"{f['at']}s" for f in item["frames"])
    text = (f"The video the user attached ({item['duration']} s long). You can't watch video, so these are "
            f"{len(item['frames'])} still frames taken at {times or 'its start'}.")
    if item["transcript"]:
        text += f" Transcript of its sound: \"{item['transcript'][:3000]}\""
    elif not item["error"]:
        text += " It has no speech (or no sound)."
    if item["error"]:
        text += f" Note: {item['error']}."
    return out + [{"type": "text", "text": text}]


# -------------------------------------------------------------------- Jarvis shows you

YOUTUBE = re.compile(r"(?:youtube\.com/(?:watch\?(?:.*&)?v=|shorts/|embed/|live/)|youtu\.be/)([A-Za-z0-9_-]{11})")


def youtube_id(url: str) -> str:
    m = YOUTUBE.search(url or "")
    return m.group(1) if m else ""


def kind_of_url(url: str) -> str:
    if youtube_id(url):
        return "youtube"
    path = urllib.parse.urlparse(url).path.lower()
    if any(path.endswith(e) for e in VIDEO_EXT):
        return "video"
    if any(path.endswith(e) for e in IMAGE_EXT | {".svg", ".avif"}):
        return "image"
    return ""


def share_file(path: str) -> dict:
    """Make a picture or video on this server viewable in the HUD. Returns the item (with its id)."""
    p = Path(path).expanduser().resolve()
    if not p.is_file():
        raise ValueError(f"No such file: {path}")
    kind = kind_of(p.name)
    if not kind:
        raise ValueError("Only pictures and videos can be shown.")
    if p.stat().st_size > MAX_UPLOAD_MB * 1024 * 1024:
        raise ValueError("That file is too big to show.")
    item_id = secrets.token_urlsafe(9)
    item = {"id": item_id, "kind": kind, "path": str(p), "name": p.name, "created": time.time(), "shared": True}
    with _lock:
        _items[item_id] = item
    return item


def file_for(item_id: str) -> dict | None:
    with _lock:
        return _items.get(item_id)


def show(kind: str, src: str, caption: str = "", link: str = "") -> dict:
    """Put something on the HUD's screen."""
    global _shown, _seq
    with _lock:
        _seq += 1
        _shown = {"seq": _seq, "kind": kind, "src": src, "caption": caption[:200], "time": time.time(),
                  "link": link or (src if src.startswith("http") else "")}
        return dict(_shown)


def shown() -> dict | None:
    with _lock:
        return dict(_shown) if _shown else None


def find_image(query: str) -> tuple[str, str]:
    """A good picture of something by name, free and without a key: the lead image of its Wikipedia
    article, else the best match on Wikimedia Commons. Returns (image_url, page_url) or ("", "")."""
    headers = {"User-Agent": "jarvis-assistant/1.0 (personal voice assistant)"}

    def get(url: str) -> dict:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=10) as r:
            return json.load(r)

    q = urllib.parse.quote(query)
    try:
        found = get(f"https://en.wikipedia.org/w/api.php?action=query&list=search&srsearch={q}&srlimit=1&format=json")
        hits = found.get("query", {}).get("search", [])
        if hits:
            title = urllib.parse.quote(hits[0]["title"].replace(" ", "_"))
            summary = get(f"https://en.wikipedia.org/api/rest_v1/page/summary/{title}")
            img = (summary.get("originalimage") or summary.get("thumbnail") or {}).get("source", "")
            if img and not img.lower().endswith(".svg"):
                if (summary.get("originalimage") or {}).get("width", 0) > 1600 and summary.get("thumbnail"):
                    img = re.sub(r"/\d+px-", "/1280px-", summary["thumbnail"]["source"])
                return img, (summary.get("content_urls", {}).get("desktop", {}).get("page", ""))
    except Exception as e:  # noqa: BLE001 - fall through to Commons
        print(f"[media] wikipedia image lookup failed: {e}")
    try:
        found = get("https://commons.wikimedia.org/w/api.php?action=query&generator=search&gsrnamespace=6"
                    f"&gsrsearch={q}&gsrlimit=5&prop=imageinfo&iiprop=url|mime&iiurlwidth=1280&format=json")
        pages = sorted((found.get("query", {}).get("pages", {}) or {}).values(), key=lambda p: p.get("index", 99))
        for page in pages:
            info = (page.get("imageinfo") or [{}])[0]
            if info.get("mime", "").startswith("image/") and "svg" not in info.get("mime", ""):
                return info.get("thumburl") or info.get("url", ""), info.get("descriptionurl", "")
    except Exception as e:  # noqa: BLE001
        print(f"[media] commons image lookup failed: {e}")
    return "", ""
