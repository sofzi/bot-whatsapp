import os
import re
import sys
import json
import time
import glob
import base64
import shutil
import unicodedata
import subprocess
import threading
import ipaddress
import socket
import urllib.parse
import urllib.request
import urllib.error
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime

RESTART_EXIT_CODE = 42
KEEP_SESSION_FLAG = ".keep_session"

def limpar_arquivos_sessao():
    if os.path.exists(KEEP_SESSION_FLAG):
        try:
            os.remove(KEEP_SESSION_FLAG)
        except Exception:
            pass
    for f in glob.glob("session.db*"):
        try:
            os.remove(f)
        except Exception:
            pass

if __name__ == "__main__" and "--worker" not in sys.argv:
    limpar_arquivos_sessao()
    while True:
        try:
            ret = subprocess.call([sys.executable, __file__, "--worker"])
        except KeyboardInterrupt:
            limpar_arquivos_sessao()
            break

        if ret == RESTART_EXIT_CODE:
            print("\nReiniciando bot e mantendo a sessao atual...\n")
            time.sleep(1)
            continue

        limpar_arquivos_sessao()
        break
    sys.exit(0)

import imageio_ffmpeg

if os.path.exists(KEEP_SESSION_FLAG):
    try:
        os.remove(KEEP_SESSION_FLAG)
    except Exception:
        pass
else:
    limpar_arquivos_sessao()

class Logger(object):
    def __init__(self):
        self.terminal = sys.stdout
        try:
            if os.path.exists("bot.log") and os.path.getsize("bot.log") > 5 * 1024 * 1024:
                with open("bot.log", "r", encoding="utf-8", errors="ignore") as f:
                    ultimas = f.readlines()[-2000:]
                with open("bot.log", "w", encoding="utf-8") as f:
                    f.writelines(ultimas)
        except Exception:
            pass
        self.log = open("bot.log", "a", encoding="utf-8")

    def write(self, message):
        precisa_flush = "\n" in message
        try:
            self.terminal.write(message)
            if precisa_flush:
                self.terminal.flush()
        except Exception:
            pass
        try:
            self.log.write(message)
            if precisa_flush:
                self.log.flush()
        except Exception:
            pass

    def flush(self):
        try:
            self.terminal.flush()
            self.log.flush()
        except Exception:
            pass

sys.stdout = Logger()
sys.stderr = Logger()

os.makedirs("bin", exist_ok=True)
_ffmpeg_exe = imageio_ffmpeg.get_ffmpeg_exe()
_local_ffmpeg = os.path.join("bin", "ffmpeg.exe")
_local_ffprobe = os.path.join("bin", "ffprobe.exe")
if not os.path.exists(_local_ffmpeg):
    try:
        shutil.copyfile(_ffmpeg_exe, _local_ffmpeg)
    except Exception:
        pass
if not os.path.exists(_local_ffprobe):
    try:
        shutil.copyfile(_ffmpeg_exe, _local_ffprobe)
    except Exception:
        pass
os.environ["PATH"] = os.path.abspath("bin") + os.pathsep + os.environ.get("PATH", "")

from neonize.client import NewClient, get_sidecar_from_upload
from neonize.events import ConnectedEv, MessageEv
from neonize.utils import extract_text
from neonize.utils.enum import MediaType, ParticipantChange
from neonize.utils.jid import build_jid, JIDToNonAD
from neonize.utils.ffmpeg import FFmpeg, FFProbeInfo, Format, Stream
import neonize.proto.waE2E.WAWebProtobufsE2E_pb2 as wa_pb
import database as db
import media_processor as mp

def _patched_extract_info(self) -> FFProbeInfo:
    if self._info is not None:
        return self._info
    dur = 5.0
    streams = []
    try:
        r = subprocess.run([_ffmpeg_exe, "-i", self.filepath], capture_output=True, text=True, errors="ignore")
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
        if m:
            dur = float(m.group(1)) * 3600 + float(m.group(2)) * 60 + float(m.group(3))
        for line in (r.stderr or "").splitlines():
            if "Stream #" in line and "Video:" in line:
                streams.append(Stream(**{f: ("video" if f == "codec_type" else ("h264" if f == "codec_name" else None)) for f in Stream.__dataclass_fields__}))
            elif "Stream #" in line and "Audio:" in line:
                streams.append(Stream(**{f: ("audio" if f == "codec_type" else ("opus" if f == "codec_name" else None)) for f in Stream.__dataclass_fields__}))
    except Exception:
        pass
    if not streams:
        streams.append(Stream(**{f: ("video" if f == "codec_type" else None) for f in Stream.__dataclass_fields__}))
    fmt_dict = {f: None for f in Format.__dataclass_fields__}
    defaults_fmt = {
        "duration": dur,
        "filename": self.filepath,
        "nb_streams": len(streams),
        "nb_programs": 0,
        "start_time": 0.0,
        "size": os.path.getsize(self.filepath) if os.path.exists(self.filepath) else 0,
        "probe_score": 100,
        "format_name": "",
        "format_long_name": "",
        "tags": {},
    }
    for k_fmt, v_fmt in defaults_fmt.items():
        if k_fmt in fmt_dict:
            fmt_dict[k_fmt] = v_fmt
    self._info = FFProbeInfo(format=Format(**fmt_dict), streams=streams)
    return self._info

def _patched_extract_thumbnail(self, *args, **kwargs) -> bytes:
    try:
        r = subprocess.run(
            [_ffmpeg_exe, "-i", self.filepath, "-vframes", "1", "-an", "-vf", "scale=200:-1", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
            capture_output=True,
        )
        if r.returncode == 0 and r.stdout:
            return r.stdout
    except Exception:
        pass
    return b""

from io import BytesIO
from PIL import Image
import neonize.client as _neonize_client
import neonize.utils.sticker as _neonize_sticker

FFmpeg.extract_info = _patched_extract_info
FFmpeg.extract_thumbnail = _patched_extract_thumbnail

def _inject_webp_exif_riff(webp_bytes: bytes, exif_bytes: bytes) -> bytes:
    if len(webp_bytes) < 12 or webp_bytes[:4] != b"RIFF" or webp_bytes[8:12] != b"WEBP":
        return webp_bytes
    pos = 12
    chunks = []
    has_vp8x = False
    while pos + 8 <= len(webp_bytes):
        fourcc = webp_bytes[pos:pos + 4]
        size = int.from_bytes(webp_bytes[pos + 4:pos + 8], "little")
        end = pos + 8 + size
        if end > len(webp_bytes):
            break
        payload = bytearray(webp_bytes[pos + 8:end])
        if fourcc == b"VP8X" and len(payload) >= 1:
            has_vp8x = True
            payload[0] |= 0x08
        if fourcc != b"EXIF":
            chunks.append((fourcc, bytes(payload)))
        pos = end + (size & 1)

    if not has_vp8x:
        return b""

    chunks.append((b"EXIF", exif_bytes))
    body = bytearray(b"WEBP")
    for fourcc, payload in chunks:
        body.extend(fourcc)
        body.extend(len(payload).to_bytes(4, "little"))
        body.extend(payload)
        if len(payload) & 1:
            body.append(0)
    return b"RIFF" + len(body).to_bytes(4, "little") + bytes(body)

def _patched_add_exif_to_sticker(sticker: bytes, name: str = "", packname: str = "") -> bytes | None:
    try:
        exif_bytes = _neonize_sticker.add_exif(name=name, packname=packname)
        injected = _inject_webp_exif_riff(sticker, exif_bytes)
        if injected:
            return injected
        img = Image.open(BytesIO(sticker))
        out = BytesIO()
        is_anim = getattr(img, "is_animated", False) and getattr(img, "n_frames", 1) > 1
        if is_anim:
            img.save(out, format="WEBP", exif=exif_bytes, save_all=True, loop=0)
        else:
            img.save(out, format="WEBP", exif=exif_bytes)
        data = out.getvalue()
        return data if data else None
    except Exception as e:
        print(f"Erro ao gravar EXIF na figurinha: {e}")
        return None

_neonize_sticker.add_exif_to_sticker = _patched_add_exif_to_sticker
_neonize_client.add_exif_to_sticker = _patched_add_exif_to_sticker

TEMP_DIR = "temp"
os.makedirs(TEMP_DIR, exist_ok=True)

message_cache = {}
msg_cache_lock = threading.Lock()

active_reminders = {}
reminders_lock = threading.Lock()

muted_users = {}
muted_lock = threading.Lock()

group_msg_history = {}
history_lock = threading.Lock()

audio_sticker_cache = {}
audio_sticker_lock = threading.Lock()

tagall_grupos_cache = []

GATILHOS = {
}
GATILHOS_COOLDOWN_SEG = 30
gatilhos_cooldown = {}
gatilhos_lock = threading.Lock()

spam_cmd_history = {}
spam_global_history = {}
spam_lock = threading.Lock()

ia_chats_ativos = db.get_ia_chats()
ia_grupos_liberados = db.get_ia_allowed_groups()
ia_chat_history = {}
chat_recent_messages = {}
ia_user_cooldown = {}
ia_auto_cooldown = {}
ia_auto_timers = {}
ia_window_until = {}
ia_manual_mute = set()
IA_WINDOW_SECONDS = 240
ia_lock = threading.Lock()
tts_user_cooldown = {}
tts_lock = threading.Lock()
dev_lock = threading.Lock()
dev_running = False
dev_conv_id = None
config_menu_state = {}
config_menu_lock = threading.Lock()
config_grupos_cache = []
_group_name_cache = {}
_group_name_lock = threading.Lock()
_msg_executor = ThreadPoolExecutor(max_workers=8)

def _obter_nome_grupo_cache(c: NewClient, chat) -> str:
    gid = getattr(chat, "User", "") or ""
    if not gid:
        return ""
    agora = time.time()
    with _group_name_lock:
        entry = _group_name_cache.get(gid)
        if entry and (agora - entry[1]) < 1800:
            return entry[0]
    nome = ""
    try:
        g_info = _obter_group_info_cache(c, chat)
        if g_info and g_info.GroupName and g_info.GroupName.Name:
            nome = g_info.GroupName.Name
    except Exception:
        pass
    if nome:
        with _group_name_lock:
            _group_name_cache[gid] = (nome, agora)
    return nome
IA_SYSTEM_BASE = (
    "Responda sempre como se fosse o proprio dono da conta (homem) conversando no WhatsApp, de forma natural e curta quando nao parecer precisar de elaboracao. "
    "Use linguagem no masculino quando se referir a si mesmo e evite girias femininas como 'mona', 'amiga', 'mana'. "
    "Sempre entenda o assunto real da conversa (ex: carros, jogos, trabalho, dia a dia) e responda com coerencia logica ao contexto — nunca fale coisa desconexa so para usar giria. "
    "NAO use emojis, NAO de sermoes, NAO use listas longas nem linguagem formal de robo. "
    "JAMAIS, em hipotese alguma, diga ou de a entender que voce e uma IA, assistente virtual ou bot. "
    "Nao execute comandos nem envie mensagens no privado de terceiros."
)

IA_PRESETS = {
    "mineiro": {
        "label": "Mineiro",
        "prompt": "Fale com sotaque e expressoes tipicas de Minas Gerais (ex: 'uai', 'trem', 'so', 'no', 'bao', 'dimais', 'oce'), de forma natural e sem exagerar a ponto de perder o sentido da frase.",
    },
    "gaucho": {
        "label": "Gaucho",
        "prompt": "Fale com sotaque e expressoes tipicas do Rio Grande do Sul (ex: 'bah', 'tche', 'tri', 'capaz', 'barbaridade', 'guri', usando 'tu'), de forma natural e coerente com o assunto.",
    },
    "carioca": {
        "label": "Carioca",
        "prompt": "Fale com sotaque e girias tipicas do Rio de Janeiro (ex: 'mermao', 'cara', 'papo reto', 'sinistro', 'firmeza', 'ja e'), de forma natural e sem forcar.",
    },
    "paulista": {
        "label": "Paulista",
        "prompt": "Fale com sotaque e girias tipicas de Sao Paulo (ex: 'mano', 'meu', 'daora', 'trampar', 'role', 'zica'), de forma natural e coerente.",
    },
    "nordestino": {
        "label": "Nordestino",
        "prompt": "Fale com sotaque e expressoes nordestinas (ex: 'oxe', 'visse', 'arretado', 'massa', 'oxente', 'cabra'), de forma natural e sem exagerar.",
    },
    "goiano": {
        "label": "Goiano",
        "prompt": "Fale com sotaque e expressoes tipicas de Goias (ex: 'trem', 'bao', 'mo fi', 'so', 'moco', 'custoso'), de forma natural e coerente.",
    },
    "formal": {
        "label": "Formal",
        "prompt": "Fale de maneira mais educada, clara e direta, evitando girias pesadas, mas mantendo respostas curtas de WhatsApp.",
    },
}

IA_PRESET_ALIASES = {
    "gaúcho": "gaucho",
    "rs": "gaucho",
    "sul": "gaucho",
    "mg": "mineiro",
    "minas": "mineiro",
    "rj": "carioca",
    "rio": "carioca",
    "sp": "paulista",
    "paulistano": "paulista",
    "nordeste": "nordestino",
    "baiano": "nordestino",
    "pernambucano": "nordestino",
    "cearense": "nordestino",
    "go": "goiano",
    "goias": "goiano",
    "goiás": "goiano",
    "caipira": "goiano",
}

def _nome_ia_preset(preset_val: str) -> str:
    chave = (preset_val or "").strip()
    if not chave:
        return "Padrao (sem sotaque)"
    info = IA_PRESETS.get(chave.lower())
    return info["label"] if info else f"Personalizado: {chave}"

def _resolver_ia_preset(entrada: str) -> str:
    limpo = (entrada or "").strip()
    low = limpo.lower()
    if low in ["padrao", "padrão", "reset", "normal", "limpar", "off", "nenhum"]:
        return ""
    low_alias = IA_PRESET_ALIASES.get(low, low)
    if low_alias in IA_PRESETS:
        return low_alias
    return limpo

def obter_gemini_api_key() -> str:
    chave = os.environ.get("GEMINI_API_KEY", "").strip()
    if chave:
        return chave
    if os.path.exists(".env"):
        try:
            with open(".env", "r", encoding="utf-8", errors="ignore") as f:
                for linha in f:
                    linha = linha.strip()
                    if not linha or linha.startswith("#") or "=" not in linha:
                        continue
                    k, v = linha.split("=", 1)
                    if k.strip() == "GEMINI_API_KEY":
                        return v.strip().strip('"').strip("'")
        except Exception:
            pass
    return ""

_gemini_cooldown = {}
_gemini_cd_lock = threading.Lock()

def chamar_gemini(contents: list, custom_instruction: str = "") -> tuple[bool, str]:
    api_key = obter_gemini_api_key()
    if not api_key:
        return False, "IA nao configurada. Adicione GEMINI_API_KEY no arquivo .env."

    sys_text = IA_SYSTEM_BASE
    amostras_estilo = db.get_owner_style_samples()
    if amostras_estilo:
        bloco_estilo = "\n".join(f"- {a}" for a in amostras_estilo[-35:])
        sys_text = (
            f"{sys_text}\n"
            "Exemplos reais de como o dono escreve (imite o ritmo, girias, abreviacoes e tamanho de frase, sem copiar o assunto):\n"
            f"{bloco_estilo}"
        )
    preset_ativo = db.get_ia_preset()
    if preset_ativo:
        info_preset = IA_PRESETS.get(preset_ativo.lower())
        instr_preset = info_preset["prompt"] if info_preset else f"Adote este sotaque ou estilo de fala nas respostas, mantendo coerencia com o assunto: {preset_ativo}"
        sys_text = f"{sys_text}\nSotaque/Estilo pre-configurado: {instr_preset}"
    if custom_instruction:
        sys_text = f"{sys_text}\nInstrucao adicional do dono: {custom_instruction}"

    payload = {
        "system_instruction": {"parts": [{"text": sys_text}]},
        "contents": contents,
        "generationConfig": {
            "maxOutputTokens": 500,
            "temperature": 0.7,
        },
    }
    tem_midia = any(
        isinstance(c_item, dict) and any("inline_data" in p for p in c_item.get("parts", []))
        for c_item in contents
    )
    req_timeout = 18 if tem_midia else 7
    modelos_base = [
        "gemini-flash-lite-latest",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
        "gemini-2.5-flash-lite",
        "gemini-3.5-flash",
        "gemini-2.5-flash",
    ]
    agora_cd = time.time()
    with _gemini_cd_lock:
        saudaveis = [m for m in modelos_base if _gemini_cooldown.get(m, 0) <= agora_cd]
        em_cd = [m for m in modelos_base if _gemini_cooldown.get(m, 0) > agora_cd]
    modelos = saudaveis + em_cd
    ultimo_codigo = 0
    for modelo in modelos:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={api_key}"
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=req_timeout) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="ignore"))
            candidates = data.get("candidates") or []
            if not candidates:
                return False, "Nao consegui gerar uma resposta para isso."
            parts = (candidates[0].get("content") or {}).get("parts") or []
            texto = "".join(p.get("text", "") for p in parts).strip()
            if not texto:
                return False, "Nao consegui gerar uma resposta para isso."
            if len(texto) > 1500:
                texto = texto[:1497] + "..."
            with _gemini_cd_lock:
                _gemini_cooldown.pop(modelo, None)
            return True, texto
        except urllib.error.HTTPError as e:
            ultimo_codigo = e.code
            err_body = ""
            try:
                err_body = e.read().decode("utf-8", errors="ignore")[:200]
            except Exception:
                pass
            print(f"[Gemini:{modelo}] HTTP {e.code}: {err_body}")
            if e.code in (404, 429, 500, 503):
                with _gemini_cd_lock:
                    _gemini_cooldown[modelo] = time.time() + 180
                continue
            return False, "Erro ao consultar a IA no momento."
        except Exception as e:
            print(f"[Gemini:{modelo}] Erro: {e}")
            with _gemini_cd_lock:
                _gemini_cooldown[modelo] = time.time() + 120
            continue

    if ultimo_codigo == 429:
        return False, "Limite da IA atingido no momento, tente novamente em alguns segundos."
    if ultimo_codigo == 503:
        return False, "Servidores do Gemini sobrecarregados no momento (503), tente novamente em instantes."
    return False, "Erro ao consultar a IA no momento."

antidelete_grupos_global, antidelete_grupos_ativos = db.get_antidelete_config()
antilink_grupos = db.get_antilink_groups()
antilink_lock = threading.Lock()
bot_pausado = db.is_bot_paused()

client = NewClient("session.db")
owner_jid = None
owner_number = None
bot_start_time = time.time()

def formatar_uptime(segundos: float) -> str:
    total = int(segundos)
    h, resto = divmod(total, 3600)
    m, s = divmod(resto, 60)
    if h > 0:
        return f"{h}h {m}m {s}s"
    if m > 0:
        return f"{m}m {s}s"
    return f"{s}s"

def encerrar_perdendo_sessao():
    try:
        client.logout()
    except Exception:
        pass
    try:
        client.disconnect()
    except Exception:
        pass
    limpar_arquivos_sessao()
    os._exit(0)

def reiniciar_mantendo_sessao():
    try:
        with open(KEEP_SESSION_FLAG, "w", encoding="utf-8") as f:
            f.write("1")
    except Exception:
        pass
    try:
        client.disconnect()
    except Exception:
        pass
    os._exit(RESTART_EXIT_CODE)

def has_field(obj, field_name: str) -> bool:
    try:
        return obj is not None and obj.HasField(field_name)
    except Exception:
        return False

def desempacotar_mensagem(msg):
    if not msg:
        return msg
    wrappers = (
        "deviceSentMessage",
        "ephemeralMessage",
        "documentWithCaptionMessage",
        "editedMessage",
        "audioStickerMessage",
        "viewOnceMessage",
        "viewOnceMessageV2",
        "viewOnceMessageV2Extension",
    )
    for _ in range(8):
        unwrapped = False
        for attr in wrappers:
            if has_field(msg, attr):
                inner = getattr(msg, attr, None)
                if has_field(inner, "message"):
                    msg = inner.message
                    unwrapped = True
                    break
        if not unwrapped:
            break
    return msg

def enviar_figurinha_sonora_nativa(c: NewClient, chat_dest, webp_path: str, audio_path: str, duration_sec: int, quoted=None):
    nome_meta = f"+{owner_number}" if owner_number else "audiosticker"

    sticker_wrapper = c.build_sticker_message(
        webp_path,
        quoted=quoted,
        name=nome_meta,
        packname="bot",
        passthrough=True,
    )
    is_anim = True
    try:
        with Image.open(webp_path) as im_w:
            is_anim = bool(getattr(im_w, "is_animated", False) and getattr(im_w, "n_frames", 1) > 1)
    except Exception:
        pass
    sticker_wrapper.stickerMessage.isAnimated = is_anim
    sticker_wrapper.stickerMessage.width = 512
    sticker_wrapper.stickerMessage.height = 512

    with open(audio_path, "rb") as f:
        audio_bytes = f.read()

    audio_upload = c.upload(audio_bytes, MediaType.MediaAudio)
    sidecar = (
        audio_upload.StreamingSidecar
        if audio_upload.StreamingSidecar
        else get_sidecar_from_upload(audio_bytes, audio_upload.MediaKey, media_type="audio")
    )

    audio_proto = wa_pb.AudioMessage(
        URL=audio_upload.url,
        directPath=audio_upload.DirectPath,
        fileEncSHA256=audio_upload.FileEncSHA256,
        fileLength=audio_upload.FileLength,
        fileSHA256=audio_upload.FileSHA256,
        mediaKey=audio_upload.MediaKey,
        mimetype="audio/ogg; codecs=opus",
        seconds=max(1, int(duration_sec)),
        PTT=False,
        streamingSidecar=sidecar,
    )

    sticker_wrapper.stickerMessage.audioMessage.CopyFrom(audio_proto)

    native_msg = wa_pb.Message(
        audioStickerMessage=wa_pb.FutureProofMessage(message=sticker_wrapper)
    )

    c.send_message(chat_dest, native_msg)

