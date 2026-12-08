# bot-whatsapp

Bot de WhatsApp em Python para criacao de figurinhas com som, download de videos e monitoramento de mensagens apagadas e editadas.

## Comandos

### Gerais / Midia
- `.help` / `.commands` / `.menu` / `.comandos` / `.ajuda`: lista todos os comandos disponiveis.
- `.soundsticker` / `.audiosticker` / `.figsom`: cria figurinha com som nativa a partir de um video ou link (respeita a duracao original ate 10s, preenchida em 512x512 sem bordas).
  - Todo usuario novo tem direito a 1 figurinha com som gratuita. Apos usar, precisa ser autorizado pelo adm com `.authorize`.
- `.sticker` / `.fig`: cria figurinha normal de foto ou video enviado/respondido.
- `.fign`: cria figurinha mantendo a proporcao original da foto ou video (sem recortar).
- `.take` / `.roubar [pack | author]`: rouba uma figurinha respondida mudando o nome do pacote e autor no EXIF.
- `.toimg` / `.parafoto`: converte uma figurinha respondida de volta em imagem (PNG) ou video (MP4).
- `.download` / `.dl` / `.baixar <link>`: baixa videos do TikTok, Instagram Reels, YouTube Shorts, etc. e envia no chat.
- `.audio` / `.mp3 <link ou video>`: baixa apenas o audio em MP3 (YouTube, SoundCloud, Spotify track ou video respondido).
- `.remind` / `.lembrete <tempo> <mensagem>`: agenda um lembrete (ex: `10s`, `30m`, `2h`, `1d`) e envia quando vencer.
- `.ia <pergunta>`: faz uma pergunta para a IA (Gemini) ou responde analisando uma mensagem, foto ou audio citado.
- `.tts <texto>`: transforma o texto (ou mensagem respondida) em audio de voz no chat.
- `.saldo` / `.creditos`: mostra quantos creditos restantes voce possui.
- `.bonus`: concede 2 creditos gratuitos uma unica vez por usuario.
- `.ping`: responde com o tempo de resposta em milissegundos (ms).

### Administrador (exclusivos do dono)
- `.authorize` / `.autorizar [numero] [qtd]`: libera o uso para um contato (padrao 2 creditos).
- `.remove` / `.unauthorize` / `.remover [numero]`: remove o contato da lista de autorizados.
- `.list` / `.lista`: mostra todos os contatos autorizados no momento e seus creditos restantes.
- `.status` / `.info`: mostra o tempo ligado, mensagens no cache, status do anti-delete em grupos e total de usuarios autorizados/bloqueados.
- `.clearcache` / `.limpar`: limpa imediatamente todo o cache de mensagens (privado e grupos) e apaga arquivos temporarios da pasta `temp/`.
- `.block` / `.bloquear [numero]`: bloqueia um usuario no bot para que seja ignorado em silencio total.
- `.unblock` / `.desbloquear [numero]`: remove o usuario da lista de bloqueados do bot.
- `.bloqueados` / `.listabloqueados`: lista todos os usuarios bloqueados no bot.
- `.ban` / `.kick [numero]`: remove um participante do grupo (somente admins do grupo ou o dono).
- `.add` / `.adicionar <numero>`: adiciona um numero ao grupo (somente admins do grupo ou o dono).
- `.promote` / `.promover [numero]`: promove o participante a admin do grupo (somente admins do grupo ou o dono).
- `.demote` / `.rebaixar [numero]`: remove o cargo de admin do participante no grupo (somente admins do grupo ou o dono).
- `.close` / `.fechar`: fecha o grupo para que apenas admins enviem mensagens (somente admins do grupo ou o dono).
- `.open` / `.abrir`: abre o grupo para todos os participantes enviarem mensagens (somente admins do grupo ou o dono).
- `.invitelink` / `.link`: gera e envia o link de convite do grupo (somente admins do grupo ou o dono).
- `.del` / `.apagar`: apaga a mensagem marcada para todos no grupo (somente admins do grupo ou o dono).
- `.mute` / `.mutar [tempo]`: apaga silenciosamente as mensagens do usuario no grupo pelo tempo definido (padrao `5m`, somente admins reais ou o dono).
- `.unmute` / `.desmutar`: remove o mute do usuario no grupo antes do tempo acabar.
- `.clear` / `.limparmsgs [numero]`: apaga todas as mensagens recentes da pessoa marcada no grupo vistas pelo bot (somente admins reais ou o dono).
- `.antilink [on|off]`: ativa ou desativa a remocao automatica de links de outros grupos (`chat.whatsapp.com`) enviados por nao-admins.
- `.sudo [numero]`: concede permissao a um usuario para usar comandos de `.add` e `.ban` no grupo (exclusivo do dono).
- `.unsudo` / `.nosudo` / `.removersudo [numero]`: remove os superpoderes de `.sudo` do usuario (exclusivo do dono).
- `.logs`: envia as ultimas 20 linhas do `bot.log` no privado do dono.
- `.tagall` / `.todos <mensagem>`: envia texto, foto ou figurinha marcando todos os participantes silenciosamente (funciona no grupo ou pelo privado com `.tagall grupos` e `.tagall <numero> <msg>`).
- `.iastart [instrucao]`: ativa a resposta automatica da IA (Gemini) no chat ou grupo atual (exclusivo do dono).
- `.iastop`: desativa a resposta automatica da IA no chat ou grupo atual (exclusivo do dono).
- `.iapersonalidade <texto|reset>`: define ou reseta o jeito padrao da IA responder (exclusivo do dono).
- `.iaon` / `.iaoff`: libera ou bloqueia o uso do comando `.ia` para todos no grupo atual (exclusivo do dono).
- `.iastatus` / `.ialista`: mostra em quais chats/grupos a IA automatica (`.iastart`) e o `.iaon` estao ativos (exclusivo do dono).
- `.antidelete`: ativa o monitoramento de mensagens apagadas e editadas para grupos (mensagens de grupos sao limpas automaticamente do cache apos 12 horas).
- `.stopantidelete`: desativa o monitoramento nos grupos.
- `.view` / `.save` / `.ver`: resgata uma midia marcada para o privado do dono.
- `.pause` / `.pausar` e `.resume` / `.despausar` / `.continuar`: pausa ou retoma o bot para todos os outros usuarios (exclusivo do dono).
- `.restart` / `.reiniciar`: reinicia o bot recarregando o codigo sem perder a sessao atual.
- `.shutdown` / `.stop` / `.desligar` / `.encerrar`: desconecta a sessao do WhatsApp, apaga os arquivos de login e fecha o bot.

## Monitoramento Automatico

- Anti-delete e Anti-edit ativos por padrao nas conversas privadas (canais e status sao sempre ignorados). Encaminha no privado do dono qualquer mensagem apagada ou texto editado (antes/depois).

## Como rodar

1. Instalar as dependencias:
   pip install -r requirements.txt

2. Iniciar o bot:
   python main.py
   (ou executar o arquivo iniciar.bat)

3. Escanear o QR code no terminal pelo WhatsApp (Aparelhos conectados > Conectar um aparelho).

## Como reiniciar ou encerrar

- Para reiniciar mantendo a sessao: envie `.restart` no WhatsApp ou digite `restart` no terminal.
- Para desligar e apagar a sessao: envie `.desligar` (ou `.shutdown`) no WhatsApp ou digite `sair` no terminal.
