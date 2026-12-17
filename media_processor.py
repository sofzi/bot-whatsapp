import os
import glob
import json
import socket
import ipaddress
import subprocess
import urllib.parse
import urllib.request
import imageio_ffmpeg
from PIL import Image
import yt_dlp

FFMPEG_BIN = imageio_ffmpeg.get_ffmpeg_exe()

def get_media_duration(input_path: str, default: float = 5.0) -> float:
    try:
        import re
        probe = subprocess.run([FFMPEG_BIN, "-i", input_path], capture_output=True, text=True, errors="ignore", timeout=20)
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", probe.stderr or "")
        if m:
            return float(m.group(1)) * 3600 + float(m.group(2)) * 60 + float(m.group(3))
    except Exception:
        pass
    return default

def convert_video_to_sticker(input_path: str, output_webp_path: str, max_duration: int = 10, crop: bool = True) -> bool:
    dur = min(float(max_duration), get_media_duration(input_path, default=float(max_duration)))

    todos_degraus = [
        (15, 75, 512),
        (12, 62, 512),
        (10, 52, 512),
        (10, 42, 448),
        (8, 35, 384),
        (8, 25, 320),
    ]
    if dur <= 5.0:
        degraus = todos_degraus
    elif dur <= 8.0:
        degraus = todos_degraus[1:]
    else:
        degraus = todos_degraus[2:]

    try:
        for fps, q, detail in degraus:
            if crop:
                vf = (
                    f"fps={fps},scale={detail}:{detail}:force_original_aspect_ratio=increase:flags=lanczos,"
                    f"crop={detail}:{detail},scale=512:512:flags=lanczos,setsar=1"
                )
            else:
                vf = (
                    f"fps={fps},scale={detail}:{detail}:force_original_aspect_ratio=decrease:flags=lanczos,"
                    f"format=rgba,pad={detail}:{detail}:(ow-iw)/2:(oh-ih)/2:color=black@0.0,scale=512:512:flags=lanczos,setsar=1,format=yuva420p"
                )
            cmd = [
                FFMPEG_BIN,
                "-y",
                "-t", str(max_duration),
                "-i", input_path,
                "-vf", vf,
                "-c:v", "libwebp_anim",
                "-loop", "0",
                "-preset", "picture",
                "-q:v", str(q),
                "-compression_level", "4",
                "-an",
                output_webp_path
            ]
            result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
            if result.returncode == 0 and os.path.exists(output_webp_path):
                if os.path.getsize(output_webp_path) <= 495_000:
                    return True
        return os.path.exists(output_webp_path) and os.path.getsize(output_webp_path) > 0
    except Exception as e:
        print(f"Erro ao converter video em sticker: {e}")
        return False