def extrair_url(texto: str) -> str | None:
    match = re.search(r"(https?://[^\s]+)", texto or "")
    if not match:
        return None
    url = match.group(1).rstrip(".,);!?]>\"'")
    try:
        parsed = urllib.parse.urlparse(url)
        host = (parsed.hostname or "").strip().lower()
        if not host or host in {"localhost", "127.0.0.1", "0.0.0.0", "::1"} or host.endswith(".local"):
            return None
        try:
            ip_obj = ipaddress.ip_address(host)
            if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                return None
        except ValueError:
            try:
                for res in socket.getaddrinfo(host, None):
                    ip_resolved = res[4][0].split("%")[0]
                    ip_obj = ipaddress.ip_address(ip_resolved)
                    if ip_obj.is_private or ip_obj.is_loopback or ip_obj.is_link_local or ip_obj.is_reserved or ip_obj.is_multicast:
                        return None
            except Exception:
                pass
    except Exception:
        return None
    return url

def parse_tempo_segundos(tempo_str: str) -> int | None:
    m = re.fullmatch(r"(\d+)\s*(s|seg|m|min|h|hr|d)?", tempo_str.strip().lower())
    if not m:
        return None
    valor = int(m.group(1))
    unidade = m.group(2) or "m"
    multiplicadores = {"s": 1, "seg": 1, "m": 60, "min": 60, "h": 3600, "hr": 3600, "d": 86400}
    total = valor * multiplicadores.get(unidade, 60)
    return total if total > 0 else None

def obter_mensagem_citada(raw_msg):
    if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
        ctx = raw_msg.extendedTextMessage.contextInfo
        if has_field(ctx, "quotedMessage"):
            return desempacotar_mensagem(ctx.quotedMessage), ctx
    return None, None

def extrair_jid_alvo_grupo(raw_msg, texto_mensagem: str):
    if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
        ctx = raw_msg.extendedTextMessage.contextInfo
        if ctx.participant:
            user_part, _, srv_part = ctx.participant.partition("@")
            user_clean = user_part.split(":")[0]
            srv_clean = srv_part or "s.whatsapp.net"
            return build_jid(user_clean, srv_clean), user_clean
        if ctx.mentionedJID:
            m_jid = ctx.mentionedJID[0]
            user_part, _, srv_part = m_jid.partition("@")
            user_clean = user_part.split(":")[0]
            srv_clean = srv_part or "s.whatsapp.net"
            return build_jid(user_clean, srv_clean), user_clean

    partes = texto_mensagem.split()
    if len(partes) > 1:
        num = re.sub(r"\D", "", partes[1])
        if num:
            return build_jid(num, "s.whatsapp.net"), num
    return None, None

_group_admin_cache = {}
_group_admin_lock = threading.Lock()

def eh_admin_do_grupo(c: NewClient, chat, sender_number: str, sender_user: str) -> bool:
    gid = getattr(chat, "User", "") or ""
    alvos = {x for x in [sender_number, sender_user] if x}
    if not gid or not alvos:
        return False
    agora = time.time()
    with _group_admin_lock:
        cached = _group_admin_cache.get(gid)
        if cached and (agora - cached[1]) < 120:
            return bool(alvos & cached[0])
    try:
        g_info = _obter_group_info_cache(c, chat)
        if not g_info:
            return False
        admins_ids = set()
        for p in g_info.Participants:
            if p.IsAdmin or p.IsSuperAdmin:
                for x in (getattr(p.JID, "User", ""), getattr(p.LID, "User", ""), getattr(p.PhoneNumber, "User", "")):
                    if x:
                        admins_ids.add(x)
        with _group_admin_lock:
            _group_admin_cache[gid] = (admins_ids, agora)
        return bool(alvos & admins_ids)
    except Exception as err:
        print(f"Erro ao verificar admin do grupo: {err}")
    return False

_group_info_cache = {}
_group_info_lock = threading.Lock()

def _obter_group_info_cache(c: NewClient, chat, ttl: int = 120):
    gid = getattr(chat, "User", "") or ""
    if not gid:
        return None
    agora = time.time()
    with _group_info_lock:
        entry = _group_info_cache.get(gid)
        if entry and (agora - entry[1]) < ttl:
            return entry[0]
    try:
        g_info = c.get_group_info(chat)
        if g_info:
            with _group_info_lock:
                _group_info_cache[gid] = (g_info, agora)
            return g_info
    except Exception:
        pass
    return None

def alvo_corresponde_ids(c: NewClient, chat, alvo_num: str, ids_ref: set, msg_cache: dict = None, stanza_id: str = None) -> bool:
    ids_validos = {x for x in ids_ref if x}
    if not ids_validos:
        return False
    if alvo_num and alvo_num in ids_validos:
        return True
    if stanza_id and msg_cache and stanza_id in msg_cache:
        if msg_cache[stanza_id].get("sender_number") in ids_validos:
            return True
    try:
        if chat and chat.Server == "g.us" and alvo_num:
            g_info = _obter_group_info_cache(c, chat)
            if not g_info:
                return False
            for p in g_info.Participants:
                pn = getattr(p.PhoneNumber, "User", "") or getattr(p.JID, "User", "")
                lid = getattr(p.LID, "User", "")
                jid_u = getattr(p.JID, "User", "")
                participante_ids = {x for x in [pn, jid_u, lid] if x}
                if (ids_validos & participante_ids) and (alvo_num in participante_ids):
                    return True
    except Exception:
        pass
    return False

def alvo_eh_o_bot(c: NewClient, chat, alvo_jid, alvo_num: str, msg_cache: dict = None, stanza_id: str = None) -> bool:
    return alvo_corresponde_ids(c, chat, alvo_num, {owner_number}, msg_cache, stanza_id)

def _normalizar_frase_gatilho(texto: str) -> str:
    sem_acento = "".join(
        ch for ch in unicodedata.normalize("NFD", (texto or "").strip())
        if unicodedata.category(ch) != "Mn"
    )
    limpo = " ".join(sem_acento.lower().split())
    return limpo.rstrip("!?.,;:")

def _eh_mencao_ou_resposta_dono(c: NewClient, chat, raw_msg) -> bool:
    if not raw_msg:
        return False
    if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
        ctx = raw_msg.extendedTextMessage.contextInfo
        part = getattr(ctx, "participant", "") or ""
        if part:
            part_clean = part.partition("@")[0].split(":")[0]
            if part_clean and alvo_eh_o_bot(c, chat, None, part_clean):
                return True
        mencoes = getattr(ctx, "mentionedJID", None) or []
        for m_jid in mencoes:
            m_clean = str(m_jid).partition("@")[0].split(":")[0]
            if m_clean and alvo_eh_o_bot(c, chat, None, m_clean):
                return True
    return False

def _variantes_br_numero(num: str) -> set:
    dig = re.sub(r"\D", "", num or "")
    if not dig:
        return set()
    res = {dig}
    if dig.startswith("55"):
        if len(dig) == 13 and dig[4] == "9":
            res.add(dig[:4] + dig[5:])
        elif len(dig) == 12:
            res.add(dig[:4] + "9" + dig[4:])
    return res

def _chaves_chat_ia(src, chat, is_group: bool, sender_number: str, sender_user: str) -> list[str]:
    if is_group:
        return [chat.User] if chat and chat.User else []
    chaves = []
    candidatos = [chat.User if chat else "", sender_number, sender_user]
    if has_field(src, "SenderAlt") and src.SenderAlt.User:
        candidatos.append(src.SenderAlt.User)
    if has_field(src, "RecipientAlt") and src.RecipientAlt.User:
        candidatos.append(src.RecipientAlt.User)
    for c_id in candidatos:
        if c_id and c_id not in chaves:
            chaves.append(c_id)
        for v in _variantes_br_numero(c_id):
            if v and v not in chaves:
                chaves.append(v)
    return chaves

def _obter_cfg_ia(chaves_chat: list[str]):
    with ia_lock:
        for ck in chaves_chat:
            if ck in ia_chats_ativos:
                return ck, ia_chats_ativos.get(ck, {})
    return None, {}

def usuario_esta_bloqueado(c: NewClient, chat, is_group: bool, chaves_remetente: list) -> bool:
    blocked_list = db.list_blocked()
    if not blocked_list:
        return False
    blocked_vars = set()
    for b in blocked_list:
        blocked_vars.add(b)
        blocked_vars.update(_variantes_br_numero(b))
    chaves_vars = set()
    for k in chaves_remetente:
        if k:
            chaves_vars.add(k)
            chaves_vars.update(_variantes_br_numero(k))
    if blocked_vars & chaves_vars:
        return True
    if is_group:
        for b in blocked_list:
            if alvo_corresponde_ids(c, chat, b, chaves_vars):
                return True
    return False

def limpar_cache_grupos_periodicamente():
    limite_segundos = 12 * 3600
    primeiro = True
    while True:
        if not primeiro:
            time.sleep(600)
        primeiro = False
        agora = time.time()
        with msg_cache_lock:
            chaves_expiradas = [
                k for k, v in message_cache.items()
                if v.get("is_group") and (agora - v.get("created_at", agora)) >= limite_segundos
            ]
            removidos_temp = [message_cache.pop(k, None) for k in chaves_expiradas]
        for item in removidos_temp:
            if item and item.get("media_path") and os.path.exists(item["media_path"]):
                try:
                    os.remove(item["media_path"])
                except Exception:
                    pass
        if chaves_expiradas:
            print(f"[Limpeza automatica] {len(chaves_expiradas)} mensagem(ns) de grupo com mais de 12h removida(s) do cache.")
        try:
            if os.path.exists(TEMP_DIR):
                for fname in os.listdir(TEMP_DIR):
                    fpath = os.path.join(TEMP_DIR, fname)
                    if os.path.isfile(fpath) and (agora - os.path.getmtime(fpath)) >= limite_segundos:
                        try:
                            os.remove(fpath)
                        except Exception:
                            pass
        except Exception:
            pass
        corte = agora - 3600
        with ia_lock:
            for d in (ia_user_cooldown, ia_auto_cooldown):
                for k in [k for k, v in d.items() if v < corte]:
                    d.pop(k, None)
        with tts_lock:
            for k in [k for k, v in tts_user_cooldown.items() if v < corte]:
                tts_user_cooldown.pop(k, None)
        with gatilhos_lock:
            for k in [k for k, v in gatilhos_cooldown.items() if v < corte]:
                gatilhos_cooldown.pop(k, None)
        with spam_lock:
            for d in (spam_cmd_history, spam_global_history):
                for k in [k for k, v in d.items() if not v or v[-1] < corte]:
                    d.pop(k, None)

def escutar_terminal():
    while True:
        try:
            linha = input().strip().lower()
            if linha in ["sair", "exit", "stop", "encerrar", "desligar"]:
                print("Encerrando bot e limpando sessao...")
                encerrar_perdendo_sessao()
            if linha in ["restart", "reiniciar", ".restart"]:
                print("Reiniciando bot pelo terminal (mantendo sessao)...")
                reiniciar_mantendo_sessao()
        except (EOFError, KeyboardInterrupt):
            break

def _pode_enviar_no_grupo(g) -> bool:
    if getattr(getattr(g, "GroupParent", None), "IsParent", False):
        return False
    if getattr(getattr(g, "GroupAnnounce", None), "IsAnnounce", False):
        owner_vars = _variantes_br_numero(owner_number or "")
        for p in (getattr(g, "Participants", None) or []):
            if not (getattr(p, "IsAdmin", False) or getattr(p, "IsSuperAdmin", False)):
                continue
            p_num = getattr(getattr(p, "PhoneNumber", None), "User", "") or getattr(getattr(p, "JID", None), "User", "")
            if p_num and (_variantes_br_numero(p_num) & owner_vars):
                return True
        return False
    return True

def _listar_recentes_dono(c: NewClient, somente_grupos: bool = False) -> list[tuple[str, str, bool]]:
    global config_grupos_cache
    recs = db.get_owner_recent_chats()
    ordenados = sorted(recs.items(), key=lambda kv: kv[1].get("last_at", 0), reverse=True)
    lista = []
    vistos = set()
    for cid, info in ordenados:
        is_grp = bool(info.get("is_group"))
        if somente_grupos and not is_grp:
            continue
        nome = info.get("name") or _nome_legivel_chat(c, cid)
        lista.append((cid, nome, is_grp))
        vistos.add(cid)
    if not somente_grupos:
        with ia_lock:
            ativos_snapshot = dict(ia_chats_ativos)
        for cid, cfg in ativos_snapshot.items():
            if cid in vistos:
                continue
            aliases = set(cfg.get("aliases", [])) if isinstance(cfg, dict) else set()
            if aliases & vistos:
                continue
            is_grp = ("-" in cid) or (len(cid) >= 16 and not cid.startswith("7"))
            try:
                g_chk = c.get_group_info(build_jid(cid, "g.us"))
                is_grp = bool(g_chk and g_chk.GroupName and g_chk.GroupName.Name)
            except Exception:
                is_grp = "-" in cid
            lista.append((cid, _nome_legivel_chat(c, cid), is_grp))
            vistos.add(cid)
            vistos.update(aliases)
    config_grupos_cache = lista
    return lista

_joined_groups_cache = (None, 0.0)
_joined_groups_lock = threading.Lock()

def _obter_joined_groups_cache(c: NewClient, ttl: int = 180) -> list:
    global _joined_groups_cache
    agora = time.time()
    with _joined_groups_lock:
        lista_c, ts_c = _joined_groups_cache
        if lista_c is not None and (agora - ts_c) < ttl:
            return lista_c
    try:
        joined = c.get_joined_groups() or []
        with _joined_groups_lock:
            _joined_groups_cache = (joined, agora)
        return joined
    except Exception:
        return _joined_groups_cache[0] or []

def _listar_grupos_config(c: NewClient) -> list[tuple[str, str, bool]]:
    global config_grupos_cache
    grupos = []
    try:
        joined = _obter_joined_groups_cache(c)
        ultimas_atividades = {}
        with msg_cache_lock:
            cache_vals = list(message_cache.values())
        for item in cache_vals:
            if item.get("is_group"):
                cname = item.get("chat_name", "")
                ts = item.get("created_at", 0)
                if ts > ultimas_atividades.get(cname, 0):
                    ultimas_atividades[cname] = ts
        with ia_lock:
            ativos_set = set(ia_chats_ativos.keys()) | set(ia_grupos_liberados)

        for g in joined:
            if not _pode_enviar_no_grupo(g):
                continue
            gid = getattr(getattr(g, "JID", None), "User", "")
            nome = getattr(getattr(g, "GroupName", None), "Name", "") or gid
            if gid:
                ts_rec = ultimas_atividades.get(f"Grupo {nome}", 0) or ultimas_atividades.get(f"Grupo ({gid})", 0)
                ativo_prio = 1 if gid in ativos_set else 0
                grupos.append((gid, nome, ativo_prio, ts_rec))
        grupos.sort(key=lambda x: (-x[2], -x[3], x[1].lower()))
    except Exception:
        pass
    if grupos:
        config_grupos_cache = [(gid, nome, True) for gid, nome, _, _ in grupos]
    return config_grupos_cache

def _nome_legivel_chat(c: NewClient, cid: str) -> str:
    for item in config_grupos_cache:
        if item[0] == cid:
            return f"Grupo {item[1]}" if item[2] else f"{item[1]} (+{cid})"
    if "-" in cid or len(cid) >= 16:
        try:
            g_info = c.get_group_info(build_jid(cid, "g.us"))
            if g_info and g_info.GroupName and g_info.GroupName.Name:
                return f"Grupo {g_info.GroupName.Name}"
        except Exception:
            pass
    with msg_cache_lock:
        cache_vals = list(message_cache.values())
    for item in reversed(cache_vals):
        if item.get("sender_number") == cid and item.get("pushname"):
            return f"{item['pushname']} (+{cid})"
    return f"+{cid}"

def _render_config_menu(sub: str, chat, is_group: bool, c: NewClient = None) -> str:
    if sub == "bot":
        estado_bot = "Pausado" if bot_pausado else "Ativo"
        return (
            "*Config > Bot e Sistema*\n"
            f"1. Pausar/Retomar bot (atual: {estado_bot})\n"
            "2. Ver status / uptime / cache\n"
            "3. Limpar cache e temporarios\n"
            "4. Reiniciar bot\n"
            "0. Voltar | 'sair' fecha"
        )
    if sub == "ia":
        pers = db.get_ia_personality()
        qtd_amostras = len(db.get_owner_style_samples())
        preset_atual = _nome_ia_preset(db.get_ia_preset())
        return (
            "*Config > IA e Estilo*\n"
            "1. Ver personalidade atual\n"
            f"2 <texto|reset>. Mudar personalidade ({'definida' if pers else 'padrao'})\n"
            f"3 [limpar]. Amostras de estilo: {qtd_amostras} salvas\n"
            "4. Gerenciar .iastart (ver e ligar/desligar de fora)\n"
            "5. Gerenciar .iaon em grupos (ligar/desligar de fora)\n"
            f"6. Sotaque / Estilo ({preset_atual})\n"
            "0. Voltar | 'sair' fecha"
        )
    if sub == "ia_preset":
        preset_atual = _nome_ia_preset(db.get_ia_preset())
        linhas = [
            "*Config > Sotaque / Estilo*",
            f"Atual: {preset_atual}",
            "1. Padrao (sem sotaque extra)",
        ]
        for idx, (_, info) in enumerate(IA_PRESETS.items(), 2):
            linhas.append(f"{idx}. {info['label']}")
        linhas.append("Ou envie qualquer estilo personalizado (ex: pirata, portugues)")
        linhas.append("0. Voltar | 'sair' fecha")
        return "\n".join(linhas)
    if sub in ("ia_start", "ia_start_all"):
        itens = _listar_grupos_config(c) if (sub == "ia_start_all" and c) else (_listar_recentes_dono(c, somente_grupos=False) if c else config_grupos_cache)
        with ia_lock:
            ativos_copia = dict(ia_chats_ativos)
        titulo = "*Config > Gerenciar .iastart (Todos os Grupos)*" if sub == "ia_start_all" else "*Config > Gerenciar .iastart (Recentes)*"
        linhas = [titulo]
        if ativos_copia:
            linhas.append("Ativos agora:")
            vistos = set()
            for cid, cfg in ativos_copia.items():
                label = _nome_legivel_chat(c, cid) if c else f"+{cid}"
                if label in vistos:
                    continue
                vistos.add(label)
                instr = cfg.get("instruction", "") if isinstance(cfg, dict) else str(cfg or "")
                linhas.append(f"- {label} ({cid})" + (f" | {instr[:40]}" if instr else ""))
        else:
            linhas.append("Ativos agora: nenhum")
        if itens:
            linhas.append("\nEnvie o numero para alternar (ou '<n> <instrucao>'):")
            for idx, (cid_item, nome_item, is_grp_item) in enumerate(itens[:25], 1):
                st_g = "ON" if cid_item in ativos_copia else "OFF"
                tipo_tag = "Grupo" if is_grp_item else "Privado"
                linhas.append(f"{idx}. [{st_g}] ({tipo_tag}) {nome_item}")
        else:
            linhas.append("\nNenhum chat recente onde voce mandou mensagem ainda.")
        if sub == "ia_start":
            linhas.append("\n* todos — ver todos os grupos")
        linhas.append("Privado avulso: '<telefone> [instrucao]' ou 'off <telefone>'")
        linhas.append("0. Voltar | 'sair' fecha")
        return "\n".join(linhas)
    if sub in ("ia_on", "ia_on_all"):
        grupos = _listar_grupos_config(c) if (sub == "ia_on_all" and c) else (_listar_recentes_dono(c, somente_grupos=True) if c else config_grupos_cache)
        with ia_lock:
            liberados = set(ia_grupos_liberados)
        titulo = "*Config > Gerenciar .iaon (Todos os Grupos)*" if sub == "ia_on_all" else "*Config > Gerenciar .iaon (Recentes)*"
        linhas = [titulo]
        if grupos:
            linhas.append("Envie o numero do grupo para ligar/desligar .ia e .tts:")
            for idx, (gid, gname, _) in enumerate(grupos[:25], 1):
                st_g = "ON" if gid in liberados else "OFF"
                linhas.append(f"{idx}. [{st_g}] {gname}")
        else:
            linhas.append("Nenhum grupo recente onde voce mandou mensagem ainda.")
        if sub == "ia_on":
            linhas.append("\n* todos — ver todos os grupos")
        linhas.append("0. Voltar | 'sair' fecha")
        return "\n".join(linhas)
    if sub == "tts":
        voz_atual = db.get_tts_voice()
        return (
            "*Config > Voz (TTS)*\n"
            f"Voz padrao atual: {voz_atual}\n"
            "1. francisca\n"
            "2. antonio\n"
            "3. thalita\n"
            "4. duarte\n"
            "5. raquel\n"
            "6. google\n"
            "0. Voltar | 'sair' fecha"
        )
    if sub == "grupos":
        ad_global = "Ligado" if antidelete_grupos_global else "Desligado"
        ad_local = "Ligado" if (is_group and chat.User in antidelete_grupos_ativos) else "Desligado"
        al_local = "Ligado" if (is_group and chat.User in antilink_grupos) else "Desligado"
        return (
            "*Config > Anti-Delete e Grupos*\n"
            f"1. Anti-delete global em grupos (atual: {ad_global})\n"
            f"2. Anti-delete neste grupo (atual: {ad_local})\n"
            f"3. Anti-link neste grupo (atual: {al_local})\n"
            "0. Voltar | 'sair' fecha"
        )
    if sub == "users":
        return (
            "*Config > Usuarios e Bloqueios*\n"
            "1. Listar autorizados e creditos\n"
            "2. Listar bloqueados\n"
            "3 <numero> [qtd]. Autorizar usuario\n"
            "4 <numero>. Remover autorizacao\n"
            "5 <numero>. Bloquear usuario\n"
            "6 <numero>. Desbloquear usuario\n"
            "0. Voltar | 'sair' fecha"
        )
    estado_bot = "Pausado" if bot_pausado else "Ativo"
    return (
        "*Configuracoes Globais*\n"
        f"1. Bot e Sistema ({estado_bot})\n"
        "2. IA e Estilo\n"
        f"3. Voz TTS ({db.get_tts_voice()})\n"
        "4. Anti-Delete e Grupos\n"
        "5. Usuarios e Bloqueios\n"
        "Envie o numero ou 'sair' para fechar."
    )

