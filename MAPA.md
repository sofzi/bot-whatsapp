# Mapa do Projeto

> Manter enxuto: atualizar apenas ao criar ou mover comandos/arquivos importantes.

## Arquivos Principais (`main`)
- `main.py`: Conexao Neonize, `on_message`, comandos, IA, antidelete e `.dev`.
- `database.py`: Persistencia atomica em `database.json` com `_db_lock` (creditos, bloqueios, antidelete, `ia_chats`, `tts_voice`, `owner_style_samples`).
- `media_processor.py`: FFmpeg, figurinhas estaticas/animadas/com som, `yt-dlp` e TTS (`edge-tts` + fallback Google).
- `requirements.txt`: Dependencias Python (`neonize`, `imageio-ffmpeg`, `pillow`, `yt-dlp`, `edge-tts`, `google-antigravity`).
- `.env` (ignorado no Git): `GEMINI_API_KEY`.
- `bot.log`: Log em tempo real (rotacionado > 5 MB).

## Onde Fica Cada Coisa em `main.py`
- `chamar_gemini` / API Gemini: ~L301
- `_chaves_chat_ia` / `_variantes_br_numero` (unificacao LID + numero): ~L590-L635
- `on_message` / Anti-delete & Anti-edit: ~L722-L830
- `comandos_adm` / anti-spam / bloqueio: ~L890-L1005
- Comandos do dono (`is_from_me`): ~L1010-L1480
  - `.antidelete`, `.view`, `.tagall`, `.iastart`/`.iastop`, `.iapersonalidade`, `.iaon`/`.iaoff`, `.ttsvoz`, `.dev`/`.agy`, `.config`/`.painel` (menu global interativo), `.pausar`, `.restart`, `.desligar`
- `.menu` / `.help`: ~L2035
- `.ia` (texto, foto, audio e resumo de chat): ~L2168
- `.tts` (vozes Edge TTS + Google fallback, suporte a `@lid` proprio): ~L2299
- Resposta automatica da IA (`.iastart`): ~L2355
- Figurinhas (`.fig`, `.figsom`, `.roubar`, `.toimg`): ~L2400-L2705
- Downloads (`.dl`, `.audio`): ~L2709+

## Outras Branches
- `ia-comercial`: Versao multi-tenant limpa (sem figurinhas/downloads) com painel web (`web_panel.py`), login/cadastro (`auth.py`), aprovacao manual pelo admin, workers isolados (`worker.py`, `ai_core.py`), debounce 60s e handoff 1h.