def convert_image_to_sticker(input_path: str, output_webp_path: str, crop: bool = True) -> bool:
    try:
        if not crop:
            with Image.open(input_path) as img:
                img_rgba = img.convert("RGBA")
                img_rgba.thumbnail((512, 512), Image.Resampling.LANCZOS)
                canvas = Image.new("RGBA", (512, 512), (0, 0, 0, 0))
                offset = ((512 - img_rgba.width) // 2, (512 - img_rgba.height) // 2)
                canvas.paste(img_rgba, offset, img_rgba)
                canvas.save(output_webp_path, "WEBP", quality=90)
            return os.path.exists(output_webp_path)

        cmd = [
            FFMPEG_BIN,
            "-y",
            "-i", input_path,
            "-vf", "scale=512:512:force_original_aspect_ratio=increase:flags=lanczos,crop=512:512,setsar=1",
            "-vframes", "1",
            "-q:v", "92",
            output_webp_path
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        return result.returncode == 0 and os.path.exists(output_webp_path)
    except Exception as e:
        print(f"Erro ao converter imagem em sticker: {e}")
        return False

def convert_sticker_to_media(input_webp_path: str, output_png_path: str, output_mp4_path: str) -> tuple[bool, str]:
    try:
        img = Image.open(input_webp_path)
        is_animated = getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1

        if not is_animated:
            img.convert("RGBA").save(output_png_path, "PNG")
            img.close()
            return os.path.exists(output_png_path), "image"

        frames_dir = input_webp_path + "_frames"
        os.makedirs(frames_dir, exist_ok=True)
        try:
            for i in range(img.n_frames):
                img.seek(i)
                frame_rgba = img.convert("RGBA")
                bg = Image.new("RGB", frame_rgba.size, (0, 0, 0))
                bg.paste(frame_rgba, mask=frame_rgba.split()[3])
                bg.save(os.path.join(frames_dir, f"frame_{i:04d}.png"), "PNG")
            img.close()

            cmd = [
                FFMPEG_BIN,
                "-y",
                "-framerate", "15",
                "-i", os.path.join(frames_dir, "frame_%04d.png"),
                "-c:v", "libx264",
                "-pix_fmt", "yuv420p",
                "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                output_mp4_path
            ]
            subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        finally:
            for f in os.listdir(frames_dir):
                try:
                    os.remove(os.path.join(frames_dir, f))
                except Exception:
                    pass
            try:
                os.rmdir(frames_dir)
            except Exception:
                pass

        return os.path.exists(output_mp4_path), "video"
    except Exception as e:
        print(f"Erro ao converter sticker para midia: {e}")
        return False, ""

def extract_audio(input_path: str, output_audio_path: str, max_duration: int = 10) -> tuple[bool, int]:
    try:
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-t", str(max_duration),
            "-i", input_path,
            "-vn",
            "-ar", "48000",
            "-ac", "1",
            "-c:a", "libopus",
            "-b:a", "64k",
            output_audio_path
        ]
        result = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        if result.returncode != 0 or not os.path.exists(output_audio_path) or os.path.getsize(output_audio_path) == 0:
            return False, 0

        dur = max_duration
        probe = subprocess.run([FFMPEG_BIN, "-i", output_audio_path], capture_output=True, text=True, errors="ignore", timeout=20)
        import re
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", probe.stderr or "")
        if m:
            dur_float = float(m.group(1)) * 3600 + float(m.group(2)) * 60 + float(m.group(3))
            dur = max(1, min(max_duration, int(round(dur_float))))
        return True, dur
    except Exception as e:
        print(f"Erro ao extrair audio: {e}")
        return False, 0

def _host_seguro(host: str) -> bool:
    h = (host or "").strip().lower()
    if not h or h in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or h.endswith(".local"):
        return False
    try:
        ip_obj = ipaddress.ip_address(h)
        return not (ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast)
    except ValueError:
        try:
            for res in socket.getaddrinfo(h, None):
                ip_obj = ipaddress.ip_address(res[4][0].split("%")[0])
                if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                    return False
        except Exception:
            pass
    return True

def _validar_url_sem_redirect_interno(url: str) -> bool:
    class _NoRedir(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    opener = urllib.request.build_opener(_NoRedir)
    cur = url
    for _ in range(5):
        parsed = urllib.parse.urlparse(cur)
        if parsed.scheme not in ("http", "https") or not _host_seguro(parsed.hostname or ""):
            return False
        req = urllib.request.Request(cur, method="HEAD", headers={"User-Agent": "Mozilla/5.0"})
        try:
            with opener.open(req, timeout=1.5):
                return True
        except urllib.error.HTTPError as e:
            if e.code in (301, 302, 303, 307, 308):
                loc = e.headers.get("Location")
                if not loc:
                    return True
                cur = urllib.parse.urljoin(cur, loc)
                continue
            return True
        except Exception:
            return True
    return True

def _ytdlp_baixar_com_limite(alvo: str, ydl_opts: dict, max_filesize_mb: int, max_duration_sec: int) -> str:
    limite_bytes = max_filesize_mb * 1024 * 1024
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(alvo, download=False)
            if not info:
                return "erro"
            entry = info["entries"][0] if "entries" in info and info.get("entries") else info
            if not entry:
                return "erro"

            dur = entry.get("duration") or 0
            if dur and dur > max_duration_sec:
                return "insuportado"

            if entry.get("requested_formats"):
                exatos = [f.get("filesize") or 0 for f in entry["requested_formats"]]
                total_bytes = sum(exatos) if all(exatos) else 0
            else:
                total_bytes = entry.get("filesize") or 0

            if total_bytes and total_bytes > limite_bytes:
                return "insuportado"

            ydl.process_ie_result(info, download=True)
            return "ok"
    except Exception as e:
        msg = str(e).lower()
        if "larger than max-filesize" in msg or "does not pass filter" in msg:
            return "insuportado"
        if any(k in msg for k in ("empty media response", "login required", "cookies", "private", "sign in", "age-restricted")):
            print(f"Erro no yt_dlp (login/privado): {e}")
            return "login"
        if "no video formats found" in msg:
            print(f"Erro no yt_dlp (sem video): {e}")
            return "sem_video"
        print(f"Erro no yt_dlp: {e}")
        return "erro"

def _garantir_mp4_compativel_whatsapp(mp4_path: str):
    try:
        probe = subprocess.run([FFMPEG_BIN, "-i", mp4_path], capture_output=True, text=True, errors="ignore", timeout=20)
        info = probe.stderr or ""
        tem_mp4 = "mov,mp4,m4a" in info
        tem_h264 = "Video: h264" in info and ("yuv420p" in info or "yuvj420p" in info)
        tem_aac = ("Audio: aac" in info) or ("Audio:" not in info)
        if tem_mp4 and tem_h264 and tem_aac:
            return

        tmp_conv = mp4_path + ".conv.mp4"
        if tem_h264:
            cmd = [
                FFMPEG_BIN, "-y", "-i", mp4_path,
                "-c:v", "copy",
                "-c:a", "copy" if tem_aac else "aac",
            ]
            if not tem_aac:
                cmd.extend(["-b:a", "128k"])
            cmd.extend(["-movflags", "+faststart", tmp_conv])
        else:
            cmd = [
                FFMPEG_BIN, "-y", "-i", mp4_path,
                "-vf", "scale='min(720,trunc(iw/2)*2)':-2",
                "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
                "-pix_fmt", "yuv420p", "-threads", "0",
                "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", tmp_conv,
            ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=120)
        if res.returncode == 0 and os.path.exists(tmp_conv) and os.path.getsize(tmp_conv) > 0:
            os.replace(tmp_conv, mp4_path)
        elif os.path.exists(tmp_conv):
            os.remove(tmp_conv)
    except Exception as e:
        print(f"Erro ao converter MP4 para padrao WhatsApp: {e}")

def download_social_video(url: str, output_mp4_path: str, max_filesize_mb: int = 100, max_duration_sec: int = 600) -> tuple[bool, str]:
    try:
        if not _validar_url_sem_redirect_interno(url):
            return False, "erro"
        base_sem_ext = os.path.splitext(output_mp4_path)[0]
        for antigo in glob.glob(base_sem_ext + ".*"):
            try:
                os.remove(antigo)
            except Exception:
                pass

        ydl_opts = {
            "format": (
                "bestvideo[height<=720][vcodec~='^(avc1|h264)'][ext=mp4]+bestaudio[acodec^=mp4a][ext=m4a]/"
                "best[height<=720][vcodec~='^(avc1|h264)'][ext=mp4]/"
                "bestvideo[height<=1080][vcodec~='^(avc1|h264)']+bestaudio[acodec^=mp4a]/"
                "best[vcodec~='^(avc1|h264)']/"
                "bestvideo[height<=720][ext=mp4]+bestaudio[ext=m4a]/"
                "bestvideo[height<=720]+bestaudio/bv*+ba/b/best"
            ),
            "outtmpl": base_sem_ext + ".%(ext)s",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "nocheckcertificate": True,
            "source_address": "0.0.0.0",
            "retries": 3,
            "fragment_retries": 3,
            "concurrent_fragment_downloads": 4,
            "socket_timeout": 30,
            "http_headers": {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"},
            "max_filesize": max_filesize_mb * 1024 * 1024,
            "match_filter": yt_dlp.utils.match_filter_func(f"duration <=? {max_duration_sec}"),
            "ffmpeg_location": FFMPEG_BIN,
            "merge_output_format": "mp4",
        }
        status = _ytdlp_baixar_com_limite(url, ydl_opts, max_filesize_mb, max_duration_sec)
        if status == "ok":
            if not (os.path.exists(output_mp4_path) and os.path.getsize(output_mp4_path) > 0):
                exts_video = (".mp4", ".mkv", ".webm", ".mov", ".m4v")
                candidatos = [
                    p for p in glob.glob(base_sem_ext + ".*")
                    if os.path.getsize(p) > 0 and not p.endswith(".part") and p.lower().endswith(exts_video)
                ]
                if candidatos:
                    maior = max(candidatos, key=os.path.getsize)
                    os.replace(maior, output_mp4_path)
            if os.path.exists(output_mp4_path) and os.path.getsize(output_mp4_path) > 0:
                _garantir_mp4_compativel_whatsapp(output_mp4_path)
                if os.path.getsize(output_mp4_path) > 64 * 1024 * 1024:
                    return False, "insuportado"
                return True, "ok"
        return False, status
    except Exception as e:
        print(f"Erro ao baixar video da URL: {e}")
        return False, "erro"

def _resolver_busca_spotify(url: str) -> str | None:
    try:
        oembed_url = "https://open.spotify.com/oembed?url=" + urllib.parse.quote(url, safe="")
        req = urllib.request.Request(oembed_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="ignore"))
        titulo = (data.get("title") or "").strip()
        if titulo:
            return titulo
    except Exception:
        pass
    return None

def extract_mp3_from_video(input_video_path: str, output_mp3_path: str, max_duration_sec: int = 600) -> bool:
    try:
        cmd = [
            FFMPEG_BIN,
            "-y",
            "-t", str(max_duration_sec),
            "-i", input_video_path,
            "-vn",
            "-c:a", "libmp3lame",
            "-b:a", "192k",
            output_mp3_path,
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        return res.returncode == 0 and os.path.exists(output_mp3_path) and os.path.getsize(output_mp3_path) > 0
    except Exception as e:
        print(f"Erro ao extrair MP3 do video: {e}")
        return False

def download_social_audio(url: str, output_mp3_path: str, max_filesize_mb: int = 100, max_duration_sec: int = 600) -> tuple[bool, str]:
    try:
        if os.path.exists(output_mp3_path):
            os.remove(output_mp3_path)

        alvo = url
        if "open.spotify.com" in url.lower():
            if "/track/" not in url.lower():
                return False, "erro"
            nome_musica = _resolver_busca_spotify(url)
            if not nome_musica:
                return False, "erro"
            alvo = f"ytsearch1:{nome_musica}"
        elif not _validar_url_sem_redirect_interno(url):
            return False, "erro"

        base_no_ext = output_mp3_path[:-4] if output_mp3_path.lower().endswith(".mp3") else output_mp3_path
        ydl_opts = {
            "format": "bestaudio/best",
            "outtmpl": base_no_ext + ".%(ext)s",
            "noplaylist": True,
            "quiet": True,
            "no_warnings": True,
            "nocheckcertificate": True,
            "source_address": "0.0.0.0",
            "retries": 3,
            "fragment_retries": 3,
            "concurrent_fragment_downloads": 4,
            "socket_timeout": 30,
            "max_filesize": max_filesize_mb * 1024 * 1024,
            "match_filter": yt_dlp.utils.match_filter_func(f"duration <=? {max_duration_sec}"),
            "ffmpeg_location": FFMPEG_BIN,
            "postprocessors": [{
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": "192",
            }],
        }
        status = _ytdlp_baixar_com_limite(alvo, ydl_opts, max_filesize_mb, max_duration_sec)
        if status == "ok" and os.path.exists(output_mp3_path) and os.path.getsize(output_mp3_path) > 0:
            return True, "ok"
        return False, status
    except Exception as e:
        print(f"Erro ao baixar audio da URL: {e}")
        return False, "erro"

TTS_VOICES = {
    "francisca": "pt-BR-FranciscaNeural",
    "antonio": "pt-BR-AntonioNeural",
    "thalita": "pt-BR-ThalitaMultilingualNeural",
    "duarte": "pt-PT-DuarteNeural",
    "raquel": "pt-PT-RaquelNeural",
}

def _gerar_edge_tts_mp3(texto: str, voice_id: str, out_mp3: str) -> bool:
    try:
        import asyncio
        import edge_tts

        async def _run():
            comm = edge_tts.Communicate(texto, voice_id)
            await comm.save(out_mp3)

        try:
            asyncio.get_running_loop()
            import concurrent.futures
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                ex.submit(lambda: asyncio.run(_run())).result(timeout=20)
        except RuntimeError:
            asyncio.run(_run())
        return os.path.exists(out_mp3) and os.path.getsize(out_mp3) > 0
    except Exception as e:
        print(f"Erro no edge-tts ({voice_id}): {e}")
        return False

def gerar_tts_ogg(texto: str, output_ogg_path: str, voice: str = "francisca", lang: str = "pt-BR") -> bool:
    tmp_mp3 = output_ogg_path + ".mp3"
    try:
        texto_limpo = (texto or "").strip()[:400]
        if not texto_limpo:
            return False

        gerado = False
        voz_key = (voice or "francisca").strip()
        if voz_key.lower() != "google":
            voice_id = TTS_VOICES.get(voz_key.lower(), voz_key if "-" in voz_key else "pt-BR-FranciscaNeural")
            gerado = _gerar_edge_tts_mp3(texto_limpo, voice_id, tmp_mp3)

        if not gerado:
            q = urllib.parse.quote(texto_limpo[:200])
            url = f"https://translate.google.com/translate_tts?ie=UTF-8&q={q}&tl={lang}&client=tw-ob"
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=12) as resp:
                mp3_bytes = resp.read()
            if not mp3_bytes:
                return False
            with open(tmp_mp3, "wb") as f:
                f.write(mp3_bytes)

        cmd = [
            FFMPEG_BIN,
            "-y",
            "-i", tmp_mp3,
            "-vn",
            "-ar", "48000",
            "-ac", "1",
            "-c:a", "libopus",
            "-b:a", "64k",
            output_ogg_path,
        ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        return res.returncode == 0 and os.path.exists(output_ogg_path) and os.path.getsize(output_ogg_path) > 0
    except Exception as e:
        print(f"Erro ao gerar TTS: {e}")
        return False
    finally:
        if os.path.exists(tmp_mp3):
            try:
                os.remove(tmp_mp3)
            except Exception:
                pass

def merge_media_with_audio(media_path: str, audio_path: str, output_mp4_path: str, is_image: bool = False) -> bool:
    try:
        if is_image:
            cmd = [
                FFMPEG_BIN, "-y",
                "-loop", "1", "-i", media_path,
                "-i", audio_path,
                "-c:v", "libx264", "-tune", "stillimage", "-pix_fmt", "yuv420p",
                "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
                "-c:a", "aac", "-b:a", "128k",
                "-shortest", "-movflags", "+faststart",
                output_mp4_path,
            ]
        else:
            cmd = [
                FFMPEG_BIN, "-y",
                "-stream_loop", "-1", "-i", media_path,
                "-i", audio_path,
                "-c:v", "libx264", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k",
                "-shortest", "-movflags", "+faststart",
                output_mp4_path,
            ]
        res = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=90)
        return res.returncode == 0 and os.path.exists(output_mp4_path) and os.path.getsize(output_mp4_path) > 0
    except Exception as e:
        print(f"Erro ao juntar midia com audio: {e}")
        return False