def _executar_config_menu(c: NewClient, message: MessageEv, chat, chat_clean, is_group: bool, texto_mensagem: str, texto_lower: str) -> bool:
    global bot_pausado, antidelete_grupos_global
    agora = time.time()
    with config_menu_lock:
        st = config_menu_state.get(chat.User)
        if not st or agora > st.get("expires_at", 0):
            config_menu_state.pop(chat.User, None)
            return False
        sub = st.get("menu", "main")

    if texto_lower in ["sair", "fechar", "cancelar"]:
        with config_menu_lock:
            config_menu_state.pop(chat.User, None)
        c.reply_message("Menu de configuracoes fechado.", message, to=chat_clean)
        return True

    partes = texto_mensagem.split(None, 1)
    opc = partes[0].strip().lower()
    resto = partes[1].strip() if len(partes) > 1 else ""
    if sub not in ("ia_start", "ia_start_all", "ia_on", "ia_on_all", "ia_preset") and opc not in ["0", "1", "2", "3", "4", "5", "6"]:
        return False

    def _renovar(novo_sub: str):
        with config_menu_lock:
            config_menu_state[chat.User] = {"menu": novo_sub, "expires_at": time.time() + 180}

    if opc == "0":
        if sub in ("ia_start_all", "ia_on_all"):
            destino_voltar = "ia_start" if sub == "ia_start_all" else "ia_on"
        elif sub in ("ia_start", "ia_on", "ia_preset"):
            destino_voltar = "ia"
        else:
            destino_voltar = "main"
        _renovar(destino_voltar)
        c.reply_message(_render_config_menu(destino_voltar, chat, is_group, c), message, to=chat_clean)
        return True

    if sub == "main":
        mapa = {"1": "bot", "2": "ia", "3": "tts", "4": "grupos", "5": "users"}
        if opc in mapa:
            _renovar(mapa[opc])
            c.reply_message(_render_config_menu(mapa[opc], chat, is_group, c), message, to=chat_clean)
            return True
        return False

    _renovar(sub)
    if sub == "bot":
        if opc == "1":
            bot_pausado = not bot_pausado
            db.set_bot_paused(bot_pausado)
            c.reply_message(f"Bot {'pausado' if bot_pausado else 'retomado'} para outros usuarios.", message, to=chat_clean)
        elif opc == "2":
            uptime_str = formatar_uptime(time.time() - bot_start_time)
            c.reply_message(
                f"Uptime: {uptime_str}\nCache mensagens: {len(message_cache)}\nAutorizados: {len(db.list_authorized())}",
                message,
                to=chat_clean,
            )
        elif opc == "3":
            with msg_cache_lock:
                itens_limpar = list(message_cache.values())
                message_cache.clear()
            for item in itens_limpar:
                if item and item.get("media_path") and os.path.exists(item["media_path"]):
                    try:
                        os.remove(item["media_path"])
                    except Exception:
                        pass
            c.reply_message("Cache limpo.", message, to=chat_clean)
        elif opc == "4":
            c.reply_message("Reiniciando bot mantendo a sessao...", message, to=chat_clean)
            threading.Timer(1.0, reiniciar_mantendo_sessao).start()
        return True

    if sub == "ia":
        if opc == "1":
            atual = db.get_ia_personality()
            c.reply_message(f"Personalidade atual:\n{atual}" if atual else "Personalidade no modo padrao.", message, to=chat_clean)
        elif opc == "2":
            if not resto:
                c.reply_message("Uso: 2 <texto da personalidade> (ou 2 reset)", message, to=chat_clean)
            elif resto.lower() in ["reset", "padrao", "normal", "limpar"]:
                db.set_ia_personality("")
                c.reply_message("Personalidade voltou ao modo padrao.", message, to=chat_clean)
            else:
                db.set_ia_personality(resto)
                c.reply_message(f"Personalidade atualizada para:\n{resto}", message, to=chat_clean)
        elif opc == "3":
            if resto.lower() in ["limpar", "reset", "zerar"]:
                db.clear_owner_style_samples()
                c.reply_message("Amostras de estilo zeradas.", message, to=chat_clean)
            else:
                am = db.get_owner_style_samples()
                preview = "\n".join(f"- {a}" for a in am[-8:]) if am else "(nenhuma ainda)"
                c.reply_message(f"Amostras salvas: {len(am)}\nUltimas:\n{preview}\n\nEnvie '3 limpar' para zerar.", message, to=chat_clean)
        elif opc == "4":
            _renovar("ia_start")
            c.reply_message(_render_config_menu("ia_start", chat, is_group, c), message, to=chat_clean)
        elif opc == "5":
            _renovar("ia_on")
            c.reply_message(_render_config_menu("ia_on", chat, is_group, c), message, to=chat_clean)
        elif opc == "6":
            _renovar("ia_preset")
            c.reply_message(_render_config_menu("ia_preset", chat, is_group, c), message, to=chat_clean)
        return True

    if sub == "ia_preset":
        chaves_presets = list(IA_PRESETS.keys())
        if opc == "1":
            db.set_ia_preset("")
            c.reply_message("Sotaque/estilo voltou ao padrao (sem sotaque extra).", message, to=chat_clean)
            return True
        if opc.isdigit():
            idx = int(opc) - 2
            if 0 <= idx < len(chaves_presets):
                chave_esc = chaves_presets[idx]
                db.set_ia_preset(chave_esc)
                c.reply_message(f"Sotaque/estilo alterado para: {_nome_ia_preset(chave_esc)}", message, to=chat_clean)
                return True
            c.reply_message("Opcao invalida. Envie o numero da lista ou um estilo personalizado.", message, to=chat_clean)
            return True
        novo_preset = _resolver_ia_preset(texto_mensagem)
        db.set_ia_preset(novo_preset)
        c.reply_message(
            f"Sotaque/estilo alterado para: {_nome_ia_preset(novo_preset)}" if novo_preset else "Sotaque/estilo voltou ao padrao.",
            message,
            to=chat_clean,
        )
        return True

    if sub in ("ia_start", "ia_start_all"):
        if opc in ["*", "todos", "all"] or (opc == "*" and resto.lower() in ["todos", "all"]):
            _renovar("ia_start_all")
            c.reply_message(_render_config_menu("ia_start_all", chat, is_group, c), message, to=chat_clean)
            return True

        def _desligar_chaves(chaves_base: list[str]) -> bool:
            alvo_set = set(chaves_base)
            with ia_lock:
                for ck in list(alvo_set):
                    cfg_ck = ia_chats_ativos.get(ck)
                    if isinstance(cfg_ck, dict):
                        for al in cfg_ck.get("aliases", []):
                            alvo_set.add(al)
                desligou = False
                for ck in alvo_set:
                    if ia_chats_ativos.pop(ck, None) is not None:
                        desligou = True
                    ia_chat_history.pop(ck, None)
            for ck in alvo_set:
                db.remove_ia_chat(ck)
            return desligou

        if opc == "off" and resto:
            if resto.lower() in ["tudo", "all", "todos"]:
                with ia_lock:
                    todas = list(ia_chats_ativos.keys())
                _desligar_chaves(todas)
                c.reply_message("Todas as IAs automaticas foram desativadas.\n\n" + _render_config_menu(sub, chat, is_group, c), message, to=chat_clean)
                return True
            if resto.isdigit() and 1 <= int(resto) <= len(config_grupos_cache):
                gid, gname, is_grp_item = config_grupos_cache[int(resto) - 1]
                chaves_alvo = [gid] if is_grp_item else (sorted(list(_variantes_br_numero(gid))) or [gid])
                _desligar_chaves(chaves_alvo)
                c.reply_message(f".iastart desativado em {gname}.\n\n" + _render_config_menu(sub, chat, is_group, c), message, to=chat_clean)
                return True
            dig = re.sub(r"\D", "", resto)
            chaves_rem = sorted(list(_variantes_br_numero(dig))) if dig else [resto]
            _desligar_chaves(chaves_rem)
            c.reply_message(_render_config_menu(sub, chat, is_group, c), message, to=chat_clean)
            return True

        if opc.isdigit():
            val = int(opc)
            if 1 <= val <= len(config_grupos_cache):
                gid, gname, is_grp_item = config_grupos_cache[val - 1]
                chaves_alvo = [gid] if is_grp_item else (sorted(list(_variantes_br_numero(gid))) or [gid])
                quer_desligar = resto.lower() in ["off", "desligar", "desativar", "parar", "stop"]
                with ia_lock:
                    ja_ativo = any(ck in ia_chats_ativos for ck in chaves_alvo)
                if quer_desligar or (ja_ativo and not resto):
                    _desligar_chaves(chaves_alvo)
                    ativou = False
                else:
                    with ia_lock:
                        for ck in chaves_alvo:
                            ia_chats_ativos[ck] = {"instruction": resto, "target": ""}
                            ia_chat_history[ck] = deque(maxlen=28)
                    for ck in chaves_alvo:
                        db.set_ia_chat(ck, resto, "")
                    ativou = True
                c.reply_message(
                    f".iastart {'ativado' if ativou else 'desativado'} em {gname}.\n\n" + _render_config_menu(sub, chat, is_group, c),
                    message,
                    to=chat_clean,
                )
                return True
            dig = re.sub(r"\D", "", opc)
            if 10 <= len(dig) <= 15:
                if resto.lower() in ["off", "desligar", "desativar", "parar", "stop"]:
                    _desligar_chaves(sorted(list(_variantes_br_numero(dig))) or [dig])
                    c.reply_message(f".iastart desativado para +{dig}.\n\n" + _render_config_menu(sub, chat, is_group, c), message, to=chat_clean)
                    return True
                chaves_sal = sorted(list(_variantes_br_numero(dig))) or [dig]
                with ia_lock:
                    for ck in chaves_sal:
                        ia_chats_ativos[ck] = {"instruction": resto, "target": ""}
                        ia_chat_history[ck] = deque(maxlen=28)
                for ck in chaves_sal:
                    db.set_ia_chat(ck, resto, "")
                c.reply_message(
                    f".iastart ativado para +{dig}.\n\n" + _render_config_menu(sub, chat, is_group, c),
                    message,
                    to=chat_clean,
                )
                return True
        return False

    if sub in ("ia_on", "ia_on_all"):
        if opc in ["*", "todos", "all"] or (opc == "*" and resto.lower() in ["todos", "all"]):
            _renovar("ia_on_all")
            c.reply_message(_render_config_menu("ia_on_all", chat, is_group, c), message, to=chat_clean)
            return True
        if opc.isdigit():
            val = int(opc)
            if 1 <= val <= len(config_grupos_cache):
                gid, gname, _ = config_grupos_cache[val - 1]
                with ia_lock:
                    if gid in ia_grupos_liberados:
                        ia_grupos_liberados.discard(gid)
                        estado = False
                    else:
                        ia_grupos_liberados.add(gid)
                        estado = True
                db.set_ia_allowed_group(gid, estado)
                c.reply_message(
                    f".ia {'liberado' if estado else 'bloqueado'} em {gname}.\n\n" + _render_config_menu(sub, chat, is_group, c),
                    message,
                    to=chat_clean,
                )
                return True
        return False

    if sub == "tts":
        vozes_mapa = {"1": "francisca", "2": "antonio", "3": "thalita", "4": "duarte", "5": "raquel", "6": "google"}
        if opc in vozes_mapa:
            db.set_tts_voice(vozes_mapa[opc])
            c.reply_message(f"Voz padrao do .tts alterada para: {vozes_mapa[opc]}", message, to=chat_clean)
            return True
        return False

    if sub == "grupos":
        if opc == "1":
            antidelete_grupos_global = not antidelete_grupos_global
            db.save_antidelete_config(antidelete_grupos_global, antidelete_grupos_ativos)
            c.reply_message(f"Anti-delete global em grupos: {'Ligado' if antidelete_grupos_global else 'Desligado'}.", message, to=chat_clean)
        elif opc == "2":
            if not is_group:
                c.reply_message("Use dentro de um grupo.", message, to=chat_clean)
            else:
                if chat.User in antidelete_grupos_ativos:
                    antidelete_grupos_ativos.discard(chat.User)
                    est = False
                else:
                    antidelete_grupos_ativos.add(chat.User)
                    est = True
                db.save_antidelete_config(antidelete_grupos_global, antidelete_grupos_ativos)
                c.reply_message(f"Anti-delete neste grupo: {'Ligado' if est else 'Desligado'}.", message, to=chat_clean)
        elif opc == "3":
            if not is_group:
                c.reply_message("Use dentro de um grupo.", message, to=chat_clean)
            else:
                with antilink_lock:
                    if chat.User in antilink_grupos:
                        antilink_grupos.discard(chat.User)
                        est = False
                    else:
                        antilink_grupos.add(chat.User)
                        est = True
                db.set_antilink_group(chat.User, est)
                c.reply_message(f"Anti-link neste grupo: {'Ligado' if est else 'Desligado'}.", message, to=chat_clean)
        return True

    if sub == "users":
        if opc == "1":
            aut = db.list_authorized()
            txt = "\n".join(f"- +{u}: {q}" for u, q in aut.items()) if aut else "Nenhum usuario autorizado."
            c.reply_message(f"Autorizados:\n{txt}", message, to=chat_clean)
        elif opc == "2":
            blk = db.list_blocked()
            txt = "\n".join(f"- +{b}" for b in blk) if blk else "Nenhum bloqueado."
            c.reply_message(f"Bloqueados:\n{txt}", message, to=chat_clean)
        elif opc in ["3", "4", "5", "6"]:
            toks = resto.split()
            num = re.sub(r"\D", "", toks[0]) if toks else ""
            if not num:
                c.reply_message(f"Informe o numero apos {opc} (ex: {opc} 5511999999999).", message, to=chat_clean)
                return True
            if opc == "3":
                qtd = int(toks[1]) if len(toks) > 1 and toks[1].isdigit() else 2
                db.add_authorization(num, qtd)
                c.reply_message(f"+{num} autorizado com {qtd} credito(s).", message, to=chat_clean)
            elif opc == "4":
                db.remove_authorization(num)
                c.reply_message(f"Autorizacao de +{num} removida.", message, to=chat_clean)
            elif opc == "5":
                db.block_user(num)
                c.reply_message(f"+{num} bloqueado.", message, to=chat_clean)
            elif opc == "6":
                for v in _variantes_br_numero(num):
                    db.unblock_user(v)
                c.reply_message(f"+{num} desbloqueado.", message, to=chat_clean)
        return True

    return False

def _disparar_ia_auto(c: NewClient, ia_key: str, message: MessageEv, chat_clean, instrucao_chat: str):
    with ia_lock:
        ia_auto_timers.pop(ia_key, None)
        if ia_key not in ia_chats_ativos:
            return
        hist_copia = list(ia_chat_history.get(ia_key) or [])
    if not hist_copia or hist_copia[-1].get("role") == "model":
        return

    pers_base = instrucao_chat or db.get_ia_personality()
    regra_auto = (
        "Analise o assunto completo da conversa (inclusive papos paralelos) antes de responder e seja pertinente ao tema. "
        "Se as mensagens forem claramente um papo paralelo entre outras pessoas que nao envolve voce nem pede sua resposta, responda APENAS '[IGNORAR]'. "
        "So comece sua resposta com '[CITAR] ' quando precisar responder diretamente a uma mensagem ou pessoa especifica (ex: em grupo com varios assuntos); "
        "no papo normal, responda direto sem '[CITAR]'."
    )
    instr_final = f"{pers_base}\n{regra_auto}".strip() if pers_base else regra_auto
    ok_ia, resp_auto = chamar_gemini(hist_copia, custom_instruction=instr_final)
    if not ok_ia:
        print(f"[IA Auto] Falha ao gerar resposta em {ia_key}: {resp_auto}")
        return

    deve_citar = False
    resp_limpa = resp_auto.strip()
    if resp_limpa.upper().startswith("[IGNORAR]"):
        return
    if resp_limpa.upper().startswith("[CITAR]"):
        deve_citar = True
        resp_limpa = resp_limpa[7:].strip()
    if not resp_limpa:
        return

    with ia_lock:
        if ia_key in ia_chat_history:
            ia_chat_history[ia_key].append({
                "role": "model",
                "parts": [{"text": resp_limpa}],
            })
    try:
        if deve_citar:
            c.reply_message(resp_limpa, message, to=chat_clean)
        else:
            c.send_message(chat_clean, resp_limpa)
    except Exception as err:
        print(f"[IA Auto] Erro ao responder: {err}")

@client.event(ConnectedEv)
def on_connected(c: NewClient, _: ConnectedEv):
    global owner_jid, owner_number
    try:
        me = c.get_me()
        owner_number = me.JID.User
        owner_jid = build_jid(owner_number, "s.whatsapp.net")
        print("\n========================================")
        print(f"Conectado como: {me.PushName} ({owner_number})")
        print("Monitoramento (Anti-delete / Anti-edit): Ativo no privado | Use .antidelete para grupos")
        print("Terminal: digite 'restart' para reiniciar ou 'sair' para desligar e apagar sessao.")
        print("WhatsApp: envie .restart para reiniciar ou .desligar para fechar e apagar sessao.")
        print("========================================\n")
    except Exception as e:
        print(f"Conectado. Erro ao ler dados: {e}")

@client.event(MessageEv)
def on_message(c: NewClient, message: MessageEv):
    _msg_executor.submit(_processar_mensagem_seguro, c, message)

def _processar_mensagem_seguro(c: NewClient, message: MessageEv):
    try:
        _processar_mensagem(c, message)
    except Exception as err:
        print(f"[on_message] Erro inesperado: {err}")

def _processar_mensagem(c: NewClient, message: MessageEv):
    global owner_jid, owner_number, antidelete_grupos_global, bot_pausado

    msg_info = message.Info
    msg_id = msg_info.ID
    src = msg_info.MessageSource
    chat = src.Chat
    sender = src.Sender

    if chat.Server in ["newsletter", "broadcast"] or sender.Server in ["newsletter", "broadcast"]:
        return

    chat_clean = JIDToNonAD(chat)
    is_group = src.IsGroup

    sender_number = sender.User
    if sender.Server == "lid" and has_field(src, "SenderAlt") and src.SenderAlt.User:
        sender_number = src.SenderAlt.User

    is_from_me = bool(src.IsFromMe) or bool(
        owner_number and sender_number == owner_number and sender.Server == "s.whatsapp.net"
    )

    raw_msg = desempacotar_mensagem(message.Message)
    if not raw_msg:
        return

    monitorar_conversa = (not is_group) or antidelete_grupos_global or (chat.User in antidelete_grupos_ativos)

    if has_field(raw_msg, "protocolMessage"):
        if not monitorar_conversa:
            return

        protocol_msg = raw_msg.protocolMessage
        dest = owner_jid if owner_jid else chat_clean

        if protocol_msg.type == 0 and has_field(protocol_msg, "key") and protocol_msg.key.ID:
            revoked_id = protocol_msg.key.ID
            if revoked_id in message_cache:
                deleted_info = message_cache[revoked_id]
                author = deleted_info["sender_number"]
                pushname = deleted_info.get("pushname", "")
                where = deleted_info["chat_name"]
                content = deleted_info["text"]
                media_path = deleted_info.get("media_path")

                autor_label = f"{pushname} (+{author})" if pushname else f"+{author}"
                print(f"[Anti-Delete] Mensagem apagada por {autor_label} em {where} resgatada do cache.")

                alerta = (
                    "Mensagem apagada detectada:\n"
                    f"De: {autor_label}\n"
                    f"Local: {where}\n"
                    f"Horario: {deleted_info['time']}\n"
                )
                if content:
                    alerta += f"Conteudo: {content}"

                try:
                    c.send_message(dest, alerta)

                    if media_path and os.path.exists(media_path):
                        c.send_message(dest, f"Midia apagada de {autor_label}:")
                        if media_path.endswith((".jpg", ".png")):
                            c.send_image(dest, media_path)
                        elif media_path.endswith(".mp4"):
                            c.send_video(dest, media_path)
                        elif media_path.endswith(".ogg"):
                            c.send_audio(dest, media_path, ptt=True)
                        elif media_path.endswith(".mp3"):
                            c.send_audio(dest, media_path)
                        elif media_path.endswith(".webp"):
                            c.send_sticker(dest, media_path, passthrough=True)
                        print(f"[Anti-Delete] Midia reenviada: {media_path}")
                except Exception as err:
                    print(f"[Anti-Delete] Erro ao enviar notificacao: {err}")
            else:
                print(f"[Anti-Delete] Mensagem apagada (ID {revoked_id}), mas nao estava no cache.")
            return

        if protocol_msg.type == 14 and has_field(protocol_msg, "key") and protocol_msg.key.ID:
            edited_id = protocol_msg.key.ID
            novo_texto = ""
            if has_field(protocol_msg, "editedMessage"):
                novo_texto = (extract_text(desempacotar_mensagem(protocol_msg.editedMessage)) or "").strip()

            if edited_id in message_cache and not is_from_me:
                orig_info = message_cache[edited_id]
                texto_antigo = orig_info.get("text", "")
                author = orig_info["sender_number"]
                pushname = orig_info.get("pushname", "")
                where = orig_info["chat_name"]

                if texto_antigo != novo_texto:
                    autor_label = f"{pushname} (+{author})" if pushname else f"+{author}"
                    print(f"[Anti-Edit] Mensagem editada por {autor_label} em {where}: '{texto_antigo}' -> '{novo_texto}'")

                    alerta_edit = (
                        "Mensagem editada detectada:\n"
                        f"De: {autor_label}\n"
                        f"Local: {where}\n"
                        f"Horario: {datetime.now().strftime('%H:%M:%S')}\n"
                        f"Antes: {texto_antigo}\n"
                        f"Depois: {novo_texto}"
                    )
                    try:
                        c.send_message(dest, alerta_edit)
                    except Exception as err:
                        print(f"[Anti-Edit] Erro ao enviar notificacao: {err}")

                    message_cache[edited_id]["text"] = novo_texto
            return

        return

    texto_mensagem = (extract_text(raw_msg) or "").strip()
    texto_lower = texto_mensagem.lower()

    if has_field(raw_msg, "stickerMessage") and has_field(raw_msg.stickerMessage, "audioMessage"):
        with audio_sticker_lock:
            audio_sticker_cache[msg_id] = raw_msg
            if len(audio_sticker_cache) > 300:
                audio_sticker_cache.pop(next(iter(audio_sticker_cache)), None)

    if bot_pausado and not is_from_me:
        return

    chaves_silencio_grupo = [f"{chat.User}:{sender_number}", f"{chat.User}:{sender.User}", sender_number, sender.User]
    if is_group and not is_from_me and db.is_silenced(chaves_silencio_grupo):
        try:
            sender_clean = JIDToNonAD(sender)
            c.revoke_message(chat, sender_clean, msg_id)
            mention_jid = f"{sender_clean.User}@{sender_clean.Server}"
            msg_silencio = wa_pb.Message(
                extendedTextMessage=wa_pb.ExtendedTextMessage(
                    text=f"Mensagem removida automaticamente, @{sender_clean.User}.",
                    contextInfo=wa_pb.ContextInfo(mentionedJID=[mention_jid]),
                )
            )
            c.send_message(chat_clean, msg_silencio)
        except Exception as err:
            print(f"[Silence] Erro ao apagar mensagem de +{sender_number}: {err}")
        return

    if is_group and not is_from_me:
        chaves_mute = [f"{chat.User}:{sender_number}", f"{chat.User}:{sender.User}"]
        agora_ts = time.time()
        esta_mutado = False
        with muted_lock:
            for km in chaves_mute:
                exp = muted_users.get(km)
                if exp is not None:
                    if agora_ts < exp:
                        esta_mutado = True
                        break
                    muted_users.pop(km, None)
        if esta_mutado:
            try:
                c.revoke_message(chat, JIDToNonAD(sender), msg_id)
            except Exception as err:
                print(f"[Mute] Erro ao apagar mensagem de +{sender_number}: {err}")
            return

    if is_group and not is_from_me and texto_lower and "chat.whatsapp.com/" in texto_lower:
        with antilink_lock:
            antilink_ativo = chat.User in antilink_grupos
        if antilink_ativo and not eh_admin_do_grupo(c, chat, sender_number, sender.User):
            try:
                c.revoke_message(chat, JIDToNonAD(sender), msg_id)
                c.send_message(chat_clean, "Links de outros grupos nao sao permitidos aqui.")
            except Exception as err:
                print(f"[Anti-Link] Erro ao apagar link de +{sender_number}: {err}")
            return

    comandos_adm = (
        ".antidelete",
        ".stopantidelete",
        ".ver",
        ".view",
        ".save",
        ".lista",
        ".list",
        ".status",
        ".info",
        ".limpar",
        ".clearcache",
        ".bloquear",
        ".block",
        ".desbloquear",
        ".unblock",
        ".bloqueados",
        ".listabloqueados",
        ".sudo",
        ".unsudo",
        ".nosudo",
        ".removersudo",
        ".logs",
        ".todos",
        ".tagall",
        ".iastart",
        ".iastop",
        ".iapersonalidade",
        ".iasotaque",
        ".sotaque",
        ".iaon",
        ".iaoff",
        ".ialista",
        ".iastatus",
        ".ttsvoz",
        ".dev",
        ".agy",
        ".config",
        ".configurar",
        ".painel",
        ".pausar",
        ".pause",
        ".despausar",
        ".continuar",
        ".resume",
        ".encerrar",
        ".desligar",
        ".stop",
        ".shutdown",
        ".restart",
        ".reiniciar",
        ".authorize",
        ".autorizar",
        ".remover",
        ".remove",
        ".unauthorize",
    )

    if not is_from_me and any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in comandos_adm):
        print(f"[Seguranca] Tentativa bloqueada de comando admin por +{sender_number}: {texto_mensagem}")
        return

    chaves_remetente = [sender_number, sender.User]
    if not is_group:
        chaves_remetente.append(chat.User)
        if has_field(src, "RecipientAlt") and src.RecipientAlt.User:
            chaves_remetente.append(src.RecipientAlt.User)
    chaves_chat_ia = _chaves_chat_ia(src, chat, is_group, sender_number, sender.User)

    if monitorar_conversa and texto_mensagem and not texto_lower.startswith("."):
        autor_hist = "Voce" if is_from_me else ((msg_info.Pushname or "").strip() or f"+{sender_number}")
        linha_hist = f"[{datetime.now().strftime('%H:%M')}] {autor_hist}: {texto_mensagem[:350]}"
        with ia_lock:
            hist_key = next((ck for ck in chaves_chat_ia if ck in chat_recent_messages), None)
            if hist_key is None and chaves_chat_ia:
                hist_key = chaves_chat_ia[0]
                if len(chat_recent_messages) >= 80:
                    chat_recent_messages.pop(next(iter(chat_recent_messages)), None)
                chat_recent_messages[hist_key] = deque(maxlen=40)
            if hist_key is not None:
                chat_recent_messages[hist_key].append(linha_hist)

    ia_key_match, _ = _obter_cfg_ia(chaves_chat_ia)
    remetente_bloqueado = False
    if not is_from_me and (texto_lower.startswith(".") or bool(GATILHOS) or (ia_key_match is not None)):
        remetente_bloqueado = usuario_esta_bloqueado(c, chat, is_group, chaves_remetente)
    if remetente_bloqueado and texto_lower.startswith("."):
        return

    if not is_from_me and texto_lower.startswith("."):
        cmd_base = texto_lower.split()[0]
        user_spam_id = sender_number or sender.User
        chave_spam = (user_spam_id, cmd_base)
        agora_spam = time.time()
        bloqueou_agora = False
        with spam_lock:
            hist = spam_cmd_history.get(chave_spam)
            if hist is None:
                hist = deque()
                spam_cmd_history[chave_spam] = hist
            while hist and (agora_spam - hist[0]) > 6.0:
                hist.popleft()
            hist.append(agora_spam)

            hist_global = spam_global_history.get(user_spam_id)
            if hist_global is None:
                hist_global = deque()
                spam_global_history[user_spam_id] = hist_global
            while hist_global and (agora_spam - hist_global[0]) > 6.0:
                hist_global.popleft()
            hist_global.append(agora_spam)

            if len(hist) > 3 or len(hist_global) > 5:
                bloqueou_agora = True
                spam_cmd_history.pop(chave_spam, None)
                spam_global_history.pop(user_spam_id, None)
        if bloqueou_agora:
            for k_blk in set(chaves_remetente):
                if k_blk:
                    db.block_user(k_blk)
            print(f"[Anti-Spam] Usuario +{sender_number} bloqueado automaticamente por spam ({cmd_base})")
            try:
                c.reply_message("Voce foi bloqueado automaticamente por spam de comandos.", message, to=chat_clean)
            except Exception:
                pass
            return

    if is_from_me:
        eh_proprio_chat = (not is_group) and (
            (owner_number and chat.User == owner_number)
            or (chat.Server == "lid" and chat.User == sender.User)
        )
        if not eh_proprio_chat and chat.User:
            if is_group:
                nome_rec = _obter_nome_grupo_cache(c, chat) or chat.User
                db.record_owner_recent_chat(chat.User, nome_rec, True)
            else:
                id_priv_rec = (src.RecipientAlt.User if has_field(src, "RecipientAlt") and src.RecipientAlt.User else chat.User)
                db.record_owner_recent_chat(id_priv_rec, _nome_legivel_chat(c, id_priv_rec), False)

        if texto_lower in [".config", ".configurar", ".painel"]:
            with config_menu_lock:
                config_menu_state[chat.User] = {"menu": "main", "expires_at": time.time() + 180}
            c.reply_message(_render_config_menu("main", chat, is_group), message, to=chat_clean)
            return

        if texto_mensagem and not texto_lower.startswith("."):
            if _executar_config_menu(c, message, chat, chat_clean, is_group, texto_mensagem, texto_lower):
                return
            frase_gatilho = _normalizar_frase_gatilho(texto_mensagem)
            hist_key_owner = ia_key_match or chat.User
            if frase_gatilho in ("to te entendendo", "estou te entendendo"):
                chaves_ativar = [chat.User] if is_group else (_chaves_chat_ia(src, chat, False, "", "") or [chat.User])
                agora_gat = time.time()
                disparar_agora = False
                instrucao_gat = ""
                with ia_lock:
                    for ck_g in chaves_ativar:
                        ia_manual_mute.discard(ck_g)
                    if ia_key_match is None:
                        for ck_g in chaves_ativar:
                            ia_chats_ativos[ck_g] = {"instruction": "", "target": "", "aliases": chaves_ativar}
                        hist_key_owner = chaves_ativar[0]
                    else:
                        cfg_gat = ia_chats_ativos.get(ia_key_match, {})
                        instrucao_gat = cfg_gat.get("instruction", "") if isinstance(cfg_gat, dict) else str(cfg_gat or "")
                        ia_manual_mute.discard(ia_key_match)
                    ia_window_until[hist_key_owner] = agora_gat + IA_WINDOW_SECONDS
                    t_old_g = ia_auto_timers.pop(hist_key_owner, None)
                    if t_old_g:
                        t_old_g.cancel()
                    hist_atual_g = ia_chat_history.get(hist_key_owner) or ia_chat_history.get(chat.User)
                    if hist_atual_g and hist_atual_g[-1].get("role") == "user":
                        if hist_key_owner not in ia_chat_history and chat.User in ia_chat_history:
                            ia_chat_history[hist_key_owner] = ia_chat_history[chat.User]
                        disparar_agora = True
                        t_handoff = threading.Timer(0.4, _disparar_ia_auto, args=(c, hist_key_owner, message, chat_clean, instrucao_gat))
                        t_handoff.daemon = True
                        ia_auto_timers[hist_key_owner] = t_handoff
                        t_handoff.start()
                if ia_key_match is None:
                    for ck_g in chaves_ativar:
                        db.set_ia_chat(ck_g, "", "", aliases=chaves_ativar)
                print(f"[IA Auto] Assumindo conversa via 'to te entendendo' em {hist_key_owner} (disparo_imediato={disparar_agora})")
                return
            if frase_gatilho in ("nao to te entendendo", "nao estou te entendendo"):
                with ia_lock:
                    for ck_g in set(chaves_chat_ia) | ({ia_key_match} if ia_key_match else set()):
                        ia_manual_mute.add(ck_g)
                        ia_window_until.pop(ck_g, None)
                        t_old_g = ia_auto_timers.pop(ck_g, None)
                        if t_old_g:
                            t_old_g.cancel()
                print(f"[IA Auto] Silenciado via 'nao to te entendendo' em {chat.User}")
                return

            with ia_lock:
                if ia_key_match is not None:
                    timer_pendente = ia_auto_timers.pop(ia_key_match, None)
                    if timer_pendente:
                        timer_pendente.cancel()
                    if ia_key_match not in ia_manual_mute:
                        ia_window_until[ia_key_match] = time.time() + IA_WINDOW_SECONDS
                if hist_key_owner not in ia_chat_history:
                    if len(ia_chat_history) >= 50:
                        ia_chat_history.pop(next(iter(ia_chat_history)), None)
                    ia_chat_history[hist_key_owner] = deque(maxlen=28)
                ia_chat_history[hist_key_owner].append({
                    "role": "model",
                    "parts": [{"text": texto_mensagem[:500]}],
                })
            if (
                "http" not in texto_lower
                and not texto_mensagem.startswith(("Mensagem apagada", "Mensagem editada", "Lembrete:", "[Anti-Delete]", "[Anti-Edit]"))
                and 4 <= len(texto_mensagem) <= 180
            ):
                db.add_owner_style_sample(texto_mensagem)

        if texto_lower == ".antidelete":
            if is_group:
                antidelete_grupos_ativos.add(chat.User)
                db.save_antidelete_config(antidelete_grupos_global, antidelete_grupos_ativos)
                print(f"[Anti-Delete] Ativado e salvo para o grupo {chat.User}")
                c.reply_message("Anti-delete ativado e salvo neste grupo.", message, to=chat_clean)
            else:
                antidelete_grupos_global = True
                db.save_antidelete_config(antidelete_grupos_global, antidelete_grupos_ativos)
                print("[Anti-Delete] Ativado e salvo para todos os grupos.")
                c.reply_message("Anti-delete ativado e salvo para todos os grupos.", message, to=chat_clean)
            return

        if texto_lower == ".stopantidelete":
            if is_group:
                antidelete_grupos_ativos.discard(chat.User)
                db.save_antidelete_config(antidelete_grupos_global, antidelete_grupos_ativos)
                print(f"[Anti-Delete] Desativado e salvo para o grupo {chat.User}")
                c.reply_message("Anti-delete desativado neste grupo.", message, to=chat_clean)
            else:
                antidelete_grupos_global = False
                antidelete_grupos_ativos.clear()
                db.save_antidelete_config(antidelete_grupos_global, antidelete_grupos_ativos)
                print("[Anti-Delete] Desativado e salvo em todos os grupos.")
                c.reply_message("Anti-delete desativado em todos os grupos.", message, to=chat_clean)
            return

        if texto_lower in [".ver", ".view", ".save"]:
            quoted_msg, ctx = obter_mensagem_citada(raw_msg)
            if not quoted_msg:
                c.reply_message("Responda a uma foto, video ou audio com .view", message, to=chat_clean)
                return

            dest = owner_jid if owner_jid else chat_clean

            if ctx and ctx.stanzaID and ctx.stanzaID in message_cache:
                cached_media = message_cache[ctx.stanzaID].get("media_path")
                if cached_media and os.path.exists(cached_media):
                    c.send_message(dest, "Midia resgatada do cache com .view:")
                    if cached_media.endswith((".jpg", ".png")):
                        c.send_image(dest, cached_media)
                    elif cached_media.endswith(".mp4"):
                        c.send_video(dest, cached_media)
                    elif cached_media.endswith(".ogg"):
                        c.send_audio(dest, cached_media, ptt=True)
                    elif cached_media.endswith(".mp3"):
                        c.send_audio(dest, cached_media)
                    elif cached_media.endswith(".webp"):
                        c.send_sticker(dest, cached_media, passthrough=True)
                    return

            ext = None
            media_obj = None
            if has_field(quoted_msg, "imageMessage"):
                ext = ".jpg"
                media_obj = quoted_msg.imageMessage
            elif has_field(quoted_msg, "videoMessage"):
                ext = ".mp4"
                media_obj = quoted_msg.videoMessage
            elif has_field(quoted_msg, "audioMessage"):
                ext = ".ogg"
                media_obj = quoted_msg.audioMessage
            elif has_field(quoted_msg, "stickerMessage"):
                ext = ".webp"
                media_obj = quoted_msg.stickerMessage

            if not ext or not media_obj:
                c.reply_message("A mensagem respondida nao contem foto, video, audio ou figurinha.", message, to=chat_clean)
                return

            has_url = bool(getattr(media_obj, "URL", "") or getattr(media_obj, "directPath", ""))
            if not has_url:
                c.reply_message("Nao ha arquivo disponivel para baixar nesta mensagem.", message, to=chat_clean)
                return

            temp_ver = os.path.join(TEMP_DIR, f"ver_{msg_id}{ext}")
            try:
                c.download_any(quoted_msg, temp_ver)
                if os.path.exists(temp_ver):
                    c.send_message(dest, "Midia resgatada com .view:")
                    if ext == ".jpg":
                        c.send_image(dest, temp_ver)
                    elif ext == ".mp4":
                        c.send_video(dest, temp_ver)
                    elif ext == ".ogg":
                        c.send_audio(dest, temp_ver, ptt=True)
                    elif ext == ".webp":
                        c.send_sticker(dest, temp_ver, passthrough=True)
            except Exception as e:
                print(f"Erro no comando .ver: {e}")
                c.reply_message("Nao foi possivel baixar a midia marcada.", message, to=chat_clean)
            finally:
                if os.path.exists(temp_ver):
                    try:
                        os.remove(temp_ver)
                    except Exception:
                        pass
            return

        if texto_lower in [".status", ".info"]:
            uptime = formatar_uptime(time.time() - bot_start_time)
            qtd_cache = len(message_cache)
            qtd_autorizados = len(db.list_authorized())
            if antidelete_grupos_global:
                status_grupos = "Ativo (todos os grupos)"
            elif antidelete_grupos_ativos:
                status_grupos = f"Ativo ({len(antidelete_grupos_ativos)} grupo(s))"
            else:
                status_grupos = "Desativado"

            resumo = (
                "Status do bot:\n"
                f"- Estado: {'Pausado (.resume para voltar)' if bot_pausado else 'Ativo'}\n"
                f"- Tempo ligado: {uptime}\n"
                f"- Mensagens no cache: {qtd_cache}/1000\n"
                f"- Anti-delete em grupos: {status_grupos}\n"
                f"- Usuarios autorizados: {qtd_autorizados}\n"
                f"- Usuarios bloqueados: {len(db.list_blocked())}"
            )
            c.reply_message(resumo, message, to=chat_clean)
            return

        if texto_lower in [".limpar", ".clearcache"]:
            qtd_msgs = len(message_cache)
            message_cache.clear()
            bytes_removidos = 0
            arqs_removidos = 0
            if os.path.exists(TEMP_DIR):
                for nome in os.listdir(TEMP_DIR):
                    caminho = os.path.join(TEMP_DIR, nome)
                    if os.path.isfile(caminho):
                        try:
                            bytes_removidos += os.path.getsize(caminho)
                            os.remove(caminho)
                            arqs_removidos += 1
                        except Exception:
                            pass
            mb = bytes_removidos / (1024 * 1024)
            c.reply_message(
                f"Cache limpo: {qtd_msgs} mensagem(ns) e {arqs_removidos} arquivo(s) temporario(s) ({mb:.2f} MB) removidos.",
                message,
                to=chat_clean,
            )
            return

        if texto_lower == ".logs":
            dest = owner_jid if owner_jid else chat_clean
            if not os.path.exists("bot.log"):
                c.send_message(dest, "Arquivo bot.log ainda nao existe.")
                return
            try:
                with open("bot.log", "r", encoding="utf-8", errors="ignore") as f:
                    ultimas = f.readlines()[-20:]
                conteudo_log = "".join(ultimas).strip() or "(log vazio)"
                if len(conteudo_log) > 3500:
                    conteudo_log = conteudo_log[-3500:]
                c.send_message(dest, f"Ultimas linhas do bot.log:\n\n{conteudo_log}")
            except Exception as err:
                c.send_message(dest, f"Erro ao ler bot.log: {err}")
            return

        if texto_lower == ".todos" or texto_lower.startswith(".todos ") or texto_lower == ".tagall" or texto_lower.startswith(".tagall "):
            partes = texto_mensagem.split(" ", 1)
            resto = partes[1].strip() if len(partes) > 1 else ""

            try:
                if not is_group:
                    if not resto or resto.lower() in ["grupos", "groups", "list", "lista"]:
                        grupos = _obter_joined_groups_cache(c)
                        tagall_grupos_cache.clear()
                        for g in grupos:
                            nome_g = getattr(getattr(g, "GroupName", None), "Name", "") or g.JID.User
                            tagall_grupos_cache.append((g.JID, nome_g, g))
                        if not tagall_grupos_cache:
                            c.reply_message("Nenhum grupo encontrado.", message, to=chat_clean)
                            return
                        linhas_g = ["Grupos disponiveis:"]
                        for idx, (_, nome_g, _) in enumerate(tagall_grupos_cache, 1):
                            linhas_g.append(f"{idx}. {nome_g}")
                        linhas_g.append("\nUse: .tagall <numero> <mensagem> (ou envie/responda uma foto ou figurinha)")
                        c.reply_message("\n".join(linhas_g), message, to=chat_clean)
                        return

                    if not tagall_grupos_cache:
                        for g in _obter_joined_groups_cache(c):
                            nome_g = getattr(getattr(g, "GroupName", None), "Name", "") or g.JID.User
                            tagall_grupos_cache.append((g.JID, nome_g, g))

                    sub_partes = resto.split(" ", 1)
                    alvo_g_arg = sub_partes[0].strip()
                    aviso = sub_partes[1].strip() if len(sub_partes) > 1 and sub_partes[1].strip() else ""

                    g_info = None
                    nome_dest = ""
                    if alvo_g_arg.isdigit():
                        idx_g = int(alvo_g_arg) - 1
                        if 0 <= idx_g < len(tagall_grupos_cache):
                            g_jid, nome_dest, g_info = tagall_grupos_cache[idx_g]
                    else:
                        for g_jid, nome_g, g_cached in tagall_grupos_cache:
                            if alvo_g_arg.lower() in nome_g.lower():
                                nome_dest = nome_g
                                g_info = g_cached
                                break

                    if g_info and not getattr(g_info, "Participants", None):
                        try:
                            g_info = c.get_group_info(g_info.JID)
                        except Exception:
                            pass

                    if not g_info:
                        c.reply_message("Grupo nao encontrado. Envie '.tagall grupos' para ver a lista.", message, to=chat_clean)
                        return
                    dest_tagall = JIDToNonAD(g_info.JID)
                else:
                    g_info = c.get_group_info(chat)
                    dest_tagall = chat_clean
                    nome_dest = getattr(getattr(g_info, "GroupName", None), "Name", "") or chat.User
                    aviso = resto

                mencoes = [f"{p.JID.User}@{p.JID.Server}" for p in g_info.Participants if p.JID.User]
                quoted_msg, _ = obter_mensagem_citada(raw_msg)
                img_tagall = raw_msg if has_field(raw_msg, "imageMessage") else (quoted_msg if quoted_msg and has_field(quoted_msg, "imageMessage") else None)
                vid_tagall = raw_msg if has_field(raw_msg, "videoMessage") else (quoted_msg if quoted_msg and has_field(quoted_msg, "videoMessage") else None)
                stk_tagall = quoted_msg if quoted_msg and has_field(quoted_msg, "stickerMessage") else None

                if img_tagall:
                    tmp_tag_img = os.path.join(TEMP_DIR, f"tagall_{msg_id}.jpg")
                    try:
                        c.download_any(img_tagall, tmp_tag_img)
                        msg_envio = c.build_image_message(tmp_tag_img, caption=aviso or None)
                        msg_envio.imageMessage.contextInfo.mentionedJID.extend(mencoes)
                        c.send_message(dest_tagall, msg_envio)
                    finally:
                        if os.path.exists(tmp_tag_img):
                            os.remove(tmp_tag_img)
                elif vid_tagall:
                    tmp_tag_vid = os.path.join(TEMP_DIR, f"tagall_{msg_id}.mp4")
                    try:
                        c.download_any(vid_tagall, tmp_tag_vid)
                        msg_envio = c.build_video_message(tmp_tag_vid, caption=aviso or None)
                        msg_envio.videoMessage.contextInfo.mentionedJID.extend(mencoes)
                        c.send_message(dest_tagall, msg_envio)
                    finally:
                        if os.path.exists(tmp_tag_vid):
                            os.remove(tmp_tag_vid)
                elif stk_tagall:
                    tmp_tag_stk = os.path.join(TEMP_DIR, f"tagall_{msg_id}.webp")
                    try:
                        c.download_any(stk_tagall, tmp_tag_stk)
                        nome_meta = f"+{owner_number}" if owner_number else "sticker"
                        msg_envio = c.build_sticker_message(tmp_tag_stk, name=nome_meta, packname="bot", passthrough=True)
                        msg_envio.stickerMessage.contextInfo.mentionedJID.extend(mencoes)
                        c.send_message(dest_tagall, msg_envio)
                    finally:
                        if os.path.exists(tmp_tag_stk):
                            os.remove(tmp_tag_stk)
                else:
                    msg_mencao = wa_pb.Message(
                        extendedTextMessage=wa_pb.ExtendedTextMessage(
                            text=aviso or "Atencao!",
                            contextInfo=wa_pb.ContextInfo(mentionedJID=mencoes),
                        )
                    )
                    c.send_message(dest_tagall, msg_mencao)

                if is_group:
                    try:
                        c.revoke_message(chat, JIDToNonAD(sender), msg_id)
                    except Exception:
                        pass
                else:
                    c.reply_message(f"Enviado para {nome_dest} marcando {len(mencoes)} membro(s).", message, to=chat_clean)
            except Exception as err:
                print(f"Erro no comando .todos: {err}")
                c.reply_message("Nao foi possivel marcar os membros do grupo.", message, to=chat_clean)
            return

        if texto_lower == ".iastart" or texto_lower.startswith(".iastart "):
            if not obter_gemini_api_key():
                c.reply_message("Defina GEMINI_API_KEY no arquivo .env antes de usar .iastart", message, to=chat_clean)
                return
            partes = texto_mensagem.split(" ", 1)
            instrucao = partes[1].strip() if len(partes) > 1 else ""
            alvo_ia = ""
            if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
                ctx_ia = raw_msg.extendedTextMessage.contextInfo
                if ctx_ia.participant:
                    alvo_ia = ctx_ia.participant.split("@")[0].split(":")[0]
                elif ctx_ia.mentionedJID:
                    alvo_ia = ctx_ia.mentionedJID[0].split("@")[0].split(":")[0]
            if alvo_ia and instrucao:
                instrucao = re.sub(rf"@{re.escape(alvo_ia)}\b", "", instrucao).strip()

            num_remoto = ""
            if not alvo_ia and instrucao:
                tok_rem = instrucao.split(None, 1)
                dig_rem = re.sub(r"\D", "", tok_rem[0])
                if 10 <= len(dig_rem) <= 15 and tok_rem[0].lstrip("+").replace("-", "").isdigit():
                    num_remoto = dig_rem
                    instrucao = tok_rem[1].strip() if len(tok_rem) > 1 else ""

            if num_remoto:
                chaves_salvar = sorted(list(_variantes_br_numero(num_remoto))) or [num_remoto]
            else:
                chaves_salvar = [chat.User] if is_group else _chaves_chat_ia(src, chat, False, "", "")
                if not chaves_salvar:
                    chaves_salvar = [chat.User]

            with ia_lock:
                agora_ia_on = time.time()
                for ck in chaves_salvar:
                    ia_chats_ativos[ck] = {"instruction": instrucao, "target": alvo_ia, "aliases": chaves_salvar}
                    ia_manual_mute.discard(ck)
                    ia_window_until[ck] = agora_ia_on + IA_WINDOW_SECONDS
                    if ck not in ia_chat_history:
                        ia_chat_history[ck] = ia_chat_history.get(chat.User) or deque(maxlen=28)
            for ck in chaves_salvar:
                db.set_ia_chat(ck, instrucao, alvo_ia, aliases=chaves_salvar)

            if num_remoto:
                msg_ok = f"IA automatica ativada remotamente para +{num_remoto}."
            elif alvo_ia:
                msg_ok = f"IA automatica ativada neste chat (somente para +{alvo_ia})."
            else:
                msg_ok = "IA automatica ativada neste chat."
            if instrucao:
                msg_ok += f"\nInstrucao: {instrucao}"
            c.reply_message(msg_ok, message, to=chat_clean)
            return

        if texto_lower == ".iastop" or texto_lower.startswith(".iastop "):
            arg_stop = texto_mensagem.split(" ", 1)[1].strip() if " " in texto_mensagem else ""
            dig_stop = re.sub(r"\D", "", arg_stop)
            if arg_stop and 10 <= len(dig_stop) <= 15:
                chaves_remover = sorted(list(_variantes_br_numero(dig_stop))) or [dig_stop]
            else:
                chaves_remover = [chat.User] if is_group else _chaves_chat_ia(src, chat, False, "", "")
                if not chaves_remover:
                    chaves_remover = [chat.User]
            removido = False
            with ia_lock:
                for ck in chaves_remover:
                    if ia_chats_ativos.pop(ck, None) is not None:
                        removido = True
                    ia_chat_history.pop(ck, None)
            for ck in chaves_remover:
                db.remove_ia_chat(ck)
            if removido:
                msg_stop = f"IA automatica desativada para +{dig_stop}." if (arg_stop and 10 <= len(dig_stop) <= 15) else "IA automatica desativada neste chat."
                c.reply_message(msg_stop, message, to=chat_clean)
            else:
                c.reply_message("IA automatica nao estava ativa.", message, to=chat_clean)
            return

        if texto_lower == ".iapersonalidade" or texto_lower.startswith(".iapersonalidade "):
            partes = texto_mensagem.split(" ", 1)
            nova_pers = partes[1].strip() if len(partes) > 1 else ""
            if not nova_pers:
                atual = db.get_ia_personality()
                if atual:
                    c.reply_message(f"Personalidade atual da IA:\n{atual}\n\nUse '.iapersonalidade reset' para voltar ao normal.", message, to=chat_clean)
                else:
                    c.reply_message("IA esta no modo padrao.\nUso: .iapersonalidade <jeito de responder>", message, to=chat_clean)
                return
            if nova_pers.lower() in ["reset", "padrao", "normal", "limpar"]:
                db.set_ia_personality("")
                c.reply_message("Personalidade da IA voltou ao modo padrao.", message, to=chat_clean)
            else:
                db.set_ia_personality(nova_pers)
                c.reply_message(f"Personalidade da IA atualizada para:\n{nova_pers}", message, to=chat_clean)
            return

        if texto_lower in [".iasotaque", ".sotaque"] or texto_lower.startswith(".iasotaque ") or texto_lower.startswith(".sotaque "):
            partes = texto_mensagem.split(" ", 1)
            arg_sotaque = partes[1].strip() if len(partes) > 1 else ""
            if not arg_sotaque:
                atual = _nome_ia_preset(db.get_ia_preset())
                opcoes = ", ".join(IA_PRESETS.keys())
                c.reply_message(
                    f"Sotaque/estilo atual: {atual}\n"
                    f"Pre-configurados: {opcoes}, padrao\n"
                    "Uso: .iasotaque <nome|reset> (ou qualquer estilo personalizado)",
                    message,
                    to=chat_clean,
                )
                return
            novo_preset = _resolver_ia_preset(arg_sotaque)
            db.set_ia_preset(novo_preset)
            if not novo_preset:
                c.reply_message("Sotaque/estilo da IA voltou ao padrao (sem sotaque extra).", message, to=chat_clean)
            else:
                c.reply_message(f"Sotaque/estilo da IA atualizado para: {_nome_ia_preset(novo_preset)}", message, to=chat_clean)
            return

        if texto_lower in [".iaon", ".iaoff"]:
            if not is_group:
                c.reply_message("Este comando so funciona dentro de grupos.", message, to=chat_clean)
                return
            if texto_lower == ".iaon":
                with ia_lock:
                    ia_grupos_liberados.add(chat.User)
                db.set_ia_allowed_group(chat.User, True)
                c.reply_message("Comando .ia liberado para todos neste grupo.", message, to=chat_clean)
            else:
                with ia_lock:
                    ia_grupos_liberados.discard(chat.User)
                db.set_ia_allowed_group(chat.User, False)
                c.reply_message("Comando .ia bloqueado neste grupo (apenas o dono pode usar).", message, to=chat_clean)
            return

        if texto_lower == ".ttsvoz" or texto_lower.startswith(".ttsvoz "):
            vozes_disp = sorted(list(mp.TTS_VOICES.keys())) + ["google"]
            arg_voz = texto_lower.split(" ", 1)[1].strip() if " " in texto_lower else ""
            if not arg_voz:
                atual_voz = db.get_tts_voice()
                c.reply_message(
                    f"Voz atual do .tts: {atual_voz}\n"
                    f"Vozes disponiveis: {', '.join(vozes_disp)}\n"
                    "Uso: .ttsvoz <nome> (ou .tts <voz> <texto>)",
                    message,
                    to=chat_clean,
                )
            elif arg_voz in vozes_disp or "-" in arg_voz:
                db.set_tts_voice(arg_voz)
                c.reply_message(f"Voz padrao do .tts alterada para: {arg_voz}", message, to=chat_clean)
            else:
                c.reply_message(f"Voz invalida. Escolha entre: {', '.join(vozes_disp)}", message, to=chat_clean)
            return

        if texto_lower in [".dev", ".agy"] or texto_lower.startswith((".dev ", ".agy ")):
            global dev_running, dev_conv_id
            partes_dev = texto_mensagem.split(" ", 1)
            pedido_dev = partes_dev[1].strip() if len(partes_dev) > 1 else ""
            if not pedido_dev:
                c.reply_message("Uso: .dev <instrucao> (ou .dev reset para nova sessao)", message, to=chat_clean)
                return
            if pedido_dev.lower() == "reset":
                with dev_lock:
                    dev_conv_id = None
                c.reply_message("Sessao do Antigravity (.dev) resetada.", message, to=chat_clean)
                return
            with dev_lock:
                if dev_running:
                    c.reply_message("Ja existe uma tarefa .dev em andamento. Aguarde terminar.", message, to=chat_clean)
                    return
                dev_running = True

            dest_dev = owner_jid if (is_from_me and not is_group and chat.Server == "lid" and chat.User == sender.User and owner_jid) else chat_clean
            quoted_dev = None if dest_dev != chat_clean else message
            c.reply_message("Executando no Antigravity...", message, to=chat_clean)

            def _rodar_dev():
                global dev_running, dev_conv_id
                try:
                    import asyncio
                    from google.antigravity import Agent, LocalAgentConfig, CapabilitiesConfig

                    async def _exec():
                        global dev_conv_id
                        os.makedirs(os.path.join(TEMP_DIR, "agy_sessions"), exist_ok=True)
                        cfg = LocalAgentConfig(
                            system_instructions=(
                                "Voce e o assistente de desenvolvimento do bot WhatsApp em Python neste workspace "
                                "(arquivos principais: main.py, database.py, media_processor.py). "
                                "Consulte MAPA.md para localizar funcoes/comandos rapidamente e 'git log -n 10 --oneline' para ver mudancas recentes. "
                                "Ao criar ou mover comandos/arquivos importantes, atualize MAPA.md de forma enxuta. "
                                "Nao procure package.json, pom.xml ou arquivos de outras linguagens. "
                                "Responda de forma clara e concisa em portugues. "
                                "Sempre valide alteracoes Python com 'python -m py_compile'. "
                                "Se precisar investigar erros, leia apenas as ultimas 50 linhas de bot.log (ex: Get-Content bot.log -Tail 50)."
                            ),
                            capabilities=CapabilitiesConfig(),
                            workspaces=[os.getcwd()],
                            model="gemini-3.5-flash-lite",
                            api_key=obter_gemini_api_key() or None,
                            conversation_id=dev_conv_id,
                            save_dir=os.path.abspath(os.path.join(TEMP_DIR, "agy_sessions")),
                        )
                        async with Agent(cfg) as agent:
                            resp = await asyncio.wait_for(agent.chat(pedido_dev), timeout=120)
                            texto_final = await asyncio.wait_for(resp.text(), timeout=120)
                            cid_novo = getattr(agent, "conversation_id", None)
                            if cid_novo:
                                dev_conv_id = cid_novo
                            return texto_final.strip()

                    texto_resp = asyncio.run(_exec()) or "Concluido sem texto de retorno."
                    if len(texto_resp) > 3500:
                        texto_resp = texto_resp[:3497] + "..."
                    c.send_message(dest_dev, texto_resp) if quoted_dev is None else c.reply_message(texto_resp, quoted_dev, to=dest_dev)
                except Exception as err_dev:
                    print(f"[DEV] Erro no Antigravity: {err_dev}")
                    try:
                        c.send_message(dest_dev, f"Erro no .dev: {err_dev}")
                    except Exception:
                        pass
                finally:
                    with dev_lock:
                        dev_running = False

            threading.Thread(target=_rodar_dev, daemon=True).start()
            return

        if texto_lower in [".ialista", ".iastatus"]:
            with ia_lock:
                ativos_copia = dict(ia_chats_ativos)
                liberados_copia = sorted(list(ia_grupos_liberados))

            def _resolver_nome_chat(cid: str) -> str:
                try:
                    g_info = c.get_group_info(build_jid(cid, "g.us"))
                    if g_info and g_info.GroupName and g_info.GroupName.Name:
                        return f"Grupo {g_info.GroupName.Name} ({cid})"
                except Exception:
                    pass
                return f"Chat +{cid}"

            linhas = ["Status da IA:"]
            pers = db.get_ia_personality()
            linhas.append(f"Personalidade padrao: {pers if pers else '(padrao normal)'}")
            linhas.append(f"Sotaque/estilo: {_nome_ia_preset(db.get_ia_preset())}")

            linhas.append("\nIA automatica (.iastart) ativa em:")
            if ativos_copia:
                for cid, cfg in ativos_copia.items():
                    label = _resolver_nome_chat(cid)
                    if isinstance(cfg, dict):
                        instr = cfg.get("instruction", "")
                        alvo = cfg.get("target", "")
                    else:
                        instr, alvo = str(cfg or ""), ""
                    extras = []
                    if alvo:
                        extras.append(f"alvo: +{alvo}")
                    if instr:
                        extras.append(instr)
                    linhas.append(f"- {label}" + (f" | {' | '.join(extras)}" if extras else ""))
            else:
                linhas.append("- Nenhum chat")

            linhas.append("\nComando .ia liberado (.iaon) em:")
            if liberados_copia:
                for cid in liberados_copia:
                    linhas.append(f"- {_resolver_nome_chat(cid)}")
            else:
                linhas.append("- Nenhum grupo")

            c.reply_message("\n".join(linhas), message, to=chat_clean)
            return

        if texto_lower in [".pausar", ".pause"]:
            bot_pausado = True
            db.set_bot_paused(True)
            c.reply_message("Bot pausado para todos os outros usuarios (envie .resume para voltar).", message, to=chat_clean)
            return

        if texto_lower in [".despausar", ".continuar", ".resume"]:
            bot_pausado = False
            db.set_bot_paused(False)
            c.reply_message("Bot despausado e funcionando normalmente.", message, to=chat_clean)
            return

        if texto_lower == ".sudo" or texto_lower.startswith(".sudo "):
            partes = texto_mensagem.split()
            alvos = set()

            if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
                ctx = raw_msg.extendedTextMessage.contextInfo
                if ctx.participant:
                    alvos.add(ctx.participant.split("@")[0].split(":")[0])
                if ctx.mentionedJID:
                    for m_jid in ctx.mentionedJID:
                        alvos.add(m_jid.split("@")[0].split(":")[0])
                if ctx.stanzaID and ctx.stanzaID in message_cache:
                    alvos.add(message_cache[ctx.stanzaID]["sender_number"])

            if not alvos and len(partes) > 1:
                num_limpo = re.sub(r"\D", "", partes[1])
                if num_limpo:
                    alvos.add(num_limpo)

            if not alvos and not is_group and chat.User != owner_number:
                alvos.add(chat.User)

            if alvos:
                for a in alvos:
                    db.add_sudo(a)
                principal = next(iter(alvos))
                c.reply_message(f"Superpoderes (.sudo) concedidos para +{principal}.", message, to=chat_clean)
            else:
                c.reply_message("Uso: responda a mensagem, mencione @pessoa ou digite .sudo <numero>", message, to=chat_clean)
            return

        if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".unsudo", ".nosudo", ".removersudo"]):
            partes = texto_mensagem.split()
            alvos = set()

            if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
                ctx = raw_msg.extendedTextMessage.contextInfo
                if ctx.participant:
                    alvos.add(ctx.participant.split("@")[0].split(":")[0])
                if ctx.mentionedJID:
                    for m_jid in ctx.mentionedJID:
                        alvos.add(m_jid.split("@")[0].split(":")[0])
                if ctx.stanzaID and ctx.stanzaID in message_cache:
                    alvos.add(message_cache[ctx.stanzaID]["sender_number"])

            if not alvos and len(partes) > 1:
                num_limpo = re.sub(r"\D", "", partes[1])
                if num_limpo:
                    alvos.add(num_limpo)

            if not alvos and not is_group and chat.User != owner_number:
                alvos.add(chat.User)

            if alvos:
                for a in alvos:
                    db.remove_sudo(a)
                principal = next(iter(alvos))
                c.reply_message(f"Superpoderes (.sudo) removidos de +{principal}.", message, to=chat_clean)
            else:
                c.reply_message("Uso: responda a mensagem, mencione @pessoa ou digite .unsudo <numero>", message, to=chat_clean)
            return

        if texto_lower.startswith(".bloquear") or texto_lower.startswith(".block"):
            partes = texto_mensagem.split(" ", 1)
            alvos = set()

            if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
                ctx = raw_msg.extendedTextMessage.contextInfo
                if ctx.participant:
                    alvos.add(ctx.participant.split("@")[0].split(":")[0])
                if ctx.mentionedJID:
                    for m_jid in ctx.mentionedJID:
                        alvos.add(m_jid.split("@")[0].split(":")[0])
                if ctx.stanzaID and ctx.stanzaID in message_cache:
                    alvos.add(message_cache[ctx.stanzaID]["sender_number"])

            if not alvos and len(partes) > 1:
                num_limpo = re.sub(r"\D", "", partes[1])
                if num_limpo:
                    alvos.add(num_limpo)

            if not alvos and not is_group and chat.User != owner_number:
                alvos.add(chat.User)

            if alvos:
                for a in alvos:
                    db.block_user(a)
                principal = next(iter(alvos))
                c.reply_message(f"Usuario +{principal} bloqueado (sera ignorado em silencio).", message, to=chat_clean)
            else:
                c.reply_message("Uso: responda a mensagem com .block ou digite: .block <numero>", message, to=chat_clean)
            return

        if texto_lower.startswith(".desbloquear") or texto_lower.startswith(".unblock"):
            partes = texto_mensagem.split(" ", 1)
            alvos = set()

            if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
                ctx = raw_msg.extendedTextMessage.contextInfo
                if ctx.participant:
                    alvos.add(ctx.participant.split("@")[0].split(":")[0])
                if ctx.mentionedJID:
                    for m_jid in ctx.mentionedJID:
                        alvos.add(m_jid.split("@")[0].split(":")[0])
                if ctx.stanzaID and ctx.stanzaID in message_cache:
                    alvos.add(message_cache[ctx.stanzaID]["sender_number"])

            if not alvos and len(partes) > 1:
                num_limpo = re.sub(r"\D", "", partes[1])
                if num_limpo:
                    alvos.add(num_limpo)

            if not alvos and not is_group and chat.User != owner_number:
                alvos.add(chat.User)

            if alvos:
                removidos = False
                for a in alvos:
                    for v in ({a} | _variantes_br_numero(a)):
                        if db.unblock_user(v):
                            removidos = True
                principal = next(iter(alvos))
                c.reply_message(f"Usuario +{principal} desbloqueado.", message, to=chat_clean)
            else:
                c.reply_message("Uso: responda a mensagem com .unblock ou digite: .unblock <numero>", message, to=chat_clean)
            return

        if texto_lower in [".bloqueados", ".listabloqueados"]:
            bloqueados = db.list_blocked()
            if not bloqueados:
                c.reply_message("Nenhum usuario bloqueado no momento.", message, to=chat_clean)
            else:
                linhas = ["Usuarios bloqueados:"] + [f"- +{num}" for num in bloqueados]
                c.reply_message("\n".join(linhas), message, to=chat_clean)
            return

        if texto_lower in [".lista", ".list"]:
            autorizados = db.list_authorized()
            if not autorizados:
                c.reply_message("Nenhum usuario autorizado no momento.", message, to=chat_clean)
            else:
                linhas = ["Usuarios autorizados:"]
                for num, cred in autorizados.items():
                    linhas.append(f"- +{num}: {cred} credito(s)")
                c.reply_message("\n".join(linhas), message, to=chat_clean)
            return

        if texto_lower in [".restart", ".reiniciar"]:
            print("Comando .restart recebido pelo WhatsApp. Reiniciando sem perder a sessao...")
            try:
                c.reply_message("Reiniciando bot (mantendo sessao)...", message, to=chat_clean)
            except Exception:
                pass
            time.sleep(1)
            reiniciar_mantendo_sessao()

        if texto_lower in [".encerrar", ".desligar", ".stop", ".shutdown"]:
            print("Comando .desligar recebido pelo WhatsApp. Apagando sessao e desligando...")
            try:
                c.reply_message("Desligando bot e encerrando sessao...", message, to=chat_clean)
            except Exception:
                pass
            time.sleep(1)
            encerrar_perdendo_sessao()

        if texto_lower.startswith(".authorize") or texto_lower.startswith(".autorizar"):
            partes = texto_mensagem.split()
            qtd = 2
            alvos = set()

            if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
                ctx = raw_msg.extendedTextMessage.contextInfo
                if ctx.participant:
                    alvos.add(ctx.participant.split("@")[0].split(":")[0])
                if ctx.stanzaID and ctx.stanzaID in message_cache:
                    alvos.add(message_cache[ctx.stanzaID]["sender_number"])
                if len(partes) > 1 and partes[1].isdigit():
                    qtd = int(partes[1])

            if not alvos and len(partes) > 1:
                alvos.add(partes[1].replace("+", "").replace("@", "").strip())
                if len(partes) > 2 and partes[2].isdigit():
                    qtd = int(partes[2])

            if not alvos and not is_group and chat.User != owner_number:
                alvos.add(chat.User)

            if alvos:
                for a in alvos:
                    db.add_authorization(a, qtd)
                principal = next(iter(alvos))
                c.reply_message(f"Usuario +{principal} autorizado com {qtd} creditos.", message, to=chat_clean)
            else:
                c.reply_message("Uso: responda a mensagem com .authorize ou digite: .authorize <numero>", message, to=chat_clean)
            return

        if texto_lower.startswith(".remover") or texto_lower.startswith(".remove") or texto_lower.startswith(".unauthorize"):
            partes = texto_mensagem.split()
            alvos = set()

            if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
                ctx = raw_msg.extendedTextMessage.contextInfo
                if ctx.participant:
                    alvos.add(ctx.participant.split("@")[0].split(":")[0])
                if ctx.stanzaID and ctx.stanzaID in message_cache:
                    alvos.add(message_cache[ctx.stanzaID]["sender_number"])

            if not alvos and len(partes) > 1:
                alvos.add(partes[1].replace("+", "").replace("@", "").strip())

            if not alvos and not is_group and chat.User != owner_number:
                alvos.add(chat.User)

            if alvos:
                for a in alvos:
                    db.remove_authorization(a)
                principal = next(iter(alvos))
                c.reply_message(f"Usuario +{principal} removido.", message, to=chat_clean)
            else:
                c.reply_message("Uso: responda a mensagem com .remove ou digite: .remove <numero>", message, to=chat_clean)
            return

    if is_group and not is_from_me:
        with ia_lock:
            cfg_foco = ia_chats_ativos.get(chat.User)
        alvo_foco = cfg_foco.get("target", "") if isinstance(cfg_foco, dict) else ""
        if alvo_foco and not alvo_corresponde_ids(c, chat, alvo_foco, {sender_number, sender.User}):
            return

    if texto_lower in [".silenced", ".silencelist"]:
        tem_perm = is_from_me or (is_group and eh_admin_do_grupo(c, chat, sender_number, sender.User))
        if tem_perm:
            lista = db.list_silenced()
            if is_group:
                prefixo = f"{chat.User}:"
                lista_exibir = [u[len(prefixo):] for u in lista if u.startswith(prefixo)]
            else:
                lista_exibir = lista
            if not lista_exibir:
                c.reply_message("Nenhum usuario silenciado no momento.", message, to=chat_clean)
            else:
                linhas = ["Usuarios silenciados:"] + [f"- +{u}" for u in lista_exibir]
                c.reply_message("\n".join(linhas), message, to=chat_clean)
            return

    eh_cmd_silence = texto_lower == ".silence" or texto_lower.startswith(".silence ")
    eh_cmd_unsilence = texto_lower == ".unsilence" or texto_lower.startswith(".unsilence ")
    if is_group and (eh_cmd_silence or eh_cmd_unsilence):
        if is_from_me or eh_admin_do_grupo(c, chat, sender_number, sender.User):
            alvo_jid, alvo_num = extrair_jid_alvo_grupo(raw_msg, texto_mensagem)
            stanza_citada = None
            if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
                stanza_citada = raw_msg.extendedTextMessage.contextInfo.stanzaID
            if eh_cmd_unsilence:
                if not alvo_num:
                    c.reply_message("Uso: responda a mensagem ou mencione @pessoa com .unsilence", message, to=chat_clean)
                    return
                db.remove_silenced(f"{chat.User}:{alvo_num}")
                db.remove_silenced(alvo_num)
                c.reply_message(f"Silencio automatico desativado para +{alvo_num}.", message, to=chat_clean)
                return
            if not alvo_jid or not alvo_num:
                c.reply_message("Uso: responda a mensagem ou mencione @pessoa com .silence", message, to=chat_clean)
                return
            if alvo_eh_o_bot(c, chat, alvo_jid, alvo_num, message_cache, stanza_citada):
                c.reply_message("Nao e possivel usar este comando contra o proprio bot.", message, to=chat_clean)
                return
            db.add_silenced(f"{chat.User}:{alvo_num}")
            c.reply_message(f"Silencio automatico ativado para +{alvo_num}.", message, to=chat_clean)
            return

    comandos_grupo_adm = (
        ".ban", ".kick", ".add", ".adicionar", ".promover", ".promote",
        ".rebaixar", ".demote", ".fechar", ".close", ".abrir", ".open",
        ".link", ".invitelink", ".apagar", ".del", ".mute", ".mutar",
        ".unmute", ".desmutar", ".clear", ".limparmsgs", ".antilink",
    )
    if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in comandos_grupo_adm):
        if not is_group:
            c.reply_message("Este comando so funciona dentro de grupos.", message, to=chat_clean)
            return

        chaves_sudo = [sender_number, sender.User]
        eh_admin_real = is_from_me or eh_admin_do_grupo(c, chat, sender_number, sender.User)
        eh_sudo_apenas = (not eh_admin_real) and db.is_sudo(chaves_sudo)

        if not eh_admin_real and not eh_sudo_apenas:
            return

        eh_cmd_add_ban = any(
            texto_lower == cmd or texto_lower.startswith(cmd + " ")
            for cmd in (".ban", ".kick", ".add", ".adicionar")
        )
        if eh_sudo_apenas and not eh_cmd_add_ban:
            c.reply_message("Usuarios .sudo so podem usar .add e .ban.", message, to=chat_clean)
            return

        alvo_jid, alvo_num = extrair_jid_alvo_grupo(raw_msg, texto_mensagem)
        stanza_citada = None
        if has_field(raw_msg, "extendedTextMessage") and has_field(raw_msg.extendedTextMessage, "contextInfo"):
            stanza_citada = raw_msg.extendedTextMessage.contextInfo.stanzaID

        if texto_lower == ".ban" or texto_lower.startswith(".ban ") or texto_lower == ".kick" or texto_lower.startswith(".kick "):
            if not alvo_jid:
                c.reply_message("Uso: responda a mensagem da pessoa com .ban ou digite .ban <numero>", message, to=chat_clean)
                return
            if alvo_eh_o_bot(c, chat, alvo_jid, alvo_num, message_cache, stanza_citada):
                c.reply_message("Nao e possivel usar este comando contra o proprio bot.", message, to=chat_clean)
                return
            if eh_sudo_apenas and eh_admin_do_grupo(c, chat, alvo_num, alvo_num):
                c.reply_message("Usuarios .sudo nao podem remover admins do grupo.", message, to=chat_clean)
                return
            try:
                c.update_group_participants(chat, [alvo_jid], ParticipantChange.REMOVE)
                c.reply_message(f"Usuario +{alvo_num} removido do grupo.", message, to=chat_clean)
            except Exception as err:
                print(f"Erro no comando .ban: {err}")
                c.reply_message("Nao foi possivel remover do grupo. Verifique se o numero do bot e admin do grupo.", message, to=chat_clean)
            return

        if texto_lower == ".add" or texto_lower.startswith(".add ") or texto_lower == ".adicionar" or texto_lower.startswith(".adicionar "):
            if not alvo_jid:
                c.reply_message("Uso: .add <numero com DDD> (ex: .add 5521999999999)", message, to=chat_clean)
                return
            try:
                c.update_group_participants(chat, [alvo_jid], ParticipantChange.ADD)
                c.reply_message(f"Usuario +{alvo_num} adicionado ao grupo.", message, to=chat_clean)
            except Exception as err:
                print(f"Erro no comando .add: {err}")
                c.reply_message("Nao foi possivel adicionar ao grupo. Verifique o numero, privacidade da pessoa ou se o bot e admin.", message, to=chat_clean)
            return

        if texto_lower == ".promover" or texto_lower.startswith(".promover ") or texto_lower == ".promote" or texto_lower.startswith(".promote "):
            if not alvo_jid:
                c.reply_message("Uso: responda a mensagem da pessoa com .promote ou digite .promote <numero>", message, to=chat_clean)
                return
            if not is_from_me and not eh_admin_do_grupo(c, chat, sender_number, sender.User) and alvo_corresponde_ids(c, chat, alvo_num, {sender_number, sender.User}, message_cache, stanza_citada):
                c.reply_message("Usuarios .sudo nao podem se promover a admin.", message, to=chat_clean)
                return
            try:
                c.update_group_participants(chat, [alvo_jid], ParticipantChange.PROMOTE)
                c.reply_message(f"Usuario +{alvo_num} promovido a admin do grupo.", message, to=chat_clean)
            except Exception as err:
                print(f"Erro no comando .promote: {err}")
                c.reply_message("Nao foi possivel promover. Verifique se o numero do bot e admin do grupo.", message, to=chat_clean)
            return

        if texto_lower == ".rebaixar" or texto_lower.startswith(".rebaixar ") or texto_lower == ".demote" or texto_lower.startswith(".demote "):
            if not alvo_jid:
                c.reply_message("Uso: responda a mensagem da pessoa com .demote ou digite .demote <numero>", message, to=chat_clean)
                return
            if alvo_eh_o_bot(c, chat, alvo_jid, alvo_num, message_cache, stanza_citada):
                c.reply_message("Nao e possivel usar este comando contra o proprio bot.", message, to=chat_clean)
                return
            try:
                c.update_group_participants(chat, [alvo_jid], ParticipantChange.DEMOTE)
                c.reply_message(f"Admin removido de +{alvo_num}.", message, to=chat_clean)
            except Exception as err:
                print(f"Erro no comando .demote: {err}")
                c.reply_message("Nao foi possivel rebaixar. Verifique se o numero do bot e admin do grupo.", message, to=chat_clean)
            return

        if texto_lower in [".fechar", ".close"]:
            try:
                c.set_group_announce(chat, True)
                c.reply_message("Grupo fechado: apenas admins podem enviar mensagens.", message, to=chat_clean)
            except Exception as err:
                print(f"Erro no comando .fechar: {err}")
                c.reply_message("Nao foi possivel fechar o grupo. Verifique se o numero do bot e admin.", message, to=chat_clean)
            return

        if texto_lower in [".abrir", ".open"]:
            try:
                c.set_group_announce(chat, False)
                c.reply_message("Grupo aberto: todos os participantes podem enviar mensagens.", message, to=chat_clean)
            except Exception as err:
                print(f"Erro no comando .abrir: {err}")
                c.reply_message("Nao foi possivel abrir o grupo. Verifique se o numero do bot e admin.", message, to=chat_clean)
            return

        if texto_lower in [".link", ".invitelink"]:
            try:
                convite = c.get_group_invite_link(chat)
                c.reply_message(f"Link do grupo:\n{convite}", message, to=chat_clean)
            except Exception as err:
                print(f"Erro no comando .link: {err}")
                c.reply_message("Nao foi possivel obter o link. Verifique se o numero do bot e admin.", message, to=chat_clean)
            return

        if texto_lower in [".apagar", ".del"]:
            _, ctx = obter_mensagem_citada(raw_msg)
            if not ctx or not ctx.stanzaID:
                c.reply_message("Responda a mensagem que deseja apagar com .del", message, to=chat_clean)
                return
            target_num = ctx.participant.split("@")[0].split(":")[0] if ctx.participant else ""
            if not is_from_me and alvo_eh_o_bot(c, chat, None, target_num, message_cache, ctx.stanzaID):
                c.reply_message("Nao e possivel usar este comando contra o proprio bot.", message, to=chat_clean)
                return
            try:
                if ctx.participant:
                    user_part, _, srv_part = ctx.participant.partition("@")
                    sender_target = build_jid(user_part.split(":")[0], srv_part or "s.whatsapp.net")
                else:
                    sender_target = owner_jid if owner_jid else chat_clean
                c.revoke_message(chat, sender_target, ctx.stanzaID)
            except Exception as err:
                print(f"Erro no comando .apagar: {err}")
                c.reply_message("Nao foi possivel apagar a mensagem. Verifique se voce/bot e admin do grupo.", message, to=chat_clean)
            return

        if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".mute", ".mutar"]):
            if not alvo_jid or not alvo_num:
                c.reply_message("Uso: responda a mensagem ou mencione @pessoa com .mute [tempo] (ex: .mute 10m)", message, to=chat_clean)
                return
            if alvo_eh_o_bot(c, chat, alvo_jid, alvo_num, message_cache, stanza_citada):
                c.reply_message("Nao e possivel usar este comando contra o proprio bot.", message, to=chat_clean)
                return
            tempo_label = "5m"
            segundos_mute = 300
            for tok in texto_mensagem.split()[1:]:
                if not tok.startswith("@"):
                    seg = parse_tempo_segundos(tok)
                    if seg:
                        segundos_mute = min(seg, 7 * 86400)
                        tempo_label = tok
                        break
            chave_mute = f"{chat.User}:{alvo_num}"
            with muted_lock:
                muted_users[chave_mute] = time.time() + segundos_mute
            c.reply_message(f"Usuario +{alvo_num} mutado neste grupo por {tempo_label}.", message, to=chat_clean)
            return

        if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".unmute", ".desmutar"]):
            if not alvo_num:
                c.reply_message("Uso: responda a mensagem ou mencione @pessoa com .unmute", message, to=chat_clean)
                return
            chave_mute = f"{chat.User}:{alvo_num}"
            with muted_lock:
                removido = muted_users.pop(chave_mute, None) is not None
            if removido:
                c.reply_message(f"Mute removido de +{alvo_num}.", message, to=chat_clean)
            else:
                c.reply_message(f"Usuario +{alvo_num} nao estava mutado.", message, to=chat_clean)
            return

        if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".clear", ".limparmsgs"]):
            if not alvo_jid or not alvo_num:
                c.reply_message("Uso: responda a mensagem ou mencione @pessoa com .clear", message, to=chat_clean)
                return
            if alvo_eh_o_bot(c, chat, alvo_jid, alvo_num, message_cache, stanza_citada):
                c.reply_message("Nao e possivel usar este comando contra o proprio bot.", message, to=chat_clean)
                return

            with history_lock:
                historico = list(group_msg_history.get(chat.User, []))

            alvo_ids_resolvidos = _variantes_br_numero(alvo_num) | {alvo_num}
            if stanza_citada and stanza_citada in message_cache:
                alvo_ids_resolvidos.add(message_cache[stanza_citada]["sender_number"])
            try:
                g_info_clr = c.get_group_info(chat)
                for p in (getattr(g_info_clr, "Participants", None) or []):
                    ids_p = {
                        getattr(p.JID, "User", ""),
                        getattr(p.LID, "User", ""),
                        getattr(p.PhoneNumber, "User", ""),
                    }
                    ids_p.discard("")
                    if alvo_ids_resolvidos & ids_p:
                        alvo_ids_resolvidos.update(ids_p)
                        for x in list(ids_p):
                            alvo_ids_resolvidos.update(_variantes_br_numero(x))
                        break
            except Exception:
                pass

            para_apagar = []
            for item in reversed(historico):
                mid, s_jid, s_num, s_usr = item
                if (s_num and s_num in alvo_ids_resolvidos) or (s_usr and s_usr in alvo_ids_resolvidos):
                    para_apagar.append((mid, s_jid))

            if not para_apagar:
                c.reply_message(f"Nenhuma mensagem recente de +{alvo_num} encontrada no cache deste grupo.", message, to=chat_clean)
                return

            apagadas = 0
            ids_apagados = set()
            for mid, s_jid in para_apagar:
                try:
                    c.revoke_message(chat, s_jid, mid)
                    apagadas += 1
                    ids_apagados.add(mid)
                    time.sleep(0.05)
                except Exception as err:
                    print(f"[Clear] Erro ao apagar mensagem {mid}: {err}")

            if ids_apagados:
                with history_lock:
                    if chat.User in group_msg_history:
                        group_msg_history[chat.User] = deque(
                            [x for x in group_msg_history[chat.User] if x[0] not in ids_apagados],
                            maxlen=500,
                        )

            c.reply_message(f"{apagadas} mensagem(ns) de +{alvo_num} apagada(s).", message, to=chat_clean)
            return

        if texto_lower == ".antilink" or texto_lower.startswith(".antilink "):
            arg_al = texto_lower.split(" ", 1)[1].strip() if " " in texto_lower else ""
            with antilink_lock:
                if arg_al in ["on", "ativar", "1"]:
                    novo_estado = True
                elif arg_al in ["off", "desativar", "0"]:
                    novo_estado = False
                else:
                    novo_estado = chat.User not in antilink_grupos
                if novo_estado:
                    antilink_grupos.add(chat.User)
                else:
                    antilink_grupos.discard(chat.User)
            db.set_antilink_group(chat.User, novo_estado)
            if novo_estado:
                c.reply_message("Anti-link ativado neste grupo.", message, to=chat_clean)
            else:
                c.reply_message("Anti-link desativado neste grupo.", message, to=chat_clean)
            return

    cmds_help = (".comandos", ".ajuda", ".help", ".commands", ".menu")
    if texto_lower in cmds_help or any(texto_lower.startswith(ch + " ") for ch in cmds_help):
        arg_help = texto_lower.split(" ", 1)[1].strip().lstrip(".") if " " in texto_lower else ""
        if arg_help:
            ajuda_publica = {
                "fig": ".fig / .sticker — Envie ou responda a uma foto/video (ate 10s) para criar figurinha. Use .fign para manter a proporcao sem cortar.",
                "sticker": ".sticker / .fig — Envie ou responda a uma foto/video (ate 10s) para criar figurinha.",
                "fign": ".fign — Cria figurinha mantendo a proporcao original sem recortar.",
                "figsom": ".figsom / .audiosticker — Envie um video, responda a uma figurinha com som ou cole um link para criar figurinha com audio.",
                "audiosticker": ".audiosticker / .figsom — Cria figurinha com som a partir de video, link ou outra figurinha sonora.",
                "roubar": ".roubar / .take [pack | author] — Responda a uma figurinha para copiar trocando o nome do pacote e autor.",
                "take": ".take / .roubar [pack | author] — Copia a figurinha respondida mudando pacote e autor.",
                "toimg": ".toimg / .parafoto — Responda a uma figurinha para converter em foto ou video (mantendo o som se tiver).",
                "dl": ".dl / .download <link> — Baixa video de TikTok, Reels, Shorts, X, etc.",
                "download": ".download / .dl <link> — Baixa video de redes sociais.",
                "audio": ".audio / .mp3 <link ou video> — Baixa ou extrai o audio em MP3.",
                "mp3": ".mp3 / .audio <link ou video> — Extrai o audio em MP3.",
                "ia": ".ia <pergunta> — Pergunta para a IA (aceita foto, audio ou mensagem citada). Tambem resume a conversa com '.ia resuma a conversa'.",
                "tts": ".tts [voz] <texto> — Converte texto (ou mensagem respondida) em audio de voz.\nVozes: francisca, antonio, thalita, duarte, raquel, google.\nEx: .tts antonio bom dia",
                "remind": ".remind / .lembrete <tempo> <msg> — Agenda lembrete (ex: .remind 30m ver o forno). Requer .sudo ou admin.",
                "lembrete": ".lembrete / .remind <tempo> <msg> — Agenda lembrete (ex: .lembrete 2h ligar).",
                "bonus": ".bonus — Ganha 2 creditos gratis (1 vez por usuario).",
                "saldo": ".saldo / .creditos — Mostra seus creditos restantes.",
                "ping": ".ping — Mostra se o bot esta online e o tempo de resposta.",
            }
            ajuda_admin = {
                "iastart": (
                    ".iastart — Ativa resposta automatica da IA.\n"
                    "1. Dentro do chat: .iastart [instrucao]\n"
                    "2. Focar uma pessoa no grupo: mencione @pessoa ou responda uma msg dela com .iastart [instrucao]\n"
                    "3. Sem estar no chat (pelo seu privado): .iastart 5511999999999 [instrucao]"
                ),
                "iastop": ".iastop [numero] — Desativa a IA automatica no chat atual ou remotamente passando o numero (ex: .iastop 5511999999999).",
                "iapersonalidade": ".iapersonalidade <texto|reset> — Define ou reseta a instrucao adicional global da IA.",
                "iasotaque": ".iasotaque <nome|reset> — Escolhe sotaque/estilo pre-configurado (mineiro, gaucho, carioca, paulista, nordestino, goiano, formal) ou personalizado.",
                "iaon": ".iaon / .iaoff — Libera ou bloqueia o comando .ia e .tts para todos no grupo atual.",
                "iaoff": ".iaoff — Bloqueia .ia e .tts para membros comuns no grupo atual.",
                "iastatus": ".iastatus / .ialista — Lista chats com IA automatica ativa e grupos liberados.",
                "ialista": ".ialista / .iastatus — Lista chats com IA automatica ativa.",
                "ttsvoz": ".ttsvoz <nome> — Define a voz padrao do .tts (francisca, antonio, thalita, duarte, raquel, google).",
                "dev": ".dev <instrucao|reset> — Envia instrucao ao agente Antigravity para editar/verificar o projeto. Use '.dev reset' para nova sessao.",
                "config": ".config / .painel — Abre o menu interativo de configuracoes globais com submenus por numero.",
                "agy": ".agy <instrucao|reset> — Mesmo que .dev.",
                "antidelete": ".antidelete / .stopantidelete — Ativa ou desativa monitoramento de mensagens apagadas/editadas no grupo.",
                "tagall": ".tagall / .todos [tempo] [texto] — Marca todos do grupo. No privado, use '.tagall' para listar grupos e '.tagall <numero> [texto]' para enviar sem aparecer no grupo.",
                "todos": ".todos / .tagall — Marca todos os membros do grupo.",
                "view": ".view / .ver / .save — Responda uma midia (inclusive visualizacao unica) para salvar no seu privado.",
                "authorize": ".authorize <numero> [qtd] — Libera creditos para um usuario.",
                "block": ".block / .bloquear <numero> — Bloqueia usuario em silencio.",
                "pause": ".pause / .pausar — Pausa o bot para todos os outros usuarios (.resume para voltar).",
                "restart": ".restart — Reinicia o bot mantendo a sessao.",
                "shutdown": ".shutdown / .desligar — Encerra o bot e apaga a sessao.",
            }
            desc_help = ajuda_publica.get(arg_help) or (ajuda_admin.get(arg_help) if is_from_me else None)
            if desc_help:
                c.reply_message(desc_help, message, to=chat_clean)
            else:
                c.reply_message(f"Sem ajuda detalhada para '.{arg_help}'. Envie .help para ver a lista de comandos.", message, to=chat_clean)
            return

        linhas = [
            "Comandos disponiveis:",
            "- .soundsticker / .audiosticker / .figsom : cria figurinha com som (video ou link, ate 10s)",
            "- .sticker / .fig : cria figurinha normal de foto ou video",
            "- .fign : cria figurinha mantendo a proporcao original (sem recortar)",
            "- .take / .roubar [pack | author] : rouba figurinha mudando o nome do pacote",
            "- .toimg / .parafoto : converte figurinha respondida em foto ou video",
            "- .download / .dl / .baixar <link> : baixa video de TikTok, Reels, Shorts, etc.",
            "- .audio / .mp3 <link ou video> : baixa audio MP3 (YouTube, SoundCloud, Spotify)",
            "- .remind / .lembrete <tempo> <msg> : agenda um lembrete (ex: 30m, 2h, 10s)",
            "- .ia <pergunta> : pergunta algo para a IA (Gemini, aceita foto e audio)",
            "- .tts [voz] <texto> : transforma texto em audio de voz (vozes: francisca, antonio, thalita, duarte, raquel, google)",
            "- .saldo / .creditos : mostra quantos creditos voce tem",
            "- .bonus : ganha 2 creditos gratis (1 vez por pessoa)",
            "- .ping : mostra o tempo de resposta em ms",
            "- .help / .commands / .comandos : lista os comandos",
        ]
        if is_from_me:
            linhas.extend([
                "",
                "Comandos de Admin:",
                "- .authorize / .autorizar [numero] [qtd] : autoriza usuario (padrao 2 creditos)",
                "- .remove / .unauthorize / .remover [numero] : remove autorizacao",
                "- .list / .lista : lista usuarios autorizados e creditos",
                "- .status / .info : mostra tempo ligado, cache e monitoramento",
                "- .clearcache / .limpar : limpa todo o cache e arquivos temporarios",
                "- .block / .bloquear [numero] : ignora usuario em silencio no bot",
                "- .unblock / .desbloquear [numero] : remove usuario do bloqueio no bot",
                "- .bloqueados / .listabloqueados : lista usuarios bloqueados no bot",
                "- .ban / .kick [numero] : remove participante do grupo",
                "- .add / .adicionar <numero> : adiciona numero ao grupo",
                "- .promote / .promover [numero] : torna participante admin do grupo",
                "- .demote / .rebaixar [numero] : remove admin do participante no grupo",
                "- .close / .fechar : fecha o grupo (so admins falam)",
                "- .open / .abrir : abre o grupo para todos",
                "- .invitelink / .link : envia o link de convite do grupo",
                "- .del / .apagar : apaga a mensagem marcada para todos no grupo",
                "- .mute / .mutar [tempo] : apaga mensagens do alvo silenciosamente (padrao 5m)",
                "- .unmute / .desmutar : remove o mute do usuario no grupo",
                "- .clear / .limparmsgs [numero] : apaga mensagens recentes do usuario no grupo",
                "- .antilink [on|off] : apaga links de outros grupos mandados por nao-admins",
                "- .sudo [numero] : da permissao de usar comandos de adm de grupo",
                "- .unsudo / .nosudo [numero] : remove superpoderes do usuario",
                "- .logs : envia as ultimas 20 linhas do bot.log no seu privado",
                "- .tagall / .todos <msg> : marca todos no grupo (suporta foto, figurinha e envio pelo privado)",
                "- .iastart [instrucao] : ativa resposta automatica da IA neste chat",
                "- .iastop : desativa resposta automatica da IA neste chat",
                "- .iapersonalidade <texto|reset> : define o jeito da IA responder",
                "- .iasotaque <nome|reset> : muda o sotaque/estilo (mineiro, gaucho, carioca, etc.)",
                "- .iaon / .iaoff : libera ou bloqueia .ia para todos no grupo",
                "- .iastatus / .ialista : lista chats com IA automatica e .iaon",
                "- .antidelete : ativa anti-delete e anti-edit em grupos",
                "- .stopantidelete : desativa anti-delete e anti-edit em grupos",
                "- .view / .save / .ver : resgata midia marcada para o seu privado",
                "- .pause / .pausar : pausa o bot para todos os outros usuarios",
                "- .resume / .despausar / .continuar : retoma o bot normalmente",
                "- .dev <instrucao|reset> : chama o agente Antigravity no projeto",
                "- .config / .painel : abre o menu interativo de configuracoes globais",
                "- .restart / .reiniciar : reinicia mantendo a sessao",
                "- .shutdown / .stop / .desligar / .encerrar : desliga e apaga a sessao",
                "",
                "Dica: envie .help <comando> para ver detalhes e exemplos (ex: .help iastart).",
            ])
        else:
            linhas.append("\nDica: envie .help <comando> para ver detalhes (ex: .help tts).")
        c.reply_message("\n".join(linhas), message, to=chat_clean)
        return

    if texto_lower == ".ping":
        agora_ms = int(time.time() * 1000)
        msg_ts = msg_info.Timestamp
        if msg_ts < 100000000000:
            msg_ts *= 1000
        ping_ms = agora_ms - msg_ts
        if ping_ms <= 0 or ping_ms > 10000:
            t0 = time.perf_counter()
            c.get_me()
            ping_ms = max(1, int((time.perf_counter() - t0) * 1000))
        c.reply_message(f"Pong! {ping_ms}ms", message, to=chat_clean)
        return

    if not is_from_me and not remetente_bloqueado and not texto_lower.startswith(".") and texto_lower:
        agora_gatilho = time.time()
        for palavra_g, resposta_g in GATILHOS.items():
            if re.search(rf"\b{re.escape(palavra_g.lower())}\b", texto_lower):
                chave_cd = (chat.User, palavra_g.lower())
                with gatilhos_lock:
                    ultimo = gatilhos_cooldown.get(chave_cd, 0)
                    if agora_gatilho - ultimo < GATILHOS_COOLDOWN_SEG:
                        break
                    gatilhos_cooldown[chave_cd] = agora_gatilho
                try:
                    c.reply_message(resposta_g, message, to=chat_clean)
                except Exception as err:
                    print(f"[Gatilhos] Erro ao responder '{palavra_g}': {err}")
                break

    if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".lembrete", ".remind"]):
        if not (is_from_me or db.is_sudo([sender_number, sender.User])):
            if not is_group:
                c.reply_message("Permissao negada: este comando e exclusivo para usuarios com .sudo ou o administrador.", message, to=chat_clean)
            return

        partes = texto_mensagem.split(None, 2)
        if len(partes) < 3:
            c.reply_message("Uso: .remind <tempo> <mensagem> (ex: .remind 30m desligar o forno)", message, to=chat_clean)
            return

        segundos = parse_tempo_segundos(partes[1])
        texto_lembrete = partes[2].strip()
        if not segundos or segundos > 7 * 86400 or not texto_lembrete:
            c.reply_message("Tempo invalido (maximo 7d). Use algo como: 10s, 30m, 2h ou 1d.", message, to=chat_clean)
            return

        chave_lembrete = sender_number or sender.User
        with reminders_lock:
            if active_reminders.get(chave_lembrete):
                c.reply_message("Voce ja tem um lembrete ativo. Aguarde ele disparar para criar outro.", message, to=chat_clean)
                return
            active_reminders[chave_lembrete] = True

        destino_lembrete = (owner_jid if (is_from_me and owner_jid) else chat_clean)

        def disparar_lembrete():
            try:
                c.send_message(destino_lembrete, f"Lembrete:\n{texto_lembrete}")
            except Exception as err:
                print(f"Erro ao enviar lembrete: {err}")
            finally:
                with reminders_lock:
                    active_reminders.pop(chave_lembrete, None)

        t = threading.Timer(segundos, disparar_lembrete)
        t.daemon = True
        t.start()
        c.reply_message(f"Lembrete agendado para daqui a {partes[1]}.", message, to=chat_clean)
        return

    if texto_lower == ".ia" or texto_lower.startswith(".ia "):
        if is_group and not is_from_me:
            with ia_lock:
                grupo_liberado_ia = chat.User in ia_grupos_liberados
            if not grupo_liberado_ia:
                return

        if not is_from_me:
            chave_cd_ia = sender_number or sender.User
            agora_ia = time.time()
            with ia_lock:
                ultimo_ia = ia_user_cooldown.get(chave_cd_ia, 0)
                if agora_ia - ultimo_ia < 10:
                    c.reply_message("Aguarde alguns segundos antes de perguntar de novo.", message, to=chat_clean)
                    return
                ia_user_cooldown[chave_cd_ia] = agora_ia

        pergunta = texto_mensagem[3:].strip() if len(texto_mensagem) > 3 else ""
        quoted_msg, ctx_ia = obter_mensagem_citada(raw_msg)
        texto_citado = (extract_text(quoted_msg) or "").strip() if quoted_msg else ""

        cached_ia_media = None
        if ctx_ia and ctx_ia.stanzaID and ctx_ia.stanzaID in message_cache:
            cm = message_cache[ctx_ia.stanzaID].get("media_path")
            if cm and os.path.exists(cm):
                cached_ia_media = cm

        img_target = None
        aud_target = None
        if has_field(raw_msg, "imageMessage"):
            img_target = raw_msg
        elif quoted_msg and has_field(quoted_msg, "imageMessage"):
            img_target = quoted_msg
        elif has_field(raw_msg, "audioMessage"):
            aud_target = raw_msg
        elif quoted_msg and has_field(quoted_msg, "audioMessage"):
            aud_target = quoted_msg

        tem_img = bool(img_target or (cached_ia_media and cached_ia_media.endswith((".jpg", ".png"))))
        tem_aud = bool(aud_target or (cached_ia_media and cached_ia_media.endswith((".ogg", ".mp3"))))

        if not pergunta and not texto_citado and not tem_img and not tem_aud:
            c.reply_message("Uso: .ia <sua pergunta> (ou responda a uma mensagem/foto/audio com .ia)", message, to=chat_clean)
            return

        if texto_citado and pergunta:
            prompt_final = f"Mensagem citada: {texto_citado[:500]}\n\nPergunta: {pergunta[:600]}"
        elif texto_citado:
            prompt_final = f"Analise ou responda a esta mensagem: {texto_citado[:600]}"
        elif pergunta:
            pede_resumo = bool(re.search(r"\b(resum\w*|conversa|histor\w*|assunto|contexto|falaram|disseram|disse|perdi|rolou|chat|acima|mensagen?s)\b", pergunta.lower()))
            if pede_resumo and not tem_img and not tem_aud:
                if is_group and not monitorar_conversa:
                    c.reply_message("Resumo de grupo so fica disponivel quando o .antidelete esta ativo neste grupo.", message, to=chat_clean)
                    return
                with ia_lock:
                    hist_key = next((ck for ck in chaves_chat_ia if ck in chat_recent_messages), None)
                    ultimas_msgs = list(chat_recent_messages.get(hist_key, [])) if hist_key else []
                if not ultimas_msgs:
                    c.reply_message("Ainda nao ha mensagens recentes registradas neste chat desde que o bot iniciou.", message, to=chat_clean)
                    return
                bloco_hist = "\n".join(ultimas_msgs[-30:])
                prompt_final = f"Historico recente desta conversa:\n{bloco_hist}\n\nPedido: {pergunta[:600]}"
            else:
                prompt_final = pergunta[:600]
        elif tem_aud:
            prompt_final = "Transcreva e resuma este audio de forma clara em portugues."
        else:
            prompt_final = "Descreva ou analise esta imagem."

        parts_ia = [{"text": prompt_final}]
        img_ia_path = os.path.join(TEMP_DIR, f"ia_img_{msg_id}.jpg")
        aud_ia_path = os.path.join(TEMP_DIR, f"ia_aud_{msg_id}.ogg")
        try:
            max_ia_bytes = 15 * 1024 * 1024
            if tem_img:
                caminho_img = None
                if cached_ia_media and cached_ia_media.endswith((".jpg", ".png")):
                    caminho_img = cached_ia_media
                elif img_target:
                    try:
                        c.download_any(img_target, img_ia_path)
                    except Exception as err_dl:
                        print(f"[IA] Erro ao baixar imagem: {err_dl}")
                    if os.path.exists(img_ia_path):
                        caminho_img = img_ia_path
                if not caminho_img:
                    c.reply_message("Nao consegui baixar a imagem para enviar a IA.", message, to=chat_clean)
                    return
                if os.path.getsize(caminho_img) > max_ia_bytes:
                    c.reply_message("Arquivo muito grande para a IA (maximo 15MB).", message, to=chat_clean)
                    return
                with open(caminho_img, "rb") as f_img:
                    img_b64 = base64.b64encode(f_img.read()).decode("ascii")
                parts_ia.append({"inline_data": {"mime_type": "image/jpeg", "data": img_b64}})
            elif tem_aud:
                caminho_aud = None
                if cached_ia_media and cached_ia_media.endswith((".ogg", ".mp3")):
                    caminho_aud = cached_ia_media
                elif aud_target:
                    try:
                        c.download_any(aud_target, aud_ia_path)
                    except Exception as err_dl:
                        print(f"[IA] Erro ao baixar audio: {err_dl}")
                    if os.path.exists(aud_ia_path):
                        caminho_aud = aud_ia_path
                if not caminho_aud:
                    c.reply_message("Nao consegui baixar o audio para enviar a IA.", message, to=chat_clean)
                    return
                if os.path.getsize(caminho_aud) > max_ia_bytes:
                    c.reply_message("Audio muito grande para a IA (maximo 15MB).", message, to=chat_clean)
                    return
                mime_aud = "audio/mp3" if caminho_aud.endswith(".mp3") else "audio/ogg"
                with open(caminho_aud, "rb") as f_aud:
                    aud_b64 = base64.b64encode(f_aud.read()).decode("ascii")
                parts_ia.append({"inline_data": {"mime_type": mime_aud, "data": aud_b64}})

            _, resp_ia = chamar_gemini(
                [{"role": "user", "parts": parts_ia}],
                custom_instruction=db.get_ia_personality(),
            )
            c.reply_message(resp_ia, message, to=chat_clean)
        finally:
            for p_tmp in [img_ia_path, aud_ia_path]:
                if os.path.exists(p_tmp):
                    try:
                        os.remove(p_tmp)
                    except Exception:
                        pass
        return

    if texto_lower == ".tts" or texto_lower.startswith(".tts "):
        if is_group and not is_from_me:
            with ia_lock:
                grupo_liberado_tts = chat.User in ia_grupos_liberados
            if not grupo_liberado_tts:
                return

        if not is_from_me:
            chave_cd_tts = sender_number or sender.User
            agora_tts = time.time()
            with tts_lock:
                ultimo_tts = tts_user_cooldown.get(chave_cd_tts, 0)
                if agora_tts - ultimo_tts < 10:
                    c.reply_message("Aguarde alguns segundos antes de usar .tts de novo.", message, to=chat_clean)
                    return
                tts_user_cooldown[chave_cd_tts] = agora_tts

        texto_tts = texto_mensagem[4:].strip() if len(texto_mensagem) > 4 else ""
        voz_tts = db.get_tts_voice()
        vozes_validas = set(mp.TTS_VOICES.keys()) | {"google"}
        quoted_msg, _ = obter_mensagem_citada(raw_msg)
        if texto_tts:
            partes_tts = texto_tts.split(None, 1)
            cand_voz = partes_tts[0].lower()
            if cand_voz in vozes_validas and (len(partes_tts) > 1 or quoted_msg):
                voz_tts = cand_voz
                texto_tts = partes_tts[1].strip() if len(partes_tts) > 1 else ""

        if not texto_tts and quoted_msg:
            texto_tts = (extract_text(quoted_msg) or "").strip()

        if not texto_tts:
            c.reply_message("Uso: .tts [voz] <texto> (ou responda a uma mensagem com .tts)\nVozes: francisca, antonio, thalita, duarte, raquel, google", message, to=chat_clean)
            return

        print(f"[TTS] Comando recebido de +{sender_number} (voz={voz_tts}): {texto_tts[:60]}")
        out_tts = os.path.join(TEMP_DIR, f"tts_{msg_id}.ogg")
        dest_tts = owner_jid if (is_from_me and not is_group and chat.Server == "lid" and chat.User == sender.User and owner_jid) else chat_clean
        quoted_tts = None if dest_tts != chat_clean else message
        try:
            ok_tts = mp.gerar_tts_ogg(texto_tts[:400], out_tts, voice=voz_tts)
            print(f"[TTS] gerar_tts_ogg={ok_tts}, existe={os.path.exists(out_tts)}")
            if ok_tts:
                msg_aud = c.build_audio_message(out_tts, ptt=True, quoted=quoted_tts)
                msg_aud.audioMessage.mimetype = "audio/ogg; codecs=opus"
                resp_tts = c.send_message(dest_tts, msg_aud)
                print(f"[TTS] Audio enviado para {dest_tts.User}@{dest_tts.Server} | resp={resp_tts}")
            else:
                c.reply_message("Nao foi possivel gerar o audio de voz.", message, to=chat_clean)
        except Exception as e:
            print(f"Erro no comando .tts: {e}")
            c.reply_message("Erro ao enviar o audio de voz.", message, to=chat_clean)
        finally:
            if os.path.exists(out_tts):
                try:
                    os.remove(out_tts)
                except Exception:
                    pass
        return

    if not is_from_me and not remetente_bloqueado and not texto_lower.startswith(".") and texto_mensagem:
        ia_key, cfg_ia = _obter_cfg_ia(chaves_chat_ia)
        ia_ativo = ia_key is not None
        if isinstance(cfg_ia, dict):
            instrucao_chat = cfg_ia.get("instruction", "")
            alvo_ia = cfg_ia.get("target", "")
        else:
            instrucao_chat, alvo_ia = str(cfg_ia or ""), ""
        autor_ia = (msg_info.Pushname or "").strip() or f"+{sender_number}"
        hist_key_passivo = ia_key if ia_key is not None else chat.User
        mencionou_dono = _eh_mencao_ou_resposta_dono(c, chat, raw_msg) if is_group else True
        agora_ia = time.time()
        with ia_lock:
            if hist_key_passivo not in ia_chat_history:
                if len(ia_chat_history) >= 50:
                    ia_chat_history.pop(next(iter(ia_chat_history)), None)
                ia_chat_history[hist_key_passivo] = deque(maxlen=28)
            ia_chat_history[hist_key_passivo].append({
                "role": "user",
                "parts": [{"text": f"{autor_ia}: {texto_mensagem[:600]}"}],
            })
            if ia_ativo and (not alvo_ia or alvo_corresponde_ids(c, chat, alvo_ia, {sender_number, sender.User})):
                mutado_manual = ia_key in ia_manual_mute
                if not mutado_manual:
                    if is_group and not alvo_ia:
                        if mencionou_dono:
                            ia_window_until[ia_key] = agora_ia + IA_WINDOW_SECONDS
                        janela_aberta = agora_ia <= ia_window_until.get(ia_key, 0)
                    else:
                        janela_aberta = True
                    if janela_aberta:
                        timer_ant = ia_auto_timers.pop(ia_key, None)
                        if timer_ant:
                            timer_ant.cancel()
                        t_auto = threading.Timer(2.5, _disparar_ia_auto, args=(c, ia_key, message, chat_clean, instrucao_chat))
                        t_auto.daemon = True
                        ia_auto_timers[ia_key] = t_auto
                        t_auto.start()

    chaves_usuario = [sender_number, sender.User]
    if not is_group:
        chaves_usuario.append(chat.User)

    def bloquear_nao_autorizado():
        if not is_group:
            c.reply_message("Voce nao possui creditos suficientes. Solicite ao administrador.", message, to=chat_clean)

    if texto_lower == ".bonus":
        if is_from_me:
            c.reply_message("Voce e o administrador e ja possui creditos ilimitados.", message, to=chat_clean)
            return
        if db.try_claim_bonus(chaves_usuario, 2):
            c.reply_message("Bonus de 2 creditos concedido com sucesso (uso unico).", message, to=chat_clean)
        else:
            c.reply_message("Voce ja resgatou seu bonus unico de 2 creditos.", message, to=chat_clean)
        return

    if texto_lower in [".saldo", ".creditos"]:
        if is_from_me:
            c.reply_message("Voce e o dono, tem creditos ilimitados.", message, to=chat_clean)
            return
        saldo = max((db.get_credits(k) for k in chaves_usuario if k), default=0)
        c.reply_message(f"Voce tem {saldo} credito(s) restante(s).", message, to=chat_clean)
        return

    if any(cmd in texto_lower.split() for cmd in [".audiosticker", ".soundsticker", ".figsom"]):
        usando_trial = False
        credito_reservado = None
        if not is_from_me:
            credito_reservado = db.try_reserve_credit(chaves_usuario)
            if not credito_reservado:
                if db.try_reserve_trial(chaves_usuario):
                    usando_trial = True
                else:
                    c.reply_message("Voce nao possui creditos suficientes. Solicite ao administrador.", message, to=chat_clean)
                    return

        def _estornar_audiosticker():
            if credito_reservado:
                db.refund_credit(credito_reservado)
            elif usando_trial:
                db.refund_trial(chaves_usuario)

        quoted_msg, ctx_quoted = obter_mensagem_citada(raw_msg)
        video_target = None
        sticker_audio_target = None
        url_alvo = extrair_url(texto_mensagem)

        if has_field(raw_msg, "videoMessage"):
            video_target = raw_msg
        elif quoted_msg and has_field(quoted_msg, "videoMessage"):
            video_target = quoted_msg
        elif quoted_msg and has_field(quoted_msg, "stickerMessage"):
            if has_field(quoted_msg.stickerMessage, "audioMessage"):
                sticker_audio_target = quoted_msg
            elif ctx_quoted and ctx_quoted.stanzaID:
                with audio_sticker_lock:
                    sticker_audio_target = audio_sticker_cache.get(ctx_quoted.stanzaID)
            if not sticker_audio_target:
                _estornar_audiosticker()
                c.reply_message("Essa figurinha nao tem som. Para figurinha normal use .sticker", message, to=chat_clean)
                return
        elif not url_alvo and quoted_msg:
            url_alvo = extrair_url(extract_text(quoted_msg))

        if not video_target and not sticker_audio_target and not url_alvo:
            _estornar_audiosticker()
            c.reply_message("Envie um video, responda a um video/figurinha com som ou cole um link junto com .audiosticker", message, to=chat_clean)
            return

        input_video = os.path.join(TEMP_DIR, f"input_{msg_id}.mp4")
        output_webp = os.path.join(TEMP_DIR, f"sticker_{msg_id}.webp")
        output_audio = os.path.join(TEMP_DIR, f"audio_{msg_id}.ogg")

        try:
            if sticker_audio_target:
                raw_audio = os.path.join(TEMP_DIR, f"raw_aud_{msg_id}.bin")
                c.download_any(sticker_audio_target, output_webp)
                audio_wrapper = wa_pb.Message(audioMessage=sticker_audio_target.stickerMessage.audioMessage)
                c.download_any(audio_wrapper, raw_audio)
                audio_dur = max(1, int(getattr(sticker_audio_target.stickerMessage.audioMessage, "seconds", 5) or 5))
                if os.path.exists(raw_audio) and os.path.getsize(raw_audio) > 0:
                    ok_conv, dur_conv = mp.extract_audio(raw_audio, output_audio, max_duration=15)
                    if ok_conv:
                        audio_dur = dur_conv
                    else:
                        shutil.copyfile(raw_audio, output_audio)
                if os.path.exists(output_webp) and os.path.exists(output_audio) and os.path.getsize(output_audio) > 0:
                    enviar_figurinha_sonora_nativa(c, chat_clean, output_webp, output_audio, audio_dur, quoted=message)
                else:
                    _estornar_audiosticker()
                    c.reply_message("Nao foi possivel baixar a figurinha com som.", message, to=chat_clean)
                return

            motivo_dl = "ok"
            if video_target:
                c.download_any(video_target, input_video)
            else:
                _, motivo_dl = mp.download_social_video(url_alvo, input_video)

            if not os.path.exists(input_video):
                _estornar_audiosticker()
                if motivo_dl == "insuportado":
                    c.reply_message("Insuportado (limite: 100MB e 10min).", message, to=chat_clean)
                else:
                    c.reply_message("Nao foi possivel obter o video.", message, to=chat_clean)
                return

            aud_res = [False, 0]
            def _run_aud():
                aud_res[0], aud_res[1] = mp.extract_audio(input_video, output_audio, max_duration=10)
            t_aud = threading.Thread(target=_run_aud, daemon=True)
            t_aud.start()
            sticker_ok = mp.convert_video_to_sticker(input_video, output_webp, max_duration=10)
            t_aud.join()
            audio_ok, audio_dur = aud_res[0], aud_res[1]

            if sticker_ok:
                nome_meta = f"+{owner_number}" if owner_number else "audiosticker"
                if audio_ok:
                    enviar_figurinha_sonora_nativa(c, chat_clean, output_webp, output_audio, audio_dur, quoted=message)
                else:
                    c.send_sticker(chat_clean, output_webp, name=nome_meta, packname="bot", passthrough=True)
            else:
                _estornar_audiosticker()
                c.reply_message("Nao foi possivel converter o video.", message, to=chat_clean)

        except Exception as e:
            print(f"Erro ao processar audiosticker: {e}")
            _estornar_audiosticker()
            c.reply_message("Erro ao processar o video.", message, to=chat_clean)
        finally:
            for temp_file in glob.glob(os.path.join(TEMP_DIR, f"*_{msg_id}*")):
                if os.path.exists(temp_file):
                    try:
                        os.remove(temp_file)
                    except Exception:
                        pass
        return

    if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".fig", ".sticker", ".fign"]):
        credito_reservado = None
        if not is_from_me:
            credito_reservado = db.try_reserve_credit(chaves_usuario)
            if not credito_reservado:
                c.reply_message("Voce nao possui creditos suficientes. Solicite ao administrador.", message, to=chat_clean)
                return

        recortar = not (texto_lower == ".fign" or texto_lower.startswith(".fign "))

        quoted_msg, _ = obter_mensagem_citada(raw_msg)
        media_target = None
        is_video = False

        if has_field(raw_msg, "imageMessage"):
            media_target = raw_msg
        elif has_field(raw_msg, "videoMessage"):
            media_target = raw_msg
            is_video = True
        elif quoted_msg:
            if has_field(quoted_msg, "imageMessage"):
                media_target = quoted_msg
            elif has_field(quoted_msg, "videoMessage"):
                media_target = quoted_msg
                is_video = True

        if not media_target:
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Envie uma foto/video com .sticker na legenda ou responda a uma foto/video com .sticker", message, to=chat_clean)
            return

        ext_in = ".mp4" if is_video else ".jpg"
        input_path = os.path.join(TEMP_DIR, f"fig_in_{msg_id}{ext_in}")
        output_webp = os.path.join(TEMP_DIR, f"fig_out_{msg_id}.webp")

        try:
            c.download_any(media_target, input_path)
            if is_video:
                ok = mp.convert_video_to_sticker(input_path, output_webp, max_duration=10, crop=recortar)
            else:
                ok = mp.convert_image_to_sticker(input_path, output_webp, crop=recortar)

            if ok:
                nome_meta = f"+{owner_number}" if owner_number else "sticker"
                c.send_sticker(chat_clean, output_webp, name=nome_meta, packname="bot", passthrough=True)
            else:
                if credito_reservado:
                    db.refund_credit(credito_reservado)
                c.reply_message("Nao foi possivel criar a figurinha.", message, to=chat_clean)
        except Exception as e:
            print(f"Erro no comando .fig: {e}")
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Erro ao criar a figurinha.", message, to=chat_clean)
        finally:
            for f in [input_path, output_webp]:
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except Exception:
                        pass
        return

    if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".roubar", ".take"]):
        quoted_msg, _ = obter_mensagem_citada(raw_msg)
        if not quoted_msg or not has_field(quoted_msg, "stickerMessage"):
            c.reply_message("Responda a uma figurinha com .take [pacote | autor]", message, to=chat_clean)
            return

        credito_reservado = None
        if not is_from_me:
            credito_reservado = db.try_reserve_credit(chaves_usuario)
            if not credito_reservado:
                c.reply_message("Voce nao possui creditos suficientes. Solicite ao administrador.", message, to=chat_clean)
                return

        args_roubar = texto_mensagem.split(" ", 1)[1].strip() if " " in texto_mensagem else ""
        if "|" in args_roubar:
            p_pack, p_autor = [x.strip() for x in args_roubar.split("|", 1)]
        elif args_roubar:
            p_pack, p_autor = args_roubar, "bot"
        else:
            p_pack = f"+{owner_number}" if owner_number else "sticker"
            p_autor = "bot"

        roubar_webp = os.path.join(TEMP_DIR, f"roubar_{msg_id}.webp")
        try:
            c.download_any(quoted_msg, roubar_webp)
            if os.path.exists(roubar_webp):
                c.send_sticker(chat_clean, roubar_webp, name=p_pack or "sticker", packname=p_autor or "bot", passthrough=True)
            else:
                if credito_reservado:
                    db.refund_credit(credito_reservado)
                c.reply_message("Nao foi possivel baixar a figurinha.", message, to=chat_clean)
        except Exception as e:
            print(f"Erro no comando .roubar: {e}")
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Erro ao roubar a figurinha.", message, to=chat_clean)
        finally:
            if os.path.exists(roubar_webp):
                try:
                    os.remove(roubar_webp)
                except Exception:
                    pass
        return

    if texto_lower in [".toimg", ".parafoto"]:
        credito_reservado = None
        if not is_from_me:
            credito_reservado = db.try_reserve_credit(chaves_usuario)
            if not credito_reservado:
                bloquear_nao_autorizado()
                return

        quoted_msg, ctx_quoted = obter_mensagem_citada(raw_msg)
        if not quoted_msg or not has_field(quoted_msg, "stickerMessage"):
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Responda a uma figurinha com .toimg para converter em imagem ou video.", message, to=chat_clean)
            return

        audio_msg_obj = None
        if has_field(quoted_msg.stickerMessage, "audioMessage"):
            audio_msg_obj = quoted_msg.stickerMessage.audioMessage
        elif ctx_quoted and ctx_quoted.stanzaID:
            with audio_sticker_lock:
                cached_as = audio_sticker_cache.get(ctx_quoted.stanzaID)
            if cached_as and has_field(cached_as, "stickerMessage") and has_field(cached_as.stickerMessage, "audioMessage"):
                audio_msg_obj = cached_as.stickerMessage.audioMessage

        in_webp = os.path.join(TEMP_DIR, f"toimg_in_{msg_id}.webp")
        in_ogg = os.path.join(TEMP_DIR, f"toimg_aud_{msg_id}.ogg")
        out_png = os.path.join(TEMP_DIR, f"toimg_out_{msg_id}.png")
        out_mp4 = os.path.join(TEMP_DIR, f"toimg_out_{msg_id}.mp4")
        out_final_mp4 = os.path.join(TEMP_DIR, f"toimg_final_{msg_id}.mp4")
        dest_toimg = owner_jid if (is_from_me and not is_group and chat.Server == "lid" and chat.User == sender.User and owner_jid) else chat_clean

        try:
            c.download_any(quoted_msg, in_webp)
            ok, kind = mp.convert_sticker_to_media(in_webp, out_png, out_mp4)
            if ok and audio_msg_obj:
                try:
                    c.download_any(wa_pb.Message(audioMessage=audio_msg_obj), in_ogg)
                    src_media = out_png if kind == "image" else out_mp4
                    if os.path.exists(in_ogg) and mp.merge_media_with_audio(src_media, in_ogg, out_final_mp4, is_image=(kind == "image")):
                        c.send_video(dest_toimg, out_final_mp4)
                        return
                except Exception as err_aud:
                    print(f"Erro ao juntar audio no .toimg: {err_aud}")

            if ok and kind == "image":
                c.send_image(dest_toimg, out_png)
            elif ok and kind == "video":
                c.send_video(dest_toimg, out_mp4)
            else:
                if credito_reservado:
                    db.refund_credit(credito_reservado)
                c.reply_message("Nao foi possivel converter a figurinha.", message, to=chat_clean)
        except Exception as e:
            print(f"Erro no comando .toimg: {e}")
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Erro ao converter a figurinha.", message, to=chat_clean)
        finally:
            for f in [in_webp, in_ogg, out_png, out_mp4, out_final_mp4]:
                if os.path.exists(f):
                    try:
                        os.remove(f)
                    except Exception:
                        pass
        return

    if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".baixar", ".download", ".dl"]):
        credito_reservado = None
        if not is_from_me:
            credito_reservado = db.try_reserve_credit(chaves_usuario)
            if not credito_reservado:
                bloquear_nao_autorizado()
                return

        url_alvo = extrair_url(texto_mensagem)
        if not url_alvo:
            quoted_msg, _ = obter_mensagem_citada(raw_msg)
            if quoted_msg:
                url_alvo = extrair_url(extract_text(quoted_msg))

        if not url_alvo:
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Uso: .download <link> (ou responda a uma mensagem que tenha um link com .download)", message, to=chat_clean)
            return

        out_video = os.path.join(TEMP_DIR, f"dl_{msg_id}.mp4")
        dest_dl = owner_jid if (is_from_me and not is_group and chat.Server == "lid" and chat.User == sender.User and owner_jid) else chat_clean
        try:
            ok, motivo_dl = mp.download_social_video(url_alvo, out_video)
            if ok and os.path.exists(out_video):
                c.send_video(dest_dl, out_video)
            else:
                if credito_reservado:
                    db.refund_credit(credito_reservado)
                if motivo_dl == "insuportado":
                    c.reply_message("Insuportado (limite: 100MB e 10min).", message, to=chat_clean)
                elif motivo_dl == "login":
                    c.reply_message("Nao foi possivel baixar: post privado ou exige login na plataforma.", message, to=chat_clean)
                elif motivo_dl == "sem_video":
                    c.reply_message("Esse link nao possui video (pode ser apenas foto/carrossel).", message, to=chat_clean)
                else:
                    c.reply_message("Nao foi possivel baixar o video desse link.", message, to=chat_clean)
        except Exception as e:
            print(f"Erro no comando .baixar: {e}")
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Erro ao baixar o video.", message, to=chat_clean)
        finally:
            for temp_file in glob.glob(os.path.join(TEMP_DIR, f"dl_{msg_id}*")):
                if os.path.exists(temp_file):
                    try:
                        os.remove(temp_file)
                    except Exception:
                        pass
        return

    if any(texto_lower == cmd or texto_lower.startswith(cmd + " ") for cmd in [".mp3", ".audio"]):
        credito_reservado = None
        if not is_from_me:
            credito_reservado = db.try_reserve_credit(chaves_usuario)
            if not credito_reservado:
                bloquear_nao_autorizado()
                return

        quoted_msg, _ = obter_mensagem_citada(raw_msg)
        video_target = None
        url_alvo = extrair_url(texto_mensagem)

        if has_field(raw_msg, "videoMessage"):
            video_target = raw_msg
        elif quoted_msg and has_field(quoted_msg, "videoMessage"):
            video_target = quoted_msg
        elif not url_alvo and quoted_msg:
            url_alvo = extrair_url(extract_text(quoted_msg))

        if not video_target and not url_alvo:
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Uso: .audio <link do YouTube/SoundCloud/Spotify> ou responda a um video com .audio", message, to=chat_clean)
            return

        in_video = os.path.join(TEMP_DIR, f"mp3in_{msg_id}.mp4")
        out_mp3 = os.path.join(TEMP_DIR, f"mp3out_{msg_id}.mp3")
        dest_audio = owner_jid if (is_from_me and not is_group and chat.Server == "lid" and chat.User == sender.User and owner_jid) else chat_clean
        try:
            motivo_dl = "ok"
            if video_target:
                c.download_any(video_target, in_video)
                ok = os.path.exists(in_video) and mp.extract_mp3_from_video(in_video, out_mp3)
            else:
                ok, motivo_dl = mp.download_social_audio(url_alvo, out_mp3)

            if ok and os.path.exists(out_mp3):
                c.send_audio(dest_audio, out_mp3)
            else:
                if credito_reservado:
                    db.refund_credit(credito_reservado)
                if motivo_dl == "insuportado":
                    c.reply_message("Insuportado (limite: 100MB e 10min).", message, to=chat_clean)
                elif motivo_dl == "login":
                    c.reply_message("Nao foi possivel baixar: post privado ou exige login na plataforma.", message, to=chat_clean)
                else:
                    c.reply_message("Nao foi possivel obter o audio desse link.", message, to=chat_clean)
        except Exception as e:
            print(f"Erro no comando .mp3: {e}")
            if credito_reservado:
                db.refund_credit(credito_reservado)
            c.reply_message("Erro ao baixar/converter o audio.", message, to=chat_clean)
        finally:
            for temp_file in glob.glob(os.path.join(TEMP_DIR, f"mp3*_{msg_id}*")):
                if os.path.exists(temp_file):
                    try:
                        os.remove(temp_file)
                    except Exception:
                        pass
        return

    if is_group:
        with history_lock:
            if chat.User not in group_msg_history:
                group_msg_history[chat.User] = deque(maxlen=500)
            group_msg_history[chat.User].append((msg_id, JIDToNonAD(sender), sender_number, sender.User))

    if not monitorar_conversa:
        return

    chat_label = f"Privado (+{sender_number})"
    if is_group:
        nome_grp_lbl = _obter_nome_grupo_cache(c, chat)
        chat_label = f"Grupo {nome_grp_lbl}" if nome_grp_lbl else f"Grupo ({chat.User})"

    if texto_mensagem:
        print(f"[Mensagem] De +{sender_number} em {chat_label}: {texto_mensagem[:50]}")

    salved_media = None
    max_cache_media_bytes = 25 * 1024 * 1024
    try:
        if has_field(raw_msg, "imageMessage") and getattr(raw_msg.imageMessage, "fileLength", 0) <= max_cache_media_bytes:
            salved_media = os.path.join(TEMP_DIR, f"{msg_id}.jpg")
            c.download_any(raw_msg, salved_media)
            print(f"[Midia salva] Imagem de +{sender_number} em {chat_label}")
        elif has_field(raw_msg, "videoMessage") and getattr(raw_msg.videoMessage, "fileLength", 0) <= max_cache_media_bytes:
            salved_media = os.path.join(TEMP_DIR, f"{msg_id}.mp4")
            c.download_any(raw_msg, salved_media)
            print(f"[Midia salva] Video de +{sender_number} em {chat_label}")
        elif has_field(raw_msg, "audioMessage") and getattr(raw_msg.audioMessage, "fileLength", 0) <= max_cache_media_bytes:
            salved_media = os.path.join(TEMP_DIR, f"{msg_id}.ogg")
            c.download_any(raw_msg, salved_media)
            print(f"[Midia salva] Audio de +{sender_number} em {chat_label}")
        elif has_field(raw_msg, "stickerMessage") and getattr(raw_msg.stickerMessage, "fileLength", 0) <= max_cache_media_bytes:
            salved_media = os.path.join(TEMP_DIR, f"{msg_id}.webp")
            c.download_any(raw_msg, salved_media)
            print(f"[Midia salva] Figurinha de +{sender_number} em {chat_label}")
    except Exception as err:
        print(f"[Midia erro] Falha ao baixar midia de +{sender_number} em {chat_label}: {err}")
        salved_media = None

    horario_atual = datetime.now().strftime("%H:%M:%S")
    pushname = msg_info.Pushname or ""

    if texto_mensagem or salved_media:
        with msg_cache_lock:
            message_cache[msg_id] = {
                "sender_number": sender_number,
                "pushname": pushname,
                "chat_name": chat_label,
                "is_group": is_group,
                "created_at": time.time(),
                "text": texto_mensagem,
                "media_path": salved_media,
                "time": horario_atual
            }

    old_data = None
    with msg_cache_lock:
        if len(message_cache) > 1000:
            oldest_key = next(iter(message_cache), None)
            old_data = message_cache.pop(oldest_key, None) if oldest_key else None
    if old_data and old_data.get("media_path") and os.path.exists(old_data["media_path"]):
        try:
            os.remove(old_data["media_path"])
        except Exception:
            pass

if __name__ == "__main__":
    print("Iniciando bot. Escaneie o QR Code caso solicitado.")
    threading.Thread(target=escutar_terminal, daemon=True).start()
    threading.Thread(target=limpar_cache_grupos_periodicamente, daemon=True).start()
    client.connect()
